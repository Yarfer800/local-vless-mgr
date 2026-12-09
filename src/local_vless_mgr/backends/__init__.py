from __future__ import annotations

import abc

from ..models import ProbeResult, VlessConfig

AliveMap = dict[str, tuple[VlessConfig, ProbeResult]]


class Backend(abc.ABC):
    """Abstract backend for publishing working VLESS configs."""

    @abc.abstractmethod
    async def publish(self, alive: AliveMap, state: dict) -> int:
        """Publish alive configs. Returns number successfully published."""

    @abc.abstractmethod
    async def initialize(self) -> None:
        """Any one-time setup (e.g. authenticate to an API)."""

    async def cleanup(self) -> None:
        """Tear down resources."""
        return None
