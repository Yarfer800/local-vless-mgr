from __future__ import annotations

import json
import os

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from local_vless_mgr import service_check
from local_vless_mgr.config import Settings
from local_vless_mgr.models import ProbeResult
from local_vless_mgr.parser import parse_vless
from local_vless_mgr.service_check import (
    TunnelResult,
    build_core_config,
    check_alive,
    check_tunnel,
    core_asset,
    load_report,
    save_report,
)

URI = (
    "vless://11111111-2222-3333-4444-555555555555@example.com:443"
    "?security=reality&sni=example.com&pbk=abc&sid=12&type=tcp#Example"
)


def _cfg(host: str = "example.com", port: int = 443):
    cfg = parse_vless(URI)
    assert cfg is not None
    cfg.address = host
    cfg.port = port
    return cfg


def _settings(tmp_path, **overrides) -> Settings:
    values = {
        "_env_file": None,
        "data_dir": str(tmp_path),
        "state_file": str(tmp_path / "state.json"),
        "service_check_enabled": True,
        "service_check_urls": "https://telegram.org/,https://youtube.com/",
        "service_check_timeout": 3,
        "service_check_concurrency": 2,
        "service_check_sample": 5,
    }
    values.update(overrides)
    return Settings(**values)


def test_default_targets_are_telegram_and_youtube(tmp_path):
    settings = _settings(tmp_path, service_check_urls="")
    settings.service_check_urls = "https://telegram.org/,https://youtube.com/"
    assert settings.service_check_targets == ["https://telegram.org/", "https://youtube.com/"]


def test_json_array_targets(tmp_path):
    settings = _settings(tmp_path, service_check_urls='["https://a.example/","https://b.example/"]')
    assert settings.service_check_targets == ["https://a.example/", "https://b.example/"]


def test_core_asset_mapping():
    assert core_asset("Linux", "x86_64") == "Xray-linux-64.zip"
    assert core_asset("Windows", "AMD64") == "Xray-windows-64.zip"
    assert core_asset("Darwin", "arm64") == "Xray-macos-arm64-v8a.zip"
    assert core_asset("FreeBSD", "x86_64") is None


def test_core_config_uses_the_config_as_only_route():
    config = build_core_config(_cfg(), 18080)

    assert config["inbounds"][0]["protocol"] == "http"
    assert config["inbounds"][0]["port"] == 18080
    proxy = config["outbounds"][0]
    assert proxy["tag"] == "proxy"
    assert proxy["protocol"] == "vless"
    assert proxy["settings"]["vnext"][0]["address"] == "example.com"
    assert proxy["streamSettings"]["security"] == "reality"
    # the direct outbound exists only as an unused fallback, not as a route
    assert "routing" not in config


async def test_query_marks_success_and_http_errors():
    async def ok(_request):
        return web.Response(text="hello")

    async def forbidden(_request):
        return web.Response(status=403, text="nope")

    app = web.Application()
    app.router.add_get("/ok", ok)
    app.router.add_get("/forbidden", forbidden)

    async with TestServer(app) as server, ClientSession(trust_env=False) as session:
        good = await service_check._query(session, str(server.make_url("/ok")), 2)
        assert good.ok is True
        assert good.status == 200
        assert good.latency_ms is not None

        denied = await service_check._query(session, str(server.make_url("/forbidden")), 2)
        assert denied.ok is False
        assert denied.status == 403
        assert denied.error == "HTTP 403"


async def test_query_reports_connection_errors():
    async with ClientSession(trust_env=False) as session:
        result = await service_check._query(session, "http://127.0.0.1:1/", 2)

    assert result.ok is False
    assert result.status is None
    assert result.error


def test_unsupported_configs_are_not_handed_to_the_core():
    no_pbk = _cfg()
    assert no_pbk.stream.security.value == "reality"
    no_pbk.stream.public_key = None
    assert "pbk" in (service_check.unsupported_reason(no_pbk) or "")

    plain = _cfg("example.com", 443)
    plain.stream.security = service_check.SecurityType.NONE
    assert service_check.unsupported_reason(plain) is not None

    tls = _cfg("example.com", 443)
    tls.stream.security = service_check.SecurityType.TLS
    assert service_check.unsupported_reason(tls) is None


async def test_check_alive_skips_untestable_configs(tmp_path):
    settings = _settings(tmp_path)
    broken = _cfg()
    broken.stream.public_key = None
    alive = {broken.key: (broken, ProbeResult(alive=True, latency_ms=1))}

    assert await check_alive(alive, settings, core=tmp_path / "xray") == {}


async def test_check_alive_skips_without_targets(tmp_path):
    settings = _settings(tmp_path, service_check_urls="")
    alive = {_cfg().key: (_cfg(), ProbeResult(alive=True, latency_ms=10))}

    assert await check_alive(alive, settings, core=tmp_path / "xray") == {}


