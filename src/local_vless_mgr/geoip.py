from __future__ import annotations

import ipaddress
import logging

import aiohttp

from .models import VlessConfig

log = logging.getLogger(__name__)

# ip-api.com free tier: max 100 queries per batch request, ~15 req/min.
BATCH_SIZE = 100


def _is_public(address: str) -> bool:
    try:
        return ipaddress.ip_address(address.strip("[]")).is_global
    except ValueError:
        return True  # hostname — let the API decide


async def enrich_countries(
    configs: list[VlessConfig],
    *,
    url: str = "http://ip-api.com/batch",
    timeout: float = 15.0,
    batch_size: int = BATCH_SIZE,
) -> int:
    """Fill ``country``/``country_code`` in place. Returns resolved config count.

    Only display fields are touched: identity (``cfg.key``) and ``cfg.remark``
    stay stable so dictionary keys and URIs cannot drift.
    """
    by_address: dict[str, list[VlessConfig]] = {}
    for cfg in configs:
        if _is_public(cfg.address):
            by_address.setdefault(cfg.address.strip("[]"), []).append(cfg)
    if not by_address:
        return 0

    addresses = list(by_address)
    resolved = 0
    log.info("Resolving %d address(es) via %s...", len(addresses), url)

    timeout_cfg = aiohttp.ClientTimeout(total=timeout)
    async with aiohttp.ClientSession(timeout=timeout_cfg) as session:
        for start in range(0, len(addresses), batch_size):
            chunk = addresses[start:start + batch_size]
            payload = [{"query": ip} for ip in chunk]
            try:
                async with session.post(url, json=payload) as resp:
                    if resp.status != 200:
                        log.warning("GeoIP HTTP %s for %d address(es)", resp.status, len(chunk))
                        continue
                    data = await resp.json(content_type=None)
            except (TimeoutError, aiohttp.ClientError, ValueError) as exc:
                log.warning("GeoIP batch failed: %s", exc)
                continue

            if not isinstance(data, list):
                log.warning("GeoIP returned unexpected payload: %r", type(data))
                continue

            for item in data:
                if not isinstance(item, dict) or item.get("status") != "success":
                    continue
                ip = item.get("query")
                targets = by_address.get(ip, [])
                for cfg in targets:
                    cfg.country_code = item.get("countryCode") or None
                    cfg.country = item.get("country") or None
                    resolved += 1

    log.info("GeoIP resolved %d/%d config(s)", resolved, sum(len(v) for v in by_address.values()))
    return resolved
