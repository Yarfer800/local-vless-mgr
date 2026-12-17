"""Single-process runtime: web panel, subscriptions and the collector loop.

``local-vless-mgr`` without arguments starts this: a FastAPI application that
serves the panel at ``/`` and the subscription files next to it, while a
background task runs the collection cycle every ``INTERVAL`` seconds.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import webbrowser
from pathlib import Path

import uvicorn
from fastapi import FastAPI
from fastapi.responses import Response

from . import __version__
from .collector import run_collect
from .config import Settings
from .panel import PanelState, build_router
from .subserver import ROUTES

log = logging.getLogger(__name__)


class Collector:
    """Runs collection cycles one at a time, on demand or on a schedule."""

    def __init__(self, settings: Settings, state: PanelState) -> None:
        self.settings = settings
        self.state = state
        self._lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None

    @property
    def busy(self) -> bool:
        return self._lock.locked() or (self._task is not None and not self._task.done())

    def trigger(self) -> bool:
        """Start a cycle in the background unless one is already running."""
        if self.busy:
            return False
        self._task = asyncio.get_running_loop().create_task(self.run_once())
        return True

    async def run_once(self) -> None:
        async with self._lock:
            self.state.running = True
            started = time.monotonic()
            try:
                result = await run_collect(self.settings)
            except asyncio.CancelledError:
                self.state.running = False
                raise
            except Exception as exc:
                log.exception("Collection cycle failed")
                self.state.last_error = str(exc) or type(exc).__name__
                self.state.errors = [self.state.last_error]
            else:
                self.state.last_result = result
                self.state.last_error = None
                self.state.errors = list(result.errors)
                log.info(
                    "Cycle done: total=%d alive=%d pushed=%d in %.1fs",
                    result.total,
                    result.alive,
                    result.pushed,
                    time.monotonic() - started,
                )
            finally:
                self.state.running = False
                self.state.cycle_count += 1
                self.state.last_finished_at = time.time()

    async def loop(self) -> None:
        while True:
            try:
                await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # pragma: no cover - run_once already guards
                log.exception("Collector loop error")

            self.state.next_run_at = time.time() + self.settings.interval
            log.info("Next cycle in %ds", self.settings.interval)
            await asyncio.sleep(self.settings.interval)

    async def task(self) -> None:
        """Wait for the cycle started by ``trigger`` (if any)."""
        if self._task is not None:
            await asyncio.shield(self._task)

    async def shutdown(self) -> None:
        if self._task is None or self._task.done():
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task


def panel_url(settings: Settings) -> str:
    host = settings.sub_host
    if host in ("", "0.0.0.0", "::"):
        host = "127.0.0.1"
    return f"http://{host}:{settings.sub_port}/"


def _file_handler(root: Path, filename: str, content_type: str):
    def handler() -> Response:
        path = root / filename
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            # The first collection cycle has not produced the file yet.
            return Response(
                "subscription is not generated yet, retry in a minute\n",
                status_code=503,
                media_type="text/plain",
                headers={"Retry-After": "60"},
            )
        except OSError as exc:
            log.warning("Cannot read %s: %s", path, exc)
            return Response("subscription unavailable\n", status_code=503)
        return Response(
            text,
            media_type=content_type,
            headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
        )

    return handler


def create_app(settings: Settings, state: PanelState, trigger=None) -> FastAPI:
    """Panel + subscription endpoints in one FastAPI application."""
    app = FastAPI(title="vless-mgr", docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(build_router(state, trigger or (lambda: False)))

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict:
        return {
            "status": "ok",
            "version": __version__,
            "running": state.running,
            "cycle_count": state.cycle_count,
            "uptime_seconds": round(max(0.0, time.time() - state.started_at), 3),
        }

    root = Path(settings.data_dir)
    for path, (filename, content_type) in ROUTES.items():
        app.add_api_route(
            path,
            _file_handler(root, filename, content_type),
            methods=["GET"],
            include_in_schema=False,
        )
    return app


async def _open_browser(url: str) -> None:
    await asyncio.sleep(0.8)
    try:
        await asyncio.to_thread(webbrowser.open, url)
    except Exception:  # pragma: no cover - headless hosts
        log.debug("Cannot open a browser", exc_info=True)


async def serve(
    settings: Settings,
    *,
    open: bool = True,
    env_file: str | Path = ".env",
) -> None:
    """Serve the panel and run the collector until interrupted."""
    state = PanelState(settings, env_file=Path(env_file))
    collector = Collector(settings, state)
    app = create_app(settings, state, collector.trigger)

    url = panel_url(settings)
    log.info("Panel on %s", url)
    log.info(
        "Subscriptions on %s, interval %ds, backend %s",
        url.rstrip("/"),
        settings.interval,
        settings.backend,
    )

    config = uvicorn.Config(
        app,
        host=settings.sub_host,
        port=settings.sub_port,
        log_config=None,  # keep the CLI logging format
        access_log=False,
        loop="asyncio",
        http="h11",
        lifespan="off",
        timeout_graceful_shutdown=3,
    )
    server = uvicorn.Server(config)

    collector_task = asyncio.create_task(collector.loop(), name="collector")
    if open:
        asyncio.create_task(_open_browser(url), name="browser")  # noqa: RUF006

    try:
        await server.serve()
    finally:
        collector_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await collector_task
        await collector.shutdown()
