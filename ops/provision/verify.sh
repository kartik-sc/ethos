#!/usr/bin/env bash
# Read-only checklist for a provisioned Ethos host. Prints PASS/WARN/FAIL per line and exits with
# the number of failures. Run it after bootstrap, after the first deploy, and whenever in doubt.
#
#   sudo bash /srv/ethos/ops-bootstrap/provision/verify.sh
# shellcheck disable=SC1090,SC1091,SC2015  # `pass` cannot fail, so `a && pass || fail` is an if/else here
set -u

ETHOS_HOME=/srv/ethos
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
. "$HERE/../lib/age.sh"
failures=0
pass() { printf 'PASS  %s\n' "$*"; }
warn() { printf 'WARN  %s\n' "$*"; }
fail() { printf 'FAIL  %s\n' "$*"; failures=$((failures + 1)); }
check() { local label="$1"; shift; if "$@" > /dev/null 2>&1; then pass "$label"; else fail "$label"; fi; }

. /etc/os-release
[ "${VERSION_ID:-}" = 24.04 ] && pass "Ubuntu 24.04" || fail "Ubuntu 24.04 (found ${PRETTY_NAME:-?})"

swap_mb="$(free -m | awk '/^Swap:/ {print $2}')"
[ "${swap_mb:-0}" -ge 1900 ] && pass "swap ${swap_mb} MB" || fail "swap is ${swap_mb:-0} MB, expected 2048"
[ "$(sysctl -n vm.swappiness)" -le 10 ] && pass "vm.swappiness $(sysctl -n vm.swappiness)" || warn "vm.swappiness is $(sysctl -n vm.swappiness)"

check "docker running" systemctl is-active --quiet docker
compose_version="$(docker compose version --short 2> /dev/null || true)"
[ -n "$compose_version" ] && pass "docker compose $compose_version" || fail "docker compose plugin missing"
check "docker live-restore on" grep -q '"live-restore": true' /etc/docker/daemon.json
id -nG deploy 2> /dev/null | grep -qw docker && pass "deploy user is in the docker group" || fail "deploy user missing or not in docker group"

ufw status 2> /dev/null | grep -q '^Status: active' && pass "ufw active" || fail "ufw not active"
if command -v sshd > /dev/null; then
  [ "$(sshd -T 2> /dev/null | awk '/^passwordauthentication/ {print $2}')" = no ] && pass "ssh password login off" || fail "ssh password login is on"
fi
check "unattended-upgrades enabled" systemctl is-enabled --quiet unattended-upgrades

if command -v tailscale > /dev/null; then
  ts_json="$(tailscale status --json 2> /dev/null || true)"
  ts_state="$(printf '%s' "$ts_json" | python3 -c 'import json,sys; print(json.load(sys.stdin)["BackendState"])' 2> /dev/null || echo unknown)"
  [ "$ts_state" = Running ] && pass "tailscale running" || fail "tailscale is $ts_state"
  printf '%s' "$ts_json" | python3 -c 'import json,sys; sys.exit(0 if "tag:ethos" in (json.load(sys.stdin)["Self"].get("Tags") or []) else 1)' 2> /dev/null \
    && pass "tailscale node tagged tag:ethos" || fail "tailscale node is not tagged tag:ethos"
  tailscale serve status 2> /dev/null | grep -q '127.0.0.1' && pass "tailscale serve forwards to loopback" || fail "tailscale serve not configured (run tailscale-serve.sh)"
else
  fail "tailscale not installed"
fi

if [ -f "$ETHOS_HOME/.env" ]; then
  [ "$(stat -c %a "$ETHOS_HOME/.env")" = 600 ] && pass ".env mode 600" || fail ".env must be mode 600"
  for key in POSTGRES_PASSWORD PUBLIC_BASE_URL GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET OWNER_EMAIL ETHOS_IMAGE_PREFIX; do
    value="$(grep -E "^$key=" "$ETHOS_HOME/.env" | tail -n 1 | cut -d= -f2-)"
    { [ -n "$value" ] && [ "$value" != __GENERATED__ ]; } && pass ".env has $key" || fail ".env is missing $key"
  done
  grep -qE '^AUTH_DEV_LOGIN=true' "$ETHOS_HOME/.env" && fail "AUTH_DEV_LOGIN=true in .env"
