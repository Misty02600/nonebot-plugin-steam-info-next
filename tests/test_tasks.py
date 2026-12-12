from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import nonebot
import pytest
from nonebot.adapters.discord import Adapter as DiscordAdapter
from nonebot.adapters.discord import Bot as DiscordBot
from nonebot.adapters.discord.config import BotInfo
from nonebot.adapters.onebot.v11 import Adapter as QQAdapter
from nonebot.adapters.onebot.v11 import Bot as QQBot
from nonebot.exception import ActionFailed


def _summary(
    steam_id: str = "steam-1",
    game: str | None = None,
    *,
    game_id: str | None = None,
):
    from nonebot_plugin_steam_info_next.models import PlayerSummary

    return PlayerSummary(
        steam_id=steam_id,
        persona_name=steam_id,
        avatar_full="https://example.com/af.jpg",
        avatar_hash="hash",
        persona_state=1,
        game_name=game,
        game_id=game_id,
    )


def _tracked(
    steam_id: str = "steam-1",
    game: str | None = None,
    *,
    game_id: str | None = None,
):
    from nonebot_plugin_steam_info_next.models import TrackedPlayer

    return TrackedPlayer(
        summary=_summary(steam_id, game=game, game_id=game_id),
        game_start_time=1000 if game else None,
    )


def _fake_interface(scenes: list[SimpleNamespace], *, error: Exception | None = None):
    async def get_scenes(scene_type=None):
        if error is not None:
            raise error
        return [
            scene for scene in scenes if scene_type is None or scene.type == scene_type
        ]

    async def get_scene(scene_type, scene_id):
        if error is not None:
            raise error
        for scene in scenes:
            if scene.type == scene_type and scene.id == scene_id:
                return scene
        return None

    return SimpleNamespace(get_scenes=get_scenes, get_scene=get_scene)


@pytest.fixture
def task_rig(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, scene_store, identities):
    from nonebot_plugin_steam_info_next.bot import availability as availability_mod
    from nonebot_plugin_steam_info_next.bot import tasks
    from nonebot_plugin_steam_info_next.infra.storage import OwnedGamesStore
    from nonebot_plugin_steam_info_next.models import InGamePresence
    from nonebot_plugin_steam_info_next.services import SteamInfoState

    qq = QQBot(nonebot.get_adapter(QQAdapter), "10001")
    discord = DiscordBot(
        nonebot.get_adapter(DiscordAdapter), "20002", BotInfo(token="offline")
    )
    qq_send = AsyncMock(return_value={"message_id": 1})
    discord_send = AsyncMock(return_value=SimpleNamespace(id=1))
    monkeypatch.setattr(qq, "call_api", qq_send)
    monkeypatch.setattr(discord, "send_to", discord_send)

    bots = {discord.self_id: discord, qq.self_id: qq}
    monkeypatch.setattr(tasks.nonebot, "get_bots", lambda: bots)

    availability = availability_mod.SceneAvailability()
    monkeypatch.setattr(tasks, "get_availability", lambda: availability)
    monkeypatch.setattr(tasks, "baselines", {})
    monkeypatch.setattr(tasks, "skipped_scenes", set())

    state = SteamInfoState()
    owned_store = OwnedGamesStore(tmp_path / "owned_games.json")
    cfg = SimpleNamespace(
        steam_api_key=["k1"],
        steam_broadcast_type="none",
    )
    monkeypatch.setattr(tasks, "BROADCAST_SEND_DELAY", 0.0)
    steam_client = SimpleNamespace(
        get_player_summaries=AsyncMock(return_value=[]),
        get_owned_games=AsyncMock(return_value=None),
        fetch_store_app_info=AsyncMock(return_value=None),
        fetch_avatar=AsyncMock(return_value=b"avatar"),
        fetch_avatar_frame=AsyncMock(return_value=None),
        fetch_game_icon=AsyncMock(return_value=None),
        fetch_in_game_presence=AsyncMock(return_value=InGamePresence()),
        fetch_game_background=AsyncMock(return_value=b"bg"),
        fetch_game_header=AsyncMock(return_value=b"hdr"),
        fetch_scene_avatar=AsyncMock(return_value=b"scene-avatar"),
    )
    renderer = SimpleNamespace(
        render_friends_status=AsyncMock(return_value=b"\x89PNGfake"),
        render_play_changes=AsyncMock(return_value=b"\x89PNGfake"),
        render_owned_games=AsyncMock(return_value=b"\x89PNGowned"),
    )

    monkeypatch.setattr(tasks, "get_store", lambda: scene_store)
    monkeypatch.setattr(tasks, "get_owned_games_store", lambda: owned_store)
    monkeypatch.setattr(tasks, "get_steam_state", lambda: state)
    monkeypatch.setattr(tasks, "get_config", lambda: cfg)
    monkeypatch.setattr(tasks, "get_steam_client", lambda: steam_client)
    monkeypatch.setattr(tasks, "get_renderer", lambda: renderer)

    return SimpleNamespace(
        availability_mod=availability_mod,
        tasks=tasks,
        availability=availability,
        bots=bots,
        qq=qq,
        discord=discord,
        qq_send=qq_send,
        discord_send=discord_send,
        store=scene_store,
        owned_store=owned_store,
        store_path=tmp_path / "groups.json",
        state=state,
        config=cfg,
        client=steam_client,
        renderer=renderer,
        refs=identities,
    )


