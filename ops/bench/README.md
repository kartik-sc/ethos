# Sizing benchmark

Measures what Ethos needs from a host, using the production images in an isolated, resource-capped
box. It never touches the real stack or its data: the box is a privileged Docker-in-Docker container
with its own daemon, volumes and synthetic records, and every script refuses to run unless the
Docker endpoint it is talking to is that box.

The result of the first run is in [SIZING_REPORT.md](SIZING_REPORT.md).

## Run it

Needs Docker and the images the stack already uses (`ethos-backend:local`, `ethos-web:local`,
`postgres:18-alpine`, `caddy:2-alpine`). From the repository root, in Git Bash:

```sh
MEM=2g CPUS=2 ops/bench/box.sh up          # box with hard limits, swap off, images loaded
ops/bench/run.sh my-run                    # cold start, seed, idle, ops, steady, burst, backup (~35 min)
python ops/bench/analyze.py ops/bench/results/my-run
ops/bench/box.sh down                      # removes the box and its volume
```

Other entry points: `scale-run.sh` (grow the database ~4x and repeat), `matrix.sh` (full-size data,
rest-of-machine modelled as a 410 MB ballast, limit 1900 MB), `peak-sweep.sh` (find the memory cliff),
`migprobe.sh`, `measure-backup.sh`, `drill-run.sh` (the restore drill). Results go to
`ops/bench/results/` (git-ignored).

## How it measures

- `sampler.sh` runs inside the box and reads cgroup v2 files once a second for the box and every
  container: memory (current, anon, file, kernel, shmem, peak), CPU time, throttling, PSI memory and
  CPU pressure, OOM kills, major faults and disk I/O.
- `load.py` is the workload: a desktop client and an iPhone client with realistic think time, a
  Shortcut capture token, page navigations (document, assets, then RSC payloads), task, note,
  habit, scheduling, search, upload and download actions, plus a burst mode.
- **Memory** is reported two ways: working set (current minus inactive file cache, what `docker
  stats` shows) and hard memory (anon + kernel + shmem, which the kernel cannot reclaim). Headroom
  is computed on hard memory.

## Known measurement quirks

- Under Docker Desktop on Windows the VM clock occasionally reads about 65 s ahead for one reading.
  `analyze.py` drops those sampler ticks and takes the earlier of the two readings of each phase
  boundary. The load generator's own `time.time()` stop condition can fire early because of it, so a
  90 s burst sometimes lasts about 50 s. Latencies use a monotonic clock and are unaffected.
- Files above 4 MB are uploaded as zero-filled bytes, so backups of the seeded data compress better
  than real documents would.

## Deployment rehearsal

`rehearse-deploy.sh` runs the production release path (the scripts in `ops/`, unmodified) inside
the same isolated box, with a throwaway local registry standing in for GitHub's. It checks deploy,
redeploy with the pre-deploy backup, a failing migration leaving the old release serving, rollback
past a newer schema, an unreachable image, rollback with no argument, the monitor, the encrypted
off-server backup chain, the 25 MiB upload limit, the tag race and Caddy's forwarded-protocol
handling. It ends with `N failure(s)` and exits non-zero on any.

```sh
MEM=2g EXTRA_IMAGES=registry:2 ops/bench/box.sh up
docker build -t ethos-backend:rehearsal backend      # the code under test
docker save ethos-backend:rehearsal | docker exec -i ethos-bench-box docker load
ops/bench/rehearse-deploy.sh
ops/bench/box.sh down
```

The monitor reports `*:2375` as an exposure there: that is the box's own Docker API, which a real
host does not have.
