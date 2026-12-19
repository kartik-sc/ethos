"""Synthetic workload for the sizing benchmark. Runs in the backend image (httpx is a runtime dependency).

    python load.py --base http://172.17.0.2 seed   --scale 1.0
    python load.py --base ...              steady  --seconds 900
    python load.py --base ...              burst   --seconds 90
    python load.py --base ...              ops
    python load.py --base ...              idle    --seconds 300

Every request is recorded (phase, actor, name, status, latency, bytes) to /out/requests.jsonl and
every phase's start and end to /out/phases.jsonl, on the same clock as the in-box sampler.
Only synthetic records are created, against the isolated bench stack.
"""

import argparse
import asyncio
import json
import random
import re
import string
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx

OUT = Path("/out")
SESSIONS = OUT / "sessions.json"
WORDS = (
    "plan review draft schedule algorithm graph tree lecture report finish budget travel garden "
    "protein stretch compiler kernel index query lease invoice flight resume interview thesis "
    "dataset notebook sprint backlog refactor deploy backup recipe reading chapter exam revise "
    "network cache latency memory thread signal queue batch vector matrix proof lemma theorem"
).split()
AREAS = ["academics", "career", "personal", "health", "social", "learning"]
rng = random.Random(7)


def words(n: int) -> str:
    return " ".join(rng.choice(WORDS) for _ in range(n))


def title(prefix: str = "") -> str:
    return f"{prefix}{words(rng.randint(2, 5)).capitalize()} {rng.randint(1, 9999)}"


@dataclass
class Recorder:
    path: Path
    rows: list[dict[str, Any]] = field(default_factory=list)
    phase: str = "-"

    def add(self, actor: str, name: str, status: int, ms: float, size: int) -> None:
        self.rows.append(
            {"t": time.time(), "phase": self.phase, "actor": actor, "name": name,
             "status": status, "ms": round(ms, 2), "bytes": size}
        )

    def flush(self) -> None:
        with self.path.open("a") as out:
            out.writelines(json.dumps(row) + "\n" for row in self.rows)
        self.rows.clear()


def mark(event: str, phase: str) -> None:
    with (OUT / "phases.jsonl").open("a") as out:
        out.write(json.dumps({"t": time.time(), "event": event, "phase": phase}) + "\n")


class Actor:
    """One signed-in client: a browser tab or the iPhone app."""

    def __init__(self, name: str, base: str, creds: dict[str, str], cookie_name: str, origin: str,
                 recorder: Recorder, bearer: str | None = None) -> None:
        self.name, self.recorder, self.origin = name, recorder, origin
        headers = {"Origin": origin, "X-CSRF-Token": creds["csrf"]}
        cookies = {cookie_name: creds["cookie"]}
        self.http = httpx.AsyncClient(
            base_url=base, headers=headers, cookies=cookies, timeout=120,
            limits=httpx.Limits(max_connections=12),
        )
        self.bearer = bearer
        self.loaded: set[str] = set()
        self.assets_seen = False

    async def call(self, label: str, method: str, url: str, **kw: Any) -> httpx.Response | None:
        started = time.perf_counter()
        try:
            r = await self.http.request(method, url, **kw)
        except httpx.HTTPError as exc:
            self.recorder.add(self.name, label, 0, (time.perf_counter() - started) * 1000, 0)
            print(f"{self.name} {label}: {type(exc).__name__}", flush=True)
            return None
        self.recorder.add(self.name, label, r.status_code,
                          (time.perf_counter() - started) * 1000, len(r.content))
        return r

    async def api(self, label: str, method: str, path: str, **kw: Any) -> httpx.Response | None:
        return await self.call(label, method, f"/api/v1{path}", **kw)

    async def json(self, label: str, path: str) -> Any:
        r = await self.api(label, "GET", path)
        return r.json() if r is not None and r.status_code == 200 else None

    async def page(self, path: str) -> None:
        """First visit is a full document load plus its static assets; later ones are client-side
        navigations, which fetch only the React Server Component payload."""
        label = "nav:" + re.sub(r"/[0-9a-f-]{36}", "/{id}", path)
        if not self.assets_seen:
            r = await self.call(label + " (document)", "GET", path, headers={"Accept": "text/html"})
            if r is not None and r.status_code == 200:
                found = sorted(set(re.findall(r'/_next/static/[^"\\ ]+\.(?:js|css)', r.text)))
                sem = asyncio.Semaphore(6)

                async def asset(url: str) -> None:
                    async with sem:
                        await self.call("asset", "GET", url)

                await asyncio.gather(*(asset(url) for url in found[:40]))
                self.assets_seen = True
        else:
            await self.call(label + " (rsc)", "GET", f"{path}?_rsc={rng.randrange(10**5)}",
                            headers={"RSC": "1", "Accept": "text/x-component"})


