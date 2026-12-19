#!/usr/bin/env bash
# Runs the real ops/backup.sh against the bench stack only, recording start and end for analysis.
# Usage: measure-backup.sh RUN_DIR PHASE
set -Eeuo pipefail
cd "$(dirname "$0")"
source lib.sh
RUN="$1"; PHASE="$2"
assert_box
mark "$RUN" start "$PHASE"
(
  set -a; source "$PWD/results/bench.env"; set +a
  export DOCKER_HOST="tcp://127.0.0.1:$DOCKER_PORT" COMPOSE_FILE=compose.yaml
  export BACKUP_DIR="$(cygpath -m "$PWD/$RUN/backups")"
  time "$ROOT/ops/backup.sh"
) 2>&1 | tee "$RUN/backup-$PHASE.txt"
mark "$RUN" end "$PHASE"
