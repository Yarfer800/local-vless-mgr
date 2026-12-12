"""Settings helpers shared by the pydantic and stdlib implementations."""

from __future__ import annotations

import json

DEFAULT_SOURCE = (
    "https://raw.githubusercontent.com/Epodonios/v2ray-configs/"
    "refs/heads/main/All_Configs_Sub.txt"
)


def parse_sources(sources: str) -> list[str]:
    """Parse a SOURCES value: comma-separated list or a JSON array."""
    return parse_list(sources)


def parse_list(value: str) -> list[str]:
    """Parse a comma-separated list or a JSON array of strings."""
    text = (value or "").strip()
    if not text:
        return []
    if text.startswith("[") and text.endswith("]"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [str(item).strip() for item in parsed if str(item).strip()]
    return [item.strip() for item in text.split(",") if item.strip()]
