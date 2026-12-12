"""Steam Alconna 主命令与子命令 matcher 声明。"""

from __future__ import annotations

from arclet.alconna import Alconna, AllParam, Args, CommandMeta, Subcommand
from nonebot import on_message, on_notice
from nonebot.adapters import Bot, Event
from nonebot.rule import Rule
from nonebot.typing import T_State
from nonebot_plugin_alconna import Arparma, At, AtAll, CommandResult, on_alconna
from nonebot_plugin_alconna.consts import ALCONNA_RESULT

from ...utils import extract_store_app_id


def _single_subcommand(state: T_State) -> bool:
    """每次调用最多允许一个顶层子命令，防止多个同级子命令拼接误判。"""
    command_result: CommandResult | None = state.get(ALCONNA_RESULT)
    return command_result is not None and len(command_result.result.subcommands) <= 1


def _is_parent_view(*children: str):
    """仅在未命中指定嵌套子命令时放行父级查看。"""

    async def _check(
        _event: Event, _bot: Bot, _state: T_State, result: Arparma
    ) -> bool:
        return not any(result.find(name) for name in children)

    return _check


async def _is_game_subcommand(
    _event: Event, _bot: Bot, _state: T_State, result: Arparma
) -> bool:
    """仅在命中顶层 game 子命令时放行，避免与 ignore 的同名参数 game 冲突。"""
    return "game" in result.subcommands


steam_cmd = on_alconna(
    Alconna(
        "steam",
        Subcommand("help", help_text="查看帮助说明"),
        Subcommand(
            "bind",
            Args["steam_id?#SteamID 或好友代码", str][
                "target?#@用户（仅管理员代绑）", At | AtAll
            ],
            help_text="绑定当前群或频道的 Steam 账号",
        ),
        Subcommand(
            "unbind",
            Args["target?#@用户、SteamID 或好友代码", At | str],
            help_text="解绑当前群或频道的 Steam 账号",
        ),
        Subcommand("list", help_text="列出已绑定的 Steam 账号"),
        Subcommand("check", help_text="查看当前群或频道的 Steam 好友状态图"),
        Subcommand(
            "info",
            Args["target?#@用户、SteamID 或好友代码", At | str],
            help_text="查看 Steam 个人主页卡片",
        ),
        Subcommand(
            "wall",
            Args["target?#@用户、SteamID 或好友代码", At | str],
            help_text="查看 Steam 游玩时长拼图墙",
        ),
        Subcommand(
            "game",
            Args["query?#游戏名或商店链接", AllParam],
            help_text="查看 Steam 游戏信息与价格",
        ),
        Subcommand(
            "ignore",
            Subcommand(
                "add",
                Args["game?#游戏名或 AppID", AllParam],
                help_text="添加忽略播报的游戏（仅管理员）",
            ),
            Subcommand(
                "del",
                Args["game?#游戏名或 AppID", AllParam],
                help_text="移除忽略播报的游戏（仅管理员）",
            ),
            help_text="查看或管理忽略播报的游戏列表（仅管理员）",
        ),
        Subcommand(
            "play",
            Subcommand("on", help_text="开启游玩状态播报（仅管理员）"),
            Subcommand("off", help_text="关闭游玩状态播报（仅管理员）"),
            help_text="查看或管理游玩状态播报开关（仅管理员）",
        ),
        Subcommand(
            "library",
            Subcommand("on", help_text="开启新游戏入库播报（仅管理员）"),
            Subcommand("off", help_text="关闭新游戏入库播报（仅管理员）"),
            help_text="查看或管理新游戏入库播报开关（仅管理员）",
        ),
        meta=CommandMeta(
            description="跨平台 Steam 好友状态播报与资料卡片",
            usage="steam <子命令>",
            example="steam help\nsteam bind 123456789\nsteam check",
        ),
    ),
    after_rule=_single_subcommand,
    use_cmd_start=True,
    priority=10,
    block=False,
    auto_send_output=True,
)

steam_help_cmd = steam_cmd.dispatch("help", or_not=True, block=True)
steam_bind_cmd = steam_cmd.dispatch("bind", block=True)
steam_unbind_cmd = steam_cmd.dispatch("unbind", block=True)
steam_list_cmd = steam_cmd.dispatch("list", block=True)
steam_check_cmd = steam_cmd.dispatch("check", block=True)
steam_info_cmd = steam_cmd.dispatch("info", block=True)
steam_wall_cmd = steam_cmd.dispatch("wall", block=True)
steam_game_cmd = steam_cmd.dispatch("game", additional=_is_game_subcommand, block=True)
steam_ignore_cmd = steam_cmd.dispatch(
    "ignore", additional=_is_parent_view("ignore.add", "ignore.del"), block=True
)
steam_ignore_add_cmd = steam_cmd.dispatch("ignore.add", block=True)
steam_ignore_del_cmd = steam_cmd.dispatch("ignore.del", block=True)
steam_play_cmd = steam_cmd.dispatch(
    "play", additional=_is_parent_view("play.on", "play.off"), block=True
)
steam_play_on_cmd = steam_cmd.dispatch("play.on", block=True)
steam_play_off_cmd = steam_cmd.dispatch("play.off", block=True)
steam_library_cmd = steam_cmd.dispatch(
    "library", additional=_is_parent_view("library.on", "library.off"), block=True
)
steam_library_on_cmd = steam_cmd.dispatch("library.on", block=True)
steam_library_off_cmd = steam_cmd.dispatch("library.off", block=True)


def _has_store_link(event: Event) -> bool:
    """匹配包含 Steam 商店游戏链接的群聊/频道消息。"""
    return extract_store_app_id(event.get_plaintext()) is not None


# 优先级低于 steam_cmd(priority=10) 且 steam_game_cmd 启用 block=True，避免主动命令触发双重回复。
steam_store_link_cmd = on_message(
    rule=Rule(_has_store_link),
    priority=20,
    block=False,
)

# 跨平台常见群/频道/服务器成员离开通知类名（无强适配器依赖）
_MEMBER_LEAVE_EVENT_NAMES = frozenset(
    {
        "GroupDecreaseNoticeEvent",
        "GroupMemberDecreaseEvent",
        "ChannelMemberDecreaseEvent",
        "GuildMemberDecreaseEvent",
        "GuildMemberRemoveEvent",
        "LeftChatMemberEvent",
        "GroupLeaveNoticeEvent",
        "MemberLeaveEventQuit",
        "MemberLeaveEventKick",
    }
)


def _is_member_leave_event(event: Event) -> bool:
    """前置识别成员退群/退服通知并过滤 Bot 自身被踢，避免无关通知触发 uninfo 查询。"""
    if getattr(event, "sub_type", None) == "kick_me":
        return False
    return any(cls.__name__ in _MEMBER_LEAVE_EVENT_NAMES for cls in type(event).__mro__)


steam_member_leave_notice = on_notice(
    rule=Rule(_is_member_leave_event),
    priority=20,
    block=False,
)
