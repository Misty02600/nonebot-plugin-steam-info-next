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


def test_stop_confirm_count_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    from nonebot_plugin_steam_info_next.bot import runtime
    from nonebot_plugin_steam_info_next.config import Config
    from nonebot_plugin_steam_info_next.services import SteamInfoState

    assert Config().steam_request_interval == 60
    with pytest.raises(ValueError, match="stop_confirm_count"):
        SteamInfoState(stop_confirm_count=0)

    # 高频轮询（<=120 秒）自动启用 2 轮防抖；低频轮询（>120 秒）自动切为 1 轮确认
    try:
        for interval, expected in ((30, 2), (60, 2), (120, 2), (121, 1), (300, 1)):
            runtime.get_steam_state.cache_clear()
            monkeypatch.setattr(
                runtime,
                "get_config",
                lambda i=interval: Config(steam_request_interval=i),
            )
            assert runtime.get_steam_state()._stop_confirm_count == expected
    finally:
        runtime.get_steam_state.cache_clear()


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


async def test_build_play_change_items_covers_three_states_dedups_backgrounds_and_falls_back() -> (
    None
):
    from nonebot_plugin_steam_info_next.models import PlayChange, TrackedPlayer
    from nonebot_plugin_steam_info_next.services import build_play_change_items

    async def fake_background(app_id: str) -> bytes | None:
        return b"bg-elden" if app_id == "1245620" else None

    async def fake_frame(steam_id: str) -> bytes | None:
        return b"frame-1" if steam_id == "1" else None

    fake_client = SimpleNamespace(
        fetch_avatar=AsyncMock(return_value=b"avatar"),
        fetch_avatar_frame=AsyncMock(side_effect=fake_frame),
        fetch_game_background=AsyncMock(side_effect=fake_background),
    )

    assert await build_play_change_items([], fake_client) == []  # type: ignore[arg-type]
    fake_client.fetch_avatar.assert_not_awaited()
    fake_client.fetch_avatar_frame.assert_not_awaited()
    fake_client.fetch_game_background.assert_not_awaited()

    changes = [
        # start：拉取当前游戏 1245620 背景图与头像框
        PlayChange(
            kind="start",
            previous=TrackedPlayer(summary=_summary("1", "Alice", game=None)),
            current=TrackedPlayer(
                summary=_summary("1", "Alice", game="Elden Ring", game_id="1245620"),
                game_start_time=2000,
            ),
        ),
        # change：同轮同样切换到 1245620，应复用去重后的单次背景拉取
        PlayChange(
            kind="change",
            previous=TrackedPlayer(
                summary=_summary("2", "Bob", game="Hollow Knight", game_id="367520"),
                game_start_time=1000,
            ),
            current=TrackedPlayer(
                summary=_summary("2", "Bob", game="Elden Ring", game_id="1245620"),
                game_start_time=2000,
            ),
        ),
        # stop：拉取旧游戏 2379780 背景图（模拟拉取失败降级 None），时长优先按 game_end_time 结算
        PlayChange(
            kind="stop",
            previous=TrackedPlayer(
                summary=_summary("3", "Carol", game="Balatro", game_id="2379780"),
                game_start_time=1000,
            ),
            current=TrackedPlayer(
                summary=_summary("3", "Carol", game=None),
                game_end_time=4600,
            ),
        ),
        # stop 且无 game_id / 无 game_start_time：不发背景请求并优雅降级文案
        PlayChange(
            kind="stop",
            previous=TrackedPlayer(
                summary=_summary("4", "Dave", game="Custom App", game_id=None),
                game_start_time=None,
            ),
            current=TrackedPlayer(summary=_summary("4", "Dave", game=None)),
        ),
    ]

    items = await build_play_change_items(
        changes,
        fake_client,  # type: ignore[arg-type]
        now=5000,
    )
    assert [item.kind for item in items] == ["start", "change", "stop", "stop"]
    assert [
        (item.friend_name, item.game_name, item.status_label) for item in items
    ] == [
        ("Alice", "Elden Ring", "正在玩"),
        ("Bob", "Elden Ring", "切换自 Hollow Knight"),
        ("Carol", "Balatro", "已停止游玩 · 1 小时 0 分钟"),
        ("Dave", "Custom App", "已停止游玩"),
    ]
    assert [item.avatar_frame for item in items] == [b"frame-1", None, None, None]
    assert [item.game_background for item in items] == [
        b"bg-elden",
        b"bg-elden",
        None,
        None,
    ]
    # 1245620 仅拉取 1 次，2379780 拉取 1 次，None 不发起请求
    assert [
        call.args[0] for call in fake_client.fetch_game_background.await_args_list
    ] == [
        "1245620",
        "2379780",
    ]


