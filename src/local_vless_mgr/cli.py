from __future__ import annotations

import argparse
import asyncio
import ipaddress
import logging
import os
import re
import socket
import subprocess
import sys

from . import __version__
from .config import Settings
from .monitor import run_daemon, run_once

ANSI_RE = re.compile(r"\033\[[0-9;]*m")


class C:
    CYAN = "\033[36m"
    YELLOW = "\033[33m"
    GREEN = "\033[32m"
    BLUE = "\033[34m"
    DIM = "\033[2m"
    BOLD = "\033[1m"
    RESET = "\033[0m"


def _strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def _no_color() -> bool:
    """True when NO_COLOR is set to a non-empty value (https://no-color.org)."""
    return bool(os.environ.get("NO_COLOR"))


def _width(text: str) -> int:
    """Visible width (emoji count as one cell for box drawing purposes)."""
    return len(_strip_ansi(text))


def _get_local_ips() -> list[str]:
    """Detect usable local IPv4 addresses of this machine."""
    ips: set[str] = set()

    try:
        out = subprocess.run(
            ["hostname", "-I"],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
        if out.returncode == 0:
            for raw in out.stdout.split():
                ips.add(raw.strip())
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(str(info[4][0]))
    except (socket.gaierror, OSError):
        pass

    usable: list[str] = []
    for raw in ips:
        try:
            ip = ipaddress.IPv4Address(raw)
        except ValueError:
            continue
        if ip.is_loopback or ip.is_link_local:
            continue
        usable.append(str(ip))
    return sorted(usable)


def show_banner(settings: Settings, panel: str | None = None) -> None:
    """Pretty startup banner (pure Python, no rich)."""
    width = 62
    inner = width - 2
    lines: list[str] = []
    add = lines.append

    mode = "panel" if panel else "collector"
    add(f"{C.BOLD}{C.CYAN}vless-mgr — {mode}{C.RESET}")
    add("")

    if panel:
        add(f"{C.YELLOW}Web panel:{C.RESET}")
        add(f"  {C.CYAN}🖥  {panel}{C.RESET}")
        add("")

    add(f"{C.YELLOW}Subscriptions:{C.RESET}")
    for host in ["localhost", *_get_local_ips()[:3]]:
        base = f"http://{host}:{settings.sub_port}"
        add(f"  {C.CYAN}🔗  {base}/sub        (sing-box JSON){C.RESET}")
        add(f"  {C.CYAN}🔗  {base}/sub.txt    (plain text){C.RESET}")
        add(f"  {C.CYAN}🔗  {base}/best       (top-{settings.best_count}){C.RESET}")
    add("")

    if settings.marzban_url and settings.backend in ("marzban", "all"):
        add(f"{C.YELLOW}Marzban panel:{C.RESET}")
        add(f"  {C.CYAN}🔗  {settings.marzban_url.rstrip('/')}{C.RESET}")
        add("")

    add(f"{C.BLUE}Configuration:{C.RESET}")
    add(f"  {C.DIM}Backend:{C.RESET}      {settings.backend}")
    add(f"  {C.DIM}Sources:{C.RESET}      {len(settings.source_urls)}")
    add(f"  {C.DIM}Interval:{C.RESET}     {settings.interval}s")
    add(f"  {C.DIM}Timeout:{C.RESET}      {settings.probe_timeout}s")
    add(f"  {C.DIM}Concurrency:{C.RESET}  {settings.probe_concurrency}")
    add("")
    add(f"{C.DIM}Ctrl+C to stop{C.RESET}")

    top = f"╭{'─' * inner}╮"
    bot = f"╰{'─' * inner}╯"

    rendered = ["", f"{C.GREEN}{top}{C.RESET}"]
    for line in lines:
        pad = max(inner - _width(line) - 1, 0)
        rendered.append(f"{C.GREEN}│{C.RESET} {line}{' ' * pad}{C.GREEN}│{C.RESET}")
    rendered.append(f"{C.GREEN}{bot}{C.RESET}")
    rendered.append("")
    text = "\n".join(rendered) + "\n"
    if _no_color():
        text = _strip_ansi(text)
    out = sys.stderr
    out.write(text)
    out.flush()


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="local-vless-mgr",
        description="VLESS config collector — fetch, probe, and publish subscriptions",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--web",
        "-w",
        action="store_true",
        help="Web panel + subscriptions + collector loop (default)",
    )
    mode.add_argument(
        "--daemon",
        "-d",
        action="store_true",
        help="Run in daemon mode (loop every INTERVAL seconds, no web server)",
    )
    mode.add_argument(
        "--once",
        action="store_true",
        help="Run one cycle and exit",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Do not open the panel in a browser",
    )
    parser.add_argument("--host", default=None, help="Bind address (overrides SUB_HOST)")
    parser.add_argument("--port", type=int, default=None, help="Port (overrides SUB_PORT)")
    parser.add_argument(
        "--env",
        default=".env",
        help="Path to .env file (default: .env)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def _load_webapp():
    """Import the FastAPI runtime lazily: it is an optional 'server' extra."""
    try:
        from . import webapp
    except ImportError as exc:  # pragma: no cover - exercised on Termux
        print(
            "Error: the web panel needs fastapi + uvicorn (the 'server' extra).\n"
            "  install: uv sync --extra server\n"
            "  or run the collector headless: local-vless-mgr --once | --daemon",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    return webapp


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    settings = Settings(_env_file=args.env)
    if args.host:
        settings.sub_host = args.host
    if args.port:
        settings.sub_port = args.port
    setup_logging(settings.log_level)

    panel = None
    webapp = None
    if not args.once and not args.daemon:
        webapp = _load_webapp()
        panel = webapp.panel_url(settings)

    show_banner(settings, panel)

    try:
        if args.once:
            asyncio.run(run_once(settings))
        elif args.daemon:
            asyncio.run(run_daemon(settings))
        else:
            asyncio.run(
                webapp.serve(settings, open=not args.no_open, env_file=args.env)
            )
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)


if __name__ == "__main__":
    main()
