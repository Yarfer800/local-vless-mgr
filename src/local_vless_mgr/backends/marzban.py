from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import uuid
from pathlib import Path
from typing import Any

import aiohttp

from ..models import VlessConfig
from ..utils import write_atomic_async
from . import AliveMap, Backend

log = logging.getLogger(__name__)

INBOUND_TAG = "vless-auto"
OUTBOUND_PREFIX = "vls-mgr-"
BALANCER_TAG = "vls-mgr"
OBSERVATORY_PROBE_URL = "https://www.gstatic.com/generate_204"
NOTE_PREFIX = "vless-mgr:"

MAX_USERNAME_LEN = 32


# ── Pure helpers (unit-testable, no I/O) ──────────────────

def username_for(prefix: str, cfg: VlessConfig) -> str:
    """Marzban-valid username (a-z, 0-9, _; 3..32 chars), collision-resistant."""
    raw = f"{prefix}_{cfg.address}_{cfg.port}"
    name = re.sub(r"[^a-z0-9_]+", "_", raw.lower())
    name = re.sub(r"_+", "_", name).strip("_")

    if len(name) > MAX_USERNAME_LEN:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:6]
        name = f"{name[: MAX_USERNAME_LEN - len(digest) - 1].rstrip('_')}_{digest}"

    if len(name) < 3:
        digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:6]
        name = f"vls_{digest}"

    return name


def client_uuid(cfg: VlessConfig) -> str:
    """Deterministic client id so re-runs update instead of churning users."""
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, cfg.key))


def build_balancer_outbounds(alive: AliveMap) -> list[dict]:
    """Xray outbounds pointing at the upstream servers, tagged with our prefix."""
    ordered = sorted(alive.values(), key=lambda item: item[1].latency_ms or 10**9)
    outbounds: list[dict] = []

    for idx, (cfg, _pr) in enumerate(ordered):
        user: dict = {"id": cfg.uuid, "encryption": "none"}
        if cfg.stream.flow:
            user["flow"] = cfg.stream.flow

        outbound: dict = {
            "tag": f"{OUTBOUND_PREFIX}{idx}",
            "protocol": "vless",
            "settings": {
                "vnext": [
                    {
                        "address": cfg.address,
                        "port": cfg.port,
                        "users": [user],
                    }
                ]
            },
            "streamSettings": cfg.stream.to_xray_stream()["stream_settings"],
        }
        if cfg.stream.network.value in ("ws", "grpc"):
            outbound["mux"] = {"enabled": True, "concurrency": 8}
        outbounds.append(outbound)

    return outbounds


def build_routing(existing: dict | None) -> dict:
    """Keep other routing rules, replace ours with balancer-based routing."""
    routing = dict(existing or {})
    routing.setdefault("domainStrategy", "AsIs")

    rules = [
        rule
        for rule in routing.get("rules") or []
        if not isinstance(rule, dict) or rule.get("balancerTag") != BALANCER_TAG
    ]
    rules.append(
        {
            "type": "field",
            "inboundTag": [INBOUND_TAG],
            "balancerTag": BALANCER_TAG,
        }
    )
    routing["rules"] = rules

    balancers = [
        bal
        for bal in routing.get("balancers") or []
        if not isinstance(bal, dict) or bal.get("tag") != BALANCER_TAG
    ]
    balancers.append(
        {
            "tag": BALANCER_TAG,
            "selector": [OUTBOUND_PREFIX],
            "strategy": {"type": "leastPing"},
        }
    )
    routing["balancers"] = balancers
    return routing


def build_observatory(existing: dict | None) -> dict:
    observatory = dict(existing or {})
    selectors = [
        str(item)
        for item in observatory.get("subjectSelector") or []
        if str(item) != OUTBOUND_PREFIX
    ]
    selectors.append(OUTBOUND_PREFIX)
    observatory.update(
        {
            "subjectSelector": selectors,
            "probeUrl": OBSERVATORY_PROBE_URL,
            "probeInterval": "60s",
            "enableConcurrency": True,
        }
    )
    return observatory


def parse_port_range(port_range: str) -> tuple[int, int]:
    match = re.fullmatch(r"\s*(\d{1,5})\s*-\s*(\d{1,5})\s*", port_range or "")
    if not match:
        return 20000, 20100
    start, end = int(match.group(1)), int(match.group(2))
    if not (0 < start <= end < 65536):
        return 20000, 20100
    return start, end


def pick_inbound_port(used: set[int], preferred: int, port_range: str) -> int:
    if preferred > 0:
        if preferred in used:
            raise ValueError(f"configured MARZBAN_INBOUND_PORT={preferred} is already in use")
        return preferred

    start, end = parse_port_range(port_range)
    for port in range(start, end + 1):
        if port not in used:
            return port
    raise ValueError(f"no free inbound port in {start}-{end}")


