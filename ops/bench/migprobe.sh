#!/usr/bin/env bash
# Times `alembic upgrade head` on an empty scratch database inside the box and records the peak
# memory of the migrate container, polling its cgroup every 100 ms until it exits.
set -Eeuo pipefail
cd "$(dirname "$0")"
source lib.sh
BENCH_ENV="$(cygpath -m "$PWD/results/bench.env")"
bcompose exec -T db psql -U bench -d postgres -c "DROP DATABASE IF EXISTS bench_scratch" -c "CREATE DATABASE bench_scratch" > /dev/null
START=$(date +%s.%N 2>/dev/null || date +%s)
ID=$(bdocker run -d --network ethos-bench_default \
  -e ENVIRONMENT=production -e PUBLIC_BASE_URL=https://bench.invalid -e GOOGLE_CLIENT_ID=bench-client \
  -e GOOGLE_CLIENT_SECRET=bench-client-secret -e OWNER_EMAIL=bench-owner@example.com \
  -e DATABASE_URL=postgresql+psycopg://bench:bench-only-not-a-secret@db:5432/bench_scratch \
  ethos-backend:local sh -c 'alembic upgrade head; echo peak_bytes=$(cat /sys/fs/cgroup/memory.peak)')
while [ "$(bdocker inspect -f '{{.State.Running}}' "$ID")" = "true" ]; do sleep 0.1; done
started=$(bdocker inspect -f '{{.State.StartedAt}}' "$ID"); finished=$(bdocker inspect -f '{{.State.FinishedAt}}' "$ID")
echo "exit=$(bdocker inspect -f '{{.State.ExitCode}}' "$ID") started=$started finished=$finished "
bdocker logs "$ID" 2>&1 | grep -o "peak_bytes=[0-9]*"
bdocker logs "$ID" 2>&1 | grep -c "Running upgrade" | sed 's/^/migrations_applied=/'
bdocker rm "$ID" > /dev/null
bcompose exec -T db psql -U bench -d postgres -c "DROP DATABASE bench_scratch" > /dev/null
