"""基于 takumi-py 的静态 HTML/CSS 卡片渲染器。"""

from __future__ import annotations

import asyncio
import math
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from nonebot.log import logger
from takumi_py import (
    FontResource,
    GenericFontFamily,
    ImageResource,
    Renderer,
    TemplateRenderer,
)

from ..models import (
    FriendStatusItem,
    OwnedGamesCardItem,
    PlayChangeItem,
    PlayerProfile,
    PlaytimeWallData,
    StoreGameCardData,
    StorePriceHistory,
)

ASSETS_DIR = Path(__file__).parent / "assets"
ICONS_DIR = ASSETS_DIR / "icons"
STYLESHEET_TEXT = (ASSETS_DIR / "styles.css").read_text(encoding="utf-8")

FRIENDS_CARD_WIDTH = 400
PLAY_CHANGE_CARD_WIDTH = 440
OWNED_GAMES_CARD_WIDTH = 440
STORE_GAME_CARD_WIDTH = 540
PROFILE_CARD_WIDTH = 1920
PROFILE_MAX_ACHIEVEMENT_ICONS = 5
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
    "unknown_avatar.jpg",
    "perfect_ribbon.svg",
    "achievement_trophy.svg",
    "bg_dots.png",
)
_STEAM_LEVEL_COLORS = (
    "#9b9b9b",
    "#c02942",
    "#d95b43",
    "#fecc23",
    "#467a3c",
    "#4e8ddb",
    "#7652c9",
    "#c252c9",
    "#542437",
    "#997c52",
)
# Steam profilev2.css 官方主题色表：
# (grad_right, grad_left, grad_bg, grad_bg_right, grad_bg_left, showcase_header, showcase_header_left)
_STEAM_PROFILE_THEMES: dict[str, tuple[str, str, str, str, str, str, str]] = {
    "DefaultTheme": (
        "rgba(109, 38, 44, 0.301)",
        "rgba(50, 255, 193, 0.103)",
        "rgba(34, 35, 48, 0.93)",
        "rgba(109, 38, 44, 0)",
        "rgba(50, 255, 193, 0.103)",
        "rgba(43, 45, 68, 0.93)",
        "rgba(115, 173, 184, 0.247)",
    ),
    "MidnightTheme": (
        "rgba(51, 54, 253, 0.233)",
        "rgba(12, 85, 241, 0.37)",
        "rgba(10, 14, 32, 0.93)",
        "rgba(51, 54, 253, 0)",
        "rgba(12, 85, 241, 0.13)",
        "rgba(34, 32, 61, 0.93)",
        "rgba(20, 33, 68, 0.93)",
    ),
    "CosmicTheme": (
        "rgba(248, 70, 180, 0.301)",
        "rgba(9, 243, 99, 0.247)",
        "rgba(46, 13, 36, 0.93)",
        "rgba(70, 227, 248, 0)",
        "rgba(239, 243, 9, 0.13)",
        "rgba(57, 24, 61, 0.93)",
        "rgba(20, 60, 68, 0.93)",
    ),
    "SummerTheme": (
        "rgba(252, 197, 16, 0.301)",
        "rgba(9, 243, 153, 0.247)",
        "rgba(51, 27, 16, 0.93)",
        "rgba(252, 197, 16, 0)",
        "rgba(48, 243, 9, 0.13)",
        "rgba(70, 53, 31, 0.93)",
        "rgba(33, 78, 76, 0.93)",
    ),
    "DarkModeTheme": (
        "rgba(49, 49, 49, 0.233)",
        "rgba(51, 51, 51, 0.37)",
        "rgba(24, 24, 24, 0.93)",
        "rgba(34, 34, 34, 0)",
        "rgba(32, 32, 32, 0.13)",
        "rgba(0, 0, 0, 0.5)",
        "rgba(0, 0, 0, 0.5)",
    ),
    "SteelTheme": (
        "rgba(70, 106, 128, 0.233)",
        "rgba(86, 120, 134, 0.37)",
        "rgba(41, 46, 51, 0.93)",
        "rgba(17, 24, 29, 0)",
        "rgba(19, 27, 31, 0)",
        "rgba(55, 62, 76, 0.93)",
        "rgba(68, 83, 93, 0.93)",
    ),
    "PinkTealTheme": (
        "rgba(139, 29, 68, 1)",
        "rgba(137, 30, 67, 1)",
        "rgba(0, 255, 255, 0.15)",
        "rgba(0, 0, 0, 0)",
        "rgba(0, 0, 0, 0)",
        "rgba(42, 117, 122, 1)",
        "rgba(42, 117, 122, 1)",
    ),
    "MutedRedTheme": (
        "rgba(142, 40, 40, 0.23)",
        "rgba(163, 53, 53, 0.37)",
        "rgba(96, 17, 2, 0.30)",
        "rgba(253, 51, 51, 0)",
        "rgba(241, 12, 12, 0.13)",
        "rgba(49, 9, 9, 0.81)",
        "rgba(182, 27, 23, 0.35)",
    ),
    "SteamGreenTheme": (
        "rgba(57, 62, 43, 1)",
        "rgba(71, 78, 52, 1)",
        "rgba(53, 58, 39, 1)",
        "rgba(194, 253, 51, 0)",
        "rgba(206, 241, 12, 0)",
        "rgba(62, 69, 44, 1)",
        "rgba(83, 92, 60, 1)",
    ),
    "BlueRedTheme": (
        "rgba(253, 56, 51, 0.23)",
        "rgba(12, 230, 241, 0.37)",
        "rgba(10, 25, 32, 0.30)",
        "rgba(253, 51, 51, 0.15)",
        "rgba(12, 241, 241, 0.13)",
        "rgba(64, 23, 23, 0.50)",
        "rgba(27, 113, 132, 0.93)",
    ),
    "GoldBurgundyTheme": (
        "rgba(253, 219, 51, 0.23)",
        "rgba(97, 75, 37, 1)",
        "rgba(39, 27, 16, 0.50)",
        "rgba(0, 0, 0, 0.35)",
        "rgba(0, 0, 0, 0.35)",
        "rgba(53, 28, 22, 0.76)",
        "rgba(120, 92, 20, 0.69)",
    ),
    "VibrantBlueTheme": (
        "rgba(0, 138, 218, 0.54)",
        "rgba(47, 137, 188, 1)",
        "rgba(2, 3, 4, 0.54)",
        "rgba(253, 51, 51, 0)",
        "rgba(12, 140, 241, 0.17)",
        "rgba(19, 57, 95, 1)",
        "rgba(39, 106, 141, 1)",
    ),
    "GoldenProfileDebutTheme": (
        "rgba(156, 66, 17, 0.18)",
        "rgba(213, 172, 81, 0.62)",
        "rgba(61, 47, 20, 0.60)",
        "rgba(0, 0, 0, 0)",
        "rgba(243, 200, 9, 0.13)",
        "rgba(95, 72, 33, 0.82)",
        "rgba(155, 122, 54, 0.90)",
    ),
    "WinterProfile2020Theme": (
        "rgba(119, 112, 169, 0.53)",
        "rgba(52, 82, 111, 0.53)",
        "rgba(52, 82, 111, 0.53)",
        "rgba(25, 20, 65, 0.333)",
        "rgba(3, 7, 12, 0.333)",
        "rgba(7, 129, 127, 1)",
        "rgba(52, 82, 111, 1)",
    ),
    "GoldenWeekProfile2021Theme": (
        "rgba(56, 155, 176, 0.67)",
        "rgba(44, 94, 131, 0.67)",
        "rgba(19, 64, 97, 0.67)",
        "rgba(56, 155, 176, 0.40)",
        "rgba(44, 94, 131, 0.20)",
        "rgba(56, 155, 176, 1)",
        "rgba(44, 94, 131, 1)",
    ),
    "Summer2021Theme": (
        "rgba(52, 79, 104, 1)",
        "rgba(238, 59, 87, 0.72)",
        "rgba(0, 0, 0, 0.80)",
        "rgba(193, 173, 76, 0.32)",
        "rgba(46, 110, 162, 0.64)",
        "rgba(176, 56, 73, 0.63)",
        "rgba(46, 105, 134, 1)",
    ),
    "MutedBlueTheme": (
        "rgba(115, 125, 150, 1)",
        "rgba(115, 124, 147, 1)",
        "rgba(33, 39, 51, 0.55)",
        "rgba(253, 51, 51, 0)",
        "rgba(20, 26, 49, 0.13)",
        "rgba(30, 44, 66, 0.54)",
        "rgba(69, 79, 108, 0.75)",
    ),
    "GoldTheme": (
        "rgba(197, 164, 79, 0.73)",
        "rgba(128, 94, 36, 1)",
        "rgba(116, 93, 44, 0.64)",
        "rgba(0, 0, 0, 0.35)",
        "rgba(0, 0, 0, 0.35)",
        "rgba(185, 145, 76, 0.76)",
        "rgba(120, 95, 31, 0.69)",
    ),
    "BurntOrangeTheme": (
        "rgba(136, 66, 8, 0.66)",
        "rgba(251, 250, 251, 0.48)",
        "rgba(47, 24, 6, 0.65)",
        "rgba(19, 8, 2, 1)",
        "rgba(8, 2, 5, 0)",
        "rgba(48, 12, 5, 0.88)",
        "rgba(168, 99, 5, 0.67)",
    ),
    "FlatGreyTheme": (
        "rgba(59, 62, 65, 0)",
        "rgba(59, 62, 65, 0)",
        "rgba(59, 62, 65, 1)",
        "rgba(59, 62, 65, 0)",
        "rgba(59, 62, 65, 0)",
        "rgba(105, 110, 113, 1)",
        "rgba(105, 110, 113, 1)",
    ),
    "PurpleTheme": (
        "rgba(60, 44, 76, 1)",
        "rgba(82, 41, 128, 0.58)",
        "rgba(32, 2, 67, 0.50)",
        "rgba(15, 2, 31, 1)",
        "rgba(21, 3, 41, 1)",
        "rgba(76, 47, 105, 1)",
        "rgba(41, 17, 63, 1)",
    ),
    "GreenSlimeTheme": (
        "rgba(254, 249, 156, 0.30)",
        "rgba(98, 145, 152, 0.34)",
        "rgba(35, 58, 26, 0.58)",
        "rgba(0, 0, 0, 1)",
        "rgba(0, 0, 0, 1)",
        "rgba(27, 38, 18, 1)",
        "rgba(113, 141, 46, 1)",
    ),
    "GhostTheme": (
        "rgba(82, 64, 83, 0.52)",
        "rgba(3, 3, 4, 0.46)",
        "rgba(93, 123, 137, 0.32)",
        "rgba(72, 31, 46, 1)",
        "rgba(0, 0, 0, 1)",
        "rgba(69, 32, 46, 1)",
        "rgba(93, 123, 136, 1)",
    ),
    "ColorNightmareTheme": (
        "rgba(58, 183, 180, 0.51)",
        "rgba(243, 106, 9, 0.25)",
        "rgba(0, 0, 0, 0.50)",
        "rgba(0, 0, 0, 1)",
        "rgba(9, 243, 217, 0.33)",
        "rgba(57, 144, 152, 0.61)",
        "rgba(198, 96, 50, 1)",
    ),
    "MurugiahTheme": (
        "rgba(84, 75, 158, 1)",
        "rgba(84, 75, 158, 1)",
        "rgba(84, 75, 158, 1)",
        "rgba(84, 75, 158, 1)",
        "rgba(84, 75, 158, 1)",
        "rgba(11, 160, 232, 1)",
        "rgba(11, 160, 232, 1)",
    ),
    "Winter2021Theme": (
        "rgba(87, 136, 137, 0.14)",
        "rgba(157, 204, 199, 0.35)",
        "rgba(22, 77, 81, 0.88)",
        "rgba(95, 165, 155, 0.15)",
        "rgba(9, 243, 217, 0.33)",
        "rgba(184, 99, 69, 1)",
        "rgba(207, 132, 36, 1)",
    ),
    "Lunar2022Theme": (
        "rgba(232, 63, 12, 0.78)",
        "rgba(239, 65, 12, 1)",
        "rgba(58, 44, 122, 0.83)",
        "rgba(135, 25, 2, 0.65)",
        "rgba(211, 72, 31, 0.60)",
        "rgba(86, 62, 173, 1)",
        "rgba(234, 101, 69, 1)",
    ),
    "SteamDeckTheme": (
        "rgba(0, 0, 0, 0)",
        "rgba(0, 0, 0, 0)",
        "rgba(0, 0, 0, 0)",
        "rgba(0, 0, 0, 0)",
        "rgba(0, 0, 0, 0)",
        "rgba(149, 1, 169, 0.19)",
        "rgba(87, 89, 123, 0)",
    ),
    "Steam3000Theme": (
        "rgba(0, 0, 0, 0)",
        "rgba(0, 0, 0, 0)",
        "rgba(0, 0, 0, 0)",
        "rgba(0, 0, 0, 0)",
        "rgba(0, 0, 0, 0)",
        "rgba(231, 196, 52, 1)",
        "rgba(239, 0, 255, 1)",
    ),
}


