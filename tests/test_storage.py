from __future__ import annotations

import json
from pathlib import Path

import pytest


def test_scene_store_bind_parent_unbind_and_reload(tmp_path: Path, identities) -> None:
    from nonebot_plugin_uniref import SceneKind, SceneRef, UserRef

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
    assert store.bind(identities.qq, identities.user2, "76561198000000003") == "bound"

    # QQ 群不落盘 parent_scene_ref；Discord 频道记录父级 Guild 引用且同 SteamID 跨平台不冲突
    guild1 = SceneRef("Discord", SceneKind.GUILD, "9001")
    guild2 = SceneRef("Discord", SceneKind.GUILD, "9002")
    discord_other_guild_ch = SceneRef("Discord", SceneKind.CHANNEL_TEXT, "3001")
    discord_user2 = UserRef("Discord", "43")

    assert (
        store.bind(
            identities.discord,
            identities.discord_user,
            "76561198000000002",
            parent_scene=guild1,
        )
        == "bound"
    )
    assert (
        store.bind(
            identities.discord2,
            identities.discord_user,
            "76561198000000004",
            parent_scene=guild1,
        )
        == "bound"
    )
    assert (
        store.bind(
            identities.discord,
            discord_user2,
            "76561198000000005",
            parent_scene=guild1,
        )
        == "bound"
    )
    assert (
        store.bind(
            discord_other_guild_ch,
            identities.discord_user,
            "76561198000000006",
            parent_scene=guild2,
        )
        == "bound"
    )
    assert store.get_all_steam_ids(identities.discord) == [
        "76561198000000002",
        "76561198000000005",
    ]

    saved_raw = json.loads(path.read_text(encoding="utf-8"))
    assert "parent_scene_ref" not in saved_raw["scenes"][identities.qq.encode()]
    assert (
        saved_raw["scenes"][identities.discord.encode()]["parent_scene_ref"]
        == guild1.encode()
    )

    store.set_enabled(identities.qq, "play", False)
    assert not store.is_enabled(identities.qq, "play")
    assert set(store.get_enabled_scenes("play")) == {
        identities.discord,
        identities.discord2,
        discord_other_guild_ch,
    }

    # 重新实例化后从磁盘无损还原（含 parent_scene_ref）
    reloaded = SceneStore(path)
    assert not reloaded.is_enabled(identities.qq, "play")
    assert len(reloaded.get_binds(identities.qq)) == 2
    assert (
        reloaded.data.scenes[identities.discord.encode()].parent_scene_ref
        == guild1.encode()
    )

    # unbind_by_parent 一次性清理 guild1 下所有子频道的 discord_user，不影响他人或其他服务器
    removed_guild = reloaded.unbind_by_parent(guild1, identities.discord_user)
    assert sorted(r.steam_id for r in removed_guild) == [
        "76561198000000002",
        "76561198000000004",
    ]
    assert reloaded.get_bind(identities.discord, identities.discord_user) is None
    assert reloaded.get_bind(identities.discord2, identities.discord_user) is None
    assert reloaded.get_bind(identities.discord, discord_user2) is not None
    assert (
        reloaded.get_bind(discord_other_guild_ch, identities.discord_user) is not None
    )
    assert reloaded.unbind_by_parent(guild1, identities.discord_user) == []

    # 持久化校验：重新加载后已彻底移除
    reloaded2 = SceneStore(path)
    assert reloaded2.get_bind(identities.discord, identities.discord_user) is None
    assert reloaded2.get_bind(identities.discord2, identities.discord_user) is None

    reloaded2.set_enabled(identities.qq, "play", True)
    assert reloaded2.is_enabled(identities.qq, "play")

    removed_user = reloaded2.unbind(identities.qq, identities.user)
    assert removed_user is not None
    assert removed_user.steam_id == "76561198000000002"
    assert reloaded2.get_bind(identities.qq, identities.user) is None

    removed_by_id = reloaded2.unbind(identities.qq, "76561198000000003")
    assert removed_by_id is not None
    assert removed_by_id.user_ref == identities.user2.encode()
    assert reloaded2.unbind(identities.qq, "76561198000000003") is None


