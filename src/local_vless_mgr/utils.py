from __future__ import annotations

import asyncio
import os
from pathlib import Path


def write_atomic(path: Path, text: str) -> None:
    """Write ``text`` so readers never observe a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


async def write_atomic_async(path: Path, text: str) -> None:
    """Off-loop variant for files that may be large (subscriptions)."""
    await asyncio.to_thread(write_atomic, path, text)


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
