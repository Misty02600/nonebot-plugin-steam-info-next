from importlib import import_module
from pathlib import Path

import pytest
from nonebot import get_plugin_by_module_name
from nonebot.adapters.onebot.v11 import Message
from nonebug import App

from .fake import fake_group_message_event_v11

PLUGIN_MODULE = "nonebot_plugin_steam_info_next"


def test_plugin_loaded(app: App):
    plugin = get_plugin_by_module_name(PLUGIN_MODULE)
    assert plugin is not None
    assert plugin.metadata is not None
    assert plugin.module.__plugin_meta__ is plugin.metadata
    expected = Path(__file__).parents[1] / "src" / PLUGIN_MODULE / "__init__.py"
    assert plugin.module.__file__ is not None
    assert Path(plugin.module.__file__).resolve() == expected.resolve()


@pytest.mark.parametrize(
    ("command", "reply"),
    [("模板测试", "模板插件已加载"), ("模板测试 hello", "收到参数：hello")],
)
async def test_template_demo(app: App, command: str, reply: str):
    matcher = import_module(f"{PLUGIN_MODULE}.handlers").template_demo
    async with app.test_matcher(matcher) as ctx:
        bot = ctx.create_bot()
        event = fake_group_message_event_v11(
            message=Message(command), raw_message=command
        )
        ctx.receive_event(bot, event)
        ctx.should_call_send(event, reply, result=None)
        ctx.should_finished(matcher)
