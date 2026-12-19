"""Turns one run's samples.csv, phases and requests.jsonl into the numbers the sizing report uses.

    python ops/bench/analyze.py ops/bench/results/box2g [--json out.json]

Memory is reported as working set (cgroup current minus inactive file cache, which is what
`docker stats` shows and what the kernel will not give up cheaply) and, separately, as anonymous
plus kernel memory (the floor: what cannot be reclaimed at all).
"""

import argparse
import csv
import json
import statistics
from collections import defaultdict
from pathlib import Path

MB = 1024 * 1024
SHORT = {"ethos-bench-": "", "-1": ""}


def short(name: str) -> str:
    for old, new in SHORT.items():
        name = name.replace(old, new)
    return name


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, round(q * len(ordered) + 0.5) - 1))]


def load_phases(run: Path) -> dict[str, tuple[float, float]]:
    """The VM clock under Docker Desktop occasionally reads about 65 s ahead and then steps back,
    so a single reading of a phase boundary can be wrong, but only ever too late. Every boundary is
    read by two processes; the earlier reading is the true one."""
    readings: dict[tuple[str, str], list[float]] = defaultdict(list)
    for name in ("shell-phases.jsonl", "phases.jsonl"):
        path = run / name
        if not path.exists():
            continue
        for line in path.read_text().splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            readings[(event["phase"], event["event"])].append(event["t"])
    spans: dict[str, tuple[float, float]] = {}
    for (phase, kind), times in sorted(readings.items(), key=lambda kv: min(kv[1])):
        if kind != "start" or (phase, "end") not in readings:
            continue
        start = min(times)
        later = [t for t in readings[(phase, "end")] if t > start]
        if later:
            spans[phase] = (start, min(later))
    return spans


