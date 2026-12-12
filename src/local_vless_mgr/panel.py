"""Web panel: FastAPI router with status, live servers and a manual cycle.

The same FastAPI application also serves the subscription endpoints (assembled
in ``webapp.py``), so ``local-vless-mgr`` runs the panel, the collector loop and
the subscriptions from a single process.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, FastAPI
from fastapi.responses import HTMLResponse, JSONResponse

from . import __version__
from .config import Settings
from .models import RunResult, VlessConfig
from .parser import parse_line
from .service_check import load_report
from .state import State, load_state
from .utils import read_text, update_env_values

Trigger = Callable[[], bool]

SUBSCRIPTIONS: list[tuple[str, str, str]] = [
    ("/sub", "sing-box JSON", "все серверы + балансировщик 🇺🇳 Best"),
    ("/sub.json", "sing-box JSON", "то же, для клиентов с явным .json"),
    ("/sub.txt", "Plain text", "v2rayNG, NekoBox, V2Box, Streisand"),
    ("/best", "Plain text", "самые быстрые"),
]


@dataclass(slots=True)
class PanelState:
    """Runtime state shared by the collector loop and the API handlers."""

    settings: Settings
    env_file: Path = Path(".env")
    started_at: float = field(default_factory=time.time)
    running: bool = False
    cycle_count: int = 0
    last_finished_at: float | None = None
    next_run_at: float | None = None
    last_result: RunResult | None = None
    last_error: str | None = None
    errors: list[str] = field(default_factory=list)

    @property
    def data_dir(self) -> Path:
        return Path(self.settings.data_dir)

    @property
    def report_path(self) -> Path:
        return self.data_dir / "service_checks.json"


def _iso(moment: float | None) -> str | None:
    if moment is None:
        return None
    return datetime.fromtimestamp(moment, tz=UTC).isoformat(timespec="seconds")


def status_payload(state: PanelState) -> dict:
    """Everything the panel header needs, cheap to build on every poll."""
    now = time.time()
    persisted = load_state(state.settings.state_file)
    result = state.last_result
    enabled = bool(state.settings.service_check_enabled)
    report = load_report(state.report_path) if enabled else {}
    reported = (report.get("results") or {}).values()

    return {
        "version": __version__,
        "running": state.running,
        "uptime": int(now - state.started_at),
        "cycle_count": state.cycle_count,
        "last_run": _iso(state.last_finished_at) or persisted.last_run,
        "next_run_in": (
            max(0, int(state.next_run_at - now)) if state.next_run_at is not None else None
        ),
        "interval": state.settings.interval,
        "backend": state.settings.backend,
        "sources": len(state.settings.source_urls),
        "totals": {
            "total": result.total if result else 0,
            "alive": result.alive if result else len(persisted.alive),
            "dead": result.dead if result else 0,
            "pushed": result.pushed if result else 0,
        },
        "errors": list(result.errors) if result else list(state.errors),
        "service_checks": {
            "enabled": enabled,
            "services": report.get("services") or state.settings.service_check_targets,
            "checked_at": report.get("checked_at"),
            "checked": result.checked if result else len(report.get("results") or {}),
            "ok": result.services_ok if result else sum(1 for item in reported if item.get("ok")),
        },
        "subscriptions": [
            {"path": path, "format": fmt, "note": note} for path, fmt, note in SUBSCRIPTIONS
        ],
    }


def _latency(remark: str | None) -> float | None:
    """Recover the latency that ``subscription._remark`` put into the label."""
    if not remark:
        return None
    marker = "⚡"
    start = remark.find(marker)
    if start == -1:
        return None
    digits = ""
    for char in remark[start + len(marker) :]:
        if not (char.isdigit() or char == "."):
            break
        digits += char
    try:
        return float(digits) if digits else None
    except ValueError:  # pragma: no cover - digits-only guard
        return None


def servers_payload(
    data_dir: Path,
    persisted: State | None = None,
    report: dict | None = None,
) -> dict:
    """Parse ``configs.txt`` back into structured rows for the table."""
    text = read_text(data_dir / "configs.txt") or ""
    known = persisted.alive if persisted is not None else {}
    tunnels = (report or {}).get("results") or {}

    servers: list[dict] = []
    for line in text.splitlines():
        cfg: VlessConfig | None = parse_line(line)
        if cfg is None:
            continue
        latency = known.get(cfg.key)
        tunnel = tunnels.get(cfg.key) or {}
        servers.append(
            {
                "name": cfg.remark or f"{cfg.address}:{cfg.port}",
                "address": cfg.address,
                "port": cfg.port,
                "network": cfg.stream.network.value,
                "security": cfg.stream.security.value,
                "latency_ms": latency if latency is not None else _latency(cfg.remark),
                "uri": cfg.to_uri(),
                "services": tunnel.get("services") or [],
                "tunnel_ok": tunnel.get("ok"),
                "tunnel_error": tunnel.get("error"),
            }
        )

    servers.sort(key=lambda row: row["latency_ms"] or 10**9)
    return {"count": len(servers), "servers": servers}


MAX_SERVICE_URLS = 10
MAX_TIMEOUT = 120.0


def settings_payload(state: PanelState) -> dict:
    return {
        "service_check_enabled": bool(state.settings.service_check_enabled),
        "service_check_urls": state.settings.service_check_targets,
        "service_check_timeout": float(state.settings.service_check_timeout),
        "env_file": str(state.env_file),
    }


def _clean_urls(raw: list) -> tuple[list[str], list[str]]:
    urls: list[str] = []
    errors: list[str] = []
    for item in raw:
        url = str(item).strip()
        if not url:
            continue
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            errors.append(f"Некорректный адрес (нужен http/https): {url}")
            continue
        urls.append(url)
    if len(urls) > MAX_SERVICE_URLS:
        errors.append(f"Слишком много адресов: максимум {MAX_SERVICE_URLS}")
    return urls, errors


def apply_settings(state: PanelState, data: dict) -> tuple[dict, list[str]]:
    """Validate the settings form, persist it to .env and apply it live."""
    errors: list[str] = []

    enabled = data.get("service_check_enabled", state.settings.service_check_enabled)
    if not isinstance(enabled, bool):
        errors.append("service_check_enabled должен быть true или false")
        enabled = bool(state.settings.service_check_enabled)

    raw_urls = data.get("service_check_urls")
    if raw_urls is None:
        urls = state.settings.service_check_targets
    elif isinstance(raw_urls, list):
        urls, url_errors = _clean_urls(raw_urls)
        errors.extend(url_errors)
    else:
        errors.append("service_check_urls должен быть списком адресов")
        urls = state.settings.service_check_targets

    raw_timeout = data.get("service_check_timeout", state.settings.service_check_timeout)
    try:
        timeout = float(raw_timeout)
    except (TypeError, ValueError):
        errors.append("service_check_timeout должен быть числом")
        timeout = float(state.settings.service_check_timeout)
    if not 1 <= timeout <= MAX_TIMEOUT:
        errors.append(f"service_check_timeout должен быть от 1 до {int(MAX_TIMEOUT)} секунд")

    if errors:
        return settings_payload(state), errors

    try:
        update_env_values(
            state.env_file,
            {
                "SERVICE_CHECK_ENABLED": "true" if enabled else "false",
                "SERVICE_CHECK_URLS": json.dumps(urls, ensure_ascii=False),
                "SERVICE_CHECK_TIMEOUT": f"{timeout:g}",
            },
        )
    except OSError as exc:
        return settings_payload(state), [f"Не удалось записать {state.env_file}: {exc}"]

    state.settings.service_check_enabled = enabled
    state.settings.service_check_urls = json.dumps(urls, ensure_ascii=False)
    state.settings.service_check_timeout = timeout
    return settings_payload(state), []


def build_router(state: PanelState, trigger: Trigger) -> APIRouter:
    """Panel UI + JSON API as a router; the handlers are sync on purpose.

    FastAPI runs ``def`` handlers in a threadpool, so file reads never block
    the event loop that keeps probing servers.
    """
    router = APIRouter()

    @router.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(INDEX_HTML, headers={"Cache-Control": "no-store"})

    @router.get("/api/status")
    def status() -> JSONResponse:
        return JSONResponse(status_payload(state))

    @router.get("/api/servers")
    def servers() -> JSONResponse:
        persisted = load_state(state.settings.state_file)
        report = load_report(state.report_path) if state.settings.service_check_enabled else {}
        payload = servers_payload(state.data_dir, persisted, report)
        payload["last_run"] = persisted.last_run
        payload["services"] = report.get("services") or []
        payload["checked_at"] = report.get("checked_at")
        return JSONResponse(payload)

    @router.get("/api/settings")
    def get_settings() -> JSONResponse:
        return JSONResponse(settings_payload(state))

    @router.post("/api/settings")
    def save_settings(payload: dict) -> JSONResponse:
        settings, errors = apply_settings(state, payload)
        return JSONResponse({"settings": settings, "errors": errors}, 400 if errors else 200)

    @router.post("/api/run")
    async def run_now() -> JSONResponse:
        if not trigger():
            return JSONResponse({"started": False, "reason": "cycle already running"}, 409)
        return JSONResponse({"started": True}, 202)

    return router


def create_panel_app(state: PanelState, trigger: Trigger) -> FastAPI:
    """Standalone panel app — handy for tests and for ``--panel-only`` runs."""
    app = FastAPI(title="vless-mgr", docs_url=None, redoc_url=None)
    app.include_router(build_router(state, trigger))
    return app


INDEX_HTML = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>vless-mgr — панель</title>
<style>
  :root {
    --bg: #0d1117; --card: #161b22; --line: #232b36; --text: #e6edf3;
    --dim: #8b949e; --accent: #2f81f7; --ok: #3fb950; --warn: #d29922; --err: #f85149;
    --mono: ui-monospace, SFMono-Regular, "SF Mono", Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; padding: 24px 20px 60px; background: var(--bg); color: var(--text);
    font: 15px/1.5 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  .wrap { max-width: 1100px; margin: 0 auto; }
  header { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; margin-bottom: 20px; }
  h1 { font-size: 20px; margin: 0 12px 0 0; letter-spacing: .2px; }
  h1 span { color: var(--dim); font-weight: 400; font-size: 13px; margin-left: 8px; }
  .badge {
    display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px; border-radius: 999px;
    font-size: 13px; background: #1f2630; color: var(--dim); border: 1px solid var(--line);
  }
  .badge.on { color: var(--ok); border-color: #1d3b28; background: #10241a; }
  .badge .dot { width: 8px; height: 8px; border-radius: 50%; background: currentColor; }
  .badge.on .dot { animation: pulse 1.4s ease-in-out infinite; }
  @keyframes pulse { 50% { opacity: .25; } }
  button, .btn {
    font: inherit; font-size: 14px; padding: 8px 14px; border-radius: 8px; cursor: pointer;
    border: 1px solid var(--line); background: #21262d; color: var(--text);
    text-decoration: none; display: inline-flex; align-items: center; gap: 6px;
    transition: background .15s, border-color .15s, opacity .15s;
  }
  button:hover, .btn:hover { background: #2b323b; border-color: #3d4652; }
  button.primary { background: var(--accent); border-color: var(--accent); color: #fff; font-weight: 600; }
  button.primary:hover { background: #4493f8; }
  button:disabled { opacity: .5; cursor: not-allowed; }
  .row { display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 12px; margin: 20px 0; }
  .card { background: var(--card); border: 1px solid var(--line); border-radius: 12px; padding: 14px 16px; }
  .card .label { color: var(--dim); font-size: 12px; text-transform: uppercase; letter-spacing: .6px; }
  .card .value { font-size: 26px; font-weight: 600; margin-top: 4px; font-variant-numeric: tabular-nums; }
  .card .value.ok { color: var(--ok); } .card .value.err { color: var(--err); }
  section { background: var(--card); border: 1px solid var(--line); border-radius: 12px; margin-bottom: 16px; }
  section > h2 { font-size: 14px; text-transform: uppercase; letter-spacing: .6px; color: var(--dim);
    margin: 0; padding: 14px 16px; border-bottom: 1px solid var(--line); }
  .subs { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 10px; padding: 14px 16px; }
  .sub { border: 1px solid var(--line); border-radius: 10px; padding: 10px 12px; background: #11161d; }
  .sub .path { font-family: var(--mono); font-size: 14px; color: var(--accent); }
  .sub .meta { color: var(--dim); font-size: 12px; margin-top: 2px; }
  .sub .row { margin-top: 8px; }
  .sub .row button, .sub .row .btn { padding: 4px 10px; font-size: 12px; }
  .errors { padding: 12px 16px; color: var(--err); font-family: var(--mono); font-size: 13px; white-space: pre-wrap; }
  .table-scroll { max-height: 58vh; overflow: auto; }
  table { width: 100%; border-collapse: collapse; font-size: 14px; }
  th, td { text-align: left; padding: 9px 14px; border-bottom: 1px solid var(--line); }
  th { position: sticky; top: 0; background: #121820; color: var(--dim); font-size: 12px;
    text-transform: uppercase; letter-spacing: .5px; font-weight: 500; z-index: 1; }
  tbody tr:hover { background: #1b222c; }
  td.num { font-variant-numeric: tabular-nums; color: var(--dim); width: 42px; }
  td.host { font-family: var(--mono); font-size: 13px; color: #c9d1d9; }
  .chip { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px;
    border: 1px solid var(--line); color: var(--dim); background: #11161d; margin-right: 4px; }
  .chip.reality { color: #d2a8ff; border-color: #3b2a52; }
  .chip.tls { color: #79c0ff; border-color: #1f3a52; }
  .svc { display: inline-flex; align-items: center; gap: 3px; padding: 1px 7px; border-radius: 999px;
    font-size: 11px; border: 1px solid var(--line); margin: 1px 3px 1px 0; background: #11161d; }
  .svc.ok { color: var(--ok); border-color: #1d3b28; background: #0f2318; }
  .svc.fail { color: var(--err); border-color: #3d1d1d; background: #241012; }
  .svc.unknown { color: var(--dim); }
  .svc.pending { color: var(--warn); border-color: #3d321d; background: #241f10; }
  .settings { padding: 14px 16px; display: grid; gap: 12px; }
  .settings label.field { display: grid; gap: 5px; font-size: 13px; color: var(--dim); }
  .settings input[type="number"], .settings textarea {
    font: inherit; font-size: 13px; color: var(--text); background: #11161d;
    border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; width: 100%;
  }
  .settings textarea { min-height: 76px; resize: vertical; font-family: var(--mono); }
  .settings input[type="number"] { max-width: 140px; }
  .switch { display: inline-flex; align-items: center; gap: 8px; font-size: 14px; color: var(--text); }
  .switch input { width: 16px; height: 16px; accent-color: var(--accent); }
  .hint { color: var(--dim); font-size: 12px; }
  .settings .row { align-items: flex-end; }
  .lat { font-variant-numeric: tabular-nums; font-weight: 600; }
  .lat.fast { color: var(--ok); } .lat.mid { color: var(--warn); } .lat.slow { color: var(--err); }
  .muted { color: var(--dim); }
  .empty { padding: 28px 16px; text-align: center; color: var(--dim); }
  #toast {
    position: fixed; left: 50%; bottom: 24px; transform: translate(-50%, 20px); opacity: 0;
    background: #1f6feb; color: #fff; padding: 9px 18px; border-radius: 999px; font-size: 14px;
    transition: opacity .2s, transform .2s; pointer-events: none;
  }
  #toast.show { opacity: 1; transform: translate(-50%, 0); }
  footer { color: var(--dim); font-size: 12px; text-align: center; margin-top: 22px; }
  footer a { color: var(--dim); }
  @media (max-width: 640px) {
    body { padding: 16px 12px 48px; }
    th, td { padding: 8px 10px; }
    td.host { max-width: 150px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  }
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>vless-mgr <span id="version"></span></h1>
    <span class="badge" id="state"><span class="dot"></span><span id="state-text">загрузка…</span></span>
    <span class="badge" id="next-run" hidden></span>
    <div class="row" style="margin-left:auto">
      <button class="primary" id="run">▶ Собрать сейчас</button>
    </div>
  </header>

  <div class="cards">
    <div class="card"><div class="label">Найдено</div><div class="value" id="total">—</div></div>
    <div class="card"><div class="label">Живых</div><div class="value ok" id="alive">—</div></div>
    <div class="card"><div class="label">Мёртвых / медленных</div><div class="value err" id="dead">—</div></div>
    <div class="card"><div class="label">Опубликовано</div><div class="value" id="pushed">—</div></div>
  </div>

  <section>
    <h2>Подписки</h2>
    <div class="subs" id="subs"></div>
    <div class="errors" id="errors" hidden></div>
  </section>

  <section>
    <h2>Проверка сервисов <span class="muted" id="svc-state"></span></h2>
    <div class="settings">
      <div class="hint">
        Проверка поднимает клиентское ядро Xray с выбранным конфигом и запрашивает адреса
        <b>через туннель</b>. Прямых запросов в обход прокси нет: если ядро не запустилось,
        конфиг помечается как непроверенный. Результаты не влияют на состав подписок.
      </div>
      <label class="switch">
        <input type="checkbox" id="svc-enabled">
        Проверять доступность сервисов через туннель
      </label>
      <label class="field">
        Адреса (по одному в строке)
        <textarea id="svc-urls" spellcheck="false" placeholder="https://telegram.org/&#10;https://youtube.com/"></textarea>
      </label>
      <div class="row">
        <label class="field">
          Таймаут запроса, секунды
          <input type="number" id="svc-timeout" min="1" max="120" step="1">
        </label>
        <button class="primary" id="svc-save">Сохранить</button>
        <span class="hint" id="svc-file"></span>
      </div>
      <div class="errors" id="svc-errors" hidden></div>
    </div>
  </section>

  <section>
    <h2>Серверы <span class="muted" id="servers-count"></span></h2>
    <div class="table-scroll">
      <table>
        <thead><tr><th></th><th>Имя</th><th>Адрес</th><th>Транспорт</th><th>Задержка</th><th>Сервисы</th><th></th></tr></thead>
        <tbody id="servers"><tr><td colspan="7" class="empty">данных пока нет — запустите сбор</td></tr></tbody>
      </table>
    </div>
  </section>

  <footer>
    <span id="last-run">циклов: 0</span> · <a href="/sub.txt">sub.txt</a> · <a href="/best">best</a>
  </footer>
</div>
<div id="toast"></div>

<script>
const $ = (id) => document.getElementById(id);
let running = false;
let lastCycle = null;

function toast(text) {
  const el = $('toast');
  el.textContent = text;
  el.classList.add('show');
  clearTimeout(el._t);
  el._t = setTimeout(() => el.classList.remove('show'), 1600);
}

async function copyText(text, label) {
  try {
    await navigator.clipboard.writeText(text);
  } catch (err) {
    const area = document.createElement('textarea');
    area.value = text;
    document.body.appendChild(area);
    area.select();
    document.execCommand('copy');
    area.remove();
  }
  toast(label + ' скопировано');
}

function fmtAgo(seconds) {
  if (seconds === null || seconds === undefined || seconds < 0) return '—';
  if (seconds < 60) return seconds + ' с';
  if (seconds < 3600) return Math.round(seconds / 60) + ' мин';
  return Math.round(seconds / 3600) + ' ч';
}

function fmtTime(iso) {
  if (!iso) return 'ещё не было';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString('ru-RU', {hour12: false});
}

function latencyClass(ms) {
  if (ms === null || ms === undefined) return 'muted';
  if (ms <= 200) return 'lat fast';
  if (ms <= 600) return 'lat mid';
  return 'lat slow';
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (c) => (
    {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]
  ));
}

function renderStatus(s) {
  $('version').textContent = 'v' + s.version;
  const badge = $('state');
  const text = $('state-text');
  running = s.running;
  badge.classList.toggle('on', s.running);
  text.textContent = s.running ? 'собираю…' : 'ожидание';
  $('run').disabled = s.running;
  $('run').textContent = s.running ? '⏳ Собираю…' : '▶ Собрать сейчас';

  const next = $('next-run');
  if (!s.running && s.next_run_in !== null) {
    next.hidden = false;
    next.textContent = 'следующий цикл через ' + fmtAgo(s.next_run_in);
  } else {
    next.hidden = true;
  }

  $('total').textContent = s.totals.total;
  $('alive').textContent = s.totals.alive;
  $('dead').textContent = s.totals.dead;
  $('pushed').textContent = s.totals.pushed;

  const errs = $('errors');
  if (s.errors && s.errors.length) {
    errs.hidden = false;
    errs.textContent = s.errors.map((e) => '⚠ ' + e).join('\\n');
  } else {
    errs.hidden = true;
  }

  $('last-run').textContent = 'последний цикл: ' + fmtTime(s.last_run) +
    ' · циклов: ' + s.cycle_count + ' · интервал: ' + fmtAgo(s.interval);
  renderSubs(s.subscriptions);
}

function renderSubs(list) {
  const box = $('subs');
  if (box.dataset.ready === '1') return;
  box.dataset.ready = '1';
  box.innerHTML = '';
  for (const sub of list) {
    const host = location.origin + sub.path;
    const el = document.createElement('div');
    el.className = 'sub';
    el.innerHTML =
      '<div class="path">' + escapeHtml(sub.path) + '</div>' +
      '<div class="meta">' + escapeHtml(sub.format) + ' — ' + escapeHtml(sub.note) + '</div>' +
      '<div class="row"><button data-copy="' + escapeHtml(host) + '">Копировать</button>' +
      '<a class="btn" href="' + escapeHtml(sub.path) + '" target="_blank">Открыть</a></div>';
    el.querySelector('[data-copy]').addEventListener('click', (ev) => {
      copyText(ev.target.dataset.copy, 'Ссылка');
    });
    box.appendChild(el);
  }
}

function serviceHost(url) {
  try { return new URL(url).host.replace(/^www[.]/, ''); }
  catch (err) { return url; }
}

function serviceChips(server) {
  if (server.tunnel_error) {
    return '<span class="svc fail" title="' + escapeHtml(server.tunnel_error) + '">туннель ✕</span>';
  }
  if (!server.services || !server.services.length) {
    return '<span class="svc unknown">—</span>';
  }
  return server.services.map((item) => {
    const cls = item.ok ? 'ok' : (item.status ? 'fail' : 'fail');
    const mark = item.ok ? '✓' : '✕';
    const title = item.error || (item.status ? 'HTTP ' + item.status : '');
    const time = item.latency_ms ? ' ' + Math.round(item.latency_ms) + 'ms' : '';
    return '<span class="svc ' + cls + '" title="' + escapeHtml(title) + '">' +
      escapeHtml(serviceHost(item.url)) + ' ' + mark + time + '</span>';
  }).join('');
}

function renderServiceStatus(svc) {
  const label = $('svc-state');
  if (!svc || !svc.enabled) {
    label.textContent = 'выключена';
    return;
  }
  const checked = svc.checked || 0;
  const ok = svc.ok || 0;
  label.textContent = checked ? ok + '/' + checked + ' доставлено' : 'ещё не проверялось';
}

async function loadSettings() {
  try {
    const resp = await fetch('/api/settings', {cache: 'no-store'});
    const data = await resp.json();
    $('svc-enabled').checked = !!data.service_check_enabled;
    $('svc-urls').value = (data.service_check_urls || []).join('\n');
    $('svc-timeout').value = data.service_check_timeout;
    $('svc-file').textContent = 'настройки: ' + data.env_file;
  } catch (err) { /* панель переживёт */ }
}

function renderServers(data) {
  const body = $('servers');
  $('servers-count').textContent = data.count ? '(' + data.count + ')' : '';
  if (!data.servers.length) {
    body.innerHTML = '<tr><td colspan="7" class="empty">данных пока нет — запустите сбор</td></tr>';
    return;
  }
  body.innerHTML = data.servers.map((s, i) => {
    const lat = s.latency_ms === null || s.latency_ms === undefined
      ? '<span class="muted">—</span>'
      : '<span class="' + latencyClass(s.latency_ms) + '">' + Math.round(s.latency_ms) + ' ms</span>';
    const sec = s.security === 'reality' ? 'chip reality' : (s.security === 'tls' ? 'chip tls' : 'chip');
    return '<tr>' +
      '<td class="num">' + (i + 1) + '</td>' +
      '<td>' + escapeHtml(s.name) + '</td>' +
      '<td class="host">' + escapeHtml(s.address + ':' + s.port) + '</td>' +
      '<td><span class="' + sec + '">' + escapeHtml(s.security) + '</span>' +
        '<span class="chip">' + escapeHtml(s.network) + '</span></td>' +
      '<td>' + lat + '</td>' +
      '<td>' + serviceChips(s) + '</td>' +
      '<td><button data-copy="' + escapeHtml(s.uri) + '">URI</button></td>' +
      '</tr>';
  }).join('');
  body.querySelectorAll('[data-copy]').forEach((btn) => {
    btn.addEventListener('click', () => copyText(btn.dataset.copy, 'Конфиг'));
  });
}

async function refreshStatus() {
  try {
    const resp = await fetch('/api/status', {cache: 'no-store'});
    const data = await resp.json();
    const cycle = data.last_run + '|' + data.cycle_count;
    renderStatus(data);
    renderServiceStatus(data.service_checks);
    if (cycle !== lastCycle) {
      lastCycle = cycle;
      refreshServers();
    }
  } catch (err) {
    $('state-text').textContent = 'нет связи';
    $('state').classList.remove('on');
  }
}

async function refreshServers() {
  try {
    const resp = await fetch('/api/servers', {cache: 'no-store'});
    renderServers(await resp.json());
  } catch (err) { /* панель переживёт */ }
}

$('svc-save').addEventListener('click', async () => {
  const urls = $('svc-urls').value.split('\n').map((line) => line.trim()).filter(Boolean);
  const body = {
    service_check_enabled: $('svc-enabled').checked,
    service_check_urls: urls,
    service_check_timeout: Number($('svc-timeout').value),
  };
  const resp = await fetch('/api/settings', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body),
  });
  const data = await resp.json();
  const box = $('svc-errors');
  if (data.errors && data.errors.length) {
    box.hidden = false;
    box.textContent = data.errors.join('\n');
    toast('Проверьте настройки');
    return;
  }
  box.hidden = true;
  $('svc-enabled').checked = data.settings.service_check_enabled;
  $('svc-urls').value = (data.settings.service_check_urls || []).join('\n');
  $('svc-timeout').value = data.settings.service_check_timeout;
  toast('Настройки сохранены');
  refreshStatus();
});

$('run').addEventListener('click', async () => {
  const resp = await fetch('/api/run', {method: 'POST'});
  if (resp.status === 202) {
    toast('Сбор запущен');
  } else {
    toast('Цикл уже идёт');
  }
  refreshStatus();
});

refreshStatus();
refreshServers();
loadSettings();
setInterval(refreshStatus, 2000);
setInterval(refreshServers, 15000);
</script>
</body>
</html>
"""
