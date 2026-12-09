#!/bin/sh
# vless-mgr container entrypoint.
#
#   docker run ... image                 -> collector daemon (image CMD)
#   docker run ... image --once          -> collector, one cycle
#   docker run ... image python -m local_vless_mgr.subserver
#                                        -> subscription server
#
# Flags (anything starting with "-") are forwarded to the collector CLI;
# any other command is executed as-is.
set -eu

if [ "${WAIT_FOR_MARZBAN:-1}" = "1" ] && [ "${BACKEND:-json}" != "json" ]; then
    url="${MARZBAN_URL:-http://marzban:8000}"
    echo "Waiting for Marzban at ${url} ..."
    until curl -sf -o /dev/null "${url}/docs"; do
        sleep 3
    done
    echo "Marzban is reachable, starting collector..."
fi

case "${1:-}" in
    "" | -*)
        set -- python -m local_vless_mgr "$@"
        ;;
esac

exec "$@"
