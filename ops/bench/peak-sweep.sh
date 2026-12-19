#!/usr/bin/env bash
# Finds how much memory the rest of the machine (OS, Tailscale, monitoring) can take before the
# 2 GB box suffers. A ballast container holds N MB of touched memory while the heaviest realistic
# moment runs: a burst of desktop and iPhone traffic with the nightly backup landing in the middle.
# Usage: peak-sweep.sh RUN_DIR LIMIT_MB BALLAST_MB...
set -Eeuo pipefail
cd "$(dirname "$0")"
source lib.sh
export RUN_DIR="$1"; LIMIT="$2"; shift 2
mkdir -p "$RUN_DIR"; cp -n results/box2g/sessions.json "$RUN_DIR/sessions.json" || true
env -u DOCKER_HOST docker update --memory "${LIMIT}m" --memory-swap "${LIMIT}m" "$BOX" > /dev/null
for mb in "$@"; do
  name="peak-${mb}"
  echo "[$(date +%H:%M:%S)] ballast ${mb} MB, limit ${LIMIT} MB"
  bdocker rm -f ballast > /dev/null 2>&1 || true
  bdocker run -d --name ballast ethos-backend:local python -c "
import time
block = bytearray(b'\x01') * (${mb} * 1024 * 1024)
time.sleep(100000)" > /dev/null
  sleep 25
  mark "$RUN_DIR" start "$name"
  (sleep 30; ./measure-backup.sh "$RUN_DIR" "backup-$name" > /dev/null 2>&1) &
  PHASE_NAME="$name" ./load.sh burst --seconds 90 || true
  wait
  mark "$RUN_DIR" end "$name"
  sleep 20
done
bdocker rm -f ballast > /dev/null 2>&1 || true
