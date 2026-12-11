from __future__ import annotations

from unittest.mock import AsyncMock

import httpx
import nonebot
import pytest
from nonebot.adapters.onebot.v11 import Adapter, Bot, Message, MessageSegment
from nonebug import App

from .fake import fake_group_message_event_v11, fake_private_message_event_v11


def _summary(steam_id: str, name: str):
    from nonebot_plugin_steam_info_next.models import PlayerSummary

    return PlayerSummary(
        steam_id=steam_id,
        persona_name=name,
        avatar_full="https://example.com/af.jpg",
        avatar_hash="hash",
        persona_state=1,
    )


@pytest.fixture(autouse=True)
def _isolate_handler_test(monkeypatch: pytest.MonkeyPatch) -> None:
    """跳过连接期群列表查询，并清空 Uninfo 会话缓存保证用例顺序无关。"""
    from nonebot_plugin_uninfo.adapters.onebot11.main import fetcher

    from nonebot_plugin_steam_info_next.bot import runtime

    monkeypatch.setitem(runtime.get_availability().snapshots, "OneBot V11", {})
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


async def test_bind_watch_claim_and_unbind_commands(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store
) -> None:
    from nonebot_plugin_uniref import SceneKind

    from nonebot_plugin_steam_info_next.bot import runtime
    from nonebot_plugin_steam_info_next.bot.handlers import bind as bind_mod
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIUnavailable

    async def fake_lookup(steam_id: str):
        if steam_id == "76561197960278073":
            return _summary(steam_id, "Alice")
        return None

    fake_client = AsyncMock()
    fake_client.lookup_player = AsyncMock(side_effect=fake_lookup)
    monkeypatch.setattr(bind_mod, "get_store", lambda: scene_store)
    monkeypatch.setattr(bind_mod, "get_steam_client", lambda: fake_client)
    monkeypatch.setitem(
        runtime.get_availability().snapshots,
        "OneBot V11",
        {SceneKind.GROUP: {"9999"}},
    )

    async with app.test_matcher(bind_mod.bind) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        private_event = fake_private_message_event_v11(
            message=Message("steambind 12345")
        )
        ctx.receive_event(bot, private_event)
        ctx.should_call_send(
            private_event, Message("暂不支持在私聊中使用该命令"), result=None
        )
        ctx.should_finished(bind_mod.bind)

        group_event = fake_group_message_event_v11(
            message=Message("steambind 12345"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, group_event)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            group_event,
            Message("已绑定你的 Steam ID 为 Alice（76561197960278073）"),
            result=None,
        )
        ctx.should_finished(bind_mod.bind)

        # 查无此人拦截
        missing_event = fake_group_message_event_v11(
            message=Message("steambind 54321"), group_id=1001, user_id=43
        )
        ctx.receive_event(bot, missing_event)
        _expect_group_session(ctx, 1001, 43)
        ctx.should_call_send(
            missing_event,
            Message("未找到该 Steam 账号，请检查输入"),
            result=None,
        )
        ctx.should_finished(bind_mod.bind)

        # 已被他人绑定的 Steam ID 拒绝抢占
        occupied_event = fake_group_message_event_v11(
            message=Message("steambind 12345"), group_id=1001, user_id=43
        )
        ctx.receive_event(bot, occupied_event)
        ctx.should_call_send(
            occupied_event,
            Message("该 Steam 账号已被其他成员绑定"),
            result=None,
        )
        ctx.should_finished(bind_mod.bind)

    known_groups = runtime.get_availability().snapshots["OneBot V11"][SceneKind.GROUP]
    assert known_groups is not None
    assert "1001" in known_groups

    # 管理员追加监听号（含 API 不可用降级保存）
    fake_client.lookup_player.side_effect = SteamAPIUnavailable("down")
    async with app.test_matcher(bind_mod.add_watch) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        member_add = fake_group_message_event_v11(
            message=Message("steamadd 23456"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_add)
        ctx.should_call_send(member_add, Message("仅管理员可以使用该命令"), result=None)
        ctx.should_finished(bind_mod.add_watch)

        admin_add = fake_group_message_event_v11(
            message=Message("steamadd 23456"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_add)
        _expect_group_session(ctx, 1001, 99)
        ctx.should_call_send(
            admin_add,
            Message(
                "已添加 Steam 账号：76561197960289184（暂无法连接 Steam API 校验，已先保存）"
            ),
            result=None,
        )
        ctx.should_finished(bind_mod.add_watch)

    # 非管理员带参解绑被拦截；管理员可按好友代码清理监听号、按 @ 解绑成员
    async with app.test_matcher(bind_mod.unbind) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        member_unbind_other = fake_group_message_event_v11(
            message=Message("steamunbind 23456"),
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
        ctx.should_finished(bind_mod.unbind)

        admin_unbind_id = fake_group_message_event_v11(
            message=Message("steamunbind 23456"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_unbind_id)
        ctx.should_call_send(
            admin_unbind_id,
            Message("已解绑 Steam ID：76561197960289184"),
            result=None,
        )
        ctx.should_finished(bind_mod.unbind)

        admin_unbind_at = fake_group_message_event_v11(
            message=Message(
                [MessageSegment.text("steamunbind "), MessageSegment.at(42)]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_unbind_at)
        ctx.should_call_send(
            admin_unbind_at,
            Message("已解绑该用户的 Steam ID"),
            result=None,
        )
        ctx.should_finished(bind_mod.unbind)


async def test_disable_command_enforces_admin_permission(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import manage as manage_mod

    monkeypatch.setattr(manage_mod, "get_store", lambda: scene_store)

    async with app.test_matcher(manage_mod.disable) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        member_event = fake_group_message_event_v11(
            message=Message("steamdisable"),
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_event)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            member_event, Message("仅管理员可以使用该命令"), result=None
        )
        ctx.should_finished(manage_mod.disable)

        admin_event = fake_group_message_event_v11(
            message=Message("steamdisable"),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_event)
        _expect_group_session(ctx, 1001, 99)
        ctx.should_call_send(admin_event, Message("已禁用 Steam 播报"), result=None)
        ctx.should_finished(manage_mod.disable)


async def test_help_list_check_and_info_commands(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, identities
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import query as query_mod
    from nonebot_plugin_steam_info_next.models import PlayerProfile

    monkeypatch.setattr(query_mod, "get_store", lambda: scene_store)

    async with app.test_matcher(query_mod.help_cmd) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        event = fake_group_message_event_v11(message=Message("steamhelp"))
        ctx.receive_event(bot, event)
        ctx.should_call_send(event, Message(query_mod.HELP_TEXT), result=None)
        ctx.should_finished(query_mod.help_cmd)

    async with app.test_matcher(query_mod.check) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        # 带多余参数时不触发 steamcheck
        extra_event = fake_group_message_event_v11(
            message=Message("steamcheck extra"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, extra_event)
        ctx.should_not_pass_rule(query_mod.check)

        event = fake_group_message_event_v11(
            message=Message("steamcheck"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, event)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            event,
            Message("当前场景还没有绑定 Steam 账号，请先使用 steambind 进行绑定"),
            result=None,
        )
        ctx.should_finished(query_mod.check)

    # 空列表提示
    async with app.test_matcher(query_mod.list_binds) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        event = fake_group_message_event_v11(
            message=Message("steamlist"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, event)
        ctx.should_call_send(event, Message("当前还没有绑定Steam账号"), result=None)
        ctx.should_finished(query_mod.list_binds)

    # 测试 steamlist（部分返回时按条降级，且标出监听号）与 steaminfo @某人
    scene_store.bind(identities.qq, identities.user2, "76561197960278073")
    scene_store.add_watch(identities.qq, "76561197960289184")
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

    async with app.test_matcher(query_mod.list_binds) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        event = fake_group_message_event_v11(
            message=Message("steamlist"), group_id=1001, user_id=42
        )
        ctx.receive_event(bot, event)
        expected = (
            "- Bob | 好友代码 12345 | ID 76561197960278073\n"
            "- 未知玩家 [监听] | 好友代码 23456 | ID 76561197960289184"
        )
        ctx.should_call_send(event, Message(expected), result=None)
        ctx.should_finished(query_mod.list_binds)

    async with app.test_matcher(query_mod.info) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        event = fake_group_message_event_v11(
            message=Message([MessageSegment.text("steaminfo "), MessageSegment.at(43)]),
            group_id=1001,
            user_id=42,
        )
        ctx.receive_event(bot, event)
        ctx.should_call_send(
            event, Message(MessageSegment.image(b"\x89PNGfake")), result=None
        )
        ctx.should_finished(query_mod.info)
    fake_client.get_player_profile.assert_awaited_once_with("76561197960278073")


async def test_update_scene_info_parses_mixed_name_and_image(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, identities
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import manage as manage_mod

    monkeypatch.setattr(manage_mod, "get_store", lambda: scene_store)
    fake_client = AsyncMock()
    fake_client.download_bytes = AsyncMock(return_value=b"\x89PNG-group-avatar")
    monkeypatch.setattr(
        "nonebot_plugin_steam_info_next.bot.handlers.depends.get_steam_client",
        lambda: fake_client,
    )

    update_message = Message(
        [
            MessageSegment.text("steamupdate "),
            MessageSegment.image("https://example.com/group.png"),
            MessageSegment.text(" 开黑小分队"),
        ]
    )

    async with app.test_matcher(manage_mod.update_scene_info) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)

        member_event = fake_group_message_event_v11(
            message=update_message,
            group_id=1001,
            user_id=42,
            sender={"user_id": 42, "nickname": "member", "role": "member"},
        )
        ctx.receive_event(bot, member_event)
        _expect_group_session(ctx, 1001, 42)
        ctx.should_call_send(
            member_event, Message("仅管理员可以使用该命令"), result=None
        )
        ctx.should_finished(manage_mod.update_scene_info)

        admin_event = fake_group_message_event_v11(
            message=update_message,
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_event)
        _expect_group_session(ctx, 1001, 99)
        ctx.should_call_send(admin_event, Message("更新成功"), result=None)
        ctx.should_finished(manage_mod.update_scene_info)

    assert scene_store.get_info(identities.qq) == (
        b"\x89PNG-group-avatar",
        "开黑小分队",
    )
    fake_client.download_bytes.assert_awaited_once_with("https://example.com/group.png")


@pytest.mark.parametrize(
    "error",
    [
        ValueError("无法获取图片数据，状态码 404"),
        httpx.ConnectError("connection failed"),
    ],
)
async def test_update_scene_info_handles_image_download_failure(
    app: App, monkeypatch: pytest.MonkeyPatch, scene_store, error: Exception
) -> None:
    from nonebot_plugin_steam_info_next.bot.handlers import manage as manage_mod

    monkeypatch.setattr(manage_mod, "get_store", lambda: scene_store)
    fake_client = AsyncMock()
    fake_client.download_bytes = AsyncMock(side_effect=error)
    monkeypatch.setattr(
        "nonebot_plugin_steam_info_next.bot.handlers.depends.get_steam_client",
        lambda: fake_client,
    )

    async with app.test_matcher(manage_mod.update_scene_info) as ctx:
        adapter = nonebot.get_adapter(Adapter)
        bot = ctx.create_bot(base=Bot, adapter=adapter)
        admin_event = fake_group_message_event_v11(
            message=Message(
                [
                    MessageSegment.text("steamupdate "),
                    MessageSegment.image("https://example.com/expired.png"),
                    MessageSegment.text(" 开黑小分队"),
                ]
            ),
            group_id=1001,
            user_id=99,
            sender={"user_id": 99, "nickname": "admin", "role": "admin"},
        )
        ctx.receive_event(bot, admin_event)
        _expect_group_session(ctx, 1001, 99)
        ctx.should_call_send(
            admin_event, Message("获取图片失败，请重新发送图片重试"), result=None
        )
        ctx.should_finished(manage_mod.update_scene_info)
