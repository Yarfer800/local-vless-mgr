"""Stdlib settings fallback for Android/Termux.

``pydantic-core`` has no Android wheels and requires Rust, so the Termux
installer skips it. This module mirrors ``config_pydantic.Settings`` field for
field (guarded by ``tests/test_config.py``) and reads the same ``.env`` file.

Only plain ``.env`` key/value pairs are supported: no nested models, no
aliases, no validation beyond type coercion.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .config_common import DEFAULT_SOURCE, parse_list, parse_sources

DEFAULT_SERVICE_URLS = "https://telegram.org/,https://youtube.com/"

_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


def _as_str(value: str) -> str:
    return value


def _as_int(value: str) -> int:
    try:
        return int(value.strip())
    except ValueError as exc:
        raise ValueError(f"expected an integer, got {value!r}") from exc


def _as_float(value: str) -> float:
    try:
        return float(value.strip())
    except ValueError as exc:
        raise ValueError(f"expected a number, got {value!r}") from exc


def _as_bool(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in _TRUE:
        return True
    if normalized in _FALSE:
        return False
    raise ValueError(f"expected a boolean, got {value!r}")


#: name -> (converter, default). Keep in sync with config_pydantic.Settings.
SPEC: dict[str, tuple[Callable[[str], Any], Any]] = {
    "sources": (_as_str, DEFAULT_SOURCE),
    "backend": (_as_str, "json"),
    "probe_timeout": (_as_float, 5.0),
    "probe_concurrency": (_as_int, 20),
    "probe_sample": (_as_int, 300),
    "max_latency_ms": (_as_int, 1000),
    "marzban_url": (_as_str, ""),
    "marzban_username": (_as_str, ""),
    "marzban_password": (_as_str, ""),
    "marzban_timeout": (_as_float, 20.0),
    "marzban_inbound_port": (_as_int, 0),
    "marzban_inbound_port_range": (_as_str, "20000-20100"),
    "marzban_restart_delay": (_as_float, 3.0),
    "inbound_remark_prefix": (_as_str, "[VLS-MGR]"),
    "geoip_enabled": (_as_bool, True),
    "geoip_url": (_as_str, "http://ip-api.com/batch"),
    "geoip_timeout": (_as_float, 15.0),
    "service_check_enabled": (_as_bool, False),
    "service_check_urls": (_as_str, DEFAULT_SERVICE_URLS),
    "service_check_timeout": (_as_float, 10.0),
    "service_check_concurrency": (_as_int, 4),
    "service_check_sample": (_as_int, 10),
    "xray_binary": (_as_str, ""),
    "data_dir": (_as_str, "data"),
    "sub_host": (_as_str, "0.0.0.0"),
    "sub_port": (_as_int, 8080),
    "sub_inbound_port": (_as_int, 2080),
    "sub_insecure": (_as_bool, True),
    "best_count": (_as_int, 10),
    "interval": (_as_int, 3600),
    "state_file": (_as_str, "data/state.json"),
    "log_level": (_as_str, "INFO"),
}


def _read_env_file(path: str | Path | None) -> dict[str, str]:
    if not path:
        return {}
    path = Path(path)
    if not path.is_file():
        return {}

    try:
        from dotenv import dotenv_values
    except ImportError:  # pragma: no cover - python-dotenv is a base dependency
        return _read_env_file_manually(path)

    return {key: value for key, value in dotenv_values(path).items() if value}


def _read_env_file_manually(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip().strip("'\"")
        if value:
            values[key.strip()] = value
    return values


class Settings:
    """Drop-in replacement for ``config_pydantic.Settings``."""

    def __init__(
        self,
        _env_file: str | Path | None = ".env",
        **overrides: Any,
    ) -> None:
        file_values = _read_env_file(_env_file)

        for name, (convert, default) in SPEC.items():
            if name in overrides:
                value = overrides[name]
            else:
                env_key = name.upper()
                if env_key in os.environ:
                    value = convert(os.environ[env_key])
                elif env_key in file_values:
                    value = convert(file_values[env_key])
                else:
                    value = default
            setattr(self, name, value)

    @property
    def source_urls(self) -> list[str]:
        return parse_sources(self.sources)

    @property
    def service_check_targets(self) -> list[str]:
        return parse_list(self.service_check_urls)

    def as_dict(self) -> dict[str, Any]:
        return {name: getattr(self, name) for name in SPEC}

    def __repr__(self) -> str:
        fields = ", ".join(f"{name}={getattr(self, name)!r}" for name in SPEC)
        return f"Settings({fields})"
