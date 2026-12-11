"""Steam 账号绑定、添加与解绑命令处理器。"""

from __future__ import annotations

import asyncio

from nonebot.adapters import Bot, Event
from nonebot.log import logger
from nonebot_plugin_alconna import At, Match, UniMessage
from nonebot_plugin_uniref import RefContext

from ...infra.steam_client import SteamAPIUnavailable
from ...models import PlayerSummary
from ...utils import parse_steam_id
from ..runtime import get_owned_games_store, get_steam_client, get_store
from .depends import ADMIN_PERMISSION, AdminGuard, SceneGuard
from .matcher import steam_add_cmd, steam_bind_cmd, steam_unbind_cmd

_background_tasks: set[asyncio.Task[None]] = set()


async def _warmup_owned_games_baseline(steam_id: str) -> None:
    """后台静默拉取并建立新绑定 Steam 账号的已拥有游戏基线。"""
    owned_store = get_owned_games_store()
    if owned_store.has_baseline(steam_id):
        return
    try:
        games = await get_steam_client().get_owned_games(steam_id)
    except SteamAPIUnavailable as exc:
        logger.debug(f"后台建立 Steam 账号 {steam_id} 游戏库基线失败: {exc}")
        return
    except Exception as exc:
        logger.debug(f"后台建立 Steam 账号 {steam_id} 游戏库基线异常: {exc!r}")
        return
    if not isinstance(games, list):
        return
    if owned_store.merge_baseline(steam_id, (game.app_id for game in games)):
        owned_store.save()


def _schedule_owned_games_warmup(steam_id: str) -> None:
    """当目标账号尚未建立游戏库基线时，派发不阻塞回复的后台拉取任务。"""
    if get_owned_games_store().has_baseline(steam_id):
        return
    task = asyncio.create_task(_warmup_owned_games_baseline(steam_id))
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def _verify_steam_account(steam_id: str) -> tuple[PlayerSummary | None, bool]:
    """校验 SteamID 是否存在；返回 (玩家摘要, API 是否不可用)。"""
    try:
        player = await get_steam_client().lookup_player(steam_id)
    except SteamAPIUnavailable:
        return None, True
    if player is None:
        await UniMessage("未找到该 Steam 账号，请检查输入").finish()
    return player, False


def _format_account_label(steam_id: str, player: PlayerSummary | None) -> str:
    return f"{player.persona_name}（{steam_id}）" if player is not None else steam_id


@steam_bind_cmd.handle(parameterless=[SceneGuard])
async def bind_handle(refs: RefContext, steam_id: Match[str]) -> None:
    parsed_id = parse_steam_id(steam_id.result) if steam_id.available else None
    if parsed_id is None:
        await UniMessage(
            "请输入正确的 SteamID 或好友代码，格式：steam bind <SteamID|好友代码>"
        ).finish()

    player, api_unavailable = await _verify_steam_account(parsed_id)
    result = get_store().bind(refs.scene_ref, refs.user_ref, parsed_id)
    if result == "occupied":
        await UniMessage("该 Steam 账号已被其他成员绑定").finish()

    _schedule_owned_games_warmup(parsed_id)
    label = _format_account_label(parsed_id, player)
    suffix = "（暂无法连接 Steam API 校验，已先保存）" if api_unavailable else ""

    if result == "updated":
        await UniMessage(f"已更新你的 SteamID 为 {label}{suffix}").finish()
    await UniMessage(f"已绑定你的 SteamID 为 {label}{suffix}").finish()


@steam_add_cmd.handle(parameterless=[SceneGuard, AdminGuard])
async def add_watch_handle(refs: RefContext, steam_id: Match[str]) -> None:
    parsed_id = parse_steam_id(steam_id.result) if steam_id.available else None
    if parsed_id is None:
        await UniMessage(
            "请输入正确的 SteamID 或好友代码，格式：steam add <SteamID|好友代码>"
        ).finish()

    player, api_unavailable = await _verify_steam_account(parsed_id)
    result = get_store().add_watch(refs.scene_ref, parsed_id)
    if result == "occupied":
        await UniMessage("该 Steam 账号已被其他成员绑定").finish()
    if result == "exists":
        await UniMessage("该 Steam 账号已添加").finish()

    _schedule_owned_games_warmup(parsed_id)
    label = _format_account_label(parsed_id, player)
    suffix = "（暂无法连接 Steam API 校验，已先保存）" if api_unavailable else ""
    await UniMessage(f"已添加 Steam 账号：{label}{suffix}").finish()


@steam_unbind_cmd.handle(parameterless=[SceneGuard])
async def unbind_handle(
    bot: Bot,
    event: Event,
    refs: RefContext,
    target: Match[At | str],
) -> None:
    scene_store = get_store()
    scene = refs.scene_ref

    if not target.available:
        if scene_store.remove_bind(scene, refs.user_ref) is None:
            await UniMessage("未绑定 SteamID").finish()
        await UniMessage("已解绑 SteamID").finish()

    if not await ADMIN_PERMISSION(bot, event):
        await UniMessage("仅管理员可以解绑其他账号").finish()

    value = target.result
    if isinstance(value, At):
        if value.flag != "user":
            await UniMessage("请 @ 具体群成员或输入 SteamID 或好友代码").finish()
        if scene_store.remove_bind(scene, refs.build_user_ref(value.target)) is None:
            await UniMessage("该用户未绑定 SteamID").finish()
        await UniMessage("已解绑该用户的 SteamID").finish()

    parsed_id = parse_steam_id(value)
    if parsed_id is None:
        await UniMessage("请输入正确的 SteamID 或好友代码").finish()

    removed = scene_store.remove_bind_by_steam_id(scene, parsed_id)
    if removed is None:
        await UniMessage("未绑定该 SteamID").finish()
    await UniMessage(f"已解绑 SteamID：{removed.steam_id}").finish()
