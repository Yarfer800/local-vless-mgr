from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from local_vless_mgr.models import (
    ProbeResult,
    SecurityType,
    StreamNetwork,
    StreamSettings,
    VlessConfig,
)


def make_config(
    *,
    uuid: str = "11111111-1111-1111-1111-111111111111",
    address: str = "example.com",
    port: int = 443,
    network: StreamNetwork = StreamNetwork.TCP,
    security: SecurityType = SecurityType.NONE,
    remark: str | None = None,
    **stream_kwargs: object,
) -> VlessConfig:
    stream = StreamSettings(network=network, security=security, **stream_kwargs)
    return VlessConfig(uuid=uuid, address=address, port=port, stream=stream, remark=remark)


@pytest.fixture
def config_factory():
    return make_config


def alive_map(*configs: VlessConfig) -> dict[str, tuple[VlessConfig, ProbeResult]]:
    return {
        cfg.key: (cfg, ProbeResult(alive=True, latency_ms=10.0 * idx))
        for idx, cfg in enumerate(configs, start=1)
    }


@pytest.fixture
def cert_paths(tmp_path: Path) -> tuple[Path, Path]:
    """Self-signed certificate for a local TLS server (openssl is required)."""
    cert = tmp_path / "cert.pem"
    key = tmp_path / "key.pem"
    try:
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(key), "-out", str(cert), "-days", "1",
                "-subj", "/CN=localhost",
            ],
            check=True,
            capture_output=True,
            timeout=60,
        )
    except (FileNotFoundError, subprocess.CalledProcessError) as exc:  # pragma: no cover
        pytest.skip(f"openssl unavailable: {exc}")
    return cert, key
