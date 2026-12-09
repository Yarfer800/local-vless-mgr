from __future__ import annotations

import json

from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_SOURCE = (
    "https://raw.githubusercontent.com/Epodonios/v2ray-configs/refs/heads/main/All_Configs_Sub.txt"
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_file_ignore_empty=True,
        extra="ignore",
    )

    # Sources — direct TXT file URLs with vless:// links
    # Can be set via SOURCES in .env (comma-separated or JSON array)
    sources: str = DEFAULT_SOURCE

    backend: str = "json"  # json | marzban | xray | all

    # Probing
    probe_timeout: float = 5.0
    probe_concurrency: int = 20
    probe_sample: int = 300  # 0 = all; N = previously-alive + random N
    max_latency_ms: int = 1000  # alive servers slower than this are dropped

    # Marzban
    marzban_url: str = ""
    marzban_username: str = ""
    marzban_password: str = ""
    marzban_timeout: float = 20.0
    marzban_inbound_port: int = 0  # 0 = auto-pick a free port
    marzban_inbound_port_range: str = "20000-20100"
    marzban_restart_delay: float = 3.0
    inbound_remark_prefix: str = "[VLS-MGR]"

    # GeoIP
    geoip_enabled: bool = True
    geoip_url: str = "http://ip-api.com/batch"
    geoip_timeout: float = 15.0

    # Subscriptions
    data_dir: str = "data"
    sub_port: int = 8080
    sub_inbound_port: int = 2080  # local mixed inbound in the sing-box feed
    sub_insecure: bool = True  # allow invalid certs in the sing-box feed
    best_count: int = 10

    # Monitoring
    interval: int = 3600

    # State
    state_file: str = "data/state.json"

    # Logging
    log_level: str = "INFO"

    @property
    def source_urls(self) -> list[str]:
        """Parse sources string into a list of URLs."""
        v = self.sources.strip()
        if not v:
            return []
        if v.startswith("[") and v.endswith("]"):
            try:
                parsed = json.loads(v)
                if isinstance(parsed, list):
                    return [str(s).strip() for s in parsed if str(s).strip()]
            except json.JSONDecodeError:
                pass
        return [s.strip() for s in v.split(",") if s.strip()]
