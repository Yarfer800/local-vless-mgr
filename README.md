# vless-mgr

Free VLESS configs in, working subscriptions out.

```
TXT sources (URL) → parse vless:// → probe (TCP + TLS) → GeoIP → subscriptions + backend
```

One process serves everything: the **web panel** at `http://localhost:8080/`,
the subscription files, and the collector loop behind them.

---

## What it does

Every hour (configurable) the collector:

1. Downloads TXT files containing `vless://` links
2. Parses them (uuid, host, port, TLS / Reality / WS / gRPC / HTTP, flow)
3. Probes each server: DNS → TCP connect → TLS handshake (for `security=tls`)
4. Drops dead and slow servers (default: slower than 1000 ms)
5. Resolves country flags through ip-api.com (batches of 100)
6. Writes `configs.txt`, `best.txt`, `sub.json`
7. Publishes the result to the configured backend

Servers that were alive in the previous cycle are always re-probed first, so the
published list does not churn between runs.

---

## Quick start (Docker)

```bash
git clone <repo> && cd vless-mgr
cp .env.example .env      # optional: tune BACKEND / SOURCES
./run.sh                  # build + start, then prints the URLs
```

Windows: `run.bat`

The stack now runs as **one** container: the panel at
`http://localhost:8080/`, the subscriptions next to it, the collector loop in
the same process. The panel shows what the last cycle found, the live servers
with latency, and has a **Collect now** button that starts a cycle without
waiting for `INTERVAL`.

Create the Marzban admin user once:

```bash
./run.sh marzban-admin    # Windows: run.bat marzban-admin
```

Default panel credentials: `admin` / `admin` (see `MARZBAN_PASSWORD`).

### Launcher commands

`./run.sh` (Linux/macOS) and `run.bat` (Windows) are thin wrappers around
`docker compose`. They create `.env` from `.env.example` and `data/` on first
use, then just proxy the command.

| Command | What it does |
|---|---|
| `./run.sh` | `docker compose up -d --build`, then prints panel + subscription URLs |
| `./run.sh once` | run one collection cycle in a throwaway container and exit |
| `./run.sh logs` | follow collector logs (`logs -f --tail=100`) |
| `./run.sh status` | show container status (`docker compose ps`) |
| `./run.sh restart` | rebuild and recreate the stack (`--force-recreate`) |
| `./run.sh down` | stop and remove the stack |
| `./run.sh pull` | pull base images |
| `./run.sh marzban-admin` | create the Marzban admin user inside the container |
| `./run.sh help` | usage |

Extra arguments are passed to compose, e.g. `./run.sh logs marzban` or
`./run.sh down -v`.

Requirements: Docker Engine + Docker Compose v2 (`docker compose`).
The scripts exit with a clear message if Docker is missing or the daemon is down.
Bind mounts are labelled `:z`, so the stack works on SELinux hosts (Fedora/RHEL)
without manual relabelling.

---

## Android (Termux)

The collector can also run **on the phone**, next to a localhost-only
subscription server, so v2rayNG/Hiddify subscribe to
`http://127.0.0.1:8080/sub.txt`. No Docker, no Marzban: `BACKEND=json` only.

```bash
pkg install git
git clone https://github.com/Yarfer800/local-vless-mgr ~/vless-mgr
cd ~/vless-mgr
bash termux/install.sh
bash termux/run.sh start
bash termux/run.sh status
```

`termux/run.sh` also supports `stop`, `restart`, `once`, `logs` and
`start [all|subs|collector]`. Full guide, phone-tuned defaults, wake-lock and
troubleshooting: **[termux/README.md](termux/README.md)**.

Termux ships Python 3.12 and cannot build `pydantic-core` (Rust) reliably, so
`pydantic`, `fastapi` and `uvicorn` live in the optional `server` extra: the
Docker image and local dev use it, Termux installs only `aiohttp` +
`python-dotenv` and falls back to a stdlib settings implementation
(`config_lite.py`, parity-tested against the pydantic one). Force the fallback
with `VLESS_MGR_CONFIG=lite`.

The web panel needs the `server` extra, so Termux stays panel-less and keeps
using the aiohttp subscription server (`local_vless_mgr.subserver`).

---

## Web panel

```
http://localhost:8080/
```

`local-vless-mgr` with no arguments starts the panel on `SUB_HOST:SUB_PORT`,
opens the browser (`--no-open` disables that) and runs the collector loop in
the background — no separate collector process or `--daemon` flag needed.

What it shows and does:

