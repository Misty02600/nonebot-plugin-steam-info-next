# ADR-0001：用启动 `get_scenes()` 白名单控制群可达性，并限定自动退群清理边界

状态：已采纳 | 日期：2026-12-12

## 背景与卡点

插件持久化保存在 `groups.json` 中的群/频道配置可能跨多平台、多机器或测试小号复用，也会长期残留 Bot 已被踢出的历史死群。若后台每 3 分钟（游玩状态）与每 30 分钟（新游戏入库）直接对全部持久化场景轮询，会为死群持续消耗 Steam Web API 配额并反复刷 `ActionFailed` 日志；但另一方面，误删整群持久化配置代价极高（全群绑定与忽略列表清空）。

## 决定

1. **群可达性由 `SceneAvailability` 在内存维护**：Bot 首次连接时通过 `uninfo.get_interface(bot).get_scenes()` 拉取当前所在群/频道 ID 白名单（不支持枚举或返回空列表的适配器按 `None` 放行），运行期收到群命令或商店链接时经 `mark_reachable` 补录新群；两类定时轮询均先通过 `resolve_delivery` 筛选后再汇总 `steam_ids`，不在白名单的场景直接跳过且**绝不修改磁盘配置**。
2. **不挂 `on_bot_disconnect` 清理基线**：强退进程本身会清空内存；协议端离线超过 1 轮（3 分钟）后，`collect_scenes()` / `run_cycle()` 已自动回收失效 `baselines` 与 `SteamInfoState`；不做断线即清可避免短时 WebSocket 闪断重连漏报一轮状态。
3. **仅对普通成员离开做静默解绑，不监听 Bot 自身退群删群/关开关**：`member_leave_handle` 按无强适配器依赖的常见离开事件名静默清理单人绑定及孤立游戏库基线（`GUILD` 按 `parent_scene_ref` 联动清理，Telegram `GROUP` 退群顺带按 `GUILD:<chat_id>` 清理论坛话题），显式忽略 `kick_me` 与 `user == bot.self_id`。

## 放弃的方案

- **监听多平台 Bot 自身退群事件自动删群或关开关**：NoneBot / Uninfo 无统一事件抽象，各平台事件类与字段高度碎片化（如 OneBot V11 `kick_me`、Discord 需区分 `GuildDeleteEvent.unavailable`、Telegram `my_chat_member`、QQ 官方 `GroupDelRobotEvent`），且离线/重启期间被踢永远收不到事件；删群风险过高，落盘关开关也会导致误踢重拉后无法自动恢复播报。
- **去掉 `SceneAvailability` 仅靠发送期 `ActionFailed` 兜底**：无法阻止后台继续为已退出死群的独有成员轮询 Steam Web API 与游戏库，也不适合生产 `groups.json` 跨测试号复用。
- **在 `on_bot_disconnect` 中立即清空平台基线**：与 `collect_scenes()` 周期清理重复，反而会让 3 分钟内的协议端闪断重连退化为静默重建基线、丢失状态变化。

## 代价与约束

- Bot 在线运行中途被踢出群时，在重启前仍可能触发发送期 `ActionFailed` 警告日志，重启后由 `get_scenes()` 自动过滤。
- 不支持 `get_scenes()` 枚举的平台（如 Telegram、QQ 官方群聊、云湖）按“未知”放行，依赖发送期错误处理；QQ 官方频道 `GuildMemberRemoveEvent` 留待上游 `nonebot-plugin-uniref` 支持。
- 关键落地位置：`src/nonebot_plugin_steam_info_next/bot/availability.py`、`src/nonebot_plugin_steam_info_next/bot/tasks.py`、`src/nonebot_plugin_steam_info_next/bot/handlers/bind.py`