async def test_owned_games_diff_format_and_card_builder() -> None:
    from nonebot_plugin_steam_info_next.models import OwnedGame, StoreAppInfo
    from nonebot_plugin_steam_info_next.services import (
        build_owned_games_card_items,
        diff_new_owned_games,
        format_owned_games_broadcast,
    )

    current = [
        OwnedGame("2379780", "Balatro"),
        OwnedGame("1245620", "ELDEN RING"),
        OwnedGame("1245620", "ELDEN RING"),
        OwnedGame("367520", "Hollow Knight"),
    ]
    diff = diff_new_owned_games({"367520"}, current)
    assert [g.app_id for g in diff] == ["1245620", "2379780"]

    store_info = {
        "1245620": StoreAppInfo(
            app_id="1245620",
            app_type="game",
            name="艾尔登法环",
            discount_percent=40,
            initial_price="¥ 298.00",
            final_price="¥ 178.80",
        ),
        "2379780": StoreAppInfo(
            app_id="2379780",
            app_type="game",
            name="小丑牌",
            final_price="¥ 54.00",
        ),
    }

    # 文案：单款用“现在拥有了《...》”，多款全量展示不截断
    assert (
        format_owned_games_broadcast([("Alice", [diff[0]])], store_info)
        == "Alice 现在拥有了《艾尔登法环》"
    )
    many = [OwnedGame(str(i), f"Game {i}") for i in range(1, 8)]
    text_multi = format_owned_games_broadcast([("Bob", many)], {})
    assert text_multi == (
        "Bob 新拥有了 7 款游戏：\n"
        "- Game 1\n"
        "- Game 2\n"
        "- Game 3\n"
        "- Game 4\n"
        "- Game 5\n"
        "- Game 6\n"
        "- Game 7"
    )

    # 卡片组装：header.jpg 去重拉取，全量展示不截断
    fake_client = SimpleNamespace(
        fetch_avatar=AsyncMock(return_value=b"avatar"),
        fetch_avatar_frame=AsyncMock(return_value=b"frame"),
        fetch_game_header=AsyncMock(return_value=b"hdr"),
    )
    items = await build_owned_games_card_items(
        [
            (_summary("1", "Alice"), [OwnedGame("1245620", "ELDEN RING")]),
            (_summary("2", "Bob"), [OwnedGame("1245620", "ELDEN RING"), *many]),
        ],
        fake_client,  # type: ignore[arg-type]
        store_info,
    )
    assert len(items) == 2
    assert len(items[0].games) == 1
    assert items[0].games[0].name == "艾尔登法环"
    assert items[0].games[0].discount_percent == 40
    assert len(items[1].games) == 8
    assert [call.args[0] for call in fake_client.fetch_game_header.await_args_list] == [
        "1245620",
        "1",
        "2",
        "3",
        "4",
        "5",
        "6",
        "7",
    ]


def test_plan_playtime_wall_layout_invariants_across_distributions() -> None:
    from nonebot_plugin_steam_info_next.models import OwnedGame
    from nonebot_plugin_steam_info_next.services import (
        WALL_GRID_COLS,
        plan_playtime_wall_layout,
    )

    # 空列表或全部 0 时长直接返回空排版
    assert plan_playtime_wall_layout([]) == ([], 0)
    assert plan_playtime_wall_layout([OwnedGame("1", "Zero", 0)]) == ([], 0)

    # 去重、过滤 0 时长、按时长降序截断
    mixed = [
        OwnedGame("10", "Unplayed", 0),
        OwnedGame("20", "Low", 120),
        OwnedGame("30", "High", 5000),
        OwnedGame("30", "HighDup", 3000),
        OwnedGame("40", "Mid", 900),
    ]
    layout, rows = plan_playtime_wall_layout(mixed, max_games=2)
    assert [g.app_id for g, _, _, _ in layout] == ["30", "40"]
    assert rows == WALL_GRID_COLS // 2

    # 多档库体量下验证：不越界、零重叠、跨度非递增、严格 k x k 网格
    distributions = [
        [6000],
        [6000, 1200],
        [500, 400, 350],
        [5000, 400, 350],
        [3000, 1500, 900, 600, 300, 120],
        [int(18000 / (i**1.2)) for i in range(1, 16)],
        [int(40000 / (i**1.25)) for i in range(1, 95)],
        [180000, *[int(1500 / (i**0.9)) for i in range(1, 60)]],
        [1200] * 50,
    ]
    for pts in distributions:
        games = [
            OwnedGame(str(idx + 1), f"G{idx + 1}", pt) for idx, pt in enumerate(pts)
        ]
        placed, grid_rows = plan_playtime_wall_layout(games)
        assert len(placed) == min(len(pts), 80)
        assert grid_rows > 0

        occupied: set[tuple[int, int]] = set()
        prev_span = WALL_GRID_COLS
        for _, row, col, span in placed:
            assert 1 <= span <= prev_span
            prev_span = span
            assert 0 <= col
            assert col + span <= WALL_GRID_COLS
            assert 0 <= row
            assert row + span <= grid_rows
            for rr in range(row, row + span):
                for cc in range(col, col + span):
                    assert (rr, cc) not in occupied
                    occupied.add((rr, cc))


