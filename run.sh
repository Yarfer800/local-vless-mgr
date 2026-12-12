#!/usr/bin/env bash
#
# vless-mgr — Docker launcher (Linux / macOS)
#
#   ./run.sh                 start the stack (build if needed) and print URLs
#   ./run.sh once            run a single collection cycle and exit
#   ./run.sh logs            follow collector logs
#   ./run.sh status          show container status
#   ./run.sh restart         rebuild + recreate the stack
#   ./run.sh down            stop and remove the stack
#   ./run.sh marzban-admin   create the Marzban admin user (first run only)
#   ./run.sh help            this help
#
set -euo pipefail

cd "$(dirname "$0")"

COMMAND="${1:-up}"
[ "$#" -gt 0 ] && shift

# --- helpers ------------------------------------------------------------

usage() {
    sed -n '3,13p' "$0" | sed 's/^# \{0,1\}//'
}

require_docker() {
    command -v docker >/dev/null 2>&1 || {
        echo "Error: docker is not installed (https://docs.docker.com/get-docker/)." >&2
        exit 1
    }
    docker info >/dev/null 2>&1 || {
        echo "Error: the Docker daemon is not running." >&2
        exit 1
    }
}

compose() {
    if docker compose version >/dev/null 2>&1; then
        docker compose "$@"
    elif command -v docker-compose >/dev/null 2>&1; then
        docker-compose "$@"
    else
        echo "Error: Docker Compose v2 is required ('docker compose')." >&2
        exit 1
    fi
}

bootstrap() {
    if [ ! -f .env ] && [ -f .env.example ]; then
        cp .env.example .env
        echo "Created .env from .env.example"
    fi
    mkdir -p data
}

env_value() {
    # env_value KEY DEFAULT — read KEY from .env without sourcing it
    local key="$1" default="$2" value
    value="$(grep -E "^${key}=" .env 2>/dev/null | tail -1 | cut -d= -f2- || true)"
    value="${value%\"}"; value="${value#\"}"
    value="${value%\'}"; value="${value#\'}"
    echo "${value:-$default}"
}

print_urls() {
    local sub_port panel_port panel_ip
    sub_port="$(env_value SUB_PORT 8080)"
    panel_port="$(env_value MARZBAN_PANEL_PORT 8000)"
    panel_ip="$(env_value MARZBAN_IP localhost)"

    cat <<EOF

vless-mgr is starting. Give the collector a minute for the first cycle.

  Web panel:
    http://localhost:${sub_port}/

  Subscriptions:
    http://localhost:${sub_port}/sub       sing-box JSON (url-test balancer)
    http://localhost:${sub_port}/sub.txt   plain text, all alive configs
    http://localhost:${sub_port}/best      plain text, fastest configs

  Marzban panel:
    http://${panel_ip}:${panel_port}
    (first run only: ./run.sh marzban-admin)

  Logs:   ./run.sh logs
  Stop:   ./run.sh down

EOF
}

# --- commands -----------------------------------------------------------

case "$COMMAND" in
    up | start)
        require_docker
        bootstrap
        compose up -d --build "$@"
        print_urls
        ;;

    once)
        require_docker
        bootstrap
        compose run --rm vless-mgr --once "$@"
        ;;

    restart | rebuild)
        require_docker
        bootstrap
        compose up -d --build --force-recreate "$@"
        print_urls
        ;;

    logs)
        compose logs -f --tail=100 "$@"
        ;;

    status | ps)
        compose ps
        ;;

    down | stop)
        compose down "$@"
        ;;

    pull)
        require_docker
        compose pull
        ;;

    marzban-admin)
        require_docker
        compose exec marzban sh -c 'printf "\n\n" | python /code/marzban-cli.py admin create -u admin --sudo'
        echo "Marzban admin created (password: see MARZBAN_PASSWORD in .env)."
        ;;

    help | -h | --help)
        usage
        ;;

    *)
        echo "Unknown command: $COMMAND" >&2
        echo >&2
        usage >&2
        exit 1
        ;;
esac