async def test_discord_registered_first_does_not_steal_qq_and_discord_delivers_to_channel(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.discord, r.refs.discord_user, "steam-1")

    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda bot: _fake_interface(
            [SimpleNamespace(id="1001", type=SceneType.GROUP)]
            if bot is r.qq
            else [SimpleNamespace(id="1001", type=SceneType.CHANNEL_TEXT)]
        ),
    )
    await r.availability.initialize(r.discord)
    await r.availability.initialize(r.qq)

    qq_delivery = r.availability.resolve_delivery(r.refs.qq, r.bots.values())
    dc_delivery = r.availability.resolve_delivery(r.refs.discord, r.bots.values())
    assert qq_delivery is not None
    assert qq_delivery[0] is r.qq
    assert dc_delivery is not None
    assert dc_delivery[0] is r.discord

    old = [_tracked()]
    new = [_tracked(game="Elden Ring")]

    assert await r.tasks.broadcast_steam_info(
        r.refs.qq, old, new, bot=qq_delivery[0], target=qq_delivery[1]
    )
    r.qq_send.assert_awaited_once()
    args, kwargs = r.qq_send.await_args
    assert args == ("send_msg",)
    assert kwargs["message_type"] == "group"
    assert kwargs["group_id"] == 1001
    r.discord_send.assert_not_awaited()

    assert await r.tasks.broadcast_steam_info(
        r.refs.discord, old, new, bot=dc_delivery[0], target=dc_delivery[1]
    )
    r.discord_send.assert_awaited_once()
    assert r.discord_send.await_args.kwargs["channel_id"] == 1001


async def test_query_failure_and_empty_list_mark_unknown_without_mutating_store(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uniref import SceneKind

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.discord, r.refs.discord_user, "steam-1")
    before_bytes = r.store_path.read_bytes()

    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda bot: (
            _fake_interface([], error=RuntimeError("api down"))
            if bot is r.qq
            else _fake_interface([])
        ),
    )
    await r.availability.initialize(r.qq)
    await r.availability.initialize(r.discord)
    assert r.availability.snapshots["OneBot V11"][SceneKind.GROUP] is None
    assert r.availability.snapshots["Discord"][SceneKind.CHANNEL_TEXT] is None

    qq_delivery = r.availability.resolve_delivery(r.refs.qq, [r.qq])
    dc_delivery = r.availability.resolve_delivery(r.refs.discord, [r.discord])
    assert qq_delivery is not None
    assert qq_delivery[0] is r.qq
    assert dc_delivery is not None
    assert dc_delivery[0] is r.discord
    assert r.store_path.read_bytes() == before_bytes


async def test_discord_disconnect_does_not_clear_qq_baseline(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.discord, r.refs.discord_user, "steam-1")

    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda bot: _fake_interface(
            [SimpleNamespace(id="1001", type=SceneType.GROUP)]
            if bot is r.qq
            else [SimpleNamespace(id="1001", type=SceneType.CHANNEL_TEXT)]
        ),
    )

    r.client.get_player_summaries.return_value = [_summary()]
    await r.tasks.initialize_bot(r.qq)
    await r.tasks.initialize_bot(r.discord)
    # 连接时仅初始化平台场景名单，不立即发 Steam API 请求
    r.client.get_player_summaries.assert_not_awaited()
    await r.tasks.run_cycle()
    assert r.refs.qq in r.tasks.baselines
    assert r.refs.discord in r.tasks.baselines
    r.qq_send.assert_not_awaited()
    r.discord_send.assert_not_awaited()

    # Discord 离线后，下轮轮询自动清理 Discord 基线，不影响 QQ 群正常播报
    r.bots.pop(r.discord.self_id)
    r.client.get_player_summaries.return_value = [_summary(game="Elden Ring")]
    await r.tasks.run_cycle()
    assert r.refs.qq in r.tasks.baselines
    assert r.refs.discord not in r.tasks.baselines
    r.qq_send.assert_awaited_once()
    r.discord_send.assert_not_awaited()


async def test_action_failed_and_mid_render_disable_cancel_safely(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    before_bytes = r.store_path.read_bytes()
    r.qq_send.side_effect = ActionFailed("OneBot V11")

    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [SimpleNamespace(id="1001", type=SceneType.GROUP)]
        ),
    )
    await r.availability.initialize(r.qq)
    delivery = r.availability.resolve_delivery(r.refs.qq, [r.qq])
    assert delivery is not None

    assert not await r.tasks.broadcast_steam_info(
        r.refs.qq,
        [_tracked()],
        [_tracked(game="Game")],
        bot=delivery[0],
        target=delivery[1],
    )
    assert r.store_path.read_bytes() == before_bytes

    # 渲染期间群被禁用时取消投递
    r.qq_send.reset_mock()
    r.qq_send.side_effect = None
    r.config.steam_broadcast_type = "part"

    async def disable_during_render(_items):
        r.store.set_enabled(r.refs.qq, "play", False)
        return b"\x89PNGfake"

    r.renderer.render_play_changes = AsyncMock(side_effect=disable_during_render)
    assert not await r.tasks.broadcast_steam_info(
        r.refs.qq,
        [_tracked()],
        [_tracked(game="Game")],
        bot=delivery[0],
        target=delivery[1],
    )
    r.qq_send.assert_not_awaited()


