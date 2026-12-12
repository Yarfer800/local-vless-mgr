from __future__ import annotations

import urllib.parse
from dataclasses import dataclass, field
from enum import StrEnum

COUNTRY_FLAGS: dict[str, str] = {
    "RU": "🇷🇺", "US": "🇺🇸", "DE": "🇩🇪", "FR": "🇫🇷", "GB": "🇬🇧",
    "NL": "🇳🇱", "CA": "🇨🇦", "JP": "🇯🇵", "SG": "🇸🇬", "AU": "🇦🇺",
    "HK": "🇭🇰", "TW": "🇹🇼", "KR": "🇰🇷", "IN": "🇮🇳", "BR": "🇧🇷",
    "SE": "🇸🇪", "NO": "🇳🇴", "DK": "🇩🇰", "FI": "🇫🇮", "IT": "🇮🇹",
    "ES": "🇪🇸", "PL": "🇵🇱", "UA": "🇺🇦", "CZ": "🇨🇿", "SK": "🇸🇰",
    "AT": "🇦🇹", "CH": "🇨🇭", "BE": "🇧🇪", "IE": "🇮🇪", "PT": "🇵🇹",
    "GR": "🇬🇷", "HU": "🇭🇺", "RO": "🇷🇴", "BG": "🇧🇬", "TR": "🇹🇷",
    "IL": "🇮🇱", "AE": "🇦🇪", "SA": "🇸🇦", "ZA": "🇿🇦", "AR": "🇦🇷",
    "MX": "🇲🇽", "ID": "🇮🇩", "MY": "🇲🇾", "PH": "🇵🇭", "TH": "🇹🇭",
    "VN": "🇻🇳", "CN": "🇨🇳", "EE": "🇪🇪", "LV": "🇱🇻", "LT": "🇱🇹",
    "IR": "🇮🇷", "KZ": "🇰🇿", "MD": "🇲🇩", "AM": "🇦🇲", "GE": "🇬🇪",
}


class StreamNetwork(StrEnum):
    TCP = "tcp"
    WS = "ws"
    KCP = "kcp"
    HTTP = "http"
    QUIC = "quic"
    GRPC = "grpc"


class SecurityType(StrEnum):
    NONE = "none"
    TLS = "tls"
    REALITY = "reality"


#: Networks that sing-box still supports. KCP/QUIC transports were removed
#: from current sing-box releases, so such servers are skipped in that feed.
SINGBOX_NETWORKS = frozenset(
    {StreamNetwork.TCP, StreamNetwork.WS, StreamNetwork.HTTP, StreamNetwork.GRPC}
)


@dataclass(slots=True)
class StreamSettings:
    network: StreamNetwork = StreamNetwork.TCP
    security: SecurityType = SecurityType.NONE
    # TLS / Reality
    sni: str | None = None
    fingerprint: str | None = None
    public_key: str | None = None
    short_id: str | None = None
    # WS / HTTP up to xray naming
    ws_path: str | None = None
    ws_host: str | None = None
    # gRPC
    grpc_service_name: str | None = None
    grpc_mode: str | None = None
    # KCP
    kcp_seed: str | None = None
    kcp_header_type: str | None = None
    # HTTP
    http_host: list[str] | None = None
    http_path: list[str] | None = None
    # Sockopt
    flow: str | None = None

    @property
    def path(self) -> str | None:
        return self.ws_path or (self.http_path[0] if self.http_path else None)

    @property
    def host(self) -> str | None:
        return self.ws_host or (self.http_host[0] if self.http_host else None)

    def to_xray_stream(self) -> dict:
        """Convert to an Xray streamSettings JSON block."""
        obj: dict = {
            "network": self.network.value,
            "security": self.security.value,
        }

        if self.security is SecurityType.TLS:
            tls: dict = {}
            if self.sni:
                tls["serverName"] = self.sni
            if self.fingerprint:
                tls["fingerprint"] = self.fingerprint
            if tls:
                obj["tlsSettings"] = tls

        if self.security is SecurityType.REALITY:
            reality: dict = {}
            if self.sni:
                reality["serverName"] = self.sni
            if self.fingerprint:
                reality["fingerprint"] = self.fingerprint
            if self.public_key:
                reality["publicKey"] = self.public_key
            if self.short_id:
                reality["shortId"] = self.short_id
            obj["realitySettings"] = reality

        if self.network is StreamNetwork.WS:
            ws: dict = {}
            if self.ws_path:
                ws["path"] = self.ws_path
            if self.ws_host:
                ws["headers"] = {"Host": self.ws_host}
            if ws:
                obj["wsSettings"] = ws

        if self.network is StreamNetwork.GRPC:
            grpc: dict = {}
            if self.grpc_service_name:
                grpc["serviceName"] = self.grpc_service_name
            if self.grpc_mode:
                grpc["mode"] = self.grpc_mode
            if grpc:
                obj["grpcSettings"] = grpc

        if self.network is StreamNetwork.KCP:
            kcp: dict = {}
            if self.kcp_seed:
                kcp["seed"] = self.kcp_seed
            if self.kcp_header_type:
                kcp["header"] = {"type": self.kcp_header_type}
            if kcp:
                obj["kcpSettings"] = kcp

        if self.network is StreamNetwork.HTTP:
            http: dict = {}
            if self.http_host:
                http["host"] = self.http_host
            if self.http_path:
                http["path"] = self.http_path
            if http:
                obj["httpSettings"] = http

        return {"stream_settings": obj}

    def to_singbox_tls(
        self,
        *,
        insecure: bool = True,
        fallback_fingerprint: str = "chrome",
    ) -> dict | None:
        """Build the sing-box ``tls`` block (TLS + Reality)."""
        if self.security is SecurityType.NONE:
            return None

        tls: dict = {"enabled": True}
        if self.sni:
            tls["server_name"] = self.sni

        if self.security is SecurityType.TLS:
            tls["insecure"] = insecure
            if self.fingerprint:
                tls["utls"] = {"enabled": True, "fingerprint": self.fingerprint}
            return tls

        # Reality always needs uTLS and the public key; without the key the
        # outbound is unusable, so report it as unsupported instead of emitting
        # a config that silently fails at connect time.
        tls["utls"] = {
            "enabled": True,
            "fingerprint": self.fingerprint or fallback_fingerprint,
        }
        tls["reality"] = {
            "enabled": True,
            "public_key": self.public_key or "",
            "short_id": self.short_id or "",
        }
        return tls

    def singbox_transport(self) -> dict | None:
        if self.network is StreamNetwork.TCP:
            return None
        if self.network is StreamNetwork.WS:
            ws: dict = {}
            if self.ws_path:
                ws["path"] = self.ws_path
            if self.ws_host:
                ws["headers"] = {"Host": self.ws_host}
            return {"type": "ws", **ws}
        if self.network is StreamNetwork.GRPC:
            grpc: dict = {"type": "grpc"}
            if self.grpc_service_name:
                grpc["service_name"] = self.grpc_service_name
            return grpc
        if self.network is StreamNetwork.HTTP:
            http: dict = {"type": "http"}
            if self.http_host:
                http["host"] = self.http_host
            if self.http_path:
                http["path"] = self.http_path
            return http
        return None

    @property
    def singbox_supported(self) -> bool:
        if self.network not in SINGBOX_NETWORKS:
            return False
        return not (self.security is SecurityType.REALITY and not self.public_key)


