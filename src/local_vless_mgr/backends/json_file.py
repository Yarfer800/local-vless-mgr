from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

from ..models import ProbeResult, VlessConfig
from ..utils import write_atomic_async
from . import AliveMap, Backend

log = logging.getLogger(__name__)


class JsonBackend(Backend):
    """Write alive configs to a JSON file."""

    def __init__(self, file_path: str | Path = "data/alive.json") -> None:
        self._path = Path(file_path)

    async def initialize(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)

    async def publish(self, alive: AliveMap, state: dict) -> int:
        records = [
            {
                "uri": cfg.to_uri(),
                "uuid": cfg.uuid,
                "address": cfg.address,
                "port": cfg.port,
                "alive": pr.alive,
                "latency_ms": pr.latency_ms,
                "country_code": cfg.country_code,
                "country": cfg.country,
                "remark": cfg.remark,
                "stream": {
                    "network": cfg.stream.network.value,
                    "security": cfg.stream.security.value,
                    "sni": cfg.stream.sni,
                    "flow": cfg.stream.flow,
                },
            }
            for cfg, pr in self._sorted(alive)
        ]

        data = {
            "count": len(records),
            "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "servers": records,
        }
        await write_atomic_async(self._path, json.dumps(data, indent=2, ensure_ascii=False))
        return len(records)

    @staticmethod
    def _sorted(alive: AliveMap) -> list[tuple[VlessConfig, ProbeResult]]:
        return sorted(alive.values(), key=lambda item: item[1].latency_ms or 10**9)
