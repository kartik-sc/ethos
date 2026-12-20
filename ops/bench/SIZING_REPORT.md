# Ethos sizing report: Lightsail 2 GB or 4 GB

Measured 2026-12-19/20 with the production images, in an isolated Linux box capped at 2 vCPU and
2 GB (swap off), on synthetic data. Harness and method: [README.md](README.md).

## Verdict

**The $12 / 2 GB plan is sufficient. The $24 / 4 GB plan is not needed.**

- Both plans have 2 vCPU and the same 20% CPU baseline ([bundles](https://docs.aws.amazon.com/lightsail/latest/userguide/amazon-lightsail-bundles.html),
  [baseline CPU](https://docs.aws.amazon.com/lightsail/latest/userguide/baseline-cpu-performance.html)),
  so 4 GB buys memory and nothing else. Disk is 60 GB vs 80 GB; neither binds.
- With a three-year-sized database, the box showed **0 OOM kills, 0 container restarts and no memory
  stall** in every realistic phase. Hard-memory headroom on a usable 1.9 GB, after adding the OS,
  Tailscale, monitoring and a pessimistic Calendar library allowance, is **38%** in steady use,
  **33%** in a heavy burst and **26%** in the worst stack (heavy burst while the nightly backup runs).
  The target was at least 25%.
- The one soft spot is the OS baseline, which could not be measured here (see Limits). The plan is
  safe as long as Ubuntu + Tailscale + monitoring + future libraries stay under about **515 MB**.
  I assumed 500 MB. Verify it on first boot, add swap, and upsize from a snapshot if it is exceeded.

## What was run

| | |
|---|---|
| Box | privileged Docker-in-Docker, cgroup v2 limits 2 CPU (`cpu.max 200000/100000`), 2048 MiB, swap 0; later 1900 MiB to model the usable memory of a 2 GB VM |
| Images | built by the repo Dockerfiles: backend 215 MB, web 210 MB, `postgres:18-alpine` 304 MB, `caddy:2-alpine` 65 MB (compilation excluded) |
| Config | `ENVIRONMENT=production`, Google sign-in configured with fake values, real session and CSRF path, Caddy on `:80`, json-file log rotation as in `compose.yaml` |
| Data 1x | 3,000 tasks (85% done), 890 notes, 12 habits / 2,863 logs, 300 inbox items, 140 files (172 MB), DB 15 MB |
| Data 4x | 12,342 tasks, 3,387 notes, 28,772 habit logs, 1,701 inbox items, 553 files (about 860 MB), DB 89 MB. A heavy multi-year user |
| Clients | a desktop session and an iPhone session (cookie + CSRF) and the Shortcut capture token, with page navigations, polling (`/health` every 30 s, calendar status every 5 min) and task, note, habit, command, search, scheduling, upload and download actions |
| Load levels | **steady**: 1 desktop + 1 phone at 4-20 s think time. **modest burst**: 2 desktop + 2 phone clients at 0.6-6 s think plus a 50-capture Shortcut batch and a 25.9 MB upload. **heavy burst**: 6 desktop + 2 phone clients at 0.2-2 s think, same batch and upload |
| Sampling | cgroup files for the box and every container, once a second: memory, CPU, throttling, PSI, OOM, major faults, I/O |

About 2.5 hours of runs and 67,476 requests, including the two seeds.

## Memory per service (hard memory = anon + kernel + shmem, MB)

Hard memory is what the kernel cannot reclaim. Working set (which adds active page cache) is in the
raw reports. "Fresh" is a cold start with an empty database; the other columns are the 4x database
after earlier bursts, because the Python API does not give memory back (fresh 94 MB, after a burst
and a large dataset it stays near 350 MB until restarted).

| service | fresh idle | idle (4x) | steady max | modest burst max | heavy burst max | backup max |
|---|---|---|---|---|---|---|
| api (uvicorn) | 94 | 349 | 351 | 342 | 435 | 426 |
| web (Next.js) | 54 | 52 | 78 | 54 | 52 | 52 |
| db (PostgreSQL 18) | 38 | 79 | 88 | 86 | 93 | 93 |
| worker | 55 | 55 | 55 | 55 | 55 | 56 |
| caddy | 13 | 19 | 33 | 38 | 41 | 41 |
| dockerd + containerd | 130 (86 + 44, RSS) | | | | | |
| **whole stack, simultaneous** (incl. Docker and kernel memory) | 377 | 645 | 671 | 660 | 768 | 752 |

Container peaks since start (kernel `memory.peak`, includes page cache): api 378 MB at 1x, 715 MB
working set at 4x during the backup (cache from reading files); db 155; web 83; worker 58; caddy 53.

**Total simultaneous peak of the stack:** 768 MB (heavy burst), 752 MB (backup alone), **910 MB when
a heavy burst and the backup overlap** (measured with 90 s of the 6+2 client load and the real
`ops/backup.sh` started 30 s in).

## Capacity calculation (usable memory 1,900 MB, target at least 25% headroom)

Other = Ubuntu userland 300 + Tailscale 80 + monitoring agent 30 = 410 MB (estimates, below).
Future = Calendar libraries 90 MB, a deliberately pessimistic allowance (measured +20 MB with
`cryptography` + httpx, +90 MB with `google-api-python-client` in both API and worker); reminders,
WhatsApp webhooks and hosted-LLM calls add under 5 MB (50 concurrent 200 KB LLM calls: +2.2 MB).

| scenario | stack (measured) | + other | + future | total | headroom | RAM needed for 25% |
|---|---|---|---|---|---|---|
| steady desktop + phone | 671 | 1,081 | 1,171 | 1,171 | **38.4%** | 1,561 |
| modest burst | 660 | 1,070 | 1,160 | 1,160 | **38.9%** | 1,547 |
| heavy burst | 768 | 1,178 | 1,268 | 1,268 | **33.3%** | 1,691 |
| nightly backup alone | 752 | 1,162 | 1,252 | 1,252 | **34.1%** | 1,669 |
| heavy burst + backup | 910 | 1,320 | 1,410 | 1,410 | **25.8%** | 1,880 |
| monthly restore drill (extra Postgres, +50 MB) | 776 | 1,186 | 1,276 | 1,276 | **32.8%** | 1,701 |

The worst case needs 1,880 MB for 25%, which a 1,900 MB machine just covers. A 4 GB plan (about
3,800 MB usable) would have 63% headroom there, which is spare capacity nothing measured can use.

**How wrong can the OS estimate be?** The budget for OS + Tailscale + monitoring + future before the
25% line is crossed is 754 MB in steady use, 657 MB in a heavy burst, 515 MB in the stacked worst case.

**Where it actually breaks.** Ballast sweep, 4x data, heavy burst + backup, 1,900 MB limit
(`peak-sweep.sh`):

| memory held by "the rest of the machine" | hard peak | headroom | memory stall | request p95 | result |
|---|---|---|---|---|---|
| 417 MB | 1,328 | 30% | 0.05% | 1.3 s | fine |
| 807 MB | 1,691 | 11% | 0.02% | 1.2 s | still fine, no OOM |
| 1,107 MB | 1,863 | 2% | 9.6% (13 s), 83,800 major faults | 98 s, 4 failed, pool exhausted | thrashing; no OOM kill because the page cache absorbs it, but unusable |

The cliff lies between 800 and 1,100 MB of other memory, about 400-700 MB beyond the estimate.

## CPU

Per-second utilisation of the 2-CPU box (cores; 2.0 = saturated), 4x data, rest-of-machine ballast:

| phase | avg | p95 | peak |
|---|---|---|---|
| idle (includes the sampler, container health checks, worker heartbeat) | 0.07 | 0.28 | 0.87 |
| steady | 0.11 | 0.46 | 1.54 |
| modest burst | 0.29 | 0.79 | 1.38 |
| heavy burst | 0.97 | 1.52 | 1.67 |
| backup | 0.74 | 1.25 | 1.39 |

A day of use (idle all day, 3 h active, 10 bursts, one backup) costs about 6,700 core-seconds, 0.08
cores or 3.9% of two vCPUs. Lightsail's baseline is 20% (0.4 cores) on both plans. The test CPU
(i7-14650HX) is probably 1.5-2x faster per core than a Lightsail vCPU, so plan on about 8%,
still well inside the baseline, with credits accruing. A heavy burst would saturate both vCPUs on
Lightsail for its duration, and request latency would stretch accordingly.

CPU time per request grows with history. At 4x data, scheduling preview went from 0.58 s to 2.2 s,
analytics from 88 ms to 0.8 s and the habits list from 67 ms to 0.32 s. These are CPU, not memory, so they do not
change the memory verdict.

## Latency (ms, p50 / p95, one request at a time)

| operation | 1x data | 4x data |
|---|---|---|
| page navigation (RSC payload) | 4-7 / 5-23 | 3-6 / 4-12 |
| dashboard (8 parallel calls; slowest `next-action`) | 89 / 308 | 90 / 292 |
| task create / complete / edit | 8 / 12, 10 / 14, 9 / 10 | 8 / 15, 11 / 18, 8 / 10 |
| command preview + run | 31 / 86 + 34 / 43 | 98 / 119 + 103 / 161 |
| habit log + refetch | 11 / 14 + 25 / 98 | 14 / 82 + 277 / 356 |
| search | 16 / 25 | 27 / 29 |
| note open / save | 9 / 12, 15 / 19 | 8 / 12, 14 / 17 |
| notes tree | 51 / 109 | 161 / 231 |
| schedule preview (plan 7 days) | 582 / 762 | 2,156 / 2,228 |
| schedule one task | 16 / 31 | 18 / 22 |
| capture (iPhone Shortcut) | 7 / 11 | 8 / 10 |
| upload 1 / 10 / 25.9 MB | 13 / 30 / see findings | 17 / 37 / 112 |
| download | 9 / 34 | 8 / 20 |

Under load (all requests except scheduling preview and analytics, 4x data, ballast): steady p50 25 /
p95 274 ms; modest burst 62 / 462; heavy burst 160 / 827, p99 1.4 s. No 5xx in any of them.

## Startup, migrations, backup, restore drill

- Cold start to all containers healthy: **29 s** (images already local). Migration container: 1.2 s.
  `alembic upgrade head` on an empty database (17 migrations): **1.4 s, 61.5 MB peak**.
- Startup peak, whole box: 343 MB hard.
- `ops/backup.sh`: **9.9 s** at 1x (set 105 MB), **20-24 s** at 4x (set about 365 MB). Worker peaks at
  1.3 cores while it gzips, memory flat; the working set of the API and worker shows a cache spike
  from reading the files, not hard memory. The seeded files above 4 MB are zero-filled and compress
  unrealistically well; real incompressible files gzip at about 44 MB/s per core here, so budget
  about 20-45 s per GB.
- `ops/restore-drill.sh` passed on the 4x set (every table matched, 553 files checked). The throwaway
  Postgres added 66 MB working set (48 MB hard); wall time was 4 m 21 s because the bench drives it
  over TCP, so it is not a duration estimate.

## Disk (4x data)

| item | size |
|---|---|
| Docker images (`docker system df`) | 777 MB per release; allow 2 GB per release, two kept for rollback |
| PostgreSQL data | 89 MB at 12,000 tasks, 3,400 notes, 28,000 habit logs |
| uploaded files | whatever is uploaded; 860 MB in this bench |
| local backups | 7 sets x about 0.37 GB here, plus one encrypted copy while uploading |
| container logs | 64 MB after 2.5 h of load; hard-capped at 5 x 10 MB per container (250 MB). Caddy logs the most |
| Ubuntu + packages | about 5 GB (estimate) |

Roughly 12 GB plus user files. Both plans have room; disk does not decide between them.

## Overheads estimated, not measured on Lightsail

| item | figure | basis |
|---|---|---|
| Docker daemons | 130 MB | measured: dockerd 86 avg / 95 max, containerd 44 RSS |
| Caddy | 13-41 MB | measured |
| Ubuntu 24.04 userland (systemd, sshd, cron, journald, agents) | 300 MB (range 150-500) | desktop-class cloud-image reports of 100-310 MB ([Ubuntu requirements](https://documentation.ubuntu.com/server/reference/installation/system-requirements), [one VPS benchmark](https://bestusavps.pages.dev/best-for/ubuntu), a weak source); Lightsail images also run snapd and the SSM agent, which users report as heavy ([re:Post](https://repost.aws/questions/QUl1Obx_JmSIGoi2Iv9kj2Ww/lightsail-killed-my-process-due-to-out-of-memory-unattended-upgr-invoked-oom-killer)) |
| Tailscale (optional) | 80 MB | measured: `tailscaled` 39 MB RSS idle and logged out; connected and under traffic is higher, so 80 |
| Monitoring agent | 30 MB | measured: `node_exporter` 8 MB idle. A heavier stack (Netdata, Prometheus + Grafana) would cost 150-500 MB and is not assumed |
| kernel / reserved | about 100 MB | a "2 GB" VM exposes about 1.9 GB; hence the 1,900 MB limit |

## Limits of this simulation

- The OS, kernel and Tailscale were modelled with a ballast container, not run. This is the largest
  uncertainty and is why the verdict is conditional.
- The host CPU is faster than a Lightsail vCPU and Lightsail's burstable credits were not simulated;
  CPU is reported as CPU-seconds so it can be rescaled. The box shares a kernel (WSL2) with its host,
  and the I/O path is a virtual disk, not Lightsail block storage.
- Node.js sizes its heap from the memory it sees. In the box it saw the 8 GB VM, on a 2 GB host it
  would cap the old space near 512 MB. Observed web memory was under 80 MB hard, so this changes
  nothing measurable.
- The Docker Desktop VM clock occasionally read about 65 s ahead for a single reading, which cut some
  90 s bursts to about 50 s and needed filtering in analysis (README, quirks). Memory and latency
  values are unaffected; durations are as measured.
- Swap was off, as on a default Lightsail Ubuntu. Real swap would trade the cliff for slowness.
- The workload is synthetic, one owner, 1 Hz sampling, and runs of minutes to 15 minutes, not days.
  Slow leaks and fragmentation over weeks were not observed; the API's memory ratchets up after
  bursts and stays, which the "after burst" figures already include.
- Not measured: Google Calendar, WhatsApp and LLM traffic themselves (none exist yet); their
  library and in-flight cost was measured separately, as above.

## Recommendation

Provision the **2 GB / $12** Lightsail plan, not 4 GB, with these conditions:

1. **Add a 2 GB swap file** at provisioning. Default Ubuntu has none. Swap turns a spike into slowness
   rather than an OOM kill, and it covers `unattended-upgrades` or `apt` bursts.
2. **Measure the real baseline on first boot**: `free -m` with nothing of Ethos running should show
   used memory under about 400 MB. If Ubuntu + Tailscale + monitoring exceed about 515 MB, remove
   snapd and the SSM agent first; if that is not enough, upsize.
3. **Keep monitoring light** (node_exporter or a host cron script plus an external uptime check).
   Do not run Prometheus + Grafana or Netdata on this box.
4. **Choose the Calendar client deliberately**: `httpx` + `cryptography` costs about 20 MB;
   `google-api-python-client` in both API and worker costs about 90 MB.
5. **Upsize to 4 GB** (snapshot and restore, minutes of downtime) when any of these occur: an OOM kill,
   memory PSI `some` above 1% over a minute, `available` memory under 25% at peak, or a decision to
   self-host an LLM or add another heavyweight service.
6. Before cutover, point `load.py` at the real instance for a few minutes to confirm the numbers.

Budget: about ₹1,000 vs ₹2,000 a month at roughly ₹84/US$ before tax (Mumbai price not confirmed in
the console). The roadmap's ₹700-1,200 target fits the 2 GB plan, and the ₹1,800 ceiling does not fit
4 GB. The spec's preferred 4 vCPU / 8 GB is far beyond what the measurements require.

## Findings outside the sizing question

- **Caddy and the app disagreed on the upload limit. Fixed.** The app allows 25 MiB (26,214,400
  bytes); Caddy's `max_size 26MB` is decimal (26,000,000), so files in between got a 413 from
  Caddy (the client saw a dropped connection). The Caddyfile now says `26MiB`; checked through the
  real stack: exactly 25 MiB uploads, one byte more is refused by the app with a 413, 28 MB is
  refused by Caddy.
- **First use of a new tag from concurrent requests returned 500. Fixed.** `_tags` now inserts with
  `ON CONFLICT DO NOTHING` in name order. Eight parallel note creations with one new tag gave seven
  500s before and eight 201s after; `tests/test_note_tags.py` reproduces the race and fails on the
  old code.
- **Scheduling preview, analytics, habits and the notes tree scale with history** (4-10x slower at
  4x data). Acceptable now; the first to watch. Not changed.
- Two API log errors (`QueuePool limit of size 5 overflow 5 reached`) appeared only in the thrashing
  run above.
