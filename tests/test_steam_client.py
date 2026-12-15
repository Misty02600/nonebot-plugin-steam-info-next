from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest


def _mock_http(
    monkeypatch: pytest.MonkeyPatch,
    handler: Callable[[httpx.Request], httpx.Response],
) -> None:
    """用 MockTransport 拦截所有异步 HTTP 请求并走真实 httpx 解析流程。"""
    transport = httpx.MockTransport(handler)

    async def fake_send(
        self: httpx.AsyncClient, request: httpx.Request, **kwargs: object
    ) -> httpx.Response:
        return await transport.handle_async_request(request)

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)


def _raw_player(
    steam_id: str = "76561198000000001",
    name: str = "Alice",
    game: str | None = None,
) -> dict[str, object]:
    data: dict[str, object] = {
        "steamid": steam_id,
        "personaname": name,
        "avatarfull": "https://example.com/af.jpg",
        "avatarhash": "abc123",
        "personastate": 1,
    }
    if game is not None:
        data["gameextrainfo"] = game
    return data


async def test_get_player_summaries_handles_403_429_and_reuses_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
    )

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.params.get("key", "")
        calls.append(key)
        if key == "bad-key":
            return httpx.Response(403)
        if key == "limited-key":
            return httpx.Response(429, headers={"Retry-After": "60"})
        return httpx.Response(200, json={"response": {"players": [_raw_player()]}})

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(
        api_keys=["bad-key", "limited-key", "good-key"],
        max_retries=1,
        retry_delay=0.01,
    )
    try:
        with patch("asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
            players = await client.get_player_summaries(["76561198000000001"])
        assert len(players) == 1
        assert players[0].steam_id == "76561198000000001"
        assert calls == ["bad-key", "limited-key", "good-key"]
        # 403 与 429 均立即切换下一个 Key，不触发退避休眠
        sleep_mock.assert_not_awaited()
    finally:
        await client.aclose()


async def test_get_player_summaries_batches_over_100_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
    )
    from nonebot_plugin_steam_info_next.utils import STEAM_ID_OFFSET

    batch_sizes: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        steam_ids = request.url.params["steamids"].split(",")
        batch_sizes.append(len(steam_ids))
        return httpx.Response(
            200, json={"response": {"players": [_raw_player(sid) for sid in steam_ids]}}
        )

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], batch_delay=0)
    ids = [str(STEAM_ID_OFFSET + i) for i in range(1, 106)]
    try:
        players = await client.get_player_summaries(ids)
        assert batch_sizes == [100, 5]
        assert len(players) == 105
    finally:
        await client.aclose()


async def test_cache_ttl_expires_avatar_and_frame_none_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
    )
    from nonebot_plugin_steam_info_next.models import PlayerSummary

    def handler(request: httpx.Request) -> httpx.Response:
        if "miniprofile" in str(request.url):
            return httpx.Response(
                200, json={"avatar_frame": "https://example.com/frame_gold.webp"}
            )
        if "frame_gold.webp" in str(request.url):
            return httpx.Response(200, content=b"gold-frame")
        return httpx.Response(200, content=b"fresh-bytes")

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path, cache_ttl=10)

    avatar_file = tmp_path / "avatar_76561198000000001_abc123.img"
    avatar_file.write_bytes(b"stale-bytes")
    old_ts = time.time() - 60
    os.utime(avatar_file, (old_ts, old_ts))

    none_marker = tmp_path / "avatar_frame_76561198000000001_none"
    none_marker.write_bytes(b"")
    os.utime(none_marker, (old_ts, old_ts))

    player = PlayerSummary(
        steam_id="76561198000000001",
        persona_name="Alice",
        avatar_full="https://example.com/af.jpg",
        avatar_hash="abc123",
        persona_state=1,
    )
    try:
        data = await client.fetch_avatar(player)
        assert data == b"fresh-bytes"
        assert avatar_file.read_bytes() == b"fresh-bytes"

        # 过期的空头像框标记失效后，重新拉取并写入固定缓存文件（兼容 WebP）
        frame = await client.fetch_avatar_frame("76561198000000001")
        assert frame == b"gold-frame"
        assert not none_marker.exists()
        assert (
            tmp_path / "avatar_frame_76561198000000001.img"
        ).read_bytes() == b"gold-frame"
        # 第二次直接命中固定缓存文件
        assert await client.fetch_avatar_frame("76561198000000001") == b"gold-frame"
    finally:
        await client.aclose()


async def test_request_error_returns_empty_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
    )

    def fail(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    _mock_http(monkeypatch, fail)
    client = SteamAPIClient(api_keys=["k1"], max_retries=0)
    try:
        assert await client.get_player_summaries(["76561198000000001"]) == []
    finally:
        await client.aclose()


@pytest.mark.parametrize("failure_mode", ["5xx", "network"])
async def test_get_player_summaries_retries_and_rotates_key_on_failure(
    monkeypatch: pytest.MonkeyPatch, failure_mode: str
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
    )

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.params.get("key", "")
        calls.append(key)
        if key == "k1":
            if failure_mode == "network":
                raise httpx.ConnectError("offline")
            return httpx.Response(503)
        return httpx.Response(200, json={"response": {"players": [_raw_player()]}})

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(
        api_keys=["k1", "k2"],
        max_retries=2,
        retry_delay=0.01,
    )
    try:
        with patch("asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
            players = await client.get_player_summaries(["76561198000000001"])
        assert calls == ["k1", "k1", "k1", "k2"]
        assert [call.args[0] for call in sleep_mock.await_args_list] == [0.01, 0.02]
        assert [player.steam_id for player in players] == ["76561198000000001"]
    finally:
        await client.aclose()


async def test_get_player_profile_unescapes_html_entities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
    )

    page_html = (
        "<html><head>"
        "<title>Steam 社区 :: Tom &amp; Jerry&#39;s &lt;Crew&gt;</title>"
        "</head><body>"
        '<div class="profile_summary">'
        "<b>Hi</b> &amp; &quot;quoted&quot;<br/>&lt;tag&gt; &#39;ok&#39;"
        "</div>"
        "</body></html>"
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=page_html)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"])
    try:
        profile = await client.get_player_profile("76561198000000001")
        assert profile is not None
        assert profile.player_name == "Tom & Jerry's <Crew>"
        assert profile.description == "Hi & \"quoted\"\n<tag> 'ok'"
    finally:
        await client.aclose()


async def test_lookup_player_distinguishes_found_not_found_and_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
        SteamAPIUnavailable,
    )

    mode = "found"
    calls = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if mode == "found":
            return httpx.Response(200, json={"response": {"players": [_raw_player()]}})
        if mode == "empty":
            return httpx.Response(200, json={"response": {"players": []}})
        if mode == "bad_json":
            return httpx.Response(200, text="<html>not json</html>")
        if mode == "bad_shape":
            return httpx.Response(200, json={"response": {}})
        return httpx.Response(503)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], max_retries=3)
    try:
        found = await client.lookup_player("76561198000000001")
        assert found is not None
        assert found.persona_name == "Alice"

        mode = "empty"
        assert await client.lookup_player("76561198000000001") is None

        # 503 时 max_retries=0 不重试、直接抛 SteamAPIUnavailable
        mode = "503"
        calls = 0
        with pytest.raises(SteamAPIUnavailable):
            await client.lookup_player("76561198000000001")
        assert calls == 1

        mode = "bad_json"
        with pytest.raises(SteamAPIUnavailable):
            await client.lookup_player("76561198000000001")

        mode = "bad_shape"
        with pytest.raises(SteamAPIUnavailable):
            await client.lookup_player("76561198000000001")
    finally:
        await client.aclose()


async def test_fetch_game_background_prefers_hero_falls_back_to_header_and_caches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
    )

    requested_urls: list[str] = []
    hero_payload = b"hero-v1"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "IStoreBrowseService" in url:
            return httpx.Response(200, json={"response": {"store_items": []}})
        requested_urls.append(url)
        if "/1245620/library_hero.jpg" in url:
            return httpx.Response(200, content=hero_payload)
        if "/400/library_hero.jpg" in url:
            return httpx.Response(404)
        if "/400/header.jpg" in url:
            return httpx.Response(200, content=b"header-fallback")
        if "/888888888/" in url:
            raise httpx.ConnectError("network down")
        if "/777777777/library_hero.jpg" in url:
            return httpx.Response(503)
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    # cache_ttl=10 时，默认游戏背景 TTL 为 30 倍（300 秒）
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path, cache_ttl=10)
    try:
        # 优先命中 library_hero.jpg 并写入缓存，超过常规 TTL(10s) 但未超长 TTL(300s) 仍命中缓存
        first = await client.fetch_game_background("1245620")
        assert first == b"hero-v1"
        cache_file = tmp_path / "game_bg_1245620.jpg"
        assert cache_file.read_bytes() == b"hero-v1"
        assert requested_urls == [
            "https://cdn.akamai.steamstatic.com/steam/apps/1245620/library_hero.jpg"
        ]

        mid_ts = time.time() - 60
        os.utime(cache_file, (mid_ts, mid_ts))
        assert await client.fetch_game_background("1245620") == b"hero-v1"
        assert len(requested_urls) == 1

        # 超过长 TTL(300s) 后重新拉取并覆盖缓存
        expired_ts = time.time() - 400
        os.utime(cache_file, (expired_ts, expired_ts))
        hero_payload = b"hero-v2"
        refreshed = await client.fetch_game_background("1245620")
        assert refreshed == b"hero-v2"
        assert cache_file.read_bytes() == b"hero-v2"
        assert len(requested_urls) == 2

        # library_hero.jpg 404 时自动降级拉取 header.jpg 并缓存
        fallback = await client.fetch_game_background("400")
        assert fallback == b"header-fallback"
        assert (tmp_path / "game_bg_400.jpg").read_bytes() == b"header-fallback"
        assert requested_urls[-2:] == [
            "https://cdn.akamai.steamstatic.com/steam/apps/400/library_hero.jpg",
            "https://cdn.akamai.steamstatic.com/steam/apps/400/header.jpg",
        ]

        # 两个来源均明确 404 时写入短 TTL 空标记，TTL 内不再重复发请求
        assert await client.fetch_game_background("999999999") is None
        none_marker = tmp_path / "game_bg_999999999_none"
        assert none_marker.exists()
        count_after_404 = len(requested_urls)
        assert await client.fetch_game_background("999999999") is None
        assert len(requested_urls) == count_after_404

        # 空标记超过常规 TTL 后失效并重新探测
        os.utime(none_marker, (mid_ts, mid_ts))
        assert await client.fetch_game_background("999999999") is None
        assert len(requested_urls) == count_after_404 + 2

        # 网络异常与 503 不写空标记，下次照常重试
        assert await client.fetch_game_background("888888888") is None
        assert not (tmp_path / "game_bg_888888888_none").exists()
        assert await client.fetch_game_background("777777777") is None
        assert not (tmp_path / "game_bg_777777777_none").exists()

        before_invalid = len(requested_urls)
        assert await client.fetch_game_background("") is None
        assert await client.fetch_game_background("../1245620") is None
        assert len(requested_urls) == before_invalid
    finally:
        await client.aclose()


