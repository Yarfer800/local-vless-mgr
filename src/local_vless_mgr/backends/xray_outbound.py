from __future__ import annotations

import json
import logging
from pathlib import Path

from ..models import VlessConfig
from ..utils import write_atomic_async
from . import AliveMap, Backend

log = logging.getLogger(__name__)

TAG_PREFIX = "vls-mgr-"
BALANCER_TAG = "vls-mgr"
PROBE_URL = "https://www.gstatic.com/generate_204"


def build_outbound(cfg: VlessConfig, index: int) -> dict:
    """Build an Xray outbound. Only schema-valid fields are emitted."""
    user: dict = {"id": cfg.uuid, "encryption": "none"}
    if cfg.stream.flow:
        user["flow"] = cfg.stream.flow

    outbound: dict = {
        "tag": f"{TAG_PREFIX}{index}",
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

    return outbound


def build_config(alive: AliveMap) -> dict:
    """Xray snippet: all alive servers behind a leastPing balancer."""
    ordered = sorted(alive.values(), key=lambda item: item[1].latency_ms or 10**9)
    outbounds = [build_outbound(cfg, idx) for idx, (cfg, _pr) in enumerate(ordered)]

    return {
        "observatory": {
            "subjectSelector": [TAG_PREFIX],
            "probeUrl": PROBE_URL,
            "probeInterval": "60s",
            "enableConcurrency": True,
        },
        "routing": {
            "domainStrategy": "AsIs",
            "balancers": [
                {
                    "tag": BALANCER_TAG,
                    "selector": [TAG_PREFIX],
                    "strategy": {"type": "leastPing"},
                }
            ],
            # A single rule: only the first matching rule can ever apply, so
            # emitting one rule per outbound (as before) was dead code.
            "rules": [
                {
                    "type": "field",
                    "network": "tcp,udp",
                    "balancerTag": BALANCER_TAG,
                }
            ],
        },
        "outbounds": outbounds,
    }


class XrayOutboundBackend(Backend):
    """Generate an Xray config snippet with all alive VLESS servers as outbounds."""

    def __init__(self, file_path: str | Path = "data/xray_outbounds.json") -> None:
        self._path = Path(file_path)

    async def initialize(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)

    async def publish(self, alive: AliveMap, state: dict) -> int:
        config = build_config(alive)
        await write_atomic_async(self._path, json.dumps(config, indent=2, ensure_ascii=False))
        return len(config["outbounds"])
