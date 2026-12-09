from __future__ import annotations

import json

import pytest

from local_vless_mgr.backends.marzban import (
    BALANCER_TAG,
    INBOUND_TAG,
    OUTBOUND_PREFIX,
    MarzbanBackend,
    build_balancer_outbounds,
    build_observatory,
    build_routing,
    client_uuid,
    parse_port_range,
    pick_inbound_port,
    username_for,
)
from local_vless_mgr.models import ProbeResult
from tests.conftest import alive_map, make_config

# ── usernames / identity ──────────────────────────────────

@pytest.mark.parametrize(
    "address",
    [
        "a.example",
        "a-very-long-subdomain-name-that-goes-on.example",
        "another-very-long-subdomain-name-that-goes.example",
        "127.0.0.1",
    ],
)
def test_username_matches_marzban_rules(address: str):
    cfg = make_config(address=address, port=443)
    name = username_for("[VLS-MGR]", cfg)
    assert 3 <= len(name) <= 32
    assert name == name.lower()
    assert all(ch.isalnum() or ch == "_" for ch in name)


def test_username_does_not_collide_after_truncation():
    a = make_config(address="shared-prefix-that-is-long.example", port=443)
    b = make_config(address="shared-prefix-that-is-long.other", port=443)
    assert username_for("vls", a) != username_for("vls", b)


def test_username_is_stable():
    cfg = make_config(address="a.example", port=443)
    assert username_for("vls", cfg) == username_for("vls", cfg)


def test_client_uuid_is_deterministic_and_unique():
    a = make_config(address="a.example")
    b = make_config(address="b.example")
    assert client_uuid(a) == client_uuid(a)
    assert client_uuid(a) != client_uuid(b)


# ── core config building ──────────────────────────────────

def test_balancer_outbounds_have_prefix_and_latency_order():
    fast = make_config(address="fast.example")
    slow = make_config(address="slow.example")
    alive = {
        fast.key: (fast, ProbeResult(True, 5.0)),
        slow.key: (slow, ProbeResult(True, 500.0)),
    }
    outbounds = build_balancer_outbounds(alive)
    assert [o["tag"] for o in outbounds] == [f"{OUTBOUND_PREFIX}0", f"{OUTBOUND_PREFIX}1"]
    assert outbounds[0]["settings"]["vnext"][0]["address"] == "fast.example"
    # schema-only keys
    for out in outbounds:
        assert set(out) <= {"tag", "protocol", "settings", "streamSettings", "mux"}


def test_routing_replaces_our_rules_and_keeps_foreign_ones():
    existing = {
        "domainStrategy": "IPIfNonMatch",
        "rules": [
            {"type": "field", "domain": ["geosite:private"], "outboundTag": "blocked"},
            {"type": "field", "balancerTag": BALANCER_TAG, "inboundTag": [INBOUND_TAG]},
        ],
        "balancers": [
            {"tag": "other", "selector": ["x"]},
            {"tag": BALANCER_TAG, "selector": ["old"]},
        ],
    }
    routing = build_routing(existing)
    assert routing["domainStrategy"] == "IPIfNonMatch"
    assert [r.get("outboundTag") for r in routing["rules"]] == ["blocked", None]
    assert [b["tag"] for b in routing["balancers"]] == ["other", BALANCER_TAG]
    assert routing["balancers"][-1]["selector"] == [OUTBOUND_PREFIX]
    assert routing["balancers"][-1]["strategy"] == {"type": "leastPing"}


def test_routing_is_idempotent():
    once = build_routing(None)
    twice = build_routing(once)
    assert once == twice


def test_observatory_merges_prefix():
    obs = build_observatory({"subjectSelector": ["DIRECT"]})
    assert obs["subjectSelector"] == ["DIRECT", OUTBOUND_PREFIX]
    assert obs["probeInterval"] == "60s"


def test_parse_port_range():
    assert parse_port_range("20000-20100") == (20000, 20100)
    assert parse_port_range("bad") == (20000, 20100)
    assert parse_port_range("10-5") == (20000, 20100)


def test_pick_inbound_port():
    assert pick_inbound_port(set(), 0, "20000-20002") == 20000
    assert pick_inbound_port({20000}, 0, "20000-20002") == 20001
    assert pick_inbound_port({443}, 8443, "20000-20100") == 8443
    with pytest.raises(ValueError, match="already in use"):
        pick_inbound_port({8443}, 8443, "20000-20100")
    with pytest.raises(ValueError, match="no free inbound port"):
        pick_inbound_port({20000, 20001}, 0, "20000-20001")


