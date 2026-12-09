from __future__ import annotations

import asyncio
import ssl

import pytest

from local_vless_mgr.models import SecurityType
from local_vless_mgr.prober import probe_all, probe_one


@pytest.fixture
async def tcp_server():
    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    try:
        yield port
    finally:
        server.close()
        await server.wait_closed()


@pytest.fixture
async def tls_server(cert_paths):
    cert, key = cert_paths
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(certfile=str(cert), keyfile=str(key))

    async def handler(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()

    server = await asyncio.start_server(handler, "127.0.0.1", 0, ssl=ctx)
    port = server.sockets[0].getsockname()[1]
    try:
        yield port
    finally:
        server.close()
        await server.wait_closed()


async def test_tcp_probe_is_alive(tcp_server, config_factory):
    cfg = config_factory(address="127.0.0.1", port=tcp_server)
    result = await probe_one(cfg, timeout=3)
    assert result.alive, result.error
    assert result.latency_ms is not None


async def test_tls_probe_is_alive(tls_server, config_factory):
    """Regression: TLS probing used to pass host/port together with sock."""
    cfg = config_factory(
        address="127.0.0.1",
        port=tls_server,
        security=SecurityType.TLS,
        sni="localhost",
    )
    result = await probe_one(cfg, timeout=3)
    assert result.alive, result.error


async def test_closed_port_is_dead(config_factory):
    # Port 1 on localhost is not listening in the test environment.
    cfg = config_factory(address="127.0.0.1", port=1)
    result = await probe_one(cfg, timeout=1)
    assert not result.alive
    assert result.error


async def test_unresolvable_host_is_dead(config_factory):
    cfg = config_factory(address="does-not-exist.invalid", port=443)
    result = await probe_one(cfg, timeout=1)
    assert not result.alive
    assert "DNS" in (result.error or "")


async def test_probe_all_keys_by_identity(tcp_server, config_factory):
    configs = [
        config_factory(address="127.0.0.1", port=tcp_server, uuid=f"uuid-{idx}")
        for idx in range(5)
    ]
    results = await probe_all(configs, timeout=2, concurrency=2)
    assert set(results) == {cfg.key for cfg in configs}
    assert all(r.alive for r in results.values())


async def test_probe_all_empty(config_factory):
    assert await probe_all([], timeout=1, concurrency=4) == {}
