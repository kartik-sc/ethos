#!/usr/bin/env bash
# Puts a previous release back in service. Application only: the database is never downgraded,
# so the release you go back to must tolerate the newer schema (migrations are additive).
#
#   ops/rollback.sh [release id] [--login-stdin <registry user>]
#
# Without an id: after a failed deploy it re-establishes the last healthy release
# (state/current-release); otherwise it goes back to state/previous-release. The release's own compose
# file is used, and the `migrate` service is skipped on purpose: an older Alembic cannot read a
# database that a newer release already migrated.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
# shellcheck source=lib/release.sh
source "$HERE/lib/release.sh"

target=""
login_user=""
while [ $# -gt 0 ]; do
  case "$1" in
    --login-stdin) login_user="${2:?--login-stdin needs a registry user}"; shift 2 ;;
    *) target="$1"; shift ;;
  esac
done

mkdir -p "$STATE_DIR"
exec 9> "$STATE_DIR/ops.lock"
flock -w 1800 9 || die "another deploy, rollback or backup holds the lock"

if [ -z "$target" ]; then
  if [ -f "$STATE_DIR/failed-release" ]; then
    target="$(cat "$STATE_DIR/current-release" 2> /dev/null || true)"
  else
    target="$(cat "$STATE_DIR/previous-release" 2> /dev/null || true)"
  fi
fi
[ -n "$target" ] || die "no earlier release is recorded; pass a release id (ls $RELEASES_DIR)"
require_release_id "$target"
trap 'die "unexpected error on line $LINENO"' ERR
log "rollback to $target started"
check_environment
use_release "$target"
require_free_disk
[ -z "$login_user" ] || registry_login "$login_user"
compose config -q || die "compose file does not validate"
compose pull --quiet web api worker 2> /dev/null || log "images for $target are not all local and could not be pulled"
mark_attempt
compose up -d --no-build --no-deps --remove-orphans --wait --wait-timeout 180 "${APP_SERVICES[@]}" \
  || die "compose up failed during rollback"
wait_for_health
record_switch
log "rollback to $target finished"
