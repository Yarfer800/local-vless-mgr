from __future__ import annotations

import json

from aiohttp.test_utils import TestClient, TestServer

from local_vless_mgr.subserver import create_app


async def test_serves_json_subscription_as_sub(tmp_path):
    payload = {"version": 2, "outbounds": []}
    (tmp_path / "sub.json").write_text(json.dumps(payload))
    (tmp_path / "configs.txt").write_text("vless://one\n")
    (tmp_path / "best.txt").write_text("vless://best\n")

    async with TestClient(TestServer(create_app(tmp_path))) as client:
        resp = await client.get("/sub")
        assert resp.status == 200
        assert resp.content_type == "application/json"
        assert await resp.json() == payload

        resp = await client.get("/sub.txt")
        assert resp.status == 200
        assert resp.headers["Content-Type"].startswith("text/plain")
        assert await resp.text() == "vless://one\n"

        resp = await client.get("/best")
        assert resp.status == 200
        assert await resp.text() == "vless://best\n"

        resp = await client.get("/")
        assert resp.status == 200
        assert "/sub.txt" in await resp.text()


async def test_missing_file_returns_503(tmp_path):
    async with TestClient(TestServer(create_app(tmp_path))) as client:
        resp = await client.get("/sub")
        assert resp.status == 503
        assert resp.headers["Retry-After"] == "60"


async def test_unknown_path_is_404(tmp_path):
    async with TestClient(TestServer(create_app(tmp_path))) as client:
        resp = await client.get("/nope")
        assert resp.status == 404


async def test_no_store_headers(tmp_path):
    (tmp_path / "sub.json").write_text('{"version": 2}')
    async with TestClient(TestServer(create_app(tmp_path))) as client:
        resp = await client.get("/sub.json")
        assert resp.headers["Cache-Control"] == "no-store"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