async def test_new_scene_builds_baseline_silently_without_affecting_existing_scene(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [
                SimpleNamespace(id="1001", type=SceneType.GROUP),
                SimpleNamespace(id="1002", type=SceneType.GROUP),
            ]
        ),
    )
    await r.availability.initialize(r.qq)

    r.client.get_player_summaries.return_value = [_summary("steam-1")]
    await r.tasks.run_cycle()
    assert r.refs.qq in r.tasks.baselines
    r.qq_send.assert_not_awaited()

    # 新增场景首次进入轮询时仅静默建立基线；已有基线的旧场景正常比对并播报
    r.store.bind(r.refs.qq2, r.refs.user2, "steam-2")
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Elden Ring"),
        _summary("steam-2", game="Balatro"),
    ]
    await r.tasks.run_cycle()
    assert r.refs.qq2 in r.tasks.baselines
    r.qq_send.assert_awaited_once()
    assert r.qq_send.await_args.kwargs["group_id"] == 1001

    # 下一轮无变化时不重播
    r.qq_send.reset_mock()
    await r.tasks.run_cycle()
    r.qq_send.assert_not_awaited()


async def test_mark_reachable_and_skipped_recovery_rebuilds_baseline_first(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType
    from nonebot_plugin_uniref import SceneKind

    r = task_rig
    r.store.bind(r.refs.qq2, r.refs.user, "steam-1")
    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [SimpleNamespace(id="1001", type=SceneType.GROUP)]
        ),
    )
    await r.availability.initialize(r.qq)

    # 快照外的新群首轮被跳过
    r.client.get_player_summaries.return_value = [_summary("steam-1", game="Hades II")]
    await r.tasks.run_cycle()
    assert r.refs.qq2 in r.tasks.skipped_scenes
    assert r.refs.qq2 not in r.tasks.baselines
    r.client.get_player_summaries.assert_not_awaited()
    r.qq_send.assert_not_awaited()

    # 补录可达后，恢复首轮只建基线不播报
    r.availability.mark_reachable("OneBot V11", SceneKind.GROUP, "1002")
    delivery = r.availability.resolve_delivery(r.refs.qq2, r.bots.values())
    assert delivery is not None
    assert delivery[0] is r.qq

    await r.tasks.run_cycle()
    assert r.refs.qq2 not in r.tasks.skipped_scenes
    assert r.refs.qq2 in r.tasks.baselines
    r.qq_send.assert_not_awaited()

    # 第二轮检测到变化后再正常播报
    r.client.get_player_summaries.return_value = [_summary("steam-1", game="Balatro")]
    await r.tasks.run_cycle()
    r.qq_send.assert_awaited_once()
    assert r.qq_send.await_args.kwargs["group_id"] == 1002


async def test_run_cycle_partial_batch_failure_retains_previous_players(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.qq, r.refs.user2, "steam-2")
    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [SimpleNamespace(id="1001", type=SceneType.GROUP)]
        ),
    )
    await r.availability.initialize(r.qq)

    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Elden Ring"),
        _summary("steam-2", game="Balatro"),
    ]
    await r.tasks.run_cycle()
    r.qq_send.assert_not_awaited()

    # 模拟分批部分失败：本轮仅返回 steam-1，缺失的 steam-2 必须保留且不误报停玩
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Elden Ring")
    ]
    await r.tasks.run_cycle()
    r.qq_send.assert_not_awaited()
    retained_ids = {
        player.summary.steam_id for player in r.tasks.baselines[r.refs.qq].players
    }
    assert retained_ids == {"steam-1", "steam-2"}

    # steam-1 切换游戏而 steam-2 仍缺失时，仅播报 steam-1 变化，不误报 steam-2 不玩了
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Hollow Knight")
    ]
    await r.tasks.run_cycle()
    r.qq_send.assert_awaited_once()
    sent_text = str(r.qq_send.await_args.kwargs["message"])
    assert "Hollow Knight" in sent_text
    assert "steam-2" not in sent_text
    assert "不玩了" not in sent_text


async def test_run_cycle_broadcasts_change_and_stop_immediately(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [SimpleNamespace(id="1001", type=SceneType.GROUP)]
        ),
    )
    await r.availability.initialize(r.qq)

    # 建立基线为游玩 Elden Ring
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Elden Ring")
    ]
    await r.tasks.run_cycle()
    r.qq_send.assert_not_awaited()
    initial_start_time = r.tasks.baselines[r.refs.qq].players[0].game_start_time

    # 持续游玩同款游戏：延续原 game_start_time，不触发播报
    await r.tasks.run_cycle()
    r.qq_send.assert_not_awaited()
    assert r.tasks.baselines[r.refs.qq].players[0].game_start_time == initial_start_time

    # 切新游戏：立即播报 change
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Hollow Knight")
    ]
    await r.tasks.run_cycle()
    r.qq_send.assert_awaited_once()
    change_text = str(r.qq_send.await_args.kwargs["message"])
    assert "Elden Ring" in change_text
    assert "Hollow Knight" in change_text

    # 停玩：首次缺失即立即播报停玩
    r.qq_send.reset_mock()
    r.client.get_player_summaries.return_value = [_summary("steam-1", game=None)]
    await r.tasks.run_cycle()
    r.qq_send.assert_awaited_once()
    stop_text = str(r.qq_send.await_args.kwargs["message"])
    assert "Hollow Knight" in stop_text
    assert "不玩了" in stop_text


