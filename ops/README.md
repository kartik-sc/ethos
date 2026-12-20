# Ethos operations

Run everything from the repository root on the host that runs `docker compose` (on the production
host that is `/srv/ethos/current`). Nothing here restores data or rolls back automatically; each
recovery step is a deliberate, manual action. Provisioning and go-live are in [`DEPLOY.md`](DEPLOY.md).

## Backups

`ops/backup.sh` makes one backup set in `backups/<UTC timestamp>/`:

| File | Contents | Check |
|---|---|---|
| `ethos.dump` | `pg_dump -Fc` of the database | `pg_restore --list` reads it back |
| `files.tar.gz` | the `files` volume (uploaded project files) | `tar -t` reads it back |
| `SHA256SUMS` | checksums of both | used by the restore drill |

Local sets older than `BACKUP_RETAIN_DAYS` (default 7) are pruned, but the newest seven are
always kept, so a week of failed runs never deletes the last good backups. A run writes
`backups/last-success` or `backups/last-failure` and exits non-zero on failure.

**Daily schedule (VPS).** `ethos-backup.timer` (installed by `provision/bootstrap.sh`, enabled
by you after the first deploy) runs `ops/backup.sh` at 02:30 IST under a shared lock, so it never
overlaps a deploy. Settings live in `/srv/ethos/backup.env`; sets go to `/srv/ethos/backups`.
`journalctl -u ethos-backup` shows the last run. Deploys take their own short-lived set into
`backups/predeploy/` (newest three kept) so they never push a daily set out of the seven.

Failure alerts: `ethos-monitor.timer` reads `last-success` / `last-failure` every minute and
pings your heartbeat URL as failed when the last backup failed or is more than 50 hours old
(warning from 26 hours). WhatsApp alerts wait for a provider.

**Off-server copy.** `rclone` comes from apt; `age` is a pinned, SHA-256-verified 1.4.0 release in
`/usr/local/bin` (the Ubuntu package is 1.1.1 and cannot encrypt to the post-quantum keys that
`age-keygen` makes by default). The bootstrap removes the apt package, and the backup unit sets
`BACKUP_AGE_BIN=/usr/local/bin/age`, so the executable is never picked by `PATH`. In
`/srv/ethos/backup.env`:

```sh
BACKUP_AGE_RECIPIENT=age1...          # public key; the private key never lives on the VPS
BACKUP_RCLONE_REMOTE=offsite:bucket/ethos
RCLONE_CONFIG_OFFSITE_TYPE=b2         # or s3 for any S3-compatible store; keys in the same file
```

Before dumping anything the script proves that age can encrypt to the recipient (a one-word
probe; nothing is printed but the verdict) and logs the recipient's fingerprint. A bad recipient, a
private key pasted by mistake, or an age that is too old fails the run immediately, records
`last-failure` for the monitor and leaves no files behind. The script then uploads an encrypted copy
of each set and verifies it with `rclone check`. It refuses to upload unencrypted.

Remote retention is the bucket's lifecycle rule, not the server's, so a compromised host cannot
prune history. The rule must **hide** files after N days and delete them a day later; the "keep
prior versions" presets never expire uniquely named files (`ops/DEPLOY.md`, step 10.2). Keep the age
private key offline, separate from the OAuth token encryption key, named after its fingerprint, and
test decrypting one copy after setup: `age -d -i ethos-backup-<fingerprint>.key set.tar.age | tar -t`.

Tests: `bash ops/test/age-backup.test.sh` (install checksum, key round trips, preflight, `backup.sh`
end to end with stubbed docker/rclone) and `python3 -m unittest discover -s ops/lib` run in CI; the
whole chain is also exercised by `bench/rehearse-deploy.sh`.

**Manual export** at any time: run `ops/backup.sh` and copy the newest set.

## Restore drill

Monthly, and after any change to backups or migrations:

```sh
ops/restore-drill.sh backups/<set>
```

It checks the checksums, starts a throwaway PostgreSQL container with the same image as the
stack and no published ports, restores the dump into it, and then:

- validates every foreign key;
- compares every table with the live database by row count and content digest. The worker
  writes `calendar_blocks` and `service_heartbeats` continuously, so those are count-only;
- checks each uploaded file's stored checksum and size against the unpacked archive.

Any mismatch makes the script exit non-zero. The container and the unpacked files are removed
afterwards, and the live database is never touched. Run it right after `ops/backup.sh` or on a
quiet system, otherwise live tables that users edit will show `DIFFERS`.

**Verified 2026-11-08** (set `20261108T065255Z`, one project file, 4 notes, 3 note links, 7
versions): all 17 foreign keys valid; 19 of 20 tables match by digest, the 20th
(`service_heartbeats`) is volatile. Two negative tests failed as they should: a tampered file
blob (with the outer checksums recomputed) and a live note edit. Both were reverted.

## Rehearsing a full restore in isolation

