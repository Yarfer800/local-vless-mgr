"""Settings helpers shared by the pydantic and stdlib implementations."""

from __future__ import annotations

import json

DEFAULT_SOURCE = (
    "https://raw.githubusercontent.com/Epodonios/v2ray-configs/"
    "refs/heads/main/All_Configs_Sub.txt"
)


def parse_sources(sources: str) -> list[str]:
    """Parse a SOURCES value: comma-separated list or a JSON array."""
    value = (sources or "").strip()
    if not value:
        return []
    if value.startswith("[") and value.endswith("]"):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    return [item.strip() for item in value.split(",") if item.strip()]