async def test_broadcast_ignored_games_per_scene_isolation(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.qq2, r.refs.user2, "steam-1")
    # 仅在 A 群（1001）忽略 VRChat（名称）与 993090（AppID）
    r.store.add_ignored_game(r.refs.qq, "VRChat")
    r.store.add_ignored_game(r.refs.qq, "993090")

    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [
                SimpleNamespace(id="1001", type=SceneType.GROUP),
                SimpleNamespace(id="1002", type=SceneType.GROUP),
            ]
        ),
    )
    await r.availability.initialize(r.qq)

    # 基线为空闲
    r.client.get_player_summaries.return_value = [_summary("steam-1", game=None)]
    await r.tasks.run_cycle()
    r.qq_send.assert_not_awaited()

    # 空闲 -> 仅 A 群忽略的 VRChat：A 群不播报，B 群按开始玩 VRChat 播报
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="VRChat", game_id="438100")
    ]
    await r.tasks.run_cycle()
    r.qq_send.assert_awaited_once()
    assert r.qq_send.await_args.kwargs["group_id"] == 1002
    assert str(r.qq_send.await_args.kwargs["message"]) == "steam-1 开始玩 VRChat 了"

    # VRChat -> 正常游戏 Elden Ring：A 群按开始玩 Elden Ring 播报，B 群按切换播报
    r.qq_send.reset_mock()
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Elden Ring", game_id="1245620")
    ]
    await r.tasks.run_cycle()
    assert r.qq_send.await_count == 2
    sent_by_group = {
        call.kwargs["group_id"]: str(call.kwargs["message"])
        for call in r.qq_send.await_args_list
    }
    assert sent_by_group[1001] == "steam-1 开始玩 Elden Ring 了"
    assert "VRChat" in sent_by_group[1002]
    assert "Elden Ring" in sent_by_group[1002]

    # Elden Ring -> 按 AppID 忽略的应用（仅 A 群）：A 群按停玩 Elden Ring 播报，B 群按切换播报
    r.qq_send.reset_mock()
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Custom Tool", game_id="993090")
    ]
    await r.tasks.run_cycle()
    assert r.qq_send.await_count == 2
    sent_by_group = {
        call.kwargs["group_id"]: str(call.kwargs["message"])
        for call in r.qq_send.await_args_list
    }
    assert "Elden Ring 后不玩了" in sent_by_group[1001]
    assert "Custom Tool" not in sent_by_group[1001]
    assert "Elden Ring" in sent_by_group[1002]
    assert "Custom Tool" in sent_by_group[1002]


async def test_part_broadcast_renders_stacked_three_state_card(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType
    from nonebot_plugin_uniref import UserRef

    r = task_rig
    r.config.steam_broadcast_type = "part"
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.qq, r.refs.user2, "steam-2")
    r.store.bind(r.refs.qq, UserRef("QQClient", "44"), "steam-3")
    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [SimpleNamespace(id="1001", type=SceneType.GROUP)]
        ),
    )
    await r.availability.initialize(r.qq)
    delivery = r.availability.resolve_delivery(r.refs.qq, [r.qq])
    assert delivery is not None

    old = [
        _tracked("steam-1", game=None),
        _tracked("steam-2", game="Hollow Knight", game_id="367520"),
        _tracked("steam-3", game="Balatro", game_id="2379780"),
    ]
    new = [
        _tracked("steam-1", game="Hades II", game_id="1145350"),
        _tracked("steam-2", game="Elden Ring", game_id="1245620"),
        _tracked("steam-3", game=None),
    ]

    assert await r.tasks.broadcast_steam_info(
        r.refs.qq, old, new, bot=delivery[0], target=delivery[1]
    )
    r.renderer.render_play_changes.assert_awaited_once()
    rendered_items = r.renderer.render_play_changes.await_args.args[0]
    assert [item.kind for item in rendered_items] == ["start", "change", "stop"]
    assert [item.game_name for item in rendered_items] == [
        "Hades II",
        "Elden Ring",
        "Balatro",
    ]
    assert all(item.game_background == b"bg" for item in rendered_items)

    r.qq_send.assert_awaited_once()
    sent_msg = r.qq_send.await_args.kwargs["message"]
    assert any(seg.type == "text" for seg in sent_msg)
    assert any(seg.type == "image" for seg in sent_msg)

    # 仅停玩事件时 part 模式同样出图且附带文案
    r.renderer.render_play_changes.reset_mock()
    r.qq_send.reset_mock()
    assert await r.tasks.broadcast_steam_info(
        r.refs.qq,
        [_tracked("steam-3", game="Balatro", game_id=None)],
        [_tracked("steam-3", game=None)],
        bot=delivery[0],
        target=delivery[1],
    )
    r.renderer.render_play_changes.assert_awaited_once()
    stop_items = r.renderer.render_play_changes.await_args.args[0]
    assert len(stop_items) == 1
    assert stop_items[0].kind == "stop"
    assert stop_items[0].game_background is None
    stop_msg = r.qq_send.await_args.kwargs["message"]
    assert any(seg.type == "text" for seg in stop_msg)
    assert any(seg.type == "image" for seg in stop_msg)

    # 卡片渲染异常时自动降级发送纯文本，不丢播报
    r.qq_send.reset_mock()
    r.renderer.render_play_changes = AsyncMock(
        side_effect=RuntimeError("decode failed")
    )
    assert await r.tasks.broadcast_steam_info(
        r.refs.qq,
        [_tracked("steam-1", game=None)],
        [_tracked("steam-1", game="Hades II", game_id="1145350")],
        bot=delivery[0],
        target=delivery[1],
    )
    r.qq_send.assert_awaited_once()
    fallback_msg = r.qq_send.await_args.kwargs["message"]
    assert "Hades II" in str(fallback_msg)
    assert not any(seg.type == "image" for seg in fallback_msg)


