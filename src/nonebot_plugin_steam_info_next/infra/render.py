"""基于 takumi-py 的静态 HTML/CSS 卡片渲染器。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nonebot.log import logger
from takumi_py import FontResource, ImageResource, Renderer, TemplateRenderer

from ..models import (
    FriendStatusItem,
    OwnedGamesCardItem,
    PlayChangeItem,
    PlayerProfile,
    PlaytimeWallData,
)

ASSETS_DIR = Path(__file__).parent / "assets"
ICONS_DIR = ASSETS_DIR / "icons"
STYLESHEET_TEXT = (ASSETS_DIR / "styles.css").read_text(encoding="utf-8")

FRIENDS_CARD_WIDTH = 400
PLAY_CHANGE_CARD_WIDTH = 440
OWNED_GAMES_CARD_WIDTH = 440
PROFILE_CARD_WIDTH = 840
WALL_UNIT_W = 36
WALL_UNIT_H = 54
WALL_GAP_X = 2
WALL_GAP_Y = 3
WALL_PAD_X = 6
WALL_TIME_MIN_SPAN = 3
IMAGE_CACHE_MAX_BYTES = 32 * 1024 * 1024

_STATIC_ICON_NAMES = (
    "parent_status.png",
    "friends_search.png",
    "busy.png",
    "zzz_online.png",
    "zzz_gaming.png",
    "default_header_image.jpg",
    "perfect_ribbon.svg",
)


def format_wall_playtime(minutes: int) -> str:
    """格式化拼图墙单格游玩时长：>=100h 取整，其余保留 1 位小数（正时长最低 0.1h）。"""
    hours = max(0, minutes) / 60
    rounded = round(hours, 1)
    if rounded >= 100:
        return f"{round(hours)}h"
    if minutes > 0 and rounded < 0.1:
        return "0.1h"
    return f"{rounded:.1f}h"


def _wall_time_style(span: int) -> tuple[int, int, int]:
    """按格子跨度返回时长角标的字号与右下角内边距。"""
    if span >= 8:
        return 19, 10, 7
    if span >= 6:
        return 16, 8, 6
    if span >= 4:
        return 14, 7, 5
    return 12, 5, 4


def _load_font_resources(
    light_path: Path, regular_path: Path, bold_path: Path
) -> list[FontResource]:
    """按配置路径读取字体文件；缺失时记录告警并退回内置默认字体。"""
    specs = (
        (light_path, 300),
        (regular_path, 400),
        (bold_path, 700),
    )
    resources: list[FontResource] = []
    for path, weight in specs:
        if not path.is_file():
            logger.warning(f"未找到字体文件 {path}，将跳过字重 {weight} 注册")
            continue
        resources.append(
            FontResource(data=path.read_bytes(), name="MiSans", weight=weight)
        )
    return resources


class SteamCardRenderer:
    """进程级共享的 Takumi 渲染器封装。

    初始化时一次性注册字体与静态 UI 图标字节，并在异步调用时经
    ``asyncio.to_thread`` 卸载同步原生渲染，避免阻塞事件循环。
    """

    def __init__(
        self,
        *,
        light_font_path: Path,
        regular_font_path: Path,
        bold_font_path: Path,
    ) -> None:
        fonts = _load_font_resources(light_font_path, regular_font_path, bold_font_path)
        self._font_families = ["MiSans", "sans-serif"] if fonts else ["sans-serif"]
        self._renderer = Renderer(
            load_default_fonts=True,
            fonts=fonts or None,
            cache_max_bytes=IMAGE_CACHE_MAX_BYTES,
        )
        self._templates = TemplateRenderer(ASSETS_DIR, renderer=self._renderer)
        self._static_images = [
            ImageResource(
                src=f"asset://{name}",
                data=(ICONS_DIR / name).read_bytes(),
                cache="auto",
            )
            for name in _STATIC_ICON_NAMES
        ]

    def _render_sync(
        self,
        template_name: str,
        context: dict[str, Any],
        *,
        width: int,
        dynamic_images: Sequence[ImageResource],
    ) -> bytes:
        return self._templates.render(
            template_name,
            context,
            stylesheets=[STYLESHEET_TEXT],
            width=width,
            height=None,
            format="png",
            images=[*self._static_images, *dynamic_images],
            font_families=self._font_families,
            lang="zh-CN",
        )

    async def render_friends_status(
        self,
        parent_avatar: bytes,
        parent_name: str,
        friends: Sequence[FriendStatusItem],
    ) -> bytes:
        """渲染群/频道 Steam 好友状态总览卡片并返回 PNG 字节。"""
        dynamic_images: list[ImageResource] = [
            ImageResource(src="img://parent", data=parent_avatar, cache="none")
        ]

        gaming_items: list[FriendStatusItem] = []
        online_items: list[FriendStatusItem] = []
        offline_items: list[FriendStatusItem] = []

        for item in friends:
            if item.game_name is not None and item.status not in {"在线", "离开"}:
                gaming_items.append(item)
            elif item.personastate != 0:
                online_items.append(item)
            else:
                offline_items.append(item)

        gaming_items.sort(
            key=lambda x: ((x.game_name or "").casefold(), x.name.casefold())
        )
        online_items.sort(key=lambda x: (x.personastate, x.name.casefold()))
        offline_items.sort(key=lambda x: x.name.casefold())

        def build_rows(
            items: list[FriendStatusItem], *, gaming_layout: bool
        ) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for item in items:
                idx = len(dynamic_images)
                avatar_src = f"img://avatar-{idx}"
                dynamic_images.append(
                    ImageResource(src=avatar_src, data=item.avatar, cache="none")
                )

                frame_src: str | None = None
                if item.avatar_frame is not None:
                    frame_src = f"img://frame-{idx}"
                    dynamic_images.append(
                        ImageResource(
                            src=frame_src, data=item.avatar_frame, cache="none"
                        )
                    )

                game_icon_src: str | None = None
                if gaming_layout and item.game_icon is not None:
                    game_icon_src = f"img://game-{idx}"
                    dynamic_images.append(
                        ImageResource(
                            src=game_icon_src, data=item.game_icon, cache="none"
                        )
                    )

                badge_src: str | None = None
                if item.personastate == 2:
                    badge_src = "asset://busy.png"
                elif item.personastate == 4:
                    badge_src = (
                        "asset://zzz_gaming.png"
                        if gaming_layout
                        else "asset://zzz_online.png"
                    )

                if gaming_layout:
                    style, detail_text = "gaming", item.game_name or item.status
                elif item.personastate == 3:
                    style, detail_text = "away", item.status
                elif item.personastate != 0:
                    style, detail_text = "online", item.status
                else:
                    style, detail_text = "offline", item.status

                rows.append(
                    {
                        "gaming_layout": gaming_layout,
                        "avatar_src": avatar_src,
                        "avatar_frame_src": frame_src,
                        "game_icon_src": game_icon_src,
                        "badge_src": badge_src,
                        "bar_class": ""
                        if style == "offline"
                        else f"accent-bar-{style}",
                        "name_class": f"name-{style}",
                        "detail_class": f"detail-{style}",
                        "display_name": item.name,
                        "detail_text": detail_text,
                    }
                )
            return rows

        sections = [
            {"title": title, "rows": build_rows(items, gaming_layout=gaming_layout)}
            for title, items, gaming_layout in (
                ("游戏中", gaming_items, True),
                ("在线好友", online_items, False),
                ("离线", offline_items, False),
            )
            if items
        ]

        context = {
            "parent_avatar_src": "img://parent",
            "parent_name": parent_name,
            "sections": sections,
        }
        return await asyncio.to_thread(
            self._render_sync,
            "friends_status.html",
            context,
            width=FRIENDS_CARD_WIDTH,
            dynamic_images=dynamic_images,
        )

    async def render_play_changes(self, items: Sequence[PlayChangeItem]) -> bytes:
        """渲染一条或多条三态（start / change / stop）游玩状态变化播报卡片。"""
        dynamic_images: list[ImageResource] = []
        serialized: list[dict[str, str | None]] = []
        for idx, item in enumerate(items):
            avatar_src = f"img://change-avatar-{idx}"
            dynamic_images.append(
                ImageResource(src=avatar_src, data=item.avatar, cache="none")
            )
            avatar_frame_src: str | None = None
            if item.avatar_frame is not None:
                avatar_frame_src = f"img://change-frame-{idx}"
                dynamic_images.append(
                    ImageResource(
                        src=avatar_frame_src, data=item.avatar_frame, cache="none"
                    )
                )
            bg_src: str | None = None
            if item.game_background is not None:
                bg_src = f"img://change-bg-{idx}"
                dynamic_images.append(
                    ImageResource(src=bg_src, data=item.game_background, cache="none")
                )
            serialized.append(
                {
                    "theme": "stop" if item.kind == "stop" else "active",
                    "avatar_src": avatar_src,
                    "avatar_frame_src": avatar_frame_src,
                    "game_background_src": bg_src,
                    "display_name": item.friend_name,
                    "status_label": item.status_label,
                    "game_name": item.game_name,
                }
            )

        return await asyncio.to_thread(
            self._render_sync,
            "play_changes.html",
            {"items": serialized},
            width=PLAY_CHANGE_CARD_WIDTH,
            dynamic_images=dynamic_images,
        )

    async def render_owned_games(self, items: Sequence[OwnedGamesCardItem]) -> bytes:
        """渲染一位或多位玩家的新游戏入库清单卡片并返回 PNG 字节。"""
        dynamic_images: list[ImageResource] = []
        serialized: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            avatar_src = f"img://owned-avatar-{idx}"
            dynamic_images.append(
                ImageResource(src=avatar_src, data=item.avatar, cache="none")
            )
            avatar_frame_src: str | None = None
            if item.avatar_frame is not None:
                avatar_frame_src = f"img://owned-frame-{idx}"
                dynamic_images.append(
                    ImageResource(
                        src=avatar_frame_src, data=item.avatar_frame, cache="none"
                    )
                )

            games: list[dict[str, Any]] = []
            for g_idx, game in enumerate(item.games):
                if game.header is not None:
                    header_src = f"img://owned-header-{idx}-{g_idx}"
                    dynamic_images.append(
                        ImageResource(src=header_src, data=game.header, cache="none")
                    )
                else:
                    header_src = "asset://default_header_image.jpg"
                games.append(
                    {
                        "header_src": header_src,
                        "name": game.name,
                        "is_free": game.is_free,
                        "has_discount": game.discount_percent > 0,
                        "discount_percent": game.discount_percent,
                        "initial_price": game.initial_price,
                        "final_price": game.final_price,
                    }
                )

            serialized.append(
                {
                    "avatar_src": avatar_src,
                    "avatar_frame_src": avatar_frame_src,
                    "display_name": item.friend_name,
                    "games": games,
                }
            )

        return await asyncio.to_thread(
            self._render_sync,
            "owned_games.html",
            {"items": serialized},
            width=OWNED_GAMES_CARD_WIDTH,
            dynamic_images=dynamic_images,
        )

    async def render_player_profile(
        self, profile: PlayerProfile, friend_code: str
    ) -> bytes:
        """渲染单个 Steam 玩家的个人主页卡片并返回 PNG 字节。"""
        dynamic_images: list[ImageResource] = [
            ImageResource(src="img://profile-avatar", data=profile.avatar, cache="none")
        ]
        background_src: str | None = None
        if profile.background is not None:
            background_src = "img://profile-bg"
            dynamic_images.append(
                ImageResource(src=background_src, data=profile.background, cache="none")
            )

        games: list[dict[str, Any]] = []
        for g_idx, game in enumerate(profile.games):
            header_src = f"img://header-{g_idx}"
            dynamic_images.append(
                ImageResource(src=header_src, data=game.game_image, cache="none")
            )
            ach_srcs: list[str] = []
            for a_idx, ach in enumerate(game.achievements[:8]):
                ach_src = f"img://ach-{g_idx}-{a_idx}"
                dynamic_images.append(
                    ImageResource(src=ach_src, data=ach.image, cache="none")
                )
                ach_srcs.append(ach_src)

            completed = game.completed_achievements
            total = game.total_achievements
            if completed is not None and total is not None and total > 0:
                has_achievements = True
                percent = min(100, round(completed * 100 / total))
            else:
                has_achievements = False
                percent = 0
            games.append(
                {
                    "header_src": header_src,
                    "name": game.game_name,
                    "play_time": game.play_time,
                    "last_played": game.last_played,
                    "has_achievements": has_achievements,
                    "completed": completed or 0,
                    "total": total or 0,
                    "percent": percent,
                    "achievement_srcs": ach_srcs,
                }
            )

        context = {
            "background_src": background_src,
            "avatar_src": "img://profile-avatar",
            "player_name": profile.player_name,
            "friend_code": friend_code,
            "description": profile.description,
            "recent_2_week_play_time": profile.recent_2_week_play_time,
            "games": games,
        }
        return await asyncio.to_thread(
            self._render_sync,
            "player_status.html",
            context,
            width=PROFILE_CARD_WIDTH,
            dynamic_images=dynamic_images,
        )

    async def render_playtime_wall(self, wall: PlaytimeWallData) -> bytes:
        """渲染小黑盒风竖版 Steam 游玩时长拼图墙并返回 PNG 字节。"""
        dynamic_images: list[ImageResource] = [
            ImageResource(src="img://wall-avatar", data=wall.avatar, cache="none")
        ]
        avatar_frame_src: str | None = None
        if wall.avatar_frame is not None:
            avatar_frame_src = "img://wall-avatar-frame"
            dynamic_images.append(
                ImageResource(
                    src=avatar_frame_src, data=wall.avatar_frame, cache="none"
                )
            )

        # 单元尺寸（36x54）与间距（2x3）均严格保持 2:3，确保任意 k x k 跨度的封面比例恒为 2:3。
        canvas_width = (
            wall.grid_cols * WALL_UNIT_W + max(wall.grid_cols - 1, 0) * WALL_GAP_X
        )
        canvas_height = (
            wall.grid_rows * WALL_UNIT_H + max(wall.grid_rows - 1, 0) * WALL_GAP_Y
        )
        card_width = canvas_width + WALL_PAD_X * 2

        serialized_tiles: list[dict[str, Any]] = []
        for idx, tile in enumerate(wall.tiles):
            if tile.cover is not None:
                cover_src = f"img://wall-cover-{idx}"
                dynamic_images.append(
                    ImageResource(src=cover_src, data=tile.cover, cache="none")
                )
            else:
                cover_src = "asset://default_header_image.jpg"

            left = tile.col * (WALL_UNIT_W + WALL_GAP_X)
            top = tile.row * (WALL_UNIT_H + WALL_GAP_Y)
            width = tile.span * WALL_UNIT_W + (tile.span - 1) * WALL_GAP_X
            height = tile.span * WALL_UNIT_H + (tile.span - 1) * WALL_GAP_Y
            if tile.span >= 8:
                border_px = 6
            elif tile.span >= 5:
                border_px = 4
            else:
                border_px = 3
            badge_size = max(16, min(68, round(width * 0.23)))
            badge_offset = max(2, round(width * 0.015))
            show_time = tile.span >= WALL_TIME_MIN_SPAN and tile.playtime_forever > 0
            time_font_px, time_pad_x, time_pad_y = _wall_time_style(tile.span)

            serialized_tiles.append(
                {
                    "left": left,
                    "top": top,
                    "width": width,
                    "height": height,
                    "cover_src": cover_src,
                    "is_perfect": tile.is_perfect,
                    "border_px": border_px,
                    "badge_size": badge_size,
                    "badge_offset": badge_offset,
                    "playtime_text": (
                        format_wall_playtime(tile.playtime_forever)
                        if show_time
                        else None
                    ),
                    "time_font_px": time_font_px,
                    "time_pad_x": time_pad_x,
                    "time_pad_y": time_pad_y,
                }
            )

        context = {
            "card_width": card_width,
            "canvas_width": canvas_width,
            "canvas_height": canvas_height,
            "avatar_src": "img://wall-avatar",
            "avatar_frame_src": avatar_frame_src,
            "player_name": wall.player_name,
            "total_games": wall.total_games,
            "total_hours_text": f"{wall.total_playtime_minutes / 60:.1f}h",
            "tiles": serialized_tiles,
        }
        return await asyncio.to_thread(
            self._render_sync,
            "playtime_wall.html",
            context,
            width=card_width,
            dynamic_images=dynamic_images,
        )
