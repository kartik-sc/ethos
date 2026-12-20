#!/usr/bin/env bash
# Deploys one release that CI already built and shipped to $ETHOS_HOME/releases/<id>/.
#
#   ops/deploy.sh <release id> [--login-stdin <registry user>]
#
# With --login-stdin the registry token is read from stdin (CI passes its short-lived token) and
# the host logs out again on exit. Nothing is rolled back automatically: when a step fails the
# script says so and stops, and `ops/rollback.sh` is a separate, deliberate action.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=lib/release.sh
source "$HERE/lib/release.sh"

release="${1:?usage: ops/deploy.sh <release id> [--login-stdin <user>]}"
login_user=""
[ "${2:-}" != --login-stdin ] || login_user="${3:?--login-stdin needs a registry user}"

mkdir -p "$STATE_DIR"
exec 9> "$STATE_DIR/ops.lock"
flock -w 1800 9 || die "another deploy, rollback or backup holds the lock"

require_release_id "$release"
trap 'die "unexpected error on line $LINENO"' ERR
log "deploy $release started"
check_environment
use_release "$release"
require_free_disk
[ -z "$login_user" ] || registry_login "$login_user"
compose config -q || die "compose file does not validate"
pull_images
backup_before_change
# Compose recreates api, worker and caddy before it runs `migrate`, so a failing migration inside
# `up` would leave them stopped. Migrating first means a failure here changes nothing that serves.
log "migrating the database"
compose up -d --no-build --wait db || die "database did not start"
compose run --rm --no-deps migrate || die "migration failed; the running release was not touched"
log "starting $release"
mark_attempt
compose up -d --no-build --remove-orphans --wait --wait-timeout 180 \
  || die "compose up failed; running services may be a mix of old and new. ops/rollback.sh returns to the last healthy release"
wait_for_health
record_switch
prune_old_releases
log "deploy $release finished"
