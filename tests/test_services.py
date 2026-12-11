from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError


def _summary(
    steam_id: str = "76561198000000001",
    name: str = "Alice",
    *,
    state: int = 1,
    game: str | None = None,
    game_id: str | None = None,
    last_logoff: int | None = None,
):
    from nonebot_plugin_steam_info_next.models import PlayerSummary

    return PlayerSummary(
        steam_id=steam_id,
        persona_name=name,
        avatar_full="https://example.com/af.jpg",
        avatar_hash="abc123",
        persona_state=state,
        last_logoff=last_logoff,
        game_name=game,
        game_id=game_id,
    )


def test_steam_id_and_friend_code_conversion() -> None:
    from nonebot_plugin_steam_info_next.utils import (
        STEAM_ID_OFFSET,
        parse_steam_id,
        to_friend_code,
    )

    assert parse_steam_id("12345") == str(12345 + STEAM_ID_OFFSET)
    assert parse_steam_id(" 76561198000000001 ") == "76561198000000001"
    assert parse_steam_id("0") is None
    assert parse_steam_id(str(1 << 32)) is None
    assert parse_steam_id(str(STEAM_ID_OFFSET)) is None
    assert parse_steam_id("999999999999999999999") is None
    assert parse_steam_id("not-a-number") is None
    assert parse_steam_id("²") is None
    assert parse_steam_id("７６５６１１９８００００００００１") is None
    assert parse_steam_id("１２３４５") is None
    assert to_friend_code(str(12345 + STEAM_ID_OFFSET)) == "12345"


def test_steam_info_state_tracks_start_change_stop_and_retains_active() -> None:
    from nonebot_plugin_steam_info_next.services import (
        SteamInfoState,
        format_play_changes,
    )

    state = SteamInfoState(stop_confirm_count=1)
    p1_idle = _summary("1", "Alice", game=None)
    p2_playing = _summary("2", "Bob", game="Balatro")

    state.update([p1_idle, p2_playing], now=1000)
    before = state.get_players(["1", "2"])
    assert before[0].game_start_time is None
    assert before[1].game_start_time == 1000

    # 分批返回仅含 p1 时，active_ids 内的 p2 保留原有计时快照
    state.update(
        [_summary("1", "Alice", game="Elden Ring")],
        active_ids={"1", "2"},
        now=1300,
    )
    playing = state.get_players(["1", "2"])
    assert playing[0].game_start_time == 1300
    assert playing[1].game_start_time == 1000

    diff_start = state.compare(before, playing)
    assert [entry.kind for entry in diff_start] == ["start"]
    assert "Alice 开始玩 Elden Ring" in format_play_changes(diff_start, now=1300)

    # 持续游玩同一游戏时保持原有开始时间戳
    state.update([_summary("1", "Alice", game="Elden Ring")], now=1600)
    assert state.get_players(["1"])[0].game_start_time == 1300
    assert state.compare(playing, state.get_players(["1"])) == []

    # 切换游戏与停玩
    state.update([_summary("1", "Alice", game="Hollow Knight")], now=2200)
    switched = state.get_players(["1"])
    diff_change = state.compare(playing, switched)
    assert [entry.kind for entry in diff_change] == ["change"]
    assert "15 分钟 Elden Ring 后，开始玩 Hollow Knight" in format_play_changes(
        diff_change, now=2200
    )

    state.update([_summary("1", "Alice", game=None)], now=5800)
    stopped = state.get_players(["1"])
    assert stopped[0].game_start_time is None
    diff_stop = state.compare(switched, stopped)
    assert [entry.kind for entry in diff_stop] == ["stop"]
    assert "1 小时 0 分钟 Hollow Knight 后不玩了" in format_play_changes(
        diff_stop, now=5800
    )


