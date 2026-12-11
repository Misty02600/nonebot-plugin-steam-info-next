"""跨平台 Steam 好友状态播报与资料卡片 NoneBot2 插件。"""

from nonebot import require
from nonebot.plugin import PluginMetadata, inherit_supported_adapters

require("nonebot_plugin_alconna")
require("nonebot_plugin_uninfo")
require("nonebot_plugin_uniref")
require("nonebot_plugin_localstore")
require("nonebot_plugin_apscheduler")

from .config import Config

__all__ = ["Config", "__plugin_meta__", "bot"]

__plugin_meta__ = PluginMetadata(
    name="Steam Info Next",
    description="跨平台播报绑定的 Steam 好友状态与资料卡片",
    usage=(
        "steam [help] | steam bind <SteamID|好友代码> | "
        "steam add <SteamID|好友代码> | "
        "steam unbind [<@用户|SteamID|好友代码>] | "
        "steam list | steam check | "
        "steam info [<@用户|SteamID|好友代码>] | "
        "steam wall [<@用户|SteamID|好友代码>] | "
        "steam game <游戏名|商店链接> | "
        "steam ignore [(add|del) <游戏名|AppID>] | "
        "steam library [on|off] | "
        "steam (enable|disable)"
    ),
    type="application",
    homepage="https://github.com/Misty02600/nonebot-plugin-steam-info-next",
    config=Config,
    supported_adapters=inherit_supported_adapters("nonebot_plugin_uniref"),
    extra={"author": "Misty02600"},
)

from . import bot as bot
