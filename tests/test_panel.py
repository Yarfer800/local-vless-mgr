from __future__ import annotations

from fastapi.testclient import TestClient

from local_vless_mgr import panel
from local_vless_mgr.config import Settings
from local_vless_mgr.models import RunResult
from local_vless_mgr.panel import (
    PanelState,
    create_panel_app,
    servers_payload,
    status_payload,
)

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


def test_status_payload_empty(tmp_path):
    payload = status_payload(PanelState(_settings(tmp_path)))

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


def test_index_serves_panel_html(tmp_path):
    state = PanelState(_settings(tmp_path))
    client = TestClient(create_panel_app(state, lambda: True))

    resp = client.get("/")

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/html")
    assert "Собрать сейчас" in resp.text
    assert "/api/status" in resp.text


def test_api_status_and_servers(tmp_path):
    state = PanelState(_settings(tmp_path))
    (tmp_path / "configs.txt").write_text(CONFIGS, encoding="utf-8")
    client = TestClient(create_panel_app(state, lambda: True))

    status = client.get("/api/status").json()
    assert status["running"] is False
    assert status["totals"]["alive"] == 0

    servers = client.get("/api/servers").json()
    assert servers["count"] == 2
    assert servers["last_run"] is None


def test_api_run_starts_cycle(tmp_path):
    state = PanelState(_settings(tmp_path))
    calls: list[int] = []

    def trigger() -> bool:
        calls.append(1)
        return not calls[1:]

    client = TestClient(create_panel_app(state, trigger))

    first = client.post("/api/run")
    assert first.status_code == 202
    assert first.json() == {"started": True}

    second = client.post("/api/run")
    assert second.status_code == 409
    assert second.json()["started"] is False
    assert len(calls) == 2


def test_subscription_links_match_server_routes():
    from local_vless_mgr.subserver import ROUTES

    routes = {path for path, _fmt, _note in panel.SUBSCRIPTIONS}
    assert routes <= set(ROUTES)
