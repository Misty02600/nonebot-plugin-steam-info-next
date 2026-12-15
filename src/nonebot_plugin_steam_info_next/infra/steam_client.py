"""Steam Web API、社区主页抓取与磁盘图片缓存客户端。"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from html import unescape
from pathlib import Path
from typing import Any, Generic, Literal, TypeVar
from urllib.parse import unquote, urlsplit
from uuid import uuid4

import anyio
import httpx
from bs4 import BeautifulSoup, Tag
from nonebot.log import logger

from ..models import (
    AchievementItem,
    InGamePresence,
    OwnedGame,
    PlayerProfile,
    PlayerSummary,
    PriceHistoryPoint,
    ProfileBadge,
    ProfileCountLink,
    ProfilePrimaryGroup,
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
STEAM_STORE_ASSET_BASE_URL = "https://shared.fastly.steamstatic.com/store_item_assets/"
STEAM_COMMUNITY_ICON_URL = "https://shared.fastly.steamstatic.com/community_assets/images/apps/{app_id}/{icon_file}"
STEAM_MINIPROFILE_URL = "https://steamcommunity.com/miniprofile/{account_id}/json"
_MINIPROFILE_HEADERS = {"Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8"}
_MINIPROFILE_TTL = 30.0
_MINIPROFILE_FAIL_TTL = 15.0
_NONE_CACHE_SUFFIX = "none"
_GAME_CACHE_TTL_MULTIPLIER = 30
_STORE_INFO_TTL = 3600.0
_STORE_INFO_FAIL_TTL = 300.0
_STORE_ASSETS_TTL = 3600.0 * 6
_STORE_ASSETS_FAIL_TTL = 300.0
_STORE_BROWSE_BATCH_SIZE = 50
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
_GAME_CACHE_PREFIXES = ("game_bg_", "game_header_", "game_portrait_", "game_icon_")
_SAFE_CACHE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SAFE_ICON_TOKEN_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_BG_IMAGE_URL_RE = re.compile(
    r"background-image:\s*url\(\s*['\"]?([^'\"\)\s]+)['\"]?\s*\)"
)
_ACH_ZH_RE = re.compile(r"(\d[\d,]*)\s*[项項]成就中的\s*(\d[\d,]*)\s*[项項]")
_ACH_EN_RE = re.compile(r"(\d[\d,]*)\s+of\s+(\d[\d,]*)", re.IGNORECASE)
_ACH_SLASH_RE = re.compile(r"(\d[\d,]*)\s*/\s*(\d[\d,]*)")
_APP_ID_IN_URL_RE = re.compile(r"/(?:app|apps)/(\d+)(?:/|\?|$)")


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


@dataclass(frozen=True, slots=True)
class _StoreAssetManifest:
    """IStoreBrowseService 返回的单款游戏官方素材 URL 清单。"""

    header_urls: tuple[str, ...] = ()
    portrait_urls: tuple[str, ...] = ()
    background_urls: tuple[str, ...] = ()
    icon_url: str | None = None


def _has_unsafe_path_segment(path: str) -> bool:
    """检查路径（含 URL 解码后）是否包含目录穿越段、空段或反斜杠。"""
    if "\\" in path or any(ord(ch) < 32 for ch in path):
        return True
    decoded = unquote(path)
    if "\\" in decoded or ".." in decoded.split("/"):
        return True
    parts = [seg for seg in path.split("/") if seg != ""]
    return any(seg in (".", "..") for seg in parts)


def _build_store_asset_url(asset_url_format: str, filename: str) -> str | None:
    """按 IStoreBrowseService 的 asset_url_format 模板安全拼接官方素材 CDN URL。"""
    fmt = asset_url_format.strip()
    cleaned_file = filename.strip()
    if (
        not fmt
        or "${FILENAME}" not in fmt
        or not cleaned_file
        or any(ch.isspace() or ord(ch) < 32 for ch in fmt)
        or any(ch.isspace() or ord(ch) < 32 for ch in cleaned_file)
    ):
        return None
    if cleaned_file.startswith(("/", "\\")) or "://" in cleaned_file:
        return None
    if _has_unsafe_path_segment(cleaned_file.partition("?")[0]):
        return None

    rendered = fmt.replace("${FILENAME}", cleaned_file)
    if rendered.startswith(("http://", "https://")):
        parsed = urlsplit(rendered)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return None
        if _has_unsafe_path_segment(parsed.path):
            return None
        return rendered

    if rendered.startswith(("/", "\\")) or "://" in rendered.partition("?")[0]:
        return None
    path_part = rendered.partition("?")[0]
    if ":" in path_part.split("/", 1)[0]:
        return None
    if not path_part or _has_unsafe_path_segment(path_part):
        return None
    return f"{STEAM_STORE_ASSET_BASE_URL}{rendered}"


def _build_community_icon_url(app_id: str, raw_icon: object) -> str | None:
    """安全拼接 Steam 社区游戏图标官方 CDN URL。"""
    if not isinstance(raw_icon, str):
        return None
    token = raw_icon.strip()
    if not token or any(ch.isspace() or ord(ch) < 32 for ch in token):
        return None
    if token.startswith(("http://", "https://")):
        parsed = urlsplit(token)
        if (
            parsed.scheme not in ("http", "https")
            or not parsed.netloc
            or _has_unsafe_path_segment(parsed.path)
        ):
            return None
        return token
    if not _SAFE_ICON_TOKEN_RE.match(token) or ".." in token:
        return None
    icon_file = token if "." in token else f"{token}.jpg"
    return STEAM_COMMUNITY_ICON_URL.format(app_id=app_id, icon_file=icon_file)


def _parse_store_asset_manifest(app_id: str, raw_assets: object) -> _StoreAssetManifest:
    """解析 IStoreBrowseService 的 assets 字典为四类有序去重的素材 URL 清单。"""
    if not isinstance(raw_assets, dict):
        return _StoreAssetManifest()
    raw_fmt = raw_assets.get("asset_url_format")
    fmt = raw_fmt if isinstance(raw_fmt, str) else ""

    def _collect(keys: tuple[str, ...]) -> tuple[str, ...]:
        urls: list[str] = []
        for key in keys:
            raw_val = raw_assets.get(key)
            if not isinstance(raw_val, str):
                continue
            built = _build_store_asset_url(fmt, raw_val)
            if built is not None and built not in urls:
                urls.append(built)
        return tuple(urls)

    return _StoreAssetManifest(
        header_urls=_collect(("header", "header_2x", "main_capsule")),
        portrait_urls=_collect(
            ("library_capsule", "library_capsule_2x", "header", "header_2x")
        ),
        background_urls=_collect(
            ("library_hero", "library_hero_2x", "header", "header_2x")
        ),
        icon_url=_build_community_icon_url(app_id, raw_assets.get("community_icon")),
    )


def _parse_player_summary(raw: dict[str, Any]) -> PlayerSummary | None:
    """将单条 Steam Web API 玩家字典解析为强类型 PlayerSummary；关键字段异常时返回 None。"""
    steam_id = raw.get("steamid")
    if not isinstance(steam_id, str) or not steam_id:
        return None
    raw_state = raw.get("personastate")
    if raw_state is None:
        persona_state = 0
    elif isinstance(raw_state, int) and not isinstance(raw_state, bool):
        persona_state = raw_state
    else:
        return None
    last_logoff = raw.get("lastlogoff")
    game_name = raw.get("gameextrainfo")
    game_id = raw.get("gameid")
    return PlayerSummary(
        steam_id=steam_id,
        persona_name=str(raw.get("personaname") or steam_id),
        avatar_full=str(raw.get("avatarfull") or ""),
        avatar_hash=str(raw.get("avatarhash") or ""),
        persona_state=persona_state,
        last_logoff=(
            int(last_logoff)
            if isinstance(last_logoff, int) and not isinstance(last_logoff, bool)
            else None
        ),
        game_name=str(game_name) if isinstance(game_name, str) and game_name else None,
        game_id=str(game_id) if isinstance(game_id, str) and game_id else None,
    )


def _extract_miniprofile_app_id(payload: dict[str, Any] | None) -> str | None:
    """从 miniprofile JSON 的 in_game.logo URL 提取正整数 AppID（非 Steam 游戏或缺失返回 None）。"""
    if not isinstance(payload, dict):
        return None
    in_game = payload.get("in_game")
    if not isinstance(in_game, dict) or in_game.get("is_non_steam") is True:
        return None
    logo = in_game.get("logo")
    if not isinstance(logo, str):
        return None
    match = _APP_ID_IN_URL_RE.search(logo)
    if match is None:
        return None
    digits = match.group(1).lstrip("0")
    return digits if digits and len(digits) <= 10 else None


_PROFILE_TITLE_RE = re.compile(
    r"<title>\s*Steam\s+(?:社区|Community)\s*::\s*(.*?)\s*</title>", re.IGNORECASE
)
_PROFILE_ERROR_TITLES = frozenset({"错误", "error"})


def _is_http_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned if cleaned.startswith(("http://", "https://")) else None


def _extract_profile_name(soup: BeautifulSoup, html: str) -> str | None:
    """提取 Steam 个人主页玩家昵称；遇到错误页或缺少有效资料时返回 None。"""
    persona = soup.find("span", class_="actual_persona_name")
    if isinstance(persona, Tag):
        name = persona.get_text(" ", strip=True)
        if name:
            return name

    if soup.find("div", class_="error_ctn") is not None:
        return None
    if (
        soup.find("div", id="message") is not None
        and soup.find("div", class_="profile_summary") is None
        and soup.find("div", class_="profile_header") is None
    ):
        return None

    title_match = _PROFILE_TITLE_RE.search(html)
    if title_match is None:
        return None
    name = unescape(title_match.group(1)).strip()
    if not name or name.casefold() in _PROFILE_ERROR_TITLES:
        return None
    return name


def _extract_profile_theme(soup: BeautifulSoup) -> str:
    """从 <body> 的 class 列表提取 Steam 官方主题名（如 MidnightTheme）。"""
    body = soup.find("body")
    if isinstance(body, Tag):
        classes = body.get("class")
        if isinstance(classes, list):
            for cls in classes:
                if isinstance(cls, str) and cls.endswith("Theme"):
                    return cls
    return "DefaultTheme"


def _extract_profile_avatar_url(soup: BeautifulSoup, html: str) -> str | None:
    """提取个人主页高清头像 URL，兼容 <link rel=image_src> 与 <picture srcset>。"""
    if av_match := re.search(r'<link rel="image_src" href="(.*?)"', html):
        if url := _is_http_url(av_match.group(1)):
            return url
    avatar_box = soup.find("div", class_="playerAvatar")
    if isinstance(avatar_box, Tag):
        for img in avatar_box.find_all("img"):
            if not isinstance(img, Tag):
                continue
            if img.find_parent("div", class_="profile_avatar_frame") is not None:
                continue
            if url := _is_http_url(img.get("src")):
                return url
            srcset = str(img.get("srcset") or "").strip()
            if srcset:
                candidate = srcset.split(",", 1)[0].strip().split()[0]
                if url := _is_http_url(candidate):
                    return url
    return None


def _extract_profile_location(soup: BeautifulSoup) -> tuple[str | None, str | None]:
    """提取个人主页昵称下方的地区文本与国旗图标 URL。"""
    container = soup.find("div", class_="header_real_name")
    if not isinstance(container, Tag):
        return None, None
    flag_url: str | None = None
    flag_el = container.find("img", class_="profile_flag")
    if isinstance(flag_el, Tag):
        flag_url = _is_http_url(flag_el.get("src"))

    loc_el = container.find("div", class_="header_location")
    loc_text = " ".join(loc_el.get_text(" ", strip=True).split()) if loc_el else ""
    bdi_el = container.find("bdi")
    real_name = " ".join(bdi_el.get_text(" ", strip=True).split()) if bdi_el else ""
    if real_name and loc_text:
        return f"{real_name} · {loc_text}", flag_url
    return (loc_text or real_name or None), flag_url


def _extract_profile_level(soup: BeautifulSoup) -> int | None:
    """提取 Steam 个人主页等级数字。"""
    level_el = soup.find("span", class_="friendPlayerLevelNum")
    if not isinstance(level_el, Tag):
        return None
    raw = level_el.get_text(strip=True).replace(",", "")
    return int(raw) if raw.isascii() and raw.isdecimal() else None


def _extract_favorite_badge_spec(soup: BeautifulSoup) -> tuple[str, str, str] | None:
    """提取顶部最喜爱徽章的 (名称, 经验值文案, 图标 URL)。"""
    badge_el = soup.find("div", class_="profile_header_badge")
    if not isinstance(badge_el, Tag):
        return None
    img_el = badge_el.find("img")
    icon_url = _is_http_url(img_el.get("src")) if isinstance(img_el, Tag) else None
    name_el = badge_el.find("div", class_="name")
    xp_el = badge_el.find("div", class_="xp")
    name = name_el.get_text(" ", strip=True) if isinstance(name_el, Tag) else ""
    xp = xp_el.get_text(" ", strip=True) if isinstance(xp_el, Tag) else ""
    if not name or icon_url is None:
        return None
    return name, xp, icon_url


def _extract_profile_status(
    soup: BeautifulSoup,
) -> tuple[Literal["online", "in-game", "offline"], str, str | None]:
    """提取右侧栏在线/游戏中/离线状态及附带的游戏名或上次在线说明。"""
    status_el = soup.find("div", class_="profile_in_game")
    if not isinstance(status_el, Tag):
        return "offline", "当前离线", None
    classes = status_el.get("class")
    class_set = set(classes) if isinstance(classes, list) else set()
    if "in-game" in class_set:
        kind: Literal["online", "in-game", "offline"] = "in-game"
        default_text = "当前游戏中"
    elif "online" in class_set:
        kind = "online"
        default_text = "当前在线"
    else:
        kind = "offline"
        default_text = "当前离线"
    header_el = status_el.find("div", class_="profile_in_game_header")
    status_text = (
        header_el.get_text(" ", strip=True) if isinstance(header_el, Tag) else ""
    ) or default_text
    name_el = status_el.find("div", class_="profile_in_game_name")
    sub_text = (
        name_el.get_text(" ", strip=True) if isinstance(name_el, Tag) else ""
    ) or None
    return kind, status_text, sub_text


def _extract_count_total(container: Tag) -> str | None:
    total_el = container.find("span", class_="profile_count_link_total")
    if not isinstance(total_el, Tag):
        return None
    text = total_el.get_text(" ", strip=True).replace("\xa0", "").strip()
    return text or None


def _extract_profile_sidebar_specs(
    soup: BeautifulSoup,
) -> tuple[
    str | None,
    list[str],
    str | None,
    list[str],
    list[ProfileCountLink],
    str | None,
    tuple[str, str, str | None] | None,
]:
    """提取右侧栏个人资料奖励、徽章、统计项与主群组规格。"""
    awards_count: str | None = None
    award_urls: list[str] = []
    awards_el = soup.find("div", class_="profile_awards")
    if isinstance(awards_el, Tag):
        awards_count = _extract_count_total(awards_el)
        for img in awards_el.find_all("img"):
            if not isinstance(img, Tag):
                continue
            if url := _is_http_url(img.get("src")):
                award_urls.append(url)
                if len(award_urls) >= 4:
                    break

    badges_count: str | None = None
    badge_urls: list[str] = []
    badges_el = soup.find("div", class_="profile_badges")
    if isinstance(badges_el, Tag):
        badges_count = _extract_count_total(badges_el)
        for badge_box in badges_el.find_all("div", class_="profile_badges_badge"):
            if not isinstance(badge_box, Tag):
                continue
            img = badge_box.find("img")
            if isinstance(img, Tag) and (url := _is_http_url(img.get("src"))):
                badge_urls.append(url)
                if len(badge_urls) >= 4:
                    break

    count_links: list[ProfileCountLink] = []
    items_el = soup.find("div", class_="profile_item_links")
    if isinstance(items_el, Tag):
        for link_el in items_el.find_all("div", class_="profile_count_link"):
            if not isinstance(link_el, Tag):
                continue
            label_el = link_el.find("span", class_="count_link_label")
            label = (
                label_el.get_text(" ", strip=True) if isinstance(label_el, Tag) else ""
            )
            if not label:
                continue
            count_links.append(
                ProfileCountLink(label=label, count=_extract_count_total(link_el))
            )

    groups_count: str | None = None
    primary_group_spec: tuple[str, str, str | None] | None = None
    groups_el = soup.find("div", class_="profile_group_links")
    if isinstance(groups_el, Tag):
        groups_count = _extract_count_total(groups_el)
        primary_el = groups_el.find("div", class_="profile_primary_group")
        if isinstance(primary_el, Tag):
            name_el = primary_el.find("a", class_="whiteLink")
            members_el = primary_el.find("div", class_="profile_group_membercount")
            avatar_el = primary_el.find("div", class_="profile_group_avatar")
            img_el = avatar_el.find("img") if isinstance(avatar_el, Tag) else None
            group_name = (
                name_el.get_text(" ", strip=True) if isinstance(name_el, Tag) else ""
            )
            member_count = (
                members_el.get_text(" ", strip=True)
                if isinstance(members_el, Tag)
                else ""
            )
            avatar_url = (
                _is_http_url(img_el.get("src")) if isinstance(img_el, Tag) else None
            )
            if group_name:
                primary_group_spec = (group_name, member_count, avatar_url)

    return (
        awards_count,
        award_urls,
        badges_count,
        badge_urls,
        count_links,
        groups_count,
        primary_group_spec,
    )


def _extract_profile_description(html: str) -> str:
    match = re.search(
        r'<div class="profile_summary[^"]*">(.*?)</div>',
        html,
        re.DOTALL | re.MULTILINE,
    )
    if match is None:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", match.group(1))
    text = text.replace("\t", "")
    text = re.sub(r"ː.*?ː", "", text)
    return unescape(re.sub(r"<.*?>", "", text)).strip()


def _extract_profile_background_url(soup: BeautifulSoup, html: str) -> str | None:
    """提取 Steam 个人主页背景图 URL，兼容动态背景（video poster）与静态 background-image。"""
    animated = soup.find("div", class_="profile_animated_background")
    if isinstance(animated, Tag):
        video = animated.find("video")
        if isinstance(video, Tag):
            poster = video.get("poster")
            if isinstance(poster, str):
                cleaned = poster.strip()
                if cleaned.startswith(("http://", "https://")):
                    return cleaned

    for cls in ("profile_background_image_content", "has_profile_background"):
        container = soup.find("div", class_=cls)
        if isinstance(container, Tag):
            style = container.get("style")
            if isinstance(style, str) and (match := _BG_IMAGE_URL_RE.search(style)):
                url = match.group(1).strip()
                if url.startswith(("http://", "https://")):
                    return url

    if match := _BG_IMAGE_URL_RE.search(html):
        url = match.group(1).strip()
        if url.startswith(("http://", "https://")):
            return url
    return None


def _extract_profile_avatar_frame_url(soup: BeautifulSoup) -> str | None:
    """从个人主页 HTML 提取官方头像框 URL，优先选用静态 reduced-motion 版本。"""
    frame_div = soup.find("div", class_="profile_avatar_frame")
    if not isinstance(frame_div, Tag):
        return None
    for source in frame_div.find_all("source"):
        if not isinstance(source, Tag):
            continue
        media = str(source.get("media") or "")
        srcset = str(source.get("srcset") or "").strip()
        if "prefers-reduced-motion" in media and srcset:
            candidate = srcset.split(",", 1)[0].strip().split()[0]
            if candidate.startswith(("http://", "https://")):
                return candidate
    img = frame_div.find("img")
    if isinstance(img, Tag):
        src = str(img.get("src") or "").strip()
        if src.startswith(("http://", "https://")):
            return src
    return None


def _parse_achievement_progress(text: str) -> tuple[int, int] | None:
    """解析个人主页成就进度文本，兼容新版简中、英文 of 与旧版斜杠格式，返回 (已完成, 总数)。"""
    # 新版简中/繁中格式顺序为「<total> 项成就中的 <completed> 项」
    if match := _ACH_ZH_RE.search(text):
        total = int(match.group(1).replace(",", ""))
        completed = int(match.group(2).replace(",", ""))
        return (completed, total) if total > 0 else None
    if match := _ACH_EN_RE.search(text):
        completed = int(match.group(1).replace(",", ""))
        total = int(match.group(2).replace(",", ""))
        return (completed, total) if total > 0 else None
    if match := _ACH_SLASH_RE.search(text):
        completed = int(match.group(1).replace(",", ""))
        total = int(match.group(2).replace(",", ""))
        return (completed, total) if total > 0 else None
    return None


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
        self._store_assets_cache: _TTLCache[str, _StoreAssetManifest | None] = (
            _TTLCache(maxsize=2048)
        )
        self._perfect_game_cache: _TTLCache[tuple[str, str], bool] = _TTLCache(
            maxsize=2048
        )
        self._itad_uuid_cache: _TTLCache[str, str | None] = _TTLCache(maxsize=1024)
        self._itad_history_cache: _TTLCache[str, StorePriceHistory | None] = _TTLCache(
            maxsize=512
        )
        self._wiki_search_cache: _TTLCache[str, str | None] = _TTLCache(maxsize=512)
        self._miniprofile_cache: _TTLCache[
            str, tuple[dict[str, Any] | None, str | None]
        ] = _TTLCache(maxsize=512)
        self._miniprofile_inflight: dict[
            str, tuple[asyncio.Future[dict[str, Any] | None], str | None]
        ] = {}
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

    async def _reset_http(self, failed_client: httpx.AsyncClient) -> None:
        """连接池耗尽时销毁失效的客户端实例，供后续请求重建。"""
        if self._http is not failed_client:
            return
        self._http = None
        if not failed_client.is_closed:
            with contextlib.suppress(Exception):
                await failed_client.aclose()

    async def _request(self, method: str, url: str, **kwargs: Any) -> httpx.Response:
        """发送 HTTP 请求；遇 httpcore 代理连接池死锁时销毁旧池并重建重试一次。"""
        http = self._get_http()
        try:
            return await http.request(method, url, **kwargs)
        except httpx.PoolTimeout:
            logger.warning(
                "HTTP 连接池超时（PoolTimeout），重建 AsyncClient 连接池后重试"
            )
            await self._reset_http(http)
            return await self._get_http().request(method, url, **kwargs)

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

        response_body = payload.get("response")
        if not isinstance(response_body, dict):
            return []
        raw_players = response_body.get("players", [])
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
                response = await self._request(
                    "GET",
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
                response = await self._request(
                    "GET",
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
                wiki_resp = await self._request(
                    "GET",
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
                wd_resp = await self._request(
                    "GET",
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
                response = await self._request(
                    "GET",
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

    async def _fetch_store_browse_item(
        self, app_id: str, *, data_request: dict[str, Any] | None = None
    ) -> dict[str, Any] | None:
        query_payload = {
            "ids": [{"appid": int(app_id)}],
            "context": {"language": "schinese", "country_code": "CN"},
            "data_request": data_request
            or {
                "include_reviews": True,
                "include_basic_info": True,
                "include_assets": True,
            },
        }
        try:
            async with self._asset_semaphore:
                response = await self._request(
                    "GET",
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
            item = items[0]
            if isinstance(item.get("assets"), dict):
                self._store_assets_cache.set(
                    app_id,
                    _parse_store_asset_manifest(app_id, item["assets"]),
                    _STORE_ASSETS_TTL,
                )
            return item
        return None

    async def _fetch_store_browse_assets_batch(self, batch: Sequence[str]) -> bool:
        """批量查询 IStoreBrowseService 素材清单并写入内存缓存。

        Returns:
            ``True`` 表示本次查询未遭遇瞬时网络/服务端故障（含 200 正常返回或 404）；
            ``False`` 表示网络异常、5xx/429 或非法 JSON，调用方不应写入永久空标记。
        """
        query_payload = {
            "ids": [{"appid": int(app_id)} for app_id in batch],
            "context": {"language": "schinese", "country_code": "CN"},
            "data_request": {"include_assets": True},
        }
        try:
            async with self._asset_semaphore:
                response = await self._request(
                    "GET",
                    STEAM_STORE_BROWSE_URL,
                    params={"input_json": json.dumps(query_payload)},
                )
            if response.status_code == 404:
                return True
            if response.status_code != 200:
                return False
            payload = response.json()
        except Exception as exc:
            logger.debug(f"批量请求 Steam IStoreBrowseService 素材清单失败: {exc!r}")
            return False

        body = payload.get("response") if isinstance(payload, dict) else None
        if not isinstance(body, dict):
            return False
        raw_items = body.get("store_items")
        found_ids: set[str] = set()
        if isinstance(raw_items, list):
            for entry in raw_items:
                if not isinstance(entry, dict):
                    continue
                raw_appid = entry.get("appid")
                if isinstance(raw_appid, bool) or raw_appid is None:
                    continue
                aid = str(raw_appid).strip()
                if not aid:
                    continue
                assets = entry.get("assets")
                if isinstance(assets, dict):
                    self._store_assets_cache.set(
                        aid,
                        _parse_store_asset_manifest(aid, assets),
                        _STORE_ASSETS_TTL,
                    )
                    found_ids.add(aid)

        for aid in batch:
            if aid not in found_ids:
                self._store_assets_cache.set(aid, None, _STORE_ASSETS_FAIL_TTL)
        return True

    async def _get_store_assets_manifest(
        self, app_id: str
    ) -> tuple[_StoreAssetManifest | None, bool]:
        """读取单款游戏的官方素材清单缓存，未命中时按需查询 IStoreBrowseService。"""
        cached = self._store_assets_cache.get(app_id)
        if not isinstance(cached, _MissingType):
            return cached, True

        lookup_ok = await self._fetch_store_browse_assets_batch([app_id])
        if not lookup_ok:
            return None, False
        refreshed = self._store_assets_cache.get(app_id)
        return (None if isinstance(refreshed, _MissingType) else refreshed), True

    async def prefetch_store_assets(
        self, app_ids: Sequence[str], *, cache_prefix: str | None = None
    ) -> None:
        """小批量预热 IStoreBrowseService 素材清单缓存，自动跳过内存或磁盘已命中的 AppID。"""
        cleaned_ids = list(
            dict.fromkeys(
                cleaned
                for raw_id in app_ids
                if (cleaned := raw_id.strip())
                and cleaned.isascii()
                and cleaned.isdecimal()
            )
        )
        uncached: list[str] = []
        for app_id in cleaned_ids:
            if not isinstance(self._store_assets_cache.get(app_id), _MissingType):
                continue
            if cache_prefix is not None and self._cache_dir is not None:
                ext = "png" if cache_prefix == "game_icon" else "jpg"
                cache_file = self._cache_path(f"{cache_prefix}_{app_id}.{ext}")
                none_marker = self._cache_path(
                    f"{cache_prefix}_{app_id}_{_NONE_CACHE_SUFFIX}"
                )
                if cache_file is not None and await self._is_cache_fresh(
                    anyio.Path(cache_file), ttl=self._game_cache_ttl
                ):
                    continue
                if none_marker is not None and await self._is_cache_fresh(
                    anyio.Path(none_marker)
                ):
                    continue
            uncached.append(app_id)

        if not uncached:
            return

        batches = [
            uncached[idx : idx + _STORE_BROWSE_BATCH_SIZE]
            for idx in range(0, len(uncached), _STORE_BROWSE_BATCH_SIZE)
        ]
        await asyncio.gather(
            *(self._fetch_store_browse_assets_batch(batch) for batch in batches),
            return_exceptions=True,
        )

    async def _fetch_current_players(self, app_id: str) -> int | None:
        try:
            async with self._asset_semaphore:
                response = await self._request(
                    "GET",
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
                response = await self._request(
                    "GET",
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
                    resp = await self._request(
                        "POST",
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
                    resp = await self._request(
                        "GET",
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

        supports_schinese: bool | None = None
        if appdetails is not None:
            langs = str(appdetails.get("supported_languages") or "")
            if langs.strip():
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

    async def _fetch_miniprofile_json(
        self, steam_id: str, *, expected_game_id: str | None = None
    ) -> dict[str, Any] | None:
        """拉取玩家 Steam 社区 miniprofile JSON（含头像框与 Rich Presence），附短 TTL 缓存与并发去重。

        传入 ``expected_game_id`` 时，若缓存或进行中请求对应的游戏 ID 不同（或先前为空闲态），
        会自动绕过旧结果并重新拉取，避免切换游戏后 30 秒内混用旧游戏名称与详细状态。
        """
        cached = self._miniprofile_cache.get(steam_id)
        if not isinstance(cached, _MissingType):
            cached_payload, cached_game_id = cached
            if (
                expected_game_id is None
                or cached_payload is None
                or cached_game_id == expected_game_id
            ):
                return cached_payload

        inflight = self._miniprofile_inflight.get(steam_id)
        if inflight is not None:
            future, inflight_game_id = inflight
            if expected_game_id is None or inflight_game_id in (None, expected_game_id):
                return await asyncio.shield(future)

        try:
            account_id = int(steam_id) - STEAM_ID_OFFSET
        except ValueError:
            return None
        if account_id <= 0:
            return None

        future: asyncio.Future[dict[str, Any] | None] = (
            asyncio.get_running_loop().create_future()
        )
        entry = (future, expected_game_id)
        self._miniprofile_inflight[steam_id] = entry
        payload: dict[str, Any] | None = None
        completed = False
        try:
            async with self._asset_semaphore:
                response = await self._request(
                    "GET",
                    STEAM_MINIPROFILE_URL.format(account_id=account_id),
                    headers=_MINIPROFILE_HEADERS,
                )
            if response.status_code == 200:
                raw = response.json()
                if isinstance(raw, dict):
                    payload = raw
            completed = True
        except Exception as exc:
            logger.debug(f"获取 Steam 用户 {steam_id} miniprofile 失败: {exc!r}")
            completed = True
        finally:
            if self._miniprofile_inflight.get(steam_id) is entry:
                self._miniprofile_inflight.pop(steam_id, None)
            if completed:
                ttl = _MINIPROFILE_TTL if payload is not None else _MINIPROFILE_FAIL_TTL
                observed = _extract_miniprofile_app_id(payload)
                in_game = payload.get("in_game") if isinstance(payload, dict) else None
                has_steam_game = (
                    isinstance(in_game, dict)
                    and in_game.get("is_non_steam") is not True
                )
                cached_tag = (
                    observed
                    if observed is not None
                    else (expected_game_id if has_steam_game else None)
                )
                self._miniprofile_cache.set(steam_id, (payload, cached_tag), ttl)
            if not future.done():
                future.set_result(payload)

        return payload

    async def fetch_in_game_presence(
        self, steam_id: str, *, expected_game_id: str | None = None
    ) -> InGamePresence:
        """从 Steam 社区 miniprofile 提取游戏官方中文名与 Rich Presence 详细状态，失败或游戏不匹配时返回空结构。"""
        cleaned_game_id = (
            expected_game_id.strip().lstrip("0") or None
            if expected_game_id is not None
            else None
        )
        payload = await self._fetch_miniprofile_json(
            steam_id, expected_game_id=cleaned_game_id
        )
        if payload is None:
            return InGamePresence()
        in_game = payload.get("in_game")
        if not isinstance(in_game, dict):
            return InGamePresence()

        actual_app_id = _extract_miniprofile_app_id(payload)
        if cleaned_game_id is not None and (
            in_game.get("is_non_steam") is True
            or (actual_app_id is not None and actual_app_id != cleaned_game_id)
        ):
            return InGamePresence()

        raw_name = in_game.get("name")
        game_name = (
            " ".join(raw_name.split()) or None if isinstance(raw_name, str) else None
        )
        raw_rp = in_game.get("rich_presence")
        rich_presence = (
            " ".join(raw_rp.split()) or None if isinstance(raw_rp, str) else None
        )
        return InGamePresence(game_name=game_name, rich_presence=rich_presence)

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

        payload = await self._fetch_miniprofile_json(steam_id)
        if payload is None:
            return None

        frame_url = payload.get("avatar_frame")
        if not isinstance(frame_url, str) or not frame_url:
            if none_marker is not None:
                await self._write_cache_bytes(none_marker, b"")
            return None

        return await self._fetch_optional(frame_url, cache_file=cache_file)

    async def fetch_game_icon(self, app_id: str) -> bytes | None:
        """获取 Steam 游戏社区图标字节，共享 IStoreBrowseService 素材缓存，失败回退社区页抓取。"""
        cleaned = app_id.strip()
        if not cleaned or not (cleaned.isascii() and cleaned.isdecimal()):
            return None

        cache_file = self._cache_path(f"game_icon_{cleaned}.png")
        if cache_file is not None:
            cached = await self._read_fresh_cache(cache_file, ttl=self._game_cache_ttl)
            if cached is not None:
                return cached

        manifest, _ = await self._get_store_assets_manifest(cleaned)
        if manifest is not None and manifest.icon_url is not None:
            data = await self._fetch_optional(
                manifest.icon_url, cache_file=cache_file, ttl=self._game_cache_ttl
            )
            if data is not None:
                return data

        try:
            async with self._asset_semaphore:
                response = await self._request(
                    "GET", f"https://steamcommunity.com/app/{cleaned}"
                )
            if response.status_code != 200:
                return None
        except Exception as exc:
            logger.debug(f"获取 Steam 游戏 {cleaned} 社区页面失败: {exc!r}")
            return None

        match = re.search(
            r'<div class="apphub_AppIcon"[^>]*>\s*<img[^>]+src="([^"]+)"',
            response.text,
        )
        if match is None:
            return None
        return await self._fetch_optional(
            match.group(1), cache_file=cache_file, ttl=self._game_cache_ttl
        )

    async def fetch_game_background(self, app_id: str) -> bytes | None:
        """获取 Steam 游戏播报背景图，优先官方带哈希 library_hero，再回退 header 与旧直拼路径。"""
        return await self._fetch_game_asset(
            app_id,
            "game_bg",
            "background_urls",
            (STEAM_GAME_HERO_URL, STEAM_GAME_HEADER_URL),
        )

    async def fetch_game_header(self, app_id: str) -> bytes | None:
        """获取 Steam 游戏商店横幅封面图，优先官方带哈希 header，再回退旧直拼 header.jpg。"""
        return await self._fetch_game_asset(
            app_id,
            "game_header",
            "header_urls",
            (STEAM_GAME_HEADER_URL,),
        )

    async def fetch_game_portrait(self, app_id: str) -> bytes | None:
        """获取 Steam 游戏 2:3 竖版海报，优先官方带哈希 library_capsule，再回退 header 与旧路径。"""
        return await self._fetch_game_asset(
            app_id,
            "game_portrait",
            "portrait_urls",
            (
                STEAM_GAME_PORTRAIT_SC_URL,
                STEAM_GAME_PORTRAIT_URL,
                STEAM_GAME_HEADER_URL,
            ),
        )

    async def _fetch_game_asset(
        self,
        app_id: str,
        cache_prefix: str,
        manifest_field: Literal["header_urls", "portrait_urls", "background_urls"],
        fallback_templates: Sequence[str],
    ) -> bytes | None:
        """优先用 IStoreBrowseService 官方带哈希清单拉取素材，缺失时回退旧版直拼 URL。"""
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

        manifest, lookup_ok = await self._get_store_assets_manifest(cleaned)
        manifest_urls: tuple[str, ...] = (
            getattr(manifest, manifest_field) if manifest is not None else ()
        )
        candidate_urls = list(
            dict.fromkeys(
                [
                    *manifest_urls,
                    *(url_tpl.format(app_id=cleaned) for url_tpl in fallback_templates),
                ]
            )
        )

        all_not_found = lookup_ok
        for url in candidate_urls:
            try:
                async with self._asset_semaphore:
                    response = await self._request("GET", url)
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

    async def get_player_profile(self, steam_id: str) -> PlayerProfile | None:
        """抓取并解析 Steam 公开个人主页；请求失败或无效页面返回 None，专属素材不落盘缓存。"""
        utc_offset = datetime.now(UTC).astimezone().utcoffset()
        utc_offset_seconds = int(utc_offset.total_seconds()) if utc_offset else 0
        headers = {
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8,en-GB;q=0.7,en-US;q=0.6",
            "Cookie": f"timezoneOffset={utc_offset_seconds},0",
        }

        try:
            response = await self._request(
                "GET",
                f"https://steamcommunity.com/profiles/{steam_id}",
                headers=headers,
            )
            if response.status_code != 200:
                logger.warning(
                    f"抓取 Steam 主页 {steam_id} 失败，状态码 {response.status_code}"
                )
                return None
            html = response.text
        except httpx.RequestError as exc:
            logger.warning(f"抓取 Steam 主页 {steam_id} 网络异常: {exc!r}")
            return None

        soup = BeautifulSoup(html, "html.parser")
        player_name = _extract_profile_name(soup, html)
        if player_name is None:
            logger.warning(f"Steam 主页 {steam_id} 缺少有效玩家资料，放弃渲染")
            return None

        description = _extract_profile_description(html)
        theme_id = _extract_profile_theme(soup)
        location, flag_url = _extract_profile_location(soup)
        level = _extract_profile_level(soup)
        fav_badge_spec = _extract_favorite_badge_spec(soup)
        status_kind, status_text, status_game_name = _extract_profile_status(soup)
        (
            awards_count,
            award_urls,
            badges_count,
            badge_urls,
            count_links,
            groups_count,
            primary_group_spec,
        ) = _extract_profile_sidebar_specs(soup)
        is_private = soup.find("div", class_="profile_private_info") is not None

        bg_url = _extract_profile_background_url(soup, html)
        av_url = _extract_profile_avatar_url(soup, html)
        frame_url = _extract_profile_avatar_frame_url(soup)

        play_time_match = re.search(
            r'<div class="recentgame_quicklinks recentgame_recentplaytime">\s*<div>(.*?)</div>',
            html,
        )
        recent_2_week = play_time_match.group(1).strip() if play_time_match else None

        # steam info 为低频手动指令，专属图片全部直接内存拉取（cache_file=None）不落盘。
        async def _load_optional(url: str | None) -> bytes | None:
            return await self._fetch_optional(url) if url else None

        async def _load_avatar() -> bytes:
            if not av_url:
                return self._default_avatar
            return await self._fetch_cached(av_url, self._default_avatar)

        async def _load_fav_badge() -> ProfileBadge | None:
            if fav_badge_spec is None:
                return None
            name, xp, icon_url = fav_badge_spec
            icon = await self._fetch_optional(icon_url)
            return ProfileBadge(name=name, xp=xp, icon=icon) if icon else None

        async def _load_icon_list(urls: Sequence[str]) -> list[bytes]:
            if not urls:
                return []
            fetched = await asyncio.gather(*(self._fetch_optional(u) for u in urls))
            return [img for img in fetched if img is not None]

        async def _load_primary_group() -> ProfilePrimaryGroup | None:
            if primary_group_spec is None:
                return None
            name, member_count, avatar_url = primary_group_spec
            avatar_bytes = await _load_optional(avatar_url)
            return ProfilePrimaryGroup(
                name=name, member_count=member_count, avatar=avatar_bytes
            )

        async with asyncio.TaskGroup() as tg:
            t_background = tg.create_task(_load_optional(bg_url))
            t_avatar = tg.create_task(_load_avatar())
            t_avatar_frame = tg.create_task(_load_optional(frame_url))
            t_flag_image = tg.create_task(_load_optional(flag_url))
            t_favorite_badge = tg.create_task(_load_fav_badge())
            t_award_icons = tg.create_task(_load_icon_list(award_urls))
            t_badge_icons = tg.create_task(_load_icon_list(badge_urls))
            t_primary_group = tg.create_task(_load_primary_group())
            t_games = tg.create_task(self._parse_recent_games(soup))

        return PlayerProfile(
            player_name=player_name,
            description=description,
            avatar=t_avatar.result(),
            avatar_frame=t_avatar_frame.result(),
            background=t_background.result(),
            theme_id=theme_id,
            location=location,
            flag_image=t_flag_image.result(),
            level=level,
            favorite_badge=t_favorite_badge.result(),
            status_kind=status_kind,
            status_text=status_text,
            status_game_name=status_game_name,
            awards_count=awards_count,
            award_icons=t_award_icons.result(),
            badges_count=badges_count,
            badge_icons=t_badge_icons.result(),
            count_links=count_links,
            groups_count=groups_count,
            primary_group=t_primary_group.result(),
            recent_2_week_play_time=recent_2_week,
            games=t_games.result(),
            is_private=is_private,
        )

    async def _parse_recent_games(self, soup: BeautifulSoup) -> list[RecentGame]:
        """解析个人主页 HTML 中的近期游玩列表并并发内存拉取胶囊封面与成就图标。"""
        game_tags = [
            tag
            for tag in soup.find_all("div", class_="recent_game")
            if isinstance(tag, Tag)
        ][:3]
        if not game_tags:
            return []

        async def _parse_one(game: Tag) -> RecentGame:
            name_el = game.find("div", class_="game_name")
            game_name = name_el.get_text(" ", strip=True) if name_el else ""
            capsule_el = game.find("img", class_="game_capsule")
            image_url = (
                _is_http_url(capsule_el.get("src"))
                if isinstance(capsule_el, Tag)
                else None
            )

            details_el = game.find("div", class_="game_info_details")
            details_text = details_el.get_text("\n", strip=True) if details_el else ""
            play_time_match = re.search(r"总时数\s*(.*?)\s*小时", details_text)
            play_time = play_time_match.group(1) if play_time_match else ""
            last_played_match = re.search(r"最后运行日期：(.*? 日)", details_text)
            last_played = (
                f"最后运行日期：{last_played_match.group(1)}"
                if last_played_match is not None
                else ""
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
                    _is_http_url(img_el.get("src")) if isinstance(img_el, Tag) else None
                )
                if ach_url is not None:
                    ach_specs.append((str(ach.get("data-tooltip-text", "")), ach_url))

            completed: int | None = None
            total: int | None = None
            rare_text: str | None = None
            summary = game.find("span", class_="game_info_achievement_summary")
            if isinstance(summary, Tag):
                parsed_progress = _parse_achievement_progress(
                    summary.get_text(" ", strip=True)
                )
                if parsed_progress is not None:
                    completed, total = parsed_progress
                rare_el = summary.find("span", class_="num_rare")
                if isinstance(rare_el, Tag):
                    rare_text = rare_el.get_text(" ", strip=True) or None

            ribbon_group = game.find("span", class_="showcase_completion_ribbon_group")
            ribbon_classes = (
                ribbon_group.get("class") if isinstance(ribbon_group, Tag) else None
            )
            has_ribbon = isinstance(ribbon_classes, list) and (
                "empty" not in ribbon_classes
            )
            is_perfect = has_ribbon or (
                completed is not None
                and total is not None
                and total > 0
                and completed >= total
            )

            async def _load_capsule() -> bytes:
                if image_url is None:
                    return self._default_header
                return await self._fetch_cached(image_url, self._default_header)

            async def _load_achievements() -> list[AchievementItem]:
                if not ach_specs:
                    return []
                return list(
                    await asyncio.gather(
                        *(
                            self._fetch_achievement(name, url)
                            for name, url in ach_specs[:5]
                        )
                    )
                )

            game_image, achievements = await asyncio.gather(
                _load_capsule(),
                _load_achievements(),
            )

            return RecentGame(
                game_name=game_name,
                game_image=game_image,
                play_time=play_time,
                last_played=last_played,
                achievements=achievements,
                completed_achievements=completed,
                total_achievements=total,
                rare_achievements_text=rare_text,
                is_perfect=is_perfect,
            )

        return list(await asyncio.gather(*(_parse_one(tag) for tag in game_tags)))

    async def _fetch_achievement(self, name: str, url: str) -> AchievementItem:
        if not url:
            return AchievementItem(name=name, image=self._default_achievement)
        image = await self._fetch_cached(url, self._default_achievement)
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
        retries = self._max_retries if max_retries is None else max_retries

        for api_key in self._api_keys:
            for attempt in range(retries + 1):
                # 仅在单次 HTTP 请求期间持有信号量，失败重试休眠前立即释放。
                try:
                    if semaphore is not None:
                        async with semaphore:
                            response = await self._request(
                                "GET",
                                url,
                                params={"key": api_key, **params},
                            )
                    else:
                        response = await self._request(
                            "GET",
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
        self,
        url: str,
        *,
        cache_file: Path | None = None,
        ttl: int | None = None,
    ) -> bytes | None:
        data = await self._fetch_cached(url, b"", cache_file=cache_file, ttl=ttl)
        return data or None

    async def _fetch_cached(
        self,
        url: str,
        default: bytes,
        *,
        cache_file: Path | None = None,
        ttl: int | None = None,
    ) -> bytes:
        """获取远程二进制资源并支持 TTL 磁盘缓存，实际网络请求受总并发上限保护。"""
        if cache_file is not None:
            cached = await self._read_fresh_cache(cache_file, ttl=ttl)
            if cached is not None:
                return cached

        try:
            async with self._asset_semaphore:
                response = await self._request("GET", url)
        except Exception as exc:
            logger.debug(f"拉取远程图片失败 {url}: {exc!r}")
            return default
        if response.status_code == 200 and _is_valid_image_response(response):
            if cache_file is not None:
                await self._write_cache_bytes(cache_file, response.content)
            return response.content
        return default
