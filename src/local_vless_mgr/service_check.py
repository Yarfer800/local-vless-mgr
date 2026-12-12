"""Tunnel-level checks: does real traffic pass through this config?

An open TCP port says nothing about a VLESS config — a wrong uuid, a broken
Reality key or a server that silently drops traffic all pass the TCP probe.
Here the config is loaded into a real Xray core as the only outbound, and
HTTPS requests are issued through its local HTTP inbound.

Nothing is ever sent around the tunnel: if the core cannot start, the check
fails instead of falling back to a direct request.
"""

from __future__ import annotations

import asyncio
import contextlib
import io
import json
import logging
import os
import platform
import shutil
import socket
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import aiohttp

from .backends.xray_outbound import build_outbound
from .config import Settings
from .models import SecurityType, VlessConfig
from .utils import read_text, write_atomic_async

log = logging.getLogger(__name__)

CORE_DOWNLOAD = "https://github.com/XTLS/Xray-core/releases/latest/download/{asset}"
CORE_START_TIMEOUT = 5.0
USER_AGENT = "vless-mgr service check"

_SYSTEMS = {"linux": "linux", "windows": "windows", "darwin": "macos"}
_ARCHES = {"x86_64": "64", "amd64": "64", "aarch64": "arm64-v8a", "arm64": "arm64-v8a"}


@dataclass(slots=True)
class ServiceResult:
    url: str
    ok: bool
    status: int | None = None
    latency_ms: float | None = None
    error: str | None = None

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "ok": self.ok,
            "status": self.status,
            "latency_ms": self.latency_ms,
            "error": self.error,
        }


@dataclass(slots=True)
class TunnelResult:
    """Outcome for one config: every target URL plus a tunnel-level error."""

    key: str
    address: str
    port: int
    ok: bool = False
    error: str | None = None
    services: list[ServiceResult] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "address": self.address,
            "port": self.port,
            "ok": self.ok,
            "error": self.error,
            "services": [item.to_dict() for item in self.services],
        }


def core_asset(system: str, machine: str) -> str | None:
    """Map the running OS/arch to an official Xray release asset name."""
    sysname = _SYSTEMS.get(system.lower())
    arch = _ARCHES.get(machine.lower())
    if not sysname or not arch:
        return None
    return f"Xray-{sysname}-{arch}.zip"


def _binary_name() -> str:
    return "xray.exe" if os.name == "nt" else "xray"


def cached_core(data_dir: str | Path) -> Path:
    return Path(data_dir) / "bin" / _binary_name()


def _is_executable(path: Path) -> bool:
    return path.is_file() and (os.name == "nt" or os.access(path, os.X_OK))


async def download_core(data_dir: str | Path, *, timeout: float = 180.0) -> Path | None:
    """Fetch the official Xray release into ``DATA_DIR/bin`` and unpack it."""
    asset = core_asset(platform.system(), platform.machine())
    if asset is None:
        log.warning(
            "Service checks: no Xray build for %s/%s — set XRAY_BINARY",
            platform.system(),
            platform.machine(),
        )
        return None

    url = CORE_DOWNLOAD.format(asset=asset)
    destination = cached_core(data_dir)
    log.info("Service checks: downloading %s", url)

    try:
        async with aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=timeout),
            trust_env=False,
        ) as session, session.get(url, headers={"User-Agent": USER_AGENT}) as response:
            response.raise_for_status()
            payload = await response.read()
    except Exception as exc:
        log.error("Service checks: cannot download the Xray core: %s", exc)
        return None

    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            binary = archive.read(_binary_name())
    except (KeyError, zipfile.BadZipFile) as exc:
        log.error("Service checks: unexpected Xray archive %s: %s", asset, exc)
        return None

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    temporary.write_bytes(binary)
    if os.name != "nt":
        temporary.chmod(0o755)
    temporary.replace(destination)
    log.info("Service checks: Xray core cached at %s", destination)
    return destination


