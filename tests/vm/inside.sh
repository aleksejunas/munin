#!/bin/bash
# Runs inside a fresh Omarchy VM, in the desktop session, as its user. The
# plugin's files are in ~/munin. Installs munin the way a user would, looks
# at it, then puts the machine under real memory pressure and records what
# munin reported against what the kernel did. Everything lands in ~/out.
set -uo pipefail
export PATH="/usr/share/omarchy/bin:$PATH" OMARCHY_PATH=/usr/share/omarchy
id=io.github.aleksejunas.munin
out=~/out
mkdir -p "$out"
failures=0
check() { if "$@"; then echo "ok   $*"; else echo "FAIL $*"; failures=$((failures + 1)); fi; }
status() { omarchy-shell munin status 2>/dev/null; }

{
  echo "omarchy $(omarchy version 2>/dev/null || pacman -Q omarchy 2>/dev/null)"
  uname -r
  free -m
  cat /proc/swaps
} >"$out/system.txt" 2>&1

# Install as a user would: into the plugins folder, enabled, on the bar.
mkdir -p ~/.config/omarchy/plugins
cp -r ~/munin ~/.config/omarchy/plugins/$id
check test -x ~/.config/omarchy/plugins/$id/bin/munin
check omarchy plugin validate ~/.config/omarchy/plugins/$id
omarchy plugin enable $id >"$out/enable.txt" 2>&1
omarchy bar put $id --section right >>"$out/enable.txt" 2>&1
for _ in $(seq 60); do status >/dev/null && break; sleep 1; done
check status
status >"$out/status-start.json"

# The widget in each state, and the helper's view of this machine.
for set in "level=ok" "level=warning zramPercent=80" "level=critical zramPercent=95" "snoozed=true"; do
  name=$(echo "$set" | cut -d' ' -f1 | tr '=' '-')
  args=()
  read -ra pairs <<<"$set"
  for pair in "${pairs[@]}"; do args+=(--set "$pair"); done
  omarchy agent look plugin ~/.config/omarchy/plugins/$id "${args[@]}" \
    --out "$out/widget-$name.png" >>"$out/look.txt" 2>&1
done
check bash -c "! grep -qi error '$out/look.txt'"
~/.config/omarchy/plugins/$id/bin/munin details --top 8 --scratch-age-hours 12 >"$out/details.json"
check jq -e '.metrics and .apps' "$out/details.json"

# The alert path with synthetic numbers: notification, panel without focus.
omarchy-shell munin resetAlerts >/dev/null
omarchy-shell munin simulate critical >"$out/simulate.json"
sleep 4
check bash -c 'hyprctl layers -j | grep -q "\"omarchy-munin\""'
grim "$out/simulated-critical.png"
omarchy-shell munin simulate off >/dev/null
omarchy-shell munin close >/dev/null
sleep 2

# The simulated level settles over a few calm samples; start from ok.
for _ in $(seq 60); do [[ $(status | jq -r .level) == ok ]] && break; sleep 1; done
check bash -c "[[ \$(omarchy-shell munin status | jq -r .level) == ok ]]"

# Real pressure. Pages are half random, half zero, so zram compresses them
# about as well as ordinary program memory. Grow until munin is critical
# for a while or the machine is nearly out, never further.
omarchy-shell munin resetAlerts >/dev/null
# A clean screen for the preview: no welcome notifications, pointer aside.
omarchy-shell notifications dismissAll >/dev/null 2>&1 || true
hyprctl dispatch movecursor 5 795 >/dev/null 2>&1 || true
hyprctl dispatch movecursortocorner 0 >/dev/null 2>&1 || true
# The hog runs as a unit of its own, under the user manager rather than
# under this script, so munin lists it as its own app, named memory-hog.
cat >~/memory-hog.py <<'PY'
import json, os, subprocess, sys, time
with open("/proc/self/comm", "w") as comm:
    comm.write("memory-hog")
