from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

import httpx
import nonebot
import pytest
from nonebot.adapters.discord import Adapter as DiscordAdapter
from nonebot.adapters.onebot.v11 import Adapter as OnebotV11Adapter
from nonebug import NONEBOT_INIT_KWARGS


def pytest_configure(config: pytest.Config) -> None:
    """在 NoneBug 初始化 NoneBot 之前隔离环境变量与临时存储目录。"""
    env = pytest.MonkeyPatch()
    env.setenv("ENVIRONMENT", "test")
    for key in list(os.environ):
        if key.upper().startswith("STEAM_"):
            env.delenv(key, raising=False)
    config.add_cleanup(env.undo)

    storage = TemporaryDirectory(prefix="steam-info-next-tests-")
    config.add_cleanup(storage.cleanup)
    root = Path(storage.name)
    config.stash[NONEBOT_INIT_KWARGS] = {
        "_env_file": [Path(__file__).resolve().parents[1] / ".env.test"],
        "driver": "~fastapi+~httpx+~websockets",
        "discord_bots": [],
        "steam_api_key": ["offline-test-key"],
        "steam_disable_broadcast_on_startup": True,
        "localstore_data_dir": root / "data",
        "localstore_cache_dir": root / "cache",
        "localstore_config_dir": root / "config",
        "alconna_apply_fetch_targets": False,
        "log_level": "INFO",
    }


@pytest.fixture(autouse=True)
def block_unmocked_http(monkeypatch: pytest.MonkeyPatch) -> None:
    """阻止测试期间发出任何未 mock 的外网 HTTP 请求。"""

    async def async_send(*args: object, **kwargs: object) -> None:
        pytest.fail("测试禁止未 mock 的异步 HTTP 请求")

    def sync_send(*args: object, **kwargs: object) -> None:
        pytest.fail("测试禁止未 mock 的同步 HTTP 请求")

    monkeypatch.setattr(httpx.AsyncClient, "send", async_send)
    monkeypatch.setattr(httpx.Client, "send", sync_send)


@pytest.fixture(scope="session", autouse=True)
async def after_nonebot_init(after_nonebot_init: None) -> None:
    driver = nonebot.get_driver()
    driver.register_adapter(OnebotV11Adapter)
    driver.register_adapter(DiscordAdapter)
    plugin = nonebot.load_from_toml("pyproject.toml")
    assert plugin is not None


@pytest.fixture
def identities() -> SimpleNamespace:
    from nonebot_plugin_uniref import SceneKind, SceneRef, UserRef

    return SimpleNamespace(
        qq=SceneRef("QQClient", SceneKind.GROUP, "1001"),
        qq2=SceneRef("QQClient", SceneKind.GROUP, "1002"),
        discord=SceneRef("Discord", SceneKind.CHANNEL_TEXT, "1001"),
        discord2=SceneRef("Discord", SceneKind.CHANNEL_TEXT, "1002"),
        user=UserRef("QQClient", "42"),
        user2=UserRef("QQClient", "43"),
        discord_user=UserRef("Discord", "42"),
    )


@pytest.fixture
def scene_store(tmp_path: Path):
    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    return SceneStore(tmp_path / "groups.json")
