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
from nonebot_plugin_uniref import SceneRef

from ..infra.steam_client import SteamAPIUnavailable
from ..models import OwnedGame, PlayerSummary, StoreAppInfo, TrackedPlayer
from ..services import (
    build_friend_status_items,
    build_owned_games_card_items,
    build_play_change_items,
    diff_new_owned_games,
    filter_ignored_games,
    format_owned_games_broadcast,
    format_play_changes,
)
from .availability import resolve_scene_display
from .runtime import (
    close_resources,
    get_availability,
    get_config,
    get_owned_games_store,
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
OWNED_GAMES_POLL_INTERVAL = 1800
BROADCAST_SEND_DELAY = 2.0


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
    if not scene_store.is_enabled(scene, "play"):
        return False

    cfg = get_config()
    ignored_games = scene_store.get_ignored_games(scene)
    filtered_old = filter_ignored_games(old_players, ignored_games)
    filtered_new = filter_ignored_games(new_players, ignored_games)
    changes = get_steam_state().compare(filtered_old, filtered_new)
    if not changes:
        return False

    now = time.time()
    text_content = format_play_changes(changes, now=now)
    client = get_steam_client()
    image_bytes: bytes | None = None

    if cfg.steam_broadcast_type == "all":
        try:
            parent_name, avatar_url = await resolve_scene_display(bot, scene)
            friends, parent_avatar = await asyncio.gather(
                build_friend_status_items(
                    [item.summary for item in filtered_new],
                    client,
                    gaming_only_assets=True,
                ),
                client.fetch_scene_avatar(scene.encode(), avatar_url),
            )
            image_bytes = await get_renderer().render_friends_status(
                parent_avatar,
                parent_name,
                friends,
                collapse_non_gaming=True,
            )
        except Exception as exc:
            logger.warning(
                f"渲染场景 {scene.encode()} 好友状态图失败，降级为纯文本播报: {exc!r}"
            )
    elif cfg.steam_broadcast_type == "part":
        try:
            play_items = await build_play_change_items(changes, client, now=now)
            if play_items:
                image_bytes = await get_renderer().render_play_changes(play_items)
        except Exception as exc:
            logger.warning(
                f"渲染场景 {scene.encode()} 状态变化卡片失败，降级为纯文本播报: {exc!r}"
            )

    # 渲染期间若被禁用，取消投递过期消息。
    if not scene_store.is_enabled(scene, "play"):
        return False

    uni_msg = (
        UniMessage([Text(text_content), Image(raw=image_bytes)])
        if image_bytes is not None
        else UniMessage([Text(text_content)])
    )

    try:
        await uni_msg.send(target=target, bot=bot)
    except (ActionFailed, SerializeFailed) as exc:
        logger.warning(f"向场景 {scene.encode()} 发送 Steam 播报失败: {exc!r}")
        return False
    return True


def collect_scenes() -> list[_SceneSelection]:
    """筛选本轮可达且已启用的播报场景，同时清理失效基线。"""
    scene_store = get_store()
    enabled = scene_store.get_enabled_scenes("play")
    skipped_scenes.intersection_update(enabled)
    online_bots = list(nonebot.get_bots().values())
    selected: list[_SceneSelection] = []

    availability = get_availability()
    for scene in enabled:
        delivery = availability.resolve_delivery(scene, online_bots)
        if delivery is None:
            if scene not in skipped_scenes:
                logger.info(
                    f"暂时跳过场景 {scene.encode()} 的 Steam 播报：无兼容在线 Bot 或不在可达名单中，配置保留"
                )
                skipped_scenes.add(scene)
            continue
        steam_ids = scene_store.get_all_steam_ids(scene)
        if not steam_ids:
            continue
        if scene in skipped_scenes:
            logger.info(f"场景 {scene.encode()} 恢复可达，首轮仅建立基线")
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


async def run_cycle() -> None:
    """拉取当前可达场景的 Steam 状态，按场景独立推进基线并触发播报。

    Note:
        调用方需持有 ``cycle_lock``。基线在发送前推进，发送失败不会重复投递。
    """
    selected = collect_scenes()
    active_ids = {steam_id for item in selected for steam_id in item.steam_ids}
    steam_ids = sorted(active_ids)
    if not steam_ids:
        # 全部场景停用或断线时同步裁剪状态缓存，避免恢复后把旧快照误报为停玩。
        get_steam_state().prune(active_ids)
        return

    client = get_steam_client()
    steam_state = get_steam_state()
    scene_store = get_store()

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

    availability = get_availability()
    for index, item in enumerate(selected):
        scene = item.scene
        delivery = availability.resolve_delivery(scene, nonebot.get_bots().values())
        current_steam_ids = scene_store.get_all_steam_ids(scene)
        if (
            delivery is None
            or not scene_store.is_enabled(scene, "play")
            or not current_steam_ids
            or delivery[0].adapter.get_name() != item.adapter_name
        ):
            baselines.pop(scene, None)
            continue

        active_scene_ids = set(current_steam_ids)
        fresh_ids = returned_ids.intersection(item.steam_ids, active_scene_ids)
        if not fresh_ids:
            continue

        previous = baselines.get(scene)
        fresh = steam_state.get_players(list(fresh_ids))
        merged = {
            player.summary.steam_id: player
            for player in (previous.players if previous else [])
            if player.summary.steam_id in active_scene_ids
        }
        merged.update({player.summary.steam_id: player for player in fresh})
        current = list(merged.values())
        baselines[scene] = _SceneBaseline(item.adapter_name, current)

        if previous is None:
            continue

        bot, target = delivery
        previous_active = [
            player
            for player in previous.players
            if player.summary.steam_id in active_scene_ids
        ]
        try:
            sent = await broadcast_steam_info(
                scene, previous_active, current, bot=bot, target=target
            )
        except Exception as exc:
            logger.exception(f"处理场景 {scene.encode()} Steam 播报失败: {exc!r}")
            continue

        if sent and BROADCAST_SEND_DELAY > 0 and index < len(selected) - 1:
            await asyncio.sleep(BROADCAST_SEND_DELAY)


async def initialize_bot(bot: Bot) -> None:
    """Bot 连接时初始化本平台场景名单，后续由定时轮询静默建立基线。"""
    async with cycle_lock:
        await get_availability().initialize(bot)


async def fetch_and_broadcast_steam_info() -> None:
    async with cycle_lock:
        await run_cycle()


async def run_owned_games_cycle() -> None:
    """低频轮询已拥有游戏列表，首次建基线，后续按场景独立播报新游戏入库清单卡片。

    主要阶段：
    1. 收集开启入库播报且当前可达的场景（独立于游玩状态播报开关）与去重 Steam ID；
    2. 并发拉取 GetOwnedGames，跳过私密/失败账号，首次建基线、后续算差集并落盘；
    3. 仅对新增 AppID 查商店 appdetails，默认过滤 Demo 并取中文名/国区价格；
    4. 按场景渲染清单卡片并发送纯图片（渲染失败时降级为纯文本）。
    """
    cfg = get_config()
    if not cfg.steam_api_key:
        return

    scene_store = get_store()
    owned_store = get_owned_games_store()
    availability = get_availability()
    online_bots = list(nonebot.get_bots().values())

    selected: list[tuple[SceneRef, list[str], Bot, Target]] = []
    for scene in scene_store.get_enabled_scenes("library"):
        delivery = availability.resolve_delivery(scene, online_bots)
        if delivery is None:
            continue
        steam_ids = scene_store.get_all_steam_ids(scene)
        if steam_ids:
            bot, target = delivery
            selected.append((scene, steam_ids, bot, target))

    unique_ids = sorted({sid for _, ids, _, _ in selected for sid in ids})
    if not unique_ids:
        return

    client = get_steam_client()
    results = await asyncio.gather(
        *(client.get_owned_games(sid) for sid in unique_ids),
        return_exceptions=True,
    )

    raw_additions: dict[str, list[OwnedGame]] = {}
    try:
        with owned_store.transaction():
            for steam_id, current_games in zip(unique_ids, results, strict=True):
                if isinstance(current_games, asyncio.CancelledError):
                    raise current_games
                if isinstance(current_games, SteamAPIUnavailable):
                    logger.debug(
                        f"轮询 Steam 账号 {steam_id} 游戏库失败，跳过本轮: {current_games}"
                    )
                    continue
                if isinstance(current_games, BaseException):
                    logger.warning(
                        f"轮询 Steam 账号 {steam_id} 游戏库异常，跳过本轮: {current_games!r}"
                    )
                    continue
                if current_games is None:
                    continue
                # 轮询期间已被全部解绑的账号不再写入或复活孤立基线。
                if not scene_store.has_steam_id_anywhere(steam_id):
                    continue
                current_ids = [game.app_id for game in current_games]
                if not owned_store.has_baseline(steam_id):
                    owned_store.merge_baseline(steam_id, current_ids)
                    logger.info(
                        f"首次建立 Steam 账号 {steam_id} 游戏库基线，共 {len(current_games)} 款游戏"
                    )
                    continue

                added = diff_new_owned_games(
                    owned_store.get_known_ids(steam_id), current_games
                )
                owned_store.merge_baseline(steam_id, current_ids)
                if added:
                    raw_additions[steam_id] = added
    except OSError as exc:
        logger.warning(f"保存 Steam 已拥有游戏基线失败，跳过本轮入库播报: {exc!r}")
        return

    if not raw_additions:
        return

    # 仅对本轮新增 AppID 查一次商店信息，过滤 Demo 并获取中文名与国区价格。
    added_app_ids = list(
        dict.fromkeys(game.app_id for games in raw_additions.values() for game in games)
    )
    store_infos = await asyncio.gather(
        *(client.fetch_store_app_info(app_id) for app_id in added_app_ids)
    )
    store_info_by_id: dict[str, StoreAppInfo | None] = dict(
        zip(added_app_ids, store_infos, strict=True)
    )

    filtered_additions: dict[str, list[OwnedGame]] = {}
    for steam_id, games in raw_additions.items():
        non_demo = [
            game
            for game in games
            if (info := store_info_by_id.get(game.app_id)) is None
            or info.app_type != "demo"
        ]
        if non_demo:
            filtered_additions[steam_id] = non_demo
    if not filtered_additions:
        return

    # 优先复用游玩状态轮询内存里的玩家摘要，缺失时批量补查一次 GetPlayerSummaries。
    summary_by_id: dict[str, PlayerSummary] = {
        tracked.summary.steam_id: tracked.summary
        for tracked in get_steam_state().get_players(list(filtered_additions))
    }
    missing_ids = [sid for sid in filtered_additions if sid not in summary_by_id]
    if missing_ids:
        for player in await client.get_player_summaries(missing_ids):
            summary_by_id[player.steam_id] = player

    renderer = get_renderer()
    for index, (scene, _steam_ids, _bot, _target) in enumerate(selected):
        if not scene_store.is_enabled(scene, "library"):
            continue
        delivery = availability.resolve_delivery(scene, nonebot.get_bots().values())
        if delivery is None:
            continue
        bot, target = delivery
        current_steam_ids = scene_store.get_all_steam_ids(scene)

        scene_additions: list[tuple[PlayerSummary, list[OwnedGame]]] = []
        for steam_id in current_steam_ids:
            games = filtered_additions.get(steam_id)
            if not games:
                continue
            player = summary_by_id.get(steam_id) or PlayerSummary(
                steam_id=steam_id,
                persona_name=steam_id,
                avatar_full="",
                avatar_hash="",
                persona_state=0,
            )
            scene_additions.append((player, games))

        if not scene_additions:
            continue

        try:
            card_items = await build_owned_games_card_items(
                scene_additions, client, store_info_by_id
            )
            image_bytes = await renderer.render_owned_games(card_items)
        except Exception as exc:
            logger.warning(
                f"渲染场景 {scene.encode()} 新游戏入库卡片失败，降级为纯文本播报: {exc!r}"
            )
            text_content = format_owned_games_broadcast(
                [(player.persona_name, games) for player, games in scene_additions],
                store_info_by_id,
            )
            uni_msg = UniMessage([Text(text_content)])
        else:
            uni_msg = UniMessage([Image(raw=image_bytes)])

        # 渲染期间若关闭入库播报，取消投递过期消息。
        if not scene_store.is_enabled(scene, "library"):
            continue

        try:
            await uni_msg.send(target=target, bot=bot)
        except (ActionFailed, SerializeFailed) as exc:
            logger.warning(
                f"向场景 {scene.encode()} 发送 Steam 新游戏入库播报失败: {exc!r}"
            )
            continue
        except Exception as exc:
            logger.exception(
                f"向场景 {scene.encode()} 发送 Steam 新游戏入库播报异常: {exc!r}"
            )
            continue

        if BROADCAST_SEND_DELAY > 0 and index < len(selected) - 1:
            await asyncio.sleep(BROADCAST_SEND_DELAY)


driver = nonebot.get_driver()
driver.on_bot_connect(initialize_bot)
driver.on_shutdown(close_resources)


@driver.on_startup
async def register_scheduled_jobs() -> None:
    cfg = get_config()
    scheduler.add_job(
        fetch_and_broadcast_steam_info,
        "interval",
        seconds=cfg.steam_request_interval,
        id="steam_info_next_poll",
        replace_existing=True,
    )
    scheduler.add_job(
        run_owned_games_cycle,
        "interval",
        seconds=OWNED_GAMES_POLL_INTERVAL,
        id="steam_info_next_owned_games",
        replace_existing=True,
    )
