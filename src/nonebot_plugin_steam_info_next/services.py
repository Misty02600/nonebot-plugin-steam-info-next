"""Steam 状态快照比对、播报文案拼装与跨入口卡片数据组装。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING

from .models import (
    FriendStatusItem,
    PlayChange,
    PlayChangeItem,
    PlayerSummary,
    TrackedPlayer,
)
from .utils import format_duration, resolve_player_status

if TYPE_CHECKING:
    from .infra.steam_client import SteamAPIClient


class SteamInfoState:
    """玩家游玩状态快照（纯内存，按 Steam ID 索引）。"""

    def __init__(self, *, stop_confirm_count: int = 2) -> None:
        if stop_confirm_count < 1:
            raise ValueError("stop_confirm_count 必须大于等于 1")
        self._stop_confirm_count = stop_confirm_count
        self._players: dict[str, TrackedPlayer] = {}
        # steam_id -> (连续未上报游戏的次数, 首次缺失时的时间戳)
        self._pending_stops: dict[str, tuple[int, int]] = {}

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
    ignored = {item.strip().casefold() for item in ignored_games if item.strip()}
    if not ignored:
        return list(players)

    filtered: list[TrackedPlayer] = []
    for player in players:
        game_name = (player.summary.game_name or "").strip().casefold()
        game_id = (player.summary.game_id or "").strip().casefold()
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
