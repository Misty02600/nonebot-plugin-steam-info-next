from __future__ import annotations

import json
from pathlib import Path

import pytest


def test_scene_store_bind_watch_claim_and_reload(tmp_path: Path, identities) -> None:
    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    path = tmp_path / "groups.json"
    store = SceneStore(path)

    # 个人绑定与改绑
    assert store.bind(identities.qq, identities.user, "76561198000000001") == "bound"
    assert store.bind(identities.qq, identities.user, "76561198000000002") == "updated"
    updated = store.get_bind(identities.qq, identities.user)
    assert updated is not None
    assert updated.steam_id == "76561198000000002"

    # 其他成员不可抢占已被绑定的 Steam ID
    assert (
        store.bind(identities.qq, identities.user2, "76561198000000002") == "occupied"
    )

    # 管理员追加独立监听号、重复添加以及遇到真人已绑拒绝
    assert store.add_watch(identities.qq, "76561198000000003") == "added"
    assert store.add_watch(identities.qq, "76561198000000003") == "exists"
    assert store.add_watch(identities.qq, "76561198000000002") == "occupied"

    # 真人认领无主监听号：若本人有旧主号则替换旧主号
    assert store.bind(identities.qq, identities.user2, "76561198000000004") == "bound"
    assert store.bind(identities.qq, identities.user2, "76561198000000003") == "claimed"
    claimed = store.get_bind(identities.qq, identities.user2)
    assert claimed is not None
    assert claimed.steam_id == "76561198000000003"
    assert "76561198000000004" not in store.get_all_steam_ids(identities.qq)

    # 再追加一个纯监听号，验证 user_ref=None 持久化与重载
    assert store.add_watch(identities.qq, "76561198000000005") == "added"

    # 同 ID 不同平台互不冲突
    assert (
        store.bind(identities.discord, identities.discord_user, "76561198000000002")
        == "bound"
    )
    assert store.get_all_steam_ids(identities.discord) == ["76561198000000002"]

    avatar_bytes = b"\x89PNG\r\n\x1a\nfake-avatar"
    store.update_info(identities.qq, avatar_bytes, "测试群")
    store.disable(identities.qq)
    assert store.is_disabled(identities.qq)
    assert store.get_enabled_scenes() == [identities.discord]

    # 重新实例化后从磁盘无损还原（含 user_ref=None 的监听号）
    reloaded = SceneStore(path)
    assert reloaded.is_disabled(identities.qq)
    assert reloaded.get_info(identities.qq) == (avatar_bytes, "测试群")
    binds = reloaded.get_binds(identities.qq)
    assert len(binds) == 3
    watch = next(r for r in binds if r.steam_id == "76561198000000005")
    assert watch.user_ref is None

    reloaded.enable(identities.qq)
    assert not reloaded.is_disabled(identities.qq)

    removed_user = reloaded.remove_bind(identities.qq, identities.user)
    assert removed_user is not None
    assert removed_user.steam_id == "76561198000000002"
    assert reloaded.get_bind(identities.qq, identities.user) is None

    removed_watch = reloaded.remove_bind_by_steam_id(identities.qq, "76561198000000005")
    assert removed_watch is not None
    assert removed_watch.user_ref is None
    assert reloaded.remove_bind_by_steam_id(identities.qq, "76561198000000005") is None


def test_scene_store_rejects_duplicate_steam_id_in_same_scene(
    tmp_path: Path, identities
) -> None:
    from nonebot_plugin_uniref import encode_ref

    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    path = tmp_path / "groups.json"
    scene_key = encode_ref(identities.qq)
    raw = json.dumps(
        {
            "version": 2,
            "scenes": {
                scene_key: {
                    "binds": [
                        {
                            "user_ref": encode_ref(identities.user),
                            "steam_id": "76561198000000001",
                        },
                        {
                            "user_ref": encode_ref(identities.user2),
                            "steam_id": "76561198000000001",
                        },
                    ]
                }
            },
        }
    ).encode("utf-8")
    path.write_bytes(raw)

    with pytest.raises(ValueError, match="重复 Steam ID：76561198000000001"):
        SceneStore(path)
    assert path.read_bytes() == raw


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


def test_scene_store_ignored_games_compat_and_crud(tmp_path: Path, identities) -> None:
    from nonebot_plugin_uniref import encode_ref

    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    # 旧版 v2 文件无 ignored_games 字段时向后兼容加载
    path = tmp_path / "groups.json"
    scene_key = encode_ref(identities.qq)
    path.write_bytes(
        json.dumps(
            {
                "version": 2,
                "scenes": {
                    scene_key: {
                        "binds": [{"steam_id": "76561198000000001"}],
                    }
                },
            }
        ).encode("utf-8")
    )

    store = SceneStore(path)
    assert store.get_ignored_games(identities.qq) == []
    assert store.get_ignored_games(identities.qq2) == []

    # 空白清洗、大小写不敏感去重与跨群隔离
    assert not store.add_ignored_game(identities.qq, "   ")
    assert store.add_ignored_game(identities.qq, "  Wallpaper   Engine ")
    assert not store.add_ignored_game(identities.qq, "wallpaper engine")
    assert store.add_ignored_game(identities.qq, "431960")
    assert store.get_ignored_games(identities.qq) == ["Wallpaper Engine", "431960"]
    assert store.get_ignored_games(identities.qq2) == []

    # 持久化与重载
    reloaded = SceneStore(path)
    assert reloaded.get_ignored_games(identities.qq) == ["Wallpaper Engine", "431960"]

    # 忽略大小写移除返回原条目；不存在返回 None
    assert (
        reloaded.remove_ignored_game(identities.qq, "wallpaper engine")
        == "Wallpaper Engine"
    )
    assert reloaded.remove_ignored_game(identities.qq, "wallpaper engine") is None
    assert reloaded.remove_ignored_game(identities.qq2, "431960") is None
    assert reloaded.get_ignored_games(identities.qq) == ["431960"]

    # 全部移除后保存省略默认空列表
    assert reloaded.remove_ignored_game(identities.qq, "431960") == "431960"
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "ignored_games" not in saved["scenes"][scene_key]
