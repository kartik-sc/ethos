#!/usr/bin/env bash
# The headline run: the full (multi-year-sized) database, the rest of the machine modelled as a
# 410 MB ballast, and the box limited to 1900 MB. Each phase is separate so its peak is its own.
# Usage: matrix.sh RUN_DIR
set -Eeuo pipefail
cd "$(dirname "$0")"
source lib.sh
export RUN_DIR="$1"
mkdir -p "$RUN_DIR"; cp -n results/box2g/sessions.json "$RUN_DIR/sessions.json" || true
env -u DOCKER_HOST docker update --memory 1900m --memory-swap 1900m "$BOX" > /dev/null
bdocker rm -f ballast > /dev/null 2>&1 || true
bdocker run -d --name ballast ethos-backend:local python -c "
import time
block = bytearray(b'\x01') * (410 * 1024 * 1024)
time.sleep(100000)" > /dev/null
sleep 30
phase() { local name="$1"; shift; echo "[$(date +%H:%M:%S)] $name"; mark "$RUN_DIR" start "$name"; PHASE_NAME="$name" "$@"; mark "$RUN_DIR" end "$name"; sleep 15; }
phase idle ./load.sh idle --seconds 120
phase steady ./load.sh steady --seconds 420 --desktops 1 --phones 1
phase modest-burst ./load.sh burst --seconds 90 --desktops 2 --phones 1 --think-scale 3
phase heavy-burst ./load.sh burst --seconds 90
echo "[$(date +%H:%M:%S)] backup alone"; ./measure-backup.sh "$RUN_DIR" backup-alone > /dev/null; sleep 15
bdocker rm -f ballast > /dev/null 2>&1 || true
