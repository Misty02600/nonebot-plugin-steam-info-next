"""Steam 播报开关与忽略游戏列表命令处理器。"""

from __future__ import annotations

from nonebot_plugin_alconna import Match, UniMessage
from nonebot_plugin_uniref import RefContext

from ..runtime import get_config, get_store
from .depends import AdminGuard, SceneGuard
from .matcher import (
    steam_disable_cmd,
    steam_enable_cmd,
    steam_ignore_add_cmd,
    steam_ignore_cmd,
    steam_ignore_del_cmd,
    steam_library_cmd,
    steam_library_off_cmd,
    steam_library_on_cmd,
)


def _extract_game_name(game: Match[UniMessage]) -> str:
    """从 AllParam 匹配结果中提取并规范化游戏名或 AppID。"""
    return " ".join(game.result.extract_plain_text().split()) if game.available else ""


@steam_enable_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def enable_handle(refs: RefContext) -> None:
    get_store().enable(refs.scene_ref)
    await UniMessage("已启用 Steam 播报").finish()


@steam_disable_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def disable_handle(refs: RefContext) -> None:
    get_store().disable(refs.scene_ref)
    await UniMessage("已禁用 Steam 播报").finish()


@steam_library_cmd.handle(parameterless=[SceneGuard])
async def library_status_handle(refs: RefContext) -> None:
    if get_store().is_owned_games_enabled(refs.scene_ref):
        await UniMessage("当前新游戏入库播报已开启").finish()
    await UniMessage("当前新游戏入库播报已关闭").finish()


@steam_library_on_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def library_on_handle(refs: RefContext) -> None:
    get_store().enable_owned_games(refs.scene_ref)
    await UniMessage("已开启新游戏入库播报").finish()


@steam_library_off_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def library_off_handle(refs: RefContext) -> None:
    get_store().disable_owned_games(refs.scene_ref)
    await UniMessage("已关闭新游戏入库播报").finish()


@steam_ignore_cmd.handle(parameterless=[SceneGuard])
async def ignore_list_handle(refs: RefContext) -> None:
    default_ignored = get_config().steam_default_ignored_games
    scene_ignored = get_store().get_ignored_games(refs.scene_ref)
    if not default_ignored and not scene_ignored:
        await UniMessage("当前没有忽略的游戏").finish()

    lines: list[str] = []
    if default_ignored:
        lines.append(f"默认忽略：{'、'.join(default_ignored)}")
    if scene_ignored:
        lines.append(f"本群忽略：{'、'.join(scene_ignored)}")
    await UniMessage("\n".join(lines)).finish()


@steam_ignore_add_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def ignore_add_handle(refs: RefContext, game: Match[UniMessage]) -> None:
    cleaned = _extract_game_name(game)
    if not cleaned:
        await UniMessage("用法：steam ignore [(add|del) <游戏名|AppID>]").finish()

    default_ignored = get_config().steam_default_ignored_games
    default_keys = {" ".join(item.split()).casefold() for item in default_ignored}
    if cleaned.casefold() in default_keys:
        await UniMessage("该游戏已在默认忽略列表中").finish()
    if not get_store().add_ignored_game(refs.scene_ref, cleaned):
        await UniMessage("该游戏已在忽略列表中").finish()
    await UniMessage(f"已忽略游戏：{cleaned}").finish()


@steam_ignore_del_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def ignore_del_handle(refs: RefContext, game: Match[UniMessage]) -> None:
    cleaned = _extract_game_name(game)
    if not cleaned:
        await UniMessage("用法：steam ignore [(add|del) <游戏名|AppID>]").finish()

    removed = get_store().remove_ignored_game(refs.scene_ref, cleaned)
    if removed is not None:
        await UniMessage(f"已移除忽略游戏：{removed}").finish()

    default_ignored = get_config().steam_default_ignored_games
    default_keys = {" ".join(item.split()).casefold() for item in default_ignored}
    if cleaned.casefold() in default_keys:
        await UniMessage("该游戏在默认忽略列表中，请通过配置调整").finish()
    await UniMessage("忽略列表中没有该游戏").finish()
