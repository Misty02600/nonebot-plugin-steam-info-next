from __future__ import annotations

from pathlib import Path

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


def _sample_icon_bytes() -> bytes:
    from nonebot_plugin_steam_info_next.infra.storage import DEFAULT_AVATAR_PATH

    return DEFAULT_AVATAR_PATH.read_bytes()


def _make_renderer():
    from nonebot_plugin_steam_info_next.infra.render import SteamCardRenderer

    fonts_dir = Path(__file__).resolve().parents[1] / "fonts"
    return SteamCardRenderer(
        light_font_path=fonts_dir / "MiSans-Light.ttf",
        regular_font_path=fonts_dir / "MiSans-Regular.ttf",
        bold_font_path=fonts_dir / "MiSans-Bold.ttf",
    )


async def test_render_friends_status_covers_all_sections() -> None:
    from nonebot_plugin_steam_info_next.models import FriendStatusItem

    renderer = _make_renderer()
    avatar = _sample_icon_bytes()
    friends = [
        FriendStatusItem(
            steam_id="1",
            avatar=avatar,
            name="Alice",
            nickname="阿丽",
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
    assert png.startswith(PNG_MAGIC)
    assert len(png) > 1000


async def test_render_start_gaming_supports_single_and_stacked_cards() -> None:
    from nonebot_plugin_steam_info_next.models import StartGamingItem

    renderer = _make_renderer()
    avatar = _sample_icon_bytes()

    single = await renderer.render_start_gaming(
        [StartGamingItem(avatar=avatar, friend_name="Alice", game_name="Hades II")]
    )
    stacked = await renderer.render_start_gaming(
        [
            StartGamingItem(
                avatar=avatar, friend_name="Alice", game_name="Hades II", nickname="A"
            ),
            StartGamingItem(avatar=avatar, friend_name="Bob", game_name="Balatro"),
        ]
    )
    assert single.startswith(PNG_MAGIC)
    assert stacked.startswith(PNG_MAGIC)
    assert len(stacked) > len(single)


async def test_render_player_profile_and_missing_font_fallback(tmp_path: Path) -> None:
    from nonebot_plugin_steam_info_next.infra.render import SteamCardRenderer
    from nonebot_plugin_steam_info_next.models import (
        AchievementItem,
        PlayerProfile,
        RecentGame,
    )

    # 字体路径不存在时降级到内置默认字体，不崩溃
    renderer = SteamCardRenderer(
        light_font_path=tmp_path / "missing-light.ttf",
        regular_font_path=tmp_path / "missing-regular.ttf",
        bold_font_path=tmp_path / "missing-bold.ttf",
    )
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
    assert png.startswith(PNG_MAGIC)
    assert len(png) > 1000
