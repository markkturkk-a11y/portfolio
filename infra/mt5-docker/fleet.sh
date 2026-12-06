#!/usr/bin/env bash
# fleet.sh — multi-instance MT5 docker compose helper
#
# Commands (N or list of N's, where N is 1..5; no args = all 5):
#   build [N...]    — build the shared image
#   up [N...]       — start containers
#   down [N...]     — stop+remove containers
#   clean-rebuild   — FULL WIPE (volumes too), rebuild without cache, and start
#   status          — `docker compose ps` + resource usage
#   logs N          — follow logs of mt5-strategy-N
#   restart N       — restart mt5-strategy-N
#   tail-start N    — tail /config/start.log inside mt5-strategy-N
#   test [N] [HOST] — RPyC ping bridge (default HOST: localhost)
#

set -eo pipefail  # Removed -u to avoid 'unbound variable' with empty arrays

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"

NUM_INSTANCES=5
BRIDGE_BASE_PORT=8001
VENV="$ROOT/.venv"

usage() {
    sed -n '2,14p' "${BASH_SOURCE[0]}" | sed 's/^# \?//'
    exit 1
}

require_n() {
    local n="$1"
    if ! [[ "$n" =~ ^[1-5]$ ]]; then
        echo "error: instance number must be 1..5 (got: $n)" >&2
        exit 1
    fi
}

ensure_venv() {
    if [ ! -f "$VENV/bin/python3" ]; then
        echo "Creating venv at $VENV ..."
        python3 -m venv "$VENV"
        "$VENV/bin/pip" install --quiet --upgrade pip
        "$VENV/bin/pip" install --quiet "rpyc==5.2.3"
    fi
}

expand_services() {
    local svcs=()
    for n in "$@"; do
        require_n "$n"
        svcs+=("mt5-strategy-$n")
    done
    echo "${svcs[@]}"
}

cmd_build()    { docker compose build $(expand_services "$@"); }
cmd_up()       { docker compose up -d $(expand_services "$@"); }
cmd_down() {
    if [ "$#" -eq 0 ]; then
        docker compose down
    else
        docker compose stop $(expand_services "$@")
        docker compose rm -f $(expand_services "$@")
    fi
}

cmd_clean_rebuild() {
    echo "!!! PERFOMING FULL WIPE AND REBUILD !!!"
    docker compose down -v
    docker compose build --no-cache
    docker compose up -d
    echo "Done. Use './fleet.sh status' to check."
}

cmd_status() {
    docker compose ps
    echo
    echo "--- resource usage ---"
    docker stats --no-stream $(docker compose ps --format '{{.Name}}' 2>/dev/null) 2>/dev/null || echo "(no running containers)"
}

cmd_logs() {
    require_n "${1:-}"
    docker compose logs -f "mt5-strategy-$1"
}

cmd_restart() {
    require_n "${1:-}"
    docker compose restart "mt5-strategy-$1"
}

cmd_tail_start() {
    require_n "${1:-}"
    docker exec "mt5-strategy-$1" tail -f /config/start.log
}

cmd_test() {
    ensure_venv
    local n="${1:-1}"
    local host="${2:-localhost}"
    require_n "$n"
    
    echo "Testing mt5-strategy-$n on $host ..."
    
    NUM="$n" HOST="$host" "$VENV/bin/python3" - <<'PY'
import os, sys, socket, rpyc
BASE = 8001
HOST = os.environ["HOST"]
n = int(os.environ["NUM"])
port = BASE + (n - 1)
label = f"mt5-strategy-{n} (port {port})"
try:
    c = rpyc.classic.connect(HOST, port)
    result = c.eval("1+1")
    c.close()
    if result == 2:
        print(f"PASS  {label}")
    else:
        print(f"FAIL  {label}: unexpected result {result}")
        sys.exit(1)
except Exception as e:
    print(f"FAIL  {label}: {type(e).__name__}: {e}")
    sys.exit(1)
PY
}

cmd="${1:-}"
shift || true
case "$cmd" in
    build)          cmd_build "$@" ;;
    up)             cmd_up "$@" ;;
    down)           cmd_down "$@" ;;
    clean-rebuild)  cmd_clean_rebuild ;;
    status)         cmd_status ;;
    logs)           cmd_logs "${1:-}" ;;
    restart)        cmd_restart "${1:-}" ;;
    tail-start)     cmd_tail_start "${1:-}" ;;
    test)           cmd_test "$@" ;;
    *)              usage ;;
esac
