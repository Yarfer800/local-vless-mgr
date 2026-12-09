#!/usr/bin/env bash
#
# vless-mgr supervisor for Termux (also works on any Linux for testing).
#
#   bash termux/run.sh start [all|subs|collector]
#   bash termux/run.sh stop
#   bash termux/run.sh restart [all|subs|collector]
#   bash termux/run.sh once
#   bash termux/run.sh status
#   bash termux/run.sh logs
#
# Collector and subscription server run in the background with nohup; PIDs and
# logs live in DATA_DIR (default <repo>/data). Uses termux-wake-lock when the
# command is available.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

PY="$ROOT/.venv/bin/python"
ENV_FILE="${VLESS_MGR_ENV:-$ROOT/termux/termux.env}"

say() { printf '\033[1;36m%s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m%s\033[0m\n' "$*" >&2; }
die() { printf '\033[1;31m%s\033[0m\n' "$*" >&2; exit 1; }

usage() {
    sed -n '3,13p' "$0" | sed 's/^# \{0,1\}//'
}

require_install() {
    [ -x "$PY" ] || die "Error: $PY not found. Run: bash termux/install.sh"
    [ -f "$ENV_FILE" ] || die "Error: $ENV_FILE not found. Run: bash termux/install.sh"
}

env_value() {
    local key="$1" default="$2" value
    value="$(grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -1 | cut -d= -f2- || true)"
    value="${value%\"}"; value="${value#\"}"
    value="${value%\'}"; value="${value#\'}"
    echo "${value:-$default}"
}

init_paths() {
    DATA_DIR="$(env_value DATA_DIR "$ROOT/data")"
    LOGS="$DATA_DIR/logs"
    PID_COLLECTOR="$DATA_DIR/collector.pid"
    PID_SUBS="$DATA_DIR/subserver.pid"
    mkdir -p "$DATA_DIR" "$LOGS"
}

is_running() {
    local pidfile="$1" pid
    [ -f "$pidfile" ] || return 1
    pid="$(cat "$pidfile" 2>/dev/null || true)"
    [ -n "$pid" ] || return 1
    kill -0 "$pid" 2>/dev/null
}

start_collector() {
    if is_running "$PID_COLLECTOR"; then
        warn "Collector already running (pid $(cat "$PID_COLLECTOR"))"
        return 0
    fi
    PYTHONPATH="$ROOT/src" nohup "$PY" -m local_vless_mgr --daemon --env "$ENV_FILE" \
        >>"$LOGS/collector.log" 2>&1 &
    echo $! >"$PID_COLLECTOR"
    say "Collector started (pid $(cat "$PID_COLLECTOR")) → $LOGS/collector.log"
}

start_subserver() {
    if is_running "$PID_SUBS"; then
        warn "Subscription server already running (pid $(cat "$PID_SUBS"))"
        return 0
    fi
    PYTHONPATH="$ROOT/src" nohup "$PY" -m local_vless_mgr.subserver --env "$ENV_FILE" \
        >>"$LOGS/subserver.log" 2>&1 &
    echo $! >"$PID_SUBS"
    say "Subscription server started (pid $(cat "$PID_SUBS")) → $LOGS/subserver.log"
}

stop_one() {
    local pidfile="$1" name="$2" pid
    if ! is_running "$pidfile"; then
        rm -f "$pidfile"
        warn "$name is not running"
        return 0
    fi
    pid="$(cat "$pidfile")"
    kill "$pid" 2>/dev/null || true
    for _ in $(seq 1 20); do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.5
    done
    if kill -0 "$pid" 2>/dev/null; then
        warn "$name did not stop, sending SIGKILL"
        kill -9 "$pid" 2>/dev/null || true
    fi
    rm -f "$pidfile"
    say "$name stopped"
}

stop_all() {
    stop_one "$PID_COLLECTOR" "Collector"
    stop_one "$PID_SUBS" "Subscription server"
    wake_unlock
}