async def test_build_playtime_wall_counts_full_library_and_skips_unplayed() -> None:
    from nonebot_plugin_steam_info_next.models import OwnedGame
    from nonebot_plugin_steam_info_next.services import build_playtime_wall

    fake_client = SimpleNamespace(
        fetch_avatar=AsyncMock(return_value=b"avatar"),
        fetch_avatar_frame=AsyncMock(return_value=b"frame"),
        get_perfect_game_ids=AsyncMock(return_value={"730"}),
        fetch_game_portrait=AsyncMock(
            side_effect=lambda app_id: b"cover" if app_id == "730" else None
        ),
    )

    # 全 0 时长不发任何素材/成就请求
    assert (
        await build_playtime_wall(
            _summary("1", "Alice"),
            [OwnedGame("1", "Unplayed", 0)],
            fake_client,  # type: ignore[arg-type]
        )
        is None
    )
    fake_client.fetch_avatar.assert_not_awaited()
    fake_client.get_perfect_game_ids.assert_not_awaited()
    fake_client.fetch_game_portrait.assert_not_awaited()

    # 总游戏数与总时长按全量统计，拼图按 max_games 截断
    owned = [
        OwnedGame("730", "CS2", 6000),
        OwnedGame("1245620", "ELDEN RING", 2400),
        OwnedGame("367520", "Hollow Knight", 600),
        OwnedGame("999", "Backlog", 0),
    ]
    wall = await build_playtime_wall(
        _summary("1", "Alice"),
        owned,
        fake_client,  # type: ignore[arg-type]
        max_games=2,
    )
    assert wall is not None
    assert wall.player_name == "Alice"
    assert wall.avatar == b"avatar"
    assert wall.avatar_frame == b"frame"
    assert wall.total_games == 4
    assert wall.total_playtime_minutes == 9000
    assert [(t.app_id, t.is_perfect, t.cover is not None) for t in wall.tiles] == [
        ("730", True, True),
        ("1245620", False, False),
    ]
    fake_client.get_perfect_game_ids.assert_awaited_once_with("1", ["730", "1245620"])