| | |
|---|---|
| Status | running / idle, cycle counter, last run time, countdown to the next cycle |
| Totals | found / alive / dead-slow / published in the last cycle |
| Servers | live servers sorted by latency: name, `host:port`, TLS/Reality + transport chips, one-click URI copy |
| Subscriptions | copy/open links for `/sub`, `/sub.json`, `/sub.txt`, `/best` |
| Errors | fetch and probe errors of the last cycle |

**Collect now** (`POST /api/run`) starts a cycle immediately. Cycles are
serialised by a lock, so a manual run never overlaps with the scheduled one;
pressing the button twice returns `409` instead of queueing a duplicate.

The JSON API is intentionally tiny:

| Endpoint | Returns |
|---|---|
| `GET /api/status` | totals, timings, errors, subscription list |
| `GET /api/servers` | parsed `configs.txt` rows with latency and URI |
| `POST /api/run` | `202 {"started": true}` or `409` when a cycle is already running |

Headless modes stay available: `--once` (single cycle) and `--daemon` (loop
only, no HTTP at all).

## Service checks through the tunnel

An open TCP port does not prove that a config works: a wrong uuid, a broken
Reality key or a server that silently drops traffic all pass the TCP probe.
With `SERVICE_CHECK_ENABLED=true` the collector therefore loads the config into
a real **Xray core** as the only outbound and requests the configured URLs
through it:

```text
fastest N alive configs → xray run -c <generated config> → HTTP inbound on 127.0.0.1
                                                          ↓
                                        GET https://telegram.org/ (through the tunnel)
```

* Every request goes through the tunnel. There is no direct fallback: if the
  core cannot start, the check fails and says why.
* Results are written to `data/service_checks.json` and shown in the panel as
  per-site chips (`telegram.org ✓ 240ms`), together with the tunnel error.
* **They do not change the subscription.** A blocked site on one server must
  not remove an otherwise working config; `403`/`429` is a refusal, not proof
  that the tunnel is dead.
* Configs the core refuses to load at all (VLESS without TLS/Reality, Reality
  without `pbk`) are skipped as untestable — current Xray rejects them during
  config parsing, before any traffic is sent.
