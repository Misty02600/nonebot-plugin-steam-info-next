from __future__ import annotations

import json
from pathlib import Path

import pytest


def test_scene_store_bind_update_disable_and_reload(tmp_path: Path, identities) -> None:
    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    path = tmp_path / "groups.json"
    store = SceneStore(path)

    assert not store.bind(identities.qq, identities.user, "76561198000000001")
    assert store.set_nickname(identities.qq, identities.user, "小王")
    assert not store.set_nickname(identities.qq, identities.user2, "未绑定")

    # 更新已有绑定时保留昵称
    assert store.bind(identities.qq, identities.user, "76561198000000002")
    updated = store.get_bind(identities.qq, identities.user)
    assert updated is not None
    assert updated.steam_id == "76561198000000002"
    assert updated.nickname == "小王"
    assert store.get_nicknames(identities.qq) == {"76561198000000002": "小王"}

    # 同 ID 不同平台互不冲突
    assert not store.bind(
        identities.discord, identities.discord_user, "76561198000000009"
    )
    assert store.get_all_steam_ids(identities.qq) == ["76561198000000002"]
    assert store.get_all_steam_ids(identities.discord) == ["76561198000000009"]

    avatar_bytes = b"\x89PNG\r\n\x1a\nfake-avatar"
    store.update_info(identities.qq, avatar_bytes, "测试群")

    store.disable(identities.qq)
    assert store.is_disabled(identities.qq)
    assert store.get_enabled_scenes() == [identities.discord]

    # 重新实例化后从磁盘无损还原
    reloaded = SceneStore(path)
    assert reloaded.is_disabled(identities.qq)
    assert reloaded.get_info(identities.qq) == (avatar_bytes, "测试群")
    reloaded.enable(identities.qq)
    assert not reloaded.is_disabled(identities.qq)

    reloaded.remove_bind(identities.qq, identities.user)
    assert reloaded.get_bind(identities.qq, identities.user) is None


def test_scene_store_rejects_legacy_v1_file_without_modifying_it(
    tmp_path: Path,
) -> None:
    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    path = tmp_path / "groups.json"
    legacy_raw = json.dumps({"groups": {"1001": {"binds": []}}}).encode("utf-8")
    path.write_bytes(legacy_raw)

    with pytest.raises(ValueError, match="离线转换"):
        SceneStore(path)
    assert path.read_bytes() == legacy_raw


def test_scene_store_rejects_unmigrated_legacy_files_in_dir(tmp_path: Path) -> None:
    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    (tmp_path / "bind_data.json.migrated").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="发现旧 Steam 数据"):
        SceneStore(tmp_path / "groups.json")
