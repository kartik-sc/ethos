#!/usr/bin/env bash
# Prepares a fresh Ubuntu 24.04 host to run Ethos. Provider-neutral (Lightsail, Hetzner, anything
# with apt and systemd) and safe to run again: every step checks before it changes anything.
#
#   sudo bash ops/provision/bootstrap.sh
#
# Installs Docker and Tailscale from their official repositories and a pinned, checksum-verified
# age release (the Ubuntu package is too old for post-quantum keys); creates the unprivileged
# `deploy` user and /srv/ethos; adds a 2 GB swap file; hardens SSH; enables the host firewall and
# unattended security updates; installs the backup and monitor timers (not enabled until the first
# deploy works). It does not join the tailnet or touch Google: those need the owner.
#
# Optional environment: SWAP_GB (default 2), TRIM_SNAPD=1 (remove snapd and its agents to free
# memory on a 2 GB host), AUTO_REBOOT_TIME (default 22:30 UTC = 04:00 IST).
set -Eeuo pipefail

SWAP_GB="${SWAP_GB:-2}"
AUTO_REBOOT_TIME="${AUTO_REBOOT_TIME:-22:30}"
ETHOS_HOME=/srv/ethos
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
OPS_DIR="$(dirname "$HERE")"
# shellcheck source=../lib/age.sh
. "$OPS_DIR/lib/age.sh"

say() { printf '\n==> %s\n' "$*"; }
used_mb() { free -m | awk '/^Mem:/ {print $3}'; }

[ "$(id -u)" -eq 0 ] || { echo "run as root: sudo bash $0" >&2; exit 1; }
# shellcheck disable=SC1091
. /etc/os-release
[ "${ID:-}" = ubuntu ] && [ "${VERSION_ID:-}" = 24.04 ] \
  || { echo "Ubuntu 24.04 required, found ${PRETTY_NAME:-unknown}" >&2; exit 1; }
export DEBIAN_FRONTEND=noninteractive

say "Memory in use before anything is installed: $(used_mb) MB of $(free -m | awk '/^Mem:/ {print $2}') MB"

if [ "${TRIM_SNAPD:-}" = 1 ] && command -v snap > /dev/null; then
  say "Removing snapd (TRIM_SNAPD=1)"
  for name in $(snap list 2> /dev/null | awk 'NR>1 && $1 != "snapd" && $1 !~ /^(core|bare|gtk)/ {print $1}'); do
    snap remove --purge "$name" || true
  done
  apt-get purge -y snapd > /dev/null
  apt-mark hold snapd > /dev/null
fi

say "Packages"
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg ufw unattended-upgrades rclone jq openssl \
  python3 util-linux > /dev/null

say "age $AGE_VERSION (pinned, SHA-256 verified; replaces the Ubuntu package)"
if dpkg -s age > /dev/null 2>&1; then
  apt-get purge -y -qq age > /dev/null
fi
install_age

say "Docker Engine and Compose (official repository)"
install -m 0755 -d /etc/apt/keyrings
if [ ! -s /etc/apt/keyrings/docker.asc ]; then
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
fi
printf 'deb [arch=%s signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu %s stable\n' \
  "$(dpkg --print-architecture)" "$VERSION_CODENAME" > /etc/apt/sources.list.d/docker.list
apt-get update -qq
apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin > /dev/null
install -d /etc/docker
daemon_json='{
  "log-driver": "json-file",
  "log-opts": { "max-size": "10m", "max-file": "5" },
  "live-restore": true
}'
if [ "$(cat /etc/docker/daemon.json 2> /dev/null)" != "$daemon_json" ]; then
  printf '%s\n' "$daemon_json" > /etc/docker/daemon.json
  systemctl restart docker
fi
systemctl enable --now docker > /dev/null

say "Tailscale (official repository). Joining the tailnet is a separate step that needs you."
if [ ! -s /usr/share/keyrings/tailscale-archive-keyring.gpg ]; then
  curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${VERSION_CODENAME}.noarmor.gpg" \
    -o /usr/share/keyrings/tailscale-archive-keyring.gpg
fi
curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/${VERSION_CODENAME}.tailscale-keyring.list" \
  -o /etc/apt/sources.list.d/tailscale.list
apt-get update -qq
apt-get install -y -qq tailscale > /dev/null
systemctl enable --now tailscaled > /dev/null

