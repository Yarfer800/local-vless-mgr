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


def update_env_values(path: Path, values: dict[str, str]) -> None:
    """Rewrite ``KEY=value`` pairs in a .env file, keeping comments and order.

    Missing keys are appended. The file is written atomically, so a crash never
    leaves a half-edited ``.env`` behind.
    """
    lines: list[str] = []
    if path.is_file():
        lines = path.read_text(encoding="utf-8").splitlines()

    pending = dict(values)
    output: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in pending:
                output.append(f"{key}={pending.pop(key)}")
                continue
        output.append(line)

    output.extend(f"{key}={value}" for key, value in pending.items())
    write_atomic(path, "\n".join(output) + "\n")
