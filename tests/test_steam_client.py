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
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.params.get("key", "")
        calls.append(key)
        if key == "bad-key":
            return httpx.Response(403)
        if len(calls) == 2:
            return httpx.Response(429, headers={"Retry-After": "1"})
        return httpx.Response(200, json={"response": {"players": [_raw_player()]}})

    _mock_http(monkeypatch, handler)
    client = SteamAPIClient(
        api_keys=["bad-key", "good-key"],
        max_retries=1,
        backoff_factor=0.01,
    )
    try:
        with patch("asyncio.sleep", new_callable=AsyncMock) as sleep_mock:
            players = await client.get_player_summaries(["76561198000000001"])
        assert len(players) == 1
        assert players[0].steam_id == "76561198000000001"
        assert calls == ["bad-key", "good-key", "good-key"]
        sleep_mock.assert_awaited_once_with(1.0)
    finally:
        await client.aclose()


async def test_get_player_summaries_batches_over_100_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient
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
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient
    from nonebot_plugin_steam_info_next.models import PlayerSummary

    def handler(request: httpx.Request) -> httpx.Response:
        if "miniprofile" in str(request.url):
            return httpx.Response(
                200, json={"avatar_frame": "https://example.com/frame_gold.png"}
            )
        if "frame_gold.png" in str(request.url):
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

        # 过期的空头像框标记失效后，重新拉取并缓存新头像框
        frame = await client.fetch_avatar_frame("76561198000000001")
        assert frame == b"gold-frame"
        assert not none_marker.exists()
        assert (
            tmp_path / "avatar_frame_76561198000000001_frame_gold.png"
        ).read_bytes() == b"gold-frame"
    finally:
        await client.aclose()


async def test_request_error_returns_empty_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient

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
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient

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
        backoff_factor=0.01,
    )
    try:
        with patch("asyncio.sleep", new_callable=AsyncMock):
            players = await client.get_player_summaries(["76561198000000001"])
        assert calls == ["k1", "k1", "k1", "k2"]
        assert [player.steam_id for player in players] == ["76561198000000001"]
    finally:
        await client.aclose()


async def test_get_player_profile_unescapes_html_entities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from nonebot_plugin_steam_info_next.infra.steam_client import SteamAPIClient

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