def test_steam_info_state_stop_debounce_default_threshold() -> None:
    from nonebot_plugin_steam_info_next.services import (
        SteamInfoState,
        format_play_changes,
    )

    state = SteamInfoState()
    state.update([_summary("1", "Alice", game="Elden Ring")], now=1000)
    playing = state.get_players(["1"])

    # 默认阈值=2：首次未上报游戏时不触发停玩，并保留原开始时间
    state.update([_summary("1", "Alice", game=None)], now=1600)
    first_miss = state.get_players(["1"])
    assert first_miss[0].summary.game_name == "Elden Ring"
    assert first_miss[0].game_start_time == 1000
    assert state.compare(playing, first_miss) == []

    # 连续第 2 次缺失后正式确认停玩，且游玩时长按首次缺失时间（1600）结算而非 1660
    state.update([_summary("1", "Alice", game=None)], now=1660)
    stopped = state.get_players(["1"])
    assert stopped[0].summary.game_name is None
    assert stopped[0].game_start_time is None
    assert stopped[0].game_end_time == 1600
    diff_stop = state.compare(first_miss, stopped)
    assert [entry.kind for entry in diff_stop] == ["stop"]
    assert "玩了 10 分钟 Elden Ring 后不玩了" in format_play_changes(
        diff_stop, now=1660
    )


def test_steam_info_state_stop_debounce_recovery_and_switch() -> None:
    from nonebot_plugin_steam_info_next.services import SteamInfoState

    state = SteamInfoState()
    state.update(
        [_summary("1", "Alice", game="Elden Ring")], active_ids={"1"}, now=1000
    )
    playing = state.get_players(["1"])

    # 首次漏报不播报，随后恢复同款游戏延续原 game_start_time 且无误报
    state.update([_summary("1", "Alice", game=None)], active_ids={"1"}, now=1300)
    after_miss = state.get_players(["1"])
    assert state.compare(playing, after_miss) == []

    state.update(
        [_summary("1", "Alice", game="Elden Ring")], active_ids={"1"}, now=1600
    )
    recovered = state.get_players(["1"])
    assert recovered[0].summary.game_name == "Elden Ring"
    assert recovered[0].game_start_time == 1000
    assert state.compare(after_miss, recovered) == []

    # 恢复后缺失计数已清零，再次单次缺失仍不触发停玩
    state.update([_summary("1", "Alice", game=None)], active_ids={"1"}, now=1900)
    second_single_miss = state.get_players(["1"])
    assert second_single_miss[0].summary.game_name == "Elden Ring"
    assert state.compare(recovered, second_single_miss) == []

    # 缺失 1 轮后直接切新游戏，触发 change 并清零缺失计数
    state.update(
        [_summary("1", "Alice", game="Hollow Knight")], active_ids={"1"}, now=2200
    )
    switched = state.get_players(["1"])
    assert switched[0].summary.game_name == "Hollow Knight"
    assert switched[0].game_start_time == 2200
    diff_change = state.compare(second_single_miss, switched)
    assert [entry.kind for entry in diff_change] == ["change"]
    assert diff_change[0].previous.summary.game_name == "Elden Ring"
    assert diff_change[0].previous.game_start_time == 1000

    # 切游戏后缺失计数已清零，紧接着单次缺失不会误判停玩
    state.update([_summary("1", "Alice", game=None)], active_ids={"1"}, now=2500)
    assert state.get_players(["1"])[0].summary.game_name == "Hollow Knight"


def test_stop_confirm_count_validation() -> None:
    from nonebot_plugin_steam_info_next.config import Config
    from nonebot_plugin_steam_info_next.services import SteamInfoState

    assert Config().steam_request_interval == 60
    assert Config().steam_stop_confirm_count == 2
    assert Config(steam_stop_confirm_count=1).steam_stop_confirm_count == 1
    with pytest.raises(ValidationError):
        Config(steam_stop_confirm_count=0)
    with pytest.raises(ValueError, match="stop_confirm_count"):
        SteamInfoState(stop_confirm_count=0)


