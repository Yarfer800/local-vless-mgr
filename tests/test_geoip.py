from __future__ import annotations

from aiohttp import web
from aiohttp.test_utils import TestServer

from local_vless_mgr.geoip import BATCH_SIZE, enrich_countries
from tests.conftest import make_config


async def _geoip_server(requests: list[list[dict]]):
    async def handler(request: web.Request) -> web.Response:
        payload = await request.json()
        requests.append(payload)
        return web.json_response(
            [
                {
                    "status": "success",
                    "query": item["query"],
                    "countryCode": "DE",
                    "country": "Germany",
                }
                for item in payload
            ]
        )

    app = web.Application()
    app.router.add_post("/batch", handler)
    return TestServer(app)


async def test_batches_respect_api_limit():
    requests: list[list[dict]] = []
    server = await _geoip_server(requests)
    await server.start_server()
    try:
        total = BATCH_SIZE * 2 + 7
        configs = [make_config(uuid=f"uuid-{i}", address=f"h{i}.example") for i in range(total)]
        resolved = await enrich_countries(configs, url=str(server.make_url("/batch")))
    finally:
        await server.close()

    assert resolved == total
    assert [len(batch) for batch in requests] == [BATCH_SIZE, BATCH_SIZE, 7]
    assert all(cfg.country_code == "DE" and cfg.country == "Germany" for cfg in configs)


async def test_display_fields_do_not_touch_identity():
    requests: list[list[dict]] = []
    server = await _geoip_server(requests)
    await server.start_server()
    try:
        cfg = make_config(address="h.example", remark="original")
        key, uri = cfg.key, cfg.to_uri()
        await enrich_countries([cfg], url=str(server.make_url("/batch")))
    finally:
        await server.close()

    assert cfg.country == "Germany"
    assert cfg.remark == "original"
    assert cfg.key == key
    assert cfg.to_uri() == uri


async def test_private_addresses_are_not_queried():
    requests: list[list[dict]] = []
    server = await _geoip_server(requests)
    await server.start_server()
    try:
        configs = [make_config(address="192.168.1.10"), make_config(address="10.0.0.5")]
        resolved = await enrich_countries(configs, url=str(server.make_url("/batch")))
    finally:
        await server.close()

    assert resolved == 0
    assert requests == []


async def test_http_error_is_not_fatal():
    async def handler(request: web.Request) -> web.Response:
        return web.Response(status=500, text="boom")

    app = web.Application()
    app.router.add_post("/batch", handler)
    server = TestServer(app)
    await server.start_server()
    try:
        cfg = make_config(address="h.example")
        assert await enrich_countries([cfg], url=str(server.make_url("/batch"))) == 0
    finally:
        await server.close()
    assert cfg.country is None
