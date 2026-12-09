from __future__ import annotations

import urllib.parse

import pytest

from local_vless_mgr.models import SecurityType, StreamNetwork
from local_vless_mgr.parser import dedupe, parse_line, parse_lines, parse_vless

WS_TLS = (
    "vless://11111111-1111-1111-1111-111111111111@1.2.3.4:443"
    "?type=ws&security=tls&sni=a.com&fp=chrome&path=%2Fws&host=a.com"
    "&flow=xtls-rprx-vision#My%20Server"
)
REALITY = (
    "vless://22222222-2222-2222-2222-222222222222@r.example:8443"
    "?type=tcp&security=reality&sni=www.bing.com&fp=firefox"
    "&pbk=PUBKEY&sid=abcd&flow=xtls-rprx-vision"
)


def test_parse_ws_tls_fields():
    cfg = parse_vless(WS_TLS)
    assert cfg is not None
    assert cfg.uuid == "11111111-1111-1111-1111-111111111111"
    assert (cfg.address, cfg.port) == ("1.2.3.4", 443)
    assert cfg.stream.network is StreamNetwork.WS
    assert cfg.stream.security is SecurityType.TLS
    assert cfg.stream.sni == "a.com"
    assert cfg.stream.fingerprint == "chrome"
    assert cfg.stream.path == "/ws"
    assert cfg.stream.host == "a.com"
    assert cfg.stream.flow == "xtls-rprx-vision"
    assert cfg.remark == "My Server"


def test_parse_reality_fields():
    cfg = parse_vless(REALITY)
    assert cfg is not None
    assert cfg.stream.security is SecurityType.REALITY
    assert cfg.stream.public_key == "PUBKEY"
    assert cfg.stream.short_id == "abcd"


def test_uri_roundtrip_is_stable():
    cfg = parse_vless(WS_TLS)
    assert cfg is not None
    uri = cfg.to_uri()
    assert parse_vless(uri) == cfg
    assert parse_vless(uri).to_uri() == uri


def test_uri_roundtrip_reality():
    cfg = parse_vless(REALITY)
    assert cfg is not None
    again = parse_vless(cfg.to_uri())
    assert again == cfg


def test_remark_is_percent_encoded():
    cfg = parse_vless(WS_TLS)
    assert cfg is not None
    uri = cfg.to_uri(remark="🇩🇪 Germany ⚡12ms 🏆BEST")
    assert " " not in uri.split("#", 1)[1]
    assert parse_vless(uri).remark == "🇩🇪 Germany ⚡12ms 🏆BEST"


def test_path_with_delimiters_survives_roundtrip():
    cfg = parse_vless(
        "vless://aaaaaaaa-1111-2222-3333-444444444444@h.example:443"
        "?type=ws&security=tls&path=%2Fa%26b%3Dc%23d&host=h.example"
    )
    assert cfg is not None
    assert cfg.stream.path == "/a&b=c#d"
    assert parse_vless(cfg.to_uri()) == cfg


def test_ipv6_literal_is_unwrapped():
    cfg = parse_vless("vless://33333333-3333-3333-3333-333333333333@[2001:db8::1]:443?security=tls")
    assert cfg is not None
    assert cfg.address == "2001:db8::1"
    assert cfg.port == 443
    # brackets are re-added when rendering
    assert "[2001:db8::1]:443" in cfg.to_uri()
    assert parse_vless(cfg.to_uri()) == cfg


@pytest.mark.parametrize(
    "uri",
    [
        "",
        "vmess://whatever",
        "vless://@host:443",
        "vless://short@host:not-a-port",
        "vless://44444444-4444-4444-4444-444444444444@host:0",
        "vless://44444444-4444-4444-4444-444444444444@host:70000",
    ],
)
def test_invalid_uris_rejected(uri: str):
    assert parse_vless(uri) is None


def test_parse_line_extracts_uri_from_noise():
    cfg = parse_line("  # comment vless://a@ hmm")
    assert cfg is None
    cfg = parse_line("server: " + WS_TLS + " trailing")
    assert cfg is not None


def test_parse_lines_dedupes():
    configs = parse_lines([WS_TLS, WS_TLS, REALITY])
    assert len(configs) == 2
    assert [c.uuid[:2] for c in configs] == ["11", "22"]


def test_dedupe_keeps_first():
    cfg = parse_vless(WS_TLS)
    other = parse_vless(WS_TLS)
    assert cfg is not None
    assert other is not None
    assert dedupe([cfg, other]) == [cfg]


def test_identity_ignores_remark_and_country():
    cfg = parse_vless(WS_TLS)
    assert cfg is not None
    key = cfg.key
    cfg.remark = "renamed"
    cfg.country = "Germany"
    cfg.country_code = "DE"
    assert cfg.key == key
    assert cfg.label.startswith("🇩🇪 Germany renamed")
    assert "Germany" not in urllib.parse.unquote(cfg.to_uri().split("#", 1)[1])