wake_lock() {
    if command -v termux-wake-lock >/dev/null 2>&1; then
        termux-wake-lock || warn "termux-wake-lock failed (install the Termux:API app)"
        : >"$DATA_DIR/.wakelock"
    else
        warn "termux-wake-lock not found (pkg install termux-api) — Android may kill the process"
    fi
}

wake_unlock() {
    if [ -f "$DATA_DIR/.wakelock" ]; then
        if command -v termux-wake-unlock >/dev/null 2>&1; then
            termux-wake-unlock || true
        fi
        rm -f "$DATA_DIR/.wakelock"
    fi
}

start() {
    local mode="${1:-all}" host port
    require_install
    init_paths
    wake_lock

    case "$mode" in
        all)
            start_collector
            start_subserver
            ;;
        collector) start_collector ;;
        subs | subserver) start_subserver ;;
        *) die "Unknown start mode: $mode (use all|subs|collector)" ;;
    esac

    host="$(env_value SUB_HOST 127.0.0.1)"
    port="$(env_value SUB_PORT 8080)"
    cat <<EOF

  Subscription URLs (localhost only):
    http://${host}:${port}/sub
    http://${host}:${port}/sub.txt
    http://${host}:${port}/best

  The first cycle takes a few minutes — data appears under $DATA_DIR.
  Status: bash termux/run.sh status
  Logs:   bash termux/run.sh logs

EOF
}

status() {
    init_paths

    local running=0
    echo "env file : $ENV_FILE"
    if [ -x "$PY" ]; then
        echo "python   : $("$PY" --version 2>&1)"
    else
        echo "python   : missing ($PY) — run bash termux/install.sh"
    fi
    echo "data dir : $DATA_DIR"

    if is_running "$PID_COLLECTOR"; then
        echo "collector: running (pid $(cat "$PID_COLLECTOR"))"
        running=1
    else
        echo "collector: stopped"
    fi

    if is_running "$PID_SUBS"; then
        echo "subserver: running (pid $(cat "$PID_SUBS"))"
        running=1
    else
        echo "subserver: stopped"
    fi

    local host port file
    host="$(env_value SUB_HOST 127.0.0.1)"
    port="$(env_value SUB_PORT 8080)"
    echo "feed url : http://${host}:${port}/sub.txt"

    for file in configs.txt best.txt sub.json state.json; do
        if [ -f "$DATA_DIR/$file" ]; then
            printf '%-12s %s (%s)\n' "$file" "$(date -r "$DATA_DIR/$file" '+%Y-%m-%d %H:%M' 2>/dev/null || echo '?')" \
                "$(wc -c <"$DATA_DIR/$file" | tr -d ' ') bytes"
        else
            printf '%-12s not generated yet\n' "$file"
        fi
    done

    [ "$running" -eq 1 ] || return 1
}

show_logs() {
    init_paths
    local files=()
    [ -f "$LOGS/collector.log" ] && files+=("$LOGS/collector.log")
    [ -f "$LOGS/subserver.log" ] && files+=("$LOGS/subserver.log")
    if [ "${#files[@]}" -eq 0 ]; then
        die "No logs yet under $LOGS"
    fi
    tail -n 50 -f "${files[@]}"
}

command="${1:-help}"
[ "$#" -gt 0 ] && shift

case "$command" in
    start) start "${1:-all}" ;;
    restart)
        require_install
        init_paths
        stop_all
        start "${1:-all}"
        ;;
    stop)
        init_paths
        stop_all
        ;;
    once)
        require_install
        init_paths
        PYTHONPATH="$ROOT/src" "$PY" -m local_vless_mgr --once --env "$ENV_FILE"
        ;;
    status) status ;;
    logs) show_logs ;;
    help | -h | --help) usage ;;
    *)
        echo "Unknown command: $command" >&2
        echo >&2
        usage >&2
        exit 1
        ;;
esac
