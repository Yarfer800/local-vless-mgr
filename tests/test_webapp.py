from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from local_vless_mgr import webapp
from local_vless_mgr.config import Settings
from local_vless_mgr.models import RunResult
from local_vless_mgr.panel import PanelState
from local_vless_mgr.webapp import Collector, create_app, panel_url


def _settings(tmp_path, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "data_dir": str(tmp_path),
        "state_file": str(tmp_path / "state.json"),
        "interval": 60,
        "backend": "json",
        "sub_port": 8080,
    }
    values.update(overrides)
    return Settings(**values)


def test_panel_url_rewrites_wildcard_bind(tmp_path):
    assert panel_url(_settings(tmp_path, sub_host="0.0.0.0")) == "http://127.0.0.1:8080/"
    assert panel_url(_settings(tmp_path, sub_host="192.168.1.5")) == "http://192.168.1.5:8080/"


def test_app_serves_subscriptions_and_panel(tmp_path):
    (tmp_path / "configs.txt").write_text("vless://one\n", encoding="utf-8")
    (tmp_path / "sub.json").write_text('{"version": 2}', encoding="utf-8")
    state = PanelState(_settings(tmp_path))
    client = TestClient(create_app(_settings(tmp_path), state))

    assert client.get("/api/status").status_code == 200
    sub = client.get("/sub")
    assert sub.status_code == 200
    assert sub.json() == {"version": 2}
    assert client.get("/sub.txt").text == "vless://one\n"


def test_missing_subscription_returns_503(tmp_path):
    state = PanelState(_settings(tmp_path))
    client = TestClient(create_app(_settings(tmp_path), state))

    resp = client.get("/best")

    assert resp.status_code == 503
    assert resp.headers["Retry-After"] == "60"


def test_healthz_ok_without_subscription(tmp_path):
    state = PanelState(_settings(tmp_path))
    client = TestClient(create_app(_settings(tmp_path), state))
    resp = client.get("/healthz")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert body["version"]
    assert body["running"] is False
    assert body["cycle_count"] == 0
    assert body["uptime_seconds"] >= 0


async def test_collector_runs_one_cycle(tmp_path, monkeypatch):
    calls: list[Settings] = []

    async def fake_collect(settings: Settings) -> RunResult:
        calls.append(settings)
        return RunResult(total=10, alive=3, dead=7, pushed=3)

    monkeypatch.setattr(webapp, "run_collect", fake_collect)
    state = PanelState(_settings(tmp_path))
    collector = Collector(_settings(tmp_path), state)

    assert collector.trigger() is True
    assert collector.trigger() is False  # one cycle at a time
    await collector.task()

    assert len(calls) == 1
    assert state.running is False
    assert state.cycle_count == 1
    assert state.last_result.total == 10
    assert state.last_finished_at is not None


async def test_collector_records_errors(tmp_path, monkeypatch):
    async def boom(settings: Settings) -> RunResult:
        raise RuntimeError("source is down")

    monkeypatch.setattr(webapp, "run_collect", boom)
    state = PanelState(_settings(tmp_path))
    collector = Collector(_settings(tmp_path), state)

    await collector.run_once()

    assert state.cycle_count == 1
    assert state.errors == ["source is down"]
    assert state.last_result is None


async def test_collector_loop_sleeps_between_cycles(tmp_path, monkeypatch):
    cycles: list[int] = []

    async def fake_collect(settings: Settings) -> RunResult:
        cycles.append(1)
        return RunResult(total=1, alive=1)

    monkeypatch.setattr(webapp, "run_collect", fake_collect)
    state = PanelState(_settings(tmp_path, interval=3600))
    collector = Collector(state.settings, state)

    task = asyncio.create_task(collector.loop())
    await asyncio.sleep(0.05)

    assert len(cycles) == 1
    assert state.next_run_at is not None

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
