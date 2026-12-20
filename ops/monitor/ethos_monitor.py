#!/usr/bin/env python3
"""Host and stack monitor for the single Ethos VPS. Standard library only.

Run once a minute by ethos-monitor.timer. Each run samples memory, pressure, swap, disk, the
containers and the API; appends one line to the daily metrics file; rewrites status.json; and
pings a heartbeat URL (healthchecks.io, Uptime Kuma push, any URL) so a dead or unhealthy host
alerts the owner even though nothing can reach the host from outside.

    ethos_monitor.py            sample once (what the timer runs)
    ethos_monitor.py --print    sample once and print the result
    ethos_monitor.py --report 7 daily peaks from the last 7 days of metrics

Thresholds come from ops/bench/SIZING_REPORT.md: upsize when memory pressure stays above 1%,
when available memory drops under 25%, or on any OOM kill.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

Severity = Literal["warn", "critical"]

EXPECTED_SERVICES = ("db", "api", "worker", "web", "caddy")
AVAILABLE_WARN_PCT = 25.0
AVAILABLE_CRITICAL_PCT = 10.0
PRESSURE_WARN_PCT = 1.0
PRESSURE_CRITICAL_PCT = 10.0
SWAP_WARN_PCT = 50.0
DISK_WARN_PCT = 80.0
DISK_CRITICAL_PCT = 90.0
BACKUP_WARN_HOURS = 26.0
BACKUP_CRITICAL_HOURS = 50.0
METRICS_KEEP_DAYS = 14
PING_EVERY_MINUTES = 5
ALLOWED_PUBLIC_PORTS = frozenset({22})


@dataclass(frozen=True)
class Finding:
    severity: Severity
    check: str
    detail: str


@dataclass(frozen=True)
class Container:
    service: str
    state: str
    health: str | None
    restarts: int
    oom_killed: bool
    hard_memory_mb: float | None


@dataclass(frozen=True)
class Sample:
    at: datetime
    mem_total_mb: float
    mem_available_mb: float
    swap_total_mb: float
    swap_used_mb: float
    pressure_some_avg60: float
    pressure_full_avg60: float
    load1: float
    disk_used_pct: float
    containers: tuple[Container, ...]
    api_status: str
    tailscale_state: str | None
    backup_age_hours: float | None
    backup_failed: bool
    public_listeners: tuple[str, ...]
    kernel_oom_events: int

    @property
    def available_pct(self) -> float:
        return 100.0 * self.mem_available_mb / self.mem_total_mb if self.mem_total_mb else 0.0


@dataclass(frozen=True)
class Memory:
    total_mb: float
    available_mb: float
    swap_total_mb: float
    swap_used_mb: float


@dataclass(frozen=True)
class Previous:
    restarts: Mapping[str, int] = field(default_factory=dict)
    overall: str = "ok"


def parse_meminfo(text: str) -> Memory:
    kb = {
        key: int(value.split()[0])
        for key, _, value in (line.partition(":") for line in text.splitlines())
        if value.strip()
    }
    return Memory(
        total_mb=kb["MemTotal"] / 1024,
        available_mb=kb["MemAvailable"] / 1024,
        swap_total_mb=kb.get("SwapTotal", 0) / 1024,
        swap_used_mb=(kb.get("SwapTotal", 0) - kb.get("SwapFree", 0)) / 1024,
    )


def parse_pressure(text: str) -> tuple[float, float]:
    """avg60 of the `some` and `full` lines of /proc/pressure/memory, as percentages."""
    values = {"some": 0.0, "full": 0.0}
    for line in text.splitlines():
        kind, _, rest = line.partition(" ")
        fields = dict(part.split("=", 1) for part in rest.split() if "=" in part)
        if kind in values and "avg60" in fields:
            values[kind] = float(fields["avg60"])
    return values["some"], values["full"]


def parse_cgroup_hard_memory_mb(memory_stat: str) -> float:
    """What the kernel cannot reclaim: anonymous + kernel + shared memory (page cache excluded)."""
    stat = {
        key: int(value)
        for key, _, value in (line.partition(" ") for line in memory_stat.splitlines())
        if value
    }
    return (stat.get("anon", 0) + stat.get("kernel", 0) + stat.get("shmem", 0)) / (1024 * 1024)


def is_public_listener(address: str) -> bool:
    host, _, port = address.rpartition(":")
    if port.isdigit() and int(port) in ALLOWED_PUBLIC_PORTS:
        return False
    host = host.strip("[]").split("%")[0]
    internal = host.startswith(("127.", "100.", "fd7a:115c:a1e0")) or host == "::1"
    return not internal


def parse_listeners(ss_output: str) -> tuple[str, ...]:
    """Local addresses of listening TCP sockets reachable from outside the host."""
    listeners = []
    for line in ss_output.splitlines():
        columns = line.split()
        if len(columns) >= 4 and columns[0] == "LISTEN" and is_public_listener(columns[3]):
            listeners.append(columns[3])
    return tuple(sorted(set(listeners)))


def _memory_findings(sample: Sample) -> list[Finding]:
    findings = []
    available = sample.available_pct
    free, total = sample.mem_available_mb, sample.mem_total_mb
    detail = f"{free:.0f} of {total:.0f} MB available ({available:.0f}%)"
    if available < AVAILABLE_CRITICAL_PCT:
        findings.append(Finding("critical", "memory", detail))
    elif available < AVAILABLE_WARN_PCT:
        findings.append(Finding("warn", "memory", detail))
    pressure = f"{sample.pressure_some_avg60:.1f}% of the last minute stalled on memory"
    if sample.pressure_some_avg60 >= PRESSURE_CRITICAL_PCT:
        findings.append(Finding("critical", "memory-pressure", pressure))
    elif sample.pressure_some_avg60 > PRESSURE_WARN_PCT:
        findings.append(Finding("warn", "memory-pressure", pressure))
    if sample.swap_total_mb and 100 * sample.swap_used_mb / sample.swap_total_mb > SWAP_WARN_PCT:
        findings.append(
            Finding(
                "warn", "swap", f"{sample.swap_used_mb:.0f} of {sample.swap_total_mb:.0f} MB used"
            )
        )
    if sample.kernel_oom_events:
        findings.append(
            Finding(
                "critical",
                "oom",
                f"{sample.kernel_oom_events} kernel OOM event(s) in the last 2 minutes",
            )
        )
    return findings


def _container_findings(sample: Sample, previous: Previous) -> list[Finding]:
    findings = []
    by_service = {container.service: container for container in sample.containers}
    for service in EXPECTED_SERVICES:
        container = by_service.get(service)
        if container is None:
            findings.append(Finding("critical", f"container:{service}", "not found"))
            continue
        if container.state != "running":
            findings.append(Finding("critical", f"container:{service}", f"is {container.state}"))
        elif container.health not in (None, "healthy"):
            findings.append(Finding("critical", f"container:{service}", f"is {container.health}"))
        if container.oom_killed:
            findings.append(
                Finding("critical", "oom", f"{service} was killed for exceeding its memory limit")
            )
        if container.restarts > previous.restarts.get(service, container.restarts):
            findings.append(
                Finding("warn", f"container:{service}", f"restarted ({container.restarts} total)")
            )
    return findings


def _host_findings(sample: Sample) -> list[Finding]:
    findings = []
    disk = f"{sample.disk_used_pct:.0f}% of the root disk used"
    if sample.disk_used_pct >= DISK_CRITICAL_PCT:
        findings.append(Finding("critical", "disk", disk))
    elif sample.disk_used_pct >= DISK_WARN_PCT:
        findings.append(Finding("warn", "disk", disk))
    if sample.api_status != "ok":
        severity: Severity = "warn" if sample.api_status == "degraded" else "critical"
        findings.append(Finding(severity, "api", f"health is {sample.api_status}"))
    if sample.tailscale_state is not None and sample.tailscale_state != "Running":
        findings.append(Finding("critical", "tailscale", f"backend is {sample.tailscale_state}"))
    if sample.backup_failed:
        findings.append(Finding("critical", "backup", "the last backup run failed"))
    if sample.backup_age_hours is None:
        findings.append(Finding("warn", "backup", "no successful backup recorded yet"))
    elif sample.backup_age_hours >= BACKUP_CRITICAL_HOURS:
        findings.append(
            Finding("critical", "backup", f"last success {sample.backup_age_hours:.0f} h ago")
        )
    elif sample.backup_age_hours >= BACKUP_WARN_HOURS:
        findings.append(
            Finding("warn", "backup", f"last success {sample.backup_age_hours:.0f} h ago")
        )
    if sample.public_listeners:
        findings.append(
            Finding(
                "critical",
                "exposure",
                f"listening beyond loopback/tailnet: {', '.join(sample.public_listeners)}",
            )
        )
    return findings


def evaluate(sample: Sample, previous: Previous) -> list[Finding]:
    return [
        *_memory_findings(sample),
        *_container_findings(sample, previous),
        *_host_findings(sample),
    ]


def overall(findings: Sequence[Finding]) -> str:
    severities = {finding.severity for finding in findings}
    return "critical" if "critical" in severities else "warn" if severities else "ok"


def should_ping(now: datetime, previous_overall: str, current_overall: str) -> bool:
    return current_overall != previous_overall or now.minute % PING_EVERY_MINUTES == 0


def summary(sample: Sample, findings: Sequence[Finding]) -> str:
    lines = [
        f"{overall(findings)} at {sample.at:%Y-%m-%d %H:%M:%SZ}",
        f"memory {sample.available_pct:.0f}% available, "
        f"pressure {sample.pressure_some_avg60:.1f}%, swap {sample.swap_used_mb:.0f} MB, "
        f"disk {sample.disk_used_pct:.0f}%, load {sample.load1:.2f}",
        *(f"{finding.severity.upper()} {finding.check}: {finding.detail}" for finding in findings),
    ]
    return "\n".join(lines)


def metrics_row(sample: Sample) -> dict[str, Any]:
    return {
        "t": sample.at.isoformat(timespec="seconds"),
        "avail_pct": round(sample.available_pct, 1),
        "avail_mb": round(sample.mem_available_mb),
        "pressure": sample.pressure_some_avg60,
        "swap_mb": round(sample.swap_used_mb),
        "disk_pct": round(sample.disk_used_pct, 1),
        "load1": sample.load1,
        "hard_mb": {
            c.service: round(c.hard_memory_mb)
            for c in sample.containers
            if c.hard_memory_mb is not None
        },
    }


def report(rows: Sequence[Mapping[str, Any]]) -> str:
    """Daily peaks from metrics rows: the evidence for or against a bigger instance."""
    days: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        days.setdefault(str(row["t"])[:10], []).append(row)

    def line(cells: Sequence[object]) -> str:
        return f"{cells[0]!s:<11}" + "".join(f"{cell!s:>13}" for cell in cells[1:])

    lines = [
        line(
            (
                "day",
                "samples",
                "min avail %",
                "max stall %",
                "max swap MB",
                "max disk %",
                "api MB",
                "db MB",
            )
        )
    ]
    for day, items in sorted(days.items()):
        hard = [row["hard_mb"] for row in items]
        lines.append(
            line(
                (
                    day,
                    len(items),
                    f"{min(r['avail_pct'] for r in items):.1f}",
                    f"{max(r['pressure'] for r in items):.1f}",
                    max(r["swap_mb"] for r in items),
                    f"{max(r['disk_pct'] for r in items):.1f}",
                    max(h.get("api", 0) for h in hard),
                    max(h.get("db", 0) for h in hard),
                )
            )
        )
    return "\n".join(lines)


def run(command: Sequence[str], timeout: int = 10) -> str | None:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout


def read(path: str) -> str | None:
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return None


def api_status(url: str) -> str:
    try:
        with urllib.request.urlopen(url, timeout=5) as response:
            body = response.read()
    except urllib.error.HTTPError as error:
        body = error.read()
    except (urllib.error.URLError, OSError):
        return "unreachable"
    try:
        return str(json.loads(body)["status"])
    except (ValueError, KeyError, TypeError):
        return "unreachable"


def cgroup_hard_memory_mb(container_id: str) -> float | None:
    for pattern in (
        f"/sys/fs/cgroup/system.slice/docker-{container_id}.scope/memory.stat",
        f"/sys/fs/cgroup/docker/{container_id}/memory.stat",
    ):
        text = read(pattern)
        if text is not None:
            return parse_cgroup_hard_memory_mb(text)
    return None


def read_containers(project: str) -> tuple[Container, ...]:
    ids = (
        run(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"])
        or ""
    ).split()
    inspected = run(["docker", "inspect", *ids]) if ids else None
    if inspected is None:
        return ()
    containers = []
    for item in json.loads(inspected):
        state = item["State"]
        containers.append(
            Container(
                service=item["Config"]["Labels"].get("com.docker.compose.service", item["Name"]),
                state=state["Status"],
                health=(state.get("Health") or {}).get("Status"),
                restarts=item["RestartCount"],
                oom_killed=bool(state.get("OOMKilled")),
                hard_memory_mb=cgroup_hard_memory_mb(item["Id"])
                if state["Status"] == "running"
                else None,
            )
        )
    return tuple(containers)


def backup_state(backup_dir: Path, now: datetime) -> tuple[float | None, bool]:
    """Hours since the last good backup, and whether a later run failed (it leaves last-failure)."""
    success = read(str(backup_dir / "last-success"))
    age: float | None = None
    if success:
        try:
            moment = datetime.fromisoformat(success.strip().replace("Z", "+00:00"))
            age = (now - moment).total_seconds() / 3600
        except ValueError:
            age = None
    return age, (backup_dir / "last-failure").exists()


def tailscale_state() -> str | None:
    output = run(["tailscale", "status", "--json"])
    if output is None:
        return None
    try:
        return str(json.loads(output)["BackendState"])
    except (ValueError, KeyError):
        return None


def kernel_oom_events() -> int:
    output = run(
        [
            "journalctl",
            "-k",
            "--since",
            "2 minutes ago",
            "--no-pager",
            "-q",
            "-g",
            "Out of memory|oom-kill:",
        ]
    )
    return len(output.splitlines()) if output else 0


def take_sample(now: datetime, env: Mapping[str, str]) -> Sample:
    memory = parse_meminfo(read("/proc/meminfo") or "MemTotal: 0 kB\nMemAvailable: 0 kB")
    some, full = parse_pressure(read("/proc/pressure/memory") or "")
    disk = shutil.disk_usage("/")
    backup_age, backup_failed = backup_state(Path(env.get("BACKUP_DIR", "/srv/ethos/backups")), now)
    return Sample(
        at=now,
        mem_total_mb=memory.total_mb,
        mem_available_mb=memory.available_mb,
        swap_total_mb=memory.swap_total_mb,
        swap_used_mb=memory.swap_used_mb,
        pressure_some_avg60=some,
        pressure_full_avg60=full,
        load1=os.getloadavg()[0],
        disk_used_pct=100.0 * disk.used / disk.total,
        containers=read_containers(env.get("COMPOSE_PROJECT_NAME", "ethos")),
        api_status=api_status(env.get("ETHOS_HEALTH_URL", "http://127.0.0.1:8080/api/v1/health")),
        tailscale_state=tailscale_state(),
        backup_age_hours=backup_age,
        backup_failed=backup_failed,
        public_listeners=parse_listeners(run(["ss", "-H", "-ltn"]) or ""),
        kernel_oom_events=kernel_oom_events(),
    )


def load_previous(path: Path) -> Previous:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return Previous(restarts=dict(data["restarts"]), overall=str(data["overall"]))
    except (OSError, ValueError, KeyError):
        return Previous()


def ping(url: str, failed: bool, body: str) -> None:
    target = f"{url.rstrip('/')}/fail" if failed else url
    request = urllib.request.Request(target, data=body.encode("utf-8")[:10000], method="POST")
    try:
        urllib.request.urlopen(request, timeout=10).close()
    except (urllib.error.URLError, OSError) as error:
        print(f"heartbeat ping failed: {error}", file=sys.stderr)


def record(state_dir: Path, sample: Sample, findings: Sequence[Finding]) -> None:
    metrics = state_dir / "metrics"
    metrics.mkdir(parents=True, exist_ok=True)
    with (metrics / f"{sample.at:%Y%m%d}.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(metrics_row(sample), separators=(",", ":")) + "\n")
    cutoff = f"{sample.at - timedelta(days=METRICS_KEEP_DAYS):%Y%m%d}"
    for old in metrics.glob("*.jsonl"):
        if old.stem < cutoff:
            old.unlink()
    status = {
        "overall": overall(findings),
        "restarts": {c.service: c.restarts for c in sample.containers},
        "findings": [finding.__dict__ for finding in findings],
        "summary": summary(sample, findings),
    }
    (state_dir / "monitor-state.json").write_text(json.dumps(status, indent=1), encoding="utf-8")


def load_rows(state_dir: Path, days: int) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in sorted((state_dir / "metrics").glob("*.jsonl"))[-days:]:
        rows.extend(
            json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line
        )
    return rows


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--print", action="store_true", help="print the sample instead of staying quiet"
    )
    parser.add_argument("--report", type=int, metavar="DAYS", help="print daily peaks and exit")
    args = parser.parse_args(argv)
    env = os.environ
    state_dir = Path(env.get("ETHOS_STATE_DIR", "/srv/ethos/state"))
    if args.report:
        print(report(load_rows(state_dir, args.report)))
        return 0

    now = datetime.now(UTC)
    previous = load_previous(state_dir / "monitor-state.json")
    sample = take_sample(now, env)
    findings = evaluate(sample, previous)
    current = overall(findings)
    record(state_dir, sample, findings)
    if args.print:
        print(summary(sample, findings))
    url = env.get("MONITOR_PING_URL", "")
    if url and should_ping(now, previous.overall, current):
        ping(url, current == "critical", summary(sample, findings))
    return 1 if current == "critical" else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
