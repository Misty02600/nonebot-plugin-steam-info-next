"""Steam 状态快照比对、播报文案拼装与跨入口卡片数据组装。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Collection, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from .models import (
    FriendStatusItem,
    OwnedGame,
    OwnedGameEntry,
    OwnedGamesCardItem,
    PlayChange,
    PlayChangeItem,
    PlayerSummary,
    PlaytimeWallData,
    PlaytimeWallTile,
    StoreAppInfo,
    StoreGameCardData,
    StoreGameOwnerItem,
    TrackedPlayer,
)
from .utils import format_duration, resolve_player_status

if TYPE_CHECKING:
    from .infra.steam_client import SteamAPIClient
    from .infra.storage import OwnedGamesStore

WALL_GRID_COLS = 24
MAX_WALL_GAMES = 80
MAX_STORE_OWNERS_DISPLAY = 12


class SteamInfoState:
    """玩家游玩状态快照（纯内存，按 Steam ID 索引）。"""

    def __init__(self, *, stop_confirm_count: int = 2) -> None:
        if stop_confirm_count < 1:
            raise ValueError("stop_confirm_count 必须大于等于 1")
        self._stop_confirm_count = stop_confirm_count
        self._players: dict[str, TrackedPlayer] = {}
        # steam_id -> (连续未上报游戏的次数, 首次缺失时的时间戳)
        self._pending_stops: dict[str, tuple[int, int]] = {}

    def prune(self, active_ids: Collection[str]) -> None:
        """移除不再属于活跃跟踪范围的玩家快照与停玩防抖计数。"""
        active = set(active_ids)
        self._players = {
            sid: tracked for sid, tracked in self._players.items() if sid in active
        }
        self._pending_stops = {
            sid: pending
            for sid, pending in self._pending_stops.items()
            if sid in active
        }

    def update(
        self,
        players: Sequence[PlayerSummary],
        *,
        active_ids: set[str] | None = None,
        now: int | None = None,
    ) -> None:
        """写入最新玩家状态，维护游戏开始时间与停玩连续确认防抖。

        当传入 ``active_ids`` 时，不在本次返回结果中但仍在跟踪名单里的玩家会保留原快照，
        避免分批接口部分失败时误判离线或丢失开始时间。
        """
        if not players:
            return

        timestamp = int(time.time()) if now is None else now
        next_players: dict[str, TrackedPlayer] = {}
        next_pending_stops: dict[str, tuple[int, int]] = {}

        if active_ids is not None:
            for steam_id, tracked in self._players.items():
                if steam_id in active_ids:
                    next_players[steam_id] = tracked
                    if steam_id in self._pending_stops:
                        next_pending_stops[steam_id] = self._pending_stops[steam_id]

        for summary in players:
            steam_id = summary.steam_id
            old = self._players.get(steam_id)
            new_game = summary.game_name

            if new_game is None:
                game_end_time: int | None = None
                # 仅对原本在玩的玩家累计停玩缺失次数，未达阈值前沿用旧快照以防抖。
                if old is not None and old.summary.game_name is not None:
                    prev_misses, first_miss_ts = self._pending_stops.get(
                        steam_id, (0, timestamp)
                    )
                    misses = prev_misses + 1
                    if misses < self._stop_confirm_count:
                        next_players[steam_id] = old
                        next_pending_stops[steam_id] = (misses, first_miss_ts)
                        continue
                    game_end_time = first_miss_ts
                next_pending_stops.pop(steam_id, None)
                next_players[steam_id] = TrackedPlayer(
                    summary=summary,
                    game_start_time=None,
                    game_end_time=game_end_time,
                )
                continue

            next_pending_stops.pop(steam_id, None)
            if old is None or old.summary.game_name != new_game:
                start_time = timestamp
            else:
                start_time = old.game_start_time

            next_players[steam_id] = TrackedPlayer(
                summary=summary,
                game_start_time=start_time,
            )

        self._players = next_players
        self._pending_stops = next_pending_stops

    def get_players(self, steam_ids: Sequence[str]) -> list[TrackedPlayer]:
        """按指定 Steam ID 列表返回当前已缓存的玩家快照。"""
        return [
            self._players[steam_id]
            for steam_id in steam_ids
            if steam_id in self._players
        ]

    @staticmethod
    def compare(
        old_players: Sequence[TrackedPlayer],
        new_players: Sequence[TrackedPlayer],
    ) -> list[PlayChange]:
        """比对新旧玩家快照，返回开始、停止或切换游戏的变更列表。"""
        old_by_id = {item.summary.steam_id: item for item in old_players}
        changes: list[PlayChange] = []

        for current in new_players:
            previous = old_by_id.get(current.summary.steam_id)
            if previous is None:
                continue
            new_game = current.summary.game_name
            old_game = previous.summary.game_name
            if new_game == old_game:
                continue
            if new_game is not None and old_game is not None:
                kind = "change"
            elif old_game is not None:
                kind = "stop"
            else:
                kind = "start"
            changes.append(PlayChange(kind=kind, current=current, previous=previous))
        return changes


def filter_ignored_games(
    players: Sequence[TrackedPlayer],
    ignored_games: Sequence[str],
) -> list[TrackedPlayer]:
    """将命中忽略名单的玩家快照视为未在游玩，用于按场景过滤自动播报。"""
    ignored = {
        cleaned.casefold()
        for item in ignored_games
        if (cleaned := " ".join(item.split()))
    }
    if not ignored:
        return list(players)

    filtered: list[TrackedPlayer] = []
    for player in players:
        game_name = " ".join((player.summary.game_name or "").split()).casefold()
        game_id = " ".join((player.summary.game_id or "").split()).casefold()
        if (game_name and game_name in ignored) or (game_id and game_id in ignored):
            filtered.append(
                TrackedPlayer(
                    summary=replace(player.summary, game_name=None, game_id=None),
                    game_start_time=None,
                    game_end_time=player.game_end_time,
                )
            )
        else:
            filtered.append(player)
    return filtered


def format_play_changes(
    changes: Sequence[PlayChange],
    *,
    now: float | None = None,
) -> str:
    """将游玩状态变化条目格式化为多行中文播报文本。"""
    current_ts = time.time() if now is None else now
    lines: list[str] = []
    for change in changes:
        player = change.current.summary
        old_player = change.previous.summary
        if change.kind == "start":
            lines.append(f"{player.persona_name} 开始玩 {player.game_name or ''} 了")
            continue

        if change.kind == "change":
            duration = format_duration(
                current_ts - (change.previous.game_start_time or 0)
            )
            lines.append(
                f"{player.persona_name} 玩了 {duration} "
                f"{old_player.game_name or ''} 后，开始玩 {player.game_name or ''} 了"
            )
        else:
            end_ts = (
                change.current.game_end_time
                if change.current.game_end_time is not None
                else current_ts
            )
            duration = format_duration(end_ts - (change.previous.game_start_time or 0))
            lines.append(
                f"{player.persona_name} 玩了 {duration} {old_player.game_name or ''} 后不玩了"
            )
    return "\n".join(lines)


async def build_friend_status_items(
    players: Sequence[PlayerSummary],
    client: SteamAPIClient,
) -> list[FriendStatusItem]:
    """并发拉取玩家头像、头像框与游戏图标，组装好友状态卡片行数据。"""

    async def _build_one(player: PlayerSummary) -> FriendStatusItem:
        avatar_task = client.fetch_avatar(player)
        frame_task = client.fetch_avatar_frame(player.steam_id)
        if player.game_id is not None:
            avatar, avatar_frame, game_icon = await asyncio.gather(
                avatar_task,
                frame_task,
                client.fetch_game_icon(player.game_id),
            )
        else:
            avatar, avatar_frame = await asyncio.gather(avatar_task, frame_task)
            game_icon = None

        return FriendStatusItem(
            steam_id=player.steam_id,
            avatar=avatar,
            name=player.persona_name,
            status=resolve_player_status(
                player.persona_state, player.game_name, player.last_logoff
            ),
            personastate=player.persona_state,
            avatar_frame=avatar_frame,
            game_icon=game_icon,
            game_name=player.game_name,
        )

    return list(await asyncio.gather(*(_build_one(player) for player in players)))


async def build_play_change_items(
    changes: Sequence[PlayChange],
    client: SteamAPIClient,
    *,
    now: float | None = None,
) -> list[PlayChangeItem]:
    """并发拉取头像、头像框与游戏背景图，组装 start / change / stop 三态播报卡片条目。"""
    if not changes:
        return []

    current_ts = time.time() if now is None else now
    # 按 game_id 去重拉取背景图，避免同轮多人游玩同一款游戏时重复请求或并发写同一缓存文件。
    background_ids = list(
        dict.fromkeys(
            game_id
            for change in changes
            if (
                game_id := (
                    change.previous.summary.game_id
                    if change.kind == "stop"
                    else change.current.summary.game_id
                )
            )
            is not None
        )
    )
    avatars, avatar_frames, backgrounds = await asyncio.gather(
        asyncio.gather(
            *(client.fetch_avatar(change.current.summary) for change in changes)
        ),
        asyncio.gather(
            *(
                client.fetch_avatar_frame(change.current.summary.steam_id)
                for change in changes
            )
        ),
        asyncio.gather(
            *(client.fetch_game_background(app_id) for app_id in background_ids)
        ),
    )
    background_by_id = dict(zip(background_ids, backgrounds, strict=True))

    items: list[PlayChangeItem] = []
    for change, avatar, avatar_frame in zip(
        changes, avatars, avatar_frames, strict=True
    ):
        player = change.current.summary
        if change.kind == "start":
            game_name = player.game_name or ""
            game_id = player.game_id
            status_label = "正在玩"
        elif change.kind == "change":
            game_name = player.game_name or ""
            game_id = player.game_id
            old_game = change.previous.summary.game_name
            status_label = f"切换自 {old_game}" if old_game else "切换游玩"
        else:
            game_name = change.previous.summary.game_name or ""
            game_id = change.previous.summary.game_id
            if change.previous.game_start_time is not None:
                end_ts = (
                    change.current.game_end_time
                    if change.current.game_end_time is not None
                    else current_ts
                )
                duration = format_duration(end_ts - change.previous.game_start_time)
                status_label = f"已停止游玩 · {duration}"
            else:
                status_label = "已停止游玩"

        items.append(
            PlayChangeItem(
                kind=change.kind,
                avatar=avatar,
                friend_name=player.persona_name,
                game_name=game_name,
                status_label=status_label,
                avatar_frame=avatar_frame,
                game_background=background_by_id.get(game_id)
                if game_id is not None
                else None,
            )
        )
    return items


def diff_new_owned_games(
    known_ids: set[str], current_games: Sequence[OwnedGame]
) -> list[OwnedGame]:
    """返回不在基线集合中的新入库游戏，按 AppID 去重并稳定排序。"""
    seen: set[str] = set()
    added: list[OwnedGame] = []
    for game in current_games:
        if game.app_id in known_ids or game.app_id in seen:
            continue
        seen.add(game.app_id)
        added.append(game)
    added.sort(
        key=lambda g: (0, int(g.app_id)) if g.app_id.isdecimal() else (1, g.app_id)
    )
    return added


def resolve_owned_game_name(
    game: OwnedGame, store_info_by_id: dict[str, StoreAppInfo | None] | None = None
) -> str:
    """优先使用商店官方中文名，否则回退 GetOwnedGames 返回的名称。"""
    info = store_info_by_id.get(game.app_id) if store_info_by_id else None
    return info.name if info is not None and info.name else game.name


def format_owned_games_broadcast(
    additions: Sequence[tuple[str, Sequence[OwnedGame]]],
    store_info_by_id: dict[str, StoreAppInfo | None] | None = None,
) -> str:
    """将单人或多人新游戏入库条目格式化为贴近 Steam 动态的中文播报文本。"""
    blocks: list[str] = []
    for player_name, games in additions:
        if not games:
            continue
        if len(games) == 1:
            name = resolve_owned_game_name(games[0], store_info_by_id)
            blocks.append(f"{player_name} 现在拥有了《{name}》")
            continue

        lines = [f"{player_name} 新拥有了 {len(games)} 款游戏："]
        for game in games:
            lines.append(f"- {resolve_owned_game_name(game, store_info_by_id)}")
        blocks.append("\n".join(lines))
    return "\n".join(blocks)


async def build_owned_games_card_items(
    additions: Sequence[tuple[PlayerSummary, Sequence[OwnedGame]]],
    client: SteamAPIClient,
    store_info_by_id: dict[str, StoreAppInfo | None],
) -> list[OwnedGamesCardItem]:
    """并发拉取玩家头像、头像框与去重后的游戏 header.jpg，组装新游戏入库卡片数据。"""
    non_empty = [(player, games) for player, games in additions if games]
    if not non_empty:
        return []

    app_ids = list(
        dict.fromkeys(game.app_id for _, games in non_empty for game in games)
    )
    avatars, avatar_frames, headers = await asyncio.gather(
        asyncio.gather(*(client.fetch_avatar(player) for player, _ in non_empty)),
        asyncio.gather(
            *(client.fetch_avatar_frame(player.steam_id) for player, _ in non_empty)
        ),
        asyncio.gather(*(client.fetch_game_header(app_id) for app_id in app_ids)),
    )
    header_by_id = dict(zip(app_ids, headers, strict=True))

    items: list[OwnedGamesCardItem] = []
    for (player, games), avatar, avatar_frame in zip(
        non_empty, avatars, avatar_frames, strict=True
    ):
        entries: list[OwnedGameEntry] = []
        for game in games:
            info = store_info_by_id.get(game.app_id)
            entries.append(
                OwnedGameEntry(
                    app_id=game.app_id,
                    name=resolve_owned_game_name(game, store_info_by_id),
                    header=header_by_id.get(game.app_id),
                    is_free=info.is_free if info is not None else False,
                    discount_percent=info.discount_percent if info is not None else 0,
                    initial_price=info.initial_price if info is not None else None,
                    final_price=info.final_price if info is not None else None,
                )
            )
        items.append(
            OwnedGamesCardItem(
                avatar=avatar,
                avatar_frame=avatar_frame,
                friend_name=player.persona_name,
                games=entries,
            )
        )
    return items


def _assign_wall_spans(
    playtimes: Sequence[int], *, cols: int = WALL_GRID_COLS
) -> list[int]:
    """按游玩时长为降序游戏列表分配严格同比例（k x k）的离散网格跨度。"""
    count = len(playtimes)
    if count == 0:
        return []
    if count == 1:
        return [cols]
    if count == 2:
        half = max(1, cols // 2)
        return [half, half]
    if count == 3 and cols % 3 == 0:
        third = cols // 3
        if playtimes[0] >= playtimes[1] * 2.5:
            return [third * 2, third, third]
        return [third, third, third]

    if count <= 8:
        raw_allowed: tuple[int, ...] = (12, 8, 6, 4)
        target_area = float(cols * 18)
    elif count <= 16:
        raw_allowed = (12, 8, 6, 4, 3)
        target_area = float(cols * 24)
    elif count <= 28:
        raw_allowed = (8, 6, 4, 3, 2)
        target_area = float(cols * 28)
    else:
        raw_allowed = (8, 7, 6, 5, 4, 3, 2, 1)
        target_area = cols * min(40.0, 30.0 + (count - 28) * 0.18)

    allowed = tuple(k for k in raw_allowed if k <= cols) or (1,)
    # 略低于面积开方（0.5）的幂指数，既突出头部大作又保留中腰部封面可读性。
    weights = [max(pt, 1) ** 0.42 for pt in playtimes]

    def _eval(scale: float) -> list[int]:
        return [min(allowed, key=lambda k: (abs(k - w * scale), -k)) for w in weights]

    lo, hi = 0.0, allowed[0] / min(weights) + 1.0
    for _ in range(28):
        mid = (lo + hi) * 0.5
        if sum(k * k for k in _eval(mid)) < target_area:
            lo = mid
        else:
            hi = mid

    cand_lo, cand_hi = _eval(lo), _eval(hi)
    area_lo = sum(k * k for k in cand_lo)
    area_hi = sum(k * k for k in cand_hi)
    spans = (
        cand_lo if abs(area_lo - target_area) <= abs(area_hi - target_area) else cand_hi
    )

    for idx in range(1, len(spans)):
        if spans[idx] > spans[idx - 1]:
            spans[idx] = spans[idx - 1]
    return spans


def _pack_wall_grid(
    spans: Sequence[int], *, cols: int = WALL_GRID_COLS
) -> tuple[list[tuple[int, int, int]], int]:
    """左上优先（Top-Left First-Fit）离散网格装箱，返回 (row, col, span) 与总行数。"""
    occupied: list[list[bool]] = []

    def _ensure_rows(total_rows: int) -> None:
        while len(occupied) < total_rows:
            occupied.append([False] * cols)

    placements: list[tuple[int, int, int]] = []
    max_row = 0
    for span in spans:
        row = 0
        while True:
            _ensure_rows(row + span)
            placed = False
            for col in range(cols - span + 1):
                if all(
                    not occupied[rr][cc]
                    for rr in range(row, row + span)
                    for cc in range(col, col + span)
                ):
                    for rr in range(row, row + span):
                        for cc in range(col, col + span):
                            occupied[rr][cc] = True
                    placements.append((row, col, span))
                    max_row = max(max_row, row + span)
                    placed = True
                    break
            if placed:
                break
            row += 1
    return placements, max_row


def plan_playtime_wall_layout(
    games: Sequence[OwnedGame],
    *,
    max_games: int = MAX_WALL_GAMES,
    cols: int = WALL_GRID_COLS,
) -> tuple[list[tuple[OwnedGame, int, int, int]], int]:
    """筛选有游玩时长的游戏并按时长降序计算 2:3 离散网格排版。"""
    deduped: dict[str, OwnedGame] = {}
    for game in games:
        if game.playtime_forever <= 0:
            continue
        prev = deduped.get(game.app_id)
        if prev is None or game.playtime_forever > prev.playtime_forever:
            deduped[game.app_id] = game

    played = sorted(
        deduped.values(),
        key=lambda g: (
            -g.playtime_forever,
            0 if g.app_id.isdecimal() else 1,
            int(g.app_id) if g.app_id.isdecimal() else g.app_id,
        ),
    )[:max_games]
    if not played:
        return [], 0

    spans = _assign_wall_spans([g.playtime_forever for g in played], cols=cols)
    placements, grid_rows = _pack_wall_grid(spans, cols=cols)
    return [
        (game, row, col, span)
        for game, (row, col, span) in zip(played, placements, strict=True)
    ], grid_rows


async def build_playtime_wall(
    player: PlayerSummary,
    owned_games: Sequence[OwnedGame],
    client: SteamAPIClient,
    *,
    max_games: int = MAX_WALL_GAMES,
) -> PlaytimeWallData | None:
    """并发拉取头像、头像框、竖版封面与全成就标记，组装游玩时长拼图墙渲染数据。

    总游戏数与总时长按公开库全量去重统计；若库中不存在任何游玩时长大于 0 的游戏，
    不发起额外素材请求并直接返回 ``None``。
    """
    unique_owned: dict[str, OwnedGame] = {}
    for game in owned_games:
        prev = unique_owned.get(game.app_id)
        if prev is None or game.playtime_forever > prev.playtime_forever:
            unique_owned[game.app_id] = game

    all_games = list(unique_owned.values())
    layout, grid_rows = plan_playtime_wall_layout(
        all_games, max_games=max_games, cols=WALL_GRID_COLS
    )
    if not layout:
        return None

    tile_app_ids = [game.app_id for game, _, _, _ in layout]
    avatar, avatar_frame, perfect_ids, covers = await asyncio.gather(
        client.fetch_avatar(player),
        client.fetch_avatar_frame(player.steam_id),
        client.get_perfect_game_ids(player.steam_id, tile_app_ids),
        asyncio.gather(
            *(client.fetch_game_portrait(app_id) for app_id in tile_app_ids)
        ),
    )

    tiles = [
        PlaytimeWallTile(
            app_id=game.app_id,
            name=game.name,
            playtime_forever=game.playtime_forever,
            row=row,
            col=col,
            span=span,
            cover=cover,
            is_perfect=game.app_id in perfect_ids,
        )
        for (game, row, col, span), cover in zip(layout, covers, strict=True)
    ]

    return PlaytimeWallData(
        player_name=player.persona_name,
        avatar=avatar,
        avatar_frame=avatar_frame,
        total_games=len(all_games),
        total_playtime_minutes=sum(max(g.playtime_forever, 0) for g in all_games),
        grid_cols=WALL_GRID_COLS,
        grid_rows=grid_rows,
        tiles=tiles,
    )


async def build_store_game_card(
    app_id: str,
    scene_steam_ids: Sequence[str],
    owned_store: OwnedGamesStore,
    steam_state: SteamInfoState,
    client: SteamAPIClient,
) -> StoreGameCardData | None:
    """聚合 Steam 商店详情、横幅封面与本群本地基线拥有者，组装商店详情卡片数据。"""
    detail = await client.fetch_store_game_detail(app_id)
    if detail is None:
        return None

    owner_steam_ids = [
        sid
        for sid in scene_steam_ids
        if detail.app_id in owned_store.get_known_ids(sid)
    ]
    total_owners = len(owner_steam_ids)
    display_ids = owner_steam_ids[:MAX_STORE_OWNERS_DISPLAY]

    summary_by_id: dict[str, PlayerSummary] = {
        tracked.summary.steam_id: tracked.summary
        for tracked in steam_state.get_players(display_ids)
    }
    missing_ids = [sid for sid in display_ids if sid not in summary_by_id]
    if missing_ids:
        for player in await client.get_player_summaries(missing_ids):
            summary_by_id[player.steam_id] = player

    display_players = [
        summary_by_id.get(sid)
        or PlayerSummary(
            steam_id=sid,
            persona_name=sid,
            avatar_full="",
            avatar_hash="",
            persona_state=0,
        )
        for sid in display_ids
    ]

    if display_players:
        header, avatars, avatar_frames = await asyncio.gather(
            client.fetch_game_header(detail.app_id),
            asyncio.gather(*(client.fetch_avatar(p) for p in display_players)),
            asyncio.gather(
                *(client.fetch_avatar_frame(p.steam_id) for p in display_players)
            ),
        )
        owners = [
            StoreGameOwnerItem(
                name=player.persona_name,
                avatar=avatar,
                avatar_frame=frame,
            )
            for player, avatar, frame in zip(
                display_players, avatars, avatar_frames, strict=True
            )
        ]
    else:
        header = await client.fetch_game_header(detail.app_id)
        owners = []

    return StoreGameCardData(
        detail=detail,
        header=header,
        owners=owners,
        total_owners=total_owners,
    )