async def test_build_friend_status_items_fetches_assets_and_maps_status() -> None:
    from nonebot_plugin_steam_info_next.services import build_friend_status_items

    fake_client = SimpleNamespace(
        fetch_avatar=AsyncMock(return_value=b"avatar"),
        fetch_avatar_frame=AsyncMock(return_value=b"frame"),
        fetch_game_icon=AsyncMock(return_value=b"icon"),
    )
    players = [
        _summary("1", "Alice", state=1, game="Hades II", game_id="1145350"),
        _summary("2", "Bob", state=3, game=None),
        _summary("3", "Carol", state=0, last_logoff=None),
    ]

    items = await build_friend_status_items(
        players,
        fake_client,  # type: ignore[arg-type]
    )
    assert [item.status for item in items] == ["Hades II", "离开", "离线"]
    assert items[0].game_icon == b"icon"
    assert items[1].game_icon is None
    fake_client.fetch_game_icon.assert_awaited_once_with("1145350")


def test_default_ignored_games_config_validation() -> None:
    from nonebot_plugin_steam_info_next.config import Config

    assert Config().steam_default_ignored_games == [
        "Wallpaper Engine",
        "Lossless Scaling",
        "Soundpad",
        "Blender",
    ]
    assert Config(steam_default_ignored_games=[]).steam_default_ignored_games == []
    assert Config(
        steam_default_ignored_games=["  Wallpaper Engine ", "", "   ", "431960"]
    ).steam_default_ignored_games == ["Wallpaper Engine", "431960"]


def test_filter_ignored_games_by_name_appid_and_transitions() -> None:
    from nonebot_plugin_steam_info_next.models import TrackedPlayer
    from nonebot_plugin_steam_info_next.services import (
        SteamInfoState,
        filter_ignored_games,
        format_play_changes,
    )

    idle = TrackedPlayer(summary=_summary("1", "Alice", game=None), game_end_time=900)
    tool_by_name = TrackedPlayer(
        summary=_summary("1", "Alice", game="Wallpaper Engine", game_id="431960"),
        game_start_time=1000,
    )
    tool_by_appid = TrackedPlayer(
        summary=_summary("1", "Alice", game="Some Tool", game_id="993090"),
        game_start_time=1100,
        game_end_time=950,
    )
    normal_game = TrackedPlayer(
        summary=_summary("1", "Alice", game="Elden Ring", game_id="1245620"),
        game_start_time=1200,
    )

    ignored = [" wallpaper engine ", "993090"]

    # 未命中原样保留，命中按名称与 AppID 均清零游戏字段并保留 game_end_time
    filtered = filter_ignored_games([tool_by_name, tool_by_appid, normal_game], ignored)
    assert filtered[0].summary.game_name is None
    assert filtered[0].summary.game_id is None
    assert filtered[0].game_start_time is None
    assert filtered[1].summary.game_name is None
    assert filtered[1].summary.game_id is None
    assert filtered[1].game_end_time == 950
    assert filtered[2] is normal_game

    # 1. 空闲 <-> 黑名单工具：均不播报
    assert (
        SteamInfoState.compare(
            filter_ignored_games([idle], ignored),
            filter_ignored_games([tool_by_name], ignored),
        )
        == []
    )
    assert (
        SteamInfoState.compare(
            filter_ignored_games([tool_by_name], ignored),
            filter_ignored_games([idle], ignored),
        )
        == []
    )

    # 2. 正常游戏 -> 黑名单工具：按停玩正常游戏播报，不误报切换
    to_tool = SteamInfoState.compare(
        filter_ignored_games([normal_game], ignored),
        filter_ignored_games([tool_by_name], ignored),
    )
    assert [c.kind for c in to_tool] == ["stop"]
    stop_text = format_play_changes(to_tool, now=1800)
    assert "Elden Ring 后不玩了" in stop_text
    assert "Wallpaper Engine" not in stop_text

    # 3. 黑名单工具 -> 正常游戏：按开始玩正常游戏播报，不误报从工具切换
    from_tool = SteamInfoState.compare(
        filter_ignored_games([tool_by_appid], ignored),
        filter_ignored_games([normal_game], ignored),
    )
    assert [c.kind for c in from_tool] == ["start"]
    start_text = format_play_changes(from_tool, now=1800)
    assert start_text == "Alice 开始玩 Elden Ring 了"
