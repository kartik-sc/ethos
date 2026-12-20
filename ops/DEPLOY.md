# Going live: Lightsail Mumbai, Tailscale, GitHub Actions

One 2 GB / 2 vCPU Ubuntu 24.04 host (sized in [`bench/SIZING_REPORT.md`](bench/SIZING_REPORT.md)).
Nothing is provisioned yet. This page lists what you do and what the repository already does.

```
iPhone / laptop ──(Tailscale app)──► host: Tailscale Serve (HTTPS :443, *.ts.net certificate)
                                              └─► 127.0.0.1:8080  Caddy ─► api, web ─► Postgres, files
GitHub Actions ──(ephemeral tag:ci node, Tailscale SSH)──► deploy@ethos: ops/deploy.sh <release>
host ──► healthchecks.io ping (alerts you when it stops), encrypted backups ──► your bucket
```

The host listens publicly only on SSH (22), and you can close even that once Tailscale SSH works
(step 10). The app is reachable from your own devices on the tailnet, and then Google sign-in
still applies. Docker publishes only on `127.0.0.1`; `deploy.sh` refuses anything else.

**Portability.** Nothing below depends on AWS except steps 5 to 7 (creating the VM and its
firewall). `ops/provision/bootstrap.sh` runs on any Ubuntu 24.04 host. Images come from a registry
prefix in `.env` (`ETHOS_IMAGE_PREFIX`), backups go to any rclone remote, access is Tailscale.
Moving provider is in *Moving to another host* at the end.

## What costs money

| item | cost |
|---|---|
| Lightsail 2 GB plan, Mumbai | about US$12/month plus tax (confirm in the console before you click Create) |
| Static IP | free while attached to an instance |
| Lightsail snapshot (optional, manual) | billed per GB-month on the 60 GB disk, roughly US$3/month while one exists |
| Tailscale Personal, GitHub Actions and Packages, healthchecks.io, Google OAuth | free at this size (the repository is public, so Packages is free) |
| Backblaze B2 (or any S3 store) | free to 10 GB, then about US$6 per TB-month |

## Part 1: accounts and settings (no server needed, order matters little)

### 1. Tailscale

1. Create or open your tailnet at <https://login.tailscale.com>.
2. **DNS** page: turn **MagicDNS** on. Further down, under **HTTPS Certificates**, click **Enable
   HTTPS**. (This is what lets Serve issue `*.ts.net` certificates. Certificate names such as
   `ethos.<tailnet>.ts.net` are published in public certificate-transparency logs; only the name,
   never any traffic.)