@dataclass
class World:
    """Ids the actors pick from; refreshed from the API so any phase can run on its own."""
    tasks: list[str] = field(default_factory=list)
    projects: list[str] = field(default_factory=list)
    goals: list[str] = field(default_factory=list)
    habits: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)


async def load_world(a: Actor) -> World:
    w = World()
    w.tasks = [t["id"] for t in (await a.json("setup", "/tasks?view=open") or [])]
    w.projects = [p["id"] for p in (await a.json("setup", "/projects?view=active") or [])]
    w.goals = [g["id"] for g in (await a.json("setup", "/goals?view=active") or [])]
    w.habits = [h["id"] for h in (await a.json("setup", "/habits?view=active") or [])]
    tree = await a.json("setup", "/notes/tree") or {}
    w.notes = [n["id"] for n in tree.get("notes", [])]
    w.folders = [f["id"] for f in tree.get("folders", [])]
    for project in w.projects[:10]:
        w.files += [f["id"] for f in (await a.json("setup", f"/projects/{project}/files") or [])]
    return w


def note_body(links: list[str]) -> str:
    paragraphs = [f"## {words(3).title()}\n\n{words(rng.randint(40, 160))}." for _ in range(rng.randint(2, 6))]
    refs = " ".join(f"[[{t}]]" for t in rng.sample(links, k=min(len(links), rng.randint(0, 3))))
    return "\n\n".join(paragraphs) + (f"\n\nSee {refs}" if refs else "")


# ---- actions -----------------------------------------------------------------------------------

async def create_task(a: Actor, w: World) -> None:
    body: dict[str, Any] = {"title": title("Task "), "area": rng.choice(AREAS),
        "priority": rng.choice(["low", "normal", "high"]), "planned_minutes": rng.choice([15, 30, 45, 60, 90])}
    if rng.random() < 0.6:
        body["due_date"] = str(date.today() + timedelta(days=rng.randint(0, 20)))
    if w.projects and rng.random() < 0.5:
        body["project_id"] = rng.choice(w.projects)
    r = await a.api("task:create", "POST", "/tasks", json=body)
    if r is not None and r.status_code == 201:
        w.tasks.append(r.json()["id"])
        await refresh_tasks(a)


async def refresh_tasks(a: Actor) -> None:
    await asyncio.gather(a.api("task:refetch", "GET", "/tasks?view=open"),
                         a.api("task:refetch", "GET", "/tasks/next-action"))


async def complete_task(a: Actor, w: World) -> None:
    if not w.tasks:
        return
    task = w.tasks.pop(rng.randrange(len(w.tasks)))
    await a.api("task:complete", "PATCH", f"/tasks/{task}", json={"status": "done"})
    await refresh_tasks(a)


async def edit_task(a: Actor, w: World) -> None:
    if w.tasks:
        await a.api("task:edit", "PATCH", f"/tasks/{rng.choice(w.tasks)}",
                    json={"priority": rng.choice(["low", "normal", "high"]), "description": words(20)})


