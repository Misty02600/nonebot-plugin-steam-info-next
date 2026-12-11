# nonebot-plugin-steam-info-next

跨平台 Steam 好友状态播报与资料卡片 NoneBot2 插件，基于 `nonebot-plugin-uniref` 实现多平台场景隔离，并使用 `takumi-py` 原生渲染静态 HTML/CSS 卡片（无需浏览器进程或 Pillow）。

## 特性

- **多平台共存（每平台单 Bot）**：基于 `SceneRef` / `UserRef` 区分不同平台的群聊与文字频道，按平台独立判断可达性与播报基线，绝不因某个 Bot 断线或查询失败而改写持久化配置。
- **原生轻量出图**：通过 `takumi-py` + Jinja2/CSS 渲染群好友状态总览、开玩通知卡片（支持多人自动堆叠）和个人主页卡片。
- **稳健轮询**：支持多 Steam Web API Key 轮换、429 `Retry-After` 限流退避、分批拉取与磁盘图片 TTL 缓存。

## 配置

在 `.env` / `.env.*` 中配置：

```dotenv
STEAM_API_KEY=["你的 Steam Web API Key"]
# 可选配置
# STEAM_PROXY=http://127.0.0.1:7890
# STEAM_REQUEST_INTERVAL=60
# STEAM_BROADCAST_SEND_DELAY=2.0
# STEAM_BROADCAST_TYPE=part        # all / part / none
# STEAM_DISABLE_BROADCAST_ON_STARTUP=false
# STEAM_STOP_CONFIRM_COUNT=2       # 停玩连续确认次数，设为 1 时立即播报
# STEAM_FONT_REGULAR_PATH=fonts/MiSans-Regular.ttf
# STEAM_FONT_LIGHT_PATH=fonts/MiSans-Light.ttf
# STEAM_FONT_BOLD_PATH=fonts/MiSans-Bold.ttf
```

## 指令

| 指令 | 别名 | 说明 | 权限 |
| --- | --- | --- | --- |
| `steambind <ID/好友代码>` | `绑定steam` | 绑定当前群/频道的 Steam 账号 | 成员 |
| `steamadd <ID/好友代码>` | `添加steam` | 添加 Steam 账号 | 管理员 |
| `steamunbind [@某人/ID]` | `解绑steam` | 解绑当前群/频道的 Steam 账号 | 成员 / 管理员 |
| `steamlist` | `steam列表` | 列出已绑定的 Steam 账号 | 成员 |
| `steamcheck` | `查看steam` / `查steam` | 渲染当前场景好友状态总览图 | 成员 |
| `steaminfo [@某人/ID]` | `steam信息` | 渲染 Steam 个人主页卡片 | 成员 |
| `steamenable` | `启用steam` | 启用当前场景 Steam 播报 | 管理员 |
| `steamdisable` | `禁用steam` | 禁用当前场景 Steam 播报 | 管理员 |
| `steamupdate <名称> <图片>` | `更新群信息` | 更新当前场景的展示名称与头像 | 管理员 |
| `steamhelp` | `steam帮助` | 查看帮助说明 | 成员 |

## 开发与校验

```bash
just sync
just lint
just check
just test
```
