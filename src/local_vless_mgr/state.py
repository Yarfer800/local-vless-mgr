from __future__ import annotations

import json
import random
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .models import ProbeResult, VlessConfig
from .utils import read_text, write_atomic_async


@dataclass(slots=True)
class State:
    """Persisted between cycles so the published set stays stable."""

    last_run: str | None = None
    alive: dict[str, float | None] = field(default_factory=dict)  # key -> latency_ms

    @property
    def alive_keys(self) -> set[str]:
        return set(self.alive)


def load_state(path: str | Path) -> State:
    raw = read_text(Path(path))
    if not raw:
        return State()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return State()
    if not isinstance(data, dict):
        return State()
    alive_raw = data.get("alive")
    alive: dict[str, float | None] = {}
    if isinstance(alive_raw, dict):
        for key, latency in alive_raw.items():
            alive[str(key)] = float(latency) if isinstance(latency, (int, float)) else None
    return State(last_run=data.get("last_run"), alive=alive)


async def save_state(
    path: str | Path,
    alive: dict[str, tuple[VlessConfig, ProbeResult]],
) -> State:
    state = State(
        last_run=datetime.now(UTC).isoformat(timespec="seconds"),
        alive={key: pr.latency_ms for key, (_cfg, pr) in alive.items()},
    )
    payload = json.dumps(
        {"last_run": state.last_run, "alive": state.alive},
        indent=2,
        ensure_ascii=False,
    )
    await write_atomic_async(Path(path), payload)
    return state


def select_sample(
    configs: list[VlessConfig],
    state: State,
    limit: int,
    rng: random.Random | None = None,
) -> list[VlessConfig]:
    """Pick ``limit`` configs, always re-probing previously alive servers first."""
    if limit <= 0 or len(configs) <= limit:
        return list(configs)

    rng = rng or random.Random()
    previously_alive = state.alive_keys
    preferred = [cfg for cfg in configs if cfg.key in previously_alive]
    if len(preferred) >= limit:
        return preferred[:limit]

    chosen = {cfg.key for cfg in preferred}
    rest = [cfg for cfg in configs if cfg.key not in chosen]
    rng.shuffle(rest)
    return preferred + rest[: limit - len(preferred)]
