"""Steam 账号绑定、解绑及退群自动清理处理器。"""

from __future__ import annotations

from nonebot.adapters import Bot, Event
from nonebot.log import logger
from nonebot_plugin_alconna import At, AtAll, Match, UniMessage
from nonebot_plugin_uninfo import Uninfo
from nonebot_plugin_uniref import RefContext, RefUnavailableError, SceneKind, SceneRef

from ...infra.steam_client import SteamAPIUnavailable
from ...models import PlayerSummary
from ...utils import parse_steam_id
from ..runtime import (
    get_owned_games_store,
    get_steam_client,
    get_store,
    schedule_owned_games_refresh,
)
from .depends import ADMIN_PERMISSION, SceneGuard
from .matcher import (
    steam_bind_cmd,
    steam_member_leave_notice,
    steam_unbind_cmd,
)


def _prune_orphan_baseline(steam_id: str) -> None:
    """当账号在所有场景都已解绑时清理其旧游戏库基线，防止日后重绑误报历史积压。"""
    if get_store().has_steam_id_anywhere(steam_id):
        return
    owned_store = get_owned_games_store()
    if not owned_store.has_baseline(steam_id):
        return
    try:
        with owned_store.transaction():
            owned_store.remove_baseline(steam_id)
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
async def bind_handle(
    bot: Bot,
    event: Event,
    refs: RefContext,
    steam_id: Match[str],
    target: Match[At | AtAll],
) -> None:
    is_other = False
    if target.available:
        at = target.result
        if not isinstance(at, At) or at.flag != "user":
            await UniMessage("请 @ 具体群成员").finish()
        if at.target == bot.self_id:
            await UniMessage("不能为机器人绑定 Steam 账号").finish()
        try:
            resolved_user = refs.build_user_ref(at.target)
        except (ValueError, RefUnavailableError):
            await UniMessage("请 @ 具体群成员").finish()
        if resolved_user != refs.user_ref:
            if not await ADMIN_PERMISSION(bot, event):
                await UniMessage("仅管理员可以为其他成员绑定账号").finish()
            is_other = True
        target_user = resolved_user
    else:
        target_user = refs.user_ref

    parsed_id = parse_steam_id(steam_id.result) if steam_id.available else None
    if parsed_id is None:
        await UniMessage(
            "请输入正确的 SteamID 或好友代码，格式：steam bind <SteamID|好友代码> [@用户]"
        ).finish()

    player, api_unavailable = await _verify_steam_account(parsed_id)
    scene_store = get_store()
    previous_bind = scene_store.get_bind(refs.scene_ref, target_user)
    previous_steam_id = previous_bind.steam_id if previous_bind is not None else None
    try:
        parent_scene = refs.parent_scene_ref
    except (RefUnavailableError, ValueError, TypeError):
        parent_scene = None
    result = scene_store.bind(
        refs.scene_ref, target_user, parsed_id, parent_scene=parent_scene
    )
    if result == "occupied":
        await UniMessage("该 Steam 账号已被其他成员绑定").finish()

    if previous_steam_id is not None and previous_steam_id != parsed_id:
        _prune_orphan_baseline(previous_steam_id)
    if previous_steam_id != parsed_id:
        schedule_owned_games_refresh(
            [parsed_id],
            client=get_steam_client(),
            owned_store=get_owned_games_store(),
            scene_store=scene_store,
            exclude_scene=refs.scene_ref,
        )
    label = _format_account_label(parsed_id, player)
    suffix = "（暂无法连接 Steam API 校验，已先保存）" if api_unavailable else ""

    if is_other:
        action = "更新" if result == "updated" else "绑定"
        await UniMessage(f"已为该用户{action} SteamID：{label}{suffix}").finish()
    if result == "updated":
        await UniMessage(f"已更新你的 SteamID 为 {label}{suffix}").finish()
    await UniMessage(f"已绑定你的 SteamID 为 {label}{suffix}").finish()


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


@steam_member_leave_notice.handle()
async def member_leave_handle(
    bot: Bot,
    event: Event,
    session: Uninfo,
    refs: RefContext,
) -> None:
    """监听跨平台退群/退服通知并静默清理离开成员的 Steam 绑定与孤立游戏库基线。"""
    if getattr(event, "sub_type", None) == "kick_me":
        return
    try:
        scene = refs.scene_ref
        user = refs.user_ref
    except (RefUnavailableError, ValueError, TypeError):
        return

    if session.user.id == bot.self_id or user.id == bot.self_id:
        return

    scene_store = get_store()
    if scene.type in (SceneKind.GROUP, SceneKind.CHANNEL_TEXT):
        removed = scene_store.unbind(scene, user)
        # Telegram 论坛话题以 CHANNEL_TEXT 存盘、父场景为 GUILD:<chat_id>，但退群通知只给 GROUP:<chat_id>，
        # 顺带按父级 GUILD 清理该群下的话题绑定（普通群无匹配记录直接空返回）。
        topic_removed = (
            scene_store.unbind_by_parent(
                SceneRef(scene.namespace, SceneKind.GUILD, scene.id), user
            )
            if scene.type is SceneKind.GROUP
            else []
        )
        all_removed = [*([] if removed is None else [removed]), *topic_removed]
        for steam_id in {record.steam_id for record in all_removed}:
            _prune_orphan_baseline(steam_id)
        if all_removed:
            logger.info(
                f"成员 {user.encode()} 离开场景 {scene.encode()}，已自动解绑 {len(all_removed)} 条 Steam 绑定"
            )
        return

    if scene.type is SceneKind.GUILD:
        removed_records = scene_store.unbind_by_parent(scene, user)
        for steam_id in {record.steam_id for record in removed_records}:
            _prune_orphan_baseline(steam_id)
        if removed_records:
            logger.info(
                f"成员 {user.encode()} 离开服务器 {scene.encode()}，已联动解绑 {len(removed_records)} 条 Steam 绑定"
            )