def _resolve_profile_theme(theme_id: str) -> dict[str, str]:
    """将 Steam 官方主题名解析为个人主页渲染配色；未知主题回退 DefaultTheme。"""
    key = theme_id if theme_id in _STEAM_PROFILE_THEMES else "DefaultTheme"
    (
        grad_right,
        grad_left,
        grad_bg,
        grad_bg_right,
        grad_bg_left,
        showcase_header,
        showcase_header_left,
    ) = _STEAM_PROFILE_THEMES[key]
    is_default = key == "DefaultTheme"
    stats_bg = "rgba(10, 14, 24, 0.72)" if grad_bg.endswith(", 0)") else grad_bg
    return {
        "grad_right": grad_right,
        "grad_left": grad_left,
        "grad_bg": grad_bg,
        "grad_bg_right": grad_bg_right,
        "grad_bg_left": grad_bg_left,
        "showcase_header": showcase_header,
        "showcase_header_left": showcase_header_left,
        "stats_bg": stats_bg,
        "bar_base": "rgba(26, 159, 255, 0.83)"
        if is_default
        else "rgba(26, 159, 255, 0.52)",
        "ribbon_opacity": "1.0" if is_default else "0.80",
    }


def _level_ring_color(level: int) -> str:
    """按 Steam 官方十位数规则返回等级圆环边框颜色。"""
    return _STEAM_LEVEL_COLORS[(max(0, level) % 100) // 10]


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


def _format_review_count(count: int) -> str:
    return f"{count / 10000:.1f}万评" if count >= 10000 else f"{count}评"


def _format_yuan_compact(value: float) -> str:
    rounded = round(value, 2)
    if abs(rounded - round(rounded)) < 0.005:
        return f"¥{round(rounded)}"
    return f"¥{rounded:.2f}".rstrip("0").rstrip(".")


def build_price_chart_svg(
    history: StorePriceHistory,
    *,
    current_price: float | None = None,
    regular_price: float | None = None,
    now: int | None = None,
) -> tuple[bytes, list[str], str] | None:
    """将近 1 年国区价格历史编译为纯矢量阶梯折线 SVG、横轴刻度与图例；数据不足返回 None。"""
    now_ts = int(time.time()) if now is None else now
    window_sec = 365 * 86400
    window_start = now_ts - window_sec

    sorted_pts = sorted(history.points, key=lambda p: p.timestamp)
    before_window = [p for p in sorted_pts if p.timestamp < window_start]
    in_window = [p for p in sorted_pts if window_start <= p.timestamp <= now_ts]

    series: list[tuple[int, float]] = []
    if before_window:
        series.append((window_start, before_window[-1].price))
    for pt in in_window:
        if series and series[-1][0] == pt.timestamp:
            series[-1] = (pt.timestamp, pt.price)
        else:
            series.append((pt.timestamp, pt.price))

    if not series:
        return None

    tail_price = current_price if current_price is not None else series[-1][1]
    distinct_prices = {round(price, 2) for _, price in series} | {round(tail_price, 2)}
    if len(series) < 2 and len(distinct_prices) < 2:
        return None

    # 若首个记录晚于 1 年窗口起点，以原价或首个记录价向左延展铺满横轴。
    if series[0][0] > window_start:
        lead_price = (
            regular_price
            if regular_price is not None and regular_price > 0
            else history.regular_price or series[0][1]
        )
        series.insert(0, (window_start, lead_price))

    if series[-1][0] < now_ts:
        series.append((now_ts, tail_price))
    else:
        series[-1] = (now_ts, tail_price)

    norm_pts = [
        (max(0.0, min(1.0, (ts - window_start) / window_sec)), price)
        for ts, price in series
    ]

    all_prices = [p for _, p in norm_pts]
    if regular_price is not None and regular_price > 0:
        all_prices.append(regular_price)
    elif history.regular_price is not None and history.regular_price > 0:
        all_prices.append(history.regular_price)
    if history.lowest_price is not None:
        all_prices.append(history.lowest_price)

    data_max = max(all_prices)
    data_min = min(all_prices)
    pad = max((data_max - data_min) * 0.2, max(data_max * 0.1, 2.0))
    y_max = float(math.ceil(data_max + pad * 0.5))
    y_min = max(0.0, float(math.floor(data_min - pad * 0.7)))
    if y_max <= y_min:
        y_max = y_min + 10.0

    w, h = 466, 108
    left, right, top, bottom = 42, 6, 10, 10
    plot_w = w - left - right
    plot_h = h - top - bottom
    span_y = max(y_max - y_min, 1.0)

    def _sx(t: float) -> float:
        return left + t * plot_w

    def _sy(val: float) -> float:
        return top + (y_max - val) / span_y * plot_h

    step_pts: list[tuple[float, float]] = []
    for idx, (t, price) in enumerate(norm_pts):
        x, y = _sx(t), _sy(price)
        if idx > 0:
            step_pts.append((x, step_pts[-1][1]))
        step_pts.append((x, y))

    line_d = " ".join(
        f"{'M' if idx == 0 else 'L'}{x:.1f},{y:.1f}"
        for idx, (x, y) in enumerate(step_pts)
    )
    area_d = (
        f"{line_d} L{step_pts[-1][0]:.1f},{top + plot_h:.1f} "
        f"L{step_pts[0][0]:.1f},{top + plot_h:.1f} Z"
    )

    low_price = min(p for _, p in norm_pts)
    low_y = _sy(low_price)
    low_t = max(t for t, p in norm_pts if p == low_price)
    low_x = _sx(low_t)
    mid_price = (y_max + y_min) / 2
    mid_y = _sy(mid_price)
    top_y = _sy(y_max)

    mid_tick = ""
    if abs(mid_y - top_y) >= 14 and abs(mid_y - low_y) >= 14:
        mid_tick = (
            f'  <line x1="{left}" y1="{mid_y:.1f}" x2="{w - right}" y2="{mid_y:.1f}" '
            f'stroke="#1c2a3a" stroke-width="1" stroke-dasharray="3,3"/>\n'
            f'  <text x="{left - 6}" y="{mid_y + 4:.1f}" fill="#5b7085" '
            f'font-size="10" text-anchor="end">{_format_yuan_compact(mid_price)}</text>\n'
        )
    top_label = (
        f'  <text x="{left - 6}" y="{top_y + 4:.1f}" fill="#6e849a" '
        f'font-size="10" text-anchor="end">{_format_yuan_compact(y_max)}</text>\n'
        if abs(low_y - top_y) >= 14
        else ""
    )

    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w} {h}" width="{w}" height="{h}">\n'
        "  <defs>\n"
        '    <linearGradient id="areaFill" x1="0%" y1="0%" x2="0%" y2="100%">\n'
        '      <stop offset="0%" stop-color="#66c0f4" stop-opacity="0.34"/>\n'
        '      <stop offset="100%" stop-color="#66c0f4" stop-opacity="0.02"/>\n'
        "    </linearGradient>\n"
        "  </defs>\n"
        f'  <line x1="{left}" y1="{top_y:.1f}" x2="{w - right}" y2="{top_y:.1f}" stroke="#223244" stroke-width="1"/>\n'
        f"{mid_tick}"
        f'  <line x1="{left}" y1="{low_y:.1f}" x2="{w - right}" y2="{low_y:.1f}" stroke="#4b7b3f" stroke-width="1" stroke-dasharray="4,3"/>\n'
        f"{top_label}"
        f'  <text x="{left - 6}" y="{low_y + 4:.1f}" fill="#a9e469" font-size="10" text-anchor="end">{_format_yuan_compact(low_price)}</text>\n'
        f'  <path d="{area_d}" fill="url(#areaFill)"/>\n'
        f'  <path d="{line_d}" fill="none" stroke="#66c0f4" stroke-width="2.2" stroke-linejoin="round"/>\n'
        f'  <circle cx="{low_x:.1f}" cy="{low_y:.1f}" r="5.5" fill="#beee11" opacity="0.24"/>\n'
        f'  <circle cx="{low_x:.1f}" cy="{low_y:.1f}" r="3.2" fill="#beee11" stroke="#101822" stroke-width="1.2"/>\n'
        "</svg>"
    )

    x_labels = [
        datetime.fromtimestamp(window_start + round(window_sec * frac), tz=UTC)
        .astimezone()
        .strftime("%y-%m")
        for frac in (0.0, 0.25, 0.5, 0.75)
    ]
    x_labels.append("现在")

    legend_parts: list[str] = []
    reg = (
        regular_price
        if regular_price is not None and regular_price > 0
        else history.regular_price
    )
    if reg is not None and reg > 0:
        legend_parts.append(f"原价 {_format_yuan_compact(reg)}")
    if history.lowest_price is not None:
        hist_low = min(history.lowest_price, low_price)
        legend_parts.append(f"史低 {_format_yuan_compact(hist_low)}")
    else:
        legend_parts.append(f"近1年低 {_format_yuan_compact(low_price)}")
    return svg.encode("utf-8"), x_labels, " · ".join(legend_parts)


