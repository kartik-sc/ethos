#!/usr/bin/env bash
# Shared by deploy.sh and rollback.sh. Sourced, never run. Runs on the production host as the
# deploy user.
#
# Host layout (ETHOS_HOME, default /srv/ethos):
#   .env                    secrets and configuration, mode 600, never in a release
#   releases/<id>/          compose.yaml, Caddyfile and ops/ of one release
#   current                 symlink to the active release
#   state/                  current-release (last healthy), previous-release, failed-release (an
#                           attempt that did not finish), release.env, deploys.log, ops.lock
#   backups/                daily sets; backups/predeploy/ holds the sets taken before deploys

ETHOS_HOME="${ETHOS_HOME:-/srv/ethos}"
ETHOS_ENV_FILE="$ETHOS_HOME/.env"
STATE_DIR="$ETHOS_HOME/state"
RELEASES_DIR="$ETHOS_HOME/releases"
KEEP_RELEASES="${KEEP_RELEASES:-3}"
# shellcheck disable=SC2034  # read by rollback.sh
APP_SERVICES=(db api worker web caddy)

log() {
  printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" | tee -a "$STATE_DIR/deploys.log" >&2
}

die() {
  log "FAILED: $*"
  exit 1
}

env_value() {
  local line
  line="$(grep -E "^$1=" "$ETHOS_ENV_FILE" | tail -n 1 || true)"
  line="${line#*=}"
  line="${line%\"}"
  printf '%s' "${line#\"}"
}

require_release_id() {
  [[ "$1" =~ ^[0-9a-f]{7,40}$ ]] || die "not a release id: $1"
}

