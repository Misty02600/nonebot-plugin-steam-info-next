from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _png_size(data: bytes) -> tuple[int, int]:
    assert data.startswith(PNG_MAGIC)
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


def _sample_icon_bytes() -> bytes:
    from nonebot_plugin_steam_info_next.infra.render import ICONS_DIR

    return (ICONS_DIR / "unknown_avatar.jpg").read_bytes()


def _sample_header_bytes() -> bytes:
    from nonebot_plugin_steam_info_next.infra.render import ICONS_DIR

    return (ICONS_DIR / "parent_status.png").read_bytes()


def _make_renderer():
    from nonebot_plugin_steam_info_next.infra.render import SteamCardRenderer

    return SteamCardRenderer()


async def test_render_friends_status_covers_all_sections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.models import FriendStatusItem

    renderer = _make_renderer()
    captured: list[dict[str, object]] = []
    orig_render = renderer._render_sync

    def spy_render(template_name: str, context: dict[str, object], **kwargs):
        captured.append(dict(context))
        return orig_render(template_name, context, **kwargs)

    monkeypatch.setattr(renderer, "_render_sync", spy_render)

    avatar = _sample_icon_bytes()
    friends = [
        FriendStatusItem(
            steam_id="1",
            avatar=avatar,
            name="超长昵称边界截断验证不裁切右侧徽章的测试玩家名称",
            status="HELLDIVERS™ 绝地潜兵2：银河民主终极版超长标题",
            personastate=4,
            avatar_frame=avatar,
            game_icon=avatar,
            game_name="HELLDIVERS™ 绝地潜兵2：银河民主终极版超长标题",
            rich_presence="在船舰上 · 准备跃迁前往超级地球外围防线执行联机任务",
        ),
        FriendStatusItem(
            steam_id="1b",
            avatar=avatar,
            name="NoIcon",
            status="Celeste",
            personastate=3,
            game_icon=None,
            game_name="Celeste",
            rich_presence="   ",
        ),
        FriendStatusItem(
            steam_id="3",
            avatar=avatar,
            name="Carol",
            status="离开",
            personastate=3,
        ),
        FriendStatusItem(
            steam_id="2",
            avatar=avatar,
            name="Bob",
            status="忙碌",
            personastate=2,
        ),
        FriendStatusItem(
            steam_id="2b",
            avatar=avatar,
            name="Snoozer",
            status="离开",
            personastate=4,
        ),
        FriendStatusItem(
            steam_id="4",
            avatar=avatar,
            name="Dave",
            status="上次在线 2 小时前",
            personastate=0,
        ),
    ]

    png = await renderer.render_friends_status(avatar, "测试 QQ 群", friends)
    w_rich, h_rich = _png_size(png)
    assert w_rich == 800
    assert len(png) > 1000

    sections = captured[-1]["sections"]
    assert isinstance(sections, list)
    assert [s["title"] for s in sections] == ["游戏中", "在线好友", "离线"]
    assert [s["kind"] for s in sections] == ["gaming", "online", "offline"]
    # 「游戏中」不显示人数计数；「在线好友」中活跃排前，离开（3）与打盹（4）排在末尾
    assert sections[0]["count_text"] is None
    assert sections[1]["count_text"] == "(3)"
    assert sections[2]["count_text"] == "(1)"
    assert [r["display_name"] for r in sections[1]["rows"]] == [
        "Bob",
        "Carol",
        "Snoozer",
    ]
    # 混排时仅含有效 rich_presence 的行启用三行扩展；游戏中离开/打盹均用绿色虚线，仅打盹（4）显示绿 zzz
    gaming_rows = sections[0]["rows"]
    assert [
        (
            r["display_name"],
            r["has_rich_presence"],
            r["rich_presence"],
            r["accent_bar_class"],
            r["accent_bar_dashed"],
            r["badge_src"],
            r["badge_away"],
        )
        for r in gaming_rows
    ] == [
        ("NoIcon", False, None, "accent-bar-gaming", True, None, False),
        (
            "超长昵称边界截断验证不裁切右侧徽章的测试玩家名称",
            True,
            "在船舰上 · 准备跃迁前往超级地球外围防线执行联机任务",
            "accent-bar-gaming",
            True,
            "asset://zzz_gaming.png",
            False,
        ),
    ]
    # 在线亮蓝实线、离开（3）暗蓝虚线无 zzz、打盹（4）暗蓝虚线 + 柔和 zzz、离线无竖线
    assert [
        (
            r["display_name"],
            r["accent_bar_class"],
            r["accent_bar_dashed"],
            r["badge_src"],
            r["badge_away"],
        )
        for r in sections[1]["rows"]
    ] == [
        ("Bob", "accent-bar-online", False, "asset://busy.png", False),
        ("Carol", "accent-bar-away", True, None, False),
        ("Snoozer", "accent-bar-away", True, "asset://zzz_online.png", True),
    ]
    assert [
        (
            r["display_name"],
            r["accent_bar_class"],
            r["accent_bar_dashed"],
            r["badge_src"],
        )
        for r in sections[2]["rows"]
    ] == [("Dave", None, False, None)]

    # 详细状态显示在第三行，不额外撑高游戏中的好友行。
    friends[0].rich_presence = None
    png_plain = await renderer.render_friends_status(avatar, "测试 QQ 群", friends)
    w_plain, h_plain = _png_size(png_plain)
    assert w_plain == 800
    assert h_rich == h_plain
    assert png != png_plain

    # collapse_non_gaming=True：仅展开「游戏中」，在线与离线折叠为单行计数底栏，画布显著更短
    png_collapsed = await renderer.render_friends_status(
        avatar, "测试 QQ 群", friends, collapse_non_gaming=True
    )
    w_col, h_col = _png_size(png_collapsed)
    assert w_col == 800
    assert h_col < h_plain
    col_sections = captured[-1]["sections"]
    assert isinstance(col_sections, list)
    assert [
        (s["title"], s["count_text"], s["collapsed"], len(s["rows"]))
        for s in col_sections
    ] == [
        ("游戏中", None, False, 2),
        ("在线好友", "(3)", True, 0),
        ("离线", "(1)", True, 0),
    ]

    # 无人游玩时仅渲染折叠底栏，不崩溃
    non_gaming = [f for f in friends if f.game_name is None]
    png_no_gaming = await renderer.render_friends_status(
        avatar, "测试 QQ 群", non_gaming, collapse_non_gaming=True
    )
    assert _png_size(png_no_gaming)[0] == 800
    assert [
        (s["title"], s["collapsed"], len(s["rows"]))
        for s in captured[-1]["sections"]  # type: ignore[index]
    ] == [("在线好友", True, 0), ("离线", True, 0)]

    # 空头像字节自动回退内置默认头像，不触发 takumi 解码异常
    png_empty_avatar = await renderer.render_friends_status(
        avatar,
        "测试 QQ 群",
        [
            FriendStatusItem(
                steam_id="9",
                avatar=b"",
                name="EmptyAvatar",
                status="离线",
                personastate=0,
                game_name="NonSteamMod",
            )
        ],
        collapse_non_gaming=True,
    )
    assert _png_size(png_empty_avatar)[0] == 800
    assert (
        captured[-1]["sections"][0]["rows"][0]["avatar_src"]  # type: ignore[index]
        == "asset://unknown_avatar.jpg"
    )