log = open(sys.argv[1], "w")
log.write("seconds,allocated_mib,available_mib,zram_used_mib,disk_swap_mib,psi_some10,level\n")
page = 4096
def chunk():
    return b"".join(os.urandom(page // 2) + bytes(page // 2) for _ in range(64 * 1024 * 1024 // page))
held, start, critical_since = [], time.monotonic(), None
while time.monotonic() - start < 300:
    try:
        s = json.loads(subprocess.run(["omarchy-shell", "munin", "status"], capture_output=True, text=True, timeout=10).stdout)
    except Exception:
        s = {}
    m = s.get("metrics") or {}
    mib = lambda v: round((v or 0) / 1048576)
    available = mib((m.get("memory") or {}).get("available"))
    log.write(",".join(str(v) for v in (
        round(time.monotonic() - start, 1), len(held) * 64, available,
        mib((m.get("zram") or {}).get("used")), mib((m.get("disk") or {}).get("used")),
        (m.get("psi") or {}).get("someAvg10", ""), s.get("level", "")
    )) + "\n")
    log.flush()
    if available and available < 150:
        log.write("# stopped: under 150 MiB available\n")
        break
    if s.get("level") == "critical":
        # Hold what is allocated; munin should stay critical and open.
        if critical_since is None:
            critical_since = time.monotonic()
            shot = False
        if not shot and time.monotonic() - critical_since > 5:
            # The preview: the panel munin opened itself, under real pressure.
            try:
                subprocess.run(["grim", os.path.join(os.path.dirname(sys.argv[1]), "preview-full.png")], timeout=10)
            except Exception:
                pass
            shot = True
        if time.monotonic() - critical_since > 15:
            break
    else:
        held.append(chunk())
    time.sleep(0.5)
PY
systemd-run --user --quiet --collect --wait --unit munin-memory-hog -E PATH="$PATH" \
  python3 -I ~/memory-hog.py "$out/pressure.csv" >/dev/null 2>&1
sleep 3
grim "$out/pressure-critical.png"
hyprctl layers -j >"$out/layers.json"
sleep 20
status >"$out/status-end.json"

# What the run showed.
kills=$(journalctl -k -b --no-pager 2>/dev/null | grep -ciE 'Out of memory: Killed process|oom-kill:' || true)
python3 -I - "$out/pressure.csv" "${kills:-0}" >"$out/pressure-summary.txt" <<'PY'
import csv, sys
lines = open(sys.argv[1]).read().splitlines()
rows = list(csv.DictReader(l for l in lines if not l.startswith("#")))
total = None
first = lambda *levels: next((r for r in rows if r["level"] in levels), None)
warn, crit = first("warning", "critical"), first("critical")
mib = lambda r, k: int(float(r[k] or 0))
print(f"samples: {len(rows)}")
for name, row in (("warning", warn), ("critical", crit)):
    print(f"{name}: " + (f"at {row['seconds']} s, {row['allocated_mib']} MiB allocated, disk swap {row['disk_swap_mib']} MiB, zram {row['zram_used_mib']} MiB, available {row['available_mib']} MiB" if row else "never"))
start_avail = mib(rows[0], "available_mib") if rows else 0
has_disk_swap = any(mib(r, "disk_swap_mib") > 0 for r in rows)
print("max disk swap during run:", max((mib(r, "disk_swap_mib") for r in rows), default=0), "MiB")
print("stopped by the emergency limit" if any(l.startswith("# stopped") for l in lines) else "stopped after critical held")
problems = []
if rows and rows[0]["level"] != "ok":
    problems.append("did not start from ok")
if warn is None:
    problems.append("never warned")
elif has_disk_swap and mib(warn, "disk_swap_mib") > 100:
    problems.append("warned only after disk swap passed 100 MiB")
elif warn["level"] == "critical":
    problems.append("went straight to critical without a warning first")
if crit is None:
    problems.append("never reached critical before the emergency limit")
for p in problems:
    print("PROBLEM", p)
kills = int(sys.argv[2]) if len(sys.argv) > 2 else 0
print("processes the kernel killed for memory:", kills)
if kills:
    problems.append("the kernel killed processes before munin's alert helped")
print("RESULT", "ok" if not problems else "failed")
sys.exit(1 if problems else 0)
PY
summary=$?
check test "$summary" -eq 0
cat "$out/pressure-summary.txt"
check bash -c "jq -e '.level' '$out/status-end.json' >/dev/null"
journalctl --user -b --no-pager | grep -iE "munin|$id" >"$out/journal.txt" || true
check bash -c "! grep -E 'TypeError|ReferenceError|is not defined|Cannot assign' '$out/journal.txt'"
echo "failures: $failures"
exit "$failures"