3. **Access controls** (Edit file): open [`provision/tailscale-policy.jsonc`](provision/tailscale-policy.jsonc),
   replace both `OWNER` with the email you log into Tailscale with, paste it, **Save**. It defines
   `tag:ethos` (the host) and `tag:ci` (GitHub's ephemeral runner), lets your own devices reach the
   host on 443 and 22, lets CI reach only SSH as the `deploy` user, and replaces the default
   allow-everything policy. If this tailnet already carries other machines you need, merge the
   entries into the existing file instead.
4. **Settings → Trust credentials** (earlier called OAuth clients) → **Generate**: type *OAuth*,
   scope **Auth Keys: Write**, tag **tag:ci**. Copy the client ID and the secret now; the secret is
   shown once. They go into GitHub in step 3.
5. Install Tailscale on your laptop and your iPhone and sign in. The iPhone must have the VPN
   switched on (or *Connect on demand*) to reach Ethos.

### 2. Google sign-in (redirect URI comes later, in step 8)

You need a Google Cloud project with an OAuth consent screen; [`README.md`](../README.md#authentication)
has the click path. Create a **second** OAuth client of type *Web application* named
"Ethos production", separate from your local one, and leave its redirect URI for step 8, because it
contains the host name Tailscale assigns.

### 3. GitHub

Repository → **Settings**:

1. **Environments → New environment → `production`.** Optional but recommended: tick **Required
   reviewers** and add yourself (every deploy then waits for your approval) and restrict
   **Deployment branches** to `main`.
2. In that environment add **secrets** `TS_OAUTH_CLIENT_ID` and `TS_OAUTH_SECRET` (from 1.4).
3. **Secrets and variables → Actions → Variables:** add `DEPLOY_HOST` after step 7 (the
   `ethos.<tailnet>.ts.net` name). Add `DEPLOY_ENABLED` = `true` only at step 9. While it is unset,
   pushes still run the checks and build and publish the images, but nothing deploys.

## Part 2: the server

### 4. Create the Lightsail instance (AWS console, region Asia Pacific (Mumbai) `ap-south-1`)

1. **Lightsail → Instances → Create instance.** Location: Mumbai, any zone. Platform: **Linux/Unix**.
   Blueprint: **OS Only → Ubuntu 24.04 LTS**.
2. **SSH key pair:** *Change SSH key pair* → create or upload your own. Download the private key and
   keep it; you need it for the first login.
3. **Networking type:** dual-stack is fine. **Plan:** the **2 GB RAM, 2 vCPUs, 60 GB SSD** one.
   Name it `ethos`. Leave *Launch script* empty. **Create instance.**
4. **Networking → Create static IP**, attach it to `ethos`.
5. Instance → **Networking** → *IPv4 Firewall*: delete any **HTTP (80)** and **HTTPS (443)** rule.
   Edit **SSH (22)** to *Restrict to IP address* and add your current public IP. Do the same under
   *IPv6 Firewall*. (Your IP changes with some ISPs; if you lock yourself out, edit the rule in the
   console. The browser-based SSH button also needs 22 open to Lightsail's range.)

### 5. Bootstrap the host

From a checkout of this repository on your laptop (everything committed and pushed):

```sh
git archive HEAD ops | ssh -i <your-key.pem> ubuntu@<static-ip> 'mkdir -p ethos-ops && tar -x -C ethos-ops'
ssh -i <your-key.pem> ubuntu@<static-ip> 'sudo bash ethos-ops/ops/provision/bootstrap.sh'
```

It installs Docker and Tailscale from their official repositories, creates the `deploy` user and
`/srv/ethos`, a 2 GB swap file, key-only SSH, `ufw` (SSH and the tailnet only), unattended security
updates (reboot at 04:00 IST when one needs it), journald limits, and the backup and monitor
timers (not yet enabled). It prints the memory in use **before** it installs anything and again at
the end. The sizing report assumed Ubuntu + Tailscale + monitoring stay under about 515 MB;
if the final number is above roughly 400 MB, run it again with `TRIM_SNAPD=1`
(`sudo TRIM_SNAPD=1 bash ethos-ops/ops/provision/bootstrap.sh`), which removes snapd and its agents.
It is safe to run repeatedly.

### 6. Join the tailnet

```sh
sudo tailscale up --ssh --operator=deploy --advertise-tags=tag:ethos --hostname=ethos
```

Open the printed URL in your browser and approve. In the admin console, `ethos` should now show the
tag `tag:ethos` (tagged machines never need re-authentication).

### 7. Publish the app on the tailnet

```sh
sudo -iu deploy /srv/ethos/ops-bootstrap/provision/tailscale-serve.sh
```

It runs `tailscale serve --bg --https=443 http://127.0.0.1:8080` (persisted across reboots), writes
`PUBLIC_BASE_URL=https://ethos.<tailnet>.ts.net` into `/srv/ethos/.env`, and prints the exact
redirect URI for the next step. Put that host name into the GitHub variable `DEPLOY_HOST`.

### 8. Google client and `.env`

1. Google Cloud → **APIs & Services → Credentials → your "Ethos production" client** → *Authorised
   redirect URIs* → add exactly `https://ethos.<tailnet>.ts.net/api/v1/auth/google/callback`
   (the script printed it). Leave *Authorised JavaScript origins* empty.
2. On the OAuth consent screen (status **Testing** is fine for sign-in only), add yourself under
   **Test users**.
3. On the host:

   ```sh
   sudo -iu deploy nano /srv/ethos/.env
   ```

   Set `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `OWNER_EMAIL` (your Google address). The
   database password was generated for you; do not change it later without a plan.

> **To check at the first real sign-in:** Google only accepts redirect hosts under a public domain
> suffix. Several projects report Tailscale `*.ts.net` callbacks working with Serve, but I could not
> test Google itself from here. If the console or the sign-in refuses the redirect URI, stop and
> tell me: the alternative is your own domain in front of the tailnet address, which changes the
> ingress.

### 9. Check, then the first deploy

```sh
sudo bash /srv/ethos/ops-bootstrap/provision/verify.sh
```

Everything should read PASS except the two timers (WARN). Fix any FAIL first. Then:

1. Set the GitHub variable `DEPLOY_ENABLED` = `true`.
2. **Actions → Deploy → Run workflow** on `main`. If you added a required reviewer, approve it.
   It runs the checks, builds and pushes `ghcr.io/<owner>/ethos-backend` and `ethos-web` tagged
   with the commit, joins the tailnet as a temporary `tag:ci` node, copies the release to the host,
   takes a pre-deploy backup (skipped the first time), runs the migration, starts the stack and
   waits for `/api/v1/health` to report `ok`. The first run takes several minutes.
3. If the host cannot pull the images ("denied"): GitHub → your profile → **Packages** →
   `ethos-backend` → **Package settings → Manage Actions access** → add this repository with
   **Read**, and the same for `ethos-web`.
4. Open `https://ethos.<tailnet>.ts.net` on your laptop (Tailscale on), sign in with Google.
   On the iPhone: open it in Safari with Tailscale on and **Add to Home Screen**. Point the
   Shortcut's capture URL at the same address.

### 10. Backups, monitoring, then lock the door

1. **Encryption key (on your laptop, not the server):** install [age](https://age-encryption.org)
   **1.3 or newer** (`winget install FiloSottile.age` or `brew install age`; check `age --version`)
   and run `age-keygen -o ethos-backup.key`. Since 1.3 this makes a **post-quantum** key: the file is
   about 2 KB and the public key starts `age1pq1` and is about 1,950 characters long. That is
   supported (the host installs a pinned age 1.4.0, see `ops/lib/age.sh`). `age-keygen -pq=false`
   makes a classic X25519 key (`age1…`, 62 characters), also supported.

   **Fingerprint, then name the file after it.** The fingerprint is the first 16 hex characters of
   the SHA-256 of the public key. It identifies a key pair without revealing anything:

   ```sh
   age-keygen -y ethos-backup.key | tr -d '\r\n' | sha256sum | cut -c1-16     # Git Bash, Linux, macOS
   ```

   ```powershell
   $r = (age-keygen -y .\ethos-backup.key | Out-String).Trim()
   $h = [Security.Cryptography.SHA256]::Create().ComputeHash([Text.Encoding]::UTF8.GetBytes($r))
   (($h | ForEach-Object { $_.ToString('x2') }) -join '').Substring(0, 16)
   ```

   Rename the file `ethos-backup-<fingerprint>.key` and keep exactly one file per key. The public
   key (`age-keygen -y`, one line) goes into the host's `backup.env`. After the first backup the
   journal line `encrypting off-server copy for recipient <fingerprint>` and `verify.sh` print the
   fingerprint the host actually uses: it must equal the one in your file name.

   **Where the private key lives.** In your password manager as a file attachment **and** one offline
   copy (a USB stick in a drawer). Never on the host, in GitHub, in the repository folder (`*.key` is
   git-ignored as a safety net) or in the bucket. Without it the off-server backups cannot be opened,
   and nobody can recover it. When you rotate keys, keep the old private key until every backup
   encrypted to it has expired from the bucket.
2. **Storage:** Backblaze B2 (any S3-compatible store works with the same `rclone` settings):
   create a **private bucket**. Create an **application key restricted to that bucket**. The web UI's
   *Read and Write* key also allows deleting; if you want a key that cannot delete, create it with
   the B2 command line and the capabilities `listBuckets,listFiles,readFiles,writeFiles`.

   **Lifecycle rule (this one matters).** Every backup has a new, unique name and is never
   overwritten, so B2 never sees an "old version" of anything. The presets *Keep only the last
   version* and *Keep prior versions for this number of days* only delete files that were already
   hidden, which never happens here: **nothing would ever expire**. In the bucket's **Lifecycle
   Settings** choose **Use custom lifecycle rules** and add one rule:

   | field | value |
   |---|---|
   | File path (prefix) | `ethos/` (the folder in `BACKUP_RCLONE_REMOTE`; blank covers the whole bucket) |
   | Days till hide | `30` |
   | Days till delete (after hiding) | `1` |

   Copies then stay for 30 days and are removed a day later; the server does the uploading and
   B2 does the expiry, so a compromised host cannot prune history. `sudo bash
   /srv/ethos/ops-bootstrap/provision/verify.sh` reads the rule back and says whether it expires
   the copies (it needs the key to be allowed to list buckets).
3. On the host: `sudo -iu deploy nano /srv/ethos/backup.env`, set `BACKUP_AGE_RECIPIENT`,
   `BACKUP_RCLONE_REMOTE=offsite:<bucket>/ethos` and the B2 key ID and key in
   `RCLONE_CONFIG_OFFSITE_ACCOUNT` / `_KEY`. The script refuses to upload unless the copy is encrypted.
4. **Heartbeat:** create a free check at <https://healthchecks.io> (period 5 minutes, grace 10), pick
   how it should notify you (email by default, a push app is better), and put its ping URL into
   `/srv/ethos/monitor.env` as `MONITOR_PING_URL=`. Without it the monitor only records locally.
5. Turn the timers on and run the first backup by hand:

   ```sh
   sudo systemctl enable --now ethos-monitor.timer ethos-backup.timer
   sudo systemctl start ethos-backup.service && journalctl -u ethos-backup -n 30 --no-pager
   ```

   Then prove the chain on your laptop: download the newest `*.tar.age` from the bucket and run
   `age -d -i ethos-backup-<fingerprint>.key <file> | tar -t`. It must list `ethos.dump` and
   `files.tar.gz`. If it says "no identity matched any of the recipients", you are using a different
   key than the host: compare fingerprints.
6. **Close the public door (optional, recommended once 4 to 6 above are done):** from your laptop,
   `ssh ubuntu@ethos` over Tailscale must work (you are asked to re-authenticate in the browser).
   Then delete the **SSH (22)** rules from the Lightsail IPv4 and IPv6 firewalls. The host then has
   no open port at all. To get back in without Tailscale, re-add the rule in the console.
7. Optional: take a manual Lightsail snapshot now and before any plan change.

## Day to day

| to do | how |
|---|---|
| Deploy | merge or push to `main`. Checks run first; a failed check stops everything |
| See what is running | `cat /srv/ethos/state/current-release`, `tail /srv/ethos/state/deploys.log` |
| Roll back | **Actions → Rollback → Run workflow** (empty = previous release, or a 12-character commit id) |
| Health at a glance | `python3 /srv/ethos/current/ops/monitor/ethos_monitor.py --print` |
| Evidence for sizing | `python3 /srv/ethos/current/ops/monitor/ethos_monitor.py --report 7` (daily minimum available memory, memory stall, swap, disk, API and database peaks) |
| Check the host again | `sudo bash /srv/ethos/current/ops/provision/verify.sh` |
| Logs | `docker compose -p ethos logs -f api` from `/srv/ethos/current` (the login shell already exports the compose variables) |
| Backups, restore drill, host recovery | [`README.md`](README.md) |

**Rollback is application-only.** The database is never downgraded. The rollback skips the
`migrate` step on purpose, because an older release cannot read a database a newer one already
migrated. That is safe as long as migrations stay additive (add, never rename or drop in the same
release); a release that breaks that rule needs the backup restore in `ops/README.md` instead.

**Upsize to 4 GB** (from a snapshot) when `--report` or the heartbeat shows any OOM kill, memory
stall above 1% over a minute, available memory under 25% at peak, or when you add a heavy service
such as a self-hosted model. The triggers are the ones in the sizing report.

## What can fail and what happens

| situation | result |
|---|---|
| Checks fail on `main` | nothing builds, nothing deploys |
| Image build or push fails | nothing deploys |
| Host unreachable, or `tag:ci` ACL wrong | the deploy job fails at the Tailscale step; nothing changed |
| Image pull, disk space or compose validation fails | the script stops before touching anything |
| Pre-deploy backup fails | the script stops before touching anything |
| Backup cannot encrypt to `BACKUP_AGE_RECIPIENT` (wrong text, or an age older than 1.3 that reports "age-plugin-pq not found") | the run fails before anything is dumped, `last-failure` says why and the monitor alerts; fix the value, or re-run `bootstrap.sh` to reinstall the pinned age |
| Migration fails | stops with the old release still serving (the migration runs before any container is replaced) |
| New release will not become healthy | stops; no automatic rollback; run Rollback |
| Rollback target's images were pruned | pulled again from the registry with CI's short-lived token |

Every deploy and rollback is appended to `/srv/ethos/state/deploys.log`. Two releases beyond the
current one are kept on disk with their images (`KEEP_RELEASES`, default 3).

## Housekeeping

- **Images are public-repo packages:** the repository is public, so GitHub Packages storage and
  transfer are free. A new package starts **private**; leave it private. The host pulls it with the
  workflow's short-lived token (step 9.3 grants the repository access). Old versions pile up slowly,
  since layers are shared; delete versions older than the last few under your profile → Packages now
  and then.
- **Secrets that exist:** Google client secret, database password, B2 key (all in `/srv/ethos/*.env`,
  mode 600, owner `deploy`), the two Tailscale values and nothing else in GitHub. The age private key is
  only on your side. None is in the repository or in a log.
- **Who can do what:** `tag:ci` can open SSH as `deploy` and nothing else on the tailnet. `deploy`
  is in the `docker` group, which on that host is equivalent to root, so treat the `production`
  environment's secrets and the `main` branch accordingly.
- **Updating the host scripts:** `bootstrap.sh` is repeatable. After changing it or the systemd
  units, run it again from the current release: `sudo bash /srv/ethos/current/ops/provision/bootstrap.sh`.

## Moving to another host

1. Provision any Ubuntu 24.04 VPS, run steps 5 to 7 with the new machine. To keep the same
   address, **delete the old `ethos` machine from the Tailscale admin console first**, then use
   `--hostname=ethos` again; the name and therefore `PUBLIC_BASE_URL`, the Google redirect URI and
   `DEPLOY_HOST` stay unchanged. Otherwise update those three.
2. Copy `/srv/ethos/.env` and the other `*.env` files from your password manager or the old host.
3. Fetch the newest encrypted set from the bucket, decrypt it with your age key and follow
   *Restoring for real* in `ops/README.md` (skip its first backup step).
4. Run the Deploy workflow.
5. Registry, backups and monitoring need no change; a different registry only changes
   `ETHOS_IMAGE_PREFIX` and the login line in `deploy.yml`.