async def test_fetch_scene_avatar_caches_with_ttl_and_falls_back_to_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        ICONS_DIR,
        SteamAPIClient,
    )

    default_avatar = (ICONS_DIR / "unknown_avatar.jpg").read_bytes()
    calls: list[str] = []
    payload = b"group-avatar-v1"

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "404" in url:
            return httpx.Response(404)
        if "err" in url:
            raise httpx.ConnectError("offline")
        return httpx.Response(200, content=payload)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path, cache_ttl=10)
    try:
        # 无 URL 时直接返回默认头像，不发请求
        assert await client.fetch_scene_avatar("qq:group:1001", None) == default_avatar
        assert calls == []

        # 首次拉取写入 TTL 缓存，第二次命中缓存不再请求
        first = await client.fetch_scene_avatar(
            "qq:group:1001", "https://p.qlogo.cn/gh/1001/1001/"
        )
        assert first == b"group-avatar-v1"
        assert len(calls) == 1

        second = await client.fetch_scene_avatar(
            "qq:group:1001", "https://p.qlogo.cn/gh/1001/1001/"
        )
        assert second == b"group-avatar-v1"
        assert len(calls) == 1

        # 缓存过期后重新拉取并覆盖
        from hashlib import sha256

        digest = sha256(b"qq:group:1001").hexdigest()[:16]
        cache_file = tmp_path / f"scene_avatar_{digest}.img"
        assert cache_file.read_bytes() == b"group-avatar-v1"
        old_ts = time.time() - 60
        os.utime(cache_file, (old_ts, old_ts))
        payload = b"group-avatar-v2"
        assert (
            await client.fetch_scene_avatar(
                "qq:group:1001", "https://p.qlogo.cn/gh/1001/1001/"
            )
            == b"group-avatar-v2"
        )
        assert cache_file.read_bytes() == b"group-avatar-v2"
        assert len(calls) == 2

        # 404 与网络异常均降级返回默认头像
        assert (
            await client.fetch_scene_avatar(
                "dc:channel:2001", "https://example.com/404.png"
            )
            == default_avatar
        )
        assert (
            await client.fetch_scene_avatar(
                "dc:channel:2002", "https://example.com/err.png"
            )
            == default_avatar
        )
    finally:
        await client.aclose()