async def run_command(a: Actor, w: World) -> None:
    text = f"/task {title()} by fri !{rng.choice(['low', 'high'])} #{rng.choice(AREAS)} {rng.choice([30, 45, 60])}m"
    await a.api("command:preview", "POST", "/commands/preview", json={"text": text})
    await a.api("command:run", "POST", "/commands/run", json={"text": text})


async def log_habit(a: Actor, w: World) -> None:
    if w.habits:
        day = date.today() - timedelta(days=rng.randint(0, 2))
        await a.api("habit:log", "PUT", f"/habits/{rng.choice(w.habits)}/logs/{day}", json={})
        await a.api("habit:refetch", "GET", "/habits?view=active")


async def search(a: Actor, w: World) -> None:
    await a.api("search", "GET", f"/search?q={rng.choice(WORDS)}")


async def note_session(a: Actor, w: World) -> None:
    """Open a note, then save it the way the editor does: full text with the version it started from."""
    if not w.notes:
        return
    note_id = rng.choice(w.notes)
    r = await a.api("note:open", "GET", f"/notes/{note_id}")
    if r is None or r.status_code != 200:
        return
    note = r.json()
    await a.api("note:versions", "GET", f"/notes/{note_id}/versions")
    save = {"title": note["title"], "content": note_body([]) , "folder_id": note.get("folder_id"),
            "tags": note.get("tags", []), "base_version": note["version"]}
    await a.api("note:save", "PUT", f"/notes/{note_id}", json=save)


async def create_note(a: Actor, w: World) -> None:
    body = {"title": title("Note "), "content": note_body([]), "folder_id": rng.choice(w.folders) if w.folders else None,
            "tags": rng.sample(WORDS, k=rng.randint(0, 3))}
    r = await a.api("note:create", "POST", "/notes", json=body)
    if r is not None and r.status_code == 201:
        w.notes.append(r.json()["id"])


async def plan(a: Actor, w: World) -> None:
    await a.api("calendar:plan-preview", "POST", "/calendar/plan", json={"horizon_days": 7, "apply": False})


async def schedule(a: Actor, w: World) -> None:
    if w.tasks:
        await a.api("calendar:schedule", "POST", f"/calendar/tasks/{rng.choice(w.tasks)}/schedule")


async def upload(a: Actor, w: World, size: int | None = None, label: str = "file:upload") -> None:
    if not w.projects:
        return
    size = size or rng.choice([40_000, 120_000, 400_000, 900_000])
    name = f"bench-{rng.randrange(10**9)}.bin"
    r = await a.api(label, "POST", f"/projects/{rng.choice(w.projects)}/files?filename={name}",
                    content=rng.randbytes(size) if size < 4_000_000 else bytes(size),
                    headers={"Content-Type": "application/octet-stream"})
    if r is not None and r.status_code == 201:
        w.files.append(r.json()["id"])


async def download(a: Actor, w: World) -> None:
    if w.files:
        await a.api("file:download", "GET", f"/files/{rng.choice(w.files)}/content")


async def capture(a: Actor, w: World) -> None:
    await a.call("capture", "POST", "/api/v1/capture", json={"text": f"{words(rng.randint(3, 9))}"},
                 headers={"Authorization": f"Bearer {a.bearer}"})


