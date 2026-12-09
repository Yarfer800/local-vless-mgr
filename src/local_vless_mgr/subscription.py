from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from .models import ProbeResult, VlessConfig
from .utils import write_atomic_async

log = logging.getLogger(__name__)

BEST_TAG = "🇺🇳 Best"
TEST_URL = "http://www.gstatic.com/generate_204"

AliveMap = dict[str, tuple[VlessConfig, ProbeResult]]


def sorted_alive(alive: AliveMap) -> list[tuple[VlessConfig, ProbeResult]]:
    return sorted(alive.values(), key=lambda item: item[1].latency_ms or 10**9)


def _remark(cfg: VlessConfig, pr: ProbeResult, extra: str = "") -> str:
    base = cfg.label or f"{cfg.address}:{cfg.port}"
    latency = f"⚡{pr.latency_ms:.0f}ms" if pr.latency_ms else ""
    return " ".join(part for part in (base, latency, extra) if part).strip()


def render_text(alive: AliveMap, best_count: int = 10) -> tuple[str, str]:
    """Render ``configs.txt`` (all alive) and ``best.txt`` (fastest N)."""
    items = sorted_alive(alive)
    if not items:
        return "", ""

    all_lines: list[str] = []
    for idx, (cfg, pr) in enumerate(items):
        all_lines.append(cfg.to_uri(remark=_remark(cfg, pr, "🏆BEST" if idx == 0 else "")))

    best_lines: list[str] = []
    for idx, (cfg, pr) in enumerate(items[: max(1, best_count)]):
        extra = "🏆BEST" if idx == 0 else f"#{idx + 1}"
        best_lines.append(cfg.to_uri(remark=_remark(cfg, pr, extra)))

    return "\n".join(all_lines) + "\n", "\n".join(best_lines) + "\n"


def build_singbox_config(
    alive: AliveMap,
    *,
    inbound_port: int = 2080,
    insecure: bool = True,
) -> dict | None:
    """Build a standalone sing-box config with a url-test balancer."""
    outbounds: list[dict] = []
    tags: list[str] = []
    skipped = 0

    for cfg, _pr in sorted_alive(alive):
        if not cfg.stream.singbox_supported:
            skipped += 1
            continue
        tag = f"V{len(tags) + 1:02d}"
        tags.append(tag)
        outbounds.append(cfg.to_singbox_outbound(tag, insecure=insecure))

    if not tags:
        if skipped:
            log.warning("No sing-box compatible configs (skipped %d)", skipped)
        return None

    if skipped:
        log.info("sing-box feed skipped %d unsupported config(s)", skipped)

    outbounds.append(
        {
            "type": "urltest",
            "tag": BEST_TAG,
            "outbounds": tags,
            "url": TEST_URL,
            "interval": "1m",
            "tolerance": 50,
        }
    )
    outbounds.append({"type": "direct", "tag": "direct"})

    return {
        "log": {"level": "warn", "timestamp": True},
        "inbounds": [
            {
                "type": "mixed",
                "tag": "mixed-in",
                "listen": "127.0.0.1",
                "listen_port": inbound_port,
            }
        ],
        "outbounds": outbounds,
        "route": {"final": BEST_TAG, "auto_detect_interface": True},
    }


async def write_subscriptions(
    alive: AliveMap,
    data_dir: str | Path,
    *,
    best_count: int = 10,
    inbound_port: int = 2080,
    insecure: bool = True,
) -> dict[str, Path]:
    """Write configs.txt / best.txt / sub.json atomically. Returns paths."""
    out = Path(data_dir)
    await asyncio.to_thread(out.mkdir, parents=True, exist_ok=True)

    configs_text, best_text = render_text(alive, best_count)
    written: dict[str, Path] = {}

    configs_path = out / "configs.txt"
    await write_atomic_async(configs_path, configs_text)
    written["configs"] = configs_path

    best_path = out / "best.txt"
    await write_atomic_async(best_path, best_text)
    written["best"] = best_path

    sub = build_singbox_config(alive, inbound_port=inbound_port, insecure=insecure)
    if sub is not None:
        sub_path = out / "sub.json"
        payload = json.dumps(sub, indent=2, ensure_ascii=False)
        await write_atomic_async(sub_path, payload)
        written["sub"] = sub_path

    count = len(configs_text.splitlines())
    best_latency = sorted_alive(alive)[0][1].latency_ms if alive else None
    log.info(
        "Subscriptions written: %d config(s), fastest %.0fms",
        count,
        best_latency or 0,
    )
    return written