async def ensure_core(settings: Settings, *, download: bool = True) -> Path | None:
    """Locate an Xray binary: explicit setting, PATH, cache, then download."""
    explicit = getattr(settings, "xray_binary", "") or ""
    if explicit:
        path = await asyncio.to_thread(lambda: Path(explicit).expanduser())
        if await asyncio.to_thread(_is_executable, path):
            return path
        log.error("Service checks: XRAY_BINARY=%s is not executable", explicit)
        return None

    found = shutil.which("xray")
    if found:
        return Path(found)

    cached = cached_core(settings.data_dir)
    if await asyncio.to_thread(_is_executable, cached):
        return cached

    if not download:
        return None
    return await download_core(settings.data_dir)


def build_core_config(cfg: VlessConfig, port: int) -> dict:
    """Minimal Xray config: one VLESS outbound behind a local HTTP inbound."""
    outbound = build_outbound(cfg, 1)
    outbound["tag"] = "proxy"
    return {
        "log": {"loglevel": "warning"},
        "inbounds": [
            {
                "tag": "check-in",
                "listen": "127.0.0.1",
                "port": port,
                "protocol": "http",
                "settings": {"timeout": 0},
            }
        ],
        "outbounds": [outbound, {"tag": "direct", "protocol": "freedom"}],
    }


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _port_ready(port: int) -> bool:
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection("127.0.0.1", port), timeout=0.5
        )
    except (OSError, TimeoutError):
        return False
    writer.close()
    with contextlib.suppress(OSError):
        await writer.wait_closed()
    return True


async def _wait_for_core(port: int, process: asyncio.subprocess.Process) -> bool:
    deadline = time.monotonic() + CORE_START_TIMEOUT
    while time.monotonic() < deadline:
        if process.returncode is not None:
            return False
        if await _port_ready(port):
            return True
        await asyncio.sleep(0.1)
    return False


async def _core_tail(process: asyncio.subprocess.Process, limit: int = 4096) -> str:
    """Last meaningful line the core printed before giving up."""
    chunks: list[bytes] = []
    for stream in (process.stderr, process.stdout):
        if stream is None:
            continue
        with contextlib.suppress(TimeoutError, OSError):
            chunk = await asyncio.wait_for(stream.read(limit), timeout=2)
            if chunk:
                chunks.append(chunk)

    text = b"\n".join(chunks).decode("utf-8", "replace").strip()
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return "did not start"
    # Xray wraps the reason in "a > b > c" — the last part is the useful one.
    reason = lines[-1].rsplit("> ", 1)[-1].strip()
    return reason[:240]


async def _stop(process: asyncio.subprocess.Process) -> None:
    if process.returncode is not None:
        return
    process.terminate()
    try:
        await asyncio.wait_for(process.wait(), timeout=3)
    except TimeoutError:
        process.kill()
        with contextlib.suppress(ProcessLookupError):
            await process.wait()


async def _query(session: aiohttp.ClientSession, url: str, timeout: float) -> ServiceResult:
    start = time.monotonic()
    try:
        async with session.get(
            url,
            allow_redirects=True,
            timeout=aiohttp.ClientTimeout(total=timeout),
        ) as response:
            await response.content.read(65536)
            status = response.status
    except (TimeoutError, aiohttp.ClientError, OSError) as exc:
        elapsed = round((time.monotonic() - start) * 1000, 1)
        return ServiceResult(url=url, ok=False, latency_ms=elapsed, error=str(exc) or "error")

    elapsed = round((time.monotonic() - start) * 1000, 1)
    if 200 <= status < 400:
        return ServiceResult(url=url, ok=True, status=status, latency_ms=elapsed)
    # 403/429/5xx: the tunnel works, the service answered with a refusal.
    return ServiceResult(
        url=url,
        ok=False,
        status=status,
        latency_ms=elapsed,
        error=f"HTTP {status}",
    )


