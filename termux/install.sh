#!/usr/bin/env bash
#
# vless-mgr installer for Termux (Android).
#
#   pkg install git
#   git clone <repo> ~/vless-mgr && cd ~/vless-mgr
#   bash termux/install.sh
#
# Installs Python + clang, creates .venv, installs aiohttp and python-dotenv
# (no Rust / no pydantic — see docs), and writes termux/termux.env on first run.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

VENV="$ROOT/.venv"
PY="$VENV/bin/python"
ENV_FILE="$ROOT/termux/termux.env"

say() { printf '\n\033[1;36m%s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m%s\033[0m\n' "$*" >&2; }
die() { printf '\033[1;31m%s\033[0m\n' "$*" >&2; exit 1; }

# --- sanity -------------------------------------------------------------
if [ -z "${PREFIX:-}" ] || [ "${PREFIX#*com.termux}" = "$PREFIX" ]; then
    warn "Note: this script targets Termux. \$PREFIX does not look like Termux."
fi

command -v pkg >/dev/null 2>&1 || die "Error: 'pkg' not found. Run this inside Termux."
command -v python >/dev/null 2>&1 || die "Error: 'python' not found. Install it: pkg install python"

# --- system packages ----------------------------------------------------
say "Installing build dependencies (python headers, clang)..."
pkg install -y python clang libffi openssl \
    || die "pkg install failed. Run: pkg update && pkg install python clang libffi openssl"

# --- virtualenv ---------------------------------------------------------
if [ ! -x "$PY" ]; then
    say "Creating virtualenv in $VENV..."
    python -m venv "$VENV" || die "python -m venv failed (try: pkg install python-ensurepip)"
else
    say "Reusing existing virtualenv in $VENV"
fi

say "Installing Python dependencies (aiohttp, python-dotenv)..."
"$PY" -m pip install --upgrade pip setuptools wheel >/dev/null
"$PY" -m pip install -r "$ROOT/termux/requirements.txt" \
    || die "pip install failed. Make sure 'pkg install clang libffi openssl' succeeded."

# --- config -------------------------------------------------------------
if [ ! -f "$ENV_FILE" ]; then
    say "Creating $ENV_FILE..."
    cp "$ROOT/termux/termux.env.example" "$ENV_FILE"
    sed -i "s|^DATA_DIR=.*|DATA_DIR=$ROOT/data|" "$ENV_FILE"
    sed -i "s|^STATE_FILE=.*|STATE_FILE=$ROOT/data/state.json|" "$ENV_FILE"
else
    say "Keeping existing $ENV_FILE"
fi

mkdir -p "$ROOT/data/logs"

# --- smoke check --------------------------------------------------------
say "Checking the installation..."
VLESS_MGR_CONFIG=lite PYTHONPATH="$ROOT/src" "$PY" -c \
    "from local_vless_mgr.config import Settings; s = Settings(_env_file='$ENV_FILE'); print('settings ok:', s.backend, s.sub_host + ':' + str(s.sub_port))" \
    || die "Import check failed. Re-run with bash -x to see details."

cat <<EOF

\033[1;32mInstalled.\033[0m

Next steps:
  bash termux/run.sh start        start collector + subscription server
  bash termux/run.sh once         run a single collection cycle
  bash termux/run.sh status       show what is running
  bash termux/run.sh logs         follow the logs
  bash termux/run.sh stop         stop everything

Subscribe in v2rayNG/Hiddify to:
  http://127.0.0.1:8080/sub.txt

Keep Termux alive: allow "termux-wake-lock" (pkg install termux-api) and
disable battery optimisation for Termux in Android settings.
EOF