async def test_all_broadcast_resolves_scene_display_with_parent_and_error_fallback(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    r = task_rig
    r.config.steam_broadcast_type = "all"
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.discord, r.refs.discord_user, "steam-1")

    qq_scene = SimpleNamespace(
        id="1001",
        type=SceneType.GROUP,
        name="开黑群",
        avatar="https://p.qlogo.cn/gh/1001/1001/",
        parent=None,
    )
    dc_scene = SimpleNamespace(
        id="1001",
        type=SceneType.CHANNEL_TEXT,
        name="general",
        avatar=None,
        parent=SimpleNamespace(
            id="9001",
            name="Gaming Guild",
            avatar="https://cdn.discordapp.com/icons/9001/abc.png",
        ),
    )

    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda bot: _fake_interface([qq_scene] if bot is r.qq else [dc_scene]),
    )
    await r.availability.initialize(r.qq)
    await r.availability.initialize(r.discord)

    qq_delivery = r.availability.resolve_delivery(r.refs.qq, [r.qq])
    dc_delivery = r.availability.resolve_delivery(r.refs.discord, [r.discord])
    assert qq_delivery is not None
    assert dc_delivery is not None

    old = [_tracked("steam-1", game=None)]
    new = [_tracked("steam-1", game="Hades II", game_id="1145350")]

    assert await r.tasks.broadcast_steam_info(
        r.refs.qq, old, new, bot=qq_delivery[0], target=qq_delivery[1]
    )
    r.client.fetch_scene_avatar.assert_awaited_once_with(
        r.refs.qq.encode(), "https://p.qlogo.cn/gh/1001/1001/"
    )
    assert r.renderer.render_friends_status.await_args.args[:2] == (
        b"scene-avatar",
        "开黑群",
    )

    # Discord 文字频道自动回退读取 parent.avatar
    r.client.fetch_scene_avatar.reset_mock()
    r.renderer.render_friends_status.reset_mock()
    assert await r.tasks.broadcast_steam_info(
        r.refs.discord, old, new, bot=dc_delivery[0], target=dc_delivery[1]
    )
    r.client.fetch_scene_avatar.assert_awaited_once_with(
        r.refs.discord.encode(), "https://cdn.discordapp.com/icons/9001/abc.png"
    )
    assert r.renderer.render_friends_status.await_args.args[:2] == (
        b"scene-avatar",
        "general",
    )

    # get_scene 查询异常时优雅降级使用 scene.id 和默认头像
    r.client.fetch_scene_avatar.reset_mock()
    r.renderer.render_friends_status.reset_mock()
    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface([], error=RuntimeError("boom")),
    )
    assert await r.tasks.broadcast_steam_info(
        r.refs.qq, old, new, bot=qq_delivery[0], target=qq_delivery[1]
    )
    r.client.fetch_scene_avatar.assert_awaited_once_with(r.refs.qq.encode(), None)
    assert r.renderer.render_friends_status.await_args.args[:2] == (
        b"scene-avatar",
        "1001",
    )