async def test_get_owned_games_store_info_and_header_cache(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
        SteamAPIUnavailable,
    )

    calls: list[tuple[str, dict[str, str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        params = dict(request.url.params)
        calls.append((url, params))
        if "GetOwnedGames" in url:
            if params.get("key") == "bad-key":
                return httpx.Response(403)
            sid = params.get("steamid")
            if sid == "1":
                return httpx.Response(
                    200,
                    json={
                        "response": {
                            "game_count": 2,
                            "games": [
                                {
                                    "appid": 1245620,
                                    "name": "ELDEN RING",
                                    "playtime_forever": 3600,
                                },
                                {
                                    "appid": 367520,
                                    "name": "Hollow Knight",
                                    "playtime_forever": True,
                                },
                            ],
                        }
                    },
                )
            if sid == "2":
                return httpx.Response(200, json={"response": {"game_count": 0}})
            if sid == "4":
                return httpx.Response(503)
            if sid == "5":
                return httpx.Response(200, json={"unexpected": True})
            return httpx.Response(200, json={"response": {}})

        if "appdetails" in url:
            appid = params.get("appids", "")
            if appid == "1245620":
                return httpx.Response(
                    200,
                    json={
                        "1245620": {
                            "success": True,
                            "data": {
                                "type": "game",
                                "name": "艾尔登法环",
                                "is_free": False,
                                "price_overview": {
                                    "discount_percent": 40,
                                    "initial_formatted": "¥ 298.00",
                                    "final_formatted": "¥ 178.80",
                                },
                            },
                        }
                    },
                )
            if appid == "999001":
                return httpx.Response(
                    200,
                    json={
                        "999001": {
                            "success": True,
                            "data": {
                                "type": "demo",
                                "name": "Some Demo",
                                "is_free": True,
                            },
                        }
                    },
                )
            return httpx.Response(200, json={appid: {"success": False}})

        if "/1245620/header.jpg" in url:
            return httpx.Response(200, content=b"elden-header")
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(
        api_keys=["bad-key", "good-key"],
        cache_dir=tmp_path,
        cache_ttl=10,
        max_retries=0,
    )
    try:
        # 正常游戏库（含 Key 轮换）且固定传 include_played_free_games=1
        owned = await client.get_owned_games("1")
        assert owned is not None
        assert [(g.app_id, g.name, g.playtime_forever) for g in owned] == [
            ("1245620", "ELDEN RING", 3600),
            ("367520", "Hollow Knight", 0),
        ]
        assert calls[-1][1]["include_played_free_games"] == "1"

        # 公开 0 款返回空列表；私密库返回 None；HTTP 失败或异常结构抛出 SteamAPIUnavailable
        assert await client.get_owned_games("2") == []
        assert await client.get_owned_games("3") is None
        with pytest.raises(SteamAPIUnavailable):
            await client.get_owned_games("4")
        with pytest.raises(SteamAPIUnavailable):
            await client.get_owned_games("5")

        # appdetails 解析与内存缓存去重
        before_store = len(calls)
        info = await client.fetch_store_app_info("1245620")
        assert info is not None
        assert info.app_type == "game"
        assert info.name == "艾尔登法环"
        assert info.discount_percent == 40
        assert info.initial_price == "¥ 298.00"
        assert info.final_price == "¥ 178.80"
        assert await client.fetch_store_app_info("1245620") == info
        assert len(calls) == before_store + 1

        demo = await client.fetch_store_app_info("999001")
        assert demo is not None
        assert demo.app_type == "demo"
        assert await client.fetch_store_app_info("777777") is None

        # header.jpg 独立缓存与 404 空标记
        assert await client.fetch_game_header("1245620") == b"elden-header"
        assert (tmp_path / "game_header_1245620.jpg").read_bytes() == b"elden-header"
        assert await client.fetch_game_header("404040") is None
        assert (tmp_path / "game_header_404040_none").exists()
    finally:
        await client.aclose()


async def test_fetch_game_portrait_fallback_chain_and_perfect_games_batching(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
    )

    portrait_urls: list[str] = []
    ach_batches: list[list[str]] = []
    fail_second_batch = False

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "GetTopAchievementsForGames" in url:
            params = dict(request.url.params)
            assert params.get("max_achievements") == "5000"
            batch = [
                v
                for k, v in sorted(
                    ((k, v) for k, v in params.items() if k.startswith("appids[")),
                    key=lambda item: int(item[0].split("[")[1].rstrip("]")),
                )
            ]
            ach_batches.append(batch)
            if fail_second_batch and "26" in batch:
                return httpx.Response(503)
            games_resp: list[dict[str, object]] = []
            for app_id in batch:
                if app_id in {"730", "26"}:
                    games_resp.append(
                        {
                            "appid": int(app_id),
                            "total_achievements": 2,
                            "achievements": [{"name": "a1"}, {"name": "a2"}],
                        }
                    )
                elif app_id == "100":
                    games_resp.append(
                        {
                            "appid": 100,
                            "total_achievements": 10,
                            "achievements": [{"name": "a1"}],
                        }
                    )
                elif app_id == "200":
                    games_resp.append(
                        {
                            "appid": 200,
                            "total_achievements": 0,
                            "achievements": [],
                        }
                    )
            return httpx.Response(200, json={"response": {"games": games_resp}})

        if "IStoreBrowseService" in url:
            return httpx.Response(200, json={"response": {"store_items": []}})

        portrait_urls.append(url)
        if "/730/library_600x900_schinese.jpg" in url:
            return httpx.Response(200, content=b"cs2-sc-portrait")
        if "/1245620/library_600x900.jpg" in url:
            return httpx.Response(200, content=b"er-en-portrait")
        if "/400/header.jpg" in url:
            return httpx.Response(200, content=b"portal-header")
        if "/888/" in url:
            raise httpx.ConnectError("offline")
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path, cache_ttl=10)
    try:
        # 1. 简中竖版优先命中 -> 通用竖版降级 -> header.jpg 降级 -> 全 404 写空标记
        assert await client.fetch_game_portrait("730") == b"cs2-sc-portrait"
        assert (tmp_path / "game_portrait_730.jpg").read_bytes() == b"cs2-sc-portrait"
        assert portrait_urls == [
            "https://cdn.akamai.steamstatic.com/steam/apps/730/library_600x900_schinese.jpg"
        ]

        assert await client.fetch_game_portrait("1245620") == b"er-en-portrait"
        assert portrait_urls[-2:] == [
            "https://cdn.akamai.steamstatic.com/steam/apps/1245620/library_600x900_schinese.jpg",
            "https://cdn.akamai.steamstatic.com/steam/apps/1245620/library_600x900.jpg",
        ]

        assert await client.fetch_game_portrait("400") == b"portal-header"
        assert portrait_urls[-3:] == [
            "https://cdn.akamai.steamstatic.com/steam/apps/400/library_600x900_schinese.jpg",
            "https://cdn.akamai.steamstatic.com/steam/apps/400/library_600x900.jpg",
            "https://cdn.akamai.steamstatic.com/steam/apps/400/header.jpg",
        ]

        assert await client.fetch_game_portrait("999") is None
        assert (tmp_path / "game_portrait_999_none").exists()
        count_after_none = len(portrait_urls)
        assert await client.fetch_game_portrait("999") is None
        assert len(portrait_urls) == count_after_none

        # 网络异常不写空标记
        assert await client.fetch_game_portrait("888") is None
        assert not (tmp_path / "game_portrait_888_none").exists()

        # 2. 全成就分批查询（29 款分为 25 + 4）、局部失败优雅降级且不污染缓存
        ids = ["730", "100", "200", *[str(i) for i in range(1, 27)]]
        fail_second_batch = True
        first_perfect = await client.get_perfect_game_ids("76561198000000001", ids)
        assert first_perfect == {"730"}
        assert [len(b) for b in ach_batches] == [25, 4]

        # 恢复正常后再查：首批 25 款命中内存缓存，仅重查之前失败的 4 款并拿到 26
        fail_second_batch = False
        second_perfect = await client.get_perfect_game_ids("76561198000000001", ids)
        assert second_perfect == {"730", "26"}
        assert len(ach_batches) == 3
        assert len(ach_batches[-1]) == 4

        # 全部命中缓存，不再发任何请求
        third_perfect = await client.get_perfect_game_ids("76561198000000001", ids)
        assert third_perfect == {"730", "26"}
        assert len(ach_batches) == 3
    finally:
        await client.aclose()


async def test_store_search_detail_and_itad_caching_and_degradation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
        SteamAPIUnavailable,
    )

    itad_calls: list[str] = []
    itad_fail_mode = False

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        params = dict(request.url.params)
        if "storesearch" in url:
            term = params.get("term")
            if term == "Hollow Knight":
                return httpx.Response(
                    200,
                    json={
                        "total": 2,
                        "items": [
                            {"type": "bundle", "id": 999},
                            {"type": "app", "id": 367520, "name": "Hollow Knight"},
                        ],
                    },
                )
            if term == "NotExist":
                return httpx.Response(200, json={"total": 0, "items": []})
            return httpx.Response(503)

        if "appdetails" in url:
            appid = params.get("appids", "")
            if appid == "367520":
                return httpx.Response(
                    200,
                    json={
                        "367520": {
                            "success": True,
                            "data": {
                                "name": "Hollow Knight",
                                "developers": ["Team Cherry"],
                                "release_date": {
                                    "coming_soon": False,
                                    "date": "2017 年 2 月 24 日",
                                },
                                "is_free": False,
                                "supported_languages": "英语, 简体中文",
                                "categories": [
                                    {"description": "单人"},
                                    {"description": "完全支持控制器"},
                                ],
                                "genres": [
                                    {"description": "动作"},
                                    {"description": "冒险"},
                                    {"description": "独立"},
                                ],
                                "short_description": "<b>空洞骑士</b> 经典手绘 2D 冒险！",
                            },
                        }
                    },
                )
            return httpx.Response(200, json={appid: {"success": False}})

        if "IStoreBrowseService" in url:
            if "367520" in params.get("input_json", ""):
                return httpx.Response(
                    200,
                    json={
                        "response": {
                            "store_items": [
                                {
                                    "appid": 367520,
                                    "name": "Hollow Knight",
                                    "reviews": {
                                        "summary_filtered": {
                                            "review_count": 512364,
                                            "percent_positive": 96,
                                            "review_score_label": "好评如潮",
                                        },
                                        "summary_language_specific": {
                                            "review_count": 115326,
                                            "percent_positive": 95,
                                            "review_score_label": "好评如潮",
                                        },
                                    },
                                    "best_purchase_option": {
                                        "final_price_in_cents": "2900",
                                        "original_price_in_cents": "5800",
                                        "formatted_final_price": "¥29.00",
                                        "formatted_original_price": "¥58.00",
                                        "discount_pct": 50,
                                        "active_discounts": [
                                            {"discount_end_date": 1899999999}
                                        ],
                                    },
                                }
                            ]
                        }
                    },
                )
            return httpx.Response(200, json={"response": {"store_items": []}})

        if "GetNumberOfCurrentPlayers" in url:
            return httpx.Response(
                200, json={"response": {"player_count": 11020, "result": 1}}
            )

        if "isthereanydeal.com" in url:
            itad_calls.append(url)
            if itad_fail_mode:
                return httpx.Response(429)
            if "/games/lookup/v1" in url:
                if params.get("appid") == "367520":
                    return httpx.Response(
                        200,
                        json={
                            "found": True,
                            "game": {"id": "uuid-hk-367520", "title": "Hollow Knight"},
                        },
                    )
                return httpx.Response(200, json={"found": False})
            if "/games/overview/v2" in url:
                return httpx.Response(
                    200,
                    json={
                        "prices": [
                            {
                                "id": "uuid-hk-367520",
                                "current": {
                                    "regular": {"amount": 58.0, "amountInt": 5800}
                                },
                                "lowest": {
                                    "price": {"amount": 29.0, "amountInt": 2900},
                                    "regular": {"amount": 58.0, "amountInt": 5800},
                                    "timestamp": "2026-06-25T10:00:00Z",
                                },
                            }
                        ]
                    },
                )
            if "/games/history/v2" in url:
                return httpx.Response(
                    200,
                    json=[
                        {
                            "timestamp": "2026-06-25T10:00:00Z",
                            "deal": {
                                "price": {"amount": 29.0},
                                "regular": {"amount": 58.0},
                                "cut": 50,
                            },
                        },
                        {
                            "timestamp": "2026-03-01T10:00:00Z",
                            "deal": {
                                "price": {"amount": 58.0},
                                "regular": {"amount": 58.0},
                                "cut": 0,
                            },
                        },
                        {"timestamp": "2026-02-01T10:00:00Z", "deal": None},
                    ],
                )
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], itad_api_key="itad-key")
    client_no_itad = SteamAPIClient(api_keys=["k1"])
    try:
        # 1. 商店搜索：优先返回 type=app，空结果返回 None，503 抛 SteamAPIUnavailable
        assert await client.search_store_game("Hollow Knight") == "367520"
        assert await client.search_store_game("NotExist") is None
        with pytest.raises(SteamAPIUnavailable):
            await client.search_store_game("Broken")

        # 2. 详情聚合 + ITAD 史低与历史按时间升序排序
        detail = await client.fetch_store_game_detail("367520")
        assert detail is not None
        assert detail.name == "Hollow Knight"
        assert detail.developer == "Team Cherry"
        assert detail.final_price == "¥29.00"
        assert detail.initial_price == "¥58.00"
        assert detail.discount_percent == 50
        assert detail.supports_schinese is True
        assert detail.features == ("单人", "手柄支持")
        assert detail.genres == ("动作", "冒险", "独立")
        assert detail.short_description == "空洞骑士 经典手绘 2D 冒险！"
        assert detail.current_players == 11020
        assert detail.review_percent == 96
        assert detail.schinese_review_percent == 95
        assert detail.price_history is not None
        assert detail.price_history.lowest_price == 29.0
        assert [p.price for p in detail.price_history.points] == [58.0, 29.0]
        assert len(itad_calls) == 3

        # 再次查询命中 ITAD 缓存，不再发 ITAD 请求
        await client.fetch_store_game_detail("367520")
        assert len(itad_calls) == 3

        # 锁区或无效 AppID 返回 None（ITAD lookup 返回 found=false）
        assert await client.fetch_store_game_detail("99999999") is None
        assert len(itad_calls) == 4

        # 未配置 ITAD Key 时不调用 ITAD
        detail_no_itad = await client_no_itad.fetch_store_game_detail("367520")
        assert detail_no_itad is not None
        assert detail_no_itad.price_history is None
        assert len(itad_calls) == 4

        # ITAD 429 静默降级，不阻塞 Steam 详情返回
        itad_fail_mode = True
        client_fail_itad = SteamAPIClient(api_keys=["k1"], itad_api_key="itad-key")
        try:
            degraded = await client_fail_itad.fetch_store_game_detail("367520")
            assert degraded is not None
            assert degraded.price_history is None
            assert degraded.name == "Hollow Knight"
        finally:
            await client_fail_itad.aclose()
    finally:
        await client.aclose()
        await client_no_itad.aclose()