say "deploy user and /srv/ethos"
id deploy > /dev/null 2>&1 || useradd --create-home --shell /bin/bash deploy
usermod -aG docker,systemd-journal deploy
passwd -l deploy > /dev/null
install -d -o deploy -g deploy -m 0750 "$ETHOS_HOME" "$ETHOS_HOME/releases" "$ETHOS_HOME/state" \
  "$ETHOS_HOME/backups"
if [ "$OPS_DIR" != "$ETHOS_HOME/ops-bootstrap" ]; then
  rm -rf "$ETHOS_HOME/ops-bootstrap"
  cp -a "$OPS_DIR" "$ETHOS_HOME/ops-bootstrap"
  chown -R deploy:deploy "$ETHOS_HOME/ops-bootstrap"
fi

if [ ! -f "$ETHOS_HOME/.env" ]; then
  umask 077
  sed "s/__GENERATED__/$(openssl rand -hex 24)/" "$HERE/env.production.example" > "$ETHOS_HOME/.env"
  chown deploy:deploy "$ETHOS_HOME/.env"
  chmod 600 "$ETHOS_HOME/.env"
fi
for file in backup monitor; do
  [ -f "$ETHOS_HOME/$file.env" ] || install -m 600 -o deploy -g deploy "$HERE/$file.env.example" "$ETHOS_HOME/$file.env"
done

say "Swap file (${SWAP_GB} GB)"
if [ -z "$(swapon --show --noheadings)" ]; then
  fallocate -l "${SWAP_GB}G" /swapfile
  chmod 600 /swapfile
  mkswap /swapfile > /dev/null
  swapon /swapfile
  grep -q '^/swapfile ' /etc/fstab || echo '/swapfile none swap sw 0 0' >> /etc/fstab
fi
printf 'vm.swappiness=10\nvm.vfs_cache_pressure=50\n' > /etc/sysctl.d/60-ethos.conf
sysctl -q -p /etc/sysctl.d/60-ethos.conf

say "Log size limits"
install -d /etc/systemd/journald.conf.d
printf '[Journal]\nSystemMaxUse=200M\n' > /etc/systemd/journald.conf.d/ethos.conf
systemctl restart systemd-journald

say "SSH: keys only"
printf 'PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin prohibit-password\nMaxAuthTries 3\nLoginGraceTime 30\n' \
  > /etc/ssh/sshd_config.d/10-ethos.conf
if sshd -t; then
  systemctl reload ssh
else
  rm -f /etc/ssh/sshd_config.d/10-ethos.conf
  echo "sshd rejected the hardening drop-in; removed it" >&2
fi

say "Firewall (ufw): SSH and the tailnet only"
ufw default deny incoming > /dev/null
ufw default allow outgoing > /dev/null
ufw allow 22/tcp > /dev/null
ufw allow in on tailscale0 > /dev/null
ufw --force enable > /dev/null

say "Unattended security updates, reboot at ${AUTO_REBOOT_TIME} UTC when one needs it"
printf 'APT::Periodic::Update-Package-Lists "1";\nAPT::Periodic::Unattended-Upgrade "1";\n' \
  > /etc/apt/apt.conf.d/20auto-upgrades
printf 'Unattended-Upgrade::Automatic-Reboot "true";\nUnattended-Upgrade::Automatic-Reboot-Time "%s";\nUnattended-Upgrade::Remove-Unused-Dependencies "true";\n' \
  "$AUTO_REBOOT_TIME" > /etc/apt/apt.conf.d/52-ethos-upgrades

say "Backup and monitor timers (installed, not enabled until the first deploy works)"
install -m 0644 "$OPS_DIR"/systemd/ethos-* /etc/systemd/system/
systemctl daemon-reload
printf 'export COMPOSE_ENV_FILES=%s/.env,%s/state/release.env\nexport COMPOSE_PROJECT_NAME=ethos\nexport BACKUP_DIR=%s/backups\n' \
  "$ETHOS_HOME" "$ETHOS_HOME" "$ETHOS_HOME" > /etc/profile.d/ethos.sh

say "Done. Memory in use now, with Docker and Tailscale idle and Ethos not running: $(used_mb) MB"
cat <<NEXT

Next (ops/DEPLOY.md, step 5 onwards):
  1. sudo tailscale up --ssh --operator=deploy --advertise-tags=tag:ethos --hostname=ethos
  2. sudo -iu deploy $ETHOS_HOME/ops-bootstrap/provision/tailscale-serve.sh
  3. fill GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET and OWNER_EMAIL in $ETHOS_HOME/.env
  4. sudo bash $ETHOS_HOME/ops-bootstrap/provision/verify.sh
NEXT
