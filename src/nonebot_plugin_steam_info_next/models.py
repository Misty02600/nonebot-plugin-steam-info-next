"""插件持久化模型、Steam 领域数据与渲染数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import msgspec


class BindRecord(msgspec.Struct, omit_defaults=True, forbid_unknown_fields=True):
    """单个场景内一条 Steam 账号绑定记录；user_ref 为 None 表示独立监听号。"""

    steam_id: str
    user_ref: str | None = None


class SceneConfig(msgspec.Struct, omit_defaults=True, forbid_unknown_fields=True):
    """单个群或文字频道的配置。"""

    enabled: bool = True
    owned_games_enabled: bool = True
    binds: list[BindRecord] = msgspec.field(default_factory=list)
    ignored_games: list[str] = msgspec.field(default_factory=list)


class SceneDataStore(msgspec.Struct, forbid_unknown_fields=True):
    """以规范 SceneRef 编码为键的配置根对象；旧版数据需离线转换。"""

    version: int = 2
    scenes: dict[str, SceneConfig] = msgspec.field(default_factory=dict)


class OwnedGamesDataStore(msgspec.Struct, forbid_unknown_fields=True):
    """按 Steam ID 持久化的已拥有游戏 AppID 基线集合。"""

    version: int = 1
    owned: dict[str, list[str]] = msgspec.field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PlayerSummary:
    """Steam Web API 返回的玩家摘要精简视图。"""

    steam_id: str
    persona_name: str
    avatar_full: str
    avatar_hash: str
    persona_state: int
    last_logoff: int | None = None
    game_name: str | None = None
    game_id: str | None = None


@dataclass(frozen=True, slots=True)
class TrackedPlayer:
    """带游戏开始与停玩时间戳的玩家状态快照。"""

    summary: PlayerSummary
    game_start_time: int | None = None
    game_end_time: int | None = None


@dataclass(frozen=True, slots=True)
class PlayChange:
    """单名玩家在两轮轮询之间的游玩状态变化。"""

    kind: Literal["start", "stop", "change"]
    current: TrackedPlayer
    previous: TrackedPlayer


@dataclass(slots=True)
class AchievementItem:
    """个人主页近期游戏中的单条成就展示数据。"""

    name: str
    image: bytes


@dataclass(slots=True)
class RecentGame:
    """个人主页中的单条近期游玩记录。"""

    game_name: str
    game_image: bytes
    play_time: str
    last_played: str
    achievements: list[AchievementItem] = field(default_factory=list)
    completed_achievements: int | None = None
    total_achievements: int | None = None


@dataclass(slots=True)
class PlayerProfile:
    """Steam 个人主页抓取与渲染数据结构。"""

    player_name: str
    description: str
    avatar: bytes
    background: bytes | None = None
    recent_2_week_play_time: str | None = None
    games: list[RecentGame] = field(default_factory=list)


@dataclass(slots=True)
class FriendStatusItem:
    """好友状态列表卡片中的单行渲染数据。"""

    steam_id: str
    avatar: bytes
    name: str
    status: str
    personastate: int
    avatar_frame: bytes | None = None
    game_icon: bytes | None = None
    game_name: str | None = None


@dataclass(slots=True)
class PlayChangeItem:
    """播报卡片中的单条玩家游玩状态变化数据。"""

    kind: Literal["start", "change", "stop"]
    avatar: bytes
    friend_name: str
    game_name: str
    status_label: str
    avatar_frame: bytes | None = None
    game_background: bytes | None = None


@dataclass(frozen=True, slots=True)
class OwnedGame:
    """GetOwnedGames 返回的单条已拥有游戏条目。"""

    app_id: str
    name: str
    playtime_forever: int = 0


@dataclass(frozen=True, slots=True)
class StoreAppInfo:
    """Steam 商店 appdetails 返回的应用类型、中文名称与国区价格摘要。"""

    app_id: str
    app_type: str | None = None
    name: str | None = None
    is_free: bool = False
    discount_percent: int = 0
    initial_price: str | None = None
    final_price: str | None = None


@dataclass(slots=True)
class OwnedGameEntry:
    """新游戏入库卡片中的单条游戏展示数据。"""

    app_id: str
    name: str
    header: bytes | None = None
    is_free: bool = False
    discount_percent: int = 0
    initial_price: str | None = None
    final_price: str | None = None


@dataclass(slots=True)
class OwnedGamesCardItem:
    """新游戏入库播报卡片中的单名玩家条目。"""

    avatar: bytes
    friend_name: str
    games: list[OwnedGameEntry]
    avatar_frame: bytes | None = None


@dataclass(slots=True)
class PlaytimeWallTile:
    """游玩时长拼图墙中的单块游戏封面网格定位与展示数据。"""

    app_id: str
    name: str
    playtime_forever: int
    row: int
    col: int
    span: int
    cover: bytes | None = None
    is_perfect: bool = False


@dataclass(slots=True)
class PlaytimeWallData:
    """Steam 游玩时长拼图墙的完整渲染数据结构。"""

    player_name: str
    avatar: bytes
    total_games: int
    total_playtime_minutes: int
    grid_cols: int
    grid_rows: int
    tiles: list[PlaytimeWallTile]
    avatar_frame: bytes | None = None
