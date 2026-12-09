from __future__ import annotations

import asyncio
import logging

import aiohttp

from .models import VlessConfig
from .parser import parse_lines

log = logging.getLogger(__name__)

MAX_SOURCE_BYTES = 32 * 1024 * 1024


async def fetch_url(
    session: aiohttp.ClientSession,
    url: str,
    timeout: float = 30,
) -> list[str]:
    """Fetch a single URL and return its non-empty lines."""
    try:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=timeout)) as resp:
            resp.raise_for_status()
            raw = await resp.content.read(MAX_SOURCE_BYTES + 1)
            charset = resp.charset or "utf-8"
    except Exception as exc:
        raise RuntimeError(f"Failed to fetch {url}: {exc}") from exc

    if len(raw) > MAX_SOURCE_BYTES:
        raise RuntimeError(f"Source {url} exceeds {MAX_SOURCE_BYTES} bytes")

    text = raw.decode(charset, errors="replace")
    return [line.strip() for line in text.splitlines() if line.strip()]


async def fetch_configs(
    urls: list[str],
    timeout: float = 30,
    concurrency: int = 5,
) -> tuple[list[VlessConfig], list[str]]:
    """
    Fetch multiple TXT URLs concurrently and parse all VLESS configs.

    Returns ``(configs, errors)``; duplicates are removed, order preserved.
    """
    if not urls:
        return [], []

    connector = aiohttp.TCPConnector(limit=max(1, min(concurrency, len(urls))))
    timeout_cfg = aiohttp.ClientTimeout(total=timeout + 5)
    async with aiohttp.ClientSession(connector=connector, timeout=timeout_cfg) as session:
        tasks = [fetch_url(session, url, timeout) for url in urls]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    all_lines: list[str] = []
    errors: list[str] = []
    for result in results:
        if isinstance(result, BaseException):
            errors.append(str(result))
        else:
            all_lines.extend(result)

    return parse_lines(all_lines), errors
