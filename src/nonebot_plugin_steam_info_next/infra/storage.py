"""场景配置与已拥有游戏基线的原子持久化存储。"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Literal

import msgspec
from nonebot.log import logger
from nonebot_plugin_uniref import SceneKind, SceneRef, UserRef

from ..models import (
    BindRecord,
    OwnedGamesDataStore,
    SceneConfig,
    SceneDataStore,
)

BindResult = Literal["bound", "updated", "occupied"]
BroadcastKind = Literal["play", "library"]

_SUPPORTED_SCENE_KINDS = (SceneKind.GROUP, SceneKind.CHANNEL_TEXT)


def _atomic_write_json(path: Path, payload: object) -> None:
    """将对象编码为 JSON 并通过同目录临时文件原子替换落盘。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    try:
        temporary.write_bytes(msgspec.json.encode(payload))
        temporary.replace(path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def _normalize_game_key(name: str) -> str:
    """折叠空白并转小写，用于忽略游戏名去重与匹配。"""
    return " ".join(name.split()).casefold()


def _validate_scene_store(data: SceneDataStore) -> None:
    """校验场景引用合法性以及单场景内 Steam ID、用户引用的唯一性。"""
    for key, config in data.scenes.items():
        scene = SceneRef.decode(key)
        if scene.type not in _SUPPORTED_SCENE_KINDS:
            raise ValueError("无效的群/文字场景引用")
        if config.parent_scene_ref is not None:
            SceneRef.decode(config.parent_scene_ref)

        users: set[str] = set()
        steam_ids: set[str] = set()
        for record in config.binds:
            if not record.steam_id:
                raise ValueError(f"场景 {key} 存在空的 Steam ID")
            if record.steam_id in steam_ids:
                raise ValueError(f"场景 {key} 存在重复 Steam ID：{record.steam_id}")
            steam_ids.add(record.steam_id)

            if not record.user_ref:
                raise ValueError(f"场景 {key} 存在空的用户绑定引用")
            UserRef.decode(record.user_ref)
            if record.user_ref in users:
                raise ValueError(f"场景 {key} 存在重复用户绑定")
            users.add(record.user_ref)


class SceneStore:
    """基于规范 SceneRef 的场景与绑定配置存储。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.data = self._load()

    def _load(self) -> SceneDataStore:
        if not self._path.exists():
            return SceneDataStore()

        try:
            raw = self._path.read_bytes()
            header = msgspec.json.decode(raw)
            if (
                not isinstance(header, dict)
                or header.get("version") != 1
                or "scenes" not in header
            ):
                raise ValueError("需要 version=1 和 scenes")
            data = msgspec.json.decode(raw, type=SceneDataStore)
            _validate_scene_store(data)
            return data
        except (ValueError, TypeError, msgspec.DecodeError) as exc:
            raise ValueError(
                f"Steam 配置文件格式无效：{self._path}（{exc}），原文件未修改"
            ) from exc

    def _save(self) -> None:
        """通过临时文件原子替换保存配置。"""
        _atomic_write_json(self._path, self.data)

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """在修改期间保护内存状态，正常退出时原子落盘，异常时回滚至调用前快照。"""
        snapshot = msgspec.json.encode(self.data)
        try:
            yield
            self._save()
        except Exception:
            self.data = msgspec.json.decode(snapshot, type=SceneDataStore)
            raise

    def _get(self, scene: SceneRef) -> SceneConfig | None:
        return self.data.scenes.get(scene.encode())

    def _get_or_create(self, scene: SceneRef) -> SceneConfig:
        if scene.type not in _SUPPORTED_SCENE_KINDS:
            raise ValueError("仅支持群和文字场景")
        return self.data.scenes.setdefault(scene.encode(), SceneConfig())

    # ---- 绑定管理 ----

    def bind(
        self,
        scene: SceneRef,
        user: UserRef,
        steam_id: str,
        *,
        parent_scene: SceneRef | None = None,
    ) -> BindResult:
        """绑定或更新场景内用户的唯一个人 Steam 账号，并在有父级场景时同步记录。

        Returns:
            ``bound`` 新增绑定；``updated`` 更新已有绑定；
            ``occupied`` 目标 Steam ID 已被场景内其他成员绑定（未修改数据）。
        """
        user_key = user.encode()
        existing = self._get(scene)
        if existing is not None:
            by_steam = next((r for r in existing.binds if r.steam_id == steam_id), None)
            if by_steam is not None and by_steam.user_ref != user_key:
                return "occupied"

        with self._transaction():
            config = self._get_or_create(scene)
            if parent_scene is not None:
                config.parent_scene_ref = parent_scene.encode()
            own = next((r for r in config.binds if r.user_ref == user_key), None)
            if own is not None:
                own.steam_id = steam_id
                return "updated"

            config.binds.append(BindRecord(steam_id=steam_id, user_ref=user_key))
            return "bound"

    def unbind(self, scene: SceneRef, target: UserRef | str) -> BindRecord | None:
        """按用户引用或 Steam ID 移除场景内绑定记录，返回被移除的记录。"""
        config = self._get(scene)
        if config is None:
            return None
        if isinstance(target, UserRef):
            user_key = target.encode()
            record = next((r for r in config.binds if r.user_ref == user_key), None)
        else:
            record = next((r for r in config.binds if r.steam_id == target), None)
        if record is None:
            return None
        with self._transaction():
            config.binds.remove(record)
        return record

    def unbind_by_parent(
        self, parent_scene: SceneRef, user: UserRef
    ) -> list[BindRecord]:
        """按父级场景（如 Guild）批量移除其下所有子场景中指定用户的绑定，一次性原子落盘。"""
        parent_key = parent_scene.encode()
        user_key = user.encode()
        targets: list[tuple[SceneConfig, BindRecord]] = []
        for config in self.data.scenes.values():
            if config.parent_scene_ref != parent_key:
                continue
            record = next((r for r in config.binds if r.user_ref == user_key), None)
            if record is not None:
                targets.append((config, record))
        if not targets:
            return []
        with self._transaction():
            for config, record in targets:
                config.binds.remove(record)
        return [record for _, record in targets]

    def get_bind(self, scene: SceneRef, user: UserRef) -> BindRecord | None:
        config = self._get(scene)
        if config is None:
            return None
        user_key = user.encode()
        return next((r for r in config.binds if r.user_ref == user_key), None)

    def get_binds(self, scene: SceneRef) -> list[BindRecord]:
        """返回指定场景内的全部绑定记录列表。"""
        config = self._get(scene)
        return list(config.binds) if config else []

    def get_all_steam_ids(self, scene: SceneRef) -> list[str]:
        config = self._get(scene)
        return sorted({r.steam_id for r in config.binds}) if config else []

    def has_steam_id_anywhere(self, steam_id: str) -> bool:
        """检查指定 Steam ID 是否仍被任意场景绑定。"""
        return any(
            record.steam_id == steam_id
            for config in self.data.scenes.values()
            for record in config.binds
        )

    # ---- 播报开关 ----

    @staticmethod
    def _flag_attr(kind: BroadcastKind) -> Literal["play_enabled", "library_enabled"]:
        return "play_enabled" if kind == "play" else "library_enabled"

    def get_enabled_scenes(self, kind: BroadcastKind) -> list[SceneRef]:
        """返回启用指定播报类型（游玩状态或新游戏入库）的场景引用列表。"""
        attr = self._flag_attr(kind)
        return [
            SceneRef.decode(key)
            for key, config in self.data.scenes.items()
            if getattr(config, attr)
        ]

    def is_enabled(self, scene: SceneRef, kind: BroadcastKind) -> bool:
        """查询指定场景是否启用游玩状态或新游戏入库播报（默认开启）。"""
        config = self._get(scene)
        return getattr(config, self._flag_attr(kind)) if config else True

    def set_enabled(self, scene: SceneRef, kind: BroadcastKind, enabled: bool) -> None:
        """设置指定场景的游玩状态或新游戏入库播报开关并落盘。"""
        attr = self._flag_attr(kind)
        if enabled:
            config = self._get(scene)
            if config is None or getattr(config, attr):
                return
            with self._transaction():
                setattr(config, attr, True)
            return

        with self._transaction():
            setattr(self._get_or_create(scene), attr, False)

    # ---- 忽略游戏 ----

    def get_ignored_games(self, scene: SceneRef) -> list[str]:
        """返回指定场景的忽略播报游戏列表。"""
        config = self._get(scene)
        return list(config.ignored_games) if config else []

    def add_ignored_game(self, scene: SceneRef, game: str) -> bool:
        """向场景忽略列表追加游戏名或 AppID（规范化空白并忽略大小写去重）。"""
        cleaned = " ".join(game.split())
        if not cleaned:
            return False
        key = cleaned.casefold()
        existing = self._get(scene)
        if existing is not None and any(
            _normalize_game_key(item) == key for item in existing.ignored_games
        ):
            return False

        with self._transaction():
            self._get_or_create(scene).ignored_games.append(cleaned)
            return True

    def remove_ignored_game(self, scene: SceneRef, game: str) -> str | None:
        """按名称或 AppID（忽略大小写）从场景忽略列表移除条目，返回被移除的原条目。"""
        key = _normalize_game_key(game)
        if not key:
            return None
        config = self._get(scene)
        if config is None:
            return None
        for index, item in enumerate(config.ignored_games):
            if _normalize_game_key(item) == key:
                with self._transaction():
                    removed = config.ignored_games.pop(index)
                return removed
        return None


class OwnedGamesStore:
    """独立持久化各 Steam 账号的已拥有游戏 AppID 基线（只增不减合并）。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.data = self._load()

    def _load(self) -> OwnedGamesDataStore:
        if not self._path.exists():
            return OwnedGamesDataStore()
        try:
            raw = self._path.read_bytes()
            header = msgspec.json.decode(raw)
            if not isinstance(header, dict) or header.get("version") != 1:
                raise ValueError("需要 version=1")
            return msgspec.json.decode(raw, type=OwnedGamesDataStore)
        except (OSError, ValueError, TypeError, msgspec.DecodeError) as exc:
            logger.warning(
                f"读取已拥有游戏基线文件 {self._path} 失败，将重新建立基线: {exc!r}"
            )
            return OwnedGamesDataStore()

    def save(self) -> None:
        """通过临时文件原子替换保存已拥有游戏基线。"""
        _atomic_write_json(self._path, self.data)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """在修改期间保护内存基线，有变更时原子落盘，异常时回滚至调用前快照。"""
        snapshot = msgspec.json.encode(self.data)
        try:
            yield
            if msgspec.json.encode(self.data) != snapshot:
                self.save()
        except Exception:
            self.data = msgspec.json.decode(snapshot, type=OwnedGamesDataStore)
            raise

    def has_baseline(self, steam_id: str) -> bool:
        return steam_id in self.data.owned

    def get_known_ids(self, steam_id: str) -> set[str]:
        return set(self.data.owned.get(steam_id, ()))

    def remove_baseline(self, steam_id: str) -> bool:
        """移除指定 Steam 账号的已拥有游戏基线，返回是否实际删除。"""
        return self.data.owned.pop(steam_id, None) is not None

    def merge_baseline(self, steam_id: str, app_ids: Iterable[str]) -> bool:
        """以只增不减的并集方式合并基线，返回基线是否发生变化。"""
        incoming = {app_id for app_id in app_ids if app_id}
        if steam_id not in self.data.owned:
            self.data.owned[steam_id] = sorted(incoming)
            return True
        existing = set(self.data.owned[steam_id])
        merged = existing | incoming
        if merged == existing:
            return False
        self.data.owned[steam_id] = sorted(merged)
        return True
