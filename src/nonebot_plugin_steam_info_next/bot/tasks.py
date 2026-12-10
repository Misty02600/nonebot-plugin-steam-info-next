"""定时轮询、连接生命周期钩子、场景可达性快照与主动播报投递。"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass

import nonebot
from nonebot.adapters import Bot
from nonebot.exception import ActionFailed
from nonebot.log import logger
from nonebot_plugin_alconna import Image, SerializeFailed, Target, Text, UniMessage
from nonebot_plugin_apscheduler import scheduler
from nonebot_plugin_uninfo import SceneType, get_interface
from nonebot_plugin_uniref import (
    SceneKind,
    SceneRef,
    TargetUnavailableError,
    encode_ref,
    ref_to_target,
)

from ..models import TrackedPlayer
from ..services import (
    build_friend_status_items,
    build_start_gaming_items,
    format_play_changes,
)
from .runtime import (
    close_resources,
    get_config,
    get_renderer,
    get_steam_client,
    get_steam_state,
    get_store,
)

_SUPPORTED_SCENE_TYPES: tuple[tuple[SceneKind, SceneType], ...] = (
    (SceneKind.GROUP, SceneType.GROUP),
    (SceneKind.CHANNEL_TEXT, SceneType.CHANNEL_TEXT),
)


class SceneAvailability:
    """按平台（每平台单 Bot）维护进程内场景可达快照。

    首次连接时分别枚举 GROUP 与 CHANNEL_TEXT；由于 Uninfo 的 get_scenes() 对
    不支持枚举或不支持的场景类型均静默返回空列表，空结果与查询异常一律记为 None
    （未知，不拦截轮询与发送），且绝不修改持久化配置。
    """

    def __init__(self) -> None:
        self.snapshots: dict[str, dict[SceneKind, set[str] | None]] = {}

    async def initialize(self, bot: Bot) -> bool:
        """在 Bot 连接时记录该平台可达场景列表；同平台重连不重复拉取。"""
        adapter_name = bot.adapter.get_name()
        if adapter_name in self.snapshots:
            return False

        by_kind: dict[SceneKind, set[str] | None] = {
            kind: None for kind, _ in _SUPPORTED_SCENE_TYPES
        }
        self.snapshots[adapter_name] = by_kind

        interface = get_interface(bot)
        if interface is None:
            logger.warning(f"适配器 {adapter_name} 无法获取 Steam 场景列表，按未知处理")
            return True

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
        return True

    def mark_reachable(self, adapter_name: str, kind: SceneKind, scene_id: str) -> None:
        """收到运行期群/频道命令时，将该场景补录进已有可达快照。"""
        by_kind = self.snapshots.get(adapter_name)
        if by_kind is None:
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
            if snapshot is None or target.id in snapshot:
                return bot, target
        return None


@dataclass(slots=True)
class _SceneSelection:
    scene: SceneRef
    steam_ids: list[str]
    adapter_name: str
    bot: Bot
    target: Target


@dataclass(slots=True)
class _SceneBaseline:
    adapter_name: str
    players: list[TrackedPlayer]


availability = SceneAvailability()
baselines: dict[SceneRef, _SceneBaseline] = {}
skipped_scenes: set[SceneRef] = set()
cycle_lock = asyncio.Lock()


async def broadcast_steam_info(
    scene: SceneRef,
    old_players: list[TrackedPlayer],
    new_players: list[TrackedPlayer],
    *,
    bot: Bot | None = None,
    target: Target | None = None,
) -> bool:
    """比较单个场景的新旧好友状态并向已确认目标发送播报消息。"""
    scene_store = get_store()
    if scene_store.is_disabled(scene):
        return False

    changes = get_steam_state().compare(old_players, new_players)
    if not changes:
        return False

    text_content = format_play_changes(changes)
    if not text_content:
        return False

    cfg = get_config()
    client = get_steam_client()
    renderer = get_renderer()
    nicknames = scene_store.get_nicknames(scene)

    if cfg.steam_broadcast_type == "all":
        friends = await build_friend_status_items(
            [item.summary for item in new_players], client, nicknames
        )
        parent_avatar, parent_name = scene_store.get_info(scene)
        image_bytes = await renderer.render_friends_status(
            parent_avatar, parent_name, friends
        )
        uni_msg = UniMessage([Text(text_content), Image(raw=image_bytes)])
    elif cfg.steam_broadcast_type == "part":
        start_items = await build_start_gaming_items(changes, client, nicknames)
        if start_items:
            image_bytes = await renderer.render_start_gaming(start_items)
            uni_msg = UniMessage([Text(text_content), Image(raw=image_bytes)])
        else:
            uni_msg = UniMessage([Text(text_content)])
    else:
        uni_msg = UniMessage([Text(text_content)])

    # 渲染期间若被禁用，取消投递过期消息。
    if scene_store.is_disabled(scene):
        return False

    resolved_target = target or (
        ref_to_target(scene, bot=bot) if bot is not None else ref_to_target(scene)
    )
    try:
        await uni_msg.send(target=resolved_target, bot=bot)
    except (ActionFailed, SerializeFailed) as exc:
        logger.warning(f"向场景 {encode_ref(scene)} 发送 Steam 播报失败: {exc!r}")
        return False
    return True


def collect_scenes() -> list[_SceneSelection]:
    """筛选本轮可达且已启用的播报场景，同时清理失效基线。"""
    scene_store = get_store()
    enabled = scene_store.get_enabled_scenes()
    skipped_scenes.intersection_update(enabled)
    online_bots = list(nonebot.get_bots().values())
    selected: list[_SceneSelection] = []

    for scene in enabled:
        delivery = availability.resolve_delivery(scene, online_bots)
        steam_ids = scene_store.get_all_steam_ids(scene)
        if delivery is None:
            if scene not in skipped_scenes:
                logger.info(
                    f"暂时跳过场景 {encode_ref(scene)} 的 Steam 播报：无兼容在线 Bot 或不在可达名单中，配置保留"
                )
                skipped_scenes.add(scene)
            continue
        if not steam_ids:
            continue
        if scene in skipped_scenes:
            logger.info(f"场景 {encode_ref(scene)} 恢复可达，首轮仅建立基线")
            skipped_scenes.discard(scene)

        bot, target = delivery
        adapter_name = bot.adapter.get_name()
        previous = baselines.get(scene)
        if previous and previous.adapter_name != adapter_name:
            baselines.pop(scene)
        selected.append(
            _SceneSelection(
                scene=scene,
                steam_ids=steam_ids,
                adapter_name=adapter_name,
                bot=bot,
                target=target,
            )
        )

    active = {item.scene for item in selected}
    for scene in list(baselines):
        if scene not in active:
            baselines.pop(scene)
    return selected


async def run_cycle(*, warmup_only: bool = False) -> None:
    """拉取当前可达场景的 Steam 状态，按场景独立推进基线并触发播报。

    Note:
        调用方需持有 ``cycle_lock``。基线在发送前推进，发送失败不会重复投递。
    """
    all_selected = collect_scenes()
    active_ids = {steam_id for item in all_selected for steam_id in item.steam_ids}
    selected = [
        item for item in all_selected if not warmup_only or item.scene not in baselines
    ]
    steam_ids = sorted({steam_id for item in selected for steam_id in item.steam_ids})
    if not steam_ids:
        return

    client = get_steam_client()
    steam_state = get_steam_state()
    scene_store = get_store()
    cfg = get_config()

    summaries = [
        player
        for player in await client.get_player_summaries(steam_ids)
        if player.steam_id in active_ids
    ]
    if not summaries:
        return

    returned_ids = {player.steam_id for player in summaries}
    # 传入 active_ids，保留本次未返回玩家的原有计时快照，避免分批失败误判离线。
    steam_state.update(summaries, active_ids=active_ids)

    online_bots = list(nonebot.get_bots().values())
    for index, item in enumerate(selected):
        scene = item.scene
        delivery = availability.resolve_delivery(scene, online_bots)
        if (
            delivery is None
            or scene_store.is_disabled(scene)
            or delivery[0].adapter.get_name() != item.adapter_name
        ):
            baselines.pop(scene, None)
            continue

        fresh_ids = returned_ids.intersection(item.steam_ids)
        if not fresh_ids:
            continue

        previous = baselines.get(scene)
        fresh = steam_state.get_players(list(fresh_ids))
        merged = {
            player.summary.steam_id: player
            for player in (previous.players if previous else [])
            if player.summary.steam_id in item.steam_ids
        }
        merged.update({player.summary.steam_id: player for player in fresh})
        current = list(merged.values())
        baselines[scene] = _SceneBaseline(item.adapter_name, current)

        if previous is None or warmup_only:
            continue

        bot, target = delivery
        try:
            sent = await broadcast_steam_info(
                scene, previous.players, current, bot=bot, target=target
            )
        except Exception as exc:
            logger.exception(f"处理场景 {encode_ref(scene)} Steam 播报失败: {exc!r}")
            continue

        if sent and cfg.steam_broadcast_send_delay > 0 and index < len(selected) - 1:
            await asyncio.sleep(cfg.steam_broadcast_send_delay)


async def initialize_bot(bot: Bot) -> None:
    """Bot 连接时初始化本平台场景名单并按配置预热基线。"""
    async with cycle_lock:
        await availability.initialize(bot)
        if not get_config().steam_disable_broadcast_on_startup:
            await run_cycle(warmup_only=True)


async def disconnect_bot(bot: Bot) -> None:
    """Bot 断线时仅清理该平台场景基线，重连首轮重新建立基线。"""
    async with cycle_lock:
        adapter_name = bot.adapter.get_name()
        for scene, baseline in list(baselines.items()):
            if baseline.adapter_name == adapter_name:
                baselines.pop(scene)


async def fetch_and_broadcast_steam_info() -> None:
    async with cycle_lock:
        await run_cycle()


driver = nonebot.get_driver()
driver.on_bot_connect(initialize_bot)
driver.on_bot_disconnect(disconnect_bot)
driver.on_shutdown(close_resources)


@driver.on_startup
async def register_scheduled_jobs() -> None:
    scheduler.add_job(
        fetch_and_broadcast_steam_info,
        "interval",
        seconds=get_config().steam_request_interval,
        id="steam_info_next_poll",
        replace_existing=True,
    )
