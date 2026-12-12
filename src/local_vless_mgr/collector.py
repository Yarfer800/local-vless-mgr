from __future__ import annotations

import asyncio
import logging
import math
from pathlib import Path

from .backends import AliveMap, Backend
from .backends.json_file import JsonBackend
from .backends.marzban import MarzbanBackend
from .backends.xray_outbound import XrayOutboundBackend
from .config import Settings
from .fetcher import fetch_configs
from .geoip import enrich_countries
from .models import ProbeResult, RunResult, VlessConfig
from .prober import probe_all
from .service_check import check_alive, save_report
from .state import load_state, save_state, select_sample
from .subscription import write_subscriptions

log = logging.getLogger(__name__)


async def create_backend(settings: Settings) -> Backend:
    """Factory: create the configured backend."""
    name = settings.backend.lower()
    data_dir = settings.data_dir

    def marzban() -> MarzbanBackend:
        return MarzbanBackend(
            base_url=settings.marzban_url,
            username=settings.marzban_username,
            password=settings.marzban_password,
            remark_prefix=settings.inbound_remark_prefix,
            timeout=settings.marzban_timeout,
            inbound_port=settings.marzban_inbound_port,
            inbound_port_range=settings.marzban_inbound_port_range,
            restart_delay=settings.marzban_restart_delay,
            data_dir=data_dir,
        )

    if name == "marzban":
        if not settings.marzban_url:
            raise ValueError("MARZBAN_URL is required for the marzban backend")
        return marzban()

    if name == "xray":
        return XrayOutboundBackend(f"{data_dir}/xray_outbounds.json")

    if name == "all":
        backends: list[Backend] = [
            JsonBackend(f"{data_dir}/alive.json"),
            XrayOutboundBackend(f"{data_dir}/xray_outbounds.json"),
        ]
        if settings.marzban_url:
            backends.append(marzban())
        return _MultiBackend(backends)

    if name != "json":
        log.warning("Unknown BACKEND=%r, falling back to json", settings.backend)
    return JsonBackend(f"{data_dir}/alive.json")


class _MultiBackend(Backend):
    """Runs multiple backends in parallel; one failure never aborts the rest."""

    def __init__(self, backends: list[Backend]) -> None:
        self._backends = backends

    async def initialize(self) -> None:
        for backend in self._backends:
            try:
                await backend.initialize()
            except Exception as exc:
                log.error("Backend %s init failed: %s", type(backend).__name__, exc)

    async def cleanup(self) -> None:
        for backend in self._backends:
            try:
                await backend.cleanup()
            except Exception as exc:
                log.debug("Backend %s cleanup failed: %s", type(backend).__name__, exc)

    async def publish(self, alive: AliveMap, state: dict) -> int:
        results = await asyncio.gather(
            *(backend.publish(alive, state) for backend in self._backends),
            return_exceptions=True,
        )
        total = 0
        for backend, result in zip(self._backends, results, strict=True):
            if isinstance(result, int):
                total += result
            elif isinstance(result, BaseException):
                log.error("Backend %s failed: %s", type(backend).__name__, result)
        return total


def _probe_budget(settings: Settings, sample_size: int) -> float:
    concurrency = max(1, settings.probe_concurrency)
    rounds = math.ceil(sample_size / concurrency)
    return max(settings.probe_timeout * (rounds + 1) * 3, 60)


def _service_budget(settings: Settings) -> float:
    """Upper bound for the tunnel checks of one cycle."""
    targets = max(1, len(settings.service_check_targets))
    per_tunnel = 8 + settings.service_check_timeout * targets
    parallel = max(1, settings.service_check_concurrency)
    rounds = math.ceil(max(1, settings.service_check_sample) / parallel)
    return max(rounds * per_tunnel + 15, 30)


