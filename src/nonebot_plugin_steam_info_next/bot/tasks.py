"""定时轮询、连接生命周期钩子与主动播报投递。"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass

import nonebot
from nonebot.adapters import Bot
from nonebot.exception import ActionFailed
from nonebot.log import logger
from nonebot_plugin_alconna import Image, SerializeFailed, Target, Text, UniMessage
from nonebot_plugin_apscheduler import scheduler
from nonebot_plugin_uniref import SceneRef, encode_ref

from ..models import TrackedPlayer
from ..services import (
    build_friend_status_items,
    build_play_change_items,
    filter_ignored_games,
    format_play_changes,
)
from .availability import resolve_scene_display
from .runtime import (
    close_resources,
    get_availability,
    get_config,
    get_renderer,
    get_steam_client,
    get_steam_state,
    get_store,
)


@dataclass(slots=True)
class _SceneSelection:
    scene: SceneRef
    steam_ids: list[str]
    adapter_name: str


@dataclass(slots=True)
class _SceneBaseline:
    adapter_name: str
    players: list[TrackedPlayer]


baselines: dict[SceneRef, _SceneBaseline] = {}
skipped_scenes: set[SceneRef] = set()
cycle_lock = asyncio.Lock()


async def broadcast_steam_info(
    scene: SceneRef,
    old_players: list[TrackedPlayer],
    new_players: list[TrackedPlayer],
    *,
    bot: Bot,
    target: Target,
) -> bool:
    """比较单个场景的新旧好友状态并向已确认目标发送播报消息。"""
    scene_store = get_store()
    if scene_store.is_disabled(scene):
        return False

    cfg = get_config()
    ignored_games = [
        *cfg.steam_default_ignored_games,
        *scene_store.get_ignored_games(scene),
    ]
    filtered_old = filter_ignored_games(old_players, ignored_games)
    filtered_new = filter_ignored_games(new_players, ignored_games)
    changes = get_steam_state().compare(filtered_old, filtered_new)
    if not changes:
        return False

    now = time.time()
    text_content = format_play_changes(changes, now=now)
    client = get_steam_client()
    renderer = get_renderer()
    image_bytes: bytes | None = None

    if cfg.steam_broadcast_type == "all":
        try:
            parent_name, avatar_url = await resolve_scene_display(bot, scene)
            friends, parent_avatar = await asyncio.gather(
                build_friend_status_items(
                    [item.summary for item in new_players], client
                ),
                client.fetch_scene_avatar(encode_ref(scene), avatar_url),
            )
            image_bytes = await renderer.render_friends_status(
                parent_avatar, parent_name, friends
            )
        except Exception as exc:
            logger.warning(
                f"渲染场景 {encode_ref(scene)} 好友状态图失败，降级为纯文本播报: {exc!r}"
            )
    elif cfg.steam_broadcast_type == "part":
        try:
            play_items = await build_play_change_items(changes, client, now=now)
            if play_items:
                image_bytes = await renderer.render_play_changes(play_items)
        except Exception as exc:
            logger.warning(
                f"渲染场景 {encode_ref(scene)} 状态变化卡片失败，降级为纯文本播报: {exc!r}"
            )

    # 渲染期间若被禁用，取消投递过期消息。
    if scene_store.is_disabled(scene):
        return False

    uni_msg = (
        UniMessage([Text(text_content), Image(raw=image_bytes)])
        if image_bytes is not None
        else UniMessage([Text(text_content)])
    )

    try:
        await uni_msg.send(target=target, bot=bot)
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

    availability = get_availability()
    for scene in enabled:
        delivery = availability.resolve_delivery(scene, online_bots)
        if delivery is None:
            if scene not in skipped_scenes:
                logger.info(
                    f"暂时跳过场景 {encode_ref(scene)} 的 Steam 播报：无兼容在线 Bot 或不在可达名单中，配置保留"
                )
                skipped_scenes.add(scene)
            continue
        steam_ids = scene_store.get_all_steam_ids(scene)
        if not steam_ids:
            continue
        if scene in skipped_scenes:
            logger.info(f"场景 {encode_ref(scene)} 恢复可达，首轮仅建立基线")
            skipped_scenes.discard(scene)

        bot, _ = delivery
        adapter_name = bot.adapter.get_name()
        previous = baselines.get(scene)
        if previous and previous.adapter_name != adapter_name:
            baselines.pop(scene)
        selected.append(
            _SceneSelection(
                scene=scene,
                steam_ids=steam_ids,
                adapter_name=adapter_name,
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
    availability = get_availability()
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
        await get_availability().initialize(bot)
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