@dataclass(slots=True)
class VlessConfig:
    uuid: str
    address: str
    port: int
    stream: StreamSettings = field(default_factory=StreamSettings)
    remark: str | None = None
    # Display-only GeoIP data. Never part of the identity / URI.
    country_code: str | None = None
    country: str | None = None

    @property
    def key(self) -> str:
        """Stable identity: independent of remark and GeoIP enrichment."""
        return f"{self.uuid}@{self.address}:{self.port}"

    @property
    def label(self) -> str:
        parts: list[str] = []
        if self.country_code:
            parts.append(COUNTRY_FLAGS.get(self.country_code, "🌍"))
        if self.country:
            parts.append(self.country)
        if self.remark:
            parts.append(self.remark)
        return " ".join(p for p in parts if p).strip()

    def to_uri(self, remark: str | None = None) -> str:
        """Reconstruct a fully percent-encoded ``vless://`` URI."""
        stream = self.stream
        params: list[tuple[str, str]] = []

        if stream.network is not StreamNetwork.TCP:
            params.append(("type", stream.network.value))
        if stream.security is not SecurityType.NONE:
            params.append(("security", stream.security.value))
        if stream.sni:
            params.append(("sni", stream.sni))
        if stream.fingerprint:
            params.append(("fp", stream.fingerprint))
        if stream.public_key:
            params.append(("pbk", stream.public_key))
        if stream.short_id:
            params.append(("sid", stream.short_id))
        if stream.path:
            params.append(("path", stream.path))
        if stream.host:
            params.append(("host", stream.host))
        if stream.grpc_service_name:
            params.append(("serviceName", stream.grpc_service_name))
        if stream.grpc_mode:
            params.append(("mode", stream.grpc_mode))
        if stream.kcp_seed:
            params.append(("seed", stream.kcp_seed))
        if stream.kcp_header_type:
            params.append(("headerType", stream.kcp_header_type))
        if stream.flow:
            params.append(("flow", stream.flow))

        query = urllib.parse.urlencode(params, quote_via=urllib.parse.quote)
        host = f"[{self.address}]" if ":" in self.address else self.address
        label = self.remark if remark is None else remark
        fragment = "#" + urllib.parse.quote(label, safe="") if label else ""
        suffix = f"?{query}" if query else ""
        return f"vless://{self.uuid}@{host}:{self.port}{suffix}{fragment}"

    def to_singbox_outbound(self, tag: str, *, insecure: bool = True) -> dict:
        out: dict = {
            "type": "vless",
            "tag": tag,
            "server": self.address,
            "server_port": self.port,
            "uuid": self.uuid,
        }
        if self.stream.flow:
            out["flow"] = self.stream.flow
        tls = self.stream.to_singbox_tls(insecure=insecure)
        if tls:
            out["tls"] = tls
        transport = self.stream.singbox_transport()
        if transport:
            out["transport"] = transport
        return out


@dataclass(slots=True)
class ProbeResult:
    alive: bool
    latency_ms: float | None = None
    error: str | None = None


@dataclass(slots=True)
class RunResult:
    """Result of one collection cycle."""

    total: int = 0
    parsed: int = 0
    alive: int = 0
    dead: int = 0
    pushed: int = 0
    #: Configs that got a tunnel-level check, and how many delivered traffic.
    checked: int = 0
    services_ok: int = 0
    errors: list[str] = field(default_factory=list)