check_environment() {
  [ -f "$ETHOS_ENV_FILE" ] || die "$ETHOS_ENV_FILE does not exist"
  [[ "$(stat -c %a "$ETHOS_ENV_FILE")" =~ ^[46]00$ ]] || die "$ETHOS_ENV_FILE must be mode 600"
  local key missing=()
  for key in POSTGRES_USER POSTGRES_PASSWORD POSTGRES_DB GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET \
    OWNER_EMAIL PUBLIC_BASE_URL ETHOS_IMAGE_PREFIX; do
    [ -n "$(env_value "$key")" ] || missing+=("$key")
  done
  [ "${#missing[@]}" -eq 0 ] || die "missing in .env: ${missing[*]}"
  [ "$(env_value ENVIRONMENT)" = production ] || die "ENVIRONMENT must be production"
  [ "$(env_value AUTH_DEV_LOGIN)" != true ] || die "AUTH_DEV_LOGIN must not be true"
  [[ "$(env_value PUBLIC_BASE_URL)" == https://* ]] || die "PUBLIC_BASE_URL must be https"
  if [ "$(env_value BIND_ADDRESS)" != 127.0.0.1 ] && [ "$(env_value ETHOS_ALLOW_PUBLIC_BIND)" != true ]; then
    die "BIND_ADDRESS must be 127.0.0.1 (ingress is Tailscale Serve); set ETHOS_ALLOW_PUBLIC_BIND=true to override"
  fi
}

use_release() {
  RELEASE="$1"
  RELEASE_DIR="$RELEASES_DIR/$RELEASE"
  [ -f "$RELEASE_DIR/compose.yaml" ] || die "release $RELEASE is not on this host"
  export ETHOS_RELEASE="$RELEASE" ETHOS_PULL_POLICY=missing
  export COMPOSE_ENV_FILES="$ETHOS_ENV_FILE"
  export COMPOSE_PROJECT_NAME=ethos
}

compose() {
  docker compose --project-directory "$RELEASE_DIR" -f "$RELEASE_DIR/compose.yaml" "$@"
}

registry_login() {
  local user="$1" registry
  registry="$(env_value ETHOS_IMAGE_PREFIX)"
  registry="${registry%%/*}"
  docker login "$registry" --username "$user" --password-stdin > /dev/null \
    || die "registry login failed"
  # shellcheck disable=SC2064
  trap "docker logout '$registry' > /dev/null 2>&1 || true" EXIT
}

require_free_disk() {
  local free_gb
  free_gb="$(df --output=avail -BG /var/lib/docker | tail -n 1 | tr -dc '0-9')"
  [ "$free_gb" -ge 3 ] || die "only ${free_gb} GB free on /var/lib/docker; need 3"
}

pull_images() {
  log "pulling images for $RELEASE"
  compose pull --quiet migrate web || die "image pull failed for $RELEASE"
}

backup_before_change() {
  if [ -z "$(compose ps -q db 2> /dev/null)" ]; then
    log "no running database; skipping the pre-deploy backup"
    return
  fi
  if [ "${ETHOS_SKIP_PREDEPLOY_BACKUP:-}" = 1 ]; then
    log "pre-deploy backup skipped on request"
    return
  fi
  log "pre-deploy backup"
  BACKUP_DIR="$ETHOS_HOME/backups/predeploy" BACKUP_RETAIN_DAYS=3 \
    BACKUP_AGE_RECIPIENT="" BACKUP_RCLONE_REMOTE="" \
    "$RELEASE_DIR/ops/backup.sh" > /dev/null || die "pre-deploy backup failed; nothing was changed"
}

# A release is only "current" once it has come up healthy. Until then it is recorded as the
# attempt, so a deploy that dies half-way never mislabels what is actually serving traffic.
mark_attempt() {
  printf '%s\n' "$RELEASE" > "$STATE_DIR/failed-release"
}

record_switch() {
  local active=""
  [ -f "$STATE_DIR/current-release" ] && active="$(cat "$STATE_DIR/current-release")"
  if [ -n "$active" ] && [ "$active" != "$RELEASE" ]; then
    printf '%s\n' "$active" > "$STATE_DIR/previous-release"
  fi
  printf '%s\n' "$RELEASE" > "$STATE_DIR/current-release"
  printf 'ETHOS_RELEASE=%s\nETHOS_PULL_POLICY=missing\n' "$RELEASE" > "$STATE_DIR/release.env"
  ln -sfn "releases/$RELEASE" "$ETHOS_HOME/current"
  rm -f "$STATE_DIR/failed-release"
}

wait_for_health() {
  local port url status
  port="$(env_value HTTP_PORT)"
  url="http://127.0.0.1:${port:-80}/api/v1/health"
  for _ in $(seq 45); do
    status="$(curl -fsS -m 5 "$url" 2> /dev/null | grep -o '"status":"[a-z]*"' | head -n 1 || true)"
    if [ "$status" = '"status":"ok"' ]; then
      log "healthy: $url"
      return
    fi
    sleep 2
  done
  die "$url did not report ok within 90 s (last: ${status:-no answer}). Nothing was rolled back; run ops/rollback.sh to return to the last healthy release"
}

prune_old_releases() {
  local keep=() id dir
  # shellcheck disable=SC2012  # release ids are validated hex
  mapfile -t keep < <(ls -1t "$RELEASES_DIR" | head -n "$KEEP_RELEASES")
  for id in "$(cat "$STATE_DIR/current-release")" "$(cat "$STATE_DIR/previous-release" 2> /dev/null || true)"; do
    [ -z "$id" ] || keep+=("$id")
  done
  for dir in "$RELEASES_DIR"/*/; do
    id="$(basename "$dir")"
    [[ " ${keep[*]} " == *" $id "* ]] || rm -rf "${dir:?}"
  done
  local image
  while read -r image; do
    [[ " ${keep[*]} " == *" ${image##*:} "* ]] || docker rmi "$image" > /dev/null 2>&1 || true
  done < <(docker image ls --format '{{.Repository}}:{{.Tag}}' | grep -E '(^|/)ethos-(backend|web):[0-9a-f]{7,40}$' || true)
  docker image prune -f > /dev/null
}
