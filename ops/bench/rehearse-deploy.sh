#!/usr/bin/env bash
# Rehearses the production release path inside the isolated bench box, never on the real stack:
# deploy, redeploy with a pre-deploy backup, rollback past a newer schema, a failed deploy, the
# monitor, an encrypted off-server backup, and the two proxy fixes (upload limit, forwarded proto).
#
#   MEM=2g EXTRA_IMAGES=registry:2 ops/bench/box.sh up     # once
#   docker build -t ethos-backend:rehearsal backend         # the code under test
#   ops/bench/rehearse-deploy.sh
#
# The box is the "host": /srv/ethos is laid out exactly as ops/provision/bootstrap.sh does, images
# come from a throwaway local registry, and the deploy scripts run unmodified.
set -Eeuo pipefail
export MSYS_NO_PATHCONV=1

BOX="${BOX:-ethos-bench-box}"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OLD=aaaaaaa1111
NEW=bbbbbbb2222
BAD=ccccccc3333
failures=0

dock() { env -u DOCKER_HOST docker "$@"; }
box() { dock exec -i "$BOX" bash -ec "$1"; }
pass() { printf 'PASS  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; failures=$((failures + 1)); }
expect() { local label="$1"; shift; if "$@" > /dev/null 2>&1; then pass "$label"; else fail "$label"; fi; }
inbox() { box "$1" 2>&1; }

dock inspect "$BOX" > /dev/null || { echo "start the box first: ops/bench/box.sh up" >&2; exit 1; }

echo "== preparing the host"
dock exec "$BOX" apk add --no-cache bash coreutils curl util-linux tar age rclone python3 iproute2 jq openssl > /dev/null
box 'docker ps -aq --filter label=com.docker.compose.project=ethos | xargs -r docker rm -fv > /dev/null
     docker volume ls -q --filter label=com.docker.compose.project=ethos | xargs -r docker volume rm > /dev/null
     docker network rm ethos_default > /dev/null 2>&1 || true'
box 'docker rm -f registry > /dev/null 2>&1 || true; docker run -d --name registry -p 127.0.0.1:5000:5000 registry:2 > /dev/null'
for pair in "ethos-backend:local $OLD" "ethos-backend:rehearsal $NEW"; do
  set -- $pair
  box "docker tag $1 localhost:5000/ethos-backend:$2 && docker push -q localhost:5000/ethos-backend:$2 > /dev/null
       docker tag ethos-web:local localhost:5000/ethos-web:$2 && docker push -q localhost:5000/ethos-web:$2 > /dev/null"
done
box 'rm -rf /srv/ethos && mkdir -p /srv/ethos/releases /srv/ethos/state /srv/ethos/backups
cat > /srv/ethos/.env <<ENV
POSTGRES_USER=rehearsal
POSTGRES_PASSWORD=rehearsal-only-not-a-secret
POSTGRES_DB=rehearsal
ENVIRONMENT=production
PUBLIC_BASE_URL=https://ethos.rehearsal.ts.net
GOOGLE_CLIENT_ID=fake-client
GOOGLE_CLIENT_SECRET=fake-secret
OWNER_EMAIL=owner@example.com
AUTH_DEV_LOGIN=false
SITE_ADDRESS=:80
BIND_ADDRESS=127.0.0.1
HTTP_PORT=8080
HTTPS_PORT=8443
ETHOS_IMAGE_PREFIX=localhost:5000/
ENV
chmod 600 /srv/ethos/.env'
for id in $OLD $NEW $BAD; do
  box "mkdir -p /srv/ethos/releases/$id"
  tar -C "$ROOT" --exclude=ops/bench -czf - compose.yaml Caddyfile ops \
    | dock exec -i "$BOX" tar -xzf - -C "/srv/ethos/releases/$id"
  box "chmod +x /srv/ethos/releases/$id/ops/*.sh"
done

H=/srv/ethos/releases
deploy() { box "echo token | $H/$1/ops/deploy.sh $1 --login-stdin tester"; }

echo "== first deploy ($OLD): no database yet, so no pre-deploy backup"
deploy $OLD | tail -n 4
expect "current-release is $OLD" box "[ \"\$(cat /srv/ethos/state/current-release)\" = $OLD ]"
expect "current symlink points at the release" box "[ \"\$(readlink /srv/ethos/current)\" = releases/$OLD ]"
expect "all five services run" box '[ "$(docker ps --filter label=com.docker.compose.project=ethos --format {{.Names}} | wc -l)" -eq 5 ]'
expect "api runs the $OLD image" box "docker inspect ethos-api-1 --format '{{.Config.Image}}' | grep -q ':$OLD'"
expect "nothing but Caddy is published, and only on loopback" box \
  "[ \"\$(docker ps --format '{{.Ports}}' | grep -o '[0-9.]*:[0-9]*->' | grep -vc '^127.0.0.1:')\" -eq 0 ]"

echo "== data for the pre-deploy backup and the proxy checks"
dock exec -i "$BOX" docker exec -i ethos-api-1 python - > /tmp/rehearsal-session.json <<'PY'
import json
from datetime import UTC, datetime
from app.auth import service
from app.core.config import get_settings
from app.core.db import get_sessionmaker

settings = get_settings()
with get_sessionmaker()() as db:
    row, raw = service.open_session(db, "google", settings.owner_email, datetime.now(UTC), settings)
print(json.dumps({"cookie": f"{settings.session_cookie_name}={raw}", "csrf": row.csrf_token, "origin": settings.public_base_url}))
PY
dock exec -i "$BOX" sh -c 'cat > /tmp/session.json' < /tmp/rehearsal-session.json
rm -f /tmp/rehearsal-session.json
dock exec -i "$BOX" sh -c 'cat > /tmp/api.sh' <<'SH'
S=$(cat /tmp/session.json); c=$(jq -r .cookie <<< "$S"); t=$(jq -r .csrf <<< "$S"); o=$(jq -r .origin <<< "$S")
post() { curl -s -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:8080/api/v1$1" -H "Origin: $o" -H "X-CSRF-Token: $t" -H "Cookie: $c" "${@:2}"; }
SH
box '. /tmp/api.sh
curl -s -X POST http://127.0.0.1:8080/api/v1/projects -H "Origin: $o" -H "X-CSRF-Token: $t" -H "Cookie: $c" -H "Content-Type: application/json" -d "{\"title\":\"Rehearsal\"}" | jq -r .id > /tmp/project.id'

echo "== tag race through the real stack (old code first, then new)"
race() {
  box "tag=$1"'; . /tmp/api.sh; rm -f /tmp/code.*
  for i in 1 2 3 4 5 6 7 8; do
    ( printf "%s\n" "$(post /notes -H "Content-Type: application/json" -d "{\"title\":\"race $tag $i\",\"tags\":[\"${tag}tag\"]}")" > /tmp/code.$i ) &
  done
  wait; cat /tmp/code.* | sort | uniq -c | tr "\n" " "'
}
echo "old code ($OLD): $(race old)"

echo "== redeploy ($NEW): the pre-deploy backup runs"
deploy $NEW | tail -n 5
expect "current-release is $NEW, previous is $OLD" box "[ \"\$(cat /srv/ethos/state/current-release)\" = $NEW ] && [ \"\$(cat /srv/ethos/state/previous-release)\" = $OLD ]"
expect "pre-deploy backup set exists and verified" box 'ls -d /srv/ethos/backups/predeploy/20*Z/ethos.dump && test -f /srv/ethos/backups/predeploy/last-success'
expect "the daily backup status files were not touched" box '[ ! -e /srv/ethos/backups/last-success ]'
expect "api runs the $NEW image" box "docker inspect ethos-api-1 --format '{{.Config.Image}}' | grep -q ':$NEW'"
echo "new code ($NEW): $(race new)"

echo "== upload limit through Caddy (app allows 25 MiB = 26214400 bytes)"
upload() {
  box "size=$1"'; . /tmp/api.sh; head -c $size /dev/zero > /tmp/blob
  post "/projects/$(cat /tmp/project.id)/files?filename=blob$size.bin" -H "Content-Type: application/octet-stream" --data-binary @/tmp/blob || true'
}
[ "$(upload 26214400)" = 201 ] && pass "exactly 25 MiB is accepted (Caddy used to answer 413 above 26,000,000 bytes)" || fail "25 MiB upload"
[ "$(upload 26214401)" = 413 ] && pass "one byte over is refused by the app with 413" || fail "25 MiB + 1 byte"
[ "$(upload 28000000)" = 413 ] && pass "28 MB is stopped by Caddy with 413" || fail "28 MB"

echo "== forwarded protocol from Tailscale Serve survives Caddy"
location="$(box 'curl -s -o /dev/null -D - -H "X-Forwarded-Proto: https" -H "X-Forwarded-Host: ethos.rehearsal.ts.net" http://127.0.0.1:8080/ | tr -d "\r" | grep -i "^location:"')"
[ "${location,,}" = "location: https://ethos.rehearsal.ts.net/login" ] && pass "redirect is $location" || fail "redirect was: $location"
(cd "$ROOT" && git show HEAD:Caddyfile) | dock exec -i "$BOX" sh -c 'cat > /tmp/Caddyfile.old'
box 'docker rm -f caddy-old > /dev/null 2>&1 || true
     docker run -d --name caddy-old --network ethos_default -v /tmp/Caddyfile.old:/etc/caddy/Caddyfile:ro -p 127.0.0.1:8081:80 caddy:2-alpine > /dev/null; sleep 3'
echo "before the fix: $(box 'curl -s -o /dev/null -D - -H "X-Forwarded-Proto: https" -H "X-Forwarded-Host: ethos.rehearsal.ts.net" http://127.0.0.1:8081/ | tr -d "\r" | grep -i "^location:"')"
box 'docker rm -f caddy-old > /dev/null'

echo "== rollback past a newer schema"
real_revision="$(box "docker exec ethos-db-1 psql -U rehearsal -d rehearsal -At -c 'SELECT version_num FROM alembic_version'")"
box "docker exec ethos-db-1 psql -U rehearsal -d rehearsal -c \"UPDATE alembic_version SET version_num='feedfacefeed'\" > /dev/null"
if box "echo token | $H/$OLD/ops/deploy.sh $OLD --login-stdin tester" > /tmp/old-deploy.log 2>&1; then
  fail "a normal deploy of the older release should fail against an unknown schema revision"
elif grep -q "migration failed" /tmp/old-deploy.log && grep -q "Can't locate revision" /tmp/old-deploy.log; then
  pass "a normal deploy of $OLD fails in the migration, on the unknown revision (why rollback skips migrate)"
else
  fail "the older release failed, but not in the migration"; tail -n 5 /tmp/old-deploy.log
fi
rm -f /tmp/old-deploy.log
running="$(box "docker compose -p ethos ps -a --format '{{.Service}} {{.State}} {{.Image}}' | grep -E '^(api|worker|web|caddy) running' | grep -c '$NEW\\|caddy'")"
[ "$running" = 4 ] && pass "the failed migration left api, worker, web and caddy running on $NEW" || fail "services changed by the failed deploy ($running of 4 still running)"
expect "state still says $NEW is current, with no failed marker" box "[ \"\$(cat /srv/ethos/state/current-release)\" = $NEW ] && [ ! -e /srv/ethos/state/failed-release ]"
box "/srv/ethos/current/ops/rollback.sh $OLD --login-stdin tester <<< token" | tail -n 4
expect "rolled back to $OLD, with $NEW as previous and no failed marker" box "[ \"\$(cat /srv/ethos/state/current-release)\" = $OLD ] && [ \"\$(cat /srv/ethos/state/previous-release)\" = $NEW ] && [ ! -e /srv/ethos/state/failed-release ] && docker inspect ethos-api-1 --format '{{.Config.Image}}' | grep -q ':$OLD'"
box "docker exec ethos-db-1 psql -U rehearsal -d rehearsal -c \"UPDATE alembic_version SET version_num='$real_revision'\" > /dev/null"

echo "== a deploy whose images do not exist stops before changing anything"
if box "echo token | $H/$BAD/ops/deploy.sh $BAD --login-stdin tester" > /tmp/bad-deploy.log 2>&1; then
  fail "bad release should not deploy"
elif grep -q "image pull failed" /tmp/bad-deploy.log; then
  pass "a release whose images are missing is refused at the pull"
else
  fail "bad release failed for another reason"; tail -n 5 /tmp/bad-deploy.log
fi
rm -f /tmp/bad-deploy.log
expect "state still says $OLD" box "[ \"\$(cat /srv/ethos/state/current-release)\" = $OLD ]"
expect "stack still healthy" box 'curl -fsS http://127.0.0.1:8080/api/v1/health | grep -q "\"status\":\"ok\""'

echo "== rollback with no argument after an unfinished deploy re-establishes the current release"
box "echo $BAD > /srv/ethos/state/failed-release"
box "/srv/ethos/current/ops/rollback.sh --login-stdin tester <<< token" 2>&1 | grep -E "rollback to" | head -n 2
expect "it targeted $OLD (current), then cleared the marker" box "grep -q 'rollback to $OLD finished' /srv/ethos/state/deploys.log && [ ! -e /srv/ethos/state/failed-release ]"

echo "== monitor"
box 'mkdir -p /srv/ethos/state; cd /srv/ethos/current && BACKUP_DIR=/srv/ethos/backups/predeploy ETHOS_STATE_DIR=/srv/ethos/state ETHOS_HEALTH_URL=http://127.0.0.1:8080/api/v1/health python3 ops/monitor/ethos_monitor.py --print || true'
expect "monitor wrote a metrics row" box 'ls /srv/ethos/state/metrics/*.jsonl'

echo "== encrypted off-server backup"
box 'rm -rf /tmp/age.key /tmp/offsite; age-keygen -o /tmp/age.key 2> /tmp/age.pub; recipient=$(grep -o "age1[a-z0-9]*" /tmp/age.pub)
mkdir -p /tmp/offsite
cd /srv/ethos/current
BACKUP_DIR=/srv/ethos/backups BACKUP_AGE_RECIPIENT=$recipient BACKUP_RCLONE_REMOTE=offsite:/tmp/offsite \
  RCLONE_CONFIG_OFFSITE_TYPE=local COMPOSE_PROJECT_NAME=ethos COMPOSE_ENV_FILES=/srv/ethos/.env \
  ETHOS_RELEASE=$(cat /srv/ethos/state/current-release) ops/backup.sh | tail -n 3
ls -l /tmp/offsite'
expect "an encrypted set is on the remote" box 'ls /tmp/offsite/*.tar.age'
expect "it decrypts with the private key and lists the dump" box 'age -d -i /tmp/age.key /tmp/offsite/*.tar.age | tar -t | grep -q ethos.dump'

echo
echo "$failures failure(s)"
exit "$failures"
