from __future__ import annotations

from pathlib import Path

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


async def test_render_friends_status_covers_all_sections() -> None:
    from nonebot_plugin_steam_info_next.models import FriendStatusItem

    renderer = _make_renderer()
    avatar = _sample_icon_bytes()
    friends = [
        FriendStatusItem(
            steam_id="1",
            avatar=avatar,
            name="Alice",
            status="Elden Ring",
            personastate=4,
            avatar_frame=avatar,
            game_icon=avatar,
            game_name="Elden Ring",
        ),
        FriendStatusItem(
            steam_id="2",
            avatar=avatar,
            name="Bob",
            status="在线",
            personastate=2,
        ),
        FriendStatusItem(
            steam_id="3",
            avatar=avatar,
            name="Carol",
            status="离开",
            personastate=3,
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
    assert _png_size(png)[0] == 800
    assert len(png) > 1000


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


async def test_render_player_profile_and_missing_font_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra import render as render_mod
    from nonebot_plugin_steam_info_next.infra.render import SteamCardRenderer
    from nonebot_plugin_steam_info_next.models import (
        AchievementItem,
        PlayerProfile,
        RecentGame,
    )

    # 系统无可用中文字体时降级到内置默认字体，不崩溃
    monkeypatch.setattr(render_mod, "_discover_system_font_files", lambda: [])
    renderer = SteamCardRenderer()
    img = _sample_icon_bytes()
    profile = PlayerProfile(
        player_name="Misty",
        description="Just playing games.",
        avatar=img,
        background=img,
        recent_2_week_play_time="24.5 小时（过去 2 周）",
        games=[
            RecentGame(
                game_name="Elden Ring",
                game_image=img,
                play_time="120",
                last_played="当前正在游戏",
                achievements=[AchievementItem(name="Elden Lord", image=img)],
                completed_achievements=30,
                total_achievements=42,
            )
        ],
    )

    png = await renderer.render_player_profile(profile, "123456")
    assert _png_size(png)[0] == 1260
    assert len(png) > 1000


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


async def test_system_font_discovery_and_cjk_glyphs(tmp_path: Path) -> None:
    from nonebot_plugin_steam_info_next.infra import render as render_mod
    from nonebot_plugin_steam_info_next.infra.render import SteamCardRenderer
    from nonebot_plugin_steam_info_next.models import StoreGameCardData, StoreGameDetail

    # 1. 空文件或缺失字体路径会被安全跳过，不崩溃
    empty_font = tmp_path / "empty.ttf"
    empty_font.write_bytes(b"")
    assert render_mod._load_font_resources([empty_font, tmp_path / "missing.ttf"]) == []

    # 2. 真实中文渲染回归：系统具备中文字体时，两个不同中文标题不应退化为相同豆腐块
    sys_files = render_mod._discover_system_font_files()
    if sys_files:
        sys_renderer = SteamCardRenderer()
        png_a = await sys_renderer.render_store_game(
            StoreGameCardData(detail=StoreGameDetail(app_id="1", name="黑神话悟空测试"))
        )
        png_b = await sys_renderer.render_store_game(
            StoreGameCardData(detail=StoreGameDetail(app_id="1", name="天地玄黄宇宙洪"))
        )
        assert png_a != png_b