async def test_search_store_game_exact_name_priority_and_wikidata_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
        SteamAPIUnavailable,
    )

    wiki_calls: list[tuple[str, str]] = []
    wd_calls: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        params = dict(request.url.params)
        if "storesearch" in url:
            term = params.get("term", "")
            if term == "双人成行":
                return httpx.Response(
                    200,
                    json={
                        "total": 2,
                        "items": [
                            {"type": "app", "id": 999999, "name": "双人成行2"},
                            {"type": "app", "id": 1426210, "name": "双人成行"},
                        ],
                    },
                )
            if term == "hollow knight":
                return httpx.Response(
                    200,
                    json={
                        "total": 2,
                        "items": [
                            {
                                "type": "app",
                                "id": 1030300,
                                "name": "Hollow Knight: Silksong",
                            },
                            {"type": "app", "id": 367520, "name": "Hollow   Knight"},
                        ],
                    },
                )
            if term == "SteamDown":
                return httpx.Response(503)
            return httpx.Response(200, json={"total": 0, "items": []})

        if "zh.wikipedia.org" in url:
            ua = request.headers.get("User-Agent", "")
            gsr = params.get("gsrsearch", "")
            wiki_calls.append((gsr, ua))
            if gsr == "老头环":
                return httpx.Response(
                    200,
                    json={
                        "query": {
                            "pages": {
                                "200": {
                                    "pageid": 200,
                                    "index": 2,
                                    "pageprops": {"wikibase_item": "Q222"},
                                },
                                "100": {
                                    "pageid": 100,
                                    "index": 1,
                                    "pageprops": {"wikibase_item": "Q64513615"},
                                },
                            }
                        }
                    },
                )
            if gsr == "WikiEmpty":
                return httpx.Response(200, content=b"")
            if gsr == "Wiki429":
                return httpx.Response(429)
            if gsr == "WikiErr":
                raise httpx.ConnectError("wiki offline")
            if gsr == "WdFail":
                return httpx.Response(
                    200,
                    json={
                        "query": {
                            "pages": {
                                "1": {
                                    "index": 1,
                                    "pageprops": {"wikibase_item": "Q999"},
                                }
                            }
                        }
                    },
                )
            return httpx.Response(200, json={"query": {"pages": {}}})

        if "www.wikidata.org" in url:
            ua = request.headers.get("User-Agent", "")
            ids = params.get("ids", "")
            wd_calls.append((ids, ua))
            if ids == "Q64513615|Q222":
                return httpx.Response(
                    200,
                    json={
                        "entities": {
                            "Q64513615": {
                                "claims": {
                                    "P1733": [
                                        {
                                            "rank": "deprecated",
                                            "mainsnak": {
                                                "datavalue": {"value": "111111"}
                                            },
                                        },
                                        {
                                            "rank": "normal",
                                            "mainsnak": {
                                                "datavalue": {"value": "1245620"}
                                            },
                                        },
                                    ]
                                }
                            },
                            "Q222": {
                                "claims": {
                                    "P1733": [
                                        {
                                            "rank": "normal",
                                            "mainsnak": {
                                                "datavalue": {"value": "999999"}
                                            },
                                        }
                                    ]
                                }
                            },
                        }
                    },
                )
            if ids == "Q999":
                raise httpx.ConnectError("wikidata offline")
            return httpx.Response(200, json={"entities": {}})

        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"])
    try:
        # 1. Steam 官方列表中精确名排在非精确项后，优先命中精确项且不触发维基兜底
        assert await client.search_store_game("  双人成行  ") == "1426210"
        assert await client.search_store_game("hollow knight") == "367520"
        assert wiki_calls == []

        # 2. Steam 官方返回空列表时触发中文维基 -> Wikidata P1733（按 index 升序）并带规范 UA
        assert await client.search_store_game("老头环") == "1245620"
        assert wiki_calls == [("老头环", "nonebot-plugin-steam-info-next/1.0")]
        assert wd_calls == [("Q64513615|Q222", "nonebot-plugin-steam-info-next/1.0")]

        # 再次查同词命中内存缓存，不再请求维基与 Wikidata
        assert await client.search_store_game("  老头环 ") == "1245620"
        assert len(wiki_calls) == 1
        assert len(wd_calls) == 1

        # 3. 维基 / Wikidata 返回空体、429 或网络异常时静默返回 None，不抛 SteamAPIUnavailable
        assert await client.search_store_game("WikiEmpty") is None
        assert await client.search_store_game("Wiki429") is None
        assert await client.search_store_game("WikiErr") is None
        assert await client.search_store_game("WdFail") is None

        # 4. Steam 官方自身异常仍正常抛出 SteamAPIUnavailable，且不触发维基兜底
        before_wiki = len(wiki_calls)
        with pytest.raises(SteamAPIUnavailable):
            await client.search_store_game("SteamDown")
        assert len(wiki_calls) == before_wiki
    finally:
        await client.aclose()


def test_ttl_cache_distinguishes_falsy_values_expires_and_evicts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra import steam_client as sc

    clock = [100.0]
    monkeypatch.setattr(sc.time, "monotonic", lambda: clock[0])

    cache: sc._TTLCache[str, bool | None] = sc._TTLCache(maxsize=2)
    assert cache.get("missing") is sc._MISSING

    # 显式缓存 None 与 False 均视为命中，不与 _MISSING 混淆
    cache.set("none_key", None, ttl=10.0)
    cache.set("false_key", False, ttl=30.0)
    assert cache.get("none_key") is None
    assert cache.get("false_key") is False

    # 满容量写入新项时优先清理已过期项，保留未过期项
    clock[0] = 115.0
    cache.set("fresh_key", True, ttl=20.0)
    assert cache.get("none_key") is sc._MISSING
    assert cache.get("false_key") is False
    assert cache.get("fresh_key") is True

    # 均未过期且已满时淘汰最旧写入项（false_key）
    cache.set("newest_key", True, ttl=20.0)
    assert cache.get("false_key") is sc._MISSING
    assert cache.get("fresh_key") is True
    assert cache.get("newest_key") is True

    # 超过 TTL 后读取返回 _MISSING 并顺手删除过期条目
    clock[0] = 140.0
    assert cache.get("fresh_key") is sc._MISSING
    assert "fresh_key" not in cache._entries


async def test_owned_games_retry_sleep_does_not_starve_asset_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient

    sleep_started = asyncio.Event()
    release_sleep = asyncio.Event()
    owned_attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal owned_attempts
        url = str(request.url)
        if "GetOwnedGames" in url:
            owned_attempts += 1
            if owned_attempts <= 4:
                return httpx.Response(503)
            return httpx.Response(200, json={"response": {"game_count": 0}})
        if "/730/header.jpg" in url:
            return httpx.Response(200, content=b"cs2-header")
        return httpx.Response(404)

    async def gated_sleep(_seconds: float) -> None:
        sleep_started.set()
        await release_sleep.wait()

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], max_retries=1)
    try:
        with patch("asyncio.sleep", side_effect=gated_sleep):
            owned_tasks = [
                asyncio.create_task(client.get_owned_games(str(i))) for i in range(4)
            ]
            await asyncio.wait_for(sleep_started.wait(), timeout=2.0)

            # 4 个 owned 请求均处于 503 重试休眠期间，资源请求必须立刻完成而不被阻塞
            header = await asyncio.wait_for(
                client.fetch_game_header("730"), timeout=1.0
            )
            assert header == b"cs2-header"

            release_sleep.set()
            results = await asyncio.gather(*owned_tasks)
            assert results == [[], [], [], []]
    finally:
        await client.aclose()


async def test_disk_cache_hardening_invalid_payloads_query_urls_and_prune(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from nonebot_plugin_steam_info_next.infra import steam_client as sc
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient
    from nonebot_plugin_steam_info_next.models import PlayerSummary

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "profiles/" in url:
            return httpx.Response(
                200,
                text=(
                    "<title>Steam 社区 :: Misty</title>"
                    "<style>background-image: url( 'https://cdn.example.com/bg.jpg?t=123&v=1' )</style>"
                    '<link rel="image_src" href="https://cdn.example.com/av.jpg?t=456">'
                ),
            )
        if "bg.jpg?t=123" in url:
            return httpx.Response(200, content=b"bg-ok")
        if "av.jpg?t=456" in url:
            return httpx.Response(200, content=b"av-ok")
        if "html-error" in url:
            return httpx.Response(
                200,
                text="<!DOCTYPE html><html>blocked</html>",
                headers={"Content-Type": "text/html"},
            )
        if "/730/header.jpg" in url:
            return httpx.Response(200, content=b"valid-header")
        if "fresh-avatar" in url:
            return httpx.Response(200, content=b"real-avatar")
        if "storesearch" in url:
            # 仅有 bundle/sub，不应误当 AppID 返回
            return httpx.Response(
                200,
                json={
                    "total": 2,
                    "items": [
                        {"type": "bundle", "id": 111},
                        {"type": "sub", "id": 222},
                    ],
                },
            )
        if "wikipedia.org" in url:
            return httpx.Response(200, json={"query": {}})
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path, cache_ttl=60)
    try:
        # 1. 0 字节损坏缓存文件不被当成命中，会重新拉取有效内容
        broken = tmp_path / "avatar_76561198000000001_abc.img"
        broken.write_bytes(b"")
        player = PlayerSummary(
            steam_id="76561198000000001",
            persona_name="Alice",
            avatar_full="https://cdn.example.com/fresh-avatar.jpg",
            avatar_hash="abc",
            persona_state=1,
        )
        assert await client.fetch_avatar(player) == b"real-avatar"
        assert broken.read_bytes() == b"real-avatar"

        # 2. HTTP 200 HTML 错误页不写入缓存、退回默认图
        html_player = PlayerSummary(
            steam_id="76561198000000002",
            persona_name="Bob",
            avatar_full="https://cdn.example.com/html-error.jpg",
            avatar_hash="def",
            persona_state=1,
        )
        assert await client.fetch_avatar(html_player) == client._default_avatar
        assert not (tmp_path / "avatar_76561198000000002_def.img").exists()

        # 3. 个人主页含 ?t=... 查询参数的背景/头像直接内存拉取，不写盘缓存
        profile = await client.get_player_profile("76561198000000001")
        assert profile is not None
        assert profile.background == b"bg-ok"
        assert profile.avatar == b"av-ok"
        assert not any(
            name.startswith(("background_", "profile_avatar_", "profile_frame_"))
            for name in os.listdir(tmp_path)
        )

        # 4. 写盘抛 OSError 时不丢弃已下载图片、不向上抛异常
        def fail_write(_path: Path, _data: bytes) -> None:
            raise OSError("disk full")

        monkeypatch.setattr(sc, "_atomic_write_bytes", fail_write)
        assert await client.fetch_game_header("730") == b"valid-header"
        assert (
            await client.fetch_avatar(
                PlayerSummary(
                    steam_id="76561198000000003",
                    persona_name="Carol",
                    avatar_full="https://cdn.example.com/fresh-avatar.jpg",
                    avatar_hash="ghi",
                    persona_state=1,
                )
            )
            == b"real-avatar"
        )

        # 5. storesearch 仅返回 bundle/sub 时不把它们当 AppID，走兜底最终返回 None
        assert await client.search_store_game("BundleOnly") is None

        # 6. prune_expired_cache 清理过期旧文件与陈旧 .tmp，保留未过期文件与长 TTL 游戏图
        old_avatar = tmp_path / "avatar_old_111.img"
        old_avatar.write_bytes(b"old")
        stale_tmp = tmp_path / ".foo.tmp"
        stale_tmp.write_bytes(b"partial")
        mid_game = tmp_path / "game_header_730.jpg"
        mid_game.write_bytes(b"hdr")
        old_ts = time.time() - 5000
        mid_ts = time.time() - 300
        os.utime(old_avatar, (old_ts, old_ts))
        os.utime(stale_tmp, (old_ts, old_ts))
        os.utime(mid_game, (mid_ts, mid_ts))

        await client.prune_expired_cache()
        assert not old_avatar.exists()
        assert not stale_tmp.exists()
        assert mid_game.exists()
        assert broken.exists()
    finally:
        await client.aclose()