async def test_render_play_changes_supports_three_states_frames_and_fallback() -> None:
    from nonebot_plugin_steam_info_next.models import PlayChangeItem

    renderer = _make_renderer()
    avatar = _sample_icon_bytes()
    background = _sample_header_bytes()

    single_fallback = await renderer.render_play_changes(
        [
            PlayChangeItem(
                kind="start",
                avatar=avatar,
                friend_name="Alice",
                game_name="Hades II",
                status_label="正在玩",
                game_background=None,
            )
        ]
    )
    single_stop = await renderer.render_play_changes(
        [
            PlayChangeItem(
                kind="stop",
                avatar=avatar,
                friend_name="Alice",
                game_name="Hades II",
                status_label="已停止游玩 · 30 分钟",
                avatar_frame=avatar,
                game_background=background,
            )
        ]
    )
    stacked = await renderer.render_play_changes(
        [
            PlayChangeItem(
                kind="start",
                avatar=avatar,
                friend_name="Alice",
                game_name="Hades II",
                status_label="正在玩",
                avatar_frame=avatar,
                game_background=background,
            ),
            PlayChangeItem(
                kind="change",
                avatar=avatar,
                friend_name="Bob",
                game_name="Elden Ring",
                status_label="切换自 Hollow Knight",
                game_background=background,
            ),
            PlayChangeItem(
                kind="stop",
                avatar=avatar,
                friend_name="Carol",
                game_name="Balatro",
                status_label="已停止游玩 · 1 小时 20 分钟",
                avatar_frame=avatar,
                game_background=None,
            ),
        ]
    )
    assert _png_size(single_fallback)[0] == 880
    assert single_stop.startswith(PNG_MAGIC)
    assert _png_size(stacked)[0] == 880
    assert single_stop != single_fallback
    assert len(stacked) > len(single_fallback)


