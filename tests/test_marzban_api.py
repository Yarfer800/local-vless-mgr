from __future__ import annotations

from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from local_vless_mgr.backends.marzban import (
    BALANCER_TAG,
    INBOUND_TAG,
    OUTBOUND_PREFIX,
    MarzbanBackend,
    client_uuid,
)
from local_vless_mgr.models import SecurityType
from tests.conftest import alive_map, make_config

TOKEN = "test-token"


class FakeMarzban:
    """Minimal Marzban API double: token, core config, users."""

    def __init__(self) -> None:
        self.config: dict[str, Any] = {
            "log": {"loglevel": "warning"},
            "inbounds": [
                {
                    "tag": "existing",
                    "port": 443,
                    "protocol": "vless",
                    "settings": {"clients": []},
                }
            ],
            "outbounds": [{"tag": "DIRECT", "protocol": "freedom"}],
            "routing": {"rules": []},
        }
        self.users: dict[str, dict] = {}
        self.token_requests = 0
        self.config_puts = 0
        self.restarts = 0
        self.deletes: list[str] = []

    # -- handlers ------------------------------------------------------

    async def token(self, request: web.Request) -> web.Response:
        self.token_requests += 1
        form = await request.post()
        if form.get("username") != "admin" or form.get("password") != "secret":
            return web.json_response({"detail": "bad credentials"}, status=401)
        return web.json_response({"access_token": TOKEN})

    def _authorized(self, request: web.Request) -> bool:
        return request.headers.get("Authorization") == f"Bearer {TOKEN}"

    async def get_config(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"detail": "unauthorized"}, status=401)
        return web.json_response(self.config)

    async def put_config(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"detail": "unauthorized"}, status=401)
        self.config = await request.json()
        self.config_puts += 1
        return web.json_response({"detail": "ok"})

    async def restart(self, request: web.Request) -> web.Response:
        self.restarts += 1
        return web.json_response({"detail": "ok"})

    async def list_users(self, request: web.Request) -> web.Response:
        offset = int(request.query.get("offset", 0))
        limit = int(request.query.get("limit", 100))
        items = list(self.users.values())
        return web.json_response({"users": items[offset:offset + limit], "total": len(items)})

    async def get_user(self, request: web.Request) -> web.Response:
        user = self.users.get(request.match_info["username"])
        if user is None:
            return web.json_response({"detail": "not found"}, status=404)
        return web.json_response(user)

    async def create_user(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"detail": "unauthorized"}, status=401)
        body = await request.json()
        name = body["username"]
        if name in self.users:
            return web.json_response({"detail": "duplicate"}, status=409)
        self.users[name] = {**body, "subscription_url": f"/sub/{name}"}
        return web.json_response(self.users[name], status=200)

    async def update_user(self, request: web.Request) -> web.Response:
        name = request.match_info["username"]
        if name not in self.users:
            return web.json_response({"detail": "not found"}, status=404)
        body = await request.json()
        self.users[name].update(body)
        self.users[name]["subscription_url"] = f"/sub/{name}"
        return web.json_response(self.users[name])

    async def delete_user(self, request: web.Request) -> web.Response:
        name = request.match_info["username"]
        self.users.pop(name, None)
        self.deletes.append(name)
        return web.Response(status=204)

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/api/admin/token", self.token)
        app.router.add_get("/api/core/config", self.get_config)
        app.router.add_put("/api/core/config", self.put_config)
        app.router.add_post("/api/core/restart", self.restart)
        app.router.add_get("/api/users", self.list_users)
        app.router.add_get("/api/user/{username}", self.get_user)
        app.router.add_post("/api/user", self.create_user)
        app.router.add_put("/api/user/{username}", self.update_user)
        app.router.add_delete("/api/user/{username}", self.delete_user)
        return app


async def _start(fake: FakeMarzban) -> tuple[TestServer, str]:
    server = TestServer(fake.app())
    await server.start_server()
    base = str(server.make_url("")).rstrip("/")
    return server, base


def _backend(base: str, tmp_path, **kwargs) -> MarzbanBackend:
    return MarzbanBackend(
        base_url=base,
        username="admin",
        password="secret",
        remark_prefix="[VLS-MGR]",
        restart_delay=0,
        data_dir=tmp_path,
        **kwargs,
    )


