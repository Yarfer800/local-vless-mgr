from __future__ import annotations

import json

from local_vless_mgr.models import ProbeResult, StreamNetwork
from local_vless_mgr.parser import parse_vless
from local_vless_mgr.subscription import (
    BEST_TAG,
    build_singbox_config,
    render_text,
    write_subscriptions,
)
from tests.conftest import alive_map

REALITY = (
    "vless://22222222-2222-2222-2222-222222222222@r.example:8443"
    "?type=tcp&security=reality&sni=www.bing.com&fp=firefox&pbk=PUBKEY&sid=abcd"
    "&flow=xtls-rprx-vision#Reality"
)
WS_TLS = (
    "vless://11111111-1111-1111-1111-111111111111@w.example:443"
    "?type=ws&security=tls&sni=w.example&fp=chrome&path=%2Fws&host=w.example#WS"
)
KCP = (
    "vless://33333333-3333-3333-3333-333333333333@k.example:443"
    "?type=kcp&security=tls&seed=abc"
)


def _cfg(uri: str):
    cfg = parse_vless(uri)
    assert cfg is not None
    return cfg


def test_reality_gets_tls_block():
    cfg = _cfg(REALITY)
    out = cfg.to_singbox_outbound("V01")
    assert out["tls"]["enabled"] is True
    assert out["tls"]["server_name"] == "www.bing.com"
    assert out["tls"]["utls"] == {"enabled": True, "fingerprint": "firefox"}
    assert out["tls"]["reality"] == {
        "enabled": True,
        "public_key": "PUBKEY",
        "short_id": "abcd",
    }
    assert out["flow"] == "xtls-rprx-vision"


def test_reality_without_public_key_is_unsupported():
    cfg = _cfg(
        "vless://44444444-4444-4444-4444-444444444444@r.example:443"
        "?security=reality&sni=a.com"
    )
    assert not cfg.stream.singbox_supported
    assert build_singbox_config(alive_map(cfg)) is None


def test_tls_block_marks_insecure_and_utls():
    cfg = _cfg(WS_TLS)
    out = cfg.to_singbox_outbound("V01", insecure=True)
    assert out["tls"]["insecure"] is True
    assert out["tls"]["utls"]["fingerprint"] == "chrome"
    assert out["transport"] == {
        "type": "ws",
        "path": "/ws",
        "headers": {"Host": "w.example"},
    }


def test_kcp_is_skipped():
    cfg = _cfg(KCP)
    assert cfg.stream.network is StreamNetwork.KCP
    assert cfg.stream.singbox_supported is False
    assert build_singbox_config(alive_map(cfg)) is None


def test_singbox_config_structure():
    config = build_singbox_config(alive_map(_cfg(REALITY), _cfg(WS_TLS)), inbound_port=2099)
    assert config is not None
    proxies = [o for o in config["outbounds"] if o["type"] == "vless"]
    balancer = next(o for o in config["outbounds"] if o["type"] == "urltest")
    assert len(proxies) == 2
    assert balancer["tag"] == BEST_TAG
    assert balancer["outbounds"] == [o["tag"] for o in proxies]
    assert config["route"]["final"] == BEST_TAG
    assert config["inbounds"][0]["listen_port"] == 2099
    # every outbound tag referenced by the route must exist
    tags = {o["tag"] for o in config["outbounds"]}
    assert config["route"]["final"] in tags
    assert all(t in tags for t in balancer["outbounds"])
    json.dumps(config)  # must be serialisable


def test_text_subscription_marks_best_and_fastest_first():
    cfg1 = _cfg(REALITY)
    cfg2 = _cfg(WS_TLS)
    alive = {
        cfg1.key: (cfg1, ProbeResult(True, 120.0)),
        cfg2.key: (cfg2, ProbeResult(True, 40.0)),
    }
    configs_text, best_text = render_text(alive, best_count=1)
    first = configs_text.splitlines()[0]
    best = best_text.splitlines()[0]
    first_remark = _cfg(first).remark or ""
    assert "🏆BEST" in first_remark
    assert "40ms" in first_remark
    assert "%20" in first  # percent-encoded remark with spaces/emoji
    assert best.startswith("vless://")
    assert len(best_text.splitlines()) == 1


async def test_write_subscriptions_writes_all_files(tmp_path):
    alive = alive_map(_cfg(REALITY), _cfg(WS_TLS))
    written = await write_subscriptions(alive, tmp_path, best_count=5, inbound_port=2080)
    assert set(written) == {"configs", "best", "sub"}
    assert (tmp_path / "configs.txt").read_text().count("vless://") == 2
    payload = json.loads((tmp_path / "sub.json").read_text())
    assert payload["outbounds"][-2]["tag"] == BEST_TAG
    # no leftovers from atomic writes
    assert not list(tmp_path.glob(".*.tmp"))


async def test_write_subscriptions_without_compatible(tmp_path):
    alive = alive_map(_cfg(KCP))
    written = await write_subscriptions(alive, tmp_path)
    assert "sub" not in written
    assert (tmp_path / "configs.txt").exists()