async def test_get_player_profile_supports_animated_bg_frame_and_achievement_formats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
        _parse_achievement_progress,
    )

    assert _parse_achievement_progress("121 项成就中的 121 项 45 项为稀有") == (
        121,
        121,
    )
    assert _parse_achievement_progress("15 项成就中的 4 项") == (4, 15)
    assert _parse_achievement_progress("1,200 项成就中的 350 项") == (350, 1200)
    assert _parse_achievement_progress("4 of 15 achievements") == (4, 15)
    assert _parse_achievement_progress("12 / 26") == (12, 26)
    assert _parse_achievement_progress("0 / 0") is None
    assert _parse_achievement_progress("暂无成就") is None

    animated_html = """
    <html><head>
      <title>Steam 社区 :: Misty</title>
      <link rel="image_src" href="https://cdn.example.com/avatar.jpg" />
    </head><body class="flat_page profile_page has_profile_background MidnightTheme">
      <div class="profile_animated_background">
        <video playsinline autoplay muted loop poster="https://cdn.example.com/poster.jpg">
          <source src="https://cdn.example.com/bg.webm" type="video/webm" />
        </video>
      </div>
      <div class="profile_header">
        <div class="profile_avatar_frame">
          <picture>
            <source media="(prefers-reduced-motion: reduce)" srcset="https://cdn.example.com/frame_static.png" />
            <source srcset="https://cdn.example.com/frame_anim.png" />
            <img src="https://cdn.example.com/frame_anim.png" />
          </picture>
        </div>
        <span class="actual_persona_name">Misty</span>
        <div class="header_real_name">
          <bdi></bdi>
          <div class="header_location">
            <img class="profile_flag" src="https://cdn.example.com/cn.gif" />
            Chengdu, Sichuan, China
          </div>
        </div>
        <div class="profile_summary">愿寂夜与暗影永存</div>
        <div class="persona_level">
          <div class="friendPlayerLevel lvl_30"><span class="friendPlayerLevelNum">30</span></div> 级
        </div>
        <div class="profile_header_badge">
          <a class="favorite_badge" href="#">
            <img src="https://cdn.example.com/fav_badge.png" />
            <div class="name">RABI-RIBI!</div>
            <div class="xp">500 点经验值</div>
          </a>
        </div>
      </div>
      <div class="profile_rightcol">
        <div class="profile_in_game persona online">
          <div class="profile_in_game_header">当前在线</div>
        </div>
        <div class="profile_awards">
          <span class="profile_count_link_total">2</span>
          <img src="https://cdn.example.com/award1.png" />
          <img src="https://cdn.example.com/award2.png" />
        </div>
        <div class="profile_badges">
          <span class="profile_count_link_total">48</span>
          <div class="profile_badges_badge"><img src="https://cdn.example.com/b1.png" /></div>
          <div class="profile_badges_badge"><img src="https://cdn.example.com/b2.png" /></div>
        </div>
        <div class="profile_item_links">
          <div class="profile_count_link">
            <span class="count_link_label">游戏</span>
            <span class="profile_count_link_total">164</span>
          </div>
          <div class="profile_count_link">
            <span class="count_link_label">库存</span>
            <span class="profile_count_link_total">&nbsp;</span>
          </div>
        </div>
        <div class="profile_group_links">
          <span class="profile_count_link_total">1</span>
          <div class="profile_primary_group">
            <div class="profile_group_avatar"><img src="https://cdn.example.com/group.jpg" /></div>
            <a class="whiteLink" href="#">Archi's SC Farm</a>
            <div class="profile_group_membercount">5,420,257 名成员</div>
          </div>
        </div>
      </div>
      <div class="recentgame_quicklinks recentgame_recentplaytime">
        <div>37.2 小时（过去 2 周）</div>
      </div>
      <div class="recent_game">
        <div class="game_name">Dead Cells</div>
        <img class="game_capsule" src="https://cdn.example.com/apps/588650/capsule.jpg" />
        <div class="game_info_details">总时数 599 小时 最后运行日期：12 月 10 日</div>
        <span class="showcase_completion_ribbon_group base"></span>
        <span class="game_info_achievement_summary">
          <a class="whiteLink" href="#">121 项成就中的 121 项</a>
          <span class="num_rare">45 项为稀有</span>
        </span>
        <div class="game_info_achievement"><img src="https://cdn.example.com/a1.jpg" /></div>
        <div class="game_info_achievement"><img src="https://cdn.example.com/a2.jpg" /></div>
        <div class="game_info_achievement"><img src="https://cdn.example.com/a3.jpg" /></div>
        <div class="game_info_achievement"><img src="https://cdn.example.com/a4.jpg" /></div>
        <div class="game_info_achievement"><img src="https://cdn.example.com/a5.jpg" /></div>
        <div class="game_info_achievement"><img src="https://cdn.example.com/a6.jpg" /></div>
        <div class="game_info_achievement plus_more">+116</div>
      </div>
      <div class="recent_game">
        <div class="game_name">English Game</div>
        <img class="game_capsule" src="https://cdn.example.com/apps/100/capsule.jpg" />
        <div class="game_info_details">总时数 10 小时</div>
        <span class="game_info_achievement_summary"><a href="#">4 of 15</a></span>
      </div>
      <div class="recent_game">
        <div class="game_name">Legacy Game</div>
        <img class="game_capsule" src="https://cdn.example.com/apps/200/capsule.jpg" />
        <div class="game_info_details">总时数 5 小时 最后运行日期：10 月 1 日</div>
        <span class="game_info_achievement_summary"><span class="ellipsis">12 / 26</span></span>
      </div>
    </body></html>
    """
    static_html = """
    <html><head><title>Steam 社区 :: Bob</title></head><body class="DefaultTheme">
      <div class="profile_background_image_content" style="background-image: url( 'https://cdn.example.com/static_bg.jpg' );"></div>
      <div class="profile_avatar_frame"><img src="https://cdn.example.com/frame_img_only.png" /></div>
      <div class="profile_in_game persona in-game">
        <div class="profile_in_game_header">当前游戏中</div>
        <div class="profile_in_game_name">Celeste</div>
      </div>
    </body></html>
    """
    error_html = """
    <html><head><title>Steam 社区 :: 错误</title></head><body>
      <div class="error_ctn"><h3>找不到指定的个人资料。</h3></div>
    </body></html>
    """

    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        requested_urls.append(url)
        if url.endswith("/profiles/76561198809377434"):
            return httpx.Response(200, text=animated_html)
        if url.endswith("/profiles/76561198000000002"):
            return httpx.Response(200, text=static_html)
        if url.endswith("/profiles/76561198000000404"):
            return httpx.Response(200, text=error_html)
        if url.endswith("/profiles/76561198000000500"):
            return httpx.Response(500, text="server error")
        if url.endswith("poster.jpg"):
            return httpx.Response(200, content=b"animated-poster-bytes")
        if url.endswith("static_bg.jpg"):
            return httpx.Response(200, content=b"static-bg-bytes")
        if url.endswith("frame_static.png"):
            return httpx.Response(200, content=b"static-frame-bytes")
        if url.endswith("frame_img_only.png"):
            return httpx.Response(200, content=b"img-frame-bytes")
        if url.endswith("avatar.jpg"):
            return httpx.Response(200, content=b"avatar-bytes")
        if url.endswith("cn.gif"):
            return httpx.Response(200, content=b"flag-bytes")
        if url.endswith("fav_badge.png"):
            return httpx.Response(200, content=b"fav-badge-bytes")
        if url.endswith(("award1.png", "award2.png")):
            return httpx.Response(200, content=b"award-bytes")
        if url.endswith(("b1.png", "b2.png")):
            return httpx.Response(200, content=b"badge-bytes")
        if url.endswith("group.jpg"):
            return httpx.Response(200, content=b"group-bytes")
        if url.endswith("capsule.jpg"):
            return httpx.Response(200, content=b"capsule-bytes")
        if "/a" in url and url.endswith(".jpg"):
            return httpx.Response(200, content=b"ach-icon")
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path)
    try:
        profile = await client.get_player_profile("76561198809377434")
        assert profile is not None
        assert profile.player_name == "Misty"
        assert profile.theme_id == "MidnightTheme"
        assert profile.location == "Chengdu, Sichuan, China"
        assert profile.flag_image == b"flag-bytes"
        assert profile.level == 30
        assert profile.favorite_badge is not None
        assert profile.favorite_badge.name == "RABI-RIBI!"
        assert profile.favorite_badge.xp == "500 点经验值"
        assert profile.favorite_badge.icon == b"fav-badge-bytes"
        assert profile.status_kind == "online"
        assert profile.status_text == "当前在线"
        assert profile.awards_count == "2"
        assert len(profile.award_icons) == 2
        assert profile.badges_count == "48"
        assert len(profile.badge_icons) == 2
        assert [(c.label, c.count) for c in profile.count_links] == [
            ("游戏", "164"),
            ("库存", None),
        ]
        assert profile.groups_count == "1"
        assert profile.primary_group is not None
        assert profile.primary_group.name == "Archi's SC Farm"
        assert profile.primary_group.member_count == "5,420,257 名成员"
        assert profile.primary_group.avatar == b"group-bytes"
        assert profile.background == b"animated-poster-bytes"
        assert profile.avatar == b"avatar-bytes"
        assert profile.avatar_frame == b"static-frame-bytes"
        assert profile.recent_2_week_play_time == "37.2 小时（过去 2 周）"
        assert len(profile.games) == 3

        g0, g1, g2 = profile.games
        assert (g0.completed_achievements, g0.total_achievements) == (121, 121)
        assert g0.rare_achievements_text == "45 项为稀有"
        assert g0.is_perfect is True
        # 仅抓取前 5 个成就图标，忽略第 6 个和 plus_more
        assert len(g0.achievements) == 5
        assert not any(url.endswith("a6.jpg") for url in requested_urls)
        assert not any(url.endswith("frame_anim.png") for url in requested_urls)

        assert (g1.completed_achievements, g1.total_achievements) == (4, 15)
        assert g1.last_played == ""
        assert g1.is_perfect is False
        assert (g2.completed_achievements, g2.total_achievements) == (12, 26)

        # 静态背景、仅含 <img> 的头像框与游戏中状态同样可正常提取
        static_profile = await client.get_player_profile("76561198000000002")
        assert static_profile is not None
        assert static_profile.background == b"static-bg-bytes"
        assert static_profile.avatar_frame == b"img-frame-bytes"
        assert static_profile.status_kind == "in-game"
        assert static_profile.status_game_name == "Celeste"

        # steam info 专属图片全部走内存拉取，不写入磁盘缓存目录
        assert os.listdir(tmp_path) == []

        # 错误页与非 200 响应直接返回 None，不构造 Unknown 残图
        assert await client.get_player_profile("76561198000000404") is None
        assert await client.get_player_profile("76561198000000500") is None
    finally:
        await client.aclose()