async def test_full_publish_cycle(tmp_path):
    fake = FakeMarzban()
    server, base = await _start(fake)
    backend = _backend(base, tmp_path)
    cfg = make_config(
        address="up.example",
        port=443,
        remark="Up",
        security=SecurityType.REALITY,
        sni="www.bing.com",
        public_key="PUB",
        short_id="ab",
    )

    try:
        await backend.initialize()
        assert fake.token_requests == 1
        pushed = await backend.publish(alive_map(cfg), {})
    finally:
        await backend.cleanup()
        await server.close()

    assert pushed == 1
    # our inbound was created on a free port (443 is taken by "existing")
    tags = {i["tag"]: i for i in fake.config["inbounds"]}
    assert INBOUND_TAG in tags
    assert tags[INBOUND_TAG]["port"] != 443
    assert tags[INBOUND_TAG]["settings"]["clients"] == []

    # upstream outbound + balancer routing that actually forwards traffic
    assert [o["tag"] for o in fake.config["outbounds"] if o["tag"].startswith(OUTBOUND_PREFIX)] == [
        f"{OUTBOUND_PREFIX}0"
    ]
    balancer = next(b for b in fake.config["routing"]["balancers"] if b["tag"] == BALANCER_TAG)
    assert balancer["selector"] == [OUTBOUND_PREFIX]
    assert balancer["strategy"] == {"type": "leastPing"}
    assert any(rule.get("balancerTag") == BALANCER_TAG for rule in fake.config["routing"]["rules"])
    assert fake.config["observatory"]["subjectSelector"] == [OUTBOUND_PREFIX]

    # exactly one restart for the config change
    assert fake.config_puts == 1
    assert fake.restarts == 1

    # user is a client of *our* inbound, not the upstream uuid
    assert len(fake.users) == 1
    user = next(iter(fake.users.values()))
    assert user["proxies"]["vless"]["id"] == client_uuid(cfg)
    assert user["proxies"]["vless"]["id"] != cfg.uuid
    assert user["note"].startswith("vless-mgr:")
    assert (tmp_path / "marzban_subs.txt").read_text().strip() == f"{base}/sub/{user['username']}"


async def test_second_cycle_is_idempotent(tmp_path):
    fake = FakeMarzban()
    server, base = await _start(fake)
    backend = _backend(base, tmp_path)
    cfg = make_config(address="up.example", port=443)

    try:
        await backend.initialize()
        await backend.publish(alive_map(cfg), {})
        puts_after_first = fake.config_puts
        restarts_after_first = fake.restarts
        users_after_first = dict(fake.users)

        pushed = await backend.publish(alive_map(cfg), {})
    finally:
        await backend.cleanup()
        await server.close()

    assert pushed == 1
    assert fake.config_puts == puts_after_first
    assert fake.restarts == restarts_after_first
    # same user updated, not duplicated
    assert fake.users.keys() == users_after_first.keys()


async def test_stale_users_are_pruned(tmp_path):
    fake = FakeMarzban()
    fake.users["old-server"] = {"username": "old-server", "note": "vless-mgr: 1.2.3.4:443"}
    fake.users["manual"] = {"username": "manual", "note": "created by hand"}
    server, base = await _start(fake)
    backend = _backend(base, tmp_path)

    try:
        await backend.initialize()
        await backend.publish(alive_map(make_config(address="up.example")), {})
    finally:
        await backend.cleanup()
        await server.close()

    assert "old-server" not in fake.users
    assert "manual" in fake.users
    assert fake.deletes == ["old-server"]


async def test_auth_failure_raises(tmp_path):
    fake = FakeMarzban()
    server, base = await _start(fake)
    backend = MarzbanBackend(base_url=base, username="admin", password="wrong", data_dir=tmp_path)

    try:
        with pytest.raises(RuntimeError, match="auth failed"):
            await backend.initialize()
    finally:
        await backend.cleanup()
        await server.close()


async def test_config_put_failure_aborts_publish(tmp_path):
    fake = FakeMarzban()
    server, base = await _start(fake)
    backend = _backend(base, tmp_path)

    async def fail_put(method, path, *, params=None, json_body=None):
        if method == "PUT" and path == "/api/core/config":
            return 500, {"detail": "boom"}
        return await real_req(method, path, params=params, json_body=json_body)

    real_req = backend._req
    backend._req = fail_put  # type: ignore[method-assign]

    try:
        await backend.initialize()
        assert await backend.publish(alive_map(make_config(address="up.example")), {}) == 0
    finally:
        await backend.cleanup()
        await server.close()


async def test_req_retries_once_on_401(tmp_path):
    fake = FakeMarzban()
    server, base = await _start(fake)
    backend = _backend(base, tmp_path)

    try:
        await backend.initialize()
        backend._token = "expired"  # force a 401 then a re-auth
        status, data = await backend._req("GET", "/api/core/config")
    finally:
        await backend.cleanup()
        await server.close()

    assert status == 200
    assert fake.token_requests == 2
    assert "inbounds" in data