async def test_owned_games_cycle_independent_image_only_demo_filter_and_fallback(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType
    from nonebot_plugin_uniref import UserRef

    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIUnavailable
    from nonebot_plugin_steam_info_next.models import OwnedGame, StoreAppInfo

    r = task_rig
    # 即使全局 STEAM_BROADCAST_TYPE=none 且 1001 禁用了游玩状态播报，入库播报仍独立出图
    r.config.steam_broadcast_type = "none"
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.qq, r.refs.user2, "steam-private")
    r.store.bind(r.refs.qq, UserRef("QQClient", "44"), "steam-down")
    r.store.set_enabled(r.refs.qq, "play", False)
    r.store.add_ignored_game(r.refs.qq, "1245620")
    r.store.bind(r.refs.qq2, r.refs.user, "steam-1")
    # 2 群关闭新游戏入库播报
    r.store.set_enabled(r.refs.qq2, "library", False)

    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [
                SimpleNamespace(id="1001", type=SceneType.GROUP),
                SimpleNamespace(id="1002", type=SceneType.GROUP),
            ]
        ),
    )
    await r.availability.initialize(r.qq)

    # 预填 SteamInfoState 里的昵称缓存
    r.state.update([_summary("steam-1")], now=1000)

    owned_by_id: dict[str, list[OwnedGame] | None] = {
        "steam-1": [OwnedGame("367520", "Hollow Knight")],
        "steam-private": None,
    }
    unavailable_ids: set[str] = {"steam-down"}

    async def fake_get_owned(sid: str) -> list[OwnedGame] | None:
        if sid in unavailable_ids:
            raise SteamAPIUnavailable("steam down")
        return owned_by_id.get(sid)

    r.client.get_owned_games = AsyncMock(side_effect=fake_get_owned)

    store_info = {
        "1245620": StoreAppInfo(
            app_id="1245620",
            app_type="game",
            name="艾尔登法环",
            discount_percent=40,
            initial_price="¥ 298.00",
            final_price="¥ 178.80",
        ),
        "999001": StoreAppInfo(app_id="999001", app_type="demo", name="Trial Demo"),
        "431960": StoreAppInfo(
            app_id="431960", app_type="application", name="Wallpaper Engine"
        ),
    }
    r.client.fetch_store_app_info = AsyncMock(
        side_effect=lambda app_id: store_info.get(app_id)
    )

    # 1. 首轮只建立基线，绝不播报；私密库与 API 失败账号均不写基线且不影响同轮其他账号
    await r.tasks.run_owned_games_cycle()
    r.qq_send.assert_not_awaited()
    assert r.owned_store.get_known_ids("steam-1") == {"367520"}
    assert not r.owned_store.has_baseline("steam-private")
    assert not r.owned_store.has_baseline("steam-down")

    # 2. 第二轮新增：正式游戏 + Demo + Wallpaper Engine + 无商店详情游戏
    #    Demo 被过滤，steam ignore 不影响入库播报，正常渲染仅发图片（不附带文字），1002 关闭不收
    owned_by_id["steam-1"] = [
        OwnedGame("367520", "Hollow Knight"),
        OwnedGame("1245620", "ELDEN RING"),
        OwnedGame("999001", "Trial Demo"),
        OwnedGame("431960", "Wallpaper Engine"),
        OwnedGame("555555", "Unknown Indie"),
    ]
    await r.tasks.run_owned_games_cycle()
    r.qq_send.assert_awaited_once()
    assert r.qq_send.await_args.kwargs["group_id"] == 1001
    sent_msg = r.qq_send.await_args.kwargs["message"]
    assert any(seg.type == "image" for seg in sent_msg)
    assert not any(seg.type == "text" for seg in sent_msg)

    r.renderer.render_owned_games.assert_awaited_once()
    rendered_items = r.renderer.render_owned_games.await_args.args[0]
    assert len(rendered_items) == 1
    assert [g.app_id for g in rendered_items[0].games] == [
        "431960",
        "555555",
        "1245620",
    ]

    # 3. 退库/漏返或临时 API 不可用后再次恢复：只增不减基线保证不破坏基线、不重复播报
    r.qq_send.reset_mock()
    unavailable_ids.add("steam-1")
    await r.tasks.run_owned_games_cycle()
    unavailable_ids.remove("steam-1")
    assert r.owned_store.get_known_ids("steam-1") == {
        "367520",
        "1245620",
        "999001",
        "431960",
        "555555",
    }
    owned_by_id["steam-1"] = [OwnedGame("367520", "Hollow Knight")]
    await r.tasks.run_owned_games_cycle()
    owned_by_id["steam-1"] = [
        OwnedGame("367520", "Hollow Knight"),
        OwnedGame("1245620", "ELDEN RING"),
    ]
    await r.tasks.run_owned_games_cycle()
    r.qq_send.assert_not_awaited()

    # 4. 卡片渲染异常时自动降级发送纯文本，不丢入库播报
    r.renderer.render_owned_games = AsyncMock(side_effect=RuntimeError("render fail"))
    owned_by_id["steam-1"] = [
        OwnedGame("367520", "Hollow Knight"),
        OwnedGame("1245620", "ELDEN RING"),
        OwnedGame("2379780", "Balatro"),
    ]
    await r.tasks.run_owned_games_cycle()
    r.qq_send.assert_awaited_once()
    fallback_msg = r.qq_send.await_args.kwargs["message"]
    assert "steam-1 现在拥有了《Balatro》" in str(fallback_msg)
    assert not any(seg.type == "image" for seg in fallback_msg)


