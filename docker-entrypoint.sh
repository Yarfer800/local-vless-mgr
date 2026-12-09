#!/bin/sh
# Wait for the Marzban API before starting the collector, then exec it.
set -eu

if [ "${WAIT_FOR_MARZBAN:-1}" = "1" ] && [ "${BACKEND:-json}" != "json" ]; then
    url="${MARZBAN_URL:-http://marzban:8000}"
    echo "Waiting for Marzban at ${url} ..."
    until curl -sf -o /dev/null "${url}/docs"; do
        sleep 3
    done
    echo "Marzban is reachable, starting collector..."
fi

exec python -m local_vless_mgr "$@"
