from __future__ import annotations

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from local_vless_mgr import panel
from local_vless_mgr.config import Settings
from local_vless_mgr.models import RunResult
from local_vless_mgr.panel import PanelState, add_panel_routes, servers_payload, status_payload

CONFIGS = """\
vless://11111111-2222-3333-4444-555555555555@de.example.com:443?security=reality&sni=de.example.com&pbk=abc&sid=12&type=tcp#%F0%9F%87%A9%F0%9F%87%AA%20Germany%20%E2%9A%A1120ms
vless://aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee@us.example.com:8443?security=tls&type=ws&path=%2Fws#%F0%9F%87%BA%F0%9F%87%B8%20United%20States%20%E2%9A%A1850ms
"""


def _settings(tmp_path, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "data_dir": str(tmp_path),
        "state_file": str(tmp_path / "state.json"),
        "interval": 900,
        "backend": "json",
    }
    values.update(overrides)
    return Settings(**values)


def _panel_app(state: PanelState, trigger) -> web.Application:
    app = web.Application()
    add_panel_routes(app, state, trigger)
    return app


def test_status_payload_empty(tmp_path):
    state = PanelState(_settings(tmp_path))
    payload = status_payload(state)

    assert payload["running"] is False
    assert payload["cycle_count"] == 0
    assert payload["totals"] == {"total": 0, "alive": 0, "dead": 0, "pushed": 0}
    assert payload["interval"] == 900
    assert payload["backend"] == "json"
    assert payload["last_run"] is None
    assert {sub["path"] for sub in payload["subscriptions"]} >= {"/sub", "/sub.txt", "/best"}


def test_status_payload_after_cycle(tmp_path):
    state = PanelState(_settings(tmp_path))
    state.last_result = RunResult(total=120, alive=7, dead=113, pushed=7, errors=["fetch: boom"])
    state.cycle_count = 3
    state.last_finished_at = 1_700_000_000.0

    payload = status_payload(state)

    assert payload["totals"]["alive"] == 7
    assert payload["cycle_count"] == 3
    assert payload["errors"] == ["fetch: boom"]
    assert payload["last_run"].startswith("2023-11-1")


def test_servers_payload_parses_configs(tmp_path):
    (tmp_path / "configs.txt").write_text(CONFIGS, encoding="utf-8")

    payload = servers_payload(tmp_path)

    assert payload["count"] == 2
    first, second = payload["servers"]
    assert first["address"] == "de.example.com"
    assert first["port"] == 443
    assert first["security"] == "reality"
    assert first["latency_ms"] == 120
    assert first["uri"].startswith("vless://")
    assert second["latency_ms"] == 850


def test_servers_payload_without_files(tmp_path):
    assert servers_payload(tmp_path) == {"count": 0, "servers": []}


async def test_index_serves_panel_html(tmp_path):
    state = PanelState(_settings(tmp_path))
    async with TestClient(TestServer(_panel_app(state, lambda: True))) as client:
        resp = await client.get("/")
        assert resp.status == 200
        assert resp.content_type == "text/html"
        body = await resp.text()
        assert "Собрать сейчас" in body
        assert "/api/status" in body


async def test_api_status_and_servers(tmp_path):
    state = PanelState(_settings(tmp_path))
    (tmp_path / "configs.txt").write_text(CONFIGS, encoding="utf-8")

    async with TestClient(TestServer(_panel_app(state, lambda: True))) as client:
        resp = await client.get("/api/status")
        assert resp.status == 200
        assert (await resp.json())["running"] is False

        resp = await client.get("/api/servers")
        assert resp.status == 200
        assert (await resp.json())["count"] == 2


async def test_api_run_starts_cycle(tmp_path):
    state = PanelState(_settings(tmp_path))
    calls: list[int] = []

    def trigger() -> bool:
        calls.append(1)
        return not calls[1:]

    async with TestClient(TestServer(_panel_app(state, trigger))) as client:
        first = await client.post("/api/run")
        assert first.status == 202
        assert (await first.json())["started"] is True

        second = await client.post("/api/run")
        assert second.status == 409
        assert (await second.json())["started"] is False

    assert len(calls) == 2


def test_subscription_links_match_server_routes():
    routes = {path for path, _fmt, _note in panel.SUBSCRIPTIONS}
    assert routes == {"/sub", "/sub.json", "/sub.txt", "/best"}