else
  fail "$ETHOS_HOME/.env does not exist (run bootstrap.sh)"
fi

public="$(ss -H -ltn | awk '{print $4}' | grep -vE '^(127\.|\[::1\]|100\.|\[fd7a:115c:a1e0)|:22$' || true)"
[ -z "$public" ] && pass "nothing listens beyond loopback, the tailnet and SSH" || fail "public listeners: $(echo "$public" | tr '\n' ' ')"

used="$(free -m | awk '/^Mem:/ {print $3}')"
total="$(free -m | awk '/^Mem:/ {print $2}')"
if [ -n "$(docker compose -p ethos ps -q 2> /dev/null)" ]; then
  warn "ethos is running, so ${used} of ${total} MB in use includes it; the baseline check applies before the first deploy"
elif [ "$used" -le 400 ]; then
  pass "baseline memory ${used} MB (target <= 400, budget 515)"
elif [ "$used" -le 515 ]; then
  warn "baseline memory ${used} MB is inside the 515 MB budget but above the 400 MB target; consider TRIM_SNAPD=1"
else
  fail "baseline memory ${used} MB exceeds the 515 MB budget in ops/bench/SIZING_REPORT.md"
fi

backup_env="$ETHOS_HOME/backup.env"
unit_age="$(systemctl show ethos-backup.service -p Environment --value 2> /dev/null | tr ' ' '\n' | sed -n 's/^BACKUP_AGE_BIN=//p')"
[ "$unit_age" = "$AGE_INSTALL_DIR/age" ] && pass "ethos-backup.service pins $unit_age" \
  || fail "ethos-backup.service does not pin $AGE_INSTALL_DIR/age (re-run bootstrap.sh to reinstall the units)"
age_version="$("$AGE_INSTALL_DIR/age" --version 2> /dev/null | head -n 1)"
[ "${age_version#v}" = "$AGE_VERSION" ] && pass "age $age_version (pinned, supports post-quantum keys)" \
  || fail "age at $AGE_INSTALL_DIR is '${age_version:-missing}', expected $AGE_VERSION (re-run bootstrap.sh)"
dpkg -s age > /dev/null 2>&1 && warn "the Ubuntu age package is installed; bootstrap.sh removes it so only $AGE_INSTALL_DIR/age exists"
if [ -r "$backup_env" ]; then
  recipient="$(grep -E '^BACKUP_AGE_RECIPIENT=' "$backup_env" | tail -n 1 | cut -d= -f2-)"
  if [ -z "$recipient" ]; then
    warn "BACKUP_AGE_RECIPIENT is empty: backups stay on this host only"
  elif check_age_recipient "$AGE_INSTALL_DIR/age" "$recipient" 2> /dev/null; then
    pass "age can encrypt to the configured recipient; fingerprint $(recipient_fingerprint "$recipient") must equal the one in your private key's file name"
  else
    fail "age cannot encrypt to BACKUP_AGE_RECIPIENT (it must be the public key from age-keygen -y)"
  fi
  if grep -qE '^BACKUP_RCLONE_REMOTE=.+' "$backup_env"; then
    lifecycle="$( (set -a; . "$backup_env"; set +a; python3 "$HERE/../lib/b2_lifecycle.py") 2>&1)"
    case $? in
      0) pass "bucket lifecycle: $lifecycle" ;;
      3) warn "bucket lifecycle not checked (not Backblaze B2): make sure the rule expires uniquely named files after at least 7 days" ;;
      *) warn "bucket lifecycle: $lifecycle (ops/DEPLOY.md, step 10.2)" ;;
    esac
  fi
else
  warn "$backup_env is not readable by this user; run verify.sh with sudo to check the backup settings"
fi

for timer in ethos-backup ethos-monitor; do
  systemctl is-enabled --quiet "$timer.timer" 2> /dev/null && pass "$timer.timer enabled" || warn "$timer.timer not enabled yet (enable after the first deploy works)"
done

printf '\n%s failure(s)\n' "$failures"
exit "$failures"
