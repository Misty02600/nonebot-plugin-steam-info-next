"""场景配置持久化，不负责自动迁移或按在线名单修改配置。"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Literal

import msgspec
from nonebot.log import logger
from nonebot_plugin_uniref import SceneKind, SceneRef, UserRef, decode_ref, encode_ref

from ..models import (
    BindRecord,
    OwnedGamesDataStore,
    SceneConfig,
    SceneDataStore,
)

BindResult = Literal["bound", "updated", "claimed", "occupied"]
WatchResult = Literal["added", "exists", "occupied"]


class SceneStore:
    """基于规范 SceneRef 的场景与绑定配置存储。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.data = self._load()

    def _load(self) -> SceneDataStore:
        if not self._path.exists():
            legacy_names = (
                "bind_data.json",
                "parent_data.json",
                "disable_parent_data.json",
            )
            if any(
                (self._path.parent / f"{name}{suffix}").exists()
                for name in legacy_names
                for suffix in ("", ".migrated")
            ):
                raise ValueError(
                    "发现旧 Steam 数据，请先备份并离线转换；不会自动迁移或覆盖"
                )
            return SceneDataStore()
        try:
            raw = self._path.read_bytes()
            header = msgspec.json.decode(raw)
            if (
                not isinstance(header, dict)
                or header.get("version") != 2
                or "scenes" not in header
            ):
                raise ValueError("需要 version=2 和 scenes")
            data = msgspec.json.decode(raw, type=SceneDataStore)
            for key, config in data.scenes.items():
                scene = decode_ref(key)
                if not isinstance(scene, SceneRef) or scene.type not in (
                    SceneKind.GROUP,
                    SceneKind.CHANNEL_TEXT,
                ):
                    raise ValueError("无效的群/文字场景引用")
                users: set[str] = set()
                steam_ids: set[str] = set()
                for record in config.binds:
                    if not record.steam_id:
                        raise ValueError(f"场景 {key} 存在空的 Steam ID")
                    if record.steam_id in steam_ids:
                        raise ValueError(
                            f"场景 {key} 存在重复 Steam ID：{record.steam_id}"
                        )
                    steam_ids.add(record.steam_id)

                    if record.user_ref is not None:
                        if not isinstance(decode_ref(record.user_ref), UserRef):
                            raise ValueError("无效的用户引用")
                        if record.user_ref in users:
                            raise ValueError(f"场景 {key} 存在重复用户绑定")
                        users.add(record.user_ref)
            return data
        except (ValueError, TypeError, msgspec.DecodeError) as exc:
            raise ValueError(
                f"Steam 配置格式无效或尚未转换：{self._path}（{exc}）；请先备份并离线转换，原文件未修改"
            ) from exc

    def save(self) -> None:
        """通过临时文件原子替换保存配置。"""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(self._path.suffix + ".tmp")
        temporary.write_bytes(msgspec.json.encode(self.data))
        temporary.replace(self._path)

    def _get_or_create(self, scene: SceneRef) -> SceneConfig:
        if scene.type not in (SceneKind.GROUP, SceneKind.CHANNEL_TEXT):
            raise ValueError("仅支持群和文字场景")
        return self.data.scenes.setdefault(encode_ref(scene), SceneConfig())

    def bind(self, scene: SceneRef, user: UserRef, steam_id: str) -> BindResult:
        """绑定或更新场景内用户的唯一个人主号，支持自动认领无主监听号。

        Returns:
            ``bound`` 新增绑定；``updated`` 更新已有主号；``claimed`` 认领原监听号；
            ``occupied`` 目标 Steam ID 已被场景内其他成员绑定（未修改数据）。
        """
        config = self._get_or_create(scene)
        user_key = encode_ref(user)

        by_steam = next((r for r in config.binds if r.steam_id == steam_id), None)
        if by_steam is not None and by_steam.user_ref not in (None, user_key):
            return "occupied"

        own = next((r for r in config.binds if r.user_ref == user_key), None)
        if by_steam is not None and by_steam.user_ref is None:
            if own is not None and own is not by_steam:
                config.binds.remove(own)
            by_steam.user_ref = user_key
            self.save()
            return "claimed"

        if own is not None:
            own.steam_id = steam_id
            self.save()
            return "updated"

        config.binds.append(BindRecord(steam_id=steam_id, user_ref=user_key))
        self.save()
        return "bound"

    def add_watch(self, scene: SceneRef, steam_id: str) -> WatchResult:
        """向场景追加独立监听号（user_ref=None）。

        Returns:
            ``added`` 新增监听号；``exists`` 无主监听号已存在；
            ``occupied`` 已被群成员绑定。
        """
        config = self._get_or_create(scene)
        existing = next((r for r in config.binds if r.steam_id == steam_id), None)
        if existing is not None:
            return "occupied" if existing.user_ref is not None else "exists"

        config.binds.append(BindRecord(steam_id=steam_id, user_ref=None))
        self.save()
        return "added"

    def remove_bind(self, scene: SceneRef, user: UserRef) -> BindRecord | None:
        """按用户引用移除其在场景内的个人主号绑定，返回被移除的记录。"""
        config = self.data.scenes.get(encode_ref(scene))
        if config is None:
            return None
        user_key = encode_ref(user)
        target = next((r for r in config.binds if r.user_ref == user_key), None)
        if target is None:
            return None
        config.binds.remove(target)
        self.save()
        return target

    def remove_bind_by_steam_id(
        self, scene: SceneRef, steam_id: str
    ) -> BindRecord | None:
        """按 Steam ID 移除场景内任意绑定（含独立监听号与退群用户残留），返回被移除的记录。"""
        config = self.data.scenes.get(encode_ref(scene))
        if config is None:
            return None
        target = next((r for r in config.binds if r.steam_id == steam_id), None)
        if target is None:
            return None
        config.binds.remove(target)
        self.save()
        return target

    def get_bind(self, scene: SceneRef, user: UserRef) -> BindRecord | None:
        config = self.data.scenes.get(encode_ref(scene))
        if config is None:
            return None
        user_key = encode_ref(user)
        return next((r for r in config.binds if r.user_ref == user_key), None)

    def get_binds(self, scene: SceneRef) -> list[BindRecord]:
        """返回指定场景内的全部绑定记录列表。"""
        config = self.data.scenes.get(encode_ref(scene))
        return list(config.binds) if config else []

    def get_all_steam_ids(self, scene: SceneRef) -> list[str]:
        config = self.data.scenes.get(encode_ref(scene))
        return sorted({r.steam_id for r in config.binds}) if config else []

    def get_enabled_scenes(self) -> list[SceneRef]:
        """返回启用游玩状态播报的场景引用列表。"""
        result: list[SceneRef] = []
        for key, config in self.data.scenes.items():
            if not config.enabled:
                continue
            ref = decode_ref(key)
            if isinstance(ref, SceneRef):
                result.append(ref)
        return result

    def get_owned_games_enabled_scenes(self) -> list[SceneRef]:
        """返回开启新游戏入库播报的场景引用列表（独立于游玩状态播报开关）。"""
        result: list[SceneRef] = []
        for key, config in self.data.scenes.items():
            if not config.owned_games_enabled:
                continue
            ref = decode_ref(key)
            if isinstance(ref, SceneRef):
                result.append(ref)
        return result

    def disable(self, scene: SceneRef) -> None:
        self._get_or_create(scene).enabled = False
        self.save()

    def enable(self, scene: SceneRef) -> None:
        config = self.data.scenes.get(encode_ref(scene))
        if config and not config.enabled:
            config.enabled = True
            self.save()

    def is_enabled(self, scene: SceneRef) -> bool:
        config = self.data.scenes.get(encode_ref(scene))
        return config.enabled if config else True

    def disable_owned_games(self, scene: SceneRef) -> None:
        self._get_or_create(scene).owned_games_enabled = False
        self.save()

    def enable_owned_games(self, scene: SceneRef) -> None:
        config = self.data.scenes.get(encode_ref(scene))
        if config and not config.owned_games_enabled:
            config.owned_games_enabled = True
            self.save()

    def is_owned_games_enabled(self, scene: SceneRef) -> bool:
        config = self.data.scenes.get(encode_ref(scene))
        return config.owned_games_enabled if config else True

    def get_ignored_games(self, scene: SceneRef) -> list[str]:
        """返回指定场景的忽略播报游戏列表。"""
        config = self.data.scenes.get(encode_ref(scene))
        return list(config.ignored_games) if config else []

    def add_ignored_game(self, scene: SceneRef, game: str) -> bool:
        """向场景忽略列表追加游戏名或 AppID（规范化空白并忽略大小写去重）。"""
        cleaned = " ".join(game.split())
        if not cleaned:
            return False
        config = self._get_or_create(scene)
        key = cleaned.casefold()
        if any(
            " ".join(item.split()).casefold() == key for item in config.ignored_games
        ):
            return False
        config.ignored_games.append(cleaned)
        self.save()
        return True

    def remove_ignored_game(self, scene: SceneRef, game: str) -> str | None:
        """按名称或 AppID（忽略大小写）从场景忽略列表移除条目，返回被移除的原条目。"""
        cleaned = " ".join(game.split())
        if not cleaned:
            return None
        config = self.data.scenes.get(encode_ref(scene))
        if config is None:
            return None
        key = cleaned.casefold()
        for index, item in enumerate(config.ignored_games):
            if " ".join(item.split()).casefold() == key:
                removed = config.ignored_games.pop(index)
                self.save()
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
        self._path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self._path.with_suffix(self._path.suffix + ".tmp")
        temporary.write_bytes(msgspec.json.encode(self.data))
        temporary.replace(self._path)

    def has_baseline(self, steam_id: str) -> bool:
        return steam_id in self.data.owned

    def get_known_ids(self, steam_id: str) -> set[str]:
        return set(self.data.owned.get(steam_id, ()))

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
