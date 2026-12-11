"""Steam Web API、社区主页抓取与磁盘图片缓存客户端。"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Sequence
from datetime import UTC, datetime
from hashlib import sha256
from html import unescape
from pathlib import Path
from typing import Any

import anyio
import httpx
from bs4 import BeautifulSoup, Tag
from nonebot.log import logger

from ..models import (
    AchievementItem,
    OwnedGame,
    PlayerProfile,
    PlayerSummary,
    RecentGame,
    StoreAppInfo,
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
_PERFECT_GAME_TTL = 600.0
_ACHIEVEMENTS_BATCH_SIZE = 25
_ACHIEVEMENTS_MAX_PER_GAME = "5000"
_DEFAULT_TIMEOUT = httpx.Timeout(15.0)
_MAX_ASSET_CONCURRENCY = 4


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


def _parse_retry_after(response: httpx.Response) -> float:
    retry_after = response.headers.get("Retry-After")
    if retry_after is None:
        return 60.0
    try:
        return max(float(retry_after), 1.0)
    except (ValueError, TypeError):
        return 60.0


class SteamAPIClient:
    """Steam Web API、社区主页解析与图片缓存客户端（复用单个异步 HTTP 连接池）。"""

    MAX_BATCH = 100

    def __init__(
        self,
        api_keys: list[str],
        *,
        cache_dir: Path | None = None,
        proxy: str | None = None,
        max_retries: int = 3,
        batch_delay: float = 1.5,
        backoff_factor: float = 2.0,
        cache_ttl: int = 86400,
        game_cache_ttl: int | None = None,
    ) -> None:
        self._api_keys = api_keys
        self._cache_dir = cache_dir
        self._proxy = proxy
        self._max_retries = max_retries
        self._batch_delay = batch_delay
        self._backoff_factor = backoff_factor
        self._cache_ttl = cache_ttl
        self._game_cache_ttl = (
            cache_ttl * _GAME_CACHE_TTL_MULTIPLIER
            if game_cache_ttl is None
            else game_cache_ttl
        )
        self._http: httpx.AsyncClient | None = None
        self._asset_semaphore = asyncio.Semaphore(_MAX_ASSET_CONCURRENCY)
        self._store_app_cache: dict[str, tuple[float, StoreAppInfo | None]] = {}
        self._perfect_game_cache: dict[tuple[str, str], tuple[float, bool]] = {}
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
        """批量获取多个 Steam 玩家状态，支持自动分批、限流重试与 Key 轮换。"""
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
        """单查校验指定 Steam ID，不做长退避重试以避免阻塞交互命令。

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
        async with self._asset_semaphore:
            payload = await self._request_web_api_with_retry(
                STEAM_OWNED_GAMES_URL,
                {
                    "steamid": steam_id,
                    "include_appinfo": "1",
                    "include_played_free_games": "1",
                    "format": "json",
                },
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

        now = time.monotonic()
        perfect_ids: set[str] = set()
        uncached: list[str] = []
        for app_id in cleaned_ids:
            cached = self._perfect_game_cache.get((steam_id, app_id))
            if cached is not None and cached[0] > now:
                if cached[1]:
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

            async with self._asset_semaphore:
                payload = await self._request_web_api_with_retry(
                    STEAM_TOP_ACHIEVEMENTS_URL, params, max_retries=0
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

            expires_at = time.monotonic() + _PERFECT_GAME_TTL
            for app_id in batch:
                self._perfect_game_cache[(steam_id, app_id)] = (
                    expires_at,
                    app_id in batch_perfect,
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

        now = time.monotonic()
        cached = self._store_app_cache.get(cleaned)
        if cached is not None and cached[0] > now:
            return cached[1]

        try:
            async with self._asset_semaphore:
                response = await self._get_http().get(
                    STEAM_STORE_APPDETAILS_URL,
                    params={"appids": cleaned, "cc": "cn", "l": "schinese"},
                )
            if response.status_code != 200:
                self._store_app_cache[cleaned] = (now + _STORE_INFO_FAIL_TTL, None)
                return None
            payload = response.json()
        except Exception as exc:
            logger.debug(f"查询 Steam 商店应用 {cleaned} 信息失败: {exc!r}")
            self._store_app_cache[cleaned] = (now + _STORE_INFO_FAIL_TTL, None)
            return None

        entry = payload.get(cleaned) if isinstance(payload, dict) else None
        data = (
            entry.get("data")
            if isinstance(entry, dict) and entry.get("success") is True
            else None
        )
        if not isinstance(data, dict):
            self._store_app_cache[cleaned] = (now + _STORE_INFO_FAIL_TTL, None)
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
        self._store_app_cache[cleaned] = (now + _STORE_INFO_TTL, info)
        return info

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
                f"avatar_{player.steam_id}_{player.avatar_hash}.img"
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
                await anyio.Path(none_marker.parent).mkdir(parents=True, exist_ok=True)
                await anyio.Path(none_marker).write_bytes(b"")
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

            if response.status_code == 200 and response.content:
                if cache_file is not None:
                    await anyio.Path(cache_file.parent).mkdir(
                        parents=True, exist_ok=True
                    )
                    await anyio.Path(cache_file).write_bytes(response.content)
                return response.content
            if response.status_code != 404:
                all_not_found = False

        if all_not_found and none_marker is not None:
            await anyio.Path(none_marker.parent).mkdir(parents=True, exist_ok=True)
            await anyio.Path(none_marker).write_bytes(b"")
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
            bg_key = bg_url.rsplit("/", 1)[-1].split("_", 1)[0]
            background = await self._fetch_optional(
                bg_url,
                cache_file=self._cache_path(f"background_{steam_id}_{bg_key}.jpg"),
            )

        avatar = self._default_avatar
        av_match = re.search(r'<link rel="image_src" href="(.*?)"', html)
        if av_match:
            av_url = av_match.group(1)
            av_key = av_url.rsplit("/", 1)[-1].split("_", 1)[0]
            avatar = await self._fetch_cached(
                av_url,
                self._default_avatar,
                cache_file=self._cache_path(f"profile_avatar_{steam_id}_{av_key}.jpg"),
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
        parts = url.split("/")
        cache_file = (
            self._cache_path(f"achievement_{parts[-2]}_{parts[-1]}")
            if len(parts) >= 2
            else None
        )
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
    ) -> dict[str, Any] | None:
        """带限流退避与 Key 轮换的 Steam Web API JSON 请求。"""
        http = self._get_http()
        retries = self._max_retries if max_retries is None else max_retries

        for api_key in self._api_keys:
            for attempt in range(retries + 1):
                try:
                    response = await http.get(
                        url,
                        params={"key": api_key, **params},
                    )
                except httpx.RequestError as exc:
                    reason = f"网络异常（{type(exc).__name__}）"
                    wait_time = self._backoff_factor ** (attempt + 1)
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
                        reason = "限流（429）"
                        wait_time = _parse_retry_after(response)
                    elif response.status_code >= 500:
                        reason = f"服务端错误（{response.status_code}）"
                        wait_time = self._backoff_factor ** (attempt + 1)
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
            return await apath.read_bytes()
        except OSError as exc:
            logger.warning(f"读取缓存文件 {cache_file} 失败: {exc!r}")
            return None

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
            if response.status_code == 200 and response.content:
                if cache_file is not None:
                    await anyio.Path(cache_file.parent).mkdir(
                        parents=True, exist_ok=True
                    )
                    await anyio.Path(cache_file).write_bytes(response.content)
                return response.content
        except Exception as exc:
            logger.debug(f"拉取远程图片失败 {url}: {exc!r}")
        return default
