# Ethos — Implementation Roadmap

This is the short execution checklist. The full product and technical requirements live in `ETHOS_BUILD_SPEC.md`; engineering operating rules live in `CLAUDE.md`.

## Phase 0 — Foundation

- [x] Inspect repository and preserve existing work.
- [x] Scaffold Next.js App Router + TypeScript frontend.
- [x] Scaffold FastAPI backend, SQLAlchemy 2.0, Alembic and PostgreSQL.
- [x] Add one Python worker process.
- [x] Add Docker Compose and Caddy configuration.
- [x] Add environment variable validation and secret-safe configuration.
- [x] Add health endpoints and local structured logs with rotation.
- [ ] Add GitHub Actions checks and deployment workflow. *(checks, image build/push, deploy and rollback workflows written and rehearsed in an isolated box; the first real deploy waits on the host and `DEPLOY_ENABLED`)*
- [x] Establish typography, colour tokens, dark/light themes and responsive shell.

**Gate:** local stack starts cleanly; migration works; CI passes; secrets are not committed.

## Phase 1 — Usable personal workspace

- [x] Google OAuth single-user login and owner allowlist. *(authorisation code + PKCE, `OWNER_EMAIL` allowlist pinned to the Google `sub`; verified against a faked Google and in a real browser with the dev login. Signing in through real Google waits on the owner's OAuth client: see README → Authentication)*
- [x] Server-side sessions, logout, sign-out-everywhere and CSRF protection; every API route gated except `/health*` and sign-in (a test calls every OpenAPI operation anonymously).
- [x] Capture tokens (Shortcut, clipper) kept separate from sessions: bearer-only, scoped to `/capture` and `/clip*`.
- [x] Production sign-in configuration validated at start-up; env-file hygiene check in CI.
- [x] Core data model and migrations.
- [x] Tasks, projects, goals and habits CRUD.
- [x] Chronological Inbox with process/edit/dismiss/convert actions.
- [x] Trash and restore; configurable archive behaviour.
- [x] Notes: raw Markdown, nested folders, tags, wiki-links and backlinks.
- [x] Two-minute dirty autosave and basic note version history.
- [x] Global search with Notes limited to title/folder/tag matches.
- [x] Home Command Centre and dedicated module pages. *(agenda shows "not connected" until Phase 2)*
- [x] Manual quotes and daily rotation.

**Gate:** user can manage day-to-day records within Ethos without external capture integrations.

## Phase 2 — Google Calendar and scheduling

- [ ] Google Calendar OAuth scopes and connection status.
- [ ] External event import/update handling.
- [ ] Ethos time-block and all-day deadline event creation.
- [x] Task duration/default duration and slot selection.
- [x] Fixed-commitment protection and overload reporting. *(against Ethos blocks; Google events join once connected)*
- [ ] Pending sync queue and visible unsynced state. *(queue state and "not synced" UI done; the Google writer needs OAuth)*
- [ ] Conflict resolution showing both versions.
- [x] Daily two-hour LeetCode same-day recovery.
- [x] Weekly recurring-habit redistribution.
- [x] Configurable timezone, default `Asia/Kolkata`.

**Gate:** calendar changes do not disappear, conflicts are explicit and fixed events are protected.

## Phase 3 — Command and capture channels

- [x] `Ctrl+K` command palette with slash commands.
- [ ] Natural-language capture behind a provider adapter. *(adapter seam in place; waiting on a provider choice)*
- [x] Immediate execution for clear commands; clarification only when essential.
- [x] Duplicate detection and confirmation.
- [ ] Brain-dump classification without task-subtask decomposition.
- [x] 24-hour and 48-hour Inbox ageing indicators.
- [x] iPhone Shortcuts capture endpoint.
- [ ] WhatsApp Business capture/notification integration.
- [x] Browser extension for full-page and selected-text Markdown clipping. *(not yet tried in a real browser profile)*

**Gate:** all captures are acknowledged accurately, ambiguous items remain visible and provider failures are observable.

## Phase 4 — Notifications, analytics and files

- [ ] Worker-backed reminders and limited retries.
- [ ] Fifteen-minute and scheduled-time reminders.
- [ ] Morning agenda and deadline alerts.
- [ ] Sunday WhatsApp metrics-and-observations report.
- [x] Weekly/monthly analytics.
- [ ] Habit consistency and selected quantitative tracking.
- [x] File storage on persistent VPS volume, 25 MB limit and overwrite confirmation.
- [x] Project-associated file links and backup inclusion.
- [x] Concurrent note edit conflict detection/merge.
- [x] PWA installability and purpose-built mobile screens. *(phone notifications wait on a delivery channel)*

**Gate:** scheduled work is durable, reports are factual and files/notes are recoverable.

## Phase 5 — Production hardening

- [ ] Daily local and encrypted off-server backups. *(`ops/backup.sh`, the systemd timer and the age + rclone chain are done and rehearsed; the bucket and key wait on the owner)*
- [x] At least seven-day backup retention.
- [ ] Automated backup integrity check and failure alert. *(integrity checks done; alert needs a channel)*
- [x] Restore drill for PostgreSQL and uploaded files. *(`ops/restore-drill.sh`)*
- [ ] Health monitoring: host, database, API, worker, containers and uptime. *(`ops/monitor` + heartbeat written and tested; enabled after the first deploy)*
- [x] Manual VPS recovery runbook.
- [x] Manual application rollback runbook. *(`ops/rollback.sh` and the Rollback workflow; skips `migrate` by design)*
- [ ] Verify OAuth token encryption and encryption-key recovery procedure.
- [ ] Review firewall, SSH, HTTPS, uploads, secrets and log redaction.
- [ ] Confirm archive, Trash and project cascade behaviour.
- [ ] Final accessibility, performance and visual QA.

**Gate:** owner can operate, back up, recover and deploy Ethos without undocumented manual steps.

## Procurement / owner actions (only when implementation reaches them)

The first prototype runs entirely on the owner's machine (`docker compose up`). Nothing before
VPS procurement may depend on a server, domain or public URL; integrations use localhost
redirect URIs and show an honest "not connected" state until credentials exist.

- Initial host: AWS Lightsail, Mumbai (`ap-south-1`), 2 vCPU / 2 GB plan, owner-selected; go-live steps in `ops/DEPLOY.md`, running the same Docker Compose stack; nothing depends on AWS services, so a later move to an independent VPS is a restore plus DNS change. Needs the owner's approval before anything paid is created. Sizing is measured, not guessed: the 2 vCPU / 2 GB plan (US$12) is sufficient and 4 GB is not needed; conditions and upgrade triggers are in `ops/bench/SIZING_REPORT.md`. The earlier 4 vCPU / 8 GB target is far beyond the measured need.
- Domain: not needed for private access; the app is served at the host's `*.ts.net` name through Tailscale Serve. Needed only if a public endpoint is added later (for example a WhatsApp webhook).
- Create Google OAuth credentials (steps in README → Authentication; one client for local, a second for production) and approve required scopes. Calendar scopes come with the Calendar milestone.
- Select an approved WhatsApp Business provider and review pricing/approval requirements.
- Select the natural-language model/provider and a usage budget.
- Select independent off-server backup storage (Backblaze B2 suggested; any S3-compatible store works). Steps in `ops/DEPLOY.md`, part 10.
- Securely store a recovery copy of the OAuth-token encryption key.