async def test_store_url_extraction_itad_config_and_card_owners_cap(
    tmp_path,
) -> None:
    from nonebot_plugin_steam_info_next.config import Config
    from nonebot_plugin_steam_info_next.infra.storage import OwnedGamesStore
    from nonebot_plugin_steam_info_next.models import StoreGameDetail
    from nonebot_plugin_steam_info_next.services import (
        MAX_STORE_OWNERS_DISPLAY,
        SteamInfoState,
        build_store_game_card,
    )
    from nonebot_plugin_steam_info_next.utils import extract_store_app_id

    assert Config().steam_itad_api_key is None
    assert Config(steam_itad_api_key="   ").steam_itad_api_key is None
    assert Config(steam_itad_api_key="  abc123  ").steam_itad_api_key == "abc123"

    assert (
        extract_store_app_id(
            "看看 https://store.steampowered.com/app/367520/Hollow_Knight/"
        )
        == "367520"
    )
    assert (
        extract_store_app_id(
            "store.steampowered.com/app/730 和 https://store.steampowered.com/app/1245620"
        )
        == "730"
    )
    assert extract_store_app_id("https://store.steampowered.com/app/0/") is None
    assert extract_store_app_id("hello world") is None

    owned_store = OwnedGamesStore(tmp_path / "owned.json")
    all_ids = [f"sid-{i:02d}" for i in range(15)]
    for sid in all_ids:
        owned_store.merge_baseline(sid, ["367520"])
    owned_store.merge_baseline("sid-other", ["730"])

    steam_state = SteamInfoState()
    steam_state.update([_summary("sid-00", "CachedAlice")], now=1000)

    detail = StoreGameDetail(app_id="367520", name="Hollow Knight")
    fake_client = SimpleNamespace(
        fetch_store_game_detail=AsyncMock(return_value=detail),
        fetch_game_header=AsyncMock(return_value=b"header-bytes"),
        get_player_summaries=AsyncMock(
            return_value=[_summary(sid, f"Player-{sid}") for sid in all_ids[1:12]]
        ),
        fetch_avatar=AsyncMock(return_value=b"av"),
        fetch_avatar_frame=AsyncMock(
            side_effect=lambda sid: b"fr" if sid == "sid-00" else None
        ),
    )

    card = await build_store_game_card(
        "367520",
        [*all_ids, "sid-other"],
        owned_store,
        steam_state,
        fake_client,  # type: ignore[arg-type]
    )
    assert card is not None
    assert card.total_owners == 15
    assert len(card.owners) == MAX_STORE_OWNERS_DISPLAY == 12
    assert card.owners[0].name == "CachedAlice"
    assert card.owners[0].avatar_frame == b"fr"
    assert card.owners[1].name == "Player-sid-01"
    assert card.owners[1].avatar_frame is None
    # sid-00 已在 SteamInfoState 缓存中，仅补查缺失的 11 人
    fake_client.get_player_summaries.assert_awaited_once_with(all_ids[1:12])

    # 详情返回 None 时直接短路
    fake_client.fetch_store_game_detail = AsyncMock(return_value=None)
    assert (
        await build_store_game_card(
            "999999",
            all_ids,
            owned_store,
            steam_state,
            fake_client,  # type: ignore[arg-type]
        )
        is None
    )


def test_config_env_parsing_and_numeric_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import nonebot

    from nonebot_plugin_steam_info_next.config import Config
    from nonebot_plugin_steam_info_next.utils import (
        extract_store_app_id,
        parse_steam_id,
    )

    # 前导零统一规范化，避免跨层 SteamID / AppID 失配
    assert parse_steam_id("076561198000000001") == "76561198000000001"
    assert (
        extract_store_app_id("https://store.steampowered.com/app/00730/CounterStrike/")
        == "730"
    )

    # 真实 NoneBot .env 解析路径：单字符串 Key、全数字 Key、留空 Key 与留空 Proxy
    from nonebot.config import Config as NoneBotConfig

    driver = nonebot.get_driver()
    monkeypatch.setattr(driver, "config", NoneBotConfig(_env_file=None))

    for raw_key, raw_proxy, expected_keys, expected_proxy in [
        ("SINGLEKEY123", "", ["SINGLEKEY123"], None),
        ("1234567890", "   ", ["1234567890"], None),
        ("", "", [], None),
        (
            '["k1", "  ", "k2"]',
            " http://127.0.0.1:7890 ",
            ["k1", "k2"],
            "http://127.0.0.1:7890",
        ),
    ]:
        monkeypatch.setenv("STEAM_API_KEY", raw_key)
        monkeypatch.setenv("STEAM_PROXY", raw_proxy)
        cfg = nonebot.get_plugin_config(Config)
        assert cfg.steam_api_key == expected_keys
        assert cfg.steam_proxy == expected_proxy

    # 数值下界校验
    assert Config(steam_request_interval=30).steam_request_interval == 30
    with pytest.raises(ValidationError):
        Config(steam_request_interval=29)


def test_steam_state_prune_and_ignore_whitespace() -> None:
    from nonebot_plugin_steam_info_next.services import (
        SteamInfoState,
        filter_ignored_games,
    )

    state = SteamInfoState(stop_confirm_count=2)
    state.update([_summary("1", "Alice", game="Elden Ring")], now=1000)
    # 正常第 1 次空状态被停玩防抖吸收，保留原在玩状态
    state.update([_summary("1", "Alice", game=None)], active_ids={"1"}, now=1060)
    assert state.get_players(["1"])[0].summary.game_name == "Elden Ring"

    # prune 同步清掉失活玩家的快照与防抖计数
    state.prune(set())
    assert state.get_players(["1"]) == []

    # 忽略名单折叠连续空白后大小写不敏感匹配
    state.update([_summary("1", "Alice", game="Counter-Strike   2")], now=2000)
    filtered = filter_ignored_games(state.get_players(["1"]), ["  counter-strike 2  "])
    assert filtered[0].summary.game_name is None
