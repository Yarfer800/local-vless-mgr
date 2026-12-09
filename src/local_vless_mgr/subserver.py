from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path

from aiohttp import web

from . import __version__
from .config import Settings

log = logging.getLogger(__name__)

INDEX = """vless-mgr subscription server

  /sub        sing-box JSON (url-test balancer)
  /sub.json   same as /sub
  /sub.txt    plain text, all alive configs
  /best       plain text, fastest configs
"""

ROUTES: dict[str, tuple[str, str]] = {
    "/sub": ("sub.json", "application/json; charset=utf-8"),
    "/sub.json": ("sub.json", "application/json; charset=utf-8"),
    "/sub.txt": ("configs.txt", "text/plain; charset=utf-8"),
    "/configs.txt": ("configs.txt", "text/plain; charset=utf-8"),
    "/best": ("best.txt", "text/plain; charset=utf-8"),
    "/best.txt": ("best.txt", "text/plain; charset=utf-8"),
}


def create_app(data_dir: str | Path = "data") -> web.Application:
    root = Path(data_dir)

    async def index(_request: web.Request) -> web.Response:
        return web.Response(text=INDEX, content_type="text/plain", charset="utf-8")

    async def serve(request: web.Request) -> web.Response:
        name, content_type = ROUTES[request.path]
        path = root / name
        try:
            text = await asyncio.to_thread(path.read_text, encoding="utf-8")
        except FileNotFoundError:
            # First collection cycle has not produced the file yet.
            raise web.HTTPServiceUnavailable(
                text="subscription is not generated yet, retry in a minute\n",
                content_type="text/plain",
                headers={"Retry-After": "60"},
            ) from None
        except OSError as exc:
            log.warning("Cannot read %s: %s", path, exc)
            raise web.HTTPServiceUnavailable(text="subscription unavailable\n") from exc

        return web.Response(
            text=text,
            content_type=content_type.split(";")[0],
            charset="utf-8",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    app = web.Application()
    app.router.add_get("/", index)
    for route in ROUTES:
        app.router.add_get(route, serve)
    return app


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local-vless-mgr-subserver",
        description="Serve generated VLESS subscriptions over HTTP",
    )
    parser.add_argument("--env", default=".env", help="Path to .env file (default: .env)")
    parser.add_argument("--host", default=None, help="Bind address (overrides SUB_HOST)")
    parser.add_argument("--port", type=int, default=None, help="Port (overrides SUB_PORT)")
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Directory with sub.json / configs.txt / best.txt (overrides DATA_DIR)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    settings = Settings(_env_file=args.env)

    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    host = args.host or settings.sub_host
    port = args.port or settings.sub_port
    data_dir = args.data_dir or settings.data_dir

    log.info("Serving subscriptions from %s on %s:%d", data_dir, host, port)
    web.run_app(create_app(data_dir), host=host, port=port, print=None)


if __name__ == "__main__":
    main()