async def test_disconnect_prunes_stale_state_and_reconnect_shares_state(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda bot: _fake_interface(
            [SimpleNamespace(id="1001", type=SceneType.GROUP)]
            if bot is r.qq
            else [SimpleNamespace(id="1001", type=SceneType.CHANNEL_TEXT)]
        ),
    )

    # 1. 单平台在玩期间离线跨过轮询周期，自动裁剪陈旧状态；恢复重连后不误报停玩
    r.bots.pop(r.discord.self_id)
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Elden Ring")
    ]
    await r.tasks.initialize_bot(r.qq)
    await r.tasks.run_cycle()
    assert r.state.get_players(["steam-1"])[0].summary.game_name == "Elden Ring"

    r.bots.pop(r.qq.self_id)
    await r.tasks.run_cycle()
    assert r.state.get_players(["steam-1"]) == []
    assert r.refs.qq not in r.tasks.baselines

    # 重连后玩家已停玩：首轮轮询静默建立空状态基线，不误报停玩
    r.bots[r.qq.self_id] = r.qq
    r.client.get_player_summaries.return_value = [_summary("steam-1", game=None)]
    await r.tasks.initialize_bot(r.qq)
    await r.tasks.run_cycle()
    r.qq_send.assert_not_awaited()

    # 2. 多平台共享玩家在玩时，第二平台重连直接复用内存快照而不发额外请求
    r.store.bind(r.refs.discord, r.refs.discord_user, "steam-1")
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game="Elden Ring")
    ]
    await r.tasks.run_cycle()
    r.qq_send.reset_mock()
    r.client.get_player_summaries.reset_mock()

    r.bots[r.discord.self_id] = r.discord
    r.client.get_player_summaries.return_value = [_summary("steam-1", game=None)]
    await r.tasks.initialize_bot(r.discord)
    r.client.get_player_summaries.assert_not_awaited()
    # QQ 立即播报停玩；刚恢复可达的 Discord 首轮仅建立基线不误报
    await r.tasks.run_cycle()
    r.qq_send.assert_awaited_once()
    r.discord_send.assert_not_awaited()


async def test_none_mode_skips_renderer_and_owned_cycle_isolates_send_errors(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from nonebot_plugin_uninfo import SceneType
    from nonebot_plugin_uniref import SceneKind

    from nonebot_plugin_steam_info_next.models import OwnedGame

    r = task_rig
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.qq2, r.refs.user2, "steam-1")

    # 1. Availability：initialize 期间的 mark_reachable 被保留，且按 scene.id 而非 target.id 匹配
    init_started = asyncio.Event()
    allow_finish = asyncio.Event()

    async def slow_get_scenes(scene_type=None):
        init_started.set()
        await allow_finish.wait()
        if scene_type == SceneType.GROUP:
            return [SimpleNamespace(id="1001", type=SceneType.GROUP)]
        return []

    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: SimpleNamespace(get_scenes=slow_get_scenes),
    )
    init_task = asyncio.create_task(r.availability.initialize(r.qq))
    await init_started.wait()
    # 初始化尚未完成时不会把未知场景误放行，同时 mark_reachable 会被暂存并在完成后合并
    assert r.availability.resolve_delivery(r.refs.qq2, [r.qq]) is None
    r.availability.mark_reachable("OneBot V11", SceneKind.GROUP, "1002")
    allow_finish.set()
    await init_task
    assert r.availability.resolve_delivery(r.refs.qq, [r.qq]) is not None
    assert r.availability.resolve_delivery(r.refs.qq2, [r.qq]) is not None

    # 2. none 模式广播绝不调用 get_renderer()
    def forbid_renderer():
        raise AssertionError("none mode must not initialize renderer")

    monkeypatch.setattr(r.tasks, "get_renderer", forbid_renderer)
    delivery = r.availability.resolve_delivery(r.refs.qq, [r.qq])
    assert delivery is not None
    assert await r.tasks.broadcast_steam_info(
        r.refs.qq,
        [_tracked()],
        [_tracked(game="Elden Ring")],
        bot=delivery[0],
        target=delivery[1],
    )
    monkeypatch.setattr(r.tasks, "get_renderer", lambda: r.renderer)

    # 3. 入库播报：第一个群抛非 ActionFailed 异常（如 NetworkError/RuntimeError），第二个群仍正常投递
    r.owned_store.merge_baseline("steam-1", ["367520"])
    r.client.get_owned_games = AsyncMock(
        return_value=[OwnedGame("367520", "HK"), OwnedGame("1245620", "ELDEN RING")]
    )
    delivered_groups: list[int] = []

    async def flaky_send(api: str, **kwargs):
        group_id = kwargs["group_id"]
        if group_id == 1001:
            raise RuntimeError("socket closed")
        delivered_groups.append(group_id)
        return {"message_id": 2}

    r.qq_send.side_effect = flaky_send
    await r.tasks.run_owned_games_cycle()
    assert delivered_groups == [1002]


async def test_all_broadcast_filters_ignored_games_and_collapses_non_gaming(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType
    from nonebot_plugin_uniref import UserRef

    r = task_rig
    r.config.steam_broadcast_type = "all"
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.qq, r.refs.user2, "steam-2")
    r.store.bind(r.refs.qq, UserRef("QQClient", "44"), "steam-3")
    r.store.add_ignored_game(r.refs.qq, "Wallpaper Engine")

    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [
                SimpleNamespace(
                    id="1001",
                    type=SceneType.GROUP,
                    name="测试群",
                    avatar=None,
                    parent=None,
                )
            ]
        ),
    )
    await r.availability.initialize(r.qq)
    delivery = r.availability.resolve_delivery(r.refs.qq, [r.qq])
    assert delivery is not None

    old = [
        _tracked("steam-1", game=None),
        _tracked("steam-2", game="Wallpaper Engine", game_id="431960"),
        _tracked("steam-3", game=None),
    ]
    new = [
        _tracked("steam-1", game="Hades II", game_id="1145350"),
        _tracked("steam-2", game="Wallpaper Engine", game_id="431960"),
        _tracked("steam-3", game=None),
    ]

    assert await r.tasks.broadcast_steam_info(
        r.refs.qq, old, new, bot=delivery[0], target=delivery[1]
    )
    r.renderer.render_friends_status.assert_awaited_once()
    assert (
        r.renderer.render_friends_status.await_args.kwargs["collapse_non_gaming"]
        is True
    )
    rendered_friends = r.renderer.render_friends_status.await_args.args[2]
    # steam-2 的 Wallpaper Engine 被过滤后不进入「游戏中」，且仅对实际在玩的 steam-1 拉取头像
    assert [(f.steam_id, f.game_name) for f in rendered_friends] == [
        ("steam-1", "Hades II"),
        ("steam-2", None),
        ("steam-3", None),
    ]
    assert [
        call.args[0].steam_id for call in r.client.fetch_avatar.await_args_list
    ] == ["steam-1"]


