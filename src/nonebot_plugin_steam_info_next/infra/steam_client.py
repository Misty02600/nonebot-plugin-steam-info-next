"""Steam Web API、社区主页抓取与磁盘图片缓存客户端。"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from html import unescape
from pathlib import Path
from typing import Any, Generic, TypeVar
from uuid import uuid4

import anyio
import httpx
from bs4 import BeautifulSoup, Tag
from nonebot.log import logger

from ..models import (
    AchievementItem,
    OwnedGame,
    PlayerProfile,
    PlayerSummary,
    PriceHistoryPoint,
    RecentGame,
    StoreAppInfo,
    StoreGameDetail,
    StorePriceHistory,
)
from ..utils import STEAM_ID_OFFSET

ICONS_DIR = Path(__file__).parent / "assets" / "icons"
STEAM_SUMMARIES_URL = (
    "https://api.steampowered.com/ISteamUser/GetPlayerSummaries/v0002/"
)
STEAM_OWNED_GAMES_URL = (
    "https://api.steampowered.com/IPlayerService/GetOwnedGames/v0001/"
)
STEAM_TOP_ACHIEVEMENTS_URL = (
    "https://api.steampowered.com/IPlayerService/GetTopAchievementsForGames/v1/"
)
STEAM_STORE_APPDETAILS_URL = "https://store.steampowered.com/api/appdetails"
STEAM_STORE_SEARCH_URL = "https://store.steampowered.com/api/storesearch/"
STEAM_STORE_BROWSE_URL = "https://api.steampowered.com/IStoreBrowseService/GetItems/v1/"
STEAM_CURRENT_PLAYERS_URL = (
    "https://api.steampowered.com/ISteamUserStats/GetNumberOfCurrentPlayers/v1/"
)
ITAD_LOOKUP_URL = "https://api.isthereanydeal.com/games/lookup/v1"
ITAD_OVERVIEW_URL = "https://api.isthereanydeal.com/games/overview/v2"
ITAD_HISTORY_URL = "https://api.isthereanydeal.com/games/history/v2"
ZH_WIKIPEDIA_API_URL = "https://zh.wikipedia.org/w/api.php"
WIKIDATA_API_URL = "https://www.wikidata.org/w/api.php"
STEAM_GAME_HERO_URL = (
    "https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/library_hero.jpg"
)
STEAM_GAME_PORTRAIT_SC_URL = "https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/library_600x900_schinese.jpg"
STEAM_GAME_PORTRAIT_URL = (
    "https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/library_600x900.jpg"
)
STEAM_GAME_HEADER_URL = (
    "https://cdn.akamai.steamstatic.com/steam/apps/{app_id}/header.jpg"
)
_NONE_CACHE_SUFFIX = "none"
_GAME_CACHE_TTL_MULTIPLIER = 30
_STORE_INFO_TTL = 3600.0
_STORE_INFO_FAIL_TTL = 300.0
_ITAD_UUID_TTL = 86400.0 * 7
_ITAD_UUID_FAIL_TTL = 600.0
_ITAD_PRICE_TTL = 3600.0
_ITAD_PRICE_FAIL_TTL = 300.0
_ITAD_STEAM_SHOP_ID = "61"
_WIKI_USER_AGENT = "nonebot-plugin-steam-info-next/1.0"
_WIKI_SEARCH_TTL = 86400.0 * 7
_WIKI_SEARCH_FAIL_TTL = 600.0
_PERFECT_GAME_TTL = 600.0
_ACHIEVEMENTS_BATCH_SIZE = 25
_ACHIEVEMENTS_MAX_PER_GAME = "5000"
_DEFAULT_TIMEOUT = httpx.Timeout(15.0)
_API_MAX_RETRIES = 1
_API_RETRY_DELAY = 1.0
_API_BATCH_DELAY = 1.0
_DEFAULT_CACHE_TTL = 86400
_MAX_ASSET_CONCURRENCY = 4
_DISK_CACHE_PRUNE_INTERVAL = 3600.0
_GAME_CACHE_PREFIXES = ("game_bg_", "game_header_", "game_portrait_")
_SAFE_CACHE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _url_digest(url: str) -> str:
    return sha256(url.encode("utf-8")).hexdigest()[:16]


def _safe_cache_token(raw: str) -> str:
    """保留安全的 ASCII 文件名片段，否则改用短哈希避免 Windows 非法字符。"""
    return raw if _SAFE_CACHE_TOKEN_RE.match(raw) else _url_digest(raw)


def _is_valid_image_response(response: httpx.Response) -> bool:
    """过滤空响应、HTML/XML/JSON 错误页等非图片载荷，防止长期毒化磁盘缓存。"""
    data = response.content
    if not data:
        return False
    content_type = (
        response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    )
    if content_type and not (
        content_type.startswith("image/") or content_type == "application/octet-stream"
    ):
        return False
    head = data.lstrip()[:16].lower()
    if head.startswith((b"<!doctype", b"<html", b"<?xml")):
        return False
    if not content_type.startswith("image/") and head.startswith((b"{", b"[")):
        return False
    return True


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """通过同目录唯一临时文件原子替换落盘，避免并发读到截断文件。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.{uuid4().hex[:8]}.tmp"
    try:
        tmp.write_bytes(data)
        tmp.replace(path)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


def _prune_disk_cache_sync(
    cache_dir: Path, cache_ttl: int, game_cache_ttl: int, now: float
) -> None:
    """清扫缓存目录中已超过对应 TTL 的旧文件及陈旧临时文件。"""
    if not cache_dir.is_dir():
        return
    try:
        entries = list(cache_dir.iterdir())
    except OSError:
        return
    for entry in entries:
        try:
            if not entry.is_file():
                continue
            name = entry.name
            age = now - entry.stat().st_mtime
            if name.endswith(".tmp"):
                if age >= 3600:
                    entry.unlink(missing_ok=True)
                continue
            ttl = (
                game_cache_ttl
                if name.startswith(_GAME_CACHE_PREFIXES)
                and not name.endswith(f"_{_NONE_CACHE_SUFFIX}")
                else cache_ttl
            )
            if age >= ttl:
                entry.unlink(missing_ok=True)
        except OSError:
            continue


_K = TypeVar("_K")
_V = TypeVar("_V")


class _MissingType:
    """区分缓存未命中与显式缓存 None/False 的内部哨兵类型。"""


_MISSING = _MissingType()


class _TTLCache(Generic[_K, _V]):
    """轻量进程内 TTL 缓存，写入超限时优先清理过期项，仍满时淘汰最旧项。"""

    def __init__(self, maxsize: int = 512) -> None:
        self._maxsize = max(1, maxsize)
        self._entries: dict[_K, tuple[float, _V]] = {}

    def get(self, key: _K) -> _V | _MissingType:
        entry = self._entries.get(key)
        if entry is None:
            return _MISSING
        if entry[0] <= time.monotonic():
            self._entries.pop(key, None)
            return _MISSING
        return entry[1]

    def set(self, key: _K, value: _V, ttl: float) -> None:
        now = time.monotonic()
        if key in self._entries:
            del self._entries[key]
        elif len(self._entries) >= self._maxsize:
            expired = [k for k, (exp, _) in self._entries.items() if exp <= now]
            for k in expired:
                self._entries.pop(k, None)
            if len(self._entries) >= self._maxsize:
                self._entries.pop(next(iter(self._entries)), None)
        self._entries[key] = (now + ttl, value)


class SteamAPIUnavailable(Exception):
    """Steam Web API 请求全部失败或返回异常响应结构。"""


