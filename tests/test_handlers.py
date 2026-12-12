from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter, Bot, Message, MessageSegment
from nonebug import App

from .fake import (
    fake_group_decrease_event_v11,
    fake_group_increase_event_v11,
    fake_group_message_event_v11,
    fake_private_message_event_v11,
)


def _summary(steam_id: str, name: str):
    from nonebot_plugin_steam_info_next.models import PlayerSummary

    return PlayerSummary(
        steam_id=steam_id,
        persona_name=name,
        avatar_full="https://example.com/af.jpg",
        avatar_hash="hash",
        persona_state=1,
    )


def _all_matchers():
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m

    return [
        m.steam_cmd,
        m.steam_help_cmd,
        m.steam_bind_cmd,
        m.steam_unbind_cmd,
        m.steam_list_cmd,
        m.steam_check_cmd,
        m.steam_info_cmd,
        m.steam_wall_cmd,
        m.steam_game_cmd,
        m.steam_ignore_cmd,
        m.steam_ignore_add_cmd,
        m.steam_ignore_del_cmd,
        m.steam_play_cmd,
        m.steam_play_on_cmd,
        m.steam_play_off_cmd,
        m.steam_library_cmd,
        m.steam_library_on_cmd,
        m.steam_library_off_cmd,
        m.steam_store_link_cmd,
    ]


@pytest.fixture(autouse=True)
def _isolate_handler_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """跳过连接期群列表查询，并清空 Uninfo 会话缓存保证用例顺序无关。"""
    from nonebot_plugin_uninfo.adapters.onebot11.main import fetcher

    from nonebot_plugin_steam_info_next.bot import runtime

    monkeypatch.setitem(runtime.get_availability().snapshots, "OneBot V11", {})
    monkeypatch.setitem(runtime.get_availability().snapshots, "Discord", {})
    fetcher.session_cache.clear()


def _expect_group_session(ctx, group_id: int, user_id: int) -> None:
    ctx.should_call_api(
        "get_group_info",
        {"group_id": group_id},
        result={"group_id": group_id, "group_name": "测试群"},
    )
    ctx.should_call_api(
        "get_group_member_info",
        {"group_id": group_id, "user_id": user_id, "no_cache": True},
        result={"group_id": group_id, "user_id": user_id, "card": "", "sex": "unknown"},
    )


async def test_legacy_commands_and_chinese_aliases_do_not_trigger(app: App) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m

    legacy_inputs = [
        "steam add 12345",
        "steambind 12345",
        "steamadd 12345",
        "steamunbind",
        "steamlist",
        "steamcheck",
        "steaminfo",
        "steamenable",
        "steamdisable",
        "steamupdate 开黑群",
        "steamignore",
        "steamhelp",
        "绑定steam 12345",
        "查steam",
        "查看steam",
        "steam忽略",
        "steam帮助",
    ]
    async with app.test_matcher(_all_matchers()) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        for text in legacy_inputs:
            event = fake_group_message_event_v11(
                message=Message(text), group_id=1001, user_id=42
            )
            ctx.receive_event(bot, event)
            ctx.should_not_pass_rule(m.steam_cmd)


