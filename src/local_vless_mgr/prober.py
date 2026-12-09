from __future__ import annotations

import asyncio
import logging
import ssl
import time

from .models import ProbeResult, SecurityType, VlessConfig

log = logging.getLogger(__name__)


def _tls_context() -> ssl.SSLContext:
    """Client context used only to prove a TLS handshake completes."""
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


async def _resolve(host: str, port: int, timeout: float) -> list[tuple[str, int]]:
    loop = asyncio.get_running_loop()
    infos = await asyncio.wait_for(loop.getaddrinfo(host, port, type=0), timeout=timeout)
    seen: set[str] = set()
    targets: list[tuple[str, int]] = []
    for info in infos:
        sockaddr = info[4]
        ip = str(sockaddr[0])
        if ip in seen:
            continue
        seen.add(ip)
        targets.append((ip, int(sockaddr[1])))
    return targets


async def probe_one(config: VlessConfig, timeout: float = 5.0) -> ProbeResult:
    """
    Check if a VLESS server is reachable.

    Does TCP connect + a real TLS handshake when ``security=tls``
    (reality servers are probed at the TCP level only: their handshake
    requires the reality client key, not a plain TLS session).
    """
    host = config.address.strip("[]")
    port = config.port
    start = time.monotonic()

    try:
        targets = await _resolve(host, port, timeout)
    except (OSError, TimeoutError) as exc:
        elapsed = (time.monotonic() - start) * 1000
        return ProbeResult(alive=False, error=f"DNS fail: {exc}", latency_ms=round(elapsed, 1))

    if not targets:
        return ProbeResult(alive=False, error=f"No DNS for {host}")

    needs_tls = config.stream.security is SecurityType.TLS
    last_error: str | None = None

    for ip, resolved_port in targets:
        try:
            if needs_tls:
                # A single connection handles both steps: passing an existing
                # socket together with host/port raises ValueError, which used
                # to mark every TLS server dead.
                _reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(
                        ip,
                        resolved_port,
                        ssl=_tls_context(),
                        server_hostname=config.stream.sni or host,
                        ssl_handshake_timeout=timeout,
                    ),
                    timeout=timeout,
                )
            else:
                _reader, writer = await asyncio.wait_for(
                    asyncio.open_connection(ip, resolved_port),
                    timeout=timeout,
                )
        except (OSError, TimeoutError, ssl.SSLError) as exc:
            last_error = f"TLS fail: {exc}" if needs_tls else str(exc)
            continue

        try:
            writer.close()
            await writer.wait_closed()
        except (OSError, ssl.SSLError):
            pass

        elapsed = (time.monotonic() - start) * 1000
        return ProbeResult(alive=True, latency_ms=round(elapsed, 1))

    elapsed = (time.monotonic() - start) * 1000
    return ProbeResult(
        alive=False,
        error=last_error or "Connection refused",
        latency_ms=round(elapsed, 1),
    )


async def probe_all(
    configs: list[VlessConfig],
    timeout: float = 5.0,
    concurrency: int = 20,
) -> dict[str, ProbeResult]:
    """Probe all configs via a bounded worker pool; keys are ``cfg.key``."""
    results: dict[str, ProbeResult] = {}
    queue: asyncio.Queue[VlessConfig] = asyncio.Queue()
    for cfg in configs:
        queue.put_nowait(cfg)

    total = len(configs)
    done = 0
    lock = asyncio.Lock()

    async def _worker() -> None:
        nonlocal done
        while True:
            try:
                cfg = queue.get_nowait()
            except asyncio.QueueEmpty:
                return
            try:
                pr = await asyncio.wait_for(probe_one(cfg, timeout), timeout=timeout + 2)
            except Exception as exc:
                pr = ProbeResult(alive=False, error=str(exc))
                log.debug("Probe error for %s: %s", cfg.key, exc)
            async with lock:
                results[cfg.key] = pr
                done += 1
                if done % 50 == 0 or done == total:
                    log.info("  Probe %d/%d", done, total)

    workers = [asyncio.create_task(_worker()) for _ in range(max(1, min(concurrency, total)))]
    await asyncio.gather(*workers)
    log.info("Probing done: %d/%d probes completed", len(results), total)
    return results