async def test_fetch_game_icon_prefers_browse_cdn_falls_back_to_community_and_caches(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append(url)
        if "IStoreBrowseService" in url:
            input_json = request.url.params.get("input_json", "")
            if "504230" in input_json:
                return httpx.Response(
                    200,
                    json={
                        "response": {
                            "store_items": [
                                {
                                    "appid": 504230,
                                    "assets": {
                                        "community_icon": "04cb7aa0b497a3962e6b1655b7fd81a2cc95d18b"
                                    },
                                }
                            ]
                        }
                    },
                )
            if "413150" in input_json:
                return httpx.Response(503)
            return httpx.Response(200, json={"response": {"store_items": []}})

        if (
            url
            == "https://shared.fastly.steamstatic.com/community_assets/images/apps/504230/04cb7aa0b497a3962e6b1655b7fd81a2cc95d18b.jpg"
        ):
            return httpx.Response(200, content=b"celeste-icon-cdn")

        if url == "https://steamcommunity.com/app/413150":
            return httpx.Response(
                200,
                text='<div class="apphub_AppIcon"><img src="https://cdn.example.com/stardew.jpg"></div>',
            )
        if url == "https://cdn.example.com/stardew.jpg":
            return httpx.Response(200, content=b"stardew-icon-fallback")
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path, cache_ttl=10)
    try:
        # 1. 优先经 IStoreBrowseService 取 community_icon 直连 CDN，不请求社区 HTML
        icon = await client.fetch_game_icon("504230")
        assert icon == b"celeste-icon-cdn"
        assert not any("steamcommunity.com/app/504230" in u for u in calls)
        cache_file = tmp_path / "game_icon_504230.png"
        assert cache_file.read_bytes() == b"celeste-icon-cdn"

        # 超过常规 TTL(10s) 但未超长 TTL(300s) 仍命中磁盘缓存且不被 prune 误删
        mid_ts = time.time() - 60
        os.utime(cache_file, (mid_ts, mid_ts))
        await client.prune_expired_cache()
        assert cache_file.exists()
        before_cached = len(calls)
        assert await client.fetch_game_icon("504230") == b"celeste-icon-cdn"
        assert len(calls) == before_cached

        # 2. IStoreBrowseService 失败时回退社区页 apphub_AppIcon 抓取
        fallback = await client.fetch_game_icon("413150")
        assert fallback == b"stardew-icon-fallback"
        assert (
            tmp_path / "game_icon_413150.png"
        ).read_bytes() == b"stardew-icon-fallback"

        # 3. 非法 AppID 直接返回 None，不发请求
        before_invalid = len(calls)
        assert await client.fetch_game_icon("../bad") is None
        assert await client.fetch_game_icon("") is None
        assert len(calls) == before_invalid
    finally:
        await client.aclose()


async def test_store_assets_hashed_urls_cache_sharing_batch_prefetch_and_security(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import json

    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
        _build_community_icon_url,
        _build_store_asset_url,
    )

    # 1. URL 模板与社区图标安全校验：拒绝目录穿越、非法协议、空白与反斜杠
    valid_fmt = "steam/apps/4115450/${FILENAME}?t=1793261976"
    assert (
        _build_store_asset_url(valid_fmt, "abc123/header_schinese.jpg")
        == "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/4115450/abc123/header_schinese.jpg?t=1793261976"
    )
    assert (
        _build_store_asset_url("https://cdn.example.com/${FILENAME}", "a/b.jpg")
        == "https://cdn.example.com/a/b.jpg"
    )
    assert _build_store_asset_url(valid_fmt, "../secret.jpg") is None
    assert _build_store_asset_url(valid_fmt, "%2e%2e/secret.jpg") is None
    assert _build_store_asset_url(valid_fmt, "a\\b.jpg") is None
    assert _build_store_asset_url(valid_fmt, "https://evil.test/x.jpg") is None
    assert _build_store_asset_url("file:///etc/${FILENAME}", "passwd") is None
    assert _build_store_asset_url("javascript:${FILENAME}", "alert(1)") is None
    assert _build_store_asset_url("//evil.test/${FILENAME}", "x.jpg") is None
    assert _build_store_asset_url("steam/apps/4115450/no_placeholder", "a.jpg") is None

    assert (
        _build_community_icon_url("4115450", "ce420dc4")
        == "https://shared.fastly.steamstatic.com/community_assets/images/apps/4115450/ce420dc4.jpg"
    )
    assert _build_community_icon_url("4115450", "../bad") is None
    assert _build_community_icon_url("4115450", "javascript:alert(1)") is None
    assert _build_community_icon_url("4115450", "https://evil.test/../a.png") is None

    # 2. 端到端测试：带哈希素材抓取、detail -> 4 类素材共享缓存、manifest 内降级、瞬时 503 不写空标记与批量预热
    browse_batches: list[list[int]] = []
    transient_fail_888 = True

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "appdetails" in url:
            appid = request.url.params.get("appids", "")
            if appid == "4115450":
                return httpx.Response(
                    200,
                    json={
                        "4115450": {
                            "success": True,
                            "data": {"name": "影之刃零", "is_free": False},
                        }
                    },
                )
            return httpx.Response(200, json={appid: {"success": False}})

        if "GetNumberOfCurrentPlayers" in url:
            return httpx.Response(
                200, json={"response": {"result": 1, "player_count": 100}}
            )

        if "IStoreBrowseService" in url:
            payload = json.loads(request.url.params["input_json"])
            ids = [int(entry["appid"]) for entry in payload["ids"]]
            browse_batches.append(ids)
            if ids == [888] and transient_fail_888:
                return httpx.Response(503)

            items: list[dict[str, object]] = []
            for aid in ids:
                if aid == 4115450:
                    items.append(
                        {
                            "appid": 4115450,
                            "name": "影之刃零",
                            "assets": {
                                "asset_url_format": "steam/apps/4115450/${FILENAME}?t=1793261976",
                                "header": "h1/header_schinese.jpg",
                                "header_2x": "h1/header_schinese_2x.jpg",
                                "main_capsule": "m1/capsule.jpg",
                                "library_capsule": "p1/library_capsule_schinese.jpg",
                                "library_hero": "b1/library_hero_schinese.jpg",
                                "community_icon": "ce420dc458dd3d7af276f48fbaa44a05876760dc",
                            },
                        }
                    )
                elif aid == 50001:
                    items.append(
                        {
                            "appid": 50001,
                            "assets": {
                                "asset_url_format": "steam/apps/50001/${FILENAME}",
                                "header": "missing_h/header.jpg",
                                "header_2x": "missing_h/header_2x.jpg",
                                "main_capsule": "ok_m/main_capsule.jpg",
                                "library_capsule": "missing_p/cap.jpg",
                                "library_capsule_2x": "ok_p/cap_2x.jpg",
                            },
                        }
                    )
                elif aid == 888:
                    items.append(
                        {
                            "appid": 888,
                            "assets": {
                                "asset_url_format": "steam/apps/888/${FILENAME}",
                                "header": "ok_888/header.jpg",
                            },
                        }
                    )
                else:
                    items.append(
                        {
                            "appid": aid,
                            "assets": {
                                "asset_url_format": f"steam/apps/{aid}/${{FILENAME}}",
                                "library_capsule": f"h{aid}/batch_cap.jpg",
                            },
                        }
                    )
            return httpx.Response(200, json={"response": {"store_items": items}})

        if "steam/apps/4115450/h1/header_schinese.jpg" in url:
            return httpx.Response(200, content=b"pbz-header")
        if "steam/apps/4115450/p1/library_capsule_schinese.jpg" in url:
            return httpx.Response(200, content=b"pbz-portrait")
        if "steam/apps/4115450/b1/library_hero_schinese.jpg" in url:
            return httpx.Response(200, content=b"pbz-hero")
        if "apps/4115450/ce420dc458dd3d7af276f48fbaa44a05876760dc.jpg" in url:
            return httpx.Response(200, content=b"pbz-icon")
        if "steam/apps/50001/ok_m/main_capsule.jpg" in url:
            return httpx.Response(200, content=b"50001-main-capsule")
        if "steam/apps/50001/ok_p/cap_2x.jpg" in url:
            return httpx.Response(200, content=b"50001-cap-2x")
        if "steam/apps/888/ok_888/header.jpg" in url:
            return httpx.Response(200, content=b"888-recovered")
        if "/batch_cap.jpg" in url:
            return httpx.Response(200, content=b"batch-portrait")
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path, cache_ttl=60)
    try:
        # fetch_store_game_detail 请求一次 IStoreBrowseService(include_assets=True) 后，
        # 紧接着拉取 4115450 的 4 类素材全部直接复用同一缓存，0 次额外 IStoreBrowseService 请求
        detail = await client.fetch_store_game_detail("4115450")
        assert detail is not None
        assert detail.name == "影之刃零"
        assert browse_batches == [[4115450]]

        assert await client.fetch_game_header("4115450") == b"pbz-header"
        assert await client.fetch_game_portrait("4115450") == b"pbz-portrait"
        assert await client.fetch_game_background("4115450") == b"pbz-hero"
        assert await client.fetch_game_icon("4115450") == b"pbz-icon"
        assert browse_batches == [[4115450]]

        # manifest 内降级顺序：header -> header_2x -> main_capsule；library_capsule -> library_capsule_2x
        assert await client.fetch_game_header("50001") == b"50001-main-capsule"
        assert await client.fetch_game_portrait("50001") == b"50001-cap-2x"
        assert browse_batches == [[4115450], [50001]]

        # IStoreBrowseService 瞬时 503 + 旧直拼 404 不应写入 _none 空标记，恢复后立即拿到带哈希封面
        assert await client.fetch_game_header("888") is None
        assert not (tmp_path / "game_header_888_none").exists()
        transient_fail_888 = False
        assert await client.fetch_game_header("888") == b"888-recovered"

        # prefetch_store_assets 跳过内存已缓存（4115450）和磁盘已有新鲜文件（90000），
        # 将其余 52 个 AppID 自动按 50 + 2 分批预热，随后逐个拉取不再发额外 browse 请求
        (tmp_path / "game_portrait_90000.jpg").write_bytes(b"disk-hit")
        batch_ids = ["4115450", "90000", *[str(10000 + i) for i in range(52)]]
        before_prefetch = len(browse_batches)
        await client.prefetch_store_assets(batch_ids, cache_prefix="game_portrait")
        new_batches = browse_batches[before_prefetch:]
        assert sorted(len(b) for b in new_batches) == [2, 50]
        assert all(4115450 not in b and 90000 not in b for b in new_batches)

        after_prefetch = len(browse_batches)
        assert await client.fetch_game_portrait("10000") == b"batch-portrait"
        assert await client.fetch_game_portrait("10051") == b"batch-portrait"
        assert await client.fetch_game_portrait("90000") == b"disk-hit"
        assert len(browse_batches) == after_prefetch
    finally:
        await client.aclose()


