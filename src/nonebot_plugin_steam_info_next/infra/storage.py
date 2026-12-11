"""场景配置持久化，不负责自动迁移或按在线名单修改配置。"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path
from typing import Literal

import msgspec
from nonebot_plugin_uniref import SceneKind, SceneRef, UserRef, decode_ref, encode_ref

from ..models import BindRecord, SceneConfig, SceneDataStore

DEFAULT_AVATAR_PATH = Path(__file__).parent / "assets" / "icons" / "unknown_avatar.jpg"

BindResult = Literal["bound", "updated", "claimed", "occupied"]
WatchResult = Literal["added", "exists", "occupied"]


class SceneStore:
    """基于规范 SceneRef 的场景与绑定配置存储。"""

    def __init__(self, path: Path) -> None:
        self._path = path
        self.data = self._load()
        self._avatars_dir = path.parent / "avatars"
        self._default_avatar = DEFAULT_AVATAR_PATH.read_bytes()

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
        result: list[SceneRef] = []
        for key, config in self.data.scenes.items():
            if config.disabled:
                continue
            ref = decode_ref(key)
            if isinstance(ref, SceneRef):
                result.append(ref)
        return result

    def _avatar_path(self, scene: SceneRef) -> Path:
        digest = sha256(encode_ref(scene).encode("utf-8")).hexdigest()
        return self._avatars_dir / f"{digest}.img"

    def update_info(self, scene: SceneRef, avatar_bytes: bytes, name: str) -> None:
        """保存场景展示名称与原始头像字节。"""
        config = self._get_or_create(scene)
        config.name = name
        self._avatars_dir.mkdir(parents=True, exist_ok=True)
        avatar_path = self._avatar_path(scene)
        temporary = avatar_path.with_suffix(".tmp")
        temporary.write_bytes(avatar_bytes)
        temporary.replace(avatar_path)
        self.save()

    def get_info(self, scene: SceneRef) -> tuple[bytes, str]:
        """返回场景头像字节与展示名称。"""
        config = self.data.scenes.get(encode_ref(scene))
        if config is None or not config.name:
            return self._default_avatar, scene.id
        avatar_path = self._avatar_path(scene)
        if not avatar_path.exists():
            return self._default_avatar, config.name
        return avatar_path.read_bytes(), config.name

    def disable(self, scene: SceneRef) -> None:
        self._get_or_create(scene).disabled = True
        self.save()

    def enable(self, scene: SceneRef) -> None:
        config = self.data.scenes.get(encode_ref(scene))
        if config:
            config.disabled = False
            self.save()

    def is_disabled(self, scene: SceneRef) -> bool:
        config = self.data.scenes.get(encode_ref(scene))
        return config.disabled if config else False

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
