from __future__ import annotations

import asyncio
import json

from aiohttp import web
from aiohttp.test_utils import TestServer

from local_vless_mgr.collector import run_collect
from local_vless_mgr.config import Settings
from local_vless_mgr.state import load_state


async def _tcp_echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    writer.close()


async def test_end_to_end_with_real_fetch_and_probe(tmp_path):
    """Full cycle: HTTP feed → parser → real TCP probe → files → JSON backend."""
    server = await asyncio.start_server(_tcp_echo, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]

    lines = [
        f"vless://uuid-{idx:04d}@127.0.0.1:{port}?type=tcp&security=none#S{idx}"
        for idx in range(4)
    ]
    lines.append("this is not a config")
    feed_text = "\n".join(lines)

    async def feed_handler(_request: web.Request) -> web.Response:
        return web.Response(text=feed_text, content_type="text/plain")

    app = web.Application()
    app.router.add_get("/feed.txt", feed_handler)
    feed = TestServer(app)
    await feed.start_server()

    settings = Settings(
        _env_file=None,
        sources=str(feed.make_url("/feed.txt")),
        data_dir=str(tmp_path),
        state_file=str(tmp_path / "state.json"),
        backend="json",
        probe_sample=0,
        geoip_enabled=False,
        probe_timeout=2,
        probe_concurrency=4,
    )

    try:
        result = await run_collect(settings)
    finally:
        await feed.close()
        server.close()
        await server.wait_closed()

    assert result.total == 4
    assert result.alive == 4
    assert result.dead == 0
    assert result.pushed == 4

    configs_text = (tmp_path / "configs.txt").read_text().splitlines()
    assert len(configs_text) == 4
    assert all(line.startswith("vless://") for line in configs_text)

    sub = json.loads((tmp_path / "sub.json").read_text())
    assert sub["route"]["final"] == "🇺🇳 Best"
    assert len([o for o in sub["outbounds"] if o["type"] == "vless"]) == 4

    alive_json = json.loads((tmp_path / "alive.json").read_text())
    assert alive_json["count"] == 4
    assert all(server["alive"] for server in alive_json["servers"])

    state = load_state(tmp_path / "state.json")
    assert len(state.alive) == 4


async def test_second_cycle_reprobes_previous_alive_first(tmp_path):
    server = await asyncio.start_server(_tcp_echo, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    feed_text = "\n".join(
        f"vless://uuid-{idx:04d}@127.0.0.1:{port}#S{idx}" for idx in range(6)
    )

    async def feed_handler(_request: web.Request) -> web.Response:
        return web.Response(text=feed_text, content_type="text/plain")

    app = web.Application()
    app.router.add_get("/feed.txt", feed_handler)
    feed = TestServer(app)
    await feed.start_server()

    def settings() -> Settings:
        return Settings(
            _env_file=None,
            sources=str(feed.make_url("/feed.txt")),
            data_dir=str(tmp_path),
            state_file=str(tmp_path / "state.json"),
            backend="json",
            probe_sample=3,
            geoip_enabled=False,
            probe_timeout=2,
            probe_concurrency=2,
        )

    try:
        first = await run_collect(settings())
        first_state = load_state(tmp_path / "state.json")
        second = await run_collect(settings())
    finally:
        await feed.close()
        server.close()
        await server.wait_closed()

    assert first.alive == 3
    assert second.alive == 3
    # the second cycle re-probed exactly the servers that were alive before
    assert load_state(tmp_path / "state.json").alive_keys == first_state.alive_keys
