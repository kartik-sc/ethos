#!/usr/bin/env bash
# Runs load.py in a throwaway container next to the box (not inside it, so it never competes for
# the box's CPU and memory). Usage: ops/bench/load.sh seed --scale 1
set -Eeuo pipefail
cd "$(dirname "$0")"
export MSYS_NO_PATHCONV=1
BOX="${BOX:-ethos-bench-box}"
IP="$(docker inspect -f '{{.NetworkSettings.IPAddress}}' "$BOX")"
HERE="$(cygpath -m "$PWD")"
PHASE=()
[ -n "${PHASE_NAME:-}" ] && PHASE=(--phase "$PHASE_NAME")
exec docker run --rm --user 0 -v "$HERE/load.py:/bench/load.py:ro" -v "$HERE/${RUN_DIR:-results}:/out" \
  ethos-backend:local python /bench/load.py --base "http://$IP" "${PHASE[@]}" "$@"