def test_scene_store_rejects_duplicate_steam_id_in_same_scene(
    tmp_path: Path, identities
) -> None:
    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    path = tmp_path / "groups.json"
    scene_key = identities.qq.encode()
    raw = json.dumps(
        {
            "version": 1,
            "scenes": {
                scene_key: {
                    "binds": [
                        {
                            "user_ref": identities.user.encode(),
                            "steam_id": "76561198000000001",
                        },
                        {
                            "user_ref": identities.user2.encode(),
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


def test_scene_store_rejects_invalid_schema_without_modifying_it(
    tmp_path: Path, identities
) -> None:
    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    path = tmp_path / "groups.json"
    invalid_raw = json.dumps({"groups": {"1001": {"binds": []}}}).encode("utf-8")
    path.write_bytes(invalid_raw)

    with pytest.raises(ValueError, match="Steam 配置文件格式无效"):
        SceneStore(path)
    assert path.read_bytes() == invalid_raw

    # 缺少 user_ref（原无主监听号）或非法 parent_scene_ref 均拒绝加载
    missing_user = json.dumps(
        {
            "version": 1,
            "scenes": {
                identities.qq.encode(): {
                    "binds": [{"steam_id": "76561198000000001"}],
                }
            },
        }
    ).encode("utf-8")
    path.write_bytes(missing_user)
    with pytest.raises(ValueError, match="Steam 配置文件格式无效"):
        SceneStore(path)

    bad_parent = json.dumps(
        {
            "version": 1,
            "scenes": {
                identities.discord.encode(): {
                    "parent_scene_ref": "not-a-valid-ref",
                    "binds": [],
                }
            },
        }
    ).encode("utf-8")
    path.write_bytes(bad_parent)
    with pytest.raises(ValueError, match="Steam 配置文件格式无效"):
        SceneStore(path)


def test_scene_store_ignored_games_compat_and_crud(tmp_path: Path, identities) -> None:
    from nonebot_plugin_steam_info_next.infra.storage import SceneStore

    # 缺少 ignored_games 字段时向后兼容加载
    path = tmp_path / "groups.json"
    scene_key = identities.qq.encode()
    path.write_bytes(
        json.dumps(
            {
                "version": 1,
                "scenes": {
                    scene_key: {
                        "binds": [
                            {
                                "steam_id": "76561198000000001",
                                "user_ref": identities.user.encode(),
                            }
                        ],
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


def test_scene_store_owned_games_toggle_and_owned_games_store(
    tmp_path: Path, identities
) -> None:
    from nonebot_plugin_steam_info_next.infra.storage import (
        OwnedGamesStore,
        SceneStore,
    )

    groups_path = tmp_path / "groups.json"
    store = SceneStore(groups_path)
    store.bind(identities.qq, identities.user, "76561198000000001")
    store.bind(identities.qq2, identities.user2, "76561198000000002")
    assert store.is_enabled(identities.qq, "library")

    # 禁用游玩状态播报不影响入库播报启用名单（两套开关彻底独立）
    store.set_enabled(identities.qq, "play", False)
    assert not store.is_enabled(identities.qq, "play")
    assert store.get_enabled_scenes("play") == [identities.qq2]
    assert store.get_enabled_scenes("library") == [identities.qq, identities.qq2]

    store.set_enabled(identities.qq, "library", False)
    assert not store.is_enabled(identities.qq, "library")
    assert store.get_enabled_scenes("library") == [identities.qq2]
    reloaded = SceneStore(groups_path)
    assert not reloaded.is_enabled(identities.qq, "library")
    saved_disabled = json.loads(groups_path.read_text(encoding="utf-8"))
    assert saved_disabled["scenes"][identities.qq.encode()]["play_enabled"] is False
    assert saved_disabled["scenes"][identities.qq.encode()]["library_enabled"] is False

    reloaded.set_enabled(identities.qq, "play", True)
    reloaded.set_enabled(identities.qq, "library", True)
    assert reloaded.is_enabled(identities.qq, "play")
    assert reloaded.is_enabled(identities.qq, "library")
    saved = json.loads(groups_path.read_text(encoding="utf-8"))
    assert "play_enabled" not in saved["scenes"][identities.qq.encode()]
    assert "library_enabled" not in saved["scenes"][identities.qq.encode()]

    # OwnedGamesStore：首次建基线、只增不减合并、持久化与损坏回退
    owned_path = tmp_path / "owned_games.json"
    owned_store = OwnedGamesStore(owned_path)
    assert not owned_store.has_baseline("steam-1")
    assert owned_store.merge_baseline("steam-1", ["367520", "1245620"])
    assert owned_store.has_baseline("steam-1")
    assert owned_store.get_known_ids("steam-1") == {"367520", "1245620"}

    # 子集不会删掉旧记录，仅新增项触发变更
    assert not owned_store.merge_baseline("steam-1", ["367520"])
    assert owned_store.get_known_ids("steam-1") == {"367520", "1245620"}
    assert owned_store.merge_baseline("steam-1", ["2379780"])
    owned_store.save()

    reloaded_owned = OwnedGamesStore(owned_path)
    assert reloaded_owned.get_known_ids("steam-1") == {
        "367520",
        "1245620",
        "2379780",
    }

    # 损坏的基线文件安全回退为空基线，不阻断启动
    owned_path.write_text("{broken json", encoding="utf-8")
    recovered = OwnedGamesStore(owned_path)
    assert not recovered.has_baseline("steam-1")


def test_scene_store_rolls_back_on_save_failure_and_owned_baseline_removal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, identities
) -> None:
    from nonebot_plugin_steam_info_next.infra.storage import (
        OwnedGamesStore,
        SceneStore,
    )

    store = SceneStore(tmp_path / "groups.json")
    store.bind(identities.qq, identities.user, "76561198000000001")
    assert store.has_steam_id_anywhere("76561198000000001")
    assert not store.has_steam_id_anywhere("76561198000000002")

    def fail_save() -> None:
        raise PermissionError("file locked")

    monkeypatch.setattr(store, "_save", fail_save)
    with pytest.raises(PermissionError):
        store.bind(identities.qq, identities.user2, "76561198000000002")
    with pytest.raises(PermissionError):
        store.set_enabled(identities.qq, "play", False)
    with pytest.raises(PermissionError):
        store.unbind(identities.qq, identities.user)

    # 写盘失败后内存状态完整回滚，不残留未持久化变更
    assert store.get_all_steam_ids(identities.qq) == ["76561198000000001"]
    assert store.is_enabled(identities.qq, "play")

    owned = OwnedGamesStore(tmp_path / "owned.json")
    with owned.transaction():
        owned.merge_baseline("76561198000000001", ["730"])
    assert owned.get_known_ids("76561198000000001") == {"730"}

    # OwnedGamesStore.transaction() 写盘失败时完整回滚内存（新增与删除均不残留）
    def fail_owned_save() -> None:
        raise PermissionError("owned file locked")

    def _commit_merges() -> None:
        with owned.transaction():
            owned.merge_baseline("76561198000000001", ["1245620"])
            owned.merge_baseline("76561198000000002", ["367520"])

    def _commit_remove() -> None:
        with owned.transaction():
            owned.remove_baseline("76561198000000001")

    monkeypatch.setattr(owned, "save", fail_owned_save)
    with pytest.raises(PermissionError):
        _commit_merges()
    assert owned.get_known_ids("76561198000000001") == {"730"}
    assert not owned.has_baseline("76561198000000002")

    with pytest.raises(PermissionError):
        _commit_remove()
    assert owned.get_known_ids("76561198000000001") == {"730"}

    monkeypatch.undo()
    assert owned.remove_baseline("76561198000000001")
    assert not owned.remove_baseline("76561198000000001")
    assert not owned.has_baseline("76561198000000001")