def _used_ports(inbounds: list[dict]) -> set[int]:
    used: set[int] = set()
    for inbound in inbounds:
        port = inbound.get("port")
        try:
            used.add(int(port))
        except (TypeError, ValueError):
            continue
    return used


# ── Backend ───────────────────────────────────────────────

class MarzbanBackend(Backend):
    """
    Publish via Marzban.

    Alive upstream servers become Xray **outbounds** behind a leastPing
    balancer; the created inbound routes through that balancer. Marzban users
    are clients of our inbound, so they actually get proxied traffic
    (previously the client uuid was the remote server's uuid and nothing
    forwarded to the remote host).
    """

    def __init__(
        self,
        base_url: str,
        username: str,
        password: str,
        *,
        remark_prefix: str = "vls",
        timeout: float = 20.0,
        inbound_port: int = 0,
        inbound_port_range: str = "20000-20100",
        restart_delay: float = 3.0,
        data_dir: str | Path = "data",
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._username = username
        self._password = password
        self._prefix = remark_prefix
        self._timeout = timeout
        self._inbound_port = inbound_port
        self._port_range = inbound_port_range
        self._restart_delay = restart_delay
        self._data_dir = Path(data_dir)
        self._session: aiohttp.ClientSession | None = None
        self._token: str | None = None

    # -- lifecycle -----------------------------------------------------

    async def initialize(self) -> None:
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self._timeout)
        )
        await self._auth()

    async def cleanup(self) -> None:
        if self._session is not None:
            await self._session.close()
            self._session = None

    # -- HTTP ----------------------------------------------------------

    async def _auth(self) -> None:
        if self._session is None:
            raise RuntimeError("Marzban session is not initialized")

        async with self._session.post(
            f"{self._base_url}/api/admin/token",
            data={"username": self._username, "password": self._password},
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        ) as resp:
            if resp.status != 200:
                body = await _safe_json(resp)
                raise RuntimeError(
                    f"Marzban auth failed (HTTP {resp.status}): {body}"
                )
            data = await _safe_json(resp)

        token = data.get("access_token") if isinstance(data, dict) else None
        if not token:
            raise RuntimeError("Marzban auth failed: no access_token in response")
        self._token = str(token)
        log.info("Authenticated with Marzban")

    async def _req(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: Any = None,
    ) -> tuple[int, Any]:
        """Authenticated request with one re-auth attempt on 401."""
        if self._session is None:
            raise RuntimeError("Marzban session is not initialized")

        url = f"{self._base_url}{path}"
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self._token}"}
            try:
                async with self._session.request(
                    method, url, params=params, json=json_body, headers=headers
                ) as resp:
                    if resp.status == 401 and attempt == 0:
                        await self._auth()
                        continue
                    data = await _safe_json(resp)
                    if resp.status >= 400:
                        detail = data.get("detail", data) if isinstance(data, dict) else data
                        log.warning("Marzban %s %s -> %s: %s", method, path, resp.status, detail)
                    return resp.status, data
            except (TimeoutError, aiohttp.ClientError) as exc:
                log.warning("Marzban %s %s failed: %s", method, path, exc)
                return 0, None
        return 401, None

    # -- core config ---------------------------------------------------

    async def _sync_core(self, alive: AliveMap) -> dict | None:
        """Install upstream outbounds + balancer + inbound. Returns inbound info."""
        status, config = await self._req("GET", "/api/core/config")
        if status != 200 or not isinstance(config, dict):
            log.error("Cannot read Xray config from Marzban (HTTP %s)", status)
            return None

        inbounds = [i for i in config.get("inbounds") or [] if isinstance(i, dict)]
        inbound = next((i for i in inbounds if i.get("tag") == INBOUND_TAG), None)
        used = _used_ports(inbounds)

        if inbound is None:
            try:
                port = pick_inbound_port(used, self._inbound_port, self._port_range)
            except ValueError as exc:
                log.error("Cannot allocate inbound port: %s", exc)
                return None
            inbound = {
                "tag": INBOUND_TAG,
                "listen": "0.0.0.0",
                "port": port,
                "protocol": "vless",
                "settings": {"clients": [], "decryption": "none"},
                "streamSettings": {"network": "tcp", "security": "none"},
                "sniffing": {"enabled": True, "destOverride": ["http", "tls", "quic"]},
            }
            inbounds.append(inbound)
            log.info("Adding VLESS inbound '%s' on port %d", INBOUND_TAG, port)
        else:
            log.debug("Reusing VLESS inbound '%s' on port %s", INBOUND_TAG, inbound.get("port"))

        outbounds = build_balancer_outbounds(alive)
        outbounds += [
            o
            for o in config.get("outbounds") or []
            if isinstance(o, dict) and not str(o.get("tag", "")).startswith(OUTBOUND_PREFIX)
        ]
        routing = build_routing(config.get("routing"))
        observatory = build_observatory(config.get("observatory"))

        new_config = dict(config)
        new_config["inbounds"] = inbounds
        new_config["outbounds"] = outbounds
        new_config["routing"] = routing
        new_config["observatory"] = observatory

        if _same_core(config, new_config):
            log.info("Xray config already up to date (%d upstream(s))", len(alive))
            return inbound

        status, _ = await self._req("PUT", "/api/core/config", json_body=new_config)
        if status not in (200, 201, 204):
            log.error("Failed to update Xray config (HTTP %s)", status)
            return None

        log.info("Restarting Xray core (%d upstream(s))...", len(alive))
        await self._req("POST", "/api/core/restart")
        await asyncio.sleep(self._restart_delay)
        return inbound

    # -- users ---------------------------------------------------------

    async def _upsert_user(self, username: str, cfg: VlessConfig) -> tuple[bool, str]:
        body = {
            "proxies": {"vless": {"id": client_uuid(cfg), "flow": cfg.stream.flow or ""}},
            "data_limit": 0,
            "expire": 0,
            "data_limit_reset_strategy": "no_reset",
            "status": "active",
            "note": f"{NOTE_PREFIX} {cfg.address}:{cfg.port}",
        }

        status, _ = await self._req("GET", f"/api/user/{username}")
        if status == 200:
            status, data = await self._req("PUT", f"/api/user/{username}", json_body=body)
        else:
            status, data = await self._req(
                "POST", "/api/user", json_body={"username": username, **body}
            )

        if status in (200, 201):
            sub_url = data.get("subscription_url", "") if isinstance(data, dict) else ""
            return True, str(sub_url or "")

        if status == 409:
            log.warning("User '%s' already exists with different settings", username)
        return False, ""

    async def _prune_users(self, keep: set[str]) -> int:
        """Delete users created by us that are no longer alive."""
        removed = 0
        offset = 0
        limit = 500

        while True:
            status, data = await self._req(
                "GET", "/api/users", params={"offset": offset, "limit": limit}
            )
            if status != 200 or not isinstance(data, dict):
                break
            users = data.get("users") or []
            for user in users:
                if not isinstance(user, dict):
                    continue
                name = str(user.get("username") or "")
                note = str(user.get("note") or "")
                if name and name not in keep and note.startswith(NOTE_PREFIX):
                    status, _ = await self._req("DELETE", f"/api/user/{name}")
                    if status in (200, 204):
                        removed += 1
            offset += limit
            total = data.get("total")
            if not users or not isinstance(total, int) or offset >= total:
                break

        if removed:
            log.info("Pruned %d stale Marzban user(s)", removed)
        return removed

    # -- publish -------------------------------------------------------

    async def publish(self, alive: AliveMap, state: dict) -> int:
        if not alive:
            return 0

        inbound = await self._sync_core(alive)
        if inbound is None:
            log.error("Cannot prepare Marzban core config — aborting publish")
            return 0

        pushed = 0
        subs: list[str] = []
        upstreams: list[str] = []
        usernames: set[str] = set()

        for cfg, _pr in sorted(alive.values(), key=lambda item: item[1].latency_ms or 10**9):
            username = username_for(self._prefix, cfg)
            usernames.add(username)
            ok, sub_url = await self._upsert_user(username, cfg)
            if not ok:
                continue
            pushed += 1
            upstreams.append(cfg.to_uri())
            if sub_url:
                subs.append(_absolute_url(self._base_url, sub_url))

        await self._prune_users(usernames)

        if not pushed:
            log.error("Marzban published nothing — keeping the previous files")
            return 0

        await write_atomic_async(
            self._data_dir / "marzban_configs.txt",
            "\n".join(upstreams) + ("\n" if upstreams else ""),
        )
        await write_atomic_async(
            self._data_dir / "marzban_subs.txt",
            "\n".join(subs) + ("\n" if subs else ""),
        )
        return pushed


async def _safe_json(resp: aiohttp.ClientResponse) -> Any:
    """Parse a JSON body without exploding on HTML/empty error pages."""
    try:
        return await resp.json(content_type=None)
    except (ValueError, aiohttp.ContentTypeError):
        return None


def _same_core(old: dict, new: dict) -> bool:
    keys = ("inbounds", "outbounds", "routing", "observatory")
    try:
        return all(
            json.dumps(old.get(k), sort_keys=True) == json.dumps(new.get(k), sort_keys=True)
            for k in keys
        )
    except TypeError:
        return False


def _absolute_url(base: str, sub_url: str) -> str:
    if sub_url.startswith(("http://", "https://")):
        return sub_url
    return f"{base.rstrip('/')}/{sub_url.lstrip('/')}"
