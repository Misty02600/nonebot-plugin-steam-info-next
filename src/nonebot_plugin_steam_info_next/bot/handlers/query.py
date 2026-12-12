"""Steam 好友状态查询、绑定清单、个人主页卡片与帮助命令处理器。"""

from __future__ import annotations

import asyncio

from nonebot.adapters import Event
from nonebot.log import logger
from nonebot_plugin_alconna import At, Image, Match, UniMessage
from nonebot_plugin_uninfo import Uninfo
from nonebot_plugin_uniref import RefContext, RefUnavailableError

from ...infra.steam_client import SteamAPIUnavailable
from ...models import PlayerSummary
from ...services import (
    build_friend_status_items,
    build_playtime_wall,
    build_store_game_card,
)
from ...utils import extract_store_app_id, parse_steam_id, to_friend_code
from ..availability import extract_scene_display
from ..runtime import (
    get_owned_games_store,
    get_renderer,
    get_steam_client,
    get_steam_state,
    get_store,
)
from .depends import SceneGuard, SilentSceneGuard
from .matcher import (
    steam_check_cmd,
    steam_game_cmd,
    steam_help_cmd,
    steam_info_cmd,
    steam_list_cmd,
    steam_store_link_cmd,
    steam_wall_cmd,
)

HELP_TEXT = """\
Steam Info 命令列表：
- steam [help]：查看帮助说明
- steam bind <SteamID|好友代码> [@用户]：绑定 Steam 账号（指定他人需管理员）
- steam unbind [<@用户|SteamID|好友代码>]：解绑 Steam 账号（指定他人需管理员）
- steam list：列出已绑定的 Steam 账号
- steam check：查看当前群或频道的 Steam 好友状态图
- steam info [<@用户|SteamID|好友代码>]：查看 Steam 个人主页卡片
- steam wall [<@用户|SteamID|好友代码>]：查看 Steam 游玩时长拼图墙
- steam game <游戏名|商店链接>：查看 Steam 游戏信息与价格
- steam ignore [(add|del) <游戏名|AppID>]：查看或管理忽略播报的游戏列表（仅管理员）
- steam play [on|off]：查看或管理游玩状态播报开关（仅管理员）
- steam library [on|off]：查看或管理新游戏入库播报开关（仅管理员）"""


@steam_help_cmd.handle(parameterless=[SceneGuard])
async def help_handle() -> None:
    await UniMessage(HELP_TEXT).finish()


@steam_list_cmd.handle(parameterless=[SceneGuard])
async def list_binds_handle(refs: RefContext) -> None:
    binds = get_store().get_binds(refs.scene_ref)
    if not binds:
        await UniMessage("当前还没有绑定 Steam 账号").finish()

    summaries = await get_steam_client().get_player_summaries(
        [record.steam_id for record in binds]
    )
    players_by_id = {player.steam_id: player for player in summaries}

    lines: list[str] = []
    for record in binds:
        player = players_by_id.get(record.steam_id)
        name = player.persona_name if player is not None else "未知玩家"
        code = to_friend_code(record.steam_id)
        lines.append(f"- {name} | 好友代码 {code} | ID {record.steam_id}")

    await UniMessage("\n".join(lines)).finish()


@steam_check_cmd.handle(parameterless=[SceneGuard])
async def check_handle(refs: RefContext, session: Uninfo) -> None:
    scene = refs.scene_ref
    scene_store = get_store()
    steam_ids = scene_store.get_all_steam_ids(scene)
    if not steam_ids:
        await UniMessage(
            "当前场景还没有绑定 Steam 账号，请先使用 steam bind <SteamID|好友代码> 绑定"
        ).finish()

    client = get_steam_client()
    players = await client.get_player_summaries(steam_ids)
    if not players:
        logger.warning(f"查询场景 {scene.encode()} 好友状态返回空列表")
        await UniMessage("连接 Steam API 失败，请稍后重试").finish()

    parent_name, avatar_url = extract_scene_display(session.scene, scene.id)
    friends, parent_avatar = await asyncio.gather(
        build_friend_status_items(players, client),
        client.fetch_scene_avatar(scene.encode(), avatar_url),
    )
    png_bytes = await get_renderer().render_friends_status(
        parent_avatar, parent_name, friends
    )
    await UniMessage(Image(raw=png_bytes)).finish()