_PRIMARY_FONT_FAMILY = "AppFont"
_FALLBACK_CJK_FAMILY = "AppFallbackCJK"
_FALLBACK_EMOJI_FAMILY = "AppFallbackEmoji"
_FALLBACK_SYMBOL_FAMILY = "AppFallbackSymbol"
_FALLBACK_EXT_FAMILY = "AppFallbackExt"
_FONT_SUFFIXES = frozenset({".ttf", ".otf", ".ttc", ".otc", ".woff2", ".woff"})


@dataclass(frozen=True, slots=True)
class _FontFamilySpec:
    """单个系统字体族的探测结果（主字体或分层回退字体）。"""

    family: str
    paths: tuple[Path, ...]
    generic_family: GenericFontFamily


def _take_unique_fonts(
    candidates: Sequence[Path],
    seen: set[Path],
    *,
    limit: int,
) -> tuple[Path, ...]:
    """筛选存在且未重复加载的合法字体路径，按需限制返回数量。"""
    picked: list[Path] = []
    for path in candidates:
        if not path.is_file() or path.suffix.lower() not in _FONT_SUFFIXES:
            continue
        try:
            key = path.resolve()
        except OSError:
            key = path
        if key in seen:
            continue
        seen.add(key)
        picked.append(path)
        if len(picked) >= limit:
            break
    return tuple(picked)


