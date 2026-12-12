"""Settings backed by pydantic-settings (servers, Docker, development).

Termux installs without pydantic; see ``config_lite.py`` and the selector in
``config.py``.
"""

from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict

from .config_common import DEFAULT_SOURCE, parse_list, parse_sources

DEFAULT_SERVICE_URLS = "https://telegram.org/,https://youtube.com/"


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
    probe_sample: int = 300  # 0 = all; N = previously alive + random fill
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

    # Service checks through the tunnel (needs an Xray core)
    service_check_enabled: bool = False
    service_check_urls: str = DEFAULT_SERVICE_URLS
    service_check_timeout: float = 10.0
    service_check_concurrency: int = 4
    service_check_sample: int = 10  # fastest N alive servers are checked
    xray_binary: str = ""  # empty = PATH, data/bin, or download

    # Subscriptions
    data_dir: str = "data"
    sub_host: str = "0.0.0.0"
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
        return parse_sources(self.sources)

    @property
    def service_check_targets(self) -> list[str]:
        return parse_list(self.service_check_urls)
