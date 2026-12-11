from __future__ import annotations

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

        # 2. 全成就分批查询（27 款分为 25 + 2）、局部失败优雅降级且不污染缓存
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

        # 3. 含 ?t=... 查询参数的主页背景/头像在 Windows 上安全缓存
        profile = await client.get_player_profile("76561198000000001")
        assert profile.background == b"bg-ok"
        assert profile.avatar == b"av-ok"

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
