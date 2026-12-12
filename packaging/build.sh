#!/usr/bin/env bash
#
# Build standalone binaries with PyInstaller (must run on the target OS:
# a Windows .exe can only be produced on Windows).
#
#   bash packaging/build.sh
#
# Output: dist/vless-mgr[.exe] and dist/vless-mgr-subserver[.exe]
set -euo pipefail

cd "$(dirname "$0")/.."

die() { printf '\033[1;31m%s\033[0m\n' "$*" >&2; exit 1; }

command -v uv >/dev/null 2>&1 || die "Error: uv is required (https://docs.astral.sh/uv/)"

echo "==> Syncing build environment"
uv sync --frozen --extra server --group packaging

COMMON_ARGS=(
    --noconfirm
    --clean
    --onefile
    --collect-submodules local_vless_mgr
    # uvicorn/fastapi import parts of themselves by name at runtime
    --collect-submodules uvicorn
    --collect-submodules fastapi
    --collect-submodules starlette
    --hidden-import uvicorn.logging
    --hidden-import uvicorn.loops.asyncio
    --hidden-import uvicorn.loops.auto
    --hidden-import uvicorn.protocols.http.auto
    --hidden-import uvicorn.protocols.http.h11_impl
    --hidden-import uvicorn.lifespan.off
    --hidden-import uvicorn.lifespan.on
    --exclude-module pytest
    --exclude-module ruff
)

build() {
    local name="$1" entry="$2"
    echo "==> Building $name"
    uv run --no-sync python -m PyInstaller \
        "${COMMON_ARGS[@]}" \
        --name "$name" \
        "packaging/entry_${entry}.py"
}

build vless-mgr collector
build vless-mgr-subserver subserver

echo "==> Verifying"
for binary in dist/vless-mgr dist/vless-mgr.exe; do
    [ -f "$binary" ] && "$binary" --version
done
for binary in dist/vless-mgr-subserver dist/vless-mgr-subserver.exe; do
    [ -f "$binary" ] && "$binary" --version
done

ls -lh dist
