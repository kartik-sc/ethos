#!/usr/bin/env bash
# Runs the real ops/restore-drill.sh against the newest bench backup set, bench stack only.
set -Eeuo pipefail
cd "$(dirname "$0")"
source lib.sh
RUN="$1"
assert_box
SET="$(ls -d "$PWD/$RUN"/backups/20* | sort | tail -1)"
mark "$RUN" start restore-drill
(
  set -a; source "$PWD/results/bench.env"; set +a
  export DOCKER_HOST="tcp://127.0.0.1:$DOCKER_PORT" COMPOSE_FILE=compose.yaml
  time "$ROOT/ops/restore-drill.sh" "$(cygpath -m "$SET")"
) 2>&1 | tee "$RUN/restore-drill.txt" | tail -25
mark "$RUN" end restore-drill
