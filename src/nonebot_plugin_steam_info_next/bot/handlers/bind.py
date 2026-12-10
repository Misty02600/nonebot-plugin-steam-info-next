"""Steam 账号绑定、解绑与群内昵称命令处理器。"""

from __future__ import annotations

from arclet.alconna import Alconna, AllParam, Args, CommandMeta
from nonebot_plugin_alconna import Match, UniMessage, on_alconna
from nonebot_plugin_uniref import RefContext

from ...utils import parse_steam_id
from ..runtime import get_store
from .depends import SceneGuard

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

unbind = on_alconna(
    Alconna(
        "steamunbind",
        meta=CommandMeta(
            description="解绑当前群/频道的 Steam 账号",
            usage="steamunbind",
            example="steamunbind",
        ),
    ),
    aliases={"解绑steam"},
    use_cmd_start=True,
    priority=10,
    block=True,
)

set_nickname = on_alconna(
    Alconna(
        "steamnickname",
        Args["nickname?#群内展示昵称", AllParam],
        meta=CommandMeta(
            description="设置当前群/频道 Steam 播报中的展示昵称",
            usage="steamnickname <昵称>",
            example="steamnickname 小明",
        ),
    ),
    aliases={"steam昵称"},
    use_cmd_start=True,
    priority=10,
    block=True,
)


@bind.handle(parameterless=[SceneGuard])
async def bind_handle(refs: RefContext, steam_id: Match[str]) -> None:
    raw_id = steam_id.result.strip() if steam_id.available else ""
    parsed_id = parse_steam_id(raw_id) if raw_id else None
    if parsed_id is None:
        await UniMessage(
            "请输入正确的 Steam ID 或 Steam好友代码，格式: steambind <Steam ID 或好友代码>"
        ).finish()

    if get_store().bind(refs.scene_ref, refs.user_ref, parsed_id):
        await UniMessage(f"已更新你的 Steam ID 为 {parsed_id}").finish()
    await UniMessage(f"已绑定你的 Steam ID 为 {parsed_id}").finish()


@unbind.handle(parameterless=[SceneGuard])
async def unbind_handle(refs: RefContext) -> None:
    scene_store = get_store()
    if scene_store.get_bind(refs.scene_ref, refs.user_ref) is not None:
        scene_store.remove_bind(refs.scene_ref, refs.user_ref)
        await UniMessage("已解绑 Steam ID").finish()
    await UniMessage("未绑定 Steam ID").finish()


@set_nickname.handle(parameterless=[SceneGuard])
async def set_nickname_handle(
    refs: RefContext,
    nickname: Match[UniMessage],
) -> None:
    cleaned = nickname.result.extract_plain_text().strip() if nickname.available else ""
    if not cleaned:
        await UniMessage("请输入昵称，格式: steamnickname <昵称>").finish()

    if not get_store().set_nickname(refs.scene_ref, refs.user_ref, cleaned):
        await UniMessage(
            "未绑定 Steam ID，请先使用 steambind 绑定 Steam ID 后再设置昵称"
        ).finish()

    await UniMessage(f"已设置你的昵称为 {cleaned}，将在 Steam 播报中显示").finish()
