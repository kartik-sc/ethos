#!/usr/bin/env bash
# Opens two owner sessions (desktop, iPhone) in the bench database and one capture token.
# Writes results/sessions.json. The values are throwaway, for the isolated bench stack only.
set -Eeuo pipefail
cd "$(dirname "$0")"
source lib.sh
RUN_DIR="${RUN_DIR:-results}"
BENCH_ENV="$(cygpath -m "$PWD/results/bench.env")"
bcompose exec -T api python - <<'PY' > "$RUN_DIR/sessions.json"
import json
from datetime import UTC, datetime
from app.auth import service
from app.core.config import get_settings
from app.core.db import get_sessionmaker

settings = get_settings()
out = {"cookie_name": settings.session_cookie_name, "origin": settings.public_base_url}
with get_sessionmaker()() as db:
    for actor in ("desktop", "phone"):
        row, raw = service.open_session(db, "google", settings.owner_email, datetime.now(UTC), settings)
        out[actor] = {"cookie": raw, "csrf": row.csrf_token}
print(json.dumps(out))
PY
IP="$(docker inspect -f '{{.NetworkSettings.IPAddress}}' "$BOX")"
docker run --rm -i -v "$(cygpath -m "$PWD/$RUN_DIR"):/bench" ethos-backend:local python - "$IP" <<'PY'
import json, sys, httpx
path = "/bench/sessions.json"
s = json.load(open(path))
d = s["desktop"]
r = httpx.post(f"http://{sys.argv[1]}/api/v1/integration-tokens", json={"name": "bench shortcut"},
    headers={"Origin": s["origin"], "X-CSRF-Token": d["csrf"]}, cookies={s["cookie_name"]: d["cookie"]})
print(r.status_code, r.text[:300], file=sys.stderr)
s["capture_token"] = r.json().get("token")
json.dump(s, open(path, "w"))
PY
