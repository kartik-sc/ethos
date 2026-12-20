# ruff: noqa: E501
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

import ethos_monitor as monitor
from ethos_monitor import Container, Finding, Previous, Sample

NOW = datetime(2026, 12, 20, 10, 5, tzinfo=UTC)


def container(service: str, **changes: object) -> Container:
    fields: dict[str, object] = {
        "service": service,
        "state": "running",
        "health": None,
        "restarts": 0,
        "oom_killed": False,
        "hard_memory_mb": 50.0,
    }
    return Container(**{**fields, **changes})  # type: ignore[arg-type]


def sample(**changes: object) -> Sample:
    fields: dict[str, object] = {
        "at": NOW,
        "mem_total_mb": 1900.0,
        "mem_available_mb": 1000.0,
        "swap_total_mb": 2048.0,
        "swap_used_mb": 0.0,
        "pressure_some_avg60": 0.0,
        "pressure_full_avg60": 0.0,
        "load1": 0.1,
        "disk_used_pct": 20.0,
        "containers": tuple(container(name) for name in monitor.EXPECTED_SERVICES),
        "api_status": "ok",
        "tailscale_state": "Running",
        "backup_age_hours": 5.0,
        "backup_failed": False,
        "public_listeners": (),
        "kernel_oom_events": 0,
    }
    return Sample(**{**fields, **changes})  # type: ignore[arg-type]


def checks(findings: list[Finding]) -> set[tuple[str, str]]:
    return {(finding.severity, finding.check) for finding in findings}


class Evaluate(unittest.TestCase):
    def test_a_healthy_host_has_no_findings(self) -> None:
        self.assertEqual(monitor.evaluate(sample(), Previous()), [])

    def test_memory_thresholds_follow_the_sizing_report(self) -> None:
        low = monitor.evaluate(sample(mem_available_mb=400.0), Previous())
        critical = monitor.evaluate(sample(mem_available_mb=150.0), Previous())
        self.assertEqual(checks(low), {("warn", "memory")})
        self.assertEqual(checks(critical), {("critical", "memory")})

    def test_pressure_above_one_percent_warns(self) -> None:
        findings = monitor.evaluate(sample(pressure_some_avg60=1.5), Previous())
        self.assertEqual(checks(findings), {("warn", "memory-pressure")})

    def test_an_oom_kill_is_critical_wherever_it_is_seen(self) -> None:
        kernel = monitor.evaluate(sample(kernel_oom_events=1), Previous())
        containers = tuple(container(n, oom_killed=n == "api") for n in monitor.EXPECTED_SERVICES)
        limited = monitor.evaluate(sample(containers=containers), Previous())
        self.assertIn(("critical", "oom"), checks(kernel))
        self.assertIn(("critical", "oom"), checks(limited))

    def test_a_missing_or_unhealthy_container_is_critical(self) -> None:
        without_worker = tuple(container(n) for n in monitor.EXPECTED_SERVICES if n != "worker")
        findings = monitor.evaluate(sample(containers=without_worker), Previous())
        self.assertEqual(checks(findings), {("critical", "container:worker")})
        sick = tuple(
            container(n, health="unhealthy" if n == "api" else None)
            for n in monitor.EXPECTED_SERVICES
        )
        self.assertEqual(
            checks(monitor.evaluate(sample(containers=sick), Previous())),
            {("critical", "container:api")},
        )

    def test_a_restart_since_the_last_run_warns_but_the_first_run_does_not(self) -> None:
        restarted = tuple(
            container(n, restarts=3 if n == "db" else 0) for n in monitor.EXPECTED_SERVICES
        )
        self.assertEqual(monitor.evaluate(sample(containers=restarted), Previous()), [])
        findings = monitor.evaluate(sample(containers=restarted), Previous(restarts={"db": 2}))
        self.assertEqual(checks(findings), {("warn", "container:db")})

    def test_backup_age_and_failure(self) -> None:
        self.assertEqual(
            checks(monitor.evaluate(sample(backup_age_hours=30.0), Previous())),
            {("warn", "backup")},
        )
        self.assertEqual(
            checks(monitor.evaluate(sample(backup_age_hours=60.0), Previous())),
            {("critical", "backup")},
        )
        self.assertEqual(
            checks(monitor.evaluate(sample(backup_failed=True), Previous())),
            {("critical", "backup")},
        )
        self.assertEqual(
            checks(monitor.evaluate(sample(backup_age_hours=None), Previous())),
            {("warn", "backup")},
        )

    def test_disk_api_tailscale_and_exposure(self) -> None:
        self.assertEqual(
            checks(monitor.evaluate(sample(disk_used_pct=85.0), Previous())), {("warn", "disk")}
        )
        self.assertEqual(
            checks(monitor.evaluate(sample(api_status="degraded"), Previous())), {("warn", "api")}
        )
        self.assertEqual(
            checks(monitor.evaluate(sample(api_status="unreachable"), Previous())),
            {("critical", "api")},
        )
        self.assertEqual(
            checks(monitor.evaluate(sample(tailscale_state="NeedsLogin"), Previous())),
            {("critical", "tailscale")},
        )
        exposed = monitor.evaluate(sample(public_listeners=("0.0.0.0:8080",)), Previous())
        self.assertEqual(checks(exposed), {("critical", "exposure")})

    def test_overall_and_ping_cadence(self) -> None:
        self.assertEqual(monitor.overall([]), "ok")
        self.assertEqual(monitor.overall([Finding("warn", "disk", "x")]), "warn")
        self.assertEqual(
            monitor.overall([Finding("warn", "disk", "x"), Finding("critical", "api", "y")]),
            "critical",
        )
        on_the_five = datetime(2026, 12, 20, 10, 5, tzinfo=UTC)
        off_beat = datetime(2026, 12, 20, 10, 7, tzinfo=UTC)
        self.assertTrue(monitor.should_ping(on_the_five, "ok", "ok"))
        self.assertFalse(monitor.should_ping(off_beat, "ok", "ok"))
        self.assertTrue(monitor.should_ping(off_beat, "ok", "critical"))


