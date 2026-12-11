"""Steam 账号绑定、添加与解绑命令处理器。"""

from __future__ import annotations

from arclet.alconna import Alconna, Args, CommandMeta
from nonebot.adapters import Bot, Event
from nonebot_plugin_alconna import At, Match, UniMessage, on_alconna
from nonebot_plugin_uniref import RefContext

from ...infra.steam_client import SteamAPIUnavailable
from ...models import PlayerSummary
from ...utils import parse_steam_id
from ..runtime import get_steam_client, get_store
from .depends import ADMIN_PERMISSION, AdminGuard, SceneGuard

bind = on_alconna(
    Alconna(
        "steambind",
        Args["steam_id?#Steam ID 或好友代码", str],
        meta=CommandMeta(
            description="绑定或更新当前群/频道的 Steam 账号",
            usage="steambind <Steam ID 或好友代码>",
            example="steambind 123456789",
        ),
    ),
    aliases={"绑定steam"},
    use_cmd_start=True,
    priority=10,
    block=True,
)

add_watch = on_alconna(
    Alconna(
        "steamadd",
        Args["steam_id?#Steam ID 或好友代码", str],
        meta=CommandMeta(
            description="添加 Steam 账号（仅管理员）",
            usage="steamadd <Steam ID 或好友代码>",
            example="steamadd 123456789",
        ),
    ),
    aliases={"添加steam"},
    use_cmd_start=True,
    priority=10,
    block=True,
)

unbind = on_alconna(
    Alconna(
        "steamunbind",
        Args["target?#@某人、Steam ID 或好友代码", At | str],
        meta=CommandMeta(
            description="解绑当前群/频道的 Steam 账号",
            usage="steamunbind [@某人 | Steam ID | 好友代码]",
            example="steamunbind\nsteamunbind 123456789",
        ),
    ),
    aliases={"解绑steam"},
    use_cmd_start=True,
    priority=10,
    block=True,
)


async def _verify_steam_account(steam_id: str) -> tuple[PlayerSummary | None, bool]:
    """校验 Steam ID 是否存在；返回 (玩家摘要, API 是否不可用)。"""
    try:
        player = await get_steam_client().lookup_player(steam_id)
    except SteamAPIUnavailable:
        return None, True
    if player is None:
        await UniMessage("未找到该 Steam 账号，请检查输入").finish()
    return player, False


def _format_account_label(steam_id: str, player: PlayerSummary | None) -> str:
    return f"{player.persona_name}（{steam_id}）" if player is not None else steam_id


@bind.handle(parameterless=[SceneGuard])
async def bind_handle(refs: RefContext, steam_id: Match[str]) -> None:
    parsed_id = parse_steam_id(steam_id.result) if steam_id.available else None
    if parsed_id is None:
        await UniMessage(
            "请输入正确的 Steam ID 或 Steam好友代码，格式: steambind <Steam ID 或好友代码>"
        ).finish()

    player, api_unavailable = await _verify_steam_account(parsed_id)
    result = get_store().bind(refs.scene_ref, refs.user_ref, parsed_id)
    if result == "occupied":
        await UniMessage("该 Steam 账号已被其他成员绑定").finish()

    label = _format_account_label(parsed_id, player)
    suffix = "（暂无法连接 Steam API 校验，已先保存）" if api_unavailable else ""

    if result == "updated":
        await UniMessage(f"已更新你的 Steam ID 为 {label}{suffix}").finish()
    await UniMessage(f"已绑定你的 Steam ID 为 {label}{suffix}").finish()


@add_watch.handle(parameterless=[SceneGuard, AdminGuard])
async def add_watch_handle(refs: RefContext, steam_id: Match[str]) -> None:
    parsed_id = parse_steam_id(steam_id.result) if steam_id.available else None
    if parsed_id is None:
        await UniMessage(
            "请输入正确的 Steam ID 或 Steam好友代码，格式: steamadd <Steam ID 或好友代码>"
        ).finish()

    player, api_unavailable = await _verify_steam_account(parsed_id)
    result = get_store().add_watch(refs.scene_ref, parsed_id)
    if result == "occupied":
        await UniMessage("该 Steam 账号已被其他成员绑定").finish()
    if result == "exists":
        await UniMessage("该 Steam 账号已添加").finish()

    label = _format_account_label(parsed_id, player)
    suffix = "（暂无法连接 Steam API 校验，已先保存）" if api_unavailable else ""
    await UniMessage(f"已添加 Steam 账号：{label}{suffix}").finish()


@unbind.handle(parameterless=[SceneGuard])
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
            await UniMessage("未绑定 Steam ID").finish()
        await UniMessage("已解绑 Steam ID").finish()

    if not await ADMIN_PERMISSION(bot, event):
        await UniMessage("仅管理员可以解绑其他账号").finish()

    value = target.result
    if isinstance(value, At):
        if value.flag != "user":
            await UniMessage("请 @ 具体群成员或输入 Steam ID / 好友代码").finish()
        if scene_store.remove_bind(scene, refs.build_user_ref(value.target)) is None:
            await UniMessage("该用户未绑定 Steam ID").finish()
        await UniMessage("已解绑该用户的 Steam ID").finish()

    parsed_id = parse_steam_id(value)
    if parsed_id is None:
        await UniMessage("请输入正确的 Steam ID 或好友代码").finish()

    removed = scene_store.remove_bind_by_steam_id(scene, parsed_id)
    if removed is None:
        await UniMessage("未绑定该 Steam ID").finish()
    await UniMessage(f"已解绑 Steam ID：{removed.steam_id}").finish()
