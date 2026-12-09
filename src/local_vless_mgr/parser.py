from __future__ import annotations

import re
import urllib.parse

from .models import SecurityType, StreamNetwork, StreamSettings, VlessConfig

_URI_RE = re.compile(r"vless://\S+")
_UUID_RE = re.compile(r"^[0-9A-Za-z_.\-]{8,64}$")
_DEFAULT_PORT = 443


def parse_vless(uri: str) -> VlessConfig | None:
    """
    Parse a single vless:// URI into a VlessConfig.

    Format:
      vless://<uuid>@<host>:<port>?<query_params>#<remark>

    Supports type=tcp|ws|kcp|http|quic|grpc, security=none|tls|reality,
    sni, fp, pbk, sid, path, host, serviceName, mode, seed, headerType, flow.
    """
    if not uri:
        return None
    uri = uri.strip()
    if not uri.startswith("vless://"):
        return None

    try:
        parsed = urllib.parse.urlparse(uri)
    except ValueError:
        return None

    userinfo = parsed.netloc  # "uuid@host.com:443" (or "[v6]:443")
    if not userinfo or "@" not in userinfo:
        return None

    user_part, host_part = userinfo.rsplit("@", 1)
    uuid = user_part.split(":", 1)[0]
    if not _UUID_RE.match(uuid):
        return None

    address, port = _split_host_port(host_part)
    if not address or not (0 < port < 65536):
        return None

    qs = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

    def g(key: str, default: str | None = None) -> str | None:
        vals = qs.get(key)
        if vals and vals[0]:
            return vals[0]
        return default

    network_str = (g("type") or "tcp").lower()
    try:
        network = StreamNetwork(network_str)
    except ValueError:
        network = StreamNetwork.TCP

    security_str = (g("security") or "none").lower()
    try:
        security = SecurityType(security_str)
    except ValueError:
        security = SecurityType.NONE

    remark = urllib.parse.unquote(parsed.fragment) if parsed.fragment else None

    stream = StreamSettings(
        network=network,
        security=security,
        sni=g("sni"),
        fingerprint=g("fp"),
        public_key=g("pbk"),
        short_id=g("sid"),
        ws_path=g("path"),
        ws_host=g("host"),
        grpc_service_name=g("serviceName"),
        grpc_mode=g("mode"),
        kcp_seed=g("seed"),
        kcp_header_type=g("headerType"),
        flow=g("flow"),
        http_host=_parse_list(g("host")) if network is StreamNetwork.HTTP else None,
        http_path=_parse_list(g("path")) if network is StreamNetwork.HTTP else None,
    )

    return VlessConfig(
        uuid=uuid,
        address=address,
        port=port,
        stream=stream,
        remark=remark,
    )


def _split_host_port(host_part: str) -> tuple[str, int]:
    """Split ``host:port`` handling bracketed IPv6 literals."""
    if host_part.startswith("["):
        end = host_part.find("]")
        if end == -1:
            return "", 0
        address = host_part[1:end]
        rest = host_part[end + 1:]
        if rest.startswith(":") and rest[1:].isdigit():
            return address, int(rest[1:])
        return address, _DEFAULT_PORT
    if ":" in host_part:
        address, port_str = host_part.rsplit(":", 1)
        try:
            return address, int(port_str)
        except ValueError:
            return "", 0
    return host_part, _DEFAULT_PORT


def _parse_list(val: str | None) -> list[str] | None:
    """Some params can be comma-separated lists."""
    if val is None:
        return None
    parts = [v.strip() for v in val.split(",") if v.strip()]
    return parts or None


def parse_line(line: str) -> VlessConfig | None:
    """Parse a single line of text (may contain a vless:// uri)."""
    match = _URI_RE.search(line)
    if not match:
        return None
    return parse_vless(match.group())


def parse_lines(lines: list[str]) -> list[VlessConfig]:
    """Parse multiple lines, returning only valid unique configs."""
    return dedupe([cfg for cfg in (parse_line(line) for line in lines) if cfg is not None])


def dedupe(configs: list[VlessConfig]) -> list[VlessConfig]:
    """Drop duplicate configs, keeping the first occurrence."""
    seen: set[str] = set()
    out: list[VlessConfig] = []
    for cfg in configs:
        if cfg.key in seen:
            continue
        seen.add(cfg.key)
        out.append(cfg)
    return out
