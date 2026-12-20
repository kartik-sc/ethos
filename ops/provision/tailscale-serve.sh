#!/usr/bin/env bash
# Publishes Caddy (loopback only) to the tailnet over HTTPS with Tailscale Serve, then records the
# resulting address in /srv/ethos/.env. Run as the deploy user after `tailscale up`:
#
#   sudo -iu deploy /srv/ethos/ops-bootstrap/provision/tailscale-serve.sh
set -Eeuo pipefail

ENV_FILE="${ETHOS_ENV_FILE:-/srv/ethos/.env}"
port="$(grep -E '^HTTP_PORT=' "$ENV_FILE" | tail -n 1 | cut -d= -f2-)"
port="${port:-8080}"

state="$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["BackendState"])')"
[ "$state" = Running ] || { echo "Tailscale is $state; run: sudo tailscale up --ssh --operator=deploy --advertise-tags=tag:ethos --hostname=ethos" >&2; exit 1; }

host="$(tailscale status --json | python3 -c 'import json,sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))')"
tailscale serve --bg --https=443 "http://127.0.0.1:$port"

if grep -qE '^PUBLIC_BASE_URL=' "$ENV_FILE"; then
  sed -i "s|^PUBLIC_BASE_URL=.*|PUBLIC_BASE_URL=https://$host|" "$ENV_FILE"
else
  printf 'PUBLIC_BASE_URL=https://%s\n' "$host" >> "$ENV_FILE"
fi

cat <<DONE

Tailscale Serve is forwarding https://$host to http://127.0.0.1:$port
PUBLIC_BASE_URL in $ENV_FILE is now https://$host

Google OAuth client, Authorised redirect URI (exactly):
  https://$host/api/v1/auth/google/callback
DONE
tailscale serve status
