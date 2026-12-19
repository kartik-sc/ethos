# Sourced by the bench scripts. Every docker call goes to the box's own daemon, never the host's.
export MSYS_NO_PATHCONV=1
BOX="${BOX:-ethos-bench-box}"
DOCKER_PORT="${DOCKER_PORT:-23750}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export COMPOSE_PROJECT_NAME=ethos-bench

assert_box() {
  local want got
  want="$(docker inspect -f '{{.Config.Hostname}}' "$BOX")"
  got="$(DOCKER_HOST="tcp://127.0.0.1:$DOCKER_PORT" docker info --format '{{.Name}}')"
  [ "$want" = "$got" ] || { echo "refusing: docker endpoint is not the bench box" >&2; exit 1; }
}

bdocker() { assert_box; DOCKER_HOST="tcp://127.0.0.1:$DOCKER_PORT" docker "$@"; }
bcompose() {
  assert_box
  (cd "$ROOT" && DOCKER_HOST="tcp://127.0.0.1:$DOCKER_PORT" docker compose -f compose.yaml -f ops/bench/compose.bench.yaml --env-file "$BENCH_ENV" "$@")
}

boxdate() { env -u DOCKER_HOST docker exec "$BOX" date +%s; }
mark() { printf '{"t": %s, "event": "%s", "phase": "%s"}\n' "$(boxdate)" "$2" "$3" >> "$1/shell-phases.jsonl"; }

# with_sampler RUN_DIR NAME cmd...  records the box and every container while cmd runs.
with_sampler() {
  local run="$1" name="$2"; shift 2
  env -u DOCKER_HOST docker cp "$(cygpath -m "$ROOT")/ops/bench/sampler.sh" "$BOX:/bench/sampler.sh"
  env -u DOCKER_HOST docker exec "$BOX" sh -c "rm -f /bench/$name.csv*"
  env -u DOCKER_HOST docker exec -d "$BOX" sh /bench/sampler.sh "/bench/$name.csv"
  sleep 8
  "$@"
  local status=$?
  sleep 8
  env -u DOCKER_HOST docker exec "$BOX" sh -c "kill \$(cat /bench/$name.csv.pid)"
  env -u DOCKER_HOST docker cp "$BOX:/bench/$name.csv" "$run/samples-$name.csv"
  return $status
}

# Throwaway credentials for the isolated bench stack only; nothing here is a real secret.
BENCH_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$BENCH_DIR/results/bench.env" ]; then
  mkdir -p "$BENCH_DIR/results"
  cat > "$BENCH_DIR/results/bench.env" <<'ENV'
POSTGRES_USER=bench
POSTGRES_PASSWORD=bench-only-not-a-secret
POSTGRES_DB=bench
ENVIRONMENT=production
PUBLIC_BASE_URL=https://bench.invalid
GOOGLE_CLIENT_ID=bench-client
GOOGLE_CLIENT_SECRET=bench-client-secret
OWNER_EMAIL=bench-owner@example.com
AUTH_DEV_LOGIN=false
BIND_ADDRESS=0.0.0.0
HTTP_PORT=80
HTTPS_PORT=443
SITE_ADDRESS=:80
ENV
fi
