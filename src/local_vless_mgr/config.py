"""Settings selector.

Uses pydantic-settings when it is importable (servers, Docker, development)
and falls back to the stdlib implementation on Termux/Android, where
``pydantic-core`` cannot be built without Rust.

Force the fallback with ``VLESS_MGR_CONFIG=lite``.
"""

from __future__ import annotations

import os

_USE_LITE = os.environ.get("VLESS_MGR_CONFIG", "").strip().lower() == "lite"

if not _USE_LITE:
    try:
        import pydantic_settings  # noqa: F401  (availability probe)
    except ImportError:
        _USE_LITE = True

if _USE_LITE:
    from .config_lite import Settings
else:
    from .config_pydantic import Settings

__all__ = ["Settings"]
