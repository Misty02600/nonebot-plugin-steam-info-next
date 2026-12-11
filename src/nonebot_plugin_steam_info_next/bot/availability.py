"""按平台维护进程内场景可达性快照与投递目标解析。"""

from __future__ import annotations

from collections.abc import Iterable

from nonebot.adapters import Bot
from nonebot.log import logger
from nonebot_plugin_alconna import Target
from nonebot_plugin_uninfo import Scene, SceneType, get_interface
from nonebot_plugin_uniref import (
    SceneKind,
    SceneRef,
    TargetUnavailableError,
    encode_ref,
    ref_to_target,
)

_SUPPORTED_SCENE_TYPES: tuple[tuple[SceneKind, SceneType], ...] = (
    (SceneKind.GROUP, SceneType.GROUP),
    (SceneKind.CHANNEL_TEXT, SceneType.CHANNEL_TEXT),
)
_SCENE_TYPE_BY_KIND: dict[SceneKind, SceneType] = dict(_SUPPORTED_SCENE_TYPES)


def extract_scene_display(
    scene: Scene | None, fallback_name: str
) -> tuple[str, str | None]:
    """从 Uninfo Scene 提取展示名称与头像 URL；缺失时回退到 fallback_name 与 None。"""
    if scene is None:
        return fallback_name, None
    parent = scene.parent
    name = (scene.name or "").strip() or (
        (parent.name or "").strip() if parent is not None else ""
    )
    avatar_url = scene.avatar or (parent.avatar if parent is not None else None)
    return name or fallback_name, avatar_url


async def resolve_scene_display(bot: Bot, scene: SceneRef) -> tuple[str, str | None]:
    """无事件主动播报时经 Uninfo Interface 查询场景展示名称与头像 URL。"""
    interface = get_interface(bot)
    scene_type = _SCENE_TYPE_BY_KIND.get(scene.type)
    if interface is None or scene_type is None:
        return scene.id, None
    try:
        info = await interface.get_scene(scene_type, scene.id)
    except Exception as exc:
        logger.debug(
            f"查询场景 {encode_ref(scene)} 展示信息失败，使用默认回退: {exc!r}"
        )
        return scene.id, None
    return extract_scene_display(info, scene.id)


class SceneAvailability:
    """按平台（每平台单 Bot）维护进程内场景可达快照。

    首次连接时分别枚举 GROUP 与 CHANNEL_TEXT；由于 Uninfo 的 get_scenes() 对
    不支持枚举或不支持的场景类型均静默返回空列表，空结果与查询异常一律记为 None
    （未知，不拦截轮询与发送），且绝不修改持久化配置。
    """

    def __init__(self) -> None:
        self.snapshots: dict[str, dict[SceneKind, set[str] | None]] = {}
        self._pending_reachable: dict[str, dict[SceneKind, set[str]]] = {}

    async def initialize(self, bot: Bot) -> bool:
        """在 Bot 连接时记录该平台可达场景列表；同平台重连不重复拉取。"""
        adapter_name = bot.adapter.get_name()
        if adapter_name in self.snapshots:
            return False

        by_kind: dict[SceneKind, set[str] | None] = {
            kind: None for kind, _ in _SUPPORTED_SCENE_TYPES
        }

        interface = get_interface(bot)
        if interface is None:
            logger.warning(f"适配器 {adapter_name} 无法获取 Steam 场景列表，按未知处理")
        else:
            for kind, scene_type in _SUPPORTED_SCENE_TYPES:
                try:
                    scenes = await interface.get_scenes(scene_type)
                except Exception as exc:
                    logger.warning(
                        f"查询适配器 {adapter_name} Steam 场景列表失败，按未知处理: {exc!r}"
                    )
                    continue
                matched = {scene.id for scene in scenes if scene.type == scene_type}
                # 空列表无法区分“平台不支持该类型枚举”与“未加群”，统一视为未知不拦截。
                by_kind[kind] = matched or None

        # 合并初始化期间收到的运行期补录，再原子发布快照。
        pending = self._pending_reachable.pop(adapter_name, None)
        if pending:
            for kind, scene_ids in pending.items():
                known = by_kind.get(kind)
                if known is not None:
                    known.update(scene_ids)
        self.snapshots[adapter_name] = by_kind
        return True

    def mark_reachable(self, adapter_name: str, kind: SceneKind, scene_id: str) -> None:
        """收到运行期群/频道命令时，将该场景补录进已有可达快照。"""
        by_kind = self.snapshots.get(adapter_name)
        if by_kind is None:
            self._pending_reachable.setdefault(adapter_name, {}).setdefault(
                kind, set()
            ).add(scene_id)
            return
        known = by_kind.get(kind)
        if known is not None:
            known.add(scene_id)

    def resolve_delivery(
        self, scene: SceneRef, bots: Iterable[Bot]
    ) -> tuple[Bot, Target] | None:
        """按每平台单 Bot 边界解析当前可达且兼容的唯一发送 Bot 与 Target。"""
        for bot in bots:
            adapter_name = bot.adapter.get_name()
            by_kind = self.snapshots.get(adapter_name)
            if by_kind is None:
                continue
            try:
                target = ref_to_target(scene, bot=bot)
            except TargetUnavailableError:
                continue
            snapshot = by_kind.get(scene.type)
            if snapshot is None or scene.id in snapshot:
                return bot, target
        return None