# ── publish flow ──────────────────────────────────────────

async def test_upsert_uses_put_for_existing_user(tmp_path):
    backend = MarzbanBackend("http://marzban:8000", "u", "p", data_dir=tmp_path)
    calls: list[tuple[str, str]] = []

    async def fake_req(method, path, *, params=None, json_body=None):
        calls.append((method, path))
        return (200, {"subscription_url": "/sub/abc"} if method != "GET" else {"username": "x"})

    backend._req = fake_req  # type: ignore[method-assign]
    ok, sub = await backend._upsert_user("name", make_config(address="a.example"))
    assert ok is True
    assert sub == "/sub/abc"
    assert [m for m, _ in calls] == ["GET", "PUT"]
    assert calls[1][1] == "/api/user/name"


async def test_upsert_creates_missing_user(tmp_path):
    backend = MarzbanBackend("http://marzban:8000", "u", "p", data_dir=tmp_path)
    calls: list[tuple[str, str]] = []

    async def fake_req(method, path, *, params=None, json_body=None):
        calls.append((method, path))
        return (404, None) if method == "GET" else (201, {"subscription_url": ""})

    backend._req = fake_req  # type: ignore[method-assign]
    ok, _sub = await backend._upsert_user("name", make_config(address="a.example"))
    assert ok is True
    assert [m for m, _ in calls] == ["GET", "POST"]


async def test_prune_removes_only_our_stale_users(tmp_path):
    backend = MarzbanBackend("http://marzban:8000", "u", "p", data_dir=tmp_path)
    deleted: list[str] = []

    async def fake_req(method, path, *, params=None, json_body=None):
        if method == "GET":
            return 200, {
                "total": 3,
                "users": [
                    {"username": "keep", "note": "vless-mgr: 1.2.3.4:443"},
                    {"username": "stale", "note": "vless-mgr: 5.6.7.8:443"},
                    {"username": "foreign", "note": "manual"},
                ],
            }
        if method == "DELETE":
            deleted.append(path.rsplit("/", 1)[-1])
            return 204, None
        return 0, None

    backend._req = fake_req  # type: ignore[method-assign]
    removed = await backend._prune_users({"keep"})
    assert removed == 1
    assert deleted == ["stale"]


async def test_publish_writes_files_and_uses_public_url(tmp_path):
    backend = MarzbanBackend("http://marzban:8000", "u", "p", data_dir=tmp_path)

    async def fake_sync_core(alive):
        return {"tag": INBOUND_TAG, "port": 20000}

    async def fake_upsert(username, cfg):
        return True, "/sub/xyz"

    async def fake_prune(keep):
        assert keep, "keep-set must not be empty"
        return 0

    backend._sync_core = fake_sync_core  # type: ignore[method-assign]
    backend._upsert_user = fake_upsert  # type: ignore[method-assign]
    backend._prune_users = fake_prune  # type: ignore[method-assign]

    cfg = make_config(address="a.example", port=443, remark="A")
    pushed = await backend.publish(alive_map(cfg), {})
    assert pushed == 1

    subs = (tmp_path / "marzban_subs.txt").read_text().splitlines()
    assert subs == ["http://marzban:8000/sub/xyz"]
    upstreams = (tmp_path / "marzban_configs.txt").read_text().splitlines()
    assert upstreams
    assert upstreams[0].startswith("vless://")


async def test_publish_aborts_without_core(tmp_path):
    backend = MarzbanBackend("http://marzban:8000", "u", "p", data_dir=tmp_path)

    async def fake_sync_core(alive):
        return None

    backend._sync_core = fake_sync_core  # type: ignore[method-assign]
    assert await backend.publish(alive_map(make_config()), {}) == 0
    assert not (tmp_path / "marzban_subs.txt").exists()


async def test_publish_with_empty_alive_short_circuits(tmp_path):
    backend = MarzbanBackend("http://marzban:8000", "u", "p", data_dir=tmp_path)
    assert await backend.publish({}, {}) == 0


def test_core_diff_detects_changes():
    from local_vless_mgr.backends.marzban import _same_core

    base = {"inbounds": [{"tag": "a"}], "outbounds": [], "routing": {}, "observatory": {}}
    same = json.loads(json.dumps(base))
    changed = json.loads(json.dumps(base))
    changed["outbounds"] = [{"tag": f"{OUTBOUND_PREFIX}0"}]
    assert _same_core(base, same) is True
    assert _same_core(base, changed) is False
