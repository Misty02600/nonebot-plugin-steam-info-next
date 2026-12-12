<div align="center">
    <a href="https://v2.nonebot.dev/store">
    <img src="https://github.com/Misty02600/nonebot-plugin-template/releases/download/assets/NoneBotPlugin.png" width="310" alt="logo"></a>

## ✨ nonebot-plugin-steam-info-next ✨
[![LICENSE](https://img.shields.io/github/license/Misty02600/nonebot-plugin-steam-info-next.svg)](./LICENSE)
[![python](https://img.shields.io/badge/python-3.11+-blue.svg?logo=python&logoColor=white)](https://www.python.org)

[![uv](https://img.shields.io/badge/package%20manager-uv-black?logo=uv)](https://github.com/astral-sh/uv)
[![ruff](https://img.shields.io/badge/code%20style-ruff-black?logo=ruff)](https://github.com/astral-sh/ruff)

</div>

## 📖 介绍

跨平台 Steam 好友状态播报与资料卡片 NoneBot2 插件。

- **跨平台**：基于 [nonebot-plugin-uniref](https://github.com/Misty02600/nonebot-plugin-uniref) 和 [nonebot-plugin-alconna](https://github.com/nonebot/plugin-alconna) 跨平台开发
- **游玩状态播报**：支持按群开关和忽略游戏，提供三种播报方式
- **新游戏入库播报**：检测并推送用户新入库游戏
- **好友与个人资料卡片**：高度还原 Steam 风格，支持查看群友状态、个人主页、游戏拼图墙
- **游戏查询与链接解析**：可查询游戏价格、好评率、在线人数、拥有游戏成员、史低与价格走势，支持中英文和别名查找游戏

## 💿 安装

<details open>
<summary>使用 nb-cli 安装</summary>
在 nonebot2 项目的根目录下打开命令行, 输入以下指令即可安装

    nb plugin install nonebot-plugin-steam-info-next --upgrade
使用 **pypi** 源安装

    nb plugin install nonebot-plugin-steam-info-next --upgrade -i "https://pypi.org/simple"
使用**清华源**安装

    nb plugin install nonebot-plugin-steam-info-next --upgrade -i "https://pypi.tuna.tsinghua.edu.cn/simple"


</details>

<details>
<summary>使用包管理器安装</summary>
在 nonebot2 项目的插件目录下, 打开命令行, 根据你使用的包管理器, 输入相应的安装命令

<details open>
<summary>uv</summary>

    uv add nonebot-plugin-steam-info-next
安装仓库 main 分支

    uv add git+https://github.com/Misty02600/nonebot-plugin-steam-info-next@main
</details>

<details>
<summary>pdm</summary>

    pdm add nonebot-plugin-steam-info-next
安装仓库 main 分支

    pdm add git+https://github.com/Misty02600/nonebot-plugin-steam-info-next@main
</details>
<details>
<summary>poetry</summary>

    poetry add nonebot-plugin-steam-info-next
安装仓库 main 分支

    poetry add git+https://github.com/Misty02600/nonebot-plugin-steam-info-next@main
</details>

打开 nonebot2 项目根目录下的 `pyproject.toml` 文件, 在 `[tool.nonebot]` 部分追加写入

    plugins = ["nonebot_plugin_steam_info_next"]

</details>


## ⚙️ 配置

插件使用 [nonebot_plugin_localstore](https://github.com/nonebot/plugin-localstore) 储存数据和缓存。

在 nonebot2 项目的 `.env` 文件中添加下表中的配置：

| 配置项                   | 必填 | 默认值 | 说明                                                                                |
| :----------------------- | :--: | :----: | :---------------------------------------------------------------------------------- |
| `STEAM_API_KEY`          |  是  |  `[]`  | Steam Web API Key，支持单个字符串或列表（多 Key 自动轮换）                          |
| `STEAM_PROXY`            |  否  |   -    | HTTP 代理地址，例如 `http://127.0.0.1:7890`                                         |
| `STEAM_REQUEST_INTERVAL` |  否  | `180`  | Steam 游玩状态轮询间隔（秒，`>= 30`）                                               |
| `STEAM_BROADCAST_TYPE`   |  否  | `part` | 游玩播报配图模式：`all`（全员状态图）/ `part`（三态游戏背景卡片）/ `none`（纯文本） |
| `STEAM_ITAD_API_KEY`     |  否  |   -    | 可选的 IsThereAnyDeal API Key，配置后商店卡片启用国区史低与近 1 年价格走势          |

```dotenv
STEAM_API_KEY=["你的 Steam Web API Key"]  # 也支持单个字符串
# STEAM_PROXY=http://127.0.0.1:7890
# STEAM_ITAD_API_KEY=
```

> 字体说明：插件直接自动使用系统自带中文字体（Windows 微软雅黑 / macOS 苹方 / Linux 通过 `fc-match` 匹配）。

## 🎉 使用

### 指令表

| 指令                                        |  权限  | 说明                          |
| :------------------------------------------ | :----: | :---------------------------- |
| `steam [help]`                              |  成员  | 查看帮助说明                                      |
| `steam bind <SteamID\|好友代码> [@用户]`    |  成员  | 绑定当前群或频道的 Steam 账号（指定他人需管理员） |
| `steam unbind [<@用户\|SteamID\|好友代码>]` |  成员  | 解绑当前群或频道的 Steam 账号（带参数需管理员）   |
| `steam list`                                |  成员  | 列出已绑定的 Steam 账号       |
| `steam check`                               |  成员  | 渲染当前场景好友状态总览图    |
| `steam info [<@用户\|SteamID\|好友代码>]`   |  成员  | 渲染 Steam 个人主页卡片       |
| `steam wall [<@用户\|SteamID\|好友代码>]`   |  成员  | 查看 Steam 游玩时长拼图墙     |
| `steam game <游戏名>`                       |  成员  | 查看 Steam 游戏信息与价格     |
| `steam ignore [(add\|del) <游戏名\|AppID>]` | 管理员 | 查看或管理忽略播报的游戏列表  |
| `steam play [on\|off]`                      | 管理员 | 查看或管理游玩状态播报开关    |
| `steam library [on\|off]`                   | 管理员 | 查看或管理新游戏入库播报开关  |

- 所有指令与链接解析均作用于群聊与文字频道（不支持私聊）。
- 发送商店链接会自动解析并发送游戏商店卡片。
- 支持成员离开时自动解绑。
- 新游戏入库播报每 30 分钟轮询一次。

## 🎨 效果图

### 播报卡片

<table>
  <tr>
    <td align="center" valign="top">
      <img src="./images/play_changes.png" width="300" alt="游玩状态播报（part）"><br>
      <sub>游玩状态播报（part）</sub>
    </td>
    <td align="center" valign="top">
      <img src="./images/friends_status_all.png" width="260" alt="游玩状态播报（all）"><br>
      <sub>游玩状态播报（all）</sub>
    </td>
    <td align="center" valign="top">
      <img src="./images/owned_games.png" width="300" alt="新游戏入库播报"><br>
      <sub>新游戏入库播报</sub>
    </td>
  </tr>
</table>

### 好友状态总览与游戏查询

<table>
  <tr>
    <td align="center" valign="top">
      <img src="./images/friends_status.png" width="360" alt="好友状态总览"><br>
      <sub>群友状态总览</sub>
    </td>
    <td align="center" valign="top">
      <img src="./images/store_game.png" width="420" alt="游戏查询"><br>
      <sub>游戏查询</sub>
    </td>
  </tr>
</table>

### Steam 个人主页卡片

<table>
  <tr>
    <td align="center">
      <img src="./images/player_profile.jpg" width="840" alt="Steam 个人主页卡片">
    </td>
  </tr>
</table>

### 游玩时长拼图墙

<table>
  <tr>
    <td align="center">
      <img src="./images/playtime_wall.jpg" width="460" alt="Steam 游玩时长拼图墙">
    </td>
  </tr>
</table>
