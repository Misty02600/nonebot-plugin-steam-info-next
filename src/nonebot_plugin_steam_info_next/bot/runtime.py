"""跨入口共用的进程级实例薄装配层。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from functools import cache

import nonebot
import nonebot_plugin_localstore as store
from nonebot.log import logger
from nonebot_plugin_uniref import SceneRef

from ..config import Config
from ..infra.render import SteamCardRenderer
from ..infra.steam_client import SteamAPIClient, SteamAPIUnavailable
from ..infra.storage import OwnedGamesStore, SceneStore
from ..services import SteamInfoState
from .availability import SceneAvailability

background_tasks: set[asyncio.Task[None]] = set()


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
        itad_api_key=cfg.steam_itad_api_key,
    )


@cache
def get_steam_state() -> SteamInfoState:
    return SteamInfoState()


@cache
def get_availability() -> SceneAvailability:
    return SceneAvailability()


@cache
def get_renderer() -> SteamCardRenderer:
    return SteamCardRenderer()


def _other_library_enabled_steam_ids(
    scene_store: SceneStore, exclude_scene: SceneRef | None
) -> set[str]:
    """返回除 exclude_scene 外所有已开启入库播报的场景正在追踪的 Steam ID 集合。"""
    if exclude_scene is None:
        return set()
    return {
        sid
        for scene in scene_store.get_enabled_scenes("library")
        if scene != exclude_scene
        for sid in scene_store.get_all_steam_ids(scene)
    }


async def _refresh_owned_games_baselines(
    steam_ids: Sequence[str],
    *,
    client: SteamAPIClient,
    owned_store: OwnedGamesStore,
    scene_store: SceneStore,
    exclude_scene: SceneRef | None = None,
) -> None:
    """后台静默拉取并合并指定 Steam 账号的已拥有游戏基线，防止重绑或重开后播报历史积压。"""
    fetched: list[tuple[str, list[str]]] = []
    for steam_id in steam_ids:
        try:
            games = await client.get_owned_games(steam_id)
        except SteamAPIUnavailable as exc:
            logger.debug(f"后台刷新 Steam 账号 {steam_id} 游戏库基线失败: {exc}")
            continue
        except Exception as exc:
            logger.debug(f"后台刷新 Steam 账号 {steam_id} 游戏库基线异常: {exc!r}")
            continue
        if not isinstance(games, list):
            continue
        fetched.append((steam_id, [game.app_id for game in games]))

    if not fetched:
        return

    try:
        with owned_store.transaction():
            other_enabled = _other_library_enabled_steam_ids(scene_store, exclude_scene)
            for steam_id, app_ids in fetched:
                # 若账号在拉取期间已被全部解绑，不复活孤立基线；
                # 若已有基线且其他开启入库播报的场景仍在追踪，不吞掉其他群待播报的新游戏。
                if not scene_store.has_steam_id_anywhere(steam_id):
                    continue
                if owned_store.has_baseline(steam_id) and steam_id in other_enabled:
                    continue
                owned_store.merge_baseline(steam_id, app_ids)
    except OSError as exc:
        logger.warning(f"保存后台刷新的游戏库基线失败: {exc!r}")


def schedule_owned_games_refresh(
    steam_ids: Sequence[str],
    *,
    client: SteamAPIClient | None = None,
    owned_store: OwnedGamesStore | None = None,
    scene_store: SceneStore | None = None,
    exclude_scene: SceneRef | None = None,
) -> None:
    """派发不阻塞命令回复的后台任务，静默刷新并合并已拥有游戏基线。"""
    resolved_owned = get_owned_games_store() if owned_store is None else owned_store
    resolved_store = get_store() if scene_store is None else scene_store
    unique_ids = list(dict.fromkeys(steam_ids))
    if exclude_scene is not None:
        other_enabled = _other_library_enabled_steam_ids(resolved_store, exclude_scene)
        unique_ids = [
            sid
            for sid in unique_ids
            if not resolved_owned.has_baseline(sid) or sid not in other_enabled
        ]
    if not unique_ids:
        return
    task = asyncio.create_task(
        _refresh_owned_games_baselines(
            unique_ids,
            client=get_steam_client() if client is None else client,
            owned_store=resolved_owned,
            scene_store=resolved_store,
            exclude_scene=exclude_scene,
        )
    )
    background_tasks.add(task)
    task.add_done_callback(background_tasks.discard)


async def close_resources() -> None:
    """进程退出时取消后台预热任务并关闭已初始化的长连接客户端。"""
    tasks = list(background_tasks)
    for task in tasks:
        task.cancel()
    if tasks:
        await asyncio.gather(*tasks, return_exceptions=True)
    background_tasks.clear()
    if get_steam_client.cache_info().currsize > 0:
        await get_steam_client().aclose()
