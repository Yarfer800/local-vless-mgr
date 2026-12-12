from __future__ import annotations

import json

import pytest

from local_vless_mgr import collector
from local_vless_mgr.config import Settings
from local_vless_mgr.models import ProbeResult
from local_vless_mgr.state import load_state
from tests.conftest import make_config


def make_settings(tmp_path, **overrides) -> Settings:
    values = {
        "data_dir": str(tmp_path),
        "state_file": str(tmp_path / "state.json"),
        "backend": "json",
        "probe_sample": 0,
        "geoip_enabled": False,
        "sources": "https://example.com/feed.txt",
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def fast_network(monkeypatch):
    """Replace network + probe with deterministic fakes."""
    configs = [
        make_config(uuid=f"uuid-{idx}", address=f"h{idx}.example", remark=f"S{idx}")
        for idx in range(3)
    ]

    async def fake_fetch(urls, timeout=30, concurrency=5):
        return list(configs), []

    async def fake_probe_all(items, timeout=5.0, concurrency=20):
        return {cfg.key: ProbeResult(True, 10.0 + idx) for idx, cfg in enumerate(items)}

    monkeypatch.setattr(collector, "fetch_configs", fake_fetch)
    monkeypatch.setattr(collector, "probe_all", fake_probe_all)
    return configs


async def test_service_checks_disabled_by_default(tmp_path, fast_network):
    settings = make_settings(tmp_path)
    result = await collector.run_collect(settings)

    assert result.checked == 0
    assert not (tmp_path / "service_checks.json").exists()


async def test_service_checks_are_written_when_enabled(tmp_path, fast_network, monkeypatch):
    from local_vless_mgr.service_check import ServiceResult, TunnelResult

    async def fake_check(alive, settings, *, core=None):
        cfg = next(iter(alive.values()))[0]
        return {
            cfg.key: TunnelResult(
                key=cfg.key,
                address=cfg.address,
                port=cfg.port,
                ok=True,
                services=[ServiceResult("https://telegram.org/", True, 200, 90.0)],
            )
        }

    monkeypatch.setattr(collector, "check_alive", fake_check)
    settings = make_settings(
        tmp_path,
        service_check_enabled=True,
        service_check_urls="https://telegram.org/",
    )
    result = await collector.run_collect(settings)

    assert result.checked == 1
    assert result.services_ok == 1
    report = json.loads((tmp_path / "service_checks.json").read_text())
    assert report["services"] == ["https://telegram.org/"]
    # the subscription itself is unchanged by the checks
    assert (tmp_path / "configs.txt").read_text().count("vless://") == 3


async def test_service_check_failure_does_not_break_the_cycle(tmp_path, fast_network, monkeypatch):
    async def boom(alive, settings, *, core=None):
        raise RuntimeError("no core")

    monkeypatch.setattr(collector, "check_alive", boom)
    settings = make_settings(
        tmp_path,
        service_check_enabled=True,
        service_check_urls="https://telegram.org/",
    )
    result = await collector.run_collect(settings)

    assert result.alive == 3
    assert result.checked == 0
    assert not (tmp_path / "service_checks.json").exists()


async def test_run_collect_publishes_and_persists(tmp_path, fast_network):
    settings = make_settings(tmp_path)
    result = await collector.run_collect(settings)

    assert (result.total, result.alive, result.dead, result.pushed) == (3, 3, 0, 3)

    assert (tmp_path / "configs.txt").read_text().count("vless://") == 3
    assert (tmp_path / "best.txt").exists()
    assert json.loads((tmp_path / "sub.json").read_text())["route"]["final"]

    data = json.loads((tmp_path / "alive.json").read_text())
    assert data["count"] == 3

    state = load_state(tmp_path / "state.json")
    assert state.alive_keys == {cfg.key for cfg in fast_network}


async def test_run_collect_filters_slow_servers(tmp_path, monkeypatch, fast_network):
    async def fake_probe_all(items, timeout=5.0, concurrency=20):
        return {
            cfg.key: ProbeResult(True, 5000.0 if idx else 10.0)
            for idx, cfg in enumerate(items)
        }

    monkeypatch.setattr(collector, "probe_all", fake_probe_all)
    settings = make_settings(tmp_path, max_latency_ms=1000)
    result = await collector.run_collect(settings)

    assert result.alive == 1
    assert result.dead == 2
    assert (tmp_path / "configs.txt").read_text().count("vless://") == 1


async def test_run_collect_without_configs_does_nothing(tmp_path, monkeypatch):
    async def empty_fetch(urls, timeout=30, concurrency=5):
        return [], ["source down"]

    monkeypatch.setattr(collector, "fetch_configs", empty_fetch)
    result = await collector.run_collect(make_settings(tmp_path))

    assert result.total == 0
    assert result.pushed == 0
    assert result.errors == ["source down"]
    assert not (tmp_path / "configs.txt").exists()


async def test_run_collect_without_alive_servers(tmp_path, monkeypatch, fast_network):
    async def dead_probe(items, timeout=5.0, concurrency=20):
        return {cfg.key: ProbeResult(False, None, "refused") for cfg in items}

    monkeypatch.setattr(collector, "probe_all", dead_probe)
    result = await collector.run_collect(make_settings(tmp_path))

    assert result.alive == 0
    assert result.pushed == 0
    assert not (tmp_path / "configs.txt").exists()


async def test_run_collect_geoip_failure_is_not_fatal(tmp_path, monkeypatch, fast_network):
    async def boom(*args, **kwargs):
        raise RuntimeError("geoip down")

    monkeypatch.setattr(collector, "enrich_countries", boom)
    result = await collector.run_collect(make_settings(tmp_path, geoip_enabled=True))
    assert result.pushed == 3


async def test_run_collect_probe_timeout(tmp_path, monkeypatch, fast_network):
    async def slow_probe(items, timeout=5.0, concurrency=20):
        raise TimeoutError

    monkeypatch.setattr(collector, "probe_all", slow_probe)
    result = await collector.run_collect(make_settings(tmp_path))
    assert result.pushed == 0
    assert "probe timeout" in result.errors


def test_probe_budget_scales_with_sample(tmp_path):
    settings = make_settings(tmp_path, probe_timeout=5, probe_concurrency=20)
    assert collector._probe_budget(settings, 0) == 60
    assert collector._probe_budget(settings, 1000) > 60


# ── backend factory ───────────────────────────────────────

async def test_create_backend_json(tmp_path):
    backend = await collector.create_backend(make_settings(tmp_path))
    assert type(backend).__name__ == "JsonBackend"


async def test_create_backend_xray(tmp_path):
    backend = await collector.create_backend(make_settings(tmp_path, backend="xray"))
    assert type(backend).__name__ == "XrayOutboundBackend"


async def test_create_backend_marzban_requires_url(tmp_path):
    with pytest.raises(ValueError, match="MARZBAN_URL"):
        await collector.create_backend(make_settings(tmp_path, backend="marzban"))


async def test_create_backend_unknown_falls_back(tmp_path):
    backend = await collector.create_backend(make_settings(tmp_path, backend="nope"))
    assert type(backend).__name__ == "JsonBackend"


async def test_create_backend_all_includes_marzban_when_configured(tmp_path):
    settings = make_settings(tmp_path, backend="all", marzban_url="http://marzban:8000")
    backend = await collector.create_backend(settings)
    assert type(backend).__name__ == "_MultiBackend"
    assert len(backend._backends) == 3
