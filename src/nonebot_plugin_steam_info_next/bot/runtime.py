"""跨入口共用的进程级实例薄装配层。"""

from __future__ import annotations

from functools import cache
from pathlib import Path

import nonebot
import nonebot_plugin_localstore as store

from ..config import Config
from ..infra.render import SteamCardRenderer
from ..infra.steam_client import SteamAPIClient
from ..infra.storage import OwnedGamesStore, SceneStore
from ..services import SteamInfoState
from .availability import SceneAvailability


@cache
def get_config() -> Config:
    return nonebot.get_plugin_config(Config)


@cache
def get_store() -> SceneStore:
    data_dir = store.get_plugin_data_dir()
    return SceneStore(data_dir / "groups.json")


@cache
def get_owned_games_store() -> OwnedGamesStore:
    data_dir = store.get_plugin_data_dir()
    return OwnedGamesStore(data_dir / "owned_games.json")


@cache
def get_steam_client() -> SteamAPIClient:
    cfg = get_config()
    cache_dir = store.get_plugin_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    return SteamAPIClient(
        api_keys=cfg.steam_api_key,
        cache_dir=cache_dir,
        proxy=cfg.steam_proxy,
        max_retries=cfg.steam_api_max_retries,
        batch_delay=cfg.steam_api_batch_delay,
        backoff_factor=cfg.steam_api_backoff_factor,
        cache_ttl=cfg.steam_cache_ttl,
        itad_api_key=cfg.steam_itad_api_key,
    )


@cache
def get_steam_state() -> SteamInfoState:
    return SteamInfoState(stop_confirm_count=get_config().steam_stop_confirm_count)


@cache
def get_availability() -> SceneAvailability:
    return SceneAvailability()


def _resolve_font_path(raw: str) -> Path:
    path = Path(raw)
    return path if path.is_absolute() else (Path.cwd() / path).resolve()


@cache
def get_renderer() -> SteamCardRenderer:
    cfg = get_config()
    return SteamCardRenderer(
        light_font_path=_resolve_font_path(cfg.steam_font_light_path),
        regular_font_path=_resolve_font_path(cfg.steam_font_regular_path),
        bold_font_path=_resolve_font_path(cfg.steam_font_bold_path),
    )


async def close_resources() -> None:
    """进程退出时关闭已初始化的长连接客户端。"""
    if get_steam_client.cache_info().currsize > 0:
        await get_steam_client().aclose()
