"""Steam 播报开关与忽略游戏列表命令处理器。"""

from __future__ import annotations

from nonebot_plugin_alconna import Match, UniMessage
from nonebot_plugin_uniref import RefContext

from .. import tasks
from ..runtime import (
    get_owned_games_store,
    get_steam_client,
    get_store,
    schedule_owned_games_refresh,
)
from .depends import AdminGuard, SceneGuard
from .matcher import (
    steam_ignore_add_cmd,
    steam_ignore_cmd,
    steam_ignore_del_cmd,
    steam_library_cmd,
    steam_library_off_cmd,
    steam_library_on_cmd,
    steam_play_cmd,
    steam_play_off_cmd,
    steam_play_on_cmd,
)


def _extract_game_name(game: Match[UniMessage]) -> str:
    """从 AllParam 匹配结果中提取并规范化游戏名或 AppID。"""
    return " ".join(game.result.extract_plain_text().split()) if game.available else ""


@steam_play_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def play_status_handle(refs: RefContext) -> None:
    if get_store().is_enabled(refs.scene_ref, "play"):
        await UniMessage("当前游玩状态播报已开启").finish()
    await UniMessage("当前游玩状态播报已关闭").finish()


@steam_play_on_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def play_on_handle(refs: RefContext) -> None:
    get_store().set_enabled(refs.scene_ref, "play", True)
    await UniMessage("已开启游玩状态播报").finish()


@steam_play_off_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def play_off_handle(refs: RefContext) -> None:
    get_store().set_enabled(refs.scene_ref, "play", False)
    tasks.baselines.pop(refs.scene_ref, None)
    await UniMessage("已关闭游玩状态播报").finish()


@steam_library_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def library_status_handle(refs: RefContext) -> None:
    if get_store().is_enabled(refs.scene_ref, "library"):
        await UniMessage("当前新游戏入库播报已开启").finish()
    await UniMessage("当前新游戏入库播报已关闭").finish()


@steam_library_on_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def library_on_handle(refs: RefContext) -> None:
    scene_store = get_store()
    was_enabled = scene_store.is_enabled(refs.scene_ref, "library")
    scene_store.set_enabled(refs.scene_ref, "library", True)
    if not was_enabled:
        steam_ids = scene_store.get_all_steam_ids(refs.scene_ref)
        if steam_ids:
            schedule_owned_games_refresh(
                steam_ids,
                client=get_steam_client(),
                owned_store=get_owned_games_store(),
                scene_store=scene_store,
                exclude_scene=refs.scene_ref,
            )
    await UniMessage("已开启新游戏入库播报").finish()


@steam_library_off_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def library_off_handle(refs: RefContext) -> None:
    get_store().set_enabled(refs.scene_ref, "library", False)
    await UniMessage("已关闭新游戏入库播报").finish()


@steam_ignore_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def ignore_list_handle(refs: RefContext) -> None:
    scene_ignored = get_store().get_ignored_games(refs.scene_ref)
    if not scene_ignored:
        await UniMessage("当前没有忽略的游戏").finish()
    await UniMessage(f"当前忽略的游戏：{'、'.join(scene_ignored)}").finish()


@steam_ignore_add_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def ignore_add_handle(refs: RefContext, game: Match[UniMessage]) -> None:
    cleaned = _extract_game_name(game)
    if not cleaned:
        await UniMessage("用法：steam ignore [(add|del) <游戏名|AppID>]").finish()
    if not get_store().add_ignored_game(refs.scene_ref, cleaned):
        await UniMessage("该游戏已在忽略列表中").finish()
    await UniMessage(f"已忽略游戏：{cleaned}").finish()


@steam_ignore_del_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def ignore_del_handle(refs: RefContext, game: Match[UniMessage]) -> None:
    cleaned = _extract_game_name(game)
    if not cleaned:
        await UniMessage("用法：steam ignore [(add|del) <游戏名|AppID>]").finish()
    removed = get_store().remove_ignored_game(refs.scene_ref, cleaned)
    if removed is None:
        await UniMessage("忽略列表中没有该游戏").finish()
    await UniMessage(f"已移除忽略游戏：{removed}").finish()