class Parsers(unittest.TestCase):
    def test_meminfo(self) -> None:
        text = "MemTotal:        1945600 kB\nMemAvailable:    1024000 kB\nSwapTotal:       2097152 kB\nSwapFree:        2000000 kB\nHugePages_Total:       0\n"
        memory = monitor.parse_meminfo(text)
        self.assertAlmostEqual(memory.total_mb, 1900.0)
        self.assertAlmostEqual(memory.available_mb, 1000.0)
        self.assertAlmostEqual(memory.swap_used_mb, (2097152 - 2000000) / 1024)

    def test_pressure(self) -> None:
        text = "some avg10=0.50 avg60=1.25 avg300=0.40 total=123\nfull avg10=0.00 avg60=0.30 avg300=0.10 total=45\n"
        self.assertEqual(monitor.parse_pressure(text), (1.25, 0.30))
        self.assertEqual(monitor.parse_pressure(""), (0.0, 0.0))

    def test_cgroup_hard_memory_ignores_page_cache(self) -> None:
        mib = 1024 * 1024
        stat = f"anon {100 * mib}\nfile {900 * mib}\nkernel {10 * mib}\nshmem {5 * mib}\n"
        self.assertAlmostEqual(monitor.parse_cgroup_hard_memory_mb(stat), 115.0)

    def test_listeners_allow_ssh_loopback_and_tailnet_only(self) -> None:
        output = "\n".join(
            [
                "LISTEN 0 4096 127.0.0.1:8080 0.0.0.0:*",
                "LISTEN 0 128 0.0.0.0:22 0.0.0.0:*",
                "LISTEN 0 128 [::]:22 [::]:*",
                "LISTEN 0 4096 100.101.102.103:443 0.0.0.0:*",
                "LISTEN 0 4096 [fd7a:115c:a1e0::1]:443 [::]:*",
                "LISTEN 0 4096 127.0.0.53%lo:53 0.0.0.0:*",
                "LISTEN 0 4096 0.0.0.0:5432 0.0.0.0:*",
                "LISTEN 0 4096 [::]:80 [::]:*",
            ]
        )
        self.assertEqual(monitor.parse_listeners(output), ("0.0.0.0:5432", "[::]:80"))


class Records(unittest.TestCase):
    def test_report_summarises_peaks_per_day(self) -> None:
        rows = [
            {
                "t": "2026-12-19T10:00:00+00:00",
                "avail_pct": 60.0,
                "pressure": 0.0,
                "swap_mb": 0,
                "disk_pct": 20.0,
                "hard_mb": {"api": 300, "db": 80},
            },
            {
                "t": "2026-12-19T10:01:00+00:00",
                "avail_pct": 41.5,
                "pressure": 0.4,
                "swap_mb": 12,
                "disk_pct": 20.1,
                "hard_mb": {"api": 410, "db": 90},
            },
        ]
        text = monitor.report(rows)
        self.assertIn("2026-12-19", text)
        self.assertIn("41.5", text)
        self.assertIn("410", text)

    def test_backup_state_reads_the_markers_the_backup_script_writes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            self.assertEqual(monitor.backup_state(folder, NOW), (None, False))
            (folder / "last-success").write_text("2026-12-20T04:05:00Z\n", encoding="utf-8")
            age, failed = monitor.backup_state(folder, NOW)
            self.assertAlmostEqual(age or 0.0, 6.0)
            self.assertFalse(failed)
            (folder / "last-failure").write_text("2026-12-20T09:00:00Z boom\n", encoding="utf-8")
            self.assertTrue(monitor.backup_state(folder, NOW)[1])


if __name__ == "__main__":
    unittest.main()