async def test_render_player_profile_official_steam_themes_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from nonebot_plugin_steam_info_next.infra import render as render_mod
    from nonebot_plugin_steam_info_next.infra.render import (
        SteamCardRenderer,
        _level_ring_color,
        _resolve_profile_theme,
    )
    from nonebot_plugin_steam_info_next.models import (
        AchievementItem,
        PlayerProfile,
        ProfileBadge,
        ProfileCountLink,
        ProfilePrimaryGroup,
        RecentGame,
    )

    # 官方主题色解析与未知主题回退 DefaultTheme，以及等级色环规则
    midnight = _resolve_profile_theme("MidnightTheme")
    default = _resolve_profile_theme("DefaultTheme")
    assert midnight["grad_bg"] == "rgba(10, 14, 32, 0.93)"
    assert midnight["bar_base"] == "rgba(26, 159, 255, 0.52)"
    assert default["bar_base"] == "rgba(26, 159, 255, 0.83)"
    assert _resolve_profile_theme("UnknownCustomTheme") == default
    assert (
        _resolve_profile_theme("SteamDeckTheme")["stats_bg"] == "rgba(10, 14, 24, 0.72)"
    )
    assert _level_ring_color(0) == "#9b9b9b"
    assert _level_ring_color(30) == "#fecc23"
    assert _level_ring_color(130) == "#fecc23"

    # 主字体为空且其余文件缺失时，仍能用内置字体渲染。
    (tmp_path / "Fonts").mkdir()
    (tmp_path / "Fonts" / "msyh.ttc").touch()
    monkeypatch.setattr(render_mod, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("WINDIR", str(tmp_path))
    renderer = SteamCardRenderer()
    captured: list[dict[str, object]] = []
    orig_render = renderer._render_sync

    def spy_render(template_name: str, context: dict[str, object], **kwargs):
        captured.append(dict(context))
        return orig_render(template_name, context, **kwargs)

    monkeypatch.setattr(renderer, "_render_sync", spy_render)

    img = _sample_icon_bytes()
    wide_profile = PlayerProfile(
        player_name="Misty",
        description="愿寂夜与暗影永存",
        avatar=img,
        avatar_frame=img,
        background=_sample_header_bytes(),
        theme_id="MidnightTheme",
        location="Chengdu, Sichuan, China",
        flag_image=img,
        level=30,
        favorite_badge=ProfileBadge(name="RABI-RIBI!", xp="500 点经验值", icon=img),
        status_kind="online",
        status_text="当前在线",
        awards_count="2",
        award_icons=[img, img],
        badges_count="48",
        badge_icons=[img, img, img, img],
        count_links=[
            ProfileCountLink("游戏", "164"),
            ProfileCountLink("库存", None),
            ProfileCountLink("截图", "4"),
        ],
        groups_count="1",
        primary_group=ProfilePrimaryGroup(
            name="Archi's SC Farm", member_count="5,420,257 名成员", avatar=img
        ),
        recent_2_week_play_time="36.5 小时（过去 2 周）",
        games=[
            RecentGame(
                game_name="Dead Cells",
                game_image=img,
                play_time="599",
                last_played="最后运行日期：12 月 10 日",
                achievements=[
                    AchievementItem(name=f"A{i}", image=img) for i in range(6)
                ],
                completed_achievements=121,
                total_achievements=121,
                rare_achievements_text="45 项为稀有",
                is_perfect=True,
            ),
            RecentGame(
                game_name="MONOMOON",
                game_image=img,
                play_time="7.1",
                last_played="最后运行日期：12 月 9 日",
                achievements=[
                    AchievementItem(name=f"B{i}", image=img) for i in range(4)
                ],
                completed_achievements=4,
                total_achievements=15,
            ),
            RecentGame(
                game_name="No Achievement Game",
                game_image=img,
                play_time="2.0",
                last_played="",
            ),
        ],
    )

    png_wide = await renderer.render_player_profile(wide_profile)
    w_wide, h_wide = _png_size(png_wide)
    assert w_wide == 2880
    assert h_wide >= 900
    assert len(png_wide) > 1000

    wide_ctx = captured[-1]
    assert wide_ctx["has_bg"] is True
    assert wide_ctx["background_src"] == "img://profile-bg"
    assert wide_ctx["avatar_frame_src"] == "img://profile-avatar-frame"
    assert wide_ctx["level"] == 30
    assert wide_ctx["level_ring_color"] == "#fecc23"
    assert wide_ctx["flag_src"] == "img://profile-flag"
    rendered_games = wide_ctx["games"]
    assert isinstance(rendered_games, list)
    assert len(rendered_games[0]["achievement_srcs"]) == 5
    assert rendered_games[0]["overflow_count"] == 116
    assert rendered_games[0]["percent"] == 100.0
    assert rendered_games[0]["is_perfect"] is True
    assert rendered_games[0]["rare_text"] == "45 项为稀有"
    assert len(rendered_games[1]["achievement_srcs"]) == 4
    assert rendered_games[1]["overflow_count"] == 0
    assert rendered_games[2]["has_achievements"] is False

    # 无个人主页背景时保持统一的 1920 宽屏布局并用默认点阵底图，且空头像安全回退占位图
    nobg_profile = PlayerProfile(
        player_name="Misty",
        description="",
        avatar=b"",
        avatar_frame=None,
        background=None,
        theme_id="DefaultTheme",
        status_kind="in-game",
        status_text="当前游戏中",
        status_game_name="Dead Cells",
        recent_2_week_play_time=None,
        games=[],
    )
    png_nobg = await renderer.render_player_profile(nobg_profile)
    w_nobg, h_nobg = _png_size(png_nobg)
    assert w_nobg == 2880
    assert h_nobg >= 500
    assert captured[-1]["has_bg"] is False
    assert captured[-1]["background_src"] == "asset://bg_dots.png"
    assert captured[-1]["avatar_src"] == "asset://unknown_avatar.jpg"
    assert captured[-1]["avatar_frame_src"] is None

    # 私密个人资料也能正常渲染
    private_profile = PlayerProfile(
        player_name="PrivateUser",
        description="",
        avatar=img,
        is_private=True,
    )
    png_private = await renderer.render_player_profile(private_profile)
    assert _png_size(png_private)[0] == 2880
    assert captured[-1]["is_private"] is True


async def test_render_owned_games_supports_single_multi_discount_and_fallback() -> None:
    from nonebot_plugin_steam_info_next.models import (
        OwnedGameEntry,
        OwnedGamesCardItem,
    )

    renderer = _make_renderer()
    avatar = _sample_icon_bytes()
    header = _sample_header_bytes()

    single = await renderer.render_owned_games(
        [
            OwnedGamesCardItem(
                avatar=avatar,
                friend_name="Alice",
                games=[
                    OwnedGameEntry(
                        app_id="2358720",
                        name="黑神话：悟空",
                        header=header,
                        final_price="¥ 268.00",
                    )
                ],
            )
        ]
    )
    stacked = await renderer.render_owned_games(
        [
            OwnedGamesCardItem(
                avatar=avatar,
                friend_name="Alice",
                games=[
                    OwnedGameEntry(
                        app_id="2358720",
                        name="黑神话：悟空",
                        header=header,
                        final_price="¥ 268.00",
                    )
                ],
            ),
            OwnedGamesCardItem(
                avatar=avatar,
                avatar_frame=avatar,
                friend_name="Bob",
                games=[
                    OwnedGameEntry(
                        app_id="1245620",
                        name="艾尔登法环",
                        header=header,
                        discount_percent=40,
                        initial_price="¥ 298.00",
                        final_price="¥ 178.80",
                    ),
                    OwnedGameEntry(
                        app_id="999",
                        name="Free Game",
                        header=None,
                        is_free=True,
                    ),
                ],
            ),
        ]
    )
    assert _png_size(single)[0] == 880
    assert _png_size(stacked)[0] == 880
    assert len(stacked) > len(single)


async def test_render_playtime_wall_supports_perfect_badge_frame_and_fallback() -> None:
    from nonebot_plugin_steam_info_next.infra.render import format_wall_playtime
    from nonebot_plugin_steam_info_next.models import (
        PlaytimeWallData,
        PlaytimeWallTile,
    )

    assert format_wall_playtime(50520) == "842h"
    assert format_wall_playtime(6000) == "100h"
    assert format_wall_playtime(5998) == "100h"
    assert format_wall_playtime(5994) == "99.9h"
    assert format_wall_playtime(1110) == "18.5h"
    assert format_wall_playtime(30) == "0.5h"
    assert format_wall_playtime(1) == "0.1h"
    assert format_wall_playtime(0) == "0.0h"

    renderer = _make_renderer()
    avatar = _sample_icon_bytes()
    cover = _sample_header_bytes()

    base_wall = PlaytimeWallData(
        player_name="流转K",
        avatar=avatar,
        avatar_frame=None,
        total_games=98,
        total_playtime_minutes=157524,
        grid_cols=24,
        grid_rows=16,
        tiles=[
            PlaytimeWallTile(
                "730", "CS2", 42000, 0, 0, 16, cover=cover, is_perfect=False
            ),
            PlaytimeWallTile(
                "1245620", "ER", 1110, 0, 16, 6, cover=cover, is_perfect=False
            ),
            PlaytimeWallTile(
                "367520", "HK", 30, 6, 16, 3, cover=None, is_perfect=False
            ),
            PlaytimeWallTile(
                "400", "Portal", 12, 9, 16, 2, cover=cover, is_perfect=False
            ),
        ],
    )
    perfect_wall = PlaytimeWallData(
        player_name="流转K",
        avatar=avatar,
        avatar_frame=avatar,
        total_games=98,
        total_playtime_minutes=157524,
        grid_cols=24,
        grid_rows=16,
        tiles=[
            PlaytimeWallTile(
                "730", "CS2", 42000, 0, 0, 16, cover=cover, is_perfect=True
            ),
            PlaytimeWallTile(
                "1245620", "ER", 1110, 0, 16, 6, cover=cover, is_perfect=False
            ),
            PlaytimeWallTile("367520", "HK", 30, 6, 16, 3, cover=None, is_perfect=True),
            PlaytimeWallTile(
                "400", "Portal", 12, 9, 16, 2, cover=cover, is_perfect=True
            ),
        ],
    )

    png_base = await renderer.render_playtime_wall(base_wall)
    png_perfect = await renderer.render_playtime_wall(perfect_wall)
    assert _png_size(png_base)[0] == 922
    assert _png_size(png_perfect)[0] == 922
    assert len(png_perfect) > 1000
    assert png_perfect != png_base


async def test_render_store_game_with_and_without_itad_and_svg_chart() -> None:
    from nonebot_plugin_steam_info_next.infra.render import build_price_chart_svg
    from nonebot_plugin_steam_info_next.models import (
        PriceHistoryPoint,
        StoreGameCardData,
        StoreGameDetail,
        StoreGameOwnerItem,
        StorePriceHistory,
    )

    now_ts = 1796900000
    # 空历史或单点无变动不渲染曲线
    assert build_price_chart_svg(StorePriceHistory(), now=now_ts) is None
    assert (
        build_price_chart_svg(
            StorePriceHistory(points=(PriceHistoryPoint(now_ts - 86400 * 30, 58.0),)),
            current_price=58.0,
            now=now_ts,
        )
        is None
    )

    history = StorePriceHistory(
        lowest_price=29.0,
        lowest_timestamp=now_ts - 86400 * 90,
        regular_price=58.0,
        points=(
            PriceHistoryPoint(now_ts - 86400 * 300, 58.0),
            PriceHistoryPoint(now_ts - 86400 * 180, 29.0),
            PriceHistoryPoint(now_ts - 86400 * 160, 58.0),
            PriceHistoryPoint(now_ts - 86400 * 10, 29.0),
        ),
    )
    built = build_price_chart_svg(
        history, current_price=29.0, regular_price=58.0, now=now_ts
    )
    assert built is not None
    svg_bytes, x_labels, legend = built
    assert svg_bytes.startswith(b"<svg ")
    assert len(x_labels) == 5
    assert x_labels[-1] == "现在"
    assert "原价 ¥58" in legend
    assert "史低 ¥29" in legend

    # ITAD overview 缺失（lowest_price=None）仅保留近 1 年历史点时，图例标「近1年低」而非「史低」
    history_no_overview = StorePriceHistory(
        lowest_price=None,
        lowest_timestamp=None,
        regular_price=58.0,
        points=history.points,
    )
    built_1y = build_price_chart_svg(
        history_no_overview, current_price=29.0, regular_price=58.0, now=now_ts
    )
    assert built_1y is not None
    assert "近1年低 ¥29" in built_1y[2]
    assert "史低" not in built_1y[2]

    renderer = _make_renderer()
    avatar = _sample_icon_bytes()
    header = _sample_header_bytes()

    with_itad = StoreGameCardData(
        detail=StoreGameDetail(
            app_id="367520",
            name="Hollow Knight",
            developer="Team Cherry",
            release_date="2017 年 2 月 24 日",
            discount_percent=50,
            initial_price="¥58.00",
            final_price="¥29.00",
            initial_price_cents=5800,
            final_price_cents=2900,
            discount_end_timestamp=now_ts + 86400 * 4,
            supports_schinese=True,
            features=("单人", "手柄支持"),
            genres=("动作", "冒险", "独立"),
            short_description="经典手绘 2D 动作冒险。",
            current_players=11020,
            review_percent=96,
            review_count=512364,
            review_label="好评如潮",
            schinese_review_percent=95,
            schinese_review_count=115326,
            price_history=history,
        ),
        header=header,
        owners=[
            StoreGameOwnerItem(name="Misty", avatar=avatar, avatar_frame=avatar),
            StoreGameOwnerItem(name="Alice", avatar=avatar),
        ],
        total_owners=15,
    )
    no_itad = StoreGameCardData(
        detail=StoreGameDetail(
            app_id="367520",
            name="Hollow Knight",
            developer="Team Cherry",
            release_date="2017 年 2 月 24 日",
            is_free=True,
            supports_schinese=False,
            current_players=None,
            review_percent=96,
            review_count=512364,
            review_label="好评如潮",
            schinese_review_percent=None,
            schinese_review_count=None,
            price_history=None,
        ),
        header=None,
        owners=[],
        total_owners=0,
    )

    png_itad = await renderer.render_store_game(with_itad, now=now_ts)
    png_plain = await renderer.render_store_game(no_itad, now=now_ts)
    w_itad, h_itad = _png_size(png_itad)
    w_plain, h_plain = _png_size(png_plain)
    assert w_itad == 1080
    assert w_plain == 1080
    assert h_itad > h_plain
    assert b'width="466"' in svg_bytes


async def test_render_store_game_hides_discount_on_free_and_uses_ceil_days(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.models import (
        StoreGameCardData,
        StoreGameDetail,
    )

    renderer = _make_renderer()
    captured: list[dict[str, object]] = []
    orig_render = renderer._render_sync

    def spy_render(template_name: str, context: dict[str, object], **kwargs):
        captured.append(dict(context))
        return orig_render(template_name, context, **kwargs)

    monkeypatch.setattr(renderer, "_render_sync", spy_render)
    now_ts = 1796900000

    # 1. 免费游戏即使带有打折升级包字段，也不应渲染折扣与原价
    free_with_dlc_sale = StoreGameCardData(
        detail=StoreGameDetail(
            app_id="730",
            name="CS2",
            is_free=True,
            discount_percent=50,
            initial_price="¥100.00",
            final_price="¥50.00",
            discount_end_timestamp=now_ts + 86400 * 2,
        )
    )
    await renderer.render_store_game(free_with_dlc_sale, now=now_ts)
    assert captured[-1]["price_text"] == "免费开玩"
    assert captured[-1]["discount_percent"] == 0
    assert captured[-1]["initial_price"] is None
    assert captured[-1]["discount_end"] is None

    # 2. 整 86400 秒特惠剩余显示「特惠剩余 1 天」而非 2 天
    exact_day = StoreGameCardData(
        detail=StoreGameDetail(
            app_id="367520",
            name="Hollow Knight",
            discount_percent=50,
            initial_price="¥58.00",
            final_price="¥29.00",
            discount_end_timestamp=now_ts + 86400,
        )
    )
    await renderer.render_store_game(exact_day, now=now_ts)
    assert captured[-1]["discount_end"] == "特惠剩余 1 天"

    # 3. supports_schinese=None（未知语言支持）时隐藏简中标签并正常出图
    unknown_lang = StoreGameCardData(
        detail=StoreGameDetail(
            app_id="777777",
            name="Browse Only",
            supports_schinese=None,
        )
    )
    png_unknown = await renderer.render_store_game(unknown_lang, now=now_ts)
    assert captured[-1]["cn_label"] is None
    assert _png_size(png_unknown)[0] == 1080


async def test_render_store_game_uses_latest_lowest_date_and_new_low_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from datetime import UTC, datetime

    from nonebot_plugin_steam_info_next.models import (
        PriceHistoryPoint,
        StoreGameCardData,
        StoreGameDetail,
        StorePriceHistory,
    )

    renderer = _make_renderer()
    captured: list[dict[str, object]] = []
    orig_render = renderer._render_sync

    def spy_render(template_name: str, context: dict[str, object], **kwargs):
        captured.append(dict(context))
        return orig_render(template_name, context, **kwargs)

    monkeypatch.setattr(renderer, "_render_sync", spy_render)

    june_ts = int(datetime(2026, 6, 26, 12, 0, tzinfo=UTC).timestamp())
    nov_ts = int(datetime(2026, 11, 20, 12, 0, tzinfo=UTC).timestamp())
    dec_ts = int(datetime(2026, 12, 12, 12, 0, tzinfo=UTC).timestamp())

    # 1. 当前平史低：保留 ITAD 接口返回的首次史低月份
    matching_low = StoreGameCardData(
        detail=StoreGameDetail(
            app_id="1030300",
            name="Hollow Knight: Silksong",
            discount_percent=25,
            initial_price="¥76.00",
            final_price="¥57.00",
            initial_price_cents=7600,
            final_price_cents=5700,
            price_history=StorePriceHistory(
                lowest_price=57.0,
                lowest_timestamp=june_ts,
                regular_price=76.0,
                points=(
                    PriceHistoryPoint(june_ts, 57.0),
                    PriceHistoryPoint(nov_ts, 76.0),
                ),
            ),
        )
    )
    await renderer.render_store_game(matching_low, now=dec_ts)
    metrics = captured[-1]["metrics"]
    assert isinstance(metrics, list)
    assert metrics[2]["value"] == "¥57.00"
    assert metrics[2]["label"] == "国区史低 · 2026-06"

    # 2. 当前新史低：当前价低于 ITAD 旧史低，指标卡与图例同步更新为新史低价与当前月份
    new_low = StoreGameCardData(
        detail=StoreGameDetail(
            app_id="1030300",
            name="Hollow Knight: Silksong",
            discount_percent=40,
            initial_price="¥76.00",
            final_price="¥45.60",
            initial_price_cents=7600,
            final_price_cents=4560,
            price_history=StorePriceHistory(
                lowest_price=57.0,
                lowest_timestamp=june_ts,
                regular_price=76.0,
                points=(
                    PriceHistoryPoint(june_ts, 57.0),
                    PriceHistoryPoint(nov_ts, 76.0),
                ),
            ),
        )
    )
    await renderer.render_store_game(new_low, now=dec_ts)
    metrics_new = captured[-1]["metrics"]
    assert isinstance(metrics_new, list)
    assert metrics_new[2]["value"] == "¥45.60"
    assert metrics_new[2]["label"] == "国区史低 · 2026-12"
    assert "史低 ¥45.6" in str(captured[-1]["chart_legend"])


def test_linux_fontconfig_registers_distinct_fonts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra import render as render_mod

    # 同一个字体文件可能同时匹配中文的不同字重和韩文。
    matches = {
        "sans-serif:lang=zh-cn": "cjk.ttc",
        "sans-serif:lang=zh-cn:weight=bold": "cjk.ttc",
        "sans-serif:lang=ko": "cjk.ttc",
        "emoji": "emoji.ttf",
        ":charset=1d509": "math.ttf",
        ":charset=273f": "symbols.ttf",
        "sans-serif:charset=1d00": "latin.ttf",
    }
    for name in set(matches.values()):
        (tmp_path / name).write_bytes(name.encode())

    def fc_match(args: list[str], **kwargs):
        """模拟 fontconfig 输出，用文件内容标识实际注册的字体。"""
        return SimpleNamespace(stdout=f"{tmp_path / matches[args[-1]]}\n")

    monkeypatch.setattr(render_mod, "sys", SimpleNamespace(platform="linux"))
    monkeypatch.setattr(render_mod.shutil, "which", lambda _: "/usr/bin/fc-match")
    monkeypatch.setattr(render_mod.subprocess, "run", fc_match)
    with patch.object(render_mod, "Renderer") as renderer:
        _make_renderer()

    fonts = renderer.call_args.kwargs["fonts"]
    assert [(font.data, font.generic_family) for font in fonts] == [
        (b"cjk.ttc", "sans-serif"),
        (b"emoji.ttf", "emoji"),
        (b"math.ttf", "sans-serif"),
        (b"symbols.ttf", "sans-serif"),
        (b"latin.ttf", "sans-serif"),
    ]
    assert fonts[2].name == fonts[3].name
    assert len({font.name for font in fonts}) == 4


async def test_system_fonts_render_distinct_glyphs() -> None:
    from nonebot_plugin_steam_info_next.infra import render as render_mod
    from nonebot_plugin_steam_info_next.models import (
        FriendStatusItem,
        StoreGameCardData,
        StoreGameDetail,
    )

    with patch.object(render_mod, "Renderer", wraps=render_mod.Renderer) as factory:
        renderer = _make_renderer()
    families = {font.name for font in factory.call_args.kwargs["fonts"] or []}
    if not families:
        pytest.skip("系统未安装可用字体")

    if "AppFont" in families:
        png_a = await renderer.render_store_game(
            StoreGameCardData(detail=StoreGameDetail(app_id="1", name="黑神话悟空测试"))
        )
        png_b = await renderer.render_store_game(
            StoreGameCardData(detail=StoreGameDetail(app_id="1", name="天地玄黄宇宙洪"))
        )
        assert png_a != png_b

    avatar = _sample_icon_bytes()

    async def render_name(name: str) -> bytes:
        """只改变昵称，比较等长文本是否渲染成相同的缺字方框。"""
        return await renderer.render_friends_status(
            avatar, "测试", [FriendStatusItem("1", avatar, name, "在线", 1)]
        )

    samples = {
        "AppFallbackSymbol": ("𝔉𝔩𝔬𝔯", "𝔄𝔅𝔇𝔈"),
        "AppFallbackCJK": ("한국어테스트", "가나다라마바"),
        "AppFallbackEmoji": ("🌧️ 33m", "🔥 33m"),
        "AppFallbackExt": ("ᴀʟɪᴄᴇ", "ғʟᴏʀᴇ"),
    }
    for family, (name_a, name_b) in samples.items():
        if family in families:
            assert await render_name(name_a) != await render_name(name_b), family