async def visit(a: Actor, w: World, path: str | None = None) -> None:
    """A page load and the API calls that page's hooks make."""
    path = path or rng.choice(["/", "/", "/", "/tasks", "/tasks", "/projects", "/projects/" + (rng.choice(w.projects) if w.projects else ""),
                               "/habits", "/goals", "/inbox", "/analytics", "/notes", "/notes/" + (rng.choice(w.notes) if w.notes else ""),
                               "/settings"])
    reads: dict[str, list[str]] = {
        "/": ["/dashboard", "/tasks/next-action", "/quotes/today", "/habits?view=active", "/calendar/blocks",
              "/calendar/status", "/inbox?view=open", "/health"],
        "/tasks": ["/tasks?view=open", "/projects?view=active", "/goals?view=active"],
        "/projects": ["/projects?view=active", "/goals?view=active"],
        "/habits": ["/habits?view=active"] + [f"/habits/{h}/history?weeks=12" for h in w.habits[:4]],
        "/goals": ["/goals?view=active", "/projects?view=active"],
        "/inbox": ["/inbox?view=open"],
        "/analytics": ["/analytics?period=week&offset=0"],
        "/notes": ["/notes/tree", "/notes/link-targets?q="],
        "/settings": ["/preferences", "/integration-tokens", "/health"],
    }
    key = "/projects" if re.fullmatch(r"/projects/.+", path) else "/notes" if path.startswith("/notes") else path
    calls = list(reads.get(key, []))
    if re.fullmatch(r"/projects/[0-9a-f-]{36}", path):
        pid = path.rsplit("/", 1)[1]
        calls = [f"/projects/{pid}", f"/tasks?view=open&project_id={pid}", f"/projects/{pid}/files?view=active"]
    elif re.fullmatch(r"/notes/[0-9a-f-]{36}", path):
        nid = path.rsplit("/", 1)[1]
        calls += [f"/notes/{nid}", f"/notes/{nid}/versions"]
    if not a.loaded:
        calls += ["/auth/session", "/preferences"]
        a.loaded.add("shell")
    await asyncio.gather(a.page(path), *(a.api("read:" + re.sub(r"[0-9a-f-]{36}", "{id}", c.split("?")[0]), "GET", c) for c in calls))


# ---- actors ------------------------------------------------------------------------------------

Action = Callable[[Actor, World], Awaitable[None]]

DESKTOP: list[tuple[int, Action]] = [
    (46, visit), (8, create_task), (8, complete_task), (4, edit_task), (6, run_command), (4, log_habit),
    (9, note_session), (3, create_note), (5, search), (3, plan), (3, schedule), (3, upload), (3, download),
]
PHONE: list[tuple[int, Action]] = [
    (25, lambda a, w: visit(a, w, "/")), (25, capture), (10, run_command), (15, log_habit),
    (15, complete_task), (10, lambda a, w: visit(a, w, "/inbox")),
]


async def drive(a: Actor, w: World, mix: list[tuple[int, Action]], stop: float, think: tuple[float, float]) -> None:
    actions, weights = [m[1] for m in mix], [m[0] for m in mix]
    while time.time() < stop:
        await rng.choices(actions, weights)[0](a, w)
        await asyncio.sleep(rng.uniform(*think))


async def poll(a: Actor, stop: float) -> None:
    """What an open tab does by itself: health every 30 s, calendar status every 5 minutes."""
    tick = 0
    await asyncio.sleep(rng.uniform(0, 30))
    while time.time() < stop:
        await a.api("poll:health", "GET", "/health")
        if tick % 10 == 0:
            await a.api("poll:calendar-status", "GET", "/calendar/status")
        tick += 1
        await asyncio.sleep(30)


# ---- scenarios ---------------------------------------------------------------------------------

