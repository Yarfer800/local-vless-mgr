from __future__ import annotations

import json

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


def _state_with_env(tmp_path, **overrides) -> PanelState:
    env_file = tmp_path / ".env"
    env_file.write_text("# settings\nBACKEND=json\n", encoding="utf-8")
    return PanelState(_settings(tmp_path, **overrides), env_file=env_file)


def test_servers_merge_tunnel_results(tmp_path):
    (tmp_path / "configs.txt").write_text(CONFIGS, encoding="utf-8")
    cfg = panel.parse_line(CONFIGS.splitlines()[0])
    assert cfg is not None
    report = {
        "checked_at": "2026-12-12T10:00:00+00:00",
        "services": ["https://telegram.org/"],
        "results": {
            cfg.key: {
                "ok": True,
                "error": None,
                "services": [
                    {"url": "https://telegram.org/", "ok": True, "status": 200, "latency_ms": 99.0}
                ],
            }
        },
    }

    payload = servers_payload(tmp_path, None, report)
    checked = next(row for row in payload["servers"] if row["address"] == "de.example.com")

    assert checked["tunnel_ok"] is True
    assert checked["services"][0]["latency_ms"] == 99.0

    unchecked = next(row for row in payload["servers"] if row["address"] == "us.example.com")
    assert unchecked["services"] == []
    assert unchecked["tunnel_ok"] is None


def test_settings_api_roundtrip(tmp_path):
    state = _state_with_env(tmp_path)
    client = TestClient(create_panel_app(state, lambda: True))

    initial = client.get("/api/settings").json()
    assert initial["service_check_enabled"] is False
    assert initial["service_check_urls"] == ["https://telegram.org/", "https://youtube.com/"]

    resp = client.post(
        "/api/settings",
        json={
            "service_check_enabled": True,
            "service_check_urls": ["https://telegram.org/", "https://example.com/health"],
            "service_check_timeout": 12,
        },
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["errors"] == []
    assert body["settings"]["service_check_enabled"] is True

    env_text = (tmp_path / ".env").read_text()
    assert "SERVICE_CHECK_ENABLED=true" in env_text
    assert "SERVICE_CHECK_TIMEOUT=12" in env_text
    assert '"https://example.com/health"' in env_text
    assert "BACKEND=json" in env_text  # untouched lines survive

    # applied live, no restart needed
    assert state.settings.service_check_enabled is True
    assert state.settings.service_check_targets == [
        "https://telegram.org/",
        "https://example.com/health",
    ]
    assert state.settings.service_check_timeout == 12

    assert client.get("/api/settings").json()["service_check_enabled"] is True


def test_settings_api_rejects_bad_input(tmp_path):
    state = _state_with_env(tmp_path)
    client = TestClient(create_panel_app(state, lambda: True))

    resp = client.post(
        "/api/settings",
        json={
            "service_check_enabled": True,
            "service_check_urls": ["ftp://nope", "telegram.org"],
            "service_check_timeout": 0,
        },
    )

    assert resp.status_code == 400
    errors = resp.json()["errors"]
    assert any("ftp://nope" in item for item in errors)
    assert any("таймаут" in item.lower() or "timeout" in item for item in errors)
    # nothing is written or applied on validation failure
    assert "SERVICE_CHECK_ENABLED" not in (tmp_path / ".env").read_text()
    assert state.settings.service_check_enabled is False


def test_status_includes_service_checks(tmp_path):
    (tmp_path / "service_checks.json").write_text(
        json.dumps(
            {
                "checked_at": "2026-12-12T10:00:00+00:00",
                "services": ["https://telegram.org/"],
                "results": {"k": {"ok": True, "services": []}},
            }
        ),
        encoding="utf-8",
    )
    state = PanelState(_settings(tmp_path, service_check_enabled=True))
    client = TestClient(create_panel_app(state, lambda: True))

    svc = client.get("/api/status").json()["service_checks"]

    assert svc["enabled"] is True
    assert svc["services"] == ["https://telegram.org/"]
    assert svc["checked"] == 1
    assert svc["ok"] == 1


def test_subscription_links_match_server_routes():
    from local_vless_mgr.subserver import ROUTES

    routes = {path for path, _fmt, _note in panel.SUBSCRIPTIONS}
    assert routes <= set(ROUTES)