def load_samples(run: Path) -> dict[str, list[dict[str, float]]]:
    """One tick is one pass of the sampler (it begins with the BOX row). Ticks whose timestamp is an
    outlier against its neighbours (the clock glitch above) are dropped, whole."""
    series: dict[str, list[dict[str, float]]] = defaultdict(list)
    for path in sorted(run.glob("samples*.csv")):
        ticks: list[list[tuple[str, dict[str, float]]]] = []
        with path.open() as handle:
            for row in csv.DictReader(handle):
                parsed = {key: float(value.rstrip(".") or 0) for key, value in row.items() if key != "name"}
                if row["name"] == "BOX":
                    ticks.append([])
                if ticks:
                    ticks[-1].append((short(row["name"]), parsed))
        stamps = [next(r["ts"] for n, r in tick if n == "BOX") for tick in ticks]
        for i, tick in enumerate(ticks):
            neighbours = sorted(stamps[max(0, i - 5): i + 6])
            if abs(stamps[i] - neighbours[len(neighbours) // 2]) > 20:
                continue
            for name, parsed in tick:
                series[name].append(parsed)
    for rows in series.values():
        rows.sort(key=lambda r: r["ts"])
    return series


def window(rows: list[dict[str, float]], span: tuple[float, float]) -> list[dict[str, float]]:
    return [r for r in rows if span[0] <= r["ts"] <= span[1]]


def memory_stats(rows: list[dict[str, float]]) -> dict[str, float]:
    ws = [(r["current"] - r["inactive_file"]) / MB for r in rows]
    anon = [(r["anon"] + r["kernel"] + r["shmem"]) / MB for r in rows]
    return {
        "ws_min": min(ws), "ws_avg": statistics.fmean(ws), "ws_p95": pct(ws, 0.95), "ws_max": max(ws),
        "hard_avg": statistics.fmean(anon), "hard_p95": pct(anon, 0.95), "hard_max": max(anon),
    }


def cpu_stats(rows: list[dict[str, float]]) -> dict[str, float]:
    cores = []
    for before, after in zip(rows, rows[1:]):
        dt = after["ts"] - before["ts"]
        if dt > 0:
            cores.append((after["cpu_usec"] - before["cpu_usec"]) / 1e6 / dt)
    if not cores:
        return {"avg": 0.0, "p95": 0.0, "max": 0.0, "seconds": 0.0}
    total = (rows[-1]["cpu_usec"] - rows[0]["cpu_usec"]) / 1e6
    return {"avg": total / max(1, rows[-1]["ts"] - rows[0]["ts"]), "p95": pct(cores, 0.95), "max": max(cores), "seconds": total}


def delta(rows: list[dict[str, float]], key: str) -> float:
    return rows[-1][key] - rows[0][key] if len(rows) > 1 else 0.0


def latency_tables(run: Path) -> dict[str, dict[str, dict[str, float]]]:
    by: dict[str, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    errors: dict[str, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    path = run / "requests.jsonl"
    if not path.exists():
        return {}
    for line in path.read_text().splitlines():
        r = json.loads(line)
        by[r["phase"]][r["name"]].append(r["ms"])
        errors[r["phase"]][r["name"]].append(r["status"])
    out: dict[str, dict[str, dict[str, float]]] = {}
    for phase, names in by.items():
        out[phase] = {}
        for name, values in names.items():
            statuses = errors[phase][name]
            out[phase][name] = {
                "n": len(values), "p50": pct(values, 0.5), "p95": pct(values, 0.95),
                "p99": pct(values, 0.99), "max": max(values),
                "server_errors": sum(1 for s in statuses if s >= 500 or s == 0),
                "client_errors": sum(1 for s in statuses if 400 <= s < 500),
            }
    return out


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("run", type=Path)
    parser.add_argument("--json", type=Path)
    parser.add_argument("--limit", type=float, default=1900, help="usable MB for the headroom line")
    args = parser.parse_args()
    run: Path = args.run
    series, spans, latency = load_samples(run), load_phases(run), latency_tables(run)
    containers = sorted(n for n in series if not n.startswith(("BOX", "PROC")) and "migrate" not in n and "run" not in n)
    report: dict[str, object] = {"phases": {}, "lifetime_peak_mb": {}, "latency": latency}

    print(f"## {run.name}\n")
    print("phases:", ", ".join(f"{p} {s[1] - s[0]:.0f}s" for p, s in spans.items()), "\n")

    for phase, span in spans.items():
        if phase in ("backup", "migration") and not window(series["BOX"], span):
            continue
        box = window(series["BOX"], span)
        if len(box) < 3:
            continue
        print(f"### phase: {phase} ({span[1] - span[0]:.0f}s, {len(box)} samples)")
        print("| service | ws avg MB | ws p95 | ws max | anon+kernel+shmem avg | anon+kernel+shmem max | cpu avg | cpu p95 | cpu max (cores) |")
        print("|---|---|---|---|---|---|---|---|---|")
        phase_report: dict[str, object] = {}
        for name in containers + ["BOX"]:
            rows = window(series[name], span)
            if len(rows) < 3:
                continue
            m, c = memory_stats(rows), cpu_stats(rows)
            phase_report[name] = {"mem": m, "cpu": c}
            print(f"| {name} | {m['ws_avg']:.0f} | {m['ws_p95']:.0f} | {m['ws_max']:.0f} | {m['hard_avg']:.0f} | {m['hard_max']:.0f} | {c['avg']:.2f} | {c['p95']:.2f} | {c['max']:.2f} |")
        sums = []
        for i in range(len(box)):
            ts = box[i]["ts"]
            total = 0.0
            for name in containers:
                near = [r for r in series[name] if r["ts"] == ts]
                if near:
                    total += near[0]["current"] - near[0]["inactive_file"]
            sums.append((total, box[i]["current"] - box[i]["inactive_file"], box[i]["anon"] + box[i]["kernel"] + box[i]["shmem"]))
        if sums:
            ws_sum = [s[0] / MB for s in sums]; box_ws = [s[1] / MB for s in sums]; box_hard = [s[2] / MB for s in sums]
            print(f"\ncontainers combined ws: avg {statistics.fmean(ws_sum):.0f} / p95 {pct(ws_sum, .95):.0f} / max {max(ws_sum):.0f} MB; "
                  f"box ws (incl. dockerd, containerd, cache): avg {statistics.fmean(box_ws):.0f} / p95 {pct(box_ws, .95):.0f} / max {max(box_ws):.0f} MB; "
                  f"box anon+kernel+shmem: avg {statistics.fmean(box_hard):.0f} / p95 {pct(box_hard, .95):.0f} / max {max(box_hard):.0f} MB")
            print(f"headroom against {args.limit} MB: {(args.limit - max(box_hard)) / args.limit * 100:.1f}% at the hard-memory peak (anon+kernel+shmem), "
                  f"{(args.limit - pct(box_hard, .95)) / args.limit * 100:.1f}% at p95")
            phase_report["combined"] = {"containers_ws_max": max(ws_sum), "box_ws_avg": statistics.fmean(box_ws),
                                        "box_ws_p95": pct(box_ws, .95), "box_ws_max": max(box_ws), "box_hard_max": max(box_hard)}
        window_s = max(1.0, span[1] - span[0])
        print(f"pressure: memory stall some {delta(box, 'mem_some_us') / 1e6:.2f}s full {delta(box, 'mem_full_us') / 1e6:.2f}s "
              f"({delta(box, 'mem_some_us') / 1e6 / window_s * 100:.2f}% of window); cpu stall some {delta(box, 'cpu_some_us') / 1e6:.1f}s; "
              f"cfs throttled {delta(box, 'throttled_usec') / 1e6:.1f}s; oom_kill {delta(box, 'oom_kill'):.0f}; "
              f"memory.max hits {delta(box, 'mem_max_hits'):.0f}; major faults {delta(box, 'majfault'):.0f}; "
              f"disk read {delta(box, 'io_read') / MB:.0f} MB, write {delta(box, 'io_write') / MB:.0f} MB\n")
        phase_report["pressure"] = {
            "mem_some_s": delta(box, "mem_some_us") / 1e6, "mem_full_s": delta(box, "mem_full_us") / 1e6,
            "cpu_some_s": delta(box, "cpu_some_us") / 1e6, "throttled_s": delta(box, "throttled_usec") / 1e6,
            "oom_kill": delta(box, "oom_kill"), "max_hits": delta(box, "mem_max_hits"), "majfault": delta(box, "majfault"),
        }
        report["phases"][phase] = phase_report  # type: ignore[index]

    print("### lifetime peak (kernel memory.peak, includes page cache) MB")
    for name in containers + ["BOX"]:
        last = series[name][-1]
        report["lifetime_peak_mb"][name] = last["peak"] / MB  # type: ignore[index]
        print(f"- {name}: {last['peak'] / MB:.0f}")
    for proc in ("PROC:dockerd", "PROC:containerd"):
        if proc in series:
            values = [r["current"] / MB for r in series[proc]]
            print(f"- {proc[5:]} rss avg {statistics.fmean(values):.0f} max {max(values):.0f}")
    print()

    for phase in ("ops", "steady", "burst"):
        if phase not in latency:
            continue
        print(f"### latency, phase: {phase} (ms)")
        print("| request | n | p50 | p95 | p99 | max | 5xx/failed | 4xx |")
        print("|---|---|---|---|---|---|---|---|")
        for name, v in sorted(latency[phase].items(), key=lambda kv: -kv[1]["n"]):
            if v["n"] < (3 if phase == "ops" else 5):
                continue
            print(f"| {name} | {v['n']:.0f} | {v['p50']:.0f} | {v['p95']:.0f} | {v['p99']:.0f} | {v['max']:.0f} | {v['server_errors']:.0f} | {v['client_errors']:.0f} |")
        allv = [v for v in latency[phase].values()]
        total = sum(v["n"] for v in allv)
        print(f"\ntotal requests {total:.0f}; 5xx/failed {sum(v['server_errors'] for v in allv):.0f}\n")

    if args.json:
        args.json.write_text(json.dumps(report, indent=1, default=float))


if __name__ == "__main__":
    main()