async def test_miniprofile_presence_parsing_cache_reuse_and_failure_fallback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asyncio

    from nonebot_plugin_steam_info_next.infra import steam_client as sc_mod
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient
    from nonebot_plugin_steam_info_next.models import InGamePresence

    now = [1000.0]
    monkeypatch.setattr(sc_mod.time, "monotonic", lambda: now[0])

    miniprofile_calls: list[tuple[str, str]] = []
    sid_rich = "76561198000000001"
    sid_blank = "76561198000000002"
    sid_fail = "76561198000000003"
    sid_err = "76561198000000004"
    acc_rich = str(int(sid_rich) - sc_mod.STEAM_ID_OFFSET)
    acc_blank = str(int(sid_blank) - sc_mod.STEAM_ID_OFFSET)
    acc_fail = str(int(sid_fail) - sc_mod.STEAM_ID_OFFSET)
    acc_err = str(int(sid_err) - sc_mod.STEAM_ID_OFFSET)
    fail_503 = True

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/miniprofile/" in url:
            accept_lang = request.headers.get("accept-language", "")
            miniprofile_calls.append((url, accept_lang))
            if f"/miniprofile/{acc_rich}/json" in url:
                return httpx.Response(
                    200,
                    json={
                        "avatar_frame": "https://example.com/frame_hd2.png",
                        "in_game": {
                            "name": "  HELLDIVERS™ 绝地潜兵2 \n ",
                            "rich_presence": "  在船舰上\r\n  准备跃迁  ",
                        },
                    },
                )
            if f"/miniprofile/{acc_blank}/json" in url:
                return httpx.Response(
                    200,
                    json={
                        "in_game": {"name": "   ", "rich_presence": "\n\t  "},
                    },
                )
            if f"/miniprofile/{acc_fail}/json" in url:
                if fail_503:
                    return httpx.Response(503)
                return httpx.Response(
                    200,
                    json={"in_game": {"name": "蔚蓝", "rich_presence": "第 7 章"}},
                )
            if f"/miniprofile/{acc_err}/json" in url:
                raise httpx.ConnectError("miniprofile unreachable")
        if "frame_hd2.png" in url:
            return httpx.Response(200, content=b"hd2-frame")
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path, cache_ttl=60)
    try:
        # 并发调用 fetch_avatar_frame + fetch_in_game_presence 复用同一次 miniprofile 请求，且携带中文语言头
        frame, presence = await asyncio.gather(
            client.fetch_avatar_frame(sid_rich),
            client.fetch_in_game_presence(sid_rich),
        )
        assert frame == b"hd2-frame"
        assert presence == InGamePresence(
            game_name="HELLDIVERS™ 绝地潜兵2",
            rich_presence="在船舰上 准备跃迁",
        )
        assert len(miniprofile_calls) == 1
        assert miniprofile_calls[0][1] == "zh-CN,zh;q=0.9,en;q=0.8"

        # 30 秒短缓存期内再次查询零额外请求；超期后重新拉取
        assert await client.fetch_in_game_presence(sid_rich) == presence
        assert len(miniprofile_calls) == 1
        now[0] += 31.0
        assert await client.fetch_in_game_presence(sid_rich) == presence
        assert len(miniprofile_calls) == 2

        # 空白字符串规范化为 None；非法 SteamID 直接降级返回空结构
        assert await client.fetch_in_game_presence(sid_blank) == InGamePresence()
        assert await client.fetch_in_game_presence("not-a-steam-id") == InGamePresence()
        assert await client.fetch_in_game_presence("12345") == InGamePresence()

        # 非 200 与网络异常静默降级，失败缓存 15s 内不重复请求，且头像框不误写 _none 标记
        assert await client.fetch_in_game_presence(sid_fail) == InGamePresence()
        assert await client.fetch_avatar_frame(sid_fail) is None
        assert not (tmp_path / f"avatar_frame_{sid_fail}_none").exists()
        fail_count_before = sum(1 for u, _ in miniprofile_calls if acc_fail in u)
        assert fail_count_before == 1

        fail_503 = False
        now[0] += 16.0
        assert await client.fetch_in_game_presence(sid_fail) == InGamePresence(
            game_name="蔚蓝", rich_presence="第 7 章"
        )
        assert await client.fetch_in_game_presence(sid_err) == InGamePresence()
    finally:
        await client.aclose()


