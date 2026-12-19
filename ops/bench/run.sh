#!/usr/bin/env bash
# One full sizing run against a fresh box. Usage: MEM=2g ops/bench/run.sh <label>
# Results land in ops/bench/results/<label>/ (git-ignored); analyse with analyze.py.
set -Eeuo pipefail
cd "$(dirname "$0")"
source lib.sh

LABEL="${1:?label}"
export RUN_DIR="results/$LABEL"
BENCH_ENV="$(cygpath -m "$PWD/results/bench.env")"
IDLE_SECONDS="${IDLE_SECONDS:-180}"
STEADY_SECONDS="${STEADY_SECONDS:-900}"
BURST_SECONDS="${BURST_SECONDS:-90}"
mkdir -p "$RUN_DIR"
[ -n "${RESUME:-}" ] || rm -f "$RUN_DIR"/*.jsonl "$RUN_DIR"/*.csv "$RUN_DIR"/*.txt

boxdate() { env -u DOCKER_HOST docker exec "$BOX" date +%s; }
mark() { printf '{"t": %s, "event": "%s", "phase": "%s"}\n' "$(boxdate)" "$1" "$2" >> "$RUN_DIR/shell-phases.jsonl"; }
step() { echo "[$(date +%H:%M:%S)] $*"; }

if [ -z "${RESUME:-}" ]; then
step "fresh stack, sampler on"
docker cp sampler.sh "$BOX:/bench/sampler.sh"
docker cp ../../Caddyfile "$BOX:/bench/Caddyfile"
docker exec "$BOX" sh -c 'kill $(cat /bench/samples.csv.pid 2>/dev/null) 2>/dev/null; rm -f /bench/samples.csv*' || true
bcompose down -v > /dev/null 2>&1 || true
docker exec -d "$BOX" sh /bench/sampler.sh /bench/samples.csv
sleep 20

step "cold start"
mark start startup
T0=$(boxdate)
bcompose up -d --no-build --pull never --wait > "$RUN_DIR/startup-compose.txt" 2>&1
T1=$(boxdate)
mark end startup
echo "cold_start_seconds=$((T1 - T0))" > "$RUN_DIR/startup.txt"
for svc in migrate api worker web db caddy; do
  id=$(bcompose ps -a -q "$svc")
  echo "$svc started=$(bdocker inspect -f '{{.State.StartedAt}}' "$id") finished=$(bdocker inspect -f '{{.State.FinishedAt}}' "$id") restarts=$(bdocker inspect -f '{{.RestartCount}}' "$id")" >> "$RUN_DIR/startup.txt"
done
./mksession.sh

step "idle (fresh database)"
PHASE_NAME=idle-fresh ./load.sh idle --seconds "$IDLE_SECONDS"
step "seed"
PHASE_NAME=seed ./load.sh seed --scale "${SEED_SCALE:-1.0}" | tee "$RUN_DIR/seed.txt"
step "idle (seeded)"
PHASE_NAME=idle-seeded ./load.sh idle --seconds "$IDLE_SECONDS"
step "single operations"
PHASE_NAME=ops ./load.sh ops --reps 20
step "steady: one desktop + one iPhone"
PHASE_NAME=steady ./load.sh steady --seconds "$STEADY_SECONDS" --desktops 1 --phones 1
step "burst"
PHASE_NAME=burst ./load.sh burst --seconds "$BURST_SECONDS"
step "recovery idle"
PHASE_NAME=idle-after-burst ./load.sh idle --seconds 60

fi

step "backup"
(
  assert_box
  set -a; source "$PWD/results/bench.env"; set +a
  export DOCKER_HOST="tcp://127.0.0.1:$DOCKER_PORT" COMPOSE_FILE=compose.yaml
  export BACKUP_DIR="$(cygpath -m "$PWD/$RUN_DIR/backups")"
  mark start backup
  "$ROOT/ops/backup.sh" > "$RUN_DIR/backup.txt" 2>&1 || cat "$RUN_DIR/backup.txt"
  mark end backup
)
tail -n 1 "$RUN_DIR/backup.txt"
du -sk "$RUN_DIR"/backups/20* | sed 's/^/backup_set_kb=/' >> "$RUN_DIR/backup.txt"

step "migration probe"
mark start migration
./migprobe.sh | tee "$RUN_DIR/migration.txt"
mark end migration

step "disk and database sizes"
{
  echo "## docker system df"; bdocker system df
  echo "## box volumes (MB)"; docker exec "$BOX" sh -c 'du -sm /var/lib/docker/volumes/*/_data 2>/dev/null'
  echo "## box /var/lib/docker (MB)"; docker exec "$BOX" sh -c 'du -sm /var/lib/docker/overlay2 /var/lib/docker/containers /var/lib/docker/image 2>/dev/null'
  echo "## images"; bdocker images --format '{{.Repository}}:{{.Tag}} {{.Size}}'
  echo "## database"
  bcompose exec -T db psql -U bench -d bench -At -c "select pg_size_pretty(pg_database_size('bench'))" \
    -c "select relname, pg_size_pretty(pg_total_relation_size(c.oid)) from pg_class c join pg_namespace n on n.oid=c.relnamespace where n.nspname='public' and c.relkind='r' order by pg_total_relation_size(c.oid) desc limit 8" \
    -c "select 'tasks', count(*) from tasks union all select 'notes', count(*) from notes union all select 'files', count(*) from file_assets union all select 'habit_logs', count(*) from habit_logs"
  echo "## file volume"; bcompose exec -T api sh -c 'du -sm /data/files; find /data/files -type f | wc -l'
  echo "## container log sizes (KB)"; docker exec "$BOX" sh -c 'du -sk /var/lib/docker/containers/*/*-json.log'
  echo "## restarts / oom"; bdocker ps -a --format '{{.Names}} {{.Status}}'
} > "$RUN_DIR/disk.txt" 2>&1

step "collect"
docker exec "$BOX" sh -c 'kill $(cat /bench/samples.csv.pid)'
docker cp "$BOX:/bench/samples.csv" "$RUN_DIR/samples.csv"
bcompose logs --no-color --no-log-prefix api worker 2>&1 | grep -c '"level": "ERROR"' | sed 's/^/error_log_lines=/' > "$RUN_DIR/errors.txt" || true
docker exec "$BOX" sh -c 'cat /sys/fs/cgroup/memory.events' >> "$RUN_DIR/errors.txt"
step "done"