async def test_steam_bare_and_help_commands(app: App) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m
    from nonebot_plugin_steam_info_next.bot.handlers import query as query_mod

    async with app.test_matcher(_all_matchers()) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        bare_group = fake_group_message_event_v11(
            message=Message("steam"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, bare_group)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(bare_group, Message(query_mod.HELP_TEXT), result=None)
        ctx.should_finished(m.steam_help_cmd)

        help_group = fake_group_message_event_v11(
            message=Message("steam help"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, help_group)
        ctx.should_call_send(help_group, Message(query_mod.HELP_TEXT), result=None)
        ctx.should_finished(m.steam_help_cmd)

        help_private = fake_private_message_event_v11(message=Message("steam help"))
        ctx.receive_event(bot, help_private)
        ctx.should_call_send(
            help_private, Message("暂不支持在私聊中使用该命令"), result=None
        )
        ctx.should_finished(m.steam_help_cmd)


async def test_bind_and_unbind_commands(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, tmp_path
) -> None:
    import asyncio

    from nonebot_plugin_uniref import SceneKind, SceneRef, UserRef

    from nonebot_plugin_steam_info_next.bot import runtime
    from nonebot_plugin_steam_info_next.bot.handlers import bind as bind_mod
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIUnavailable
    from nonebot_plugin_steam_info_next.infra.storage import OwnedGamesStore
    from nonebot_plugin_steam_info_next.models import OwnedGame

    async def fake_lookup(steam_id: str):
        if steam_id == "76561197960278073":
            return _summary(steam_id, "Alice")
        if steam_id == "76561197960300295":
            return _summary(steam_id, "Charlie")
        return None

    async def fake_get_owned(steam_id: str):
        if steam_id == "76561197960278073":
            return [OwnedGame("367520", "Hollow Knight")]
        if steam_id == "76561197960300295":
            return [OwnedGame("730", "CS2")]
        raise SteamAPIUnavailable("down")

    owned_store = OwnedGamesStore(tmp_path / "owned_games.json")
    fake_client = AsyncMock()
    fake_client.lookup_player = AsyncMock(side_effect=fake_lookup)
    fake_client.get_owned_games = AsyncMock(side_effect=fake_get_owned)
    monkeypatch.setattr(bind_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(bind_mod, "get_owned_games_store", lambda: owned_store)
    monkeypatch.setattr(bind_mod, "get_steam_client", lambda: fake_client)
    monkeypatch.setitem(
        runtime.get_availability().snapshots,
        "OneBot V11",
        {SceneKind.GROUP: {"9999"}},
    )

    assert not hasattr(m, "steam_add_cmd")

    async with app.test_matcher([m.steam_cmd, m.steam_bind_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter, self_id="1")

        # 缺少参数时直接回复用法提示
        missing_arg = fake_group_message_event_v11(
            message=Message("steam bind"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, missing_arg)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            missing_arg,
            Message(
                "请输入正确的 SteamID 或好友代码，格式：steam bind <SteamID|好友代码> [@用户]"
            ),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

        private_event = fake_private_message_event_v11(
            message=Message("steam bind 12345")
        )
        ctx.receive_event(bot, private_event)
        ctx.should_call_send(
            private_event, Message("暂不支持在私聊中使用该命令"), result=None
        )
        ctx.should_finished(m.steam_bind_cmd)

        invalid_event = fake_group_message_event_v11(
            message=Message("steam bind not_a_number"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, invalid_event)
        ctx.should_call_send(
            invalid_event,
            Message(
                "请输入正确的 SteamID 或好友代码，格式：steam bind <SteamID|好友代码> [@用户]"
            ),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

        group_event = fake_group_message_event_v11(
            message=Message("steam bind 12345"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, group_event)
        ctx.should_call_send(
            group_event,
            Message("已绑定你的 SteamID 为 Alice（76561197960278073）"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

        # 普通成员 @ 自己按自绑/更新处理，无需管理员权限
        bind_self_at = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam bind 12345 "), MessageSegment.at(42)]
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, bind_self_at)
        ctx.should_call_send(
            bind_self_at,
            Message("已更新你的 SteamID 为 Alice（76561197960278073）"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

        # 普通成员代绑他人（含错误 ID）优先拦截权限
        member_bind_other = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam bind 23456 "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, member_bind_other)
        ctx.should_call_send(
            member_bind_other,
            Message("仅管理员可以为其他成员绑定账号"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

        member_bind_bad_other = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam bind bad_id "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, member_bind_bad_other)
        ctx.should_call_send(
            member_bind_bad_other,
            Message("仅管理员可以为其他成员绑定账号"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

        # 查无此人拦截
        missing_event = fake_group_message_event_v11(
            message=Message("steam bind 54321"), group_id=1001, user_id=43
        )
        ctx.receive_event(bot, missing_event)
        _expect_group_session(ctx, 1001, 43)
        ctx.should_call_send(
            missing_event,
            Message("未找到该 Steam 账号，请检查输入"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

        # 已被他人绑定的 SteamID 拒绝抢占
        occupied_event = fake_group_message_event_v11(
            message=Message("steam bind 12345"), group_id=1001, user_id=43
        )
        ctx.receive_event(bot, occupied_event)
        ctx.should_call_send(
            occupied_event,
            Message("该 Steam 账号已被其他成员绑定"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

        # 管理员 @ 全体 / @ 机器人 / 抢占他人已有号均被拦截
        admin_bind_all = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam bind 23456 "), MessageSegment.at("all")]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_bind_all)
        _expect_group_session(ctx, 1001, 99)
        ctx.should_call_send(admin_bind_all, Message("请 @ 具体群成员"), result=None)
        ctx.should_finished(m.steam_bind_cmd)

        admin_bind_bot = fake_group_message_event_v11(
            message=Message(
                [
                    MessageSegment.text("steam bind 23456 "),
                    MessageSegment.at(int(bot.self_id)),
                ]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_bind_bot)
        ctx.should_call_send(
            admin_bind_bot, Message("不能为机器人绑定 Steam 账号"), result=None
        )
        ctx.should_finished(m.steam_bind_cmd)

        admin_bind_occupied = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam bind 12345 "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_bind_occupied)
        ctx.should_call_send(
            admin_bind_occupied,
            Message("该 Steam 账号已被其他成员绑定"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

    known_groups = runtime.get_availability().snapshots["OneBot V11"][SceneKind.GROUP]
    assert known_groups is not None
    assert "1001" in known_groups
    # 等待绑定后后台静默基线任务落盘
    if runtime.background_tasks:
        await asyncio.gather(*list(runtime.background_tasks))
    assert owned_store.get_known_ids("76561197960278073") == {"367520"}

    # 管理员 @ 代绑他人（含 API 不可用降级保存）以及代换绑清理孤立旧基线
    owned_store.merge_baseline("76561197960289184", ["999999"])
    fake_client.lookup_player.side_effect = SteamAPIUnavailable("down")
    async with app.test_matcher([m.steam_cmd, m.steam_bind_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter, self_id="1")

        admin_bind_other = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam bind 23456 "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_bind_other)
        ctx.should_call_send(
            admin_bind_other,
            Message(
                "已为该用户绑定 SteamID：76561197960289184（暂无法连接 Steam API 校验，已先保存）"
            ),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

    # 管理员为同一成员换绑新号（34567 -> 76561197960300295），同时清理旧号孤立基线
    fake_client.lookup_player.side_effect = fake_lookup
    async with app.test_matcher([m.steam_cmd, m.steam_bind_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter, self_id="1")

        admin_rebind_other = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam bind 34567 "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_rebind_other)
        ctx.should_call_send(
            admin_rebind_other,
            Message("已为该用户更新 SteamID：Charlie（76561197960300295）"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

    if runtime.background_tasks:
        await asyncio.gather(*list(runtime.background_tasks))
    assert not owned_store.has_baseline("76561197960289184")
    assert owned_store.get_known_ids("76561197960300295") == {"730"}
    user43_bind = scene_store.get_bind(
        SceneRef("QQClient", SceneKind.GROUP, "1001"), UserRef("QQClient", "43")
    )
    assert user43_bind is not None
    assert user43_bind.steam_id == "76561197960300295"

    # 非管理员带参解绑被拦截；管理员可按好友代码或 @ 解绑成员；成员可无参自解绑
    async with app.test_matcher([m.steam_cmd, m.steam_unbind_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter, self_id="1")

        member_unbind_other = fake_group_message_event_v11(
            message=Message("steam unbind 34567"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_unbind_other)
        ctx.should_call_send(
            member_unbind_other,
            Message("仅管理员可以解绑其他账号"),
            result=None,
        )
        ctx.should_finished(m.steam_unbind_cmd)

        admin_unbind_id = fake_group_message_event_v11(
            message=Message("steam unbind 34567"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_unbind_id)
        ctx.should_call_send(
            admin_unbind_id,
            Message("已解绑 SteamID：76561197960300295"),
            result=None,
        )
        ctx.should_finished(m.steam_unbind_cmd)

        admin_unbind_at = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam unbind "), MessageSegment.at(42)]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_unbind_at)
        ctx.should_call_send(
            admin_unbind_at,
            Message("已解绑该用户的 SteamID"),
            result=None,
        )
        ctx.should_finished(m.steam_unbind_cmd)

        member_unbind_self = fake_group_message_event_v11(
            message=Message("steam unbind"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_unbind_self)
        ctx.should_call_send(member_unbind_self, Message("未绑定 SteamID"), result=None)
        ctx.should_finished(m.steam_unbind_cmd)


async def test_play_command_view_on_off_and_permissions(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, identities
) -> None:
    from nonebot_plugin_steam_info_next.bot import tasks as tasks_mod
    from nonebot_plugin_steam_info_next.bot.handlers import manage as manage_mod
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m

    monkeypatch.setattr(manage_mod, "get_store", lambda: scene_store)
    test_baselines = {identities.qq: object()}
    monkeypatch.setattr(tasks_mod, "baselines", test_baselines)

    async with app.test_matcher(_all_matchers()) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        # 普通成员查看与开关均被拦截
        member_view = fake_group_message_event_v11(
            message=Message("steam play"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_view)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            member_view, Message("仅管理员可以使用该命令"), result=None
        )
        ctx.should_finished(m.steam_play_cmd)

        member_off = fake_group_message_event_v11(
            message=Message("steam play off"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_off)
        ctx.should_call_send(member_off, Message("仅管理员可以使用该命令"), result=None)
        ctx.should_finished(m.steam_play_off_cmd)

        # 管理员查看默认开启 -> 关闭 -> 查看已关闭 -> 重新开启
        admin_view = fake_group_message_event_v11(
            message=Message("steam play"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_view)
        _expect_group_session(ctx, 1001, 99)
        ctx.should_call_send(admin_view, Message("当前游玩状态播报已开启"), result=None)
        ctx.should_finished(m.steam_play_cmd)

        admin_off = fake_group_message_event_v11(
            message=Message("steam play off"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_off)
        ctx.should_call_send(admin_off, Message("已关闭游玩状态播报"), result=None)
        ctx.should_finished(m.steam_play_off_cmd)

        admin_view_off = fake_group_message_event_v11(
            message=Message("steam play"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_view_off)
        ctx.should_call_send(
            admin_view_off, Message("当前游玩状态播报已关闭"), result=None
        )
        ctx.should_finished(m.steam_play_cmd)

        admin_on = fake_group_message_event_v11(
            message=Message("steam play on"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_on)
        ctx.should_call_send(admin_on, Message("已开启游玩状态播报"), result=None)
        ctx.should_finished(m.steam_play_on_cmd)

        # 已移除的 enable/disable 不再匹配
        for legacy in ("steam enable", "steam disable"):
            legacy_evt = fake_group_message_event_v11(
                message=Message(legacy),
                group_id=1001,
                user_id=99,
                sender={"user_id": 99, "nickname": "admin", "role": "admin"},
            )
            ctx.receive_event(bot, legacy_evt)
            ctx.should_not_pass_rule(m.steam_cmd)

    assert scene_store.is_enabled(identities.qq, "play") is True
    assert identities.qq not in test_baselines


async def test_list_check_and_info_commands(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, identities
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m
    from nonebot_plugin_steam_info_next.bot.handlers import query as query_mod
    from nonebot_plugin_steam_info_next.models import PlayerProfile

    monkeypatch.setattr(query_mod, "get_store", lambda: scene_store)

    async with app.test_matcher([m.steam_cmd, m.steam_check_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        # 带多余参数时不触发 steam check
        extra_event = fake_group_message_event_v11(
            message=Message("steam check extra"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, extra_event)
        ctx.should_not_pass_rule(m.steam_cmd)

        event = fake_group_message_event_v11(
            message=Message("steam check"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, event)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            event,
            Message(
                "当前场景还没有绑定 Steam 账号，请先使用 steam bind <SteamID|好友代码> 绑定"
            ),
            result=None,
        )
        ctx.should_finished(m.steam_check_cmd)

    # 空列表提示
    async with app.test_matcher([m.steam_cmd, m.steam_list_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        event = fake_group_message_event_v11(
            message=Message("steam list"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, event)
        ctx.should_call_send(event, Message("当前还没有绑定 Steam 账号"), result=None)
        ctx.should_finished(m.steam_list_cmd)

    # 测试 steam list（部分返回时按条降级，不再包含 [监听] 标签）与 steam info @用户
    scene_store.bind(identities.qq, identities.user2, "76561197960278073")
    scene_store.bind(identities.qq, identities.user, "76561197960289184")
    fake_client = AsyncMock()
    fake_client.get_player_summaries = AsyncMock(
        return_value=[_summary("76561197960278073", "Bob")]
    )
    fake_client.get_player_profile = AsyncMock(
        return_value=PlayerProfile(
            player_name="Bob", description="hi", avatar=b"avatar"
        )
    )
    fake_renderer = AsyncMock()
    fake_renderer.render_player_profile = AsyncMock(return_value=b"\x89PNGfake")
    monkeypatch.setattr(query_mod, "get_steam_client", lambda: fake_client)
    monkeypatch.setattr(query_mod, "get_renderer", lambda: fake_renderer)

    async with app.test_matcher([m.steam_cmd, m.steam_list_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        event = fake_group_message_event_v11(
            message=Message("steam list"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, event)
        expected = (
            "- Bob | 好友代码 12345 | ID 76561197960278073\n"
            "- 未知玩家 | 好友代码 23456 | ID 76561197960289184"
        )
        ctx.should_call_send(event, Message(expected), result=None)
        ctx.should_finished(m.steam_list_cmd)

    # 先解绑 user42 以便验证 steam info 无参未绑定提示
    scene_store.unbind(identities.qq, identities.user)

    async with app.test_matcher([m.steam_cmd, m.steam_info_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        unbound_self = fake_group_message_event_v11(
            message=Message("steam info"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, unbound_self)
        ctx.should_call_send(
            unbound_self,
            Message("未绑定 SteamID，请先使用 steam bind <SteamID|好友代码> 绑定"),
            result=None,
        )
        ctx.should_finished(m.steam_info_cmd)

        event = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam info "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, Message(MessageSegment.image(b"\x89PNGfake")), result=None
        )
        ctx.should_finished(m.steam_info_cmd)
    fake_client.get_player_profile.assert_awaited_once_with("76561197960278073")

    # 主页抓取失败时直接回复错误提示，不调用渲染器
    fake_client.get_player_profile = AsyncMock(return_value=None)
    async with app.test_matcher([m.steam_cmd, m.steam_info_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        fail_event = fake_group_message_event_v11(
            message=Message("steam info 76561197960278073"),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, fail_event)
        ctx.should_call_send(
            fail_event,
            Message("获取 Steam 个人主页失败，请稍后重试"),
            result=None,
        )
        ctx.should_finished(m.steam_info_cmd)
    fake_renderer.render_player_profile.assert_awaited_once()


async def test_steam_check_uses_uninfo_scene_name_and_cached_avatar(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, identities
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m
    from nonebot_plugin_steam_info_next.bot.handlers import query as query_mod

    scene_store.bind(identities.qq, identities.user, "76561197960278073")
    fake_client = AsyncMock()
    fake_client.get_player_summaries = AsyncMock(
        return_value=[_summary("76561197960278073", "Alice")]
    )
    fake_client.fetch_avatar = AsyncMock(return_value=b"player-avatar")
    fake_client.fetch_avatar_frame = AsyncMock(return_value=None)
    fake_client.fetch_scene_avatar = AsyncMock(return_value=b"group-avatar")
    fake_renderer = AsyncMock()
    fake_renderer.render_friends_status = AsyncMock(return_value=b"\x89PNGcheck")

    monkeypatch.setattr(query_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(query_mod, "get_steam_client", lambda: fake_client)
    monkeypatch.setattr(query_mod, "get_renderer", lambda: fake_renderer)

    async with app.test_matcher([m.steam_cmd, m.steam_check_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        event = fake_group_message_event_v11(
            message=Message("steam check"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, event)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            event, Message(MessageSegment.image(b"\x89PNGcheck")), result=None
        )
        ctx.should_finished(m.steam_check_cmd)

    fake_client.fetch_scene_avatar.assert_awaited_once_with(
        identities.qq.encode(),
        "https://p.qlogo.cn/gh/1001/1001/",
    )
    fake_renderer.render_friends_status.assert_awaited_once()
    avatar_arg, name_arg, friends_arg = (
        fake_renderer.render_friends_status.await_args.args
    )
    assert avatar_arg == b"group-avatar"
    assert name_arg == "测试群"
    assert len(friends_arg) == 1


async def test_ignore_games_command_view_add_del_and_permissions(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, identities
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import manage as manage_mod
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m

    monkeypatch.setattr(manage_mod, "get_store", lambda: scene_store)

    # 全量 matcher 同时挂载，确保 steam ignore add/del 不会双重触发 steam ignore 查看
    async with app.test_matcher(_all_matchers()) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        # 非管理员查看/添加/删除均受 AdminGuard 拦截，且不触发查看列表
        member_view = fake_group_message_event_v11(
            message=Message("steam ignore"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_view)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            member_view, Message("仅管理员可以使用该命令"), result=None
        )
        ctx.should_finished(m.steam_ignore_cmd)

        # 管理员查看空忽略列表
        admin_view = fake_group_message_event_v11(
            message=Message("steam ignore"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_view)
        _expect_group_session(ctx, 1001, 99)
        ctx.should_call_send(
            admin_view,
            Message("当前没有忽略的游戏"),
            result=None,
        )
        ctx.should_finished(m.steam_ignore_cmd)

        # 非管理员添加/删除均受 AdminGuard 拦截，且不触发查看列表
        member_add = fake_group_message_event_v11(
            message=Message("steam ignore add Wallpaper Engine"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_add)
        ctx.should_call_send(member_add, Message("仅管理员可以使用该命令"), result=None)
        ctx.should_finished(m.steam_ignore_add_cmd)

        member_del = fake_group_message_event_v11(
            message=Message("steam ignore del Wallpaper Engine"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_del)
        ctx.should_call_send(member_del, Message("仅管理员可以使用该命令"), result=None)
        ctx.should_finished(m.steam_ignore_del_cmd)

        # 未知子命令与多子命令拼接不触发
        for invalid in ("steam ignore list", "steam ignore foo"):
            bad_event = fake_group_message_event_v11(
                message=Message(invalid),
                group_id=1001,
                user_id=99,
                sender={"user_id": 99, "nickname": "admin", "role": "admin"},
            )
            ctx.receive_event(bot, bad_event)
            ctx.should_not_pass_rule(m.steam_cmd)

        # ignore add / del 缺参直接回复用法提示
        for cmd_text, target_matcher in (
            ("steam ignore add", m.steam_ignore_add_cmd),
            ("steam ignore del", m.steam_ignore_del_cmd),
        ):
            missing_event = fake_group_message_event_v11(
                message=Message(cmd_text),
                group_id=1001,
                user_id=99,
                sender={"user_id": 99, "nickname": "admin", "role": "admin"},
            )
            ctx.receive_event(bot, missing_event)
            ctx.should_call_send(
                missing_event,
                Message("用法：steam ignore [(add|del) <游戏名|AppID>]"),
                result=None,
            )
            ctx.should_finished(target_matcher)

        # steam game 缺参直接回复用法提示
        missing_game = fake_group_message_event_v11(
            message=Message("steam game"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, missing_game)
        ctx.should_call_send(
            missing_game,
            Message("请输入游戏名或商店链接，格式：steam game <游戏名|商店链接>"),
            result=None,
        )
        ctx.should_finished(m.steam_game_cmd)

        # 管理员添加带空格的游戏名，且仅回复一次（不触发 steam_ignore_cmd）
        admin_add_spaced = fake_group_message_event_v11(
            message=Message("steam ignore add Counter-Strike 2"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_add_spaced)
        ctx.should_call_send(
            admin_add_spaced, Message("已忽略游戏：Counter-Strike 2"), result=None
        )
        ctx.should_finished(m.steam_ignore_add_cmd)

        # 重复添加（忽略大小写）
        admin_add_dup = fake_group_message_event_v11(
            message=Message("steam ignore add counter-strike 2"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_add_dup)
        ctx.should_call_send(
            admin_add_dup, Message("该游戏已在忽略列表中"), result=None
        )
        ctx.should_finished(m.steam_ignore_add_cmd)

        # 紧随其后的普通消息不应触发任何命令
        casual_msg = fake_group_message_event_v11(
            message=Message("大家好"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, casual_msg)
        ctx.should_not_pass_rule(m.steam_cmd)

        # 管理员查看已忽略列表
        view_list = fake_group_message_event_v11(
            message=Message("steam ignore"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, view_list)
        ctx.should_call_send(
            view_list,
            Message("当前忽略的游戏：Counter-Strike 2"),
            result=None,
        )
        ctx.should_finished(m.steam_ignore_cmd)

        # 删除带空格的本群游戏（忽略大小写）
        admin_del_spaced = fake_group_message_event_v11(
            message=Message("steam ignore del counter-strike 2"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_del_spaced)
        ctx.should_call_send(
            admin_del_spaced, Message("已移除忽略游戏：Counter-Strike 2"), result=None
        )
        ctx.should_finished(m.steam_ignore_del_cmd)

        # 删除不存在的游戏
        admin_del_missing = fake_group_message_event_v11(
            message=Message("steam ignore del Dota 2"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_del_missing)
        ctx.should_call_send(
            admin_del_missing, Message("忽略列表中没有该游戏"), result=None
        )
        ctx.should_finished(m.steam_ignore_del_cmd)

    assert scene_store.get_ignored_games(identities.qq) == []


async def test_library_command_view_on_off_and_permissions(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, identities
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import manage as manage_mod
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m

    monkeypatch.setattr(manage_mod, "get_store", lambda: scene_store)

    async with app.test_matcher(_all_matchers()) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        # 普通成员不能查看也不能关闭
        member_view = fake_group_message_event_v11(
            message=Message("steam library"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_view)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            member_view, Message("仅管理员可以使用该命令"), result=None
        )
        ctx.should_finished(m.steam_library_cmd)

        member_off = fake_group_message_event_v11(
            message=Message("steam library off"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_off)
        ctx.should_call_send(member_off, Message("仅管理员可以使用该命令"), result=None)
        ctx.should_finished(m.steam_library_off_cmd)

        # 管理员查看默认状态、关闭后再查看并重新开启
        admin_view = fake_group_message_event_v11(
            message=Message("steam library"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_view)
        _expect_group_session(ctx, 1001, 99)
        ctx.should_call_send(
            admin_view, Message("当前新游戏入库播报已开启"), result=None
        )
        ctx.should_finished(m.steam_library_cmd)

        admin_off = fake_group_message_event_v11(
            message=Message("steam library off"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_off)
        ctx.should_call_send(admin_off, Message("已关闭新游戏入库播报"), result=None)
        ctx.should_finished(m.steam_library_off_cmd)

        view_off = fake_group_message_event_v11(
            message=Message("steam library"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, view_off)
        ctx.should_call_send(view_off, Message("当前新游戏入库播报已关闭"), result=None)
        ctx.should_finished(m.steam_library_cmd)

        admin_on = fake_group_message_event_v11(
            message=Message("steam library on"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_on)
        ctx.should_call_send(admin_on, Message("已开启新游戏入库播报"), result=None)
        ctx.should_finished(m.steam_library_on_cmd)

    assert scene_store.is_enabled(identities.qq, "library")

    # 禁用游玩状态播报不影响入库播报状态显示
    scene_store.set_enabled(identities.qq, "play", False)
    async with app.test_matcher([m.steam_cmd, m.steam_library_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        view_independent = fake_group_message_event_v11(
            message=Message("steam library"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, view_independent)
        ctx.should_call_send(
            view_independent, Message("当前新游戏入库播报已开启"), result=None
        )
        ctx.should_finished(m.steam_library_cmd)


async def test_wall_command_targets_boundaries_and_rendering(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, identities
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m
    from nonebot_plugin_steam_info_next.bot.handlers import query as query_mod
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIUnavailable
    from nonebot_plugin_steam_info_next.models import OwnedGame

    fake_client = AsyncMock()
    fake_client.get_owned_games = AsyncMock(
        side_effect=[
            SteamAPIUnavailable("down"),
            None,
            [OwnedGame("730", "CS2", 0)],
            [OwnedGame("730", "CS2", 6000), OwnedGame("999", "Backlog", 0)],
        ]
    )
    fake_client.get_player_summaries = AsyncMock(return_value=[])
    fake_client.fetch_avatar = AsyncMock(return_value=b"avatar")
    fake_client.fetch_avatar_frame = AsyncMock(return_value=None)
    fake_client.get_perfect_game_ids = AsyncMock(return_value={"730"})
    fake_client.fetch_game_portrait = AsyncMock(return_value=b"portrait")

    fake_renderer = AsyncMock()
    fake_renderer.render_playtime_wall = AsyncMock(return_value=b"\x89PNGwall")

    monkeypatch.setattr(query_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(query_mod, "get_steam_client", lambda: fake_client)
    monkeypatch.setattr(query_mod, "get_renderer", lambda: fake_renderer)

    scene_store.bind(identities.qq, identities.user2, "76561197960278073")

    async with app.test_matcher([m.steam_cmd, m.steam_wall_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        # 私聊拦截
        private_event = fake_private_message_event_v11(message=Message("steam wall"))
        ctx.receive_event(bot, private_event)
        ctx.should_call_send(
            private_event, Message("暂不支持在私聊中使用该命令"), result=None
        )
        ctx.should_finished(m.steam_wall_cmd)

        # 本人未绑定
        unbound_self = fake_group_message_event_v11(
            message=Message("steam wall"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, unbound_self)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            unbound_self,
            Message("未绑定 SteamID，请先使用 steam bind <SteamID|好友代码> 绑定"),
            result=None,
        )
        ctx.should_finished(m.steam_wall_cmd)

        # @未绑定成员
        unbound_at = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam wall "), MessageSegment.at(44)]
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, unbound_at)
        ctx.should_call_send(unbound_at, Message("该用户未绑定 SteamID"), result=None)
        ctx.should_finished(m.steam_wall_cmd)

        # 非法 SteamID
        invalid_id = fake_group_message_event_v11(
            message=Message("steam wall not_an_id"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, invalid_id)
        ctx.should_call_send(
            invalid_id, Message("请输入正确的 SteamID 或好友代码"), result=None
        )
        ctx.should_finished(m.steam_wall_cmd)

        # Steam API 失败
        api_error = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam wall "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, api_error)
        ctx.should_call_send(
            api_error,
            Message("连接 Steam API 失败，请稍后重试"),
            result=None,
        )
        ctx.should_finished(m.steam_wall_cmd)

        # 游戏库未公开
        private_lib = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam wall "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, private_lib)
        ctx.should_call_send(
            private_lib,
            Message("该账号未公开 Steam 游戏详情"),
            result=None,
        )
        ctx.should_finished(m.steam_wall_cmd)

        # 游戏库无游玩记录（全部 0 时长）
        zero_playtime = fake_group_message_event_v11(
            message=Message("steam wall 12345"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, zero_playtime)
        ctx.should_call_send(
            zero_playtime,
            Message("该账号游戏库中还没有可展示的游玩记录"),
            result=None,
        )
        ctx.should_finished(m.steam_wall_cmd)

        # 正常出图（玩家摘要缺失时自动降级用 SteamID 作昵称，不报错）
        ok_friend_code = fake_group_message_event_v11(
            message=Message("steam wall 12345"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, ok_friend_code)
        ctx.should_call_send(
            ok_friend_code, Message(MessageSegment.image(b"\x89PNGwall")), result=None
        )
        ctx.should_finished(m.steam_wall_cmd)

    wall_arg = fake_renderer.render_playtime_wall.await_args.args[0]
    assert wall_arg.player_name == "76561197960278073"
    assert wall_arg.total_games == 2
    assert wall_arg.total_playtime_minutes == 6000
    assert len(wall_arg.tiles) == 1
    assert wall_arg.tiles[0].is_perfect is True


async def test_game_command_and_passive_store_link_listener(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, identities, tmp_path
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m
    from nonebot_plugin_steam_info_next.bot.handlers import query as query_mod
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIUnavailable
    from nonebot_plugin_steam_info_next.infra.storage import OwnedGamesStore
    from nonebot_plugin_steam_info_next.models import StoreGameDetail
    from nonebot_plugin_steam_info_next.services import SteamInfoState

    owned_store = OwnedGamesStore(tmp_path / "owned_games.json")
    owned_store.merge_baseline("76561197960278073", ["367520"])
    scene_store.bind(identities.qq, identities.user2, "76561197960278073")
    steam_state = SteamInfoState()
    steam_state.update([_summary("76561197960278073", "Alice")], now=1000)

    async def fake_search(term: str) -> str | None:
        if term == "Hollow Knight":
            return "367520"
        if term == "2077":
            return "1091500"
        if term == "NotExist":
            return None
        raise SteamAPIUnavailable("down")

    async def fake_detail(app_id: str) -> StoreGameDetail | None:
        if app_id in {"367520", "730", "1091500"}:
            return StoreGameDetail(app_id=app_id, name=f"Game-{app_id}")
        return None

    fake_client = AsyncMock()
    fake_client.search_store_game = AsyncMock(side_effect=fake_search)
    fake_client.fetch_store_game_detail = AsyncMock(side_effect=fake_detail)
    fake_client.fetch_game_header = AsyncMock(return_value=b"hdr")
    fake_client.fetch_avatar = AsyncMock(return_value=b"av")
    fake_client.fetch_avatar_frame = AsyncMock(return_value=None)
    fake_client.get_player_summaries = AsyncMock(return_value=[])

    fake_renderer = AsyncMock()
    fake_renderer.render_store_game = AsyncMock(return_value=b"\x89PNGstore")

    monkeypatch.setattr(query_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(query_mod, "get_owned_games_store", lambda: owned_store)
    monkeypatch.setattr(query_mod, "get_steam_state", lambda: steam_state)
    monkeypatch.setattr(query_mod, "get_steam_client", lambda: fake_client)
    monkeypatch.setattr(query_mod, "get_renderer", lambda: fake_renderer)

    # 挂载全量 matcher（同时包含 steam_game_cmd 与 steam_store_link_cmd），验证无双重回复
    async with app.test_matcher(_all_matchers()) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        # 1. 私聊被动发链接完全静默不回复
        private_link = fake_private_message_event_v11(
            message=Message("看看 https://store.steampowered.com/app/367520/")
        )
        ctx.receive_event(bot, private_link)
        ctx.should_finished(m.steam_store_link_cmd)

        # 2. 私聊主动 steam game 受 SceneGuard 拦截提示
        private_cmd = fake_private_message_event_v11(
            message=Message("steam game 367520")
        )
        ctx.receive_event(bot, private_cmd)
        ctx.should_call_send(
            private_cmd, Message("暂不支持在私聊中使用该命令"), result=None
        )
        ctx.should_finished(m.steam_game_cmd)

        # 3. 主动查询：按带空格游戏名 / 纯数字游戏名(如 2077 走搜索) / 搜不到 / 搜索异常 / 详情失败 / 直接带商店链接（仅回复一次）
        by_name = fake_group_message_event_v11(
            message=Message("steam game Hollow Knight"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, by_name)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            by_name, Message(MessageSegment.image(b"\x89PNGstore")), result=None
        )
        ctx.should_finished(m.steam_game_cmd)

        by_numeric_name = fake_group_message_event_v11(
            message=Message("steam game 2077"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, by_numeric_name)
        ctx.should_call_send(
            by_numeric_name, Message(MessageSegment.image(b"\x89PNGstore")), result=None
        )
        ctx.should_finished(m.steam_game_cmd)

        not_found = fake_group_message_event_v11(
            message=Message("steam game NotExist"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, not_found)
        ctx.should_call_send(not_found, Message("未找到匹配的 Steam 游戏"), result=None)
        ctx.should_finished(m.steam_game_cmd)

        search_err = fake_group_message_event_v11(
            message=Message("steam game Broken"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, search_err)
        ctx.should_call_send(
            search_err, Message("获取 Steam 游戏信息失败"), result=None
        )
        ctx.should_finished(m.steam_game_cmd)

        missing_detail = fake_group_message_event_v11(
            message=Message("steam game https://store.steampowered.com/app/99999999/"),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, missing_detail)
        ctx.should_call_send(
            missing_detail, Message("获取 Steam 游戏信息失败"), result=None
        )
        ctx.should_finished(m.steam_game_cmd)

        cmd_with_link = fake_group_message_event_v11(
            message=Message(
                "steam game https://store.steampowered.com/app/367520/Hollow_Knight/"
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, cmd_with_link)
        ctx.should_call_send(
            cmd_with_link, Message(MessageSegment.image(b"\x89PNGstore")), result=None
        )
        ctx.should_finished(m.steam_game_cmd)

        # 4. 群聊被动链接：含多个链接仅解析第 1 个，无冷却重复发照常解析，失效链接静默
        multi_link = fake_group_message_event_v11(
            message=Message(
                "推荐 https://store.steampowered.com/app/730/ 和 https://store.steampowered.com/app/367520/"
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, multi_link)
        ctx.should_call_send(
            multi_link, Message(MessageSegment.image(b"\x89PNGstore")), result=None
        )
        ctx.should_finished(m.steam_store_link_cmd)

        repeat_link = fake_group_message_event_v11(
            message=Message("再看 https://store.steampowered.com/app/730/"),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, repeat_link)
        ctx.should_call_send(
            repeat_link, Message(MessageSegment.image(b"\x89PNGstore")), result=None
        )
        ctx.should_finished(m.steam_store_link_cmd)

        invalid_link = fake_group_message_event_v11(
            message=Message("失效 https://store.steampowered.com/app/99999999/"),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, invalid_link)
        ctx.should_pass_rule(m.steam_store_link_cmd)

    # 2077 走游戏名搜索命中 1091500；主动带链接仅回复一次；被动多链接仅解析第 1 个 730
    assert [
        call.args[0].detail.app_id
        for call in fake_renderer.render_store_game.await_args_list
    ] == ["367520", "1091500", "367520", "730", "730"]
    assert fake_renderer.render_store_game.await_args_list[0].args[0].total_owners == 1


async def test_unbind_prunes_orphan_baseline_library_on_refreshes_and_bad_mention_safe(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, tmp_path: Path, identities
) -> None:
    import asyncio

    from nonebot_plugin_uniref import RefContext

    from nonebot_plugin_steam_info_next.bot import runtime
    from nonebot_plugin_steam_info_next.bot.handlers import bind as bind_mod
    from nonebot_plugin_steam_info_next.bot.handlers import manage as manage_mod
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m
    from nonebot_plugin_steam_info_next.bot.handlers import query as query_mod
    from nonebot_plugin_steam_info_next.infra.storage import OwnedGamesStore
    from nonebot_plugin_steam_info_next.models import OwnedGame

    owned_store = OwnedGamesStore(tmp_path / "owned_games.json")
    steam_id = "76561197960278073"
    scene_store.bind(identities.qq, identities.user, steam_id)
    scene_store.bind(identities.qq2, identities.user, steam_id)
    owned_store.merge_baseline(steam_id, ["367520"])
    owned_store.save()

    fake_client = AsyncMock()
    fake_client.get_owned_games = AsyncMock(
        return_value=[OwnedGame("367520", "HK"), OwnedGame("1245620", "Elden Ring")]
    )
    monkeypatch.setattr(bind_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(bind_mod, "get_owned_games_store", lambda: owned_store)
    monkeypatch.setattr(bind_mod, "get_steam_client", lambda: fake_client)
    monkeypatch.setattr(manage_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(manage_mod, "get_owned_games_store", lambda: owned_store)
    monkeypatch.setattr(manage_mod, "get_steam_client", lambda: fake_client)
    monkeypatch.setattr(query_mod, "get_store", lambda: scene_store)

    # 1. 仅从 1001 解绑时（1002 仍绑定），保留基线；从 1002 也解绑后，自动清理孤立基线
    async with app.test_matcher([m.steam_cmd, m.steam_unbind_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        unbind_1 = fake_group_message_event_v11(
            message=Message("steam unbind"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, unbind_1)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(unbind_1, Message("已解绑 SteamID"), result=None)
        ctx.should_finished(m.steam_unbind_cmd)

    assert owned_store.has_baseline(steam_id)

    async with app.test_matcher([m.steam_cmd, m.steam_unbind_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        unbind_2 = fake_group_message_event_v11(
            message=Message("steam unbind"), group_id=1002, user_id=42
        )
        ctx.receive_event(bot, unbind_2)
        _expect_group_session(ctx, 1002, 42)
        ctx.should_call_send(unbind_2, Message("已解绑 SteamID"), result=None)
        ctx.should_finished(m.steam_unbind_cmd)

    assert not owned_store.has_baseline(steam_id)

    # 2. steam library off -> on 时静默刷新合并当前群绑定账号的游戏库基线
    scene_store.bind(identities.qq, identities.user, steam_id)
    owned_store.merge_baseline(steam_id, ["367520"])
    scene_store.set_enabled(identities.qq, "library", False)
    async with app.test_matcher([m.steam_cmd, m.steam_library_on_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        lib_on = fake_group_message_event_v11(
            message=Message("steam library on"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, lib_on)
        _expect_group_session(ctx, 1001, 99)
        ctx.should_call_send(lib_on, Message("已开启新游戏入库播报"), result=None)
        ctx.should_finished(m.steam_library_on_cmd)

    if runtime.background_tasks:
        await asyncio.gather(*list(runtime.background_tasks))
    assert owned_store.get_known_ids(steam_id) == {"367520", "1245620"}

    # 3. close_resources 能干净取消未完成的后台基线刷新任务
    blocked = asyncio.Event()

    async def slow_owned(_sid: str):
        await blocked.wait()
        return []

    fake_client.get_owned_games = AsyncMock(side_effect=slow_owned)
    runtime.schedule_owned_games_refresh(
        [steam_id], client=fake_client, owned_store=owned_store
    )
    assert len(runtime.background_tasks) == 1
    await runtime.close_resources()
    assert not runtime.background_tasks

    # 4. build_user_ref 对非法 @ 提及（如 Telegram @username）抛出 ValueError 时优雅提示
    from typing import get_args

    ref_ctx_cls = get_args(RefContext)[0]

    def bad_user_ref(_self: object, _raw: str):
        raise ValueError("invalid platform user id")

    monkeypatch.setattr(ref_ctx_cls, "build_user_ref", bad_user_ref)
    async with app.test_matcher(
        [m.steam_cmd, m.steam_bind_cmd, m.steam_info_cmd, m.steam_unbind_cmd]
    ) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        bad_bind = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam bind 23456 "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, bad_bind)
        ctx.should_call_send(bad_bind, Message("请 @ 具体群成员"), result=None)
        ctx.should_finished(m.steam_bind_cmd)

        bad_info = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam info "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, bad_info)
        ctx.should_call_send(
            bad_info,
            Message("请 @ 具体群成员或输入 SteamID 或好友代码"),
            result=None,
        )
        ctx.should_finished(m.steam_info_cmd)

        bad_unbind = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steam unbind "), MessageSegment.at(43)]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, bad_unbind)
        ctx.should_call_send(
            bad_unbind,
            Message("请 @ 具体群成员或输入 SteamID 或好友代码"),
            result=None,
        )
        ctx.should_finished(m.steam_unbind_cmd)


async def test_member_leave_notice_auto_unbinds_group_and_guild(
    app: App,
    monkeypatch: pytest.MonkeyPatch,
    scene_store,
    identities,
    tmp_path: Path,
) -> None:
    from types import SimpleNamespace

    from nonebot.adapters.discord import Adapter as DiscordAdapter
    from nonebot.adapters.discord import Bot as DiscordBot
    from nonebot.adapters.discord.api.model import User as DiscordUser
    from nonebot.adapters.discord.config import BotInfo as DiscordBotInfo
    from nonebot.adapters.discord.event import GuildMemberRemoveEvent
    from nonebot_plugin_uninfo.adapters.discord.main import fetcher as discord_fetcher
    from nonebot_plugin_uniref import SceneKind, SceneRef, UserRef

    from nonebot_plugin_steam_info_next.bot.handlers import bind as bind_mod
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m
    from nonebot_plugin_steam_info_next.infra.storage import OwnedGamesStore

    discord_fetcher.session_cache.clear()
    owned_store = OwnedGamesStore(tmp_path / "owned_games.json")
    monkeypatch.setattr(bind_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(bind_mod, "get_owned_games_store", lambda: owned_store)

    # 1. OneBot V11 退群 / 被踢：确认解绑的是 event.user_id 而非 operator_id，且静默不发消息
    operator_user = UserRef("QQClient", "99")
    scene_store.bind(identities.qq, identities.user, "76561198000000001")
    scene_store.bind(identities.qq, operator_user, "76561198000000009")
    scene_store.bind(identities.qq, identities.user2, "76561198000000002")
    scene_store.bind(identities.qq2, identities.user2, "76561198000000002")
    owned_store.merge_baseline("76561198000000001", ["730"])
    owned_store.merge_baseline("76561198000000009", ["400"])
    owned_store.merge_baseline("76561198000000002", ["367520"])

    def _expect_decrease_apis(
        ctx, group_id: int, user_id: int, operator_id: int
    ) -> None:
        ctx.should_call_api(
            "get_group_info",
            {"group_id": group_id},
            result={"group_id": group_id, "group_name": "测试群"},
        )
        ctx.should_call_api(
            "get_group_member_info",
            {"group_id": group_id, "user_id": user_id, "no_cache": True},
            result={
                "group_id": group_id,
                "user_id": user_id,
                "card": "",
                "sex": "unknown",
            },
        )
        ctx.should_call_api(
            "get_group_member_info",
            {"group_id": group_id, "user_id": operator_id, "no_cache": True},
            result={
                "group_id": group_id,
                "user_id": operator_id,
                "card": "",
                "sex": "unknown",
            },
        )

    async with app.test_matcher(m.steam_member_leave_notice) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter, self_id="1")

        # 管理员 99 踢出成员 42 -> 解绑 42 并清理孤立基线，不误伤管理员 99
        kick_event = fake_group_decrease_event_v11(
            group_id=1001, user_id=42, operator_id=99, sub_type="kick", self_id=1
        )
        ctx.receive_event(bot, kick_event)
        _expect_decrease_apis(ctx, 1001, 42, 99)
        ctx.should_pass_rule(m.steam_member_leave_notice)

        # 成员 43 主动退群 1001 -> 仅清 1001 绑定，因 1002 仍持有同号故保留其基线
        leave_event = fake_group_decrease_event_v11(
            group_id=1001, user_id=43, operator_id=43, sub_type="leave", self_id=1
        )
        ctx.receive_event(bot, leave_event)
        _expect_decrease_apis(ctx, 1001, 43, 43)
        ctx.should_pass_rule(m.steam_member_leave_notice)

        # Bot 自身被踢（kick_me）前置规则直接过滤，不查 API
        kick_me = fake_group_decrease_event_v11(
            group_id=1001, user_id=1, operator_id=99, sub_type="kick_me", self_id=1
        )
        ctx.receive_event(bot, kick_me)
        ctx.should_not_pass_rule(m.steam_member_leave_notice)

        # 非离开通知（如入群通知）直接过滤，不触发 uninfo
        join_event = fake_group_increase_event_v11(group_id=1001, user_id=42)
        ctx.receive_event(bot, join_event)
        ctx.should_not_pass_rule(m.steam_member_leave_notice)

    assert scene_store.get_bind(identities.qq, identities.user) is None
    assert not owned_store.has_baseline("76561198000000001")
    assert scene_store.get_bind(identities.qq, operator_user) is not None
    assert owned_store.has_baseline("76561198000000009")
    assert scene_store.get_bind(identities.qq, identities.user2) is None
    assert scene_store.get_bind(identities.qq2, identities.user2) is not None
    assert owned_store.has_baseline("76561198000000002")

    # 2. Discord 服务器退服（GuildMemberRemoveEvent）-> 按 parent_scene_ref 联动清理该服下所有子频道
    guild1 = SceneRef("Discord", SceneKind.GUILD, "9001")
    guild2 = SceneRef("Discord", SceneKind.GUILD, "9002")
    ch_other_guild = SceneRef("Discord", SceneKind.CHANNEL_TEXT, "3001")
    dc_other_user = UserRef("Discord", "43")
    dc_bot_user = UserRef("Discord", "100")

    scene_store.bind(
        identities.discord,
        identities.discord_user,
        "76561198000000011",
        parent_scene=guild1,
    )
    scene_store.bind(
        identities.discord2,
        identities.discord_user,
        "76561198000000012",
        parent_scene=guild1,
    )
    scene_store.bind(
        identities.discord,
        dc_other_user,
        "76561198000000013",
        parent_scene=guild1,
    )
    scene_store.bind(
        identities.discord,
        dc_bot_user,
        "76561198000000015",
        parent_scene=guild1,
    )
    scene_store.bind(
        ch_other_guild,
        identities.discord_user,
        "76561198000000014",
        parent_scene=guild2,
    )
    owned_store.merge_baseline("76561198000000011", ["730"])
    owned_store.merge_baseline("76561198000000012", ["400"])
    owned_store.merge_baseline("76561198000000013", ["504230"])
    owned_store.merge_baseline("76561198000000014", ["413150"])
    owned_store.merge_baseline("76561198000000015", ["570"])

    async with app.test_matcher(m.steam_member_leave_notice) as ctx:
        dc_adapter = nonebot.get_adapter(DiscordAdapter)
        dc_bot = ctx.create_bot(
            base=DiscordBot,
            adapter=dc_adapter,
            self_id="100",
            bot_info=DiscordBotInfo(token="test-token"),
        )

        dc_leave = GuildMemberRemoveEvent(
            guild_id=9001,
            user=DiscordUser(id=42, username="alice", discriminator="0", avatar=None),
        )
        ctx.receive_event(dc_bot, dc_leave)
        ctx.should_call_api(
            "get_guild",
            {"guild_id": 9001},
            result=SimpleNamespace(name="TestGuild", icon=None),
        )
        ctx.should_pass_rule(m.steam_member_leave_notice)

        # Bot 自身 user.id == bot.self_id 的退服通知被忽略
        dc_self_leave = GuildMemberRemoveEvent(
            guild_id=9001,
            user=DiscordUser(id=100, username="bot", discriminator="0", avatar=None),
        )
        ctx.receive_event(dc_bot, dc_self_leave)
        ctx.should_call_api(
            "get_guild",
            {"guild_id": 9001},
            result=SimpleNamespace(name="TestGuild", icon=None),
        )
        ctx.should_pass_rule(m.steam_member_leave_notice)

    assert scene_store.get_bind(identities.discord, identities.discord_user) is None
    assert scene_store.get_bind(identities.discord2, identities.discord_user) is None
    assert not owned_store.has_baseline("76561198000000011")
    assert not owned_store.has_baseline("76561198000000012")
    assert scene_store.get_bind(identities.discord, dc_other_user) is not None
    assert owned_store.has_baseline("76561198000000013")
    assert scene_store.get_bind(ch_other_guild, identities.discord_user) is not None
    assert owned_store.has_baseline("76561198000000014")
    assert scene_store.get_bind(identities.discord, dc_bot_user) is not None
    assert owned_store.has_baseline("76561198000000015")

    # 3. Telegram 群组退群（GROUP）同步清理该群及其下所有论坛话题（parent=GUILD:<chat_id>）绑定
    tg_group = SceneRef("Telegram", SceneKind.GROUP, "-1001")
    tg_guild = SceneRef("Telegram", SceneKind.GUILD, "-1001")
    tg_topic = SceneRef("Telegram", SceneKind.CHANNEL_TEXT, "-1001:42")
    tg_user = UserRef("Telegram", "555")
    scene_store.bind(tg_group, tg_user, "76561198000000021")
    scene_store.bind(tg_topic, tg_user, "76561198000000022", parent_scene=tg_guild)
    owned_store.merge_baseline("76561198000000021", ["730"])
    owned_store.merge_baseline("76561198000000022", ["400"])

    await bind_mod.member_leave_handle(
        SimpleNamespace(self_id="999"),  # type: ignore[arg-type]
        SimpleNamespace(),  # type: ignore[arg-type]
        SimpleNamespace(user=SimpleNamespace(id="555")),  # type: ignore[arg-type]
        SimpleNamespace(scene_ref=tg_group, user_ref=tg_user),  # type: ignore[arg-type]
    )
    assert scene_store.get_bind(tg_group, tg_user) is None
    assert scene_store.get_bind(tg_topic, tg_user) is None
    assert not owned_store.has_baseline("76561198000000021")
    assert not owned_store.has_baseline("76561198000000022")


async def test_silent_owned_refresh_preserves_other_group_broadcasts_and_skips_unbound(
    app: App,
    monkeypatch: pytest.MonkeyPatch,
    scene_store,
    identities,
    tmp_path: Path,
) -> None:
    import asyncio

    from nonebot_plugin_steam_info_next.bot import runtime
    from nonebot_plugin_steam_info_next.bot.handlers import bind as bind_mod
    from nonebot_plugin_steam_info_next.bot.handlers import manage as manage_mod
    from nonebot_plugin_steam_info_next.bot.handlers import matcher as m
    from nonebot_plugin_steam_info_next.infra.storage import OwnedGamesStore
    from nonebot_plugin_steam_info_next.models import OwnedGame

    owned_store = OwnedGamesStore(tmp_path / "owned_games.json")
    steam_id = "76561197960278073"  # friend code 12345
    # 群 1001 已开启 library 且已有旧基线；玩家刚买了新游戏 1245620 尚未轮询播报
    scene_store.bind(identities.qq, identities.user, steam_id)
    owned_store.merge_baseline(steam_id, ["367520"])
    owned_store.save()

    fake_client = AsyncMock()
    fake_client.lookup_player = AsyncMock(return_value=_summary(steam_id, "Alice"))
    fake_client.get_owned_games = AsyncMock(
        return_value=[OwnedGame("367520", "HK"), OwnedGame("1245620", "Elden Ring")]
    )
    monkeypatch.setattr(bind_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(bind_mod, "get_owned_games_store", lambda: owned_store)
    monkeypatch.setattr(bind_mod, "get_steam_client", lambda: fake_client)
    monkeypatch.setattr(manage_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(manage_mod, "get_owned_games_store", lambda: owned_store)
    monkeypatch.setattr(manage_mod, "get_steam_client", lambda: fake_client)

    # 1. 群 1002 绑定同一 SteamID，以及随后 1002 执行 steam library off -> on，均不得静默吞掉 1001 待播的新游戏
    async with app.test_matcher([m.steam_cmd, m.steam_bind_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        bind_g2 = fake_group_message_event_v11(
            message=Message("steam bind 12345"), group_id=1002, user_id=42
        )
        ctx.receive_event(bot, bind_g2)
        _expect_group_session(ctx, 1002, 42)
        ctx.should_call_send(
            bind_g2,
            Message(f"已绑定你的 SteamID 为 Alice（{steam_id}）"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

        # 同群重复绑定相同 SteamID 同样不触发静默刷新
        rebind_same = fake_group_message_event_v11(
            message=Message("steam bind 12345"), group_id=1002, user_id=42
        )
        ctx.receive_event(bot, rebind_same)
        ctx.should_call_send(
            rebind_same,
            Message(f"已更新你的 SteamID 为 Alice（{steam_id}）"),
            result=None,
        )
        ctx.should_finished(m.steam_bind_cmd)

    if runtime.background_tasks:
        await asyncio.gather(*list(runtime.background_tasks))
    fake_client.get_owned_games.assert_not_awaited()
    assert owned_store.get_known_ids(steam_id) == {"367520"}

    scene_store.set_enabled(identities.qq2, "library", False)
    async with app.test_matcher([m.steam_cmd, m.steam_library_on_cmd]) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        lib_on_g2 = fake_group_message_event_v11(
            message=Message("steam library on"),
            group_id=1002,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, lib_on_g2)
        _expect_group_session(ctx, 1002, 99)
        ctx.should_call_send(lib_on_g2, Message("已开启新游戏入库播报"), result=None)
        ctx.should_finished(m.steam_library_on_cmd)

    if runtime.background_tasks:
        await asyncio.gather(*list(runtime.background_tasks))
    fake_client.get_owned_games.assert_not_awaited()
    assert owned_store.get_known_ids(steam_id) == {"367520"}

    # 2. 后台静默刷新在途期间账号被全部解绑：刷新返回后不复活孤立基线
    orphan_id = "76561197960289184"
    scene_store.bind(identities.qq, identities.user2, orphan_id)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_owned(sid: str):
        entered.set()
        await release.wait()
        return [OwnedGame("730", "CS2")]

    fake_client.get_owned_games = AsyncMock(side_effect=slow_owned)
    runtime.schedule_owned_games_refresh(
        [orphan_id],
        client=fake_client,
        owned_store=owned_store,
        scene_store=scene_store,
    )
    await entered.wait()
    scene_store.unbind(identities.qq, identities.user2)
    release.set()
    if runtime.background_tasks:
        await asyncio.gather(*list(runtime.background_tasks))
    assert not owned_store.has_baseline(orphan_id)