* The core is looked up in `XRAY_BINARY`, then `xray` in `PATH`, then
  `DATA_DIR/bin`, and only then downloaded from the official
  [XTLS/Xray-core](https://github.com/XTLS/Xray-core) release. Pin it with
  `XRAY_BINARY` if you prefer to control the binary yourself.

The same settings are editable from the panel (*Service checks* card): the
values are validated, written back into the `.env` the process was started
with and applied to the next cycle without a restart.

> Downloading the core and querying third-party sites costs traffic and time;
> that is why the checks are opt-in and limited to the fastest
> `SERVICE_CHECK_SAMPLE` configs.

### Subscription endpoints

Served by the same process (port `8080` by default):

| URL | Format | For |
|---|---|---|
| `http://localhost:8080/` | **Web panel** | status, servers, manual cycle |
| `http://localhost:8080/sub` | **sing-box JSON** | sing-box / Hiddify: every server plus a `urltest` balancer named `🇺🇳 Best` |
| `http://localhost:8080/sub.json` | same | clients that require an explicit `.json` path |
| `http://localhost:8080/sub.txt` | Plain text | v2rayNG, Nekobox, V2Box, Streisand, anything else |
| `http://localhost:8080/best` | Plain text | fastest 10 configs |
| `http://localhost:8000` | Web UI | Marzban panel |

Until the first collection cycle finishes, files do not exist and the server
answers `503` with `Retry-After: 60` (instead of an empty reply). Files are
written atomically (`tmp` + `rename`), so a client can never fetch a truncated
subscription.

### How balancing works

**`/sub` (sing-box).** A complete config is generated:

```json
{
  "inbounds": [{ "type": "mixed", "tag": "mixed-in", "listen": "127.0.0.1", "listen_port": 2080 }],
  "outbounds": [
    { "type": "vless", "tag": "V01", "...": "..." },
    { "type": "urltest", "tag": "🇺🇳 Best", "outbounds": ["V01", "V02"], "interval": "1m" },
    { "type": "direct", "tag": "direct" }
  ],
  "route": { "final": "🇺🇳 Best" }
}
```

Reality servers get a `tls.reality` block (`public_key` + `short_id`) plus
`utls`; TLS servers get `tls` with `server_name` and fingerprint. Servers using
`kcp`/`quic` transports (removed from current sing-box) and Reality servers
without `pbk` are skipped in this feed but stay in the text subscriptions.

**Marzban.** Alive servers do **not** become users with foreign uuids. They are
installed as Xray `outbounds`, and next to them the collector creates:

* an inbound `vless-auto` on a free port from `MARZBAN_INBOUND_PORT_RANGE`;
* `balancers: [{ tag: "vls-mgr", selector: ["vls-mgr-"], strategy: { type: "leastPing" } }]`;
* a routing rule `inboundTag: ["vless-auto"] → balancerTag: "vls-mgr"`;
* an `observatory` block to measure latency.

Marzban users are clients of **our** inbound, so their traffic actually leaves
through the selected live server. The core config is only PUT and restarted when
it changes; users are upserted idempotently (deterministic uuid) and users of
servers that disappeared are pruned automatically.

> The inbound port must be reachable from the outside: compose publishes
> `MARZBAN_INBOUND_PORT_RANGE` (default `20000-20100`).

---

## Configuration

Everything is read from `.env` / environment variables — see `.env.example`.

| Variable | Default | Description |
|---|---|---|
| `SOURCES` | built-in feed | TXT URLs with configs, comma-separated or a JSON array |
| `BACKEND` | `json` | `json` \| `marzban` \| `xray` \| `all` |
| `PROBE_TIMEOUT` | `5` | per-server DNS/TCP/TLS timeout, seconds |
| `PROBE_CONCURRENCY` | `20` | parallel probes |
| `PROBE_SAMPLE` | `300` | `0` = probe everything; `N` = previously alive + random fill up to N |
| `MAX_LATENCY_MS` | `1000` | slower servers are not published |
| `GEOIP_ENABLED` | `true` | resolve country flags |
| `GEOIP_URL` | `http://ip-api.com/batch` | the free ip-api tier is HTTP-only |
| `DATA_DIR` | `data` | where subscriptions and state are written |
| `SERVICE_CHECK_ENABLED` | `false` | verify real traffic through each config (needs Xray) |
| `SERVICE_CHECK_URLS` | `telegram.org`, `youtube.com` | comma-separated URLs or a JSON array |
| `SERVICE_CHECK_TIMEOUT` | `10` | per-request timeout inside the tunnel, seconds |
| `SERVICE_CHECK_CONCURRENCY` | `4` | parallel cores |
| `SERVICE_CHECK_SAMPLE` | `10` | how many fastest alive configs are checked |
| `XRAY_BINARY` | — | path to an Xray core; empty = PATH → `DATA_DIR/bin` → download |
| `SUB_HOST` | `0.0.0.0` | bind address of the panel + subscriptions (`127.0.0.1` in Termux) |
| `SUB_PORT` | `8080` | `sub-server` port |
| `SUB_INBOUND_PORT` | `2080` | local mixed inbound inside the sing-box profile |
| `SUB_INSECURE` | `true` | allow invalid TLS certificates in the sing-box feed |
| `BEST_COUNT` | `10` | how many servers go into `best.txt` |
| `MARZBAN_URL` | — | required for `BACKEND=marzban` |
| `MARZBAN_USERNAME` / `MARZBAN_PASSWORD` | — | panel API credentials |
| `MARZBAN_TIMEOUT` | `20` | Marzban HTTP timeout, seconds |
| `MARZBAN_INBOUND_PORT` | `0` | `0` = pick the first free port from the range |
| `MARZBAN_INBOUND_PORT_RANGE` | `20000-20100` | port pool for auto-selection |
| `INBOUND_REMARK_PREFIX` | `[VLS-MGR]` | prefix for generated usernames |
| `INTERVAL` | `3600` | cycle period in `--daemon` mode |
| `STATE_FILE` | `data/state.json` | state persisted between cycles |
| `LOG_LEVEL` | `INFO` | log level |
| `NO_COLOR` | — | set to any non-empty value (e.g. `1`) for a plain-text startup banner without ANSI codes |

---

## Standalone binaries and container image

Prebuilt artifacts are published by the `release` workflow on every `v*` tag
(or manually via *Actions → release → Run workflow*):

| Asset | What it is |
|---|---|
| `vless-mgr-linux-x86_64` | collector, one file, no Python needed (~22 MB) |
| `vless-mgr-subserver-linux-x86_64` | subscription server, one file |
| `vless-mgr-windows-x86_64.exe` | collector for Windows |
| `vless-mgr-subserver-windows-x86_64.exe` | subscription server for Windows |

Binaries come from GitHub **Releases** (raw files are not what GitHub Packages
stores); the container image comes from **GitHub Packages** (ghcr.io):

```bash
docker pull ghcr.io/yarfer800/local-vless-mgr:latest
docker run --rm -v "$PWD/data:/app/data:z" -e BACKEND=json \
    ghcr.io/yarfer800/local-vless-mgr:latest --once
```

To use the published image instead of a local build, replace `build: .` with
`image: ghcr.io/yarfer800/local-vless-mgr:latest` in `docker-compose.yml`.

Standalone binaries read `.env` from the working directory and write to
`data/`, exactly like the Docker setup. Start the binary without arguments and
the panel opens in the default browser:

```bash
# Linux / macOS
chmod +x vless-mgr-linux-x86_64
./vless-mgr-linux-x86_64              # panel on http://localhost:8080/
./vless-mgr-linux-x86_64 --once       # one cycle, no HTTP
```

```bat
rem Windows
vless-mgr-windows-x86_64.exe
```

Options: `--no-open` (do not launch the browser), `--host` / `--port`
(override `SUB_HOST` / `SUB_PORT`), `--once`, `--daemon`.

Rebuild them yourself (PyInstaller cannot cross-compile — run it on the target
OS):

```bash
bash packaging/build.sh          # -> dist/vless-mgr, dist/vless-mgr-subserver
```

Note on Windows: the collector binary is unsigned, so SmartScreen may warn on
first launch; the `.env` file has to be UTF-8 without BOM.

---

## Local development (no Docker)

```bash
uv sync                          # venv + deps, including the dev group
uv run local-vless-mgr --once    # one cycle
uv run local-vless-mgr --daemon  # daemon, INTERVAL from .env
uv run local-vless-mgr           # panel + subscriptions + loop on :8080
uv run python -m local_vless_mgr.subserver   # aiohttp subscription server on :8080
uv run pytest                    # 125 tests
uv run ruff check .
```

`python main.py` also works from the repository root (a thin shim over the
package). Python 3.13 is used for Docker (`.python-version`, `Dockerfile`);
`requires-python` is `>=3.12` so the collector also runs on Termux.

### Layout

```
src/local_vless_mgr/
├── cli.py            # arguments, banner, logging
├── config.py         # Settings selector (pydantic or stdlib fallback)
├── config_pydantic.py# pydantic-settings implementation (servers, Docker)
├── config_lite.py    # stdlib .env reader for Termux (no Rust/pydantic)
├── config_common.py  # SOURCES parsing shared by both implementations
├── collector.py      # one cycle: fetch → probe → geoip → subscriptions → backend
├── monitor.py        # run_once / run_daemon
├── models.py         # VLESS models, percent-encoded to_uri, sing-box converters
├── parser.py         # vless:// → VlessConfig (IPv6, flow, reality, dedupe)
├── fetcher.py        # parallel TXT source download
├── prober.py         # DNS + TCP + TLS handshake, bounded worker pool
├── geoip.py          # ip-api.com batches of 100
├── subscription.py   # configs.txt / best.txt / sub.json
├── state.py          # stable sampling and cross-cycle state
├── subserver.py      # aiohttp subscription server (Termux / standalone)
├── webapp.py         # FastAPI runtime: panel + subscriptions + collector loop
├── panel.py          # panel router, JSON API, single-file HTML UI
├── service_check.py  # Xray core lookup/download, tunnel-level URL checks
├── utils.py          # atomic file writes
└── backends/
    ├── json_file.py
    ├── xray_outbound.py
    └── marzban.py

packaging/
├── build.sh            # PyInstaller build (per-OS, used by CI)
├── entry_collector.py  # frozen-entry point for the collector
└── entry_subserver.py  # frozen entry point for sub-server

termux/
├── install.sh          # Termux bootstrap (venv, aiohttp, env file)
├── run.sh              # start/stop/status/logs supervisor
├── termux.env.example  # phone-tuned defaults
└── README.md           # Android guide
```

---

## Limitations

* **Reality** is probed at the TCP level only: a correct handshake requires the
  reality client key, not a plain TLS session.
* **TLS probing** performs a real handshake with certificate verification
  disabled.
* `kcp`/`quic` transports are skipped in the sing-box feed (removed from
  sing-box) but kept in the text subscriptions.
* The free ip-api tier allows ≤100 IPs per request and ~15 requests/minute;
  beyond ~1500 alive servers a country may stay unresolved (no flag).
* `SUB_INSECURE=true` disables certificate checks in the sing-box feed, because
  most free servers use self-signed certificates.
* The panel has no authentication. It binds to `SUB_HOST` (default `0.0.0.0`),
  so anyone on the network can press **Collect now**; use `SUB_HOST=127.0.0.1`
  behind a reverse proxy if that matters.
* The panel needs the `server` extra (FastAPI + uvicorn); on Termux the
  collector and the aiohttp subscription server run without it.
* Service checks need an Xray core. The auto-download trusts the official
  GitHub release over HTTPS; set `XRAY_BINARY` to use your own build.
* A successful check means the tunnel delivered traffic to that URL at that
  moment. It is not a speed test and not a guarantee that Telegram or YouTube
  will work in the client — the app uses other endpoints and protocols.