async def check_tunnel(
    binary: Path,
    cfg: VlessConfig,
    urls: list[str],
    timeout: float = 10.0,
) -> TunnelResult:
    """Start the core with ``cfg`` as the only outbound and query every URL."""
    result = TunnelResult(key=cfg.key, address=cfg.address, port=cfg.port)
    port = _free_port()

    with tempfile.TemporaryDirectory(prefix="vless-mgr-check-") as tmp:
        config_path = Path(tmp) / "config.json"
        config_path.write_text(
            json.dumps(build_core_config(cfg, port), ensure_ascii=False),
            encoding="utf-8",
        )

        try:
            process = await asyncio.create_subprocess_exec(
                str(binary),
                "run",
                "-c",
                str(config_path),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            result.error = f"core fail: {exc}"
            return result

        try:
            if not await _wait_for_core(port, process):
                result.error = f"core fail: {await _core_tail(process)}"
                return result

            connector = aiohttp.TCPConnector(force_close=True)
            async with aiohttp.ClientSession(
                connector=connector,
                trust_env=False,
                headers={"User-Agent": USER_AGENT},
                proxy=f"http://127.0.0.1:{port}",
            ) as session:
                result.services = list(
                    await asyncio.gather(*(_query(session, url, timeout) for url in urls))
                )
        finally:
            await _stop(process)

    result.ok = bool(result.services) and any(item.ok for item in result.services)
    return result


def unsupported_reason(cfg: VlessConfig) -> str | None:
    """Why the core cannot be pointed at this config (``None`` = it can)."""
    if cfg.stream.security is SecurityType.REALITY and not cfg.stream.public_key:
        return "Reality без pbk: ключ не опубликован в ссылке"
    if cfg.stream.security is SecurityType.NONE:
        # Current Xray rejects VLESS without TLS or Reality at config load time,
        # so such a config cannot be verified (and is unlikely to work at all).
        return "VLESS без TLS/Reality ядро не принимает"
    return None


def _fastest(
    alive: dict[str, tuple[VlessConfig, object]],
    limit: int,
    *,
    testable_only: bool = True,
) -> list[VlessConfig]:
    ordered = sorted(
        alive.values(),
        key=lambda item: getattr(item[1], "latency_ms", None) or 10**9,
    )
    picked: list[VlessConfig] = []
    for cfg, _probe in ordered:
        if testable_only and unsupported_reason(cfg) is not None:
            continue
        picked.append(cfg)
        if len(picked) >= max(0, limit):
            break
    return picked


async def check_alive(
    alive: dict[str, tuple[VlessConfig, object]],
    settings: Settings,
    *,
    core: Path | None = None,
) -> dict[str, TunnelResult]:
    """Check the fastest ``SERVICE_CHECK_SAMPLE`` alive configs through the tunnel."""
    urls = settings.service_check_targets
    if not urls or not alive:
        return {}

    binary = core or await ensure_core(settings)
    if binary is None:
        log.warning("Service checks skipped: no Xray core available")
        return {}

    configs = _fastest(alive, settings.service_check_sample)
    if not configs:
        log.warning("Service checks skipped: no config the core can load")
        return {}

    untestable = sum(1 for cfg, _pr in alive.values() if unsupported_reason(cfg) is not None)
    if untestable:
        log.info(
            "Service checks: %d config(s) skipped — the core cannot load them "
            "(Reality without pbk, VLESS without TLS to a public IP)",
            untestable,
        )

    semaphore = asyncio.Semaphore(max(1, settings.service_check_concurrency))
    done = 0
    total = len(configs)
    lock = asyncio.Lock()

    async def run(cfg: VlessConfig) -> TunnelResult:
        nonlocal done
        async with semaphore:
            try:
                outcome = await check_tunnel(
                    binary, cfg, urls, timeout=settings.service_check_timeout
                )
            except Exception as exc:  # a broken core must not break the cycle
                log.debug("Service check failed for %s: %s", cfg.key, exc)
                outcome = TunnelResult(key=cfg.key, address=cfg.address, port=cfg.port)
                outcome.error = str(exc) or type(exc).__name__
            async with lock:
                done += 1
                log.info("  Service check %d/%d", done, total)
            return outcome

    results = await asyncio.gather(*(run(cfg) for cfg in configs))
    log.info("Service checks done: %d tunnel(s), %d URL(s) each", total, len(urls))
    return {item.key: item for item in results}


def load_report(path: str | Path) -> dict:
    """Read ``service_checks.json`` (missing or broken file -> empty report)."""
    raw = read_text(Path(path))
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict) or not isinstance(data.get("results"), dict):
        return {}
    return data


async def save_report(
    path: str | Path,
    results: dict[str, TunnelResult],
    *,
    services: list[str],
) -> dict:
    payload = {
        "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "services": services,
        "results": {key: item.to_dict() for key, item in results.items()},
    }
    await write_atomic_async(Path(path), json.dumps(payload, indent=2, ensure_ascii=False))
    return payload
