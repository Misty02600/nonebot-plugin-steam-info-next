"""Steam 好友状态查询、个人主页卡片与帮助命令处理器。"""

from __future__ import annotations

from arclet.alconna import Alconna, Args, CommandMeta
from nonebot.log import logger
from nonebot_plugin_alconna import At, Image, Match, UniMessage, on_alconna
from nonebot_plugin_uniref import RefContext, encode_ref

from ...services import build_friend_status_items
from ...utils import parse_steam_id, to_friend_code
from ..runtime import get_renderer, get_steam_client, get_store
from .depends import SceneGuard

check = on_alconna(
    Alconna(
        "steamcheck",
        meta=CommandMeta(
            description="查看当前群/频道已绑定成员的 Steam 好友状态总览图",
            usage="steamcheck",
            example="steamcheck",
        ),
    ),
    aliases={"查看steam", "查steam"},
    use_cmd_start=True,
    priority=10,
    block=True,
)

info = on_alconna(
    Alconna(
        "steaminfo",
        Args["target?#目标群友、Steam ID 或好友代码", At | str],
        meta=CommandMeta(
            description="查看自己、@群友或指定 Steam 账号的个人主页卡片",
            usage="steaminfo [@某人 | Steam ID | 好友代码]",
            example="steaminfo\nsteaminfo 123456789",
        ),
    ),
    aliases={"steam信息"},
    use_cmd_start=True,
    priority=10,
    block=True,
)

help_cmd = on_alconna(
    Alconna(
        "steamhelp",
        meta=CommandMeta(
            description="查看 Steam Info 插件的命令说明",
            usage="steamhelp",
            example="steamhelp",
        ),
    ),
    aliases={"steam帮助"},
    use_cmd_start=True,
    priority=10,
    block=True,
)

HELP_TEXT = """\
Steam Info 命令列表：
- steambind <Steam ID 或好友代码>：绑定 Steam 账号
- steamunbind：解绑 Steam 账号
- steamnickname <昵称>：设置群内展示昵称
- steamcheck：查看当前群/频道的 Steam 好友状态图
- steaminfo [@某人 | Steam ID | 好友代码]：查看 Steam 个人主页卡片
- steamenable / steamdisable：启用或禁用播报（仅管理员）
- steamupdate <名称> <图片>：更新当前场景的展示名称与头像（仅管理员）"""


@help_cmd.handle()
async def help_handle() -> None:
    await UniMessage(HELP_TEXT).finish()


@check.handle(parameterless=[SceneGuard])
async def check_handle(refs: RefContext) -> None:
    scene = refs.scene_ref
    scene_store = get_store()
    steam_ids = scene_store.get_all_steam_ids(scene)
    if not steam_ids:
        await UniMessage(
            "当前场景还没有绑定 Steam 账号，请先使用 steambind 进行绑定"
        ).finish()

    client = get_steam_client()
    players = await client.get_player_summaries(steam_ids)
    if not players:
        logger.warning(f"查询场景 {encode_ref(scene)} 好友状态返回空列表")
        await UniMessage("连接 Steam API 失败，请稍后重试").finish()

    friends = await build_friend_status_items(
        players, client, scene_store.get_nicknames(scene)
    )
    parent_avatar, parent_name = scene_store.get_info(scene)
    png_bytes = await get_renderer().render_friends_status(
        parent_avatar, parent_name, friends
    )
    await UniMessage(Image(raw=png_bytes)).finish()


@info.handle(parameterless=[SceneGuard])
async def info_handle(
    refs: RefContext,
    target: Match[At | str],
) -> None:
    scene = refs.scene_ref
    scene_store = get_store()

    if target.available:
        value = target.result
        if isinstance(value, At):
            if value.flag != "user":
                await UniMessage("请 @ 具体群成员或输入 Steam ID / 好友代码").finish()
            bind_record = scene_store.get_bind(scene, refs.build_user_ref(value.target))
            if bind_record is None:
                await UniMessage("该用户未绑定 Steam ID").finish()
            steam_id = bind_record.steam_id
        else:
            parsed = parse_steam_id(value)
            if parsed is None:
                await UniMessage("请输入正确的 Steam ID 或好友代码").finish()
            steam_id = parsed
    else:
        bind_record = scene_store.get_bind(scene, refs.user_ref)
        if bind_record is None:
            await UniMessage(
                "未绑定 Steam ID，请先使用 steambind <Steam ID 或好友代码> 绑定"
            ).finish()
        steam_id = bind_record.steam_id

    profile = await get_steam_client().get_player_profile(steam_id)
    png_bytes = await get_renderer().render_player_profile(
        profile, to_friend_code(steam_id)
    )
    await UniMessage(Image(raw=png_bytes)).finish()