def _parse_player_summary(raw: dict[str, Any]) -> PlayerSummary | None:
    """将单条 Steam Web API 玩家字典解析为强类型 PlayerSummary。"""
    steam_id = raw.get("steamid")
    if not isinstance(steam_id, str) or not steam_id:
        return None
    last_logoff = raw.get("lastlogoff")
    game_name = raw.get("gameextrainfo")
    game_id = raw.get("gameid")
    return PlayerSummary(
        steam_id=steam_id,
        persona_name=str(raw.get("personaname") or steam_id),
        avatar_full=str(raw.get("avatarfull") or ""),
        avatar_hash=str(raw.get("avatarhash") or ""),
        persona_state=int(raw.get("personastate") or 0),
        last_logoff=int(last_logoff) if isinstance(last_logoff, int) else None,
        game_name=str(game_name) if isinstance(game_name, str) and game_name else None,
        game_id=str(game_id) if isinstance(game_id, str) and game_id else None,
    )


def _extract_profile_description(html: str) -> str:
    match = re.search(
        r'<div class="profile_summary">(.*?)</div>', html, re.DOTALL | re.MULTILINE
    )
    if match is None:
        return "No information given."
    text = re.sub(r"<br\s*/?>", "\n", match.group(1))
    text = text.replace("\t", "")
    text = re.sub(r"ː.*?ː", "", text)
    text = unescape(re.sub(r"<.*?>", "", text)).strip()
    return text or "No information given."


def _parse_cents(raw: object) -> int | None:
    """解析 Steam 商店返回的分单位价格（兼容 int 与数字字符串）。"""
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw if raw >= 0 else None
    if isinstance(raw, str):
        cleaned = raw.strip()
        if cleaned.isascii() and cleaned.isdecimal():
            return int(cleaned)
    return None


def _normalize_price_text(raw: object) -> str | None:
    """规整化 Steam 价格文案（去除货币符号后的多余空格）。"""
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned:
        return None
    return re.sub(r"([¥￥])\s+", r"\1", cleaned)


def _parse_itad_price_amount(raw: object) -> float | None:
    """从 ITAD price 对象解析人民币元数值。"""
    if not isinstance(raw, dict):
        return None
    amount = raw.get("amount")
    if isinstance(amount, (int, float)) and not isinstance(amount, bool):
        return float(amount) if amount >= 0 else None
    amount_int = raw.get("amountInt")
    if (
        isinstance(amount_int, int)
        and not isinstance(amount_int, bool)
        and amount_int >= 0
    ):
        return amount_int / 100.0
    return None


def _parse_iso_timestamp(raw: object) -> int | None:
    """解析 ISO-8601 时间字符串为 Unix 秒级时间戳。"""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int(dt.timestamp())


def _extract_store_features(categories: object) -> tuple[str, ...]:
    """从 appdetails.categories 提取精炼核心属性标签。"""
    if not isinstance(categories, list):
        return ()
    descs = [
        str(item.get("description") or "").strip()
        for item in categories
        if isinstance(item, dict) and item.get("description")
    ]
    lowered = [d.casefold() for d in descs]
    features: list[str] = []
    if any(
        any(kw in text for kw in ("合作", "多人", "co-op", "multi-player"))
        for text in lowered
    ):
        features.append("多人/合作")
    elif any("单人" in text or "single-player" in text for text in lowered):
        features.append("单人")
    if any(
        any(kw in text for kw in ("控制器", "手柄", "controller")) for text in lowered
    ):
        features.append("手柄支持")
    if any("创意工坊" in text or "workshop" in text for text in lowered):
        features.append("创意工坊")
    return tuple(features)


def _clean_short_description(raw: object, *, limit: int = 96) -> str:
    """清理商店简介中的 HTML 标签与多余空白，并按字数上限自然截断。"""
    if not isinstance(raw, str) or not raw.strip():
        return ""
    cleaned = unescape(re.sub(r"<[^>]+>", "", raw))
    cleaned = " ".join(cleaned.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 1].rstrip("，。、；：,. ") + "…"


def _parse_review_summary(
    raw: object,
) -> tuple[int | None, int | None, str | None]:
    """解析 IStoreBrowseService 的单条评测摘要，返回 (好评率, 评测数, 等级文案)。"""
    if not isinstance(raw, dict):
        return None, None, None
    count = raw.get("review_count")
    percent = raw.get("percent_positive")
    label = raw.get("review_score_label")
    if (
        not isinstance(count, int)
        or isinstance(count, bool)
        or count <= 0
        or not isinstance(percent, int)
        or isinstance(percent, bool)
    ):
        return None, None, None
    label_text = label.strip() if isinstance(label, str) and label.strip() else None
    return percent, count, label_text