async def test_polling_guards_concurrent_unbind_toggle_and_owned_save_rollback(
    task_rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nonebot_plugin_uninfo import SceneType

    from nonebot_plugin_steam_info_next.models import OwnedGame

    r = task_rig
    r.config.steam_broadcast_type = "part"
    r.store.bind(r.refs.qq, r.refs.user, "steam-1")
    r.store.bind(r.refs.qq, r.refs.user2, "steam-2")
    monkeypatch.setattr(
        r.availability_mod,
        "get_interface",
        lambda _bot: _fake_interface(
            [SimpleNamespace(id="1001", type=SceneType.GROUP)]
        ),
    )
    await r.availability.initialize(r.qq)

    # 1. 建立游玩基线后，在 get_player_summaries 进行期间解绑 steam-2：不再播报且从场景基线移除
    r.client.get_player_summaries.return_value = [
        _summary("steam-1", game=None),
        _summary("steam-2", game=None),
    ]
    await r.tasks.run_cycle()
    assert len(r.tasks.baselines[r.refs.qq].players) == 2

    async def summaries_with_concurrent_unbind(_ids: list[str]):
        r.store.unbind(r.refs.qq, r.refs.user2)
        return [
            _summary("steam-1", game=None),
            _summary("steam-2", game="Elden Ring", game_id="1245620"),
        ]

    r.client.get_player_summaries = AsyncMock(
        side_effect=summaries_with_concurrent_unbind
    )
    await r.tasks.run_cycle()
    r.qq_send.assert_not_awaited()
    assert [p.summary.steam_id for p in r.tasks.baselines[r.refs.qq].players] == [
        "steam-1"
    ]

    # 2. 渲染播报卡片期间场景关闭 play 开关：取消投递过期消息
    async def render_and_disable_play(_items):
        r.store.set_enabled(r.refs.qq, "play", False)
        return b"\x89PNGpart"

    r.renderer.render_play_changes = AsyncMock(side_effect=render_and_disable_play)
    r.client.get_player_summaries = AsyncMock(
        return_value=[_summary("steam-1", game="Hades II", game_id="1145350")]
    )
    await r.tasks.run_cycle()
    r.qq_send.assert_not_awaited()

    # 3. 入库轮询：save() 失败时内存完整回滚，下一轮恢复后仍能正常播报新游戏
    r.owned_store.merge_baseline("steam-1", ["367520"])
    r.owned_store.save()
    r.client.get_owned_games = AsyncMock(
        return_value=[OwnedGame("367520", "HK"), OwnedGame("1245620", "Elden Ring")]
    )
    orig_save = r.owned_store.save
    monkeypatch.setattr(
        r.owned_store,
        "save",
        lambda: (_ for _ in ()).throw(OSError("disk full")),
    )
    await r.tasks.run_owned_games_cycle()
    r.qq_send.assert_not_awaited()
    assert r.owned_store.get_known_ids("steam-1") == {"367520"}

    # 恢复落盘后，若渲染入库卡片期间关闭 library 开关，则取消发送
    monkeypatch.setattr(r.owned_store, "save", orig_save)

    async def render_and_disable_library(_items):
        r.store.set_enabled(r.refs.qq, "library", False)
        return b"\x89PNGowned"

    r.renderer.render_owned_games = AsyncMock(side_effect=render_and_disable_library)
    await r.tasks.run_owned_games_cycle()
    r.qq_send.assert_not_awaited()
    assert r.owned_store.get_known_ids("steam-1") == {"367520", "1245620"}

    # 4. 入库轮询拉取期间最后一个场景解绑了该账号：不复活孤立基线
    r.store.set_enabled(r.refs.qq, "library", True)
    r.store.bind(r.refs.qq, r.refs.user2, "steam-orphan")
    assert not r.owned_store.has_baseline("steam-orphan")

    async def owned_with_unbind(sid: str):
        if sid == "steam-orphan":
            r.store.unbind(r.refs.qq, r.refs.user2)
            return [OwnedGame("730", "CS2")]
        return [OwnedGame("367520", "HK"), OwnedGame("1245620", "Elden Ring")]

    r.client.get_owned_games = AsyncMock(side_effect=owned_with_unbind)
    await r.tasks.run_owned_games_cycle()
    assert not r.owned_store.has_baseline("steam-orphan")