async def _resolve_query_steam_id(
    refs: RefContext,
    target: Match[At | str],
) -> str:
    """解析查询命令的可选目标参数，依次支持 @用户、SteamID/好友代码与发起人自身绑定。"""
    scene = refs.scene_ref
    scene_store = get_store()

    if target.available:
        value = target.result
        if isinstance(value, At):
            if value.flag != "user":
                await UniMessage("请 @ 具体群成员或输入 SteamID 或好友代码").finish()
            try:
                target_user = refs.build_user_ref(value.target)
            except (ValueError, RefUnavailableError):
                await UniMessage("请 @ 具体群成员或输入 SteamID 或好友代码").finish()
            bind_record = scene_store.get_bind(scene, target_user)
            if bind_record is None:
                await UniMessage("该用户未绑定 SteamID").finish()
            return bind_record.steam_id

        parsed = parse_steam_id(value)
        if parsed is None:
            await UniMessage("请输入正确的 SteamID 或好友代码").finish()
        return parsed

    bind_record = scene_store.get_bind(scene, refs.user_ref)
    if bind_record is None:
        await UniMessage(
            "未绑定 SteamID，请先使用 steam bind <SteamID|好友代码> 绑定"
        ).finish()
    return bind_record.steam_id


@steam_info_cmd.handle(parameterless=[SceneGuard])
async def info_handle(
    refs: RefContext,
    target: Match[At | str],
) -> None:
    steam_id = await _resolve_query_steam_id(refs, target)
    profile = await get_steam_client().get_player_profile(steam_id)
    if profile is None:
        await UniMessage("获取 Steam 个人主页失败，请稍后重试").finish()
    png_bytes = await get_renderer().render_player_profile(profile)
    await UniMessage(Image(raw=png_bytes)).finish()


@steam_wall_cmd.handle(parameterless=[SceneGuard])
async def wall_handle(
    refs: RefContext,
    target: Match[At | str],
) -> None:
    steam_id = await _resolve_query_steam_id(refs, target)
    client = get_steam_client()
    try:
        owned_games, summaries = await asyncio.gather(
            client.get_owned_games(steam_id),
            client.get_player_summaries([steam_id]),
        )
    except SteamAPIUnavailable:
        await UniMessage("连接 Steam API 失败，请稍后重试").finish()

    if owned_games is None:
        await UniMessage("该账号未公开 Steam 游戏详情").finish()

    player = (
        summaries[0]
        if summaries
        else PlayerSummary(
            steam_id=steam_id,
            persona_name=steam_id,
            avatar_full="",
            avatar_hash="",
            persona_state=0,
        )
    )
    wall = await build_playtime_wall(player, owned_games, client)
    if wall is None:
        await UniMessage("该账号游戏库中还没有可展示的游玩记录").finish()

    png_bytes = await get_renderer().render_playtime_wall(wall)
    await UniMessage(Image(raw=png_bytes)).finish()


@steam_game_cmd.handle(parameterless=[SceneGuard])
async def game_handle(refs: RefContext, query: Match[UniMessage]) -> None:
    raw_text = (
        " ".join(query.result.extract_plain_text().split()) if query.available else ""
    )
    if not raw_text:
        await UniMessage(
            "请输入游戏名或商店链接，格式：steam game <游戏名|商店链接>"
        ).finish()

    client = get_steam_client()
    app_id = extract_store_app_id(raw_text)
    if app_id is None:
        try:
            app_id = await client.search_store_game(raw_text)
        except SteamAPIUnavailable:
            await UniMessage("获取 Steam 游戏信息失败").finish()
        if app_id is None:
            await UniMessage("未找到匹配的 Steam 游戏").finish()

    card = await build_store_game_card(
        app_id,
        get_store().get_all_steam_ids(refs.scene_ref),
        get_owned_games_store(),
        get_steam_state(),
        client,
    )
    if card is None:
        await UniMessage("获取 Steam 游戏信息失败").finish()

    png_bytes = await get_renderer().render_store_game(card)
    await UniMessage(Image(raw=png_bytes)).finish()


@steam_store_link_cmd.handle(parameterless=[SilentSceneGuard])
async def store_link_handle(event: Event, refs: RefContext) -> None:
    app_id = extract_store_app_id(event.get_plaintext())
    if app_id is None:
        return

    try:
        card = await build_store_game_card(
            app_id,
            get_store().get_all_steam_ids(refs.scene_ref),
            get_owned_games_store(),
            get_steam_state(),
            get_steam_client(),
        )
        if card is None:
            return
        png_bytes = await get_renderer().render_store_game(card)
    except Exception as exc:
        logger.debug(f"被动解析 Steam 商店链接 {app_id} 失败，已静默忽略: {exc!r}")
        return

    await UniMessage(Image(raw=png_bytes)).finish()
