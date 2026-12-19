#!/bin/sh
# Runs inside the box. One CSV row per cgroup per second, read straight from cgroup v2 files so the
# sampler itself costs almost nothing. Usage: sampler.sh OUT.csv
OUT="${1:-/bench/samples.csv}"
echo $$ > "${OUT}.pid"
echo "ts,name,current,anon,file,inactive_file,kernel,shmem,peak,cpu_usec,throttled_usec,pids,oom_kill,mem_max_hits,majfault,mem_some_us,mem_full_us,cpu_some_us,cpu_full_us,io_read,io_write" > "$OUT"
exec awk -v OUT="$OUT" '
function slurp(path,   line, all) {
  all = ""
  while ((getline line < path) > 0) all = all line "\n"
  close(path)
  return all
}
function num(path,   line) {
  line = ""
  if ((getline line < path) <= 0) line = 0
  close(path)
  return line + 0
}
function stat(text, key,   n, lines, i, parts) {
  n = split(text, lines, "\n")
  for (i = 1; i <= n; i++) {
    split(lines[i], parts, " ")
    if (parts[1] == key) return parts[2] + 0
  }
  return 0
}
function psi(path,   t, parts, line, some, full) {
  some = 0; full = 0
  while ((getline line < path) > 0) {
    split(line, parts, " ")
    sub("total=", "", parts[5])
    if (parts[1] == "some") some = parts[5] + 0
    if (parts[1] == "full") full = parts[5] + 0
  }
  close(path)
  return some "," full
}
function io(path,   line, parts, i, kv, r, w) {
  r = 0; w = 0
  while ((getline line < path) > 0) {
    n = split(line, parts, " ")
    for (i = 2; i <= n; i++) {
      split(parts[i], kv, "=")
      if (kv[1] == "rbytes") r += kv[2]
      if (kv[1] == "wbytes") w += kv[2]
    }
  }
  close(path)
  return r "," w
}
function row(ts, name, dir,   m, c, e, cp) {
  m = slurp(dir "/memory.stat"); c = slurp(dir "/cpu.stat"); e = slurp(dir "/memory.events")
  printf "%s,%s,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%d,%s,%s,%s\n", ts, name, num(dir "/memory.current"), \
    stat(m, "anon"), stat(m, "file"), stat(m, "inactive_file"), stat(m, "kernel"), stat(m, "shmem"), \
    num(dir "/memory.peak"), stat(c, "usage_usec"), stat(c, "throttled_usec"), num(dir "/pids.current"), \
    stat(e, "oom_kill"), stat(e, "max"), stat(m, "pgmajfault"), psi(dir "/memory.pressure"), psi(dir "/cpu.pressure"), io(dir "/io.stat") >> OUT
}
function refresh(   cmd, line, parts) {
  delete names
  cmd = "docker ps --no-trunc --format \"{{.ID}} {{.Names}}\" 2>/dev/null"
  while ((cmd | getline line) > 0) { split(line, parts, " "); names[parts[1]] = parts[2] }
  close(cmd)
}
function rss(proc,   cmd, pid, line, kb) {
  cmd = "pidof " proc; pid = ""
  cmd | getline pid; close(cmd)
  split(pid, p, " ")
  kb = 0
  while ((getline line < ("/proc/" p[1] "/status")) > 0) if (line ~ /^VmRSS/) { split(line, q, " "); kb = q[2] }
  close("/proc/" p[1] "/status")
  return kb * 1024
}
BEGIN {
  tick = 0
  while (1) {
    "date +%s.%N" | getline ts; close("date +%s.%N")
    if (tick % 5 == 0) refresh()
    row(ts, "BOX", "/sys/fs/cgroup")
    for (id in names) row(ts, names[id], "/sys/fs/cgroup/docker/" id)
    if (tick % 5 == 0) {
      printf "%s,PROC:dockerd,%d,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0\n", ts, rss("dockerd") >> OUT
      printf "%s,PROC:containerd,%d,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0\n", ts, rss("containerd") >> OUT
    }
    close(OUT)
    system("sleep 1")
    tick++
  }
}'