class SteamAPIClient:
    """Steam Web API、社区主页解析与图片缓存客户端（复用单个异步 HTTP 连接池）。"""

    MAX_BATCH = 100

    def __init__(
        self,
        api_keys: Sequence[str] | str,
        *,
        cache_dir: Path | None = None,
        proxy: str | None = None,
        max_retries: int = _API_MAX_RETRIES,
        batch_delay: float = _API_BATCH_DELAY,
        retry_delay: float = _API_RETRY_DELAY,
        cache_ttl: int = _DEFAULT_CACHE_TTL,
        game_cache_ttl: int | None = None,
        itad_api_key: str | None = None,
    ) -> None:
        raw_keys = [api_keys] if isinstance(api_keys, str) else list(api_keys)
        self._api_keys = [cleaned for key in raw_keys if (cleaned := key.strip())]
        self._cache_dir = cache_dir
        self._proxy = proxy.strip() or None if isinstance(proxy, str) else None
        self._max_retries = max_retries
        self._batch_delay = batch_delay
        self._retry_delay = retry_delay
        self._cache_ttl = cache_ttl
        self._game_cache_ttl = (
            cache_ttl * _GAME_CACHE_TTL_MULTIPLIER
            if game_cache_ttl is None
            else game_cache_ttl
        )
        self._itad_api_key = (
            itad_api_key.strip() or None if isinstance(itad_api_key, str) else None
        )
        self._http: httpx.AsyncClient | None = None
        # Web API 轮询与图片/商店素材并发池分开，避免批量轮询拥塞交互出图。
        self._asset_semaphore = asyncio.Semaphore(_MAX_ASSET_CONCURRENCY)
        self._web_api_semaphore = asyncio.Semaphore(_MAX_ASSET_CONCURRENCY)
        self._last_disk_prune = time.monotonic()
        self._store_app_cache: _TTLCache[str, StoreAppInfo | None] = _TTLCache(
            maxsize=512
        )
        self._perfect_game_cache: _TTLCache[tuple[str, str], bool] = _TTLCache(
            maxsize=2048
        )
        self._itad_uuid_cache: _TTLCache[str, str | None] = _TTLCache(maxsize=1024)
        self._itad_history_cache: _TTLCache[str, StorePriceHistory | None] = _TTLCache(
            maxsize=512
        )
        self._wiki_search_cache: _TTLCache[str, str | None] = _TTLCache(maxsize=512)
        self._default_avatar = (ICONS_DIR / "unknown_avatar.jpg").read_bytes()
        self._default_achievement = (
            ICONS_DIR / "default_achievement_image.png"
        ).read_bytes()
        self._default_header = (ICONS_DIR / "default_header_image.jpg").read_bytes()

    def _get_http(self) -> httpx.AsyncClient:
        if self._http is None or self._http.is_closed:
            self._http = httpx.AsyncClient(
                proxy=self._proxy,
                follow_redirects=True,
                timeout=_DEFAULT_TIMEOUT,
            )
        return self._http

    async def aclose(self) -> None:
        """关闭复用的异步 HTTP 连接池。"""
        if self._http is not None and not self._http.is_closed:
            await self._http.aclose()
        self._http = None

    async def get_player_summaries(
        self, steam_ids: Sequence[str]
    ) -> list[PlayerSummary]:
        """批量获取多个 Steam 玩家状态，支持自动分批、瞬时故障重试与 Key 轮换。"""
        if not steam_ids:
            return []

        if len(steam_ids) > self.MAX_BATCH:
            combined: list[PlayerSummary] = []
            for idx in range(0, len(steam_ids), self.MAX_BATCH):
                if idx > 0 and self._batch_delay > 0:
                    await asyncio.sleep(self._batch_delay)
                batch = await self.get_player_summaries(
                    steam_ids[idx : idx + self.MAX_BATCH]
                )
                combined.extend(batch)
            return combined

        payload = await self._request_web_api_with_retry(
            STEAM_SUMMARIES_URL, {"steamids": ",".join(steam_ids)}
        )
        if payload is None:
            logger.warning("所有 Steam API Key 均未能获取玩家信息")
            return []

        raw_players = payload.get("response", {}).get("players", [])
        if not isinstance(raw_players, list):
            return []
        result: list[PlayerSummary] = []
        for raw in raw_players:
            if isinstance(raw, dict):
                parsed = _parse_player_summary(raw)
                if parsed is not None:
                    result.append(parsed)
        return result

    async def lookup_player(self, steam_id: str) -> PlayerSummary | None:
        """单查校验指定 Steam ID，不做重试以避免阻塞交互命令。

        Returns:
            查到的玩家摘要；Steam 确认无此账号时返回 ``None``。

        Raises:
            SteamAPIUnavailable: 所有 API Key 均未拿到合法响应。
        """
        payload = await self._request_web_api_with_retry(
            STEAM_SUMMARIES_URL, {"steamids": steam_id}, max_retries=0
        )
        if not isinstance(payload, dict):
            raise SteamAPIUnavailable("Steam API 暂时不可用")
        response_body = payload.get("response")
        if not isinstance(response_body, dict):
            raise SteamAPIUnavailable("Steam API 返回结构异常")
        raw_players = response_body.get("players")
        if not isinstance(raw_players, list):
            raise SteamAPIUnavailable("Steam API 缺少 players 列表")
        for raw in raw_players:
            if isinstance(raw, dict):
                parsed = _parse_player_summary(raw)
                if parsed is not None:
                    return parsed
        return None

    async def get_owned_games(self, steam_id: str) -> list[OwnedGame] | None:
        """获取指定 Steam 账号的公开已拥有游戏列表（含玩过的免费游戏）。

        Returns:
            公开游戏列表（0 款时为 ``[]``）；账号未公开游戏详情时返回 ``None``。

        Raises:
            SteamAPIUnavailable: 所有 API Key 均未拿到合法响应。
        """
        payload = await self._request_web_api_with_retry(
            STEAM_OWNED_GAMES_URL,
            {
                "steamid": steam_id,
                "include_appinfo": "1",
                "include_played_free_games": "1",
                "format": "json",
            },
            semaphore=self._web_api_semaphore,
        )
        if not isinstance(payload, dict):
            raise SteamAPIUnavailable("Steam API 暂时不可用")
        body = payload.get("response")
        if not isinstance(body, dict):
            raise SteamAPIUnavailable("Steam API 返回结构异常")
        raw_games = body.get("games")
        if isinstance(raw_games, list):
            games: list[OwnedGame] = []
            for raw in raw_games:
                if not isinstance(raw, dict):
                    continue
                raw_appid = raw.get("appid")
                if raw_appid is None:
                    continue
                app_id = str(raw_appid).strip()
                if not app_id:
                    continue
                raw_playtime = raw.get("playtime_forever")
                playtime_forever = (
                    raw_playtime
                    if isinstance(raw_playtime, int)
                    and not isinstance(raw_playtime, bool)
                    and raw_playtime > 0
                    else 0
                )
                games.append(
                    OwnedGame(
                        app_id=app_id,
                        name=str(raw.get("name") or app_id),
                        playtime_forever=playtime_forever,
                    )
                )
            return games
        # 公开且确实拥有 0 款游戏时 Steam 返回 {"game_count": 0}，私密库则返回空 dict。
        if body.get("game_count") == 0:
            return []
        return None

    async def get_perfect_game_ids(
        self, steam_id: str, app_ids: Sequence[str]
    ) -> set[str]:
        """批量查询指定游戏中的全成就（完美）AppID 集合，带进程内短缓存；失败降级为空集。"""
        cleaned_ids = list(
            dict.fromkeys(
                cleaned
                for raw_id in app_ids
                if (cleaned := raw_id.strip())
                and cleaned.isascii()
                and cleaned.isdecimal()
            )
        )
        if not cleaned_ids:
            return set()

        perfect_ids: set[str] = set()
        uncached: list[str] = []
        for app_id in cleaned_ids:
            cached = self._perfect_game_cache.get((steam_id, app_id))
            if not isinstance(cached, _MissingType):
                if cached:
                    perfect_ids.add(app_id)
            else:
                uncached.append(app_id)

        if not uncached:
            return perfect_ids

        async def _fetch_batch(batch: Sequence[str]) -> set[str]:
            params: dict[str, str] = {
                "steamid": steam_id,
                "language": "english",
                "max_achievements": _ACHIEVEMENTS_MAX_PER_GAME,
            }
            for idx, app_id in enumerate(batch):
                params[f"appids[{idx}]"] = app_id

            payload = await self._request_web_api_with_retry(
                STEAM_TOP_ACHIEVEMENTS_URL,
                params,
                max_retries=0,
                semaphore=self._web_api_semaphore,
            )
            if not isinstance(payload, dict):
                return set()
            body = payload.get("response")
            if not isinstance(body, dict):
                return set()
            raw_games = body.get("games")
            if not isinstance(raw_games, list):
                return set()

            batch_perfect: set[str] = set()
            for entry in raw_games:
                if not isinstance(entry, dict):
                    continue
                raw_appid = entry.get("appid")
                if raw_appid is None:
                    continue
                app_id = str(raw_appid).strip()
                total = entry.get("total_achievements")
                achievements = entry.get("achievements")
                if (
                    app_id
                    and isinstance(total, int)
                    and not isinstance(total, bool)
                    and total > 0
                    and isinstance(achievements, list)
                    and len(achievements) >= total
                ):
                    batch_perfect.add(app_id)

            for app_id in batch:
                self._perfect_game_cache.set(
                    (steam_id, app_id),
                    app_id in batch_perfect,
                    _PERFECT_GAME_TTL,
                )
            return batch_perfect

        batches = [
            uncached[idx : idx + _ACHIEVEMENTS_BATCH_SIZE]
            for idx in range(0, len(uncached), _ACHIEVEMENTS_BATCH_SIZE)
        ]
        results = await asyncio.gather(
            *(_fetch_batch(batch) for batch in batches),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, set):
                perfect_ids.update(result)
            else:
                logger.debug(
                    f"批量查询 Steam 账号 {steam_id} 全成就信息异常: {result!r}"
                )
        return perfect_ids

    async def fetch_store_app_info(self, app_id: str) -> StoreAppInfo | None:
        """查询 Steam 商店 appdetails 获取应用类型、官方中文名与国区价格（带进程内短缓存）。"""
        cleaned = app_id.strip()
        if not cleaned or not (cleaned.isascii() and cleaned.isdecimal()):
            return None

        cached = self._store_app_cache.get(cleaned)
        if not isinstance(cached, _MissingType):
            return cached

        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(
                    STEAM_STORE_APPDETAILS_URL,
                    params={"appids": cleaned, "cc": "cn", "l": "schinese"},
                )
            if response.status_code != 200:
                self._store_app_cache.set(cleaned, None, _STORE_INFO_FAIL_TTL)
                return None
            payload = response.json()
        except Exception as exc:
            logger.debug(f"查询 Steam 商店应用 {cleaned} 信息失败: {exc!r}")
            self._store_app_cache.set(cleaned, None, _STORE_INFO_FAIL_TTL)
            return None

        entry = payload.get(cleaned) if isinstance(payload, dict) else None
        data = (
            entry.get("data")
            if isinstance(entry, dict) and entry.get("success") is True
            else None
        )
        if not isinstance(data, dict):
            self._store_app_cache.set(cleaned, None, _STORE_INFO_FAIL_TTL)
            return None

        raw_type = data.get("type")
        app_type = (
            raw_type.strip().lower()
            if isinstance(raw_type, str) and raw_type.strip()
            else None
        )
        raw_name = data.get("name")
        name = (
            raw_name.strip() if isinstance(raw_name, str) and raw_name.strip() else None
        )
        is_free = bool(data.get("is_free", False))

        discount_percent = 0
        initial_price: str | None = None
        final_price: str | None = None
        price_overview = data.get("price_overview")
        if isinstance(price_overview, dict):
            raw_discount = price_overview.get("discount_percent")
            if isinstance(raw_discount, int):
                discount_percent = max(0, raw_discount)
            raw_initial = price_overview.get("initial_formatted")
            if isinstance(raw_initial, str) and raw_initial.strip():
                initial_price = raw_initial.strip()
            raw_final = price_overview.get("final_formatted")
            if isinstance(raw_final, str) and raw_final.strip():
                final_price = raw_final.strip()

        info = StoreAppInfo(
            app_id=cleaned,
            app_type=app_type,
            name=name,
            is_free=is_free,
            discount_percent=discount_percent,
            initial_price=initial_price,
            final_price=final_price,
        )
        self._store_app_cache.set(cleaned, info, _STORE_INFO_TTL)
        return info

    async def search_store_game(self, term: str) -> str | None:
        """按游戏名检索 Steam 商店，优先官方精确名匹配，空结果时走中文维基/Wikidata P1733 兜底。

        Raises:
            SteamAPIUnavailable: Steam 商店搜索接口网络异常、非 200 或返回非法 JSON。
        """
        cleaned = " ".join(term.split())
        if not cleaned:
            return None
        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(
                    STEAM_STORE_SEARCH_URL,
                    params={"term": cleaned, "l": "schinese", "cc": "cn"},
                )
            if response.status_code != 200:
                raise SteamAPIUnavailable(
                    f"Steam 商店搜索返回异常状态码 {response.status_code}"
                )
            payload = response.json()
        except SteamAPIUnavailable:
            raise
        except Exception as exc:
            raise SteamAPIUnavailable(f"请求 Steam 商店搜索失败: {exc!r}") from exc

        if not isinstance(payload, dict):
            raise SteamAPIUnavailable("Steam 商店搜索返回结构异常")

        normalized_query = cleaned.casefold()
        first_app_id: str | None = None
        items = payload.get("items")
        if isinstance(items, list):
            for item in items:
                if not isinstance(item, dict) or item.get("type") != "app":
                    continue
                raw_id = item.get("id")
                if isinstance(raw_id, bool) or raw_id is None:
                    continue
                app_id = str(raw_id).strip()
                if not (app_id.isascii() and app_id.isdecimal() and int(app_id) > 0):
                    continue
                raw_name = item.get("name")
                if (
                    isinstance(raw_name, str)
                    and " ".join(raw_name.split()).casefold() == normalized_query
                ):
                    return app_id
                if first_app_id is None:
                    first_app_id = app_id

        if first_app_id is not None:
            return first_app_id
        return await self._search_wikidata_steam_app_id(cleaned)

    async def _search_wikidata_steam_app_id(self, cleaned: str) -> str | None:
        """经中文维基搜索词条 QID 再查 Wikidata P1733（Steam AppID）；任何异常静默返回 None。"""
        cache_key = cleaned.casefold()
        cached = self._wiki_search_cache.get(cache_key)
        if not isinstance(cached, _MissingType):
            return cached

        headers = {"User-Agent": _WIKI_USER_AGENT}
        try:
            async with self._asset_semaphore:
                wiki_resp = await self._get_http().get(
                    ZH_WIKIPEDIA_API_URL,
                    params={
                        "action": "query",
                        "generator": "search",
                        "gsrsearch": cleaned,
                        "gsrlimit": "5",
                        "prop": "pageprops",
                        "ppprop": "wikibase_item",
                        "format": "json",
                    },
                    headers=headers,
                )
            if wiki_resp.status_code != 200 or not wiki_resp.content:
                self._wiki_search_cache.set(cache_key, None, _WIKI_SEARCH_FAIL_TTL)
                return None
            wiki_payload = wiki_resp.json()
        except Exception as exc:
            logger.debug(f"中文维基兜底搜索({cleaned})失败: {exc!r}")
            self._wiki_search_cache.set(cache_key, None, _WIKI_SEARCH_FAIL_TTL)
            return None

        raw_pages = (
            wiki_payload.get("query", {}).get("pages")
            if isinstance(wiki_payload, dict)
            and isinstance(wiki_payload.get("query"), dict)
            else None
        )
        page_entries: list[dict[str, Any]] = []
        if isinstance(raw_pages, dict):
            page_entries = [p for p in raw_pages.values() if isinstance(p, dict)]
        elif isinstance(raw_pages, list):
            page_entries = [p for p in raw_pages if isinstance(p, dict)]

        page_entries.sort(
            key=lambda p: (
                p["index"]
                if isinstance(p.get("index"), int)
                and not isinstance(p.get("index"), bool)
                else 999999
            )
        )
        qids: list[str] = []
        for page in page_entries:
            props = page.get("pageprops")
            qid = props.get("wikibase_item") if isinstance(props, dict) else None
            if (
                isinstance(qid, str)
                and (stripped := qid.strip())
                and stripped not in qids
            ):
                qids.append(stripped)
        if not qids:
            self._wiki_search_cache.set(cache_key, None, _WIKI_SEARCH_FAIL_TTL)
            return None

        try:
            async with self._asset_semaphore:
                wd_resp = await self._get_http().get(
                    WIKIDATA_API_URL,
                    params={
                        "action": "wbgetentities",
                        "ids": "|".join(qids),
                        "props": "claims",
                        "format": "json",
                    },
                    headers=headers,
                )
            if wd_resp.status_code != 200 or not wd_resp.content:
                self._wiki_search_cache.set(cache_key, None, _WIKI_SEARCH_FAIL_TTL)
                return None
            wd_payload = wd_resp.json()
        except Exception as exc:
            logger.debug(f"Wikidata P1733 兜底查询({qids})失败: {exc!r}")
            self._wiki_search_cache.set(cache_key, None, _WIKI_SEARCH_FAIL_TTL)
            return None

        entities = wd_payload.get("entities") if isinstance(wd_payload, dict) else None
        if isinstance(entities, dict):
            for qid in qids:
                entity = entities.get(qid)
                claims = entity.get("claims") if isinstance(entity, dict) else None
                p1733 = claims.get("P1733") if isinstance(claims, dict) else None
                if not isinstance(p1733, list):
                    continue
                ranked_claims = sorted(
                    (
                        c
                        for c in p1733
                        if isinstance(c, dict) and c.get("rank") != "deprecated"
                    ),
                    key=lambda c: 0 if c.get("rank") == "preferred" else 1,
                )
                for claim in ranked_claims:
                    mainsnak = claim.get("mainsnak")
                    datavalue = (
                        mainsnak.get("datavalue")
                        if isinstance(mainsnak, dict)
                        else None
                    )
                    raw_val = (
                        datavalue.get("value") if isinstance(datavalue, dict) else None
                    )
                    if isinstance(raw_val, bool) or raw_val is None:
                        continue
                    candidate = str(raw_val).strip()
                    if (
                        candidate.isascii()
                        and candidate.isdecimal()
                        and int(candidate) > 0
                    ):
                        self._wiki_search_cache.set(
                            cache_key, candidate, _WIKI_SEARCH_TTL
                        )
                        return candidate

        self._wiki_search_cache.set(cache_key, None, _WIKI_SEARCH_FAIL_TTL)
        return None

    async def _fetch_appdetails_raw(self, app_id: str) -> dict[str, Any] | None:
        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(
                    STEAM_STORE_APPDETAILS_URL,
                    params={"appids": app_id, "cc": "cn", "l": "schinese"},
                )
            if response.status_code != 200:
                return None
            payload = response.json()
        except Exception as exc:
            logger.debug(f"请求 Steam appdetails({app_id}) 失败: {exc!r}")
            return None

        entry = payload.get(app_id) if isinstance(payload, dict) else None
        if isinstance(entry, dict) and entry.get("success") is True:
            data = entry.get("data")
            if isinstance(data, dict):
                return data
        return None

    async def _fetch_store_browse_item(self, app_id: str) -> dict[str, Any] | None:
        query_payload = {
            "ids": [{"appid": int(app_id)}],
            "context": {"language": "schinese", "country_code": "CN"},
            "data_request": {"include_reviews": True, "include_basic_info": True},
        }
        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(
                    STEAM_STORE_BROWSE_URL,
                    params={"input_json": json.dumps(query_payload)},
                )
            if response.status_code != 200:
                return None
            payload = response.json()
        except Exception as exc:
            logger.debug(f"请求 Steam IStoreBrowseService({app_id}) 失败: {exc!r}")
            return None

        items = (
            payload.get("response", {}).get("store_items")
            if isinstance(payload, dict) and isinstance(payload.get("response"), dict)
            else None
        )
        if isinstance(items, list) and items and isinstance(items[0], dict):
            return items[0]
        return None

    async def _fetch_current_players(self, app_id: str) -> int | None:
        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(
                    STEAM_CURRENT_PLAYERS_URL,
                    params={"appid": app_id},
                )
            if response.status_code != 200:
                return None
            payload = response.json()
        except Exception as exc:
            logger.debug(f"请求 Steam 当前在线人数({app_id}) 失败: {exc!r}")
            return None

        body = payload.get("response") if isinstance(payload, dict) else None
        if not isinstance(body, dict) or body.get("result") != 1:
            return None
        count = body.get("player_count")
        if isinstance(count, int) and not isinstance(count, bool) and count >= 0:
            return count
        return None

    async def _lookup_itad_uuid(self, app_id: str, api_key: str) -> str | None:
        """按 Steam AppID 解析 ITAD 游戏 UUID（带长 TTL 进程内缓存）。"""
        cached = self._itad_uuid_cache.get(app_id)
        if not isinstance(cached, _MissingType):
            return cached

        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(
                    ITAD_LOOKUP_URL,
                    params={"appid": app_id, "key": api_key},
                )
            if response.status_code != 200:
                self._itad_uuid_cache.set(app_id, None, _ITAD_UUID_FAIL_TTL)
                return None
            payload = response.json()
        except Exception as exc:
            logger.debug(f"请求 ITAD lookup({app_id}) 失败: {exc!r}")
            self._itad_uuid_cache.set(app_id, None, _ITAD_UUID_FAIL_TTL)
            return None

        game = (
            payload.get("game")
            if isinstance(payload, dict) and payload.get("found") is True
            else None
        )
        uuid = game.get("id") if isinstance(game, dict) else None
        if isinstance(uuid, str) and uuid.strip():
            cleaned_uuid = uuid.strip()
            self._itad_uuid_cache.set(app_id, cleaned_uuid, _ITAD_UUID_TTL)
            return cleaned_uuid

        self._itad_uuid_cache.set(app_id, None, _ITAD_UUID_FAIL_TTL)
        return None

    async def _fetch_itad_price_history(self, app_id: str) -> StorePriceHistory | None:
        """查询可选 ITAD Steam 国区史低与近 1 年价格变动；失败或 429 静默返回 None。"""
        api_key = self._itad_api_key
        if not api_key:
            return None

        cached = self._itad_history_cache.get(app_id)
        if not isinstance(cached, _MissingType):
            return cached

        uuid = await self._lookup_itad_uuid(app_id, api_key)
        if uuid is None:
            return None

        since_iso = (datetime.now(UTC) - timedelta(days=365)).strftime(
            "%Y-%m-%dT%H:%M:%SZ"
        )

        async def _get_overview() -> dict[str, Any] | None:
            try:
                async with self._asset_semaphore:
                    resp = await self._get_http().post(
                        ITAD_OVERVIEW_URL,
                        params={
                            "country": "CN",
                            "shops": _ITAD_STEAM_SHOP_ID,
                            "key": api_key,
                        },
                        json=[uuid],
                    )
                if resp.status_code != 200:
                    return None
                data = resp.json()
                return data if isinstance(data, dict) else None
            except Exception as exc:
                logger.debug(f"请求 ITAD overview({app_id}) 失败: {exc!r}")
                return None

        async def _get_history() -> list[Any] | None:
            try:
                async with self._asset_semaphore:
                    resp = await self._get_http().get(
                        ITAD_HISTORY_URL,
                        params={
                            "id": uuid,
                            "country": "CN",
                            "shops": _ITAD_STEAM_SHOP_ID,
                            "since": since_iso,
                            "key": api_key,
                        },
                    )
                if resp.status_code != 200:
                    return None
                data = resp.json()
                return data if isinstance(data, list) else None
            except Exception as exc:
                logger.debug(f"请求 ITAD history({app_id}) 失败: {exc!r}")
                return None

        overview_payload, history_payload = await asyncio.gather(
            _get_overview(),
            _get_history(),
        )

        lowest_price: float | None = None
        lowest_timestamp: int | None = None
        regular_price: float | None = None

        if isinstance(overview_payload, dict):
            raw_prices = overview_payload.get("prices")
            if isinstance(raw_prices, list) and raw_prices:
                entry = next(
                    (
                        item
                        for item in raw_prices
                        if isinstance(item, dict) and item.get("id") == uuid
                    ),
                    raw_prices[0] if isinstance(raw_prices[0], dict) else None,
                )
                if isinstance(entry, dict):
                    current = entry.get("current")
                    if isinstance(current, dict):
                        regular_price = _parse_itad_price_amount(current.get("regular"))
                    lowest = entry.get("lowest")
                    if isinstance(lowest, dict):
                        lowest_price = _parse_itad_price_amount(lowest.get("price"))
                        lowest_timestamp = _parse_iso_timestamp(lowest.get("timestamp"))
                        if regular_price is None:
                            regular_price = _parse_itad_price_amount(
                                lowest.get("regular")
                            )

        by_ts: dict[int, float] = {}
        if isinstance(history_payload, list):
            for entry in history_payload:
                if not isinstance(entry, dict):
                    continue
                deal = entry.get("deal")
                if not isinstance(deal, dict):
                    continue
                ts = _parse_iso_timestamp(entry.get("timestamp"))
                price_val = _parse_itad_price_amount(deal.get("price"))
                if ts is not None and price_val is not None:
                    by_ts[ts] = price_val
                if regular_price is None:
                    regular_price = _parse_itad_price_amount(deal.get("regular"))

        points = tuple(
            PriceHistoryPoint(timestamp=ts, price=price_val)
            for ts, price_val in sorted(by_ts.items())
        )
        if lowest_price is None and not points:
            self._itad_history_cache.set(app_id, None, _ITAD_PRICE_FAIL_TTL)
            return None

        history = StorePriceHistory(
            lowest_price=lowest_price,
            lowest_timestamp=lowest_timestamp,
            regular_price=regular_price,
            points=points,
        )
        self._itad_history_cache.set(app_id, history, _ITAD_PRICE_TTL)
        return history

    async def fetch_store_game_detail(self, app_id: str) -> StoreGameDetail | None:
        """并发聚合 Steam 商店详情、评测、实时在线与可选 ITAD 国区史低数据。"""
        cleaned = app_id.strip()
        if not (cleaned and cleaned.isascii() and cleaned.isdecimal()):
            return None

        appdetails, browse_item, current_players, price_history = await asyncio.gather(
            self._fetch_appdetails_raw(cleaned),
            self._fetch_store_browse_item(cleaned),
            self._fetch_current_players(cleaned),
            self._fetch_itad_price_history(cleaned),
        )

        browse_name = (
            str(browse_item.get("name") or "").strip()
            if isinstance(browse_item, dict)
            else ""
        )
        if appdetails is None and not browse_name:
            return None

        name = (
            str(appdetails.get("name") or "").strip()
            if appdetails is not None and appdetails.get("name")
            else browse_name or cleaned
        )

        developer: str | None = None
        if appdetails is not None:
            raw_devs = appdetails.get("developers")
            if isinstance(raw_devs, list):
                developer = next(
                    (d.strip() for d in raw_devs if isinstance(d, str) and d.strip()),
                    None,
                )
        if developer is None and isinstance(browse_item, dict):
            basic = browse_item.get("basic_info")
            raw_devs = basic.get("developers") if isinstance(basic, dict) else None
            if isinstance(raw_devs, list):
                developer = next(
                    (
                        str(d.get("name")).strip()
                        for d in raw_devs
                        if isinstance(d, dict) and str(d.get("name") or "").strip()
                    ),
                    None,
                )

        release_date: str | None = None
        coming_soon = False
        if appdetails is not None and isinstance(appdetails.get("release_date"), dict):
            rel = appdetails["release_date"]
            coming_soon = bool(rel.get("coming_soon", False))
            raw_date = rel.get("date")
            if isinstance(raw_date, str) and raw_date.strip():
                release_date = raw_date.strip()

        is_free = bool(
            (appdetails is not None and appdetails.get("is_free"))
            or (isinstance(browse_item, dict) and browse_item.get("is_free"))
        )

        discount_percent = 0
        initial_price: str | None = None
        final_price: str | None = None
        initial_price_cents: int | None = None
        final_price_cents: int | None = None
        discount_end_timestamp: int | None = None

        # 优先采用 IStoreBrowseService 的最新国区购买项（含折扣截止时间），缺失时回退 appdetails。
        purchase_opt = (
            browse_item.get("best_purchase_option")
            if isinstance(browse_item, dict)
            else None
        )
        if isinstance(purchase_opt, dict):
            raw_pct = purchase_opt.get("discount_pct")
            if isinstance(raw_pct, int) and not isinstance(raw_pct, bool):
                discount_percent = max(0, raw_pct)
            initial_price_cents = _parse_cents(
                purchase_opt.get("original_price_in_cents")
            )
            final_price_cents = _parse_cents(purchase_opt.get("final_price_in_cents"))
            initial_price = _normalize_price_text(
                purchase_opt.get("formatted_original_price")
            )
            final_price = _normalize_price_text(
                purchase_opt.get("formatted_final_price")
            )
            if final_price is None and final_price_cents is not None:
                final_price = f"¥{final_price_cents / 100:.2f}"
            if initial_price is None and initial_price_cents is not None:
                initial_price = f"¥{initial_price_cents / 100:.2f}"
            active_discounts = purchase_opt.get("active_discounts")
            if (
                isinstance(active_discounts, list)
                and active_discounts
                and isinstance(active_discounts[0], dict)
            ):
                raw_end = active_discounts[0].get("discount_end_date")
                if (
                    isinstance(raw_end, int)
                    and not isinstance(raw_end, bool)
                    and raw_end > 0
                ):
                    discount_end_timestamp = raw_end

        if (
            final_price is None
            and appdetails is not None
            and isinstance(appdetails.get("price_overview"), dict)
        ):
            overview = appdetails["price_overview"]
            raw_pct = overview.get("discount_percent")
            if isinstance(raw_pct, int) and not isinstance(raw_pct, bool):
                discount_percent = max(0, raw_pct)
            initial_price_cents = _parse_cents(overview.get("initial"))
            final_price_cents = _parse_cents(overview.get("final"))
            initial_price = _normalize_price_text(overview.get("initial_formatted"))
            final_price = _normalize_price_text(overview.get("final_formatted"))
            if final_price is None and final_price_cents is not None:
                final_price = f"¥{final_price_cents / 100:.2f}"
            if initial_price is None and initial_price_cents is not None:
                initial_price = f"¥{initial_price_cents / 100:.2f}"

        langs = (
            str(appdetails.get("supported_languages") or "")
            if appdetails is not None
            else ""
        )
        supports_schinese = "简体中文" in langs or "Simplified Chinese" in langs
        features = (
            _extract_store_features(appdetails.get("categories"))
            if appdetails is not None
            else ()
        )
        genres: tuple[str, ...] = ()
        if appdetails is not None and isinstance(appdetails.get("genres"), list):
            seen_genres: list[str] = []
            for g in appdetails["genres"]:
                if not isinstance(g, dict):
                    continue
                desc = str(g.get("description") or "").strip()
                if desc and desc not in seen_genres:
                    seen_genres.append(desc)
                if len(seen_genres) >= 4:
                    break
            genres = tuple(seen_genres)

        short_description = (
            _clean_short_description(appdetails.get("short_description"))
            if appdetails is not None
            else ""
        )

        reviews = browse_item.get("reviews") if isinstance(browse_item, dict) else None
        review_percent, review_count, review_label = _parse_review_summary(
            reviews.get("summary_filtered") if isinstance(reviews, dict) else None
        )
        schinese_percent, schinese_count, _ = _parse_review_summary(
            reviews.get("summary_language_specific")
            if isinstance(reviews, dict)
            else None
        )

        return StoreGameDetail(
            app_id=cleaned,
            name=name,
            developer=developer,
            release_date=release_date,
            coming_soon=coming_soon,
            is_free=is_free,
            discount_percent=discount_percent,
            initial_price=initial_price,
            final_price=final_price,
            initial_price_cents=initial_price_cents,
            final_price_cents=final_price_cents,
            discount_end_timestamp=discount_end_timestamp,
            supports_schinese=supports_schinese,
            features=features,
            genres=genres,
            short_description=short_description,
            current_players=current_players,
            review_percent=review_percent,
            review_count=review_count,
            review_label=review_label,
            schinese_review_percent=schinese_percent,
            schinese_review_count=schinese_count,
            price_history=price_history,
        )

    def _cache_path(self, filename: str) -> Path | None:
        return self._cache_dir / filename if self._cache_dir is not None else None

    async def fetch_avatar(self, player: PlayerSummary) -> bytes:
        """获取玩家头像字节，命中本地缓存时直接读取。"""
        if not player.avatar_full:
            return self._default_avatar
        return await self._fetch_cached(
            player.avatar_full,
            self._default_avatar,
            cache_file=self._cache_path(
                f"avatar_{player.steam_id}_{_safe_cache_token(player.avatar_hash)}.img"
            ),
        )

    async def fetch_scene_avatar(self, scene_key: str, avatar_url: str | None) -> bytes:
        """获取群或频道头像字节，命中本地 TTL 缓存时直接读取，缺失或失败降级为默认头像。"""
        if not avatar_url:
            return self._default_avatar
        digest = sha256(scene_key.encode("utf-8")).hexdigest()[:16]
        return await self._fetch_cached(
            avatar_url,
            self._default_avatar,
            cache_file=self._cache_path(f"scene_avatar_{digest}.img"),
        )

    async def fetch_avatar_frame(self, steam_id: str) -> bytes | None:
        """获取玩家 Steam 头像框字节；无头像框时写入空标记缓存，均受 TTL 约束。"""
        cache_file = self._cache_path(f"avatar_frame_{steam_id}.img")
        none_marker = self._cache_path(f"avatar_frame_{steam_id}_{_NONE_CACHE_SUFFIX}")
        if cache_file is not None:
            cached = await self._read_fresh_cache(cache_file)
            if cached is not None:
                return cached
        if none_marker is not None and await self._is_cache_fresh(
            anyio.Path(none_marker)
        ):
            return None

        account_id = int(steam_id) - STEAM_ID_OFFSET
        if account_id <= 0:
            return None

        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(
                    f"https://steamcommunity.com/miniprofile/{account_id}/json"
                )
            if response.status_code != 200:
                return None
            payload = response.json()
        except Exception as exc:
            logger.debug(f"获取 Steam 用户 {steam_id} 头像框元数据失败: {exc!r}")
            return None

        frame_url = payload.get("avatar_frame") if isinstance(payload, dict) else None
        if not isinstance(frame_url, str) or not frame_url:
            if none_marker is not None:
                await self._write_cache_bytes(none_marker, b"")
            return None

        return await self._fetch_optional(frame_url, cache_file=cache_file)

    async def fetch_game_icon(self, app_id: str) -> bytes | None:
        """获取 Steam 游戏社区图标字节。"""
        cache_file = self._cache_path(f"game_icon_{app_id}.png")
        if cache_file is not None:
            cached = await self._read_fresh_cache(cache_file)
            if cached is not None:
                return cached

        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(
                    f"https://steamcommunity.com/app/{app_id}"
                )
            if response.status_code != 200:
                return None
        except Exception as exc:
            logger.debug(f"获取 Steam 游戏 {app_id} 社区页面失败: {exc!r}")
            return None

        match = re.search(
            r'<div class="apphub_AppIcon"><img src="([^"]+)"', response.text
        )
        if match is None:
            return None
        return await self._fetch_optional(match.group(1), cache_file=cache_file)

    async def fetch_game_background(self, app_id: str) -> bytes | None:
        """获取 Steam 游戏播报背景图，优先 library_hero.jpg，缺失时降级 header.jpg。

        命中的背景图按较长 TTL 磁盘缓存（默认 30 天）；仅当两个来源均明确返回 404 时
        写入常规 TTL 空标记缓存，网络或服务端异常不写空标记以便后续重试。
        """
        return await self._fetch_game_asset(
            app_id, "game_bg", (STEAM_GAME_HERO_URL, STEAM_GAME_HEADER_URL)
        )

    async def fetch_game_header(self, app_id: str) -> bytes | None:
        """获取 Steam 游戏商店横幅封面图（header.jpg），复用长 TTL 磁盘缓存与 404 空标记。"""
        return await self._fetch_game_asset(
            app_id, "game_header", (STEAM_GAME_HEADER_URL,)
        )

    async def fetch_game_portrait(self, app_id: str) -> bytes | None:
        """获取 Steam 游戏 2:3 竖版海报，按简中竖版 -> 通用竖版 -> header.jpg 顺序降级并复用长 TTL 缓存。"""
        return await self._fetch_game_asset(
            app_id,
            "game_portrait",
            (
                STEAM_GAME_PORTRAIT_SC_URL,
                STEAM_GAME_PORTRAIT_URL,
                STEAM_GAME_HEADER_URL,
            ),
        )

    async def _fetch_game_asset(
        self, app_id: str, cache_prefix: str, url_templates: Sequence[str]
    ) -> bytes | None:
        """按候选 URL 顺序拉取游戏静态图片，支持长 TTL 磁盘缓存与全 404 短 TTL 空标记。"""
        cleaned = app_id.strip()
        if not cleaned or not (cleaned.isascii() and cleaned.isdecimal()):
            return None
        cache_file = self._cache_path(f"{cache_prefix}_{cleaned}.jpg")
        none_marker = self._cache_path(f"{cache_prefix}_{cleaned}_{_NONE_CACHE_SUFFIX}")
        if cache_file is not None:
            cached = await self._read_fresh_cache(cache_file, ttl=self._game_cache_ttl)
            if cached is not None:
                return cached
        if none_marker is not None and await self._is_cache_fresh(
            anyio.Path(none_marker)
        ):
            return None

        all_not_found = True
        for url_tpl in url_templates:
            url = url_tpl.format(app_id=cleaned)
            try:
                async with self._asset_semaphore:
                    response = await self._get_http().get(url)
            except Exception as exc:
                logger.debug(f"拉取远程图片失败 {url}: {exc!r}")
                all_not_found = False
                continue

            if response.status_code == 200 and _is_valid_image_response(response):
                if cache_file is not None:
                    await self._write_cache_bytes(cache_file, response.content)
                return response.content
            if response.status_code != 404:
                all_not_found = False

        if all_not_found and none_marker is not None:
            await self._write_cache_bytes(none_marker, b"")
        return None

    async def get_player_profile(self, steam_id: str) -> PlayerProfile:
        """抓取并解析 Steam 个人主页资料与近期游戏数据。"""
        fallback = PlayerProfile(
            player_name="Unknown",
            description="No information given.",
            avatar=self._default_avatar,
        )

        utc_offset = datetime.now(UTC).astimezone().utcoffset()
        utc_offset_seconds = int(utc_offset.total_seconds()) if utc_offset else 0
        headers = {
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
            "Cookie": f"timezoneOffset={utc_offset_seconds},0",
        }

        try:
            response = await self._get_http().get(
                f"https://steamcommunity.com/profiles/{steam_id}",
                headers=headers,
            )
            if response.status_code != 200:
                logger.warning(
                    f"抓取 Steam 主页 {steam_id} 失败，状态码 {response.status_code}"
                )
                return fallback
            html = response.text
        except httpx.RequestError as exc:
            logger.warning(f"抓取 Steam 主页 {steam_id} 网络异常: {exc!r}")
            return fallback

        title_match = re.search(r"<title>Steam 社区 :: (.*?)</title>", html)
        player_name = unescape(title_match.group(1)) if title_match else "Unknown"
        description = _extract_profile_description(html)

        background: bytes | None = None
        bg_match = re.search(r"background-image: url\( \'(.*?)\' \)", html)
        if bg_match:
            bg_url = bg_match.group(1)
            background = await self._fetch_optional(
                bg_url,
                cache_file=self._cache_path(
                    f"background_{steam_id}_{_url_digest(bg_url)}.jpg"
                ),
            )

        avatar = self._default_avatar
        av_match = re.search(r'<link rel="image_src" href="(.*?)"', html)
        if av_match:
            av_url = av_match.group(1)
            avatar = await self._fetch_cached(
                av_url,
                self._default_avatar,
                cache_file=self._cache_path(
                    f"profile_avatar_{steam_id}_{_url_digest(av_url)}.jpg"
                ),
            )

        play_time_match = re.search(
            r'<div class="recentgame_quicklinks recentgame_recentplaytime">\s*<div>(.*?)</div>',
            html,
        )
        recent_2_week = play_time_match.group(1) if play_time_match else None
        games = await self._parse_recent_games(html)

        return PlayerProfile(
            player_name=player_name,
            description=description,
            avatar=avatar,
            background=background,
            recent_2_week_play_time=recent_2_week,
            games=games,
        )

    async def _parse_recent_games(self, html: str) -> list[RecentGame]:
        """解析个人主页 HTML 中的近期游玩列表并并发缓存封面与成就图标。"""
        soup = BeautifulSoup(html, "html.parser")
        games: list[RecentGame] = []

        for game in soup.find_all("div", class_="recent_game"):
            if not isinstance(game, Tag):
                continue
            name_el = game.find("div", class_="game_name")
            game_name = name_el.text.strip() if name_el else ""
            capsule_el = game.find("img", class_="game_capsule")
            image_url = (
                str(capsule_el["src"])
                if isinstance(capsule_el, Tag) and capsule_el.has_attr("src")
                else ""
            )

            image_parts = image_url.split("/")
            header_cache = (
                self._cache_path(f"header_{image_parts[-2]}.jpg")
                if len(image_parts) >= 2
                else None
            )
            game_image = (
                await self._fetch_cached(
                    image_url, self._default_header, cache_file=header_cache
                )
                if image_url
                else self._default_header
            )

            details_el = game.find("div", class_="game_info_details")
            details_text = details_el.text.strip() if details_el else ""
            play_time_match = re.search(r"总时数\s*(.*?)\s*小时", details_text)
            play_time = play_time_match.group(1) if play_time_match else ""
            last_played_match = re.search(r"最后运行日期：(.*) 日", details_text)
            last_played = (
                f"最后运行日期：{last_played_match.group(1)} 日"
                if last_played_match is not None
                else "当前正在游戏"
            )

            ach_specs: list[tuple[str, str]] = []
            for ach in game.find_all("div", class_="game_info_achievement"):
                if not isinstance(ach, Tag):
                    continue
                classes = ach.get("class")
                if isinstance(classes, list) and "plus_more" in classes:
                    continue
                img_el = ach.find("img")
                ach_url = (
                    str(img_el["src"])
                    if isinstance(img_el, Tag) and img_el.has_attr("src")
                    else ""
                )
                ach_specs.append((str(ach.get("data-tooltip-text", "")), ach_url))

            achievements = list(
                await asyncio.gather(
                    *(self._fetch_achievement(name, url) for name, url in ach_specs)
                )
            )

            completed: int | None = None
            total: int | None = None
            summary = game.find("span", class_="game_info_achievement_summary")
            if isinstance(summary, Tag):
                ellipsis = summary.find("span", class_="ellipsis")
                if isinstance(ellipsis, Tag) and "/" in ellipsis.text:
                    left, right = ellipsis.text.split("/", 1)
                    try:
                        completed = int(left.strip())
                        total = int(right.strip())
                    except ValueError:
                        pass

            games.append(
                RecentGame(
                    game_name=game_name,
                    game_image=game_image,
                    play_time=play_time,
                    last_played=last_played,
                    achievements=achievements,
                    completed_achievements=completed,
                    total_achievements=total,
                )
            )
        return games

    async def _fetch_achievement(self, name: str, url: str) -> AchievementItem:
        if not url:
            return AchievementItem(name=name, image=self._default_achievement)
        cache_file = self._cache_path(f"achievement_{_url_digest(url)}.img")
        image = await self._fetch_cached(
            url, self._default_achievement, cache_file=cache_file
        )
        return AchievementItem(name=name, image=image)

    async def _request_web_api_with_retry(
        self,
        url: str,
        params: dict[str, str],
        *,
        max_retries: int | None = None,
        semaphore: asyncio.Semaphore | None = None,
    ) -> dict[str, Any] | None:
        """带瞬时故障重试与 Key 轮换的 Steam Web API JSON 请求。"""
        http = self._get_http()
        retries = self._max_retries if max_retries is None else max_retries

        for api_key in self._api_keys:
            for attempt in range(retries + 1):
                # 仅在单次 HTTP 请求期间持有信号量，失败重试休眠前立即释放。
                try:
                    if semaphore is not None:
                        async with semaphore:
                            response = await http.get(
                                url,
                                params={"key": api_key, **params},
                            )
                    else:
                        response = await http.get(
                            url,
                            params={"key": api_key, **params},
                        )
                except httpx.RequestError as exc:
                    reason = f"网络异常（{type(exc).__name__}）"
                else:
                    if response.status_code == 200:
                        try:
                            data = response.json()
                        except ValueError as exc:
                            logger.warning(
                                f"Steam API 返回非合法 JSON，切换下一个 Key: {exc!r}"
                            )
                            break
                        return data if isinstance(data, dict) else None
                    if response.status_code == 429:
                        logger.warning("Steam API 限流（429），切换下一个 Key")
                        break
                    if response.status_code >= 500:
                        reason = f"服务端错误（{response.status_code}）"
                    else:
                        detail = (
                            "Key 鉴权失败（403）"
                            if response.status_code == 403
                            else f"返回异常状态码 {response.status_code}"
                        )
                        logger.warning(f"Steam API {detail}，切换下一个 Key")
                        break

                if attempt >= retries:
                    logger.warning(
                        f"Steam API {reason}达到最大重试次数，切换下一个 Key"
                    )
                    break
                wait_time = self._retry_delay * (attempt + 1)
                logger.warning(
                    f"Steam API {reason}，等待 {wait_time:.1f} 秒后重试（{attempt + 1}/{retries}）"
                )
                await asyncio.sleep(wait_time)

        return None

    async def _is_cache_fresh(
        self, apath: anyio.Path, *, ttl: int | None = None
    ) -> bool:
        """检查缓存文件是否存在且未超过 TTL；过期文件会被直接删除。"""
        if not await apath.exists():
            return False
        effective_ttl = self._cache_ttl if ttl is None else ttl
        try:
            stat = await apath.stat()
            if time.time() - stat.st_mtime < effective_ttl:
                return True
            await apath.unlink()
        except (OSError, ValueError) as exc:
            logger.warning(f"检查缓存文件 {apath} 失败: {exc!r}")
        return False

    async def _read_fresh_cache(
        self, cache_file: Path, *, ttl: int | None = None
    ) -> bytes | None:
        apath = anyio.Path(cache_file)
        if not await self._is_cache_fresh(apath, ttl=ttl):
            return None
        try:
            data = await apath.read_bytes()
        except OSError as exc:
            logger.warning(f"读取缓存文件 {cache_file} 失败: {exc!r}")
            return None
        if not data:
            try:
                await apath.unlink(missing_ok=True)
            except OSError:
                pass
            return None
        return data

    async def prune_expired_cache(self) -> None:
        """清扫缓存目录中已过期的磁盘缓存文件与残余临时文件。"""
        if self._cache_dir is None or self._cache_ttl <= 0:
            return
        self._last_disk_prune = time.monotonic()
        await anyio.to_thread.run_sync(
            _prune_disk_cache_sync,
            self._cache_dir,
            self._cache_ttl,
            self._game_cache_ttl,
            time.time(),
        )

    async def _write_cache_bytes(self, cache_file: Path, data: bytes) -> None:
        """原子落盘缓存文件；写入失败仅记日志，不丢弃已拉取结果或中断调用链。"""
        try:
            await anyio.to_thread.run_sync(_atomic_write_bytes, cache_file, data)
        except OSError as exc:
            logger.debug(f"写入缓存文件 {cache_file} 失败: {exc!r}")
            return
        if (
            self._cache_dir is not None
            and self._cache_ttl > 0
            and time.monotonic() - self._last_disk_prune >= _DISK_CACHE_PRUNE_INTERVAL
        ):
            await self.prune_expired_cache()

    async def _fetch_optional(
        self, url: str, *, cache_file: Path | None = None
    ) -> bytes | None:
        data = await self._fetch_cached(url, b"", cache_file=cache_file)
        return data or None

    async def _fetch_cached(
        self,
        url: str,
        default: bytes,
        *,
        cache_file: Path | None = None,
    ) -> bytes:
        """获取远程二进制资源并支持 TTL 磁盘缓存，实际网络请求受总并发上限保护。"""
        if cache_file is not None:
            cached = await self._read_fresh_cache(cache_file)
            if cached is not None:
                return cached

        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(url)
        except Exception as exc:
            logger.debug(f"拉取远程图片失败 {url}: {exc!r}")
            return default
        if response.status_code == 200 and _is_valid_image_response(response):
            if cache_file is not None:
                await self._write_cache_bytes(cache_file, response.content)
            return response.content
        return default