async def test_get_player_summaries_handles_null_response_and_malformed_items(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient

    mode = "null_response"

    def handler(_request: httpx.Request) -> httpx.Response:
        if mode == "null_response":
            return httpx.Response(200, json={"response": None})
        return httpx.Response(
            200,
            json={
                "response": {
                    "players": [
                        _raw_player("76561198000000001", "Alice"),
                        {
                            **_raw_player("76561198000000002", "BadState"),
                            "personastate": "invalid",
                        },
                        {
                            **_raw_player("76561198000000003", "BoolState"),
                            "personastate": True,
                        },
                        {
                            **_raw_player("76561198000000004", "BoolLogoff"),
                            "lastlogoff": True,
                        },
                        "not-a-dict",
                    ]
                }
            },
        )

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"])
    try:
        assert await client.get_player_summaries(["76561198000000001"]) == []

        mode = "mixed"
        players = await client.get_player_summaries(
            [
                "76561198000000001",
                "76561198000000002",
                "76561198000000003",
                "76561198000000004",
            ]
        )
        assert [p.steam_id for p in players] == [
            "76561198000000001",
            "76561198000000004",
        ]
        assert players[1].last_logoff is None
    finally:
        await client.aclose()


async def test_miniprofile_game_switch_real_inflight_dedup_and_cancellation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import asyncio

    from nonebot_plugin_steam_info_next.infra import steam_client as sc_mod
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient
    from nonebot_plugin_steam_info_next.models import InGamePresence

    now = [2000.0]
    monkeypatch.setattr(sc_mod.time, "monotonic", lambda: now[0])

    sid_switch = "76561198000000011"
    sid_dedup = "76561198000000012"
    sid_cancel_waiter = "76561198000000013"
    sid_cancel_leader = "76561198000000014"
    acc_switch = str(int(sid_switch) - sc_mod.STEAM_ID_OFFSET)
    acc_dedup = str(int(sid_dedup) - sc_mod.STEAM_ID_OFFSET)
    acc_cancel_waiter = str(int(sid_cancel_waiter) - sc_mod.STEAM_ID_OFFSET)
    acc_cancel_leader = str(int(sid_cancel_leader) - sc_mod.STEAM_ID_OFFSET)

    switch_stage = [0]
    call_counts: dict[str, int] = {}
    entered: dict[str, asyncio.Event] = {
        acc_dedup: asyncio.Event(),
        acc_cancel_waiter: asyncio.Event(),
        acc_cancel_leader: asyncio.Event(),
    }
    release: dict[str, asyncio.Event] = {
        acc_dedup: asyncio.Event(),
        acc_cancel_waiter: asyncio.Event(),
        acc_cancel_leader: asyncio.Event(),
    }

    async def fake_send(
        self: httpx.AsyncClient, request: httpx.Request, **kwargs: object
    ) -> httpx.Response:
        url = str(request.url)
        if f"/miniprofile/{acc_switch}/json" in url:
            call_counts[acc_switch] = call_counts.get(acc_switch, 0) + 1
            if switch_stage[0] == 0:
                return httpx.Response(
                    200,
                    json={
                        "in_game": {
                            "name": "绝地潜兵2",
                            "is_non_steam": False,
                            "logo": "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/553850/h1/capsule_231x87.jpg",
                            "rich_presence": "在船舰上",
                        }
                    },
                )
            if switch_stage[0] == 1:
                return httpx.Response(
                    200,
                    json={
                        "in_game": {
                            "name": "蔚蓝",
                            "is_non_steam": False,
                            "logo": "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/504230/h2/capsule_231x87.jpg",
                            "rich_presence": "第 7 章",
                        }
                    },
                )
            if switch_stage[0] == 2:
                # 模拟 Steam 服务端 miniprofile 尚未切到新游戏，logo 仍指向旧 AppID
                return httpx.Response(
                    200,
                    json={
                        "in_game": {
                            "name": "绝地潜兵2",
                            "is_non_steam": False,
                            "logo": "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/553850/h1/capsule_231x87.jpg",
                            "rich_presence": "旧游戏状态",
                        }
                    },
                )
            if switch_stage[0] == 3:
                # 模拟 Steam 社区尚未同步出 in_game 字段（空闲响应），不得打上目标游戏缓存标签
                return httpx.Response(200, json={"persona_name": "Alice"})
            if switch_stage[0] == 4:
                # 模拟非 Steam 游戏快捷方式，不能匹配 Steam AppID
                return httpx.Response(
                    200,
                    json={
                        "in_game": {
                            "name": "本地软件",
                            "is_non_steam": True,
                            "rich_presence": "",
                        }
                    },
                )
            return httpx.Response(
                200,
                json={
                    "in_game": {
                        "name": "艾尔登法环",
                        "is_non_steam": False,
                        "logo": "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/1245620/capsule_231x87.jpg",
                        "rich_presence": "宁姆格福",
                    }
                },
            )

        for acc, title in (
            (acc_dedup, "共享请求"),
            (acc_cancel_waiter, "等待者取消"),
            (acc_cancel_leader, "领导者取消"),
        ):
            if f"/miniprofile/{acc}/json" in url:
                call_counts[acc] = call_counts.get(acc, 0) + 1
                entered[acc].set()
                await release[acc].wait()
                return httpx.Response(
                    200,
                    json={
                        "in_game": {
                            "name": title,
                            "is_non_steam": False,
                            "logo": "https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/730/capsule_231x87.jpg",
                            "rich_presence": "在线",
                        }
                    },
                )

        return httpx.Response(404)

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path, cache_ttl=60)
    try:
        # 1. 30 秒内切游戏绕过旧游戏缓存；依据真实 logo URL 核对 AppID，防旧游戏/空闲/非 Steam 错配
        p1 = await client.fetch_in_game_presence(sid_switch, expected_game_id="553850")
        assert p1 == InGamePresence(game_name="绝地潜兵2", rich_presence="在船舰上")
        assert call_counts[acc_switch] == 1

        # 同一游戏命中缓存
        assert (
            await client.fetch_in_game_presence(sid_switch, expected_game_id="553850")
            == p1
        )
        assert call_counts[acc_switch] == 1

        # 切换为 504230：立即绕过 553850 缓存拉新
        switch_stage[0] = 1
        p2 = await client.fetch_in_game_presence(sid_switch, expected_game_id="504230")
        assert p2 == InGamePresence(game_name="蔚蓝", rich_presence="第 7 章")
        assert call_counts[acc_switch] == 2

        # 切换为 1245620，但 Steam 返回 logo 仍是 553850：防错配回退空 InGamePresence
        switch_stage[0] = 2
        assert (
            await client.fetch_in_game_presence(sid_switch, expected_game_id="1245620")
            == InGamePresence()
        )
        assert call_counts[acc_switch] == 3

        # 社区尚未同步出 in_game 字段：返回空且不缓存为 1245620，下次可立即拉新
        switch_stage[0] = 3
        assert (
            await client.fetch_in_game_presence(sid_switch, expected_game_id="1245620")
            == InGamePresence()
        )
        assert call_counts[acc_switch] == 4

        # is_non_steam=True 同样不匹配 Steam AppID，且不锁死 1245620 缓存
        switch_stage[0] = 4
        assert (
            await client.fetch_in_game_presence(sid_switch, expected_game_id="1245620")
            == InGamePresence()
        )
        assert call_counts[acc_switch] == 5

        switch_stage[0] = 5
        assert await client.fetch_in_game_presence(
            sid_switch, expected_game_id="1245620"
        ) == InGamePresence(game_name="艾尔登法环", rich_presence="宁姆格福")
        assert call_counts[acc_switch] == 6

        # 2. 真实重叠并发请求只发一次 HTTP
        t1 = asyncio.create_task(
            client.fetch_in_game_presence(sid_dedup, expected_game_id="730")
        )
        await entered[acc_dedup].wait()
        t2 = asyncio.create_task(
            client.fetch_in_game_presence(sid_dedup, expected_game_id="730")
        )
        await asyncio.sleep(0)
        release[acc_dedup].set()
        res1, res2 = await asyncio.gather(t1, t2)
        assert (
            res1 == res2 == InGamePresence(game_name="共享请求", rich_presence="在线")
        )
        assert call_counts[acc_dedup] == 1

        # 3. 并发等待者取消不影响发起者正常完成与写入缓存
        leader = asyncio.create_task(
            client.fetch_in_game_presence(sid_cancel_waiter, expected_game_id="730")
        )
        await entered[acc_cancel_waiter].wait()
        waiter = asyncio.create_task(
            client.fetch_in_game_presence(sid_cancel_waiter, expected_game_id="730")
        )
        await asyncio.sleep(0)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        release[acc_cancel_waiter].set()
        assert await leader == InGamePresence(
            game_name="等待者取消", rich_presence="在线"
        )
        assert call_counts[acc_cancel_waiter] == 1
        assert await client.fetch_in_game_presence(
            sid_cancel_waiter, expected_game_id="730"
        ) == InGamePresence(game_name="等待者取消", rich_presence="在线")
        assert call_counts[acc_cancel_waiter] == 1

        # 4. 发起者取消时唤醒等待者（优雅降级为空结构）且不污染缓存，后续调用可重新拉取
        leader2 = asyncio.create_task(
            client.fetch_in_game_presence(sid_cancel_leader, expected_game_id="730")
        )
        await entered[acc_cancel_leader].wait()
        waiter2 = asyncio.create_task(
            client.fetch_in_game_presence(sid_cancel_leader, expected_game_id="730")
        )
        await asyncio.sleep(0)
        leader2.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leader2
        assert await waiter2 == InGamePresence()
        assert sid_cancel_leader not in client._miniprofile_inflight
        release[acc_cancel_leader].set()
        assert await client.fetch_in_game_presence(
            sid_cancel_leader, expected_game_id="730"
        ) == InGamePresence(game_name="领导者取消", rich_presence="在线")
        assert call_counts[acc_cancel_leader] == 2
    finally:
        await client.aclose()


async def test_store_detail_browse_fallback_unknown_language_and_profile_header_digest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import (
        SteamAPIClient,
    )

    profile_html = """
    <html><head><title>Steam 社区 :: Tester</title></head><body>
      <div class="recent_game">
        <div class="game_name">Game A</div>
        <img class="game_capsule" src="https://cdn.example.com/a/capsule.jpg" />
        <div class="game_info_details">总时数 1 小时</div>
      </div>
      <div class="recent_game">
        <div class="game_name">Game B</div>
        <img class="game_capsule" src="https://cdn.example.com/b/capsule.jpg" />
        <div class="game_info_details">总时数 2 小时</div>
      </div>
    </body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "appdetails" in url:
            return httpx.Response(503)
        if "GetNumberOfCurrentPlayers" in url:
            return httpx.Response(
                200, json={"response": {"result": 1, "player_count": 5}}
            )
        if "IStoreBrowseService" in url:
            return httpx.Response(
                200,
                json={
                    "response": {
                        "store_items": [
                            {
                                "appid": 777777,
                                "name": "Browse Only Game",
                                "is_free": False,
                            }
                        ]
                    }
                },
            )
        if url.endswith("/profiles/76561198000000099"):
            return httpx.Response(200, text=profile_html)
        if url == "https://cdn.example.com/a/capsule.jpg":
            return httpx.Response(200, content=b"img-a")
        if url == "https://cdn.example.com/b/capsule.jpg":
            return httpx.Response(200, content=b"img-b")
        return httpx.Response(404)

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path)
    try:
        # appdetails 失败降级 Browse 时 supports_schinese 为 None（未知），不误判为「无简中」
        detail = await client.fetch_store_game_detail("777777")
        assert detail is not None
        assert detail.name == "Browse Only Game"
        assert detail.supports_schinese is None

        # 同文件名不同路径的近期游戏胶囊封面直接内存独立拉取，不互串且不写盘
        profile = await client.get_player_profile("76561198000000099")
        assert profile is not None
        assert [g.game_image for g in profile.games] == [b"img-a", b"img-b"]
        assert os.listdir(tmp_path) == []
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_pool_timeout_resets_http_client_and_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """遇到 PoolTimeout 时关闭失效的 AsyncClient 并用新建连接池重试成功。"""
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient

    seen_clients: list[httpx.AsyncClient] = []

    async def fake_send(
        self: httpx.AsyncClient, request: httpx.Request, **kwargs: object
    ) -> httpx.Response:
        seen_clients.append(self)
        if len(seen_clients) == 1:
            raise httpx.PoolTimeout("pool exhausted", request=request)
        return httpx.Response(
            200,
            json={
                "response": {
                    "players": [
                        {
                            "steamid": "76561198000000001",
                            "personaname": "Recovered",
                            "personastate": 1,
                        }
                    ]
                }
            },
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path)
    try:
        players = await client.get_player_summaries(["76561198000000001"])
        assert len(players) == 1
        assert players[0].persona_name == "Recovered"
        assert len(seen_clients) == 2
        assert seen_clients[0] is not seen_clients[1]
        assert seen_clients[0].is_closed
        assert not seen_clients[1].is_closed
    finally:
        await client.aclose()


@pytest.mark.asyncio
async def test_concurrent_pool_timeout_does_not_close_replacement_client(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """多个并发请求同时触发 PoolTimeout 时只关闭旧实例，不误关新重建的客户端。"""
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient

    client = SteamAPIClient(api_keys=["k1"], cache_dir=tmp_path)
    first_client = client._get_http()
    closed_clients: list[httpx.AsyncClient] = []
    orig_aclose = httpx.AsyncClient.aclose

    async def tracked_aclose(self: httpx.AsyncClient) -> None:
        closed_clients.append(self)
        await orig_aclose(self)

    async def fake_send(
        self: httpx.AsyncClient, request: httpx.Request, **kwargs: object
    ) -> httpx.Response:
        if self is first_client:
            # 让多个并发任务同时停在旧客户端上再一起触发 PoolTimeout
            await asyncio.sleep(0)
            raise httpx.PoolTimeout("pool exhausted", request=request)
        return httpx.Response(
            200,
            json={"response": {"players": []}},
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "aclose", tracked_aclose)
    monkeypatch.setattr(httpx.AsyncClient, "send", fake_send)
    try:
        results = await asyncio.gather(
            client.get_player_summaries(["76561198000000001"]),
            client.get_player_summaries(["76561198000000002"]),
            client.get_player_summaries(["76561198000000003"]),
        )
        assert results == [[], [], []]
        assert closed_clients == [first_client]
        assert client._http is not None
        assert client._http is not first_client
        assert not client._http.is_closed
    finally:
        await client.aclose()