The drill checks the backup. To rehearse the recovery steps below, bring up a second compose
project with its own volumes and ports. It never shares state with the live stack:

```sh
export COMPOSE_PROJECT_NAME=ethos-drill HTTP_PORT=8081 HTTPS_PORT=8444 POSTGRES_PORT=5443
docker compose up -d --build --wait
```

Then run *Restoring for real* below, skipping its first `ops/backup.sh` step, which would
overwrite `backups/last-success` with the rehearsal state. Tear it down with
`docker compose down -v` while `COMPOSE_PROJECT_NAME` is still set. That removes only the
`ethos-drill_*` volumes.

**Verified 2026-11-08** with set `20261108T065255Z`: the restored database matched live on 19 of
20 tables (`service_heartbeats` differs because the rehearsal worker writes it). The uploaded file
downloaded byte-for-byte identical to the original, and a linked note's API JSON (title, folder,
tags, version, content) was identical to live.

## Restoring for real

On the production host the sets are in `/srv/ethos/backups` (and `backups/predeploy`), so read
`backups/<set>` below as `/srv/ethos/backups/<set>`.

Only when the owner decides the live data is lost or wrong. Take a fresh backup of the current
state first, even if it looks broken. On Windows, run these from Git Bash with
`MSYS_NO_PATHCONV=1` set. Otherwise the `-v` path is rewritten and the file step fails. Check
the exit status of each step, since the file step's failure does not stop the sequence on its
own.

```sh
ops/backup.sh                                   # keep what is there now
docker compose stop api worker web              # nothing writes during the restore
docker compose exec -T db sh -c 'dropdb -U "$POSTGRES_USER" "$POSTGRES_DB" && createdb -U "$POSTGRES_USER" "$POSTGRES_DB"'
docker compose exec -T db sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner --exit-on-error' < backups/<set>/ethos.dump
docker compose run --rm --no-deps -v "$PWD/backups/<set>:/restore:ro" worker \
  sh -c 'find /data/files -mindepth 1 -delete && tar -xzf /restore/files.tar.gz -C /data/files'
docker compose up -d --wait                     # migrate runs first and brings the schema up to date
```

Afterwards, spot-check the restored data: row counts for the main tables, one note, and one
uploaded file downloaded through the API. `ops/restore-drill.sh` checks the backup set itself,
not the live database, so it does not replace these checks.

## Releases, deploys and application rollback

On the host, `/srv/ethos` holds `releases/<id>/` (compose file, Caddyfile and these scripts for one
commit), `current` (a symlink to the active release), `state/` and the `.env` files. A release id
is the first 12 characters of the commit; images are `${ETHOS_IMAGE_PREFIX}ethos-backend:<id>` and
`ethos-web:<id>`.

`ops/deploy.sh <id>` (the Deploy workflow runs it) checks the `.env`, free disk and the compose
file, pulls the images, takes a pre-deploy backup, runs the **migration on its own first** (a failing
migration therefore leaves the running release serving; Compose would otherwise have stopped it
before reaching the migration), then replaces the services, waits for `/api/v1/health` to report `ok`
and only then records the release as current. It stops at the first failure and does **not** roll
back. `state/failed-release` records an attempt that began replacing containers.

To go back, run the **Rollback** workflow, or on the host:

```sh
/srv/ethos/current/ops/rollback.sh              # last healthy release if a deploy failed, otherwise the previous one
/srv/ethos/current/ops/rollback.sh <id>         # a specific release still in /srv/ethos/releases
```

It uses that release's own compose file and **skips `migrate`**: an older Alembic cannot read a
database that a newer release already migrated, so running it would fail. The database is never
downgraded, which makes rollback safe only while migrations are additive. A migration that is not
needs the restore procedure above. `bench/rehearse-deploy.sh` exercises deploy, a failing migration,
rollback past a newer schema, an unreachable image and rollback with no argument in an isolated box.

## Service failures

- **Database container stops:** `restart: unless-stopped` restarts it; check with
  `docker compose ps` and `curl -s localhost/api/v1/health`. If it keeps failing, read
  `docker compose logs db`; do not restore unless the data is actually damaged.
- **Worker stalls:** `/api/v1/health` reports the worker as degraded after three missed
  heartbeats; `docker compose restart worker`.
- **Disk filling:** `docker system df`, `du -sh backups`; logs rotate at 10 MB × 5 per container.

## Host recovery (VPS lost)

1. Provision a new Ubuntu 24.04 host and follow `DEPLOY.md` steps 5 to 7 (bootstrap, join the
   tailnet as `ethos`, Serve). Delete the dead machine in the Tailscale console first to keep the
   same address.
2. Restore `/srv/ethos/.env`, `backup.env` and `monitor.env` from your password manager.
3. Fetch the newest set from the bucket, decrypt it with the age private key, and follow
   *Restoring for real* (skipping the first backup step) after the first deploy has created the stack.
4. Run the Deploy workflow; enable the two timers.