async def seed(a: Actor, scale: float) -> None:
    sem = asyncio.Semaphore(8)

    async def one(coro: Awaitable[Any]) -> Any:
        async with sem:
            return await coro

    async def post(path: str, body: dict[str, Any]) -> dict[str, Any] | None:
        r = await a.api("seed:" + path.split("?")[0].split("/")[1], "POST", path, json=body)
        return r.json() if r is not None and r.status_code in (200, 201) else None

    n = lambda base: max(1, int(base * scale))  # noqa: E731
    goals = [g for g in await asyncio.gather(*(one(post("/goals", {"title": title("Goal "), "area": rng.choice(AREAS)})) for _ in range(n(12)))) if g]
    projects = [p for p in await asyncio.gather(*(one(post("/projects", {"title": title("Project "), "area": rng.choice(AREAS), "goal_id": rng.choice(goals)["id"] if goals else None})) for _ in range(n(40)))) if p]
    habits = [h for h in await asyncio.gather(*(one(post("/habits", {"title": title("Habit "), "cadence": "daily", "weekdays": [0, 1, 2, 3, 4, 5, 6], "area": rng.choice(AREAS)})) for _ in range(n(8)))) if h]
    habits += [h for h in await asyncio.gather(*(one(post("/habits", {"title": title("Weekly "), "cadence": "weekly", "times_per_week": 3})) for _ in range(n(4)))) if h]
    print(f"seeded {len(goals)} goals {len(projects)} projects {len(habits)} habits", flush=True)

    created = await asyncio.gather(*(one(post("/tasks", {
        "title": title("Task "), "area": rng.choice(AREAS), "priority": rng.choice(["low", "normal", "high"]),
        "planned_minutes": rng.choice([15, 30, 45, 60]), "project_id": rng.choice(projects)["id"] if projects and rng.random() < 0.7 else None,
        **({"due_date": str(date.today() + timedelta(days=rng.randint(0, 60)))} if rng.random() < 0.4 else {}),
    })) for _ in range(n(3000))))
    ids = [t["id"] for t in created if t]
    finished = ids[: int(len(ids) * 0.85)]
    await asyncio.gather(*(one(a.api("seed:task-done", "PATCH", f"/tasks/{t}", json={"status": "done"})) for t in finished))
    print(f"seeded {len(ids)} tasks ({len(finished)} done)", flush=True)

    days = [date.today() - timedelta(days=d) for d in range(0, n(300))]
    await asyncio.gather(*(one(a.api("seed:habit-log", "PUT", f"/habits/{h['id']}/logs/{d}", json={}))
                           for h in habits for d in days if rng.random() < 0.8))
    print("seeded habit history", flush=True)

    roots = [f for f in await asyncio.gather(*(one(post("/note-folders", {"name": title("Folder ")})) for _ in range(n(12)))) if f]
    subs = [f for f in await asyncio.gather(*(one(post("/note-folders", {"name": title("Sub "), "parent_id": rng.choice(roots)["id"]})) for _ in range(n(24)))) if f] if roots else []
    folders = roots + subs
    for word in WORDS:
        await post("/notes", {"title": title("Tag "), "content": "x", "tags": [word]})
    titles = [title("Note ") for _ in range(n(800))]
    notes = await asyncio.gather(*(one(post("/notes", {"title": t, "content": note_body(titles), "tags": rng.sample(WORDS, k=rng.randint(0, 3)),
                                                         "folder_id": rng.choice(folders)["id"] if folders and rng.random() < 0.8 else None})) for t in titles))
    print(f"seeded {len([x for x in notes if x])} notes", flush=True)

    await asyncio.gather(*(one(post("/inbox", {"content": words(rng.randint(3, 12))})) for _ in range(n(300))))
    world = World(projects=[p["id"] for p in projects])
    await asyncio.gather(*(one(upload(a, world, size=min(int(rng.lognormvariate(13.1, 1.1)), 8_000_000), label="seed:file")) for _ in range(n(120))))
    print("seeded inbox and files", flush=True)


async def steady(actors: dict[str, Actor], w: World, seconds: int, desktops: int, phones: int, think_scale: float = 1.0) -> None:
    stop = time.time() + seconds
    tasks = [poll(actors["desktop"], stop), poll(actors["phone"], stop)]
    tasks += [drive(actors["desktop"], w, DESKTOP, stop, (4 * think_scale, 10 * think_scale)) for _ in range(desktops)]
    tasks += [drive(actors["phone"], w, PHONE, stop, (8 * think_scale, 20 * think_scale)) for _ in range(phones)]
    await asyncio.gather(*tasks)


