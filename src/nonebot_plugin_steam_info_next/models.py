"""插件持久化模型、Steam 领域数据与渲染数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import msgspec


class BindRecord(msgspec.Struct, omit_defaults=True, forbid_unknown_fields=True):
    """单个场景内一条 Steam 账号绑定记录。"""

    steam_id: str
    user_ref: str


class SceneConfig(msgspec.Struct, omit_defaults=True, forbid_unknown_fields=True):
    """单个群或文字频道的配置。"""

    play_enabled: bool = True
    library_enabled: bool = True
    parent_scene_ref: str | None = None
    binds: list[BindRecord] = msgspec.field(default_factory=list)
    ignored_games: list[str] = msgspec.field(default_factory=list)


class SceneDataStore(msgspec.Struct, forbid_unknown_fields=True):
    """以规范 SceneRef 编码为键的配置根对象。"""

    version: int = 1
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
    """带游戏开始时间戳的玩家状态快照。"""

    summary: PlayerSummary
    game_start_time: int | None = None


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
class ProfileBadge:
    """个人主页顶部展示的最喜爱徽章数据。"""

    name: str
    xp: str
    icon: bytes


@dataclass(frozen=True, slots=True)
class ProfileCountLink:
    """个人主页右侧栏中的单条统计计数项（如游戏、库存、截图、评测）。"""

    label: str
    count: str | None = None


@dataclass(slots=True)
class ProfilePrimaryGroup:
    """个人主页右侧栏底部的主群组展示卡片数据。"""

    name: str
    member_count: str
    avatar: bytes | None = None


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
    rare_achievements_text: str | None = None
    is_perfect: bool = False


@dataclass(slots=True)
class PlayerProfile:
    """Steam 个人主页抓取与渲染数据结构。"""

    player_name: str
    description: str
    avatar: bytes
    avatar_frame: bytes | None = None
    background: bytes | None = None
    theme_id: str = "DefaultTheme"
    location: str | None = None
    flag_image: bytes | None = None
    level: int | None = None
    favorite_badge: ProfileBadge | None = None
    status_kind: Literal["online", "in-game", "offline"] = "offline"
    status_text: str = "当前离线"
    status_game_name: str | None = None
    awards_count: str | None = None
    award_icons: list[bytes] = field(default_factory=list)
    badges_count: str | None = None
    badge_icons: list[bytes] = field(default_factory=list)
    count_links: list[ProfileCountLink] = field(default_factory=list)
    groups_count: str | None = None
    primary_group: ProfilePrimaryGroup | None = None
    recent_2_week_play_time: str | None = None
    games: list[RecentGame] = field(default_factory=list)
    is_private: bool = False


@dataclass(frozen=True, slots=True)
class InGamePresence:
    """Steam 社区 miniprofile 返回的游戏官方中文名与 Rich Presence 详细状态。"""

    game_name: str | None = None
    rich_presence: str | None = None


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
    rich_presence: str | None = None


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


@dataclass(frozen=True, slots=True)
class PriceHistoryPoint:
    """ITAD 历史价格走势中的单个国区时间-价格点（人民币元）。"""

    timestamp: int
    price: float


@dataclass(frozen=True, slots=True)
class StorePriceHistory:
    """可选 ITAD 国区史低与近 1 年价格变动数据。"""

    lowest_price: float | None = None
    lowest_timestamp: int | None = None
    regular_price: float | None = None
    points: tuple[PriceHistoryPoint, ...] = ()


@dataclass(frozen=True, slots=True)
class StoreGameDetail:
    """Steam 商店游戏详情卡片的聚合元数据（appdetails + Browse + 在线 + 可选 ITAD）。"""

    app_id: str
    name: str
    developer: str | None = None
    release_date: str | None = None
    coming_soon: bool = False
    is_free: bool = False
    discount_percent: int = 0
    initial_price: str | None = None
    final_price: str | None = None
    initial_price_cents: int | None = None
    final_price_cents: int | None = None
    discount_end_timestamp: int | None = None
    supports_schinese: bool | None = None
    features: tuple[str, ...] = ()
    genres: tuple[str, ...] = ()
    short_description: str = ""
    current_players: int | None = None
    review_percent: int | None = None
    review_count: int | None = None
    review_label: str | None = None
    schinese_review_percent: int | None = None
    schinese_review_count: int | None = None
    price_history: StorePriceHistory | None = None


@dataclass(slots=True)
class StoreGameOwnerItem:
    """商店卡片底部「本群拥有此游戏」栏中的单名群友展示数据。"""

    name: str
    avatar: bytes
    avatar_frame: bytes | None = None


@dataclass(slots=True)
class StoreGameCardData:
    """Steam 商店游戏详情卡片的完整渲染数据。"""

    detail: StoreGameDetail
    header: bytes | None = None
    owners: list[StoreGameOwnerItem] = field(default_factory=list)
    total_owners: int = 0
