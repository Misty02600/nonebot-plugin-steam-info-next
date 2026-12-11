"""零框架、零 I/O 的 Steam 通用纯函数工具。"""

from __future__ import annotations

import calendar
import time

STEAM_ID_OFFSET = 76561197960265728
_MAX_ACCOUNT_ID = (1 << 32) - 1


def parse_steam_id(raw: str) -> str | None:
    """将 32 位好友代码或 64 位个人 Steam ID 统一解析为 64 位字符串。"""
    cleaned = raw.strip()
    if not (cleaned.isascii() and cleaned.isdecimal()):
        return None
    value = int(cleaned)
    if 1 <= value <= _MAX_ACCOUNT_ID:
        return str(value + STEAM_ID_OFFSET)
    if STEAM_ID_OFFSET < value <= STEAM_ID_OFFSET + _MAX_ACCOUNT_ID:
        return cleaned
    return None


def to_friend_code(steam_id: str) -> str:
    """将 64 位 Steam ID 转换为短好友代码字符串。"""
    return str(int(steam_id) - STEAM_ID_OFFSET)


def format_duration(seconds: float) -> str:
    """将游玩持续秒数格式化为中文小时/分钟文本。"""
    total_seconds = max(0.0, seconds)
    hours = int(total_seconds // 3600)
    minutes = int((total_seconds % 3600) // 60)
    return f"{hours} 小时 {minutes} 分钟" if hours > 0 else f"{minutes} 分钟"


def format_offline_status(last_logoff: int | None, *, now: int | None = None) -> str:
    """将 Steam 上次离线时间戳格式化为中文相对时间。"""
    if not last_logoff:
        return "离线"
    current = calendar.timegm(time.gmtime()) if now is None else now
    elapsed = max(0, current - last_logoff)
    if elapsed < 60:
        return "上次在线 刚刚"
    if elapsed < 3600:
        return f"上次在线 {elapsed // 60} 分钟前"
    if elapsed < 86400:
        return f"上次在线 {elapsed // 3600} 小时前"
    if elapsed < 2592000:
        return f"上次在线 {elapsed // 86400} 天前"
    if elapsed < 31536000:
        return f"上次在线 {elapsed // 2592000} 个月前"
    return f"上次在线 {elapsed // 31536000} 年前"


def resolve_player_status(
    persona_state: int,
    game_name: str | None,
    last_logoff: int | None,
) -> str:
    """根据 Steam 在线状态码与当前游戏名计算卡片展示状态。"""
    if persona_state == 0:
        return format_offline_status(last_logoff)
    if persona_state in (1, 2, 4):
        return game_name if game_name is not None else "在线"
    if persona_state == 3:
        return game_name if game_name is not None else "离开"
    if persona_state in (5, 6):
        return "在线"
    return "未知"