async def _run_service_checks(
    settings: Settings,
    alive: AliveMap,
) -> dict:
    """Optional tunnel-level checks; failures never abort the cycle."""
    if not settings.service_check_enabled or not settings.service_check_targets:
        return {}

    report_path = Path(settings.data_dir) / "service_checks.json"
    budget = _service_budget(settings)
    try:
        results = await asyncio.wait_for(check_alive(alive, settings), timeout=budget)
    except TimeoutError:
        log.error("Service checks timed out after %.0fs — skipped this cycle", budget)
        return {}
    except Exception as exc:
        log.warning("Service checks failed: %s", exc)
        return {}

    if not results:
        return {}

    await save_report(report_path, results, services=settings.service_check_targets)
    working = sum(1 for item in results.values() if item.ok)
    log.info(
        "Service checks: %d/%d tunnels delivered traffic (%s)",
        working,
        len(results),
        ", ".join(settings.service_check_targets),
    )
    return results


def _filter_alive(
    sample: list[VlessConfig],
    probe_results: dict[str, ProbeResult],
    max_latency_ms: int,
) -> AliveMap:
    alive: AliveMap = {}
    for cfg in sample:
        result = probe_results.get(cfg.key)
        if result is None or not result.alive:
            continue
        if (result.latency_ms or 0) > max_latency_ms:
            continue
        alive[cfg.key] = (cfg, result)
    return alive


async def run_collect(settings: Settings) -> RunResult:
    """
    One full collection cycle:
      1. Fetch configs from sources
      2. Parse + dedupe VLESS URIs
      3. Probe (previously-alive servers are always re-probed)
      4. Resolve countries and write subscription files
      5. Publish alive ones via backend(s)
    """
    result = RunResult()

    # --- 1. Fetch ---
    log.info("Fetching from %d source(s)...", len(settings.source_urls))
    configs, fetch_errors = await fetch_configs(settings.source_urls)
    result.errors.extend(fetch_errors)
    result.total = len(configs)
    result.parsed = len(configs)
    log.info("Fetched %d unique config(s), %d error(s)", result.total, len(fetch_errors))
    for err in fetch_errors:
        log.warning("  Fetch error: %s", err)

    if not configs:
        return result

    # --- 2. Probe (stable sample, bounded by a global timeout) ---
    state = load_state(settings.state_file)
    sample = select_sample(configs, state, settings.probe_sample)
    log.info(
        "Probing %d server(s) (sample=%d, previously alive=%d)...",
        len(sample),
        settings.probe_sample,
        len(state.alive_keys),
    )

    budget = _probe_budget(settings, len(sample))
    try:
        probe_results = await asyncio.wait_for(
            probe_all(
                sample,
                timeout=settings.probe_timeout,
                concurrency=settings.probe_concurrency,
            ),
            timeout=budget,
        )
    except TimeoutError:
        log.error("Probing timed out after %.0fs — publishing nothing this cycle", budget)
        result.errors.append("probe timeout")
        return result

    alive = _filter_alive(sample, probe_results, settings.max_latency_ms)
    result.alive = len(alive)
    result.dead = len(sample) - len(alive)
    log.info(
        "Alive: %d, dead/slow: %d (drop >%dms)",
        result.alive,
        result.dead,
        settings.max_latency_ms,
    )

    if not alive:
        log.warning("No alive servers found, nothing to publish.")
        return result

    # --- 3. GeoIP + subscription files ---
    if settings.geoip_enabled:
        try:
            await enrich_countries(
                [cfg for cfg, _pr in alive.values()],
                url=settings.geoip_url,
                timeout=settings.geoip_timeout,
            )
        except Exception as exc:
            log.warning("GeoIP failed: %s", exc)

    await write_subscriptions(
        alive,
        settings.data_dir,
        best_count=settings.best_count,
        inbound_port=settings.sub_inbound_port,
        insecure=settings.sub_insecure,
    )
    await save_state(settings.state_file, alive)

    # --- 3b. Optional tunnel-level checks (subscriptions stay as they are) ---
    checks = await _run_service_checks(settings, alive)
    result.checked = len(checks)
    result.services_ok = sum(1 for item in checks.values() if item.ok)

    # --- 4. Publish to backend ---
    backend = await create_backend(settings)
    try:
        await backend.initialize()
        result.pushed = await backend.publish(alive, {"alive": result.alive})
        log.info("Published %d config(s) via backend '%s'", result.pushed, settings.backend)
    finally:
        await backend.cleanup()

    return result
