#!/usr/bin/env bash
# Grows the existing bench database (seed --scale N adds on top) and repeats the key phases, to see
# what a multi-year dataset costs. Usage: scale-run.sh RUN_DIR SEED_SCALE
set -Eeuo pipefail
cd "$(dirname "$0")"
source lib.sh
export RUN_DIR="$1"; SCALE="$2"
mkdir -p "$RUN_DIR"; cp -n "results/box2g/sessions.json" "$RUN_DIR/sessions.json" || true
phase() { local name="$1"; shift; echo "[$(date +%H:%M:%S)] $name"; mark "$RUN_DIR" start "$name"; PHASE_NAME="$name" "$@"; mark "$RUN_DIR" end "$name"; }
phase seed ./load.sh seed --scale "$SCALE"
phase idle-large ./load.sh idle --seconds 60
phase ops ./load.sh ops --reps 20
phase uploads ./load.sh uploads
phase steady ./load.sh steady --seconds 300 --desktops 1 --phones 1
phase burst ./load.sh burst --seconds 90
./measure-backup.sh "$RUN_DIR" backup
