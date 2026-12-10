"""基于 takumi-py 的静态 HTML/CSS 卡片渲染器。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from nonebot.log import logger
from takumi_py import FontResource, ImageResource, Renderer, TemplateRenderer

from ..models import FriendStatusItem, PlayerProfile, StartGamingItem

ASSETS_DIR = Path(__file__).parent / "assets"
ICONS_DIR = ASSETS_DIR / "icons"
STYLESHEET_TEXT = (ASSETS_DIR / "styles.css").read_text(encoding="utf-8")

FRIENDS_CARD_WIDTH = 400
START_GAMING_WIDTH = 380
PROFILE_CARD_WIDTH = 840
IMAGE_CACHE_MAX_BYTES = 32 * 1024 * 1024

_STATIC_ICON_NAMES = (
    "parent_status.png",
    "friends_search.png",
    "busy.png",
    "zzz_online.png",
    "zzz_gaming.png",
)


def format_display_name(name: str, nickname: str | None = None) -> str:
    """格式化带可选群昵称的玩家展示名。"""
    cleaned = nickname.strip() if nickname else ""
    return f"{name} ({cleaned})" if cleaned else name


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
                    name_class = "name-gaming"
                    detail_class = "detail-gaming"
                    bar_class = "accent-bar-gaming"
                    detail_text = item.game_name or item.status
                elif item.personastate == 3:
                    name_class = "name-away"
                    detail_class = "detail-away"
                    bar_class = "accent-bar-away"
                    detail_text = item.status
                elif item.personastate != 0:
                    name_class = "name-online"
                    detail_class = "detail-online"
                    bar_class = "accent-bar-online"
                    detail_text = item.status
                else:
                    name_class = "name-offline"
                    detail_class = "detail-offline"
                    bar_class = ""
                    detail_text = item.status

                rows.append(
                    {
                        "gaming_layout": gaming_layout,
                        "avatar_src": avatar_src,
                        "avatar_frame_src": frame_src,
                        "game_icon_src": game_icon_src,
                        "badge_src": badge_src,
                        "bar_class": bar_class,
                        "name_class": name_class,
                        "detail_class": detail_class,
                        "display_name": format_display_name(item.name, item.nickname),
                        "detail_text": detail_text,
                    }
                )
            return rows

        sections: list[dict[str, Any]] = []
        if gaming_items:
            sections.append(
                {
                    "title": "游戏中",
                    "rows": build_rows(gaming_items, gaming_layout=True),
                }
            )
        if online_items:
            sections.append(
                {
                    "title": "在线好友",
                    "rows": build_rows(online_items, gaming_layout=False),
                }
            )
        if offline_items:
            sections.append(
                {
                    "title": "离线",
                    "rows": build_rows(offline_items, gaming_layout=False),
                }
            )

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

    async def render_start_gaming(self, items: Sequence[StartGamingItem]) -> bytes:
        """渲染一条或多条好友开始游戏通知卡片并返回 PNG 字节。"""
        dynamic_images: list[ImageResource] = []
        serialized: list[dict[str, str]] = []
        for idx, item in enumerate(items):
            avatar_src = f"img://start-{idx}"
            dynamic_images.append(
                ImageResource(src=avatar_src, data=item.avatar, cache="none")
            )
            serialized.append(
                {
                    "avatar_src": avatar_src,
                    "display_name": format_display_name(
                        item.friend_name, item.nickname
                    ),
                    "game_name": item.game_name,
                }
            )

        return await asyncio.to_thread(
            self._render_sync,
            "start_gaming.html",
            {"items": serialized},
            width=START_GAMING_WIDTH,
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
            has_achievements = completed is not None and total is not None and total > 0
            percent = (
                min(100, round(completed * 100 / total))
                if has_achievements and completed is not None and total
                else 0
            )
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