async def burst(actors: dict[str, Actor], w: World, seconds: int, desktops: int = 6, phones: int = 2, think_scale: float = 1.0) -> None:
    """A modest burst: several tabs hammering with almost no think time, a Shortcut batch of 50
    captures, and a 25 MB upload, all at once."""
    stop = time.time() + seconds

    async def shortcut_batch() -> None:
        await asyncio.sleep(seconds / 4)
        await asyncio.gather(*(capture(actors["phone"], w) for _ in range(50)))

    async def big_upload() -> None:
        await asyncio.sleep(seconds / 3)
        await upload(actors["desktop"], w, size=25_900_000, label="file:upload-25MB")

    await asyncio.gather(
        *(drive(actors["desktop"], w, DESKTOP, stop, (0.2 * think_scale, 1.0 * think_scale)) for _ in range(desktops)),
        *(drive(actors["phone"], w, PHONE, stop, (0.5 * think_scale, 2.0 * think_scale)) for _ in range(phones)),
        shortcut_batch(), big_upload(),
    )


async def ops(actors: dict[str, Actor], w: World, reps: int) -> None:
    """Each operation on its own, one at a time, so its latency is not another request's queueing."""
    a = actors["desktop"]
    for path in ["/", "/tasks", "/projects", "/habits", "/goals", "/inbox", "/analytics", "/notes", "/settings"]:
        a.assets_seen = True
        for _ in range(reps):
            await visit(a, w, path)
    for fn in (create_task, complete_task, edit_task, run_command, log_habit, search, create_note, note_session, plan, schedule, download):
        for _ in range(reps):
            await fn(a, w)
    for size, label in ((1_000_000, "1MB"), (10_000_000, "10MB"), (25_900_000, "25MB")):
        for _ in range(3):
            await upload(a, w, size=size, label=f"file:upload-{label}")
    for _ in range(reps):
        await capture(actors["phone"], w)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--phase", default=None)
    sub = parser.add_subparsers(dest="scenario", required=True)
    sub.add_parser("seed").add_argument("--scale", type=float, default=1.0)
    for name in ("steady", "burst", "idle"):
        p = sub.add_parser(name)
        p.add_argument("--seconds", type=int, default=300)
        p.add_argument("--desktops", type=int, default=1)
        p.add_argument("--phones", type=int, default=1)
        p.add_argument("--think-scale", type=float, default=1.0)
    sub.add_parser("ops").add_argument("--reps", type=int, default=20)
    sub.add_parser("uploads")
    args = parser.parse_args()

    s = json.loads(SESSIONS.read_text())
    recorder = Recorder(OUT / "requests.jsonl", phase=args.phase or args.scenario)
    actors = {name: Actor(name, args.base, s[name], s["cookie_name"], s["origin"], recorder, s["capture_token"])
              for name in ("desktop", "phone")}
    world = await load_world(actors["desktop"])
    recorder.rows.clear()
    mark("start", recorder.phase)
    match args.scenario:
        case "seed":
            await seed(actors["desktop"], args.scale)
        case "steady":
            await steady(actors, world, args.seconds, args.desktops, args.phones, args.think_scale)
        case "burst":
            await burst(actors, world, args.seconds, args.desktops if args.desktops != 1 else 6, args.phones if args.phones != 1 else 2, args.think_scale)
        case "ops":
            await ops(actors, world, args.reps)
        case "uploads":
            for size, label in ((1_000_000, "1MB"), (10_000_000, "10MB"), (25_900_000, "25MB")):
                for _ in range(3):
                    await upload(actors["desktop"], world, size=size, label=f"file:upload-{label}")
                await asyncio.gather(*(download(actors["desktop"], world) for _ in range(3)))
        case "idle":
            await asyncio.sleep(args.seconds)
    mark("end", recorder.phase)
    recorder.flush()
    await asyncio.gather(*(a.http.aclose() for a in actors.values()))


if __name__ == "__main__":
    asyncio.run(main())