def _fc_match_font(fc_match: str, pattern: str) -> Path | None:
    """调用 fontconfig 查询单个模式匹配到的字体文件路径，失败返回 None。"""
    try:
        proc = subprocess.run(
            [fc_match, "-f", "%{file}\n", pattern],
            capture_output=True,
            text=True,
            timeout=3,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    raw_path = proc.stdout.strip()
    if not raw_path:
        return None
    candidate = Path(raw_path)
    if candidate.is_file() and candidate.suffix.lower() in _FONT_SUFFIXES:
        return candidate
    return None


def _discover_system_font_specs() -> list[_FontFamilySpec]:
    """按中文、韩文、Emoji、符号和扩展拉丁字母的顺序选取系统字体。

    不同用途的字体分族注册，避免干扰主字体的字重匹配。
    彩色 Emoji 排在符号字体之前，优先使用彩色字形。
    """
    specs: list[_FontFamilySpec] = []
    seen: set[Path] = set()
    fc_match = None
    if sys.platform == "win32":
        fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    elif sys.platform == "darwin":
        fonts_dir = Path("/System/Library/Fonts")
    else:
        fonts_dir = Path("/usr/share/fonts")
        fc_match = shutil.which("fc-match")

    def add(
        family: str,
        *names: str,
        limit: int = 1,
        patterns: tuple[str, ...] = (),
    ) -> bool:
        """优先使用 fontconfig 的结果，未命中时查找常见路径，返回是否新增了字体族。"""
        candidates: list[Path] = []
        if fc_match:
            for pattern in patterns:
                path = _fc_match_font(fc_match, pattern)
                if path is not None:
                    candidates.append(path)
        if candidates:
            # 常规与粗体、花体与符号分别匹配，保留各自命中的字体。
            limit = len(candidates)
        else:
            candidates = [fonts_dir / name for name in names]
        paths = _take_unique_fonts(candidates, seen, limit=limit)
        if not paths:
            return False

        generic: GenericFontFamily = (
            "emoji" if family == _FALLBACK_EMOJI_FAMILY else "sans-serif"
        )
        specs.append(_FontFamilySpec(family, paths, generic))
        return True

    if sys.platform == "win32":
        if not add(
            _PRIMARY_FONT_FAMILY, "msyhl.ttc", "msyh.ttc", "msyhbd.ttc", limit=3
        ):
            add(
                _PRIMARY_FONT_FAMILY,
                "simhei.ttf",
                "simsun.ttc",
                "Deng.ttf",
                "Dengb.ttf",
            )
        add(_FALLBACK_CJK_FAMILY, "malgun.ttf", "gulim.ttc")
        add(_FALLBACK_EMOJI_FAMILY, "seguiemj.ttf")
        add(_FALLBACK_SYMBOL_FAMILY, "seguisym.ttf", "cambria.ttc")
        add(_FALLBACK_EXT_FAMILY, "segoeui.ttf", "cambria.ttc", "arial.ttf")
    elif sys.platform == "darwin":
        add(
            _PRIMARY_FONT_FAMILY,
            "PingFang.ttc",
            "Hiragino Sans GB.ttc",
            "STHeiti Medium.ttc",
            "STHeiti Light.ttc",
            "/Library/Fonts/Arial Unicode.ttf",
        )
        add(_FALLBACK_CJK_FAMILY, "AppleSDGothicNeo.ttc")
        add(_FALLBACK_EMOJI_FAMILY, "Apple Color Emoji.ttc")
        add(
            _FALLBACK_SYMBOL_FAMILY,
            "Apple Symbols.ttf",
            "Supplemental/STIXTwoMath.otf",
            "Supplemental/STIXGeneral.otf",
            limit=2,
        )
        add(_FALLBACK_EXT_FAMILY, "HelveticaNeue.ttc", "Supplemental/Arial.ttf")
    else:
        noto_cjk = (
            "opentype/noto/NotoSansCJK-Regular.ttc",
            "noto-cjk/NotoSansCJK-Regular.ttc",
            "google-noto-cjk/NotoSansCJK-Regular.ttc",
        )
        add(
            _PRIMARY_FONT_FAMILY,
            *noto_cjk,
            "truetype/wqy/wqy-zenhei.ttc",
            "truetype/wqy/wqy-microhei.ttc",
            "wenquanyi/wqy-zenhei/wqy-zenhei.ttc",
            "truetype/droid/DroidSansFallbackFull.ttf",
            patterns=("sans-serif:lang=zh-cn", "sans-serif:lang=zh-cn:weight=bold"),
        )
        add(
            _FALLBACK_CJK_FAMILY,
            *noto_cjk,
            "truetype/nanum/NanumGothic.ttf",
            patterns=("sans-serif:lang=ko",),
        )
        add(
            _FALLBACK_EMOJI_FAMILY,
            "truetype/noto/NotoColorEmoji.ttf",
            "noto-emoji/NotoColorEmoji.ttf",
            "google-noto-emoji/NotoColorEmoji.ttf",
            "truetype/twemoji/TwemojiMozilla.ttf",
            patterns=("emoji",),
        )
        add(
            _FALLBACK_SYMBOL_FAMILY,
            "truetype/noto/NotoSansMath-Regular.ttf",
            "opentype/noto/NotoSansMath-Regular.ttf",
            "truetype/noto/NotoSansSymbols2-Regular.ttf",
            "opentype/noto/NotoSansSymbols2-Regular.ttf",
            "truetype/ancient-scripts/Symbola_hint.ttf",
            "truetype/ancient-scripts/Symbola.ttf",
            "truetype/dejavu/DejaVuSans.ttf",
            patterns=(":charset=1d509", ":charset=273f"),
            limit=2,
        )
        add(
            _FALLBACK_EXT_FAMILY,
            "truetype/dejavu/DejaVuSans.ttf",
            "truetype/liberation/LiberationSans-Regular.ttf",
            "truetype/noto/NotoSans-Regular.ttf",
            patterns=("sans-serif:charset=1d00",),
        )
    return specs


def _load_font_resources(
    font_specs: Sequence[_FontFamilySpec],
) -> tuple[list[FontResource], list[str]]:
    """按分层字体规格读取字节并注册对应字体族，返回成功加载的资源与有效族名列表。"""
    resources: list[FontResource] = []
    loaded_families: list[str] = []
    for spec in font_specs:
        loaded_any = False
        for path in spec.paths:
            try:
                data = path.read_bytes()
            except OSError as exc:
                logger.warning(f"读取字体文件 {path} 失败，已跳过: {exc!r}")
                continue
            if not data:
                logger.warning(f"字体文件 {path} 为空，已跳过")
                continue
            resources.append(
                FontResource(
                    data=data,
                    name=spec.family,
                    generic_family=spec.generic_family,
                )
            )
            loaded_any = True
        if loaded_any:
            loaded_families.append(spec.family)
    return resources, loaded_families


class SteamCardRenderer:
    """进程级共享的 Takumi 渲染器封装。

    初始化时一次性注册字体与静态 UI 图标字节，并在异步调用时经
    ``asyncio.to_thread`` 卸载同步原生渲染，避免阻塞事件循环。
    """

    def __init__(self) -> None:
        font_specs = _discover_system_font_specs()
        fonts, loaded_families = _load_font_resources(font_specs)
        if _PRIMARY_FONT_FAMILY not in loaded_families:
            logger.warning(
                "未找到可用系统中文字体，中文可能显示异常；Linux 请安装中文字体（如 fonts-noto-cjk）"
            )
        self._font_families = [*loaded_families, "sans-serif"]
        if _FALLBACK_EMOJI_FAMILY in loaded_families:
            self._font_families.append("emoji")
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
        device_pixel_ratio: float = 2.0,
    ) -> bytes:
        # takumi-py 的 width 参数按物理像素截断，需乘以 DPR 与缩放后的逻辑布局对齐。
        return self._templates.render(
            template_name,
            context,
            stylesheets=[STYLESHEET_TEXT],
            width=round(width * device_pixel_ratio),
            height=None,
            device_pixel_ratio=device_pixel_ratio,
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
        *,
        collapse_non_gaming: bool = False,
    ) -> bytes:
        """渲染群/频道 Steam 好友状态总览卡片并返回 PNG 字节。"""
        dynamic_images: list[ImageResource] = [
            ImageResource(src="img://parent", data=parent_avatar, cache="none")
        ]

        gaming_items: list[FriendStatusItem] = []
        online_items: list[FriendStatusItem] = []
        offline_items: list[FriendStatusItem] = []

        for item in friends:
            if item.game_name is not None:
                gaming_items.append(item)
            elif item.personastate != 0:
                online_items.append(item)
            else:
                offline_items.append(item)

        gaming_items.sort(
            key=lambda x: ((x.game_name or "").casefold(), x.name.casefold())
        )
        # 贴近 Steam 客户端：在线组内活跃状态排前，离开（3）与打盹（4）排在末尾
        online_items.sort(
            key=lambda x: (
                1 if x.personastate in (3, 4) else 0,
                x.personastate,
                x.name.casefold(),
            )
        )
        offline_items.sort(key=lambda x: x.name.casefold())

        def build_rows(
            items: list[FriendStatusItem], *, gaming_layout: bool
        ) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for item in items:
                idx = len(dynamic_images)
                if item.avatar:
                    avatar_src = f"img://avatar-{idx}"
                    dynamic_images.append(
                        ImageResource(src=avatar_src, data=item.avatar, cache="none")
                    )
                else:
                    avatar_src = "asset://unknown_avatar.jpg"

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

                is_away_state = item.personastate in (3, 4)
                badge_src: str | None = None
                badge_away = False
                if item.personastate == 2:
                    badge_src = "asset://busy.png"
                elif item.personastate == 4:
                    badge_src = (
                        "asset://zzz_gaming.png"
                        if gaming_layout
                        else "asset://zzz_online.png"
                    )
                    badge_away = not gaming_layout

                if gaming_layout:
                    style, detail_text = "gaming", item.game_name or item.status
                elif is_away_state:
                    style, detail_text = "away", item.status
                elif item.personastate != 0:
                    style, detail_text = "online", item.status
                else:
                    style, detail_text = "offline", item.status

                accent_bar_class = None if style == "offline" else f"accent-bar-{style}"
                accent_bar_dashed = accent_bar_class is not None and is_away_state
                rich_presence = (
                    cleaned
                    if gaming_layout
                    and item.rich_presence
                    and (cleaned := " ".join(item.rich_presence.split()))
                    else None
                )

                rows.append(
                    {
                        "gaming_layout": gaming_layout,
                        "has_rich_presence": rich_presence is not None,
                        "avatar_src": avatar_src,
                        "avatar_frame_src": frame_src,
                        "game_icon_src": game_icon_src,
                        "badge_src": badge_src,
                        "badge_away": badge_away,
                        "accent_bar_class": accent_bar_class,
                        "accent_bar_dashed": accent_bar_dashed,
                        "name_class": f"name-{style}",
                        "detail_class": f"detail-{style}",
                        "display_name": item.name,
                        "detail_text": detail_text,
                        "rich_presence": rich_presence,
                    }
                )
            return rows

        sections = [
            {
                "kind": kind,
                "title": title,
                "count_text": None if gaming_layout else f"({len(items)})",
                "collapsed": collapse_non_gaming and not gaming_layout,
                "rows": (
                    []
                    if collapse_non_gaming and not gaming_layout
                    else build_rows(items, gaming_layout=gaming_layout)
                ),
            }
            for kind, title, items, gaming_layout in (
                ("gaming", "游戏中", gaming_items, True),
                ("online", "在线好友", online_items, False),
                ("offline", "离线", offline_items, False),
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

    async def render_player_profile(self, profile: PlayerProfile) -> bytes:
        """按 Steam 官方主页双栏样式（profilev2.css）渲染个人主页卡片并返回 PNG 字节。"""
        dynamic_images: list[ImageResource] = []
        if profile.avatar:
            avatar_src = "img://profile-avatar"
            dynamic_images.append(
                ImageResource(src=avatar_src, data=profile.avatar, cache="none")
            )
        else:
            avatar_src = "asset://unknown_avatar.jpg"

        avatar_frame_src: str | None = None
        if profile.avatar_frame is not None:
            avatar_frame_src = "img://profile-avatar-frame"
            dynamic_images.append(
                ImageResource(
                    src=avatar_frame_src, data=profile.avatar_frame, cache="none"
                )
            )

        has_bg = profile.background is not None
        if profile.background is not None:
            background_src = "img://profile-bg"
            dynamic_images.append(
                ImageResource(src=background_src, data=profile.background, cache="none")
            )
        else:
            background_src = "asset://bg_dots.png"

        flag_src: str | None = None
        if profile.flag_image is not None:
            flag_src = "img://profile-flag"
            dynamic_images.append(
                ImageResource(src=flag_src, data=profile.flag_image, cache="none")
            )

        fav_badge_ctx: dict[str, str] | None = None
        if profile.favorite_badge is not None:
            fav_src = "img://profile-fav-badge"
            dynamic_images.append(
                ImageResource(
                    src=fav_src, data=profile.favorite_badge.icon, cache="none"
                )
            )
            fav_badge_ctx = {
                "icon_src": fav_src,
                "name": profile.favorite_badge.name,
                "xp": profile.favorite_badge.xp,
            }

        award_srcs: list[str] = []
        for idx, data in enumerate(profile.award_icons[:4]):
            src = f"img://profile-award-{idx}"
            dynamic_images.append(ImageResource(src=src, data=data, cache="none"))
            award_srcs.append(src)

        badge_srcs: list[str] = []
        for idx, data in enumerate(profile.badge_icons[:4]):
            src = f"img://profile-badge-{idx}"
            dynamic_images.append(ImageResource(src=src, data=data, cache="none"))
            badge_srcs.append(src)

        primary_group_ctx: dict[str, str | None] | None = None
        if profile.primary_group is not None:
            group_avatar_src: str | None = None
            if profile.primary_group.avatar is not None:
                group_avatar_src = "img://profile-group-avatar"
                dynamic_images.append(
                    ImageResource(
                        src=group_avatar_src,
                        data=profile.primary_group.avatar,
                        cache="none",
                    )
                )
            primary_group_ctx = {
                "name": profile.primary_group.name,
                "member_count": profile.primary_group.member_count,
                "avatar_src": group_avatar_src,
            }

        games: list[dict[str, Any]] = []
        for g_idx, game in enumerate(profile.games[:3]):
            header_src = f"img://header-{g_idx}"
            dynamic_images.append(
                ImageResource(src=header_src, data=game.game_image, cache="none")
            )
            ach_srcs: list[str] = []
            for a_idx, ach in enumerate(
                game.achievements[:PROFILE_MAX_ACHIEVEMENT_ICONS]
            ):
                ach_src = f"img://ach-{g_idx}-{a_idx}"
                dynamic_images.append(
                    ImageResource(src=ach_src, data=ach.image, cache="none")
                )
                ach_srcs.append(ach_src)

            completed = game.completed_achievements
            total = game.total_achievements
            if completed is not None and total is not None and total > 0:
                has_achievements = True
                percent = min(100.0, round(completed * 100.0 / total, 1))
                overflow_count = max(0, completed - len(ach_srcs)) if ach_srcs else 0
            else:
                has_achievements = False
                percent = 0.0
                overflow_count = 0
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
                    "rare_text": game.rare_achievements_text,
                    "is_perfect": game.is_perfect,
                    "overflow_count": overflow_count,
                    "achievement_srcs": ach_srcs,
                }
            )

        theme = _resolve_profile_theme(profile.theme_id)
        if profile.status_kind == "in-game":
            status_cls = "status-ingame"
            avatar_border_bg = "linear-gradient(to bottom, #8ebe56 5%, #658d39 95%)"
        elif profile.status_kind == "online":
            status_cls = "status-online"
            avatar_border_bg = "linear-gradient(to bottom, #53a4c4 5%, #458097 95%)"
        else:
            status_cls = "status-offline"
            avatar_border_bg = "linear-gradient(to bottom, #6a6a6a 5%, #555555 95%)"

        context = {
            "has_bg": has_bg,
            "background_src": background_src,
            "theme": theme,
            "avatar_src": avatar_src,
            "avatar_frame_src": avatar_frame_src,
            "avatar_border_bg": avatar_border_bg,
            "player_name": profile.player_name,
            "location": profile.location,
            "flag_src": flag_src,
            "description": profile.description,
            "level": profile.level,
            "level_ring_color": (
                _level_ring_color(profile.level)
                if profile.level is not None
                else "#9b9b9b"
            ),
            "favorite_badge": fav_badge_ctx,
            "status_cls": status_cls,
            "status_text": profile.status_text,
            "status_game_name": profile.status_game_name,
            "awards_count": profile.awards_count,
            "award_srcs": award_srcs,
            "badges_count": profile.badges_count,
            "badge_srcs": badge_srcs,
            "count_links": [
                {"label": item.label, "count": item.count}
                for item in profile.count_links
            ],
            "groups_count": profile.groups_count,
            "primary_group": primary_group_ctx,
            "recent_2_week_play_time": profile.recent_2_week_play_time,
            "games": games,
            "is_private": profile.is_private,
        }
        return await asyncio.to_thread(
            self._render_sync,
            "player_status.html",
            context,
            width=PROFILE_CARD_WIDTH,
            dynamic_images=dynamic_images,
            device_pixel_ratio=1.5,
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
            device_pixel_ratio=1.0,
        )

    async def render_store_game(
        self,
        card: StoreGameCardData,
        *,
        now: int | None = None,
    ) -> bytes:
        """渲染 Steam 商店游戏详情卡片（支持可选 ITAD 史低曲线与本群拥有者）并返回 2x PNG。"""
        now_ts = int(time.time()) if now is None else now
        detail = card.detail
        dynamic_images: list[ImageResource] = []

        if card.header is not None:
            header_src = "img://store-header"
            dynamic_images.append(
                ImageResource(src=header_src, data=card.header, cache="none")
            )
        else:
            header_src = "asset://default_header_image.jpg"

        # 价格通栏文案与色系
        show_discount = False
        if detail.coming_soon and not detail.final_price:
            price_text, price_class = "即将推出", "store-price-coming"
        elif detail.is_free:
            price_text, price_class = "免费开玩", "store-price-free"
        elif detail.final_price:
            price_text = detail.final_price
            show_discount = detail.discount_percent > 0
            price_class = "store-price-sale" if show_discount else ""
        else:
            price_text, price_class = "暂无国区定价", "store-price-muted"

        # 史低徽章（新史低 / 平史低）
        history = detail.price_history
        current_yuan = (
            detail.final_price_cents / 100.0
            if detail.final_price_cents is not None
            else None
        )
        regular_yuan = (
            detail.initial_price_cents / 100.0
            if detail.initial_price_cents is not None
            else current_yuan
        )
        hist_badge: str | None = None
        hist_badge_new = False
        if (
            not detail.is_free
            and not detail.coming_soon
            and history is not None
            and history.lowest_price is not None
            and current_yuan is not None
            and current_yuan > 0
        ):
            if current_yuan < history.lowest_price - 0.01:
                hist_badge = "新史低"
                hist_badge_new = True
            elif (
                abs(current_yuan - history.lowest_price) <= 0.01
                and detail.discount_percent > 0
            ):
                hist_badge = "平史低"

        # 特惠剩余时间
        discount_end: str | None = None
        if (
            show_discount
            and detail.discount_end_timestamp is not None
            and detail.discount_end_timestamp > now_ts
        ):
            remaining = detail.discount_end_timestamp - now_ts
            prefix = "剩余" if hist_badge else "特惠剩余"
            if remaining >= 86400:
                days = math.ceil(remaining / 86400)
                discount_end = f"{prefix} {days} 天"
            else:
                hours = max(1, int(remaining // 3600))
                discount_end = f"{prefix} {hours} 小时"

        # 2~3 格等宽指标卡：当前在线 / 总好评 / 国区史低（无史低降级简中评测，均无仅排 2 格）
        metrics: list[dict[str, str]] = [
            {
                "value": (
                    f"{detail.current_players:,}"
                    if detail.current_players is not None
                    else "暂无"
                ),
                "value_class": (
                    "store-metric-value-online"
                    if detail.current_players is not None
                    else "store-metric-value-muted"
                ),
                "label": "当前在线",
            },
            {
                "value": (
                    f"{detail.review_percent}%"
                    if detail.review_percent is not None
                    else "暂无"
                ),
                "value_class": (
                    "store-metric-value-pos"
                    if detail.review_percent is not None
                    else "store-metric-value-muted"
                ),
                "label": (
                    f"{detail.review_label or '全部评测'} · {_format_review_count(detail.review_count)}"
                    if detail.review_count is not None
                    else "全部评测"
                ),
            },
        ]
        if history is not None and history.lowest_price is not None:
            effective_lowest = (
                current_yuan
                if hist_badge_new and current_yuan is not None
                else history.lowest_price
            )
            effective_lowest_ts = now_ts if hist_badge_new else history.lowest_timestamp

            hist_label = "国区史低"
            if effective_lowest_ts is not None:
                ym = (
                    datetime.fromtimestamp(effective_lowest_ts, tz=UTC)
                    .astimezone()
                    .strftime("%Y-%m")
                )
                hist_label = f"国区史低 · {ym}"
            metrics.append(
                {
                    "value": f"¥{effective_lowest:.2f}",
                    "value_class": "store-metric-value-hist",
                    "label": hist_label,
                }
            )
        elif (
            detail.schinese_review_percent is not None
            and detail.schinese_review_count is not None
        ):
            metrics.append(
                {
                    "value": f"{detail.schinese_review_percent}%",
                    "value_class": "store-metric-value-pos",
                    "label": f"简中评测 · {_format_review_count(detail.schinese_review_count)}",
                }
            )

        # 可选近 1 年国区价格阶梯折线图 SVG
        chart_src: str | None = None
        chart_x_labels: list[str] = []
        chart_legend = ""
        if history is not None:
            chart_built = build_price_chart_svg(
                history,
                current_price=current_yuan,
                regular_price=regular_yuan,
                now=now_ts,
            )
            if chart_built is not None:
                chart_svg, chart_x_labels, chart_legend = chart_built
                chart_src = "img://store-price-chart"
                dynamic_images.append(
                    ImageResource(src=chart_src, data=chart_svg, cache="none")
                )

        # 本群拥有者头像与官方头像框
        serialized_owners: list[dict[str, str | None]] = []
        for idx, owner in enumerate(card.owners):
            avatar_src = f"img://store-owner-av-{idx}"
            dynamic_images.append(
                ImageResource(src=avatar_src, data=owner.avatar, cache="none")
            )
            frame_src: str | None = None
            if owner.avatar_frame is not None:
                frame_src = f"img://store-owner-fr-{idx}"
                dynamic_images.append(
                    ImageResource(src=frame_src, data=owner.avatar_frame, cache="none")
                )
            serialized_owners.append(
                {
                    "avatar_src": avatar_src,
                    "frame_src": frame_src,
                    "name": owner.name,
                }
            )

        context = {
            "header_src": header_src,
            "price_text": price_text,
            "price_class": price_class,
            "discount_percent": detail.discount_percent if show_discount else 0,
            "initial_price": detail.initial_price if show_discount else None,
            "hist_badge": hist_badge,
            "hist_badge_new": hist_badge_new,
            "discount_end": discount_end,
            "name": detail.name,
            "developer": detail.developer,
            "release_date": detail.release_date,
            "supports_schinese": detail.supports_schinese,
            "cn_label": (
                None
                if detail.supports_schinese is None
                else ("支持简中" if detail.supports_schinese else "无简中")
            ),
            "features": list(detail.features),
            "genres": list(detail.genres),
            "metrics": metrics,
            "chart_src": chart_src,
            "chart_x_labels": chart_x_labels,
            "chart_legend": chart_legend,
            "short_desc": detail.short_description,
            "owners": serialized_owners,
            "total_owners": card.total_owners,
            "owners_overflow": card.total_owners > len(serialized_owners),
        }
        return await asyncio.to_thread(
            self._render_sync,
            "store_game.html",
            context,
            width=STORE_GAME_CARD_WIDTH,
            dynamic_images=dynamic_images,
            device_pixel_ratio=2.0,
        )
