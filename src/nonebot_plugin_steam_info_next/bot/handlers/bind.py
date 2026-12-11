"""Steam 账号绑定、添加与解绑命令处理器。"""

from __future__ import annotations

from nonebot.adapters import Bot, Event
from nonebot.log import logger
from nonebot_plugin_alconna import At, Match, UniMessage
from nonebot_plugin_uniref import RefContext, RefUnavailableError

from ...infra.steam_client import SteamAPIUnavailable
from ...models import PlayerSummary
from ...utils import parse_steam_id
from ..runtime import (
    get_owned_games_store,
    get_steam_client,
    get_store,
    schedule_owned_games_refresh,
)
from .depends import ADMIN_PERMISSION, AdminGuard, SceneGuard
from .matcher import steam_add_cmd, steam_bind_cmd, steam_unbind_cmd


def _prune_orphan_baseline(steam_id: str) -> None:
    """当账号在所有场景都已解绑时清理其旧游戏库基线，防止日后重绑误报历史积压。"""
    if get_store().has_steam_id_anywhere(steam_id):
        return
    owned_store = get_owned_games_store()
    if owned_store.remove_baseline(steam_id):
        try:
            owned_store.save()
        except OSError as exc:
            logger.warning(f"清理 Steam 账号 {steam_id} 孤立游戏库基线失败: {exc!r}")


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
    scene_store = get_store()
    previous_bind = scene_store.get_bind(refs.scene_ref, refs.user_ref)
    result = scene_store.bind(refs.scene_ref, refs.user_ref, parsed_id)
    if result == "occupied":
        await UniMessage("该 Steam 账号已被其他成员绑定").finish()

    if previous_bind is not None and previous_bind.steam_id != parsed_id:
        _prune_orphan_baseline(previous_bind.steam_id)
    schedule_owned_games_refresh(
        [parsed_id],
        client=get_steam_client(),
        owned_store=get_owned_games_store(),
    )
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

    schedule_owned_games_refresh(
        [parsed_id],
        client=get_steam_client(),
        owned_store=get_owned_games_store(),
    )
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
        removed = scene_store.unbind(scene, refs.user_ref)
        if removed is None:
            await UniMessage("未绑定 SteamID").finish()
        _prune_orphan_baseline(removed.steam_id)
        await UniMessage("已解绑 SteamID").finish()

    if not await ADMIN_PERMISSION(bot, event):
        await UniMessage("仅管理员可以解绑其他账号").finish()

    value = target.result
    if isinstance(value, At):
        if value.flag != "user":
            await UniMessage("请 @ 具体群成员或输入 SteamID 或好友代码").finish()
        try:
            target_user = refs.build_user_ref(value.target)
        except (ValueError, RefUnavailableError):
            await UniMessage("请 @ 具体群成员或输入 SteamID 或好友代码").finish()
        removed = scene_store.unbind(scene, target_user)
        if removed is None:
            await UniMessage("该用户未绑定 SteamID").finish()
        _prune_orphan_baseline(removed.steam_id)
        await UniMessage("已解绑该用户的 SteamID").finish()

    parsed_id = parse_steam_id(value)
    if parsed_id is None:
        await UniMessage("请输入正确的 SteamID 或好友代码").finish()

    removed = scene_store.unbind(scene, parsed_id)
    if removed is None:
        await UniMessage("未绑定该 SteamID").finish()
    _prune_orphan_baseline(removed.steam_id)
    await UniMessage(f"已解绑 SteamID：{removed.steam_id}").finish()
