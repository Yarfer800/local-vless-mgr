# Termux launcher for vless-mgr — design

Date: 2026-12-09
Status: approved

## Goal

Run the collector on an Android phone through Termux, together with a
localhost-only subscription server, so that v2rayNG/Hiddify can subscribe to
`http://127.0.0.1:8080/sub.txt` on the same device.

Non-goals: Marzban, MySQL, Docker, push notifications, an APK. The collector
must keep working unchanged on servers (`BACKEND=marzban`, Docker).

## Constraints

- Termux ships Python 3.12 → `requires-python` must become `>=3.12`.
- `pydantic-core` has no Android wheels and needs Rust. Building it on a phone
  costs 10–20 minutes and often fails on memory. `aiohttp` builds quickly with
  `clang`.
- `uv_build` wheels are not available for the Termux platform tag, so
  `pip install -e .` is not reliable there.
- Android Doze kills long-running processes; a wake-lock is required and the
  user must exempt Termux from battery optimisation.

## Decisions

1. **Optional pydantic.** Base dependencies become `aiohttp` + `python-dotenv`;
   `pydantic`/`pydantic-settings` move to the `server` extra. The Docker image
   installs `--extra server`, the dev group keeps them for tests, Termux
   installs base only.
2. **Config selector.** `config.py` exports `Settings` from `config_pydantic.py`
   when pydantic is importable, otherwise from `config_lite.py`
   (`VLESS_MGR_CONFIG=lite` forces the fallback). Both share one source of
   truth for the source-URL parser (`config_common.py`); a parity test asserts
   identical field names and defaults.
3. **No package install in Termux.** `termux/install.sh` creates `.venv`,
   installs `termux/requirements.txt` (aiohttp + python-dotenv), and the
   launcher runs the code from the checkout with `PYTHONPATH=src`.
4. **`SUB_HOST` setting.** New `sub_host` (default `0.0.0.0`); Termux sets it to
   `127.0.0.1`. `subserver` reads `Settings` instead of raw `os.getenv`, and
   gains `--env/--host/--port/--data-dir` flags.
5. **Supervision without systemd.** `termux/run.sh` starts the collector and the
   subscription server with `nohup`, stores PIDs in `data/*.pid`, logs to
   `data/logs/*.log`, and uses `termux-wake-lock` when available:
   `start [all|subs|collector]`, `stop`, `restart`, `status`, `logs`, `once`.
6. **Phone defaults** in `termux/termux.env.example`: `BACKEND=json`,
   `PROBE_SAMPLE=30`, `PROBE_CONCURRENCY=8`, `INTERVAL=7200`,
   `MAX_LATENCY_MS=1500`, `SUB_HOST=127.0.0.1`, `DATA_DIR=<repo>/data`.

## Components

```
termux/
├── install.sh           # pkg install python clang, venv, pip deps, env file
├── run.sh               # start/stop/status/logs/once (nohup + pid files)
├── termux.env.example   # phone-tuned settings
├── requirements.txt     # aiohttp + python-dotenv (no Rust)
└── README.md            # step-by-step instructions (English)

src/local_vless_mgr/
├── config.py            # selects pydantic or lite implementation
├── config_pydantic.py   # pydantic Settings (server/Docker)
├── config_lite.py       # stdlib Settings fallback (Termux)
├── config_common.py     # DEFAULT_SOURCE + parse_sources
└── subserver.py         # Settings-driven, argparse flags
```

## Data flow

`termux/run.sh start` → wake-lock → collector daemon (`--env termux/termux.env`,
`INTERVAL=7200`) writes `data/{configs,best,sub}.{txt,json}` + `data/state.json`
→ sub-server (`SUB_HOST=127.0.0.1:8080`) serves those files →
v2rayNG subscribes to `http://127.0.0.1:8080/sub.txt`.

## Error handling

- `install.sh`: fails fast on a missing `python`/`pkg`, prints the manual
  command to retry; never deletes an existing `.venv` or env file.
- `run.sh`: refuses to start twice (live PID check), reports stale PID files,
  `status` exits non-zero when nothing runs, `stop` escalates TERM → KILL.
- `subserver`: keeps answering `503 + Retry-After` until the first cycle writes
  the files; binding to `127.0.0.1` means the feed is not exposed to the LAN.

## Testing

- `tests/test_config.py`: lite/pydantic parity (names, defaults), env + env-file
  precedence, type coercion, JSON/comma source parsing, forced lite selection.
- `tests/test_subserver.py`: `main()` honours `SUB_HOST`/`SUB_PORT` and the CLI
  flags (fake `web.run_app`).
- Manual smoke on Linux: `termux/run.sh start subs` → `curl 127.0.0.1:8080` →
  `run.sh status` → `run.sh stop` (the collector is not started in this mode).
- Python 3.12 compatibility: run the suite in a 3.12 venv.

## Risks

- Building `aiohttp` on Termux needs `clang`; if pip tries to compile other
  packages, install the pure-Python wheels only (already satisfied).
- Doze/battery savers may still kill Termux: documented mitigation
  (wake-lock + disable battery optimisation + keep the notification).
- ip-api over mobile data with 30 servers per cycle stays within the free tier.