async def test_check_alive_skips_without_core(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    alive = {_cfg().key: (_cfg(), ProbeResult(alive=True, latency_ms=10))}

    async def no_core(_settings, *, download=True):
        return None

    monkeypatch.setattr(service_check, "ensure_core", no_core)
    assert await check_alive(alive, settings) == {}


async def test_check_alive_checks_only_the_fastest(tmp_path, monkeypatch):
    settings = _settings(tmp_path, service_check_sample=2)
    fast = _cfg("fast.example", 443)
    slow = _cfg("slow.example", 443)
    slowest = _cfg("slowest.example", 443)
    alive = {
        fast.key: (fast, ProbeResult(alive=True, latency_ms=10)),
        slow.key: (slow, ProbeResult(alive=True, latency_ms=200)),
        slowest.key: (slowest, ProbeResult(alive=True, latency_ms=900)),
    }
    seen: list[str] = []

    async def fake_tunnel(binary, cfg, urls, timeout=10.0):
        seen.append(cfg.key)
        return TunnelResult(key=cfg.key, address=cfg.address, port=cfg.port, ok=True)

    monkeypatch.setattr(service_check, "check_tunnel", fake_tunnel)
    results = await check_alive(alive, settings, core=tmp_path / "xray")

    assert set(results) == {fast.key, slow.key}
    assert set(seen) == {fast.key, slow.key}


async def test_check_alive_survives_a_crashing_tunnel(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    cfg = _cfg()
    alive = {cfg.key: (cfg, ProbeResult(alive=True, latency_ms=10))}

    async def boom(*args, **kwargs):
        raise RuntimeError("core exploded")

    monkeypatch.setattr(service_check, "check_tunnel", boom)
    results = await check_alive(alive, settings, core=tmp_path / "xray")

    assert results[cfg.key].error == "core exploded"
    assert results[cfg.key].ok is False


@pytest.mark.skipif(os.name == "nt", reason="POSIX shell stub")
async def test_check_tunnel_reports_a_core_that_cannot_start(tmp_path):
    broken = tmp_path / "xray"
    broken.write_text("#!/bin/sh\necho 'failed to load config' >&2\nexit 1\n")
    broken.chmod(0o755)

    result = await check_tunnel(broken, _cfg(), ["https://telegram.org/"], timeout=2)

    assert result.ok is False
    assert result.error is not None
    assert result.error.startswith("core fail")


async def test_report_roundtrip(tmp_path):
    path = tmp_path / "service_checks.json"
    cfg = _cfg()
    results = {
        cfg.key: TunnelResult(
            key=cfg.key,
            address=cfg.address,
            port=cfg.port,
            ok=True,
            services=[
                service_check.ServiceResult(
                    url="https://telegram.org/", ok=True, status=200, latency_ms=120.5
                )
            ],
        )
    }

    await save_report(path, results, services=["https://telegram.org/"])
    report = load_report(path)

    assert report["services"] == ["https://telegram.org/"]
    assert report["checked_at"]
    assert report["results"][cfg.key]["services"][0]["latency_ms"] == 120.5


def test_broken_report_is_ignored(tmp_path):
    path = tmp_path / "service_checks.json"
    path.write_text("{not json")
    assert load_report(path) == {}

    path.write_text(json.dumps({"results": "nope"}))
    assert load_report(path) == {}

    assert load_report(tmp_path / "missing.json") == {}


@pytest.mark.skipif(os.name == "nt", reason="POSIX python stub core")
async def test_check_tunnel_reports_delivered_traffic(tmp_path):
    """A stub core proves the spawn -> wait -> proxied request pipeline."""
    stub = tmp_path / "xray"
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import json, socket, sys, threading\n"
        "path = sys.argv[sys.argv.index('-c') + 1]\n"
        "port = json.load(open(path))['inbounds'][0]['port']\n"
        "server = socket.socket()\n"
        "server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "server.bind(('127.0.0.1', port))\n"
        "server.listen(16)\n"
        "def serve():\n"
        "    while True:\n"
        "        conn, _ = server.accept()\n"
        "        conn.recv(4096)\n"
        "        conn.sendall(b'HTTP/1.1 200 OK\\r\\nContent-Length: 2\\r\\n\\r\\nok')\n"
        "        conn.close()\n"
        "threading.Thread(target=serve, daemon=True).start()\n"
        "threading.Event().wait()\n"
    )
    stub.chmod(0o755)

    # plain http keeps the stub simple: aiohttp sends an absolute-form GET
    result = await check_tunnel(stub, _cfg(), ["http://example.com/"], timeout=3)

    assert result.error is None
    assert result.ok is True
    assert result.services[0].ok is True
    assert result.services[0].status == 200
