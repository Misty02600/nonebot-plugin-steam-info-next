"""场景配置持久化，不负责自动迁移或按在线名单修改配置。"""

from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import msgspec
from nonebot_plugin_uniref import SceneKind, SceneRef, UserRef, decode_ref, encode_ref

from ..models import BindRecord, SceneConfig, SceneDataStore

DEFAULT_AVATAR_PATH = Path(__file__).parent / "assets" / "icons" / "unknown_avatar.jpg"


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
                for record in config.binds:
                    if not isinstance(decode_ref(record.user_ref), UserRef):
                        raise ValueError("无效的用户引用")
                    if record.user_ref in users:
                        raise ValueError("同一场景存在重复用户绑定")
                    users.add(record.user_ref)
            return data
        except (ValueError, TypeError, msgspec.DecodeError) as exc:
            raise ValueError(
                f"Steam 配置格式无效或尚未转换：{self._path}；请先备份并离线转换，原文件未修改"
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

    def bind(self, scene: SceneRef, user: UserRef, steam_id: str) -> bool:
        """设置场景内的唯一用户绑定，更新时保留已有昵称。

        Returns:
            是否更新了已有绑定（False 表示新增）。
        """
        record = self.get_bind(scene, user)
        existing = record is not None
        if record is None:
            self._get_or_create(scene).binds.append(
                BindRecord(user_ref=encode_ref(user), steam_id=steam_id)
            )
        else:
            record.steam_id = steam_id
        self.save()
        return existing

    def set_nickname(self, scene: SceneRef, user: UserRef, nickname: str) -> bool:
        """更新场景内用户的展示昵称。

        Returns:
            是否找到对应绑定并完成更新。
        """
        record = self.get_bind(scene, user)
        if record is None:
            return False
        record.nickname = nickname
        self.save()
        return True

    def remove_bind(self, scene: SceneRef, user: UserRef) -> None:
        config = self.data.scenes.get(encode_ref(scene))
        if config:
            config.binds = [r for r in config.binds if r.user_ref != encode_ref(user)]
            self.save()

    def get_bind(self, scene: SceneRef, user: UserRef) -> BindRecord | None:
        config = self.data.scenes.get(encode_ref(scene))
        if config:
            return next(
                (r for r in config.binds if r.user_ref == encode_ref(user)), None
            )
        return None

    def get_nicknames(self, scene: SceneRef) -> dict[str, str | None]:
        """返回指定场景内 Steam ID 到群展示昵称的映射。"""
        config = self.data.scenes.get(encode_ref(scene))
        if config is None:
            return {}
        return {r.steam_id: r.nickname for r in config.binds}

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
