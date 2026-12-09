# vless-mgr on Android (Termux)

Run the collector and a **localhost-only** subscription server directly on the
phone, so v2rayNG / Hiddify can subscribe to `http://127.0.0.1:8080/sub.txt`.

```
Termux: collector (BACKEND=json) → data/configs.txt|best.txt|sub.json
        sub-server on 127.0.0.1:8080 → v2rayNG subscription
```

What you do **not** get: Marzban, MySQL and Docker. Those need a real server.
See the main [README](../README.md) for the Docker/Marzban setup.

---

## Requirements

- Termux installed **from F-Droid** (the Play Store build is outdated and
  broken). Optional: Termux:API app for the wake-lock.
- ~400 MB of storage, a few minutes of install time.
- No Rust and no pydantic: the installer pulls only `aiohttp` + `python-dotenv`,
  and the code falls back to a stdlib settings implementation
  (`src/local_vless_mgr/config_lite.py`). `pydantic` stays the default on
  servers and in Docker.

## Install

```bash
pkg install git
git clone https://github.com/Yarfer800/local-vless-mgr ~/vless-mgr
cd ~/vless-mgr
bash termux/install.sh
```

The installer:

1. runs `pkg install python clang libffi openssl` (build tools for `aiohttp`);
2. creates `.venv` and installs `termux/requirements.txt`;
3. writes `termux/termux.env` from `termux/termux.env.example` with absolute
   `DATA_DIR` / `STATE_FILE`;
4. verifies that the settings load.

Nothing is installed into the system Python, and no package is installed into
the venv (the code runs from the checkout via `PYTHONPATH=src`), which avoids
`uv_build` platform issues on Android.

## Run

```bash
bash termux/run.sh start          # collector + subscription server
bash termux/run.sh start subs     # only the subscription server
bash termux/run.sh start collector
bash termux/run.sh once           # one cycle in the foreground (watch it)
bash termux/run.sh status
bash termux/run.sh logs
bash termux/run.sh stop
bash termux/run.sh restart
```

Processes are started with `nohup`; PIDs go to `data/*.pid`, logs to
`data/logs/collector.log` and `data/logs/subserver.log`.

Then add the subscription in v2rayNG / Hiddify / NekoBox:

```
http://127.0.0.1:8080/sub.txt      plain text (all alive configs)
http://127.0.0.1:8080/best         plain text (fastest 10)
http://127.0.0.1:8080/sub          sing-box JSON (if your client reads it)
```

The server binds `127.0.0.1` only (`SUB_HOST`), so the feed is not exposed to
the local network.

## Keep it alive

Android will happily kill background work. Do all three:

1. `pkg install termux-api` + install the Termux:API app — `run.sh start`
   already calls `termux-wake-lock` when it is available;
2. Android settings → Apps → Termux → Battery → **Unrestricted**;
3. Keep the Termux notification (don't swipe it away).

## Settings

Edit `termux/termux.env` (same keys as `.env.example`). Phone-friendly defaults:

| Key | Value | Why |
|---|---|---|
| `BACKEND` | `json` | no Marzban on a phone |
| `PROBE_SAMPLE` | `30` | mobile data + battery |
| `PROBE_CONCURRENCY` | `8` | don't melt the radio |
| `INTERVAL` | `7200` | probe every 2 hours |
| `MAX_LATENCY_MS` | `1500` | mobile networks are slower |
| `SUB_HOST` | `127.0.0.1` | localhost only |
| `SUB_PORT` | `8080` | subscription port |

Useful knobs: raise `PROBE_SAMPLE` on Wi-Fi, lower `MAX_LATENCY_MS` if you want
fewer but faster servers, set `GEOIP_ENABLED=false` to save requests.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `pip install failed` while building `aiohttp` | `pkg install clang libffi openssl` and re-run `bash termux/install.sh` |
| `pkg install python` fails, no `python` | `pkg update && pkg install python` |
| `/sub.txt` returns `503` | the first collection cycle is still running — check `bash termux/run.sh logs` |
| `termux-wake-lock not found` | `pkg install termux-api` + install the Termux:API app (optional but recommended) |
| Processes die after a while | battery optimisation is still on for Termux |
| Config changes are ignored | `bash termux/run.sh restart` (the env file is read at start) |
| Something is broken | `rm -rf .venv && bash termux/install.sh` |

## Uninstall

```bash
bash termux/run.sh stop
cd ~ && rm -rf vless-mgr
```
