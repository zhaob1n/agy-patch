#!/usr/bin/env python3
"""One-turn token-minimal probe: hydrogen/low trickle against real agy binary."""
import os, subprocess, time

BIN = os.environ.get("AGY_TEST_BIN", os.path.expanduser("~/.local/bin/agy"))
MODEL = os.environ["AGY_TEST_MODEL"]
BRAIN = os.path.expanduser("~/.gemini/antigravity-cli/brain")
OUT = "/tmp/agy-probe2-out.txt"


def brain_dirs():
    return set(os.listdir(BRAIN))


def descendants(root):
    ppid = {}
    for pid in os.listdir("/proc"):
        if pid.isdigit():
            try:
                with open(f"/proc/{pid}/stat") as f:
                    ppid[int(pid)] = int(f.read().rsplit(") ", 1)[1].split()[1])
            except Exception:
                pass
    out, frontier = {root}, [root]
    while frontier:
        cur = frontier.pop()
        for pid, p in ppid.items():
            if p == cur and pid not in out:
                out.add(pid); frontier.append(pid)
    return out


def sum_write_bytes(pids):
    tot = 0
    for pid in pids:
        try:
            with open(f"/proc/{pid}/io") as f:
                for line in f:
                    if line.startswith("write_bytes:"):
                        tot += int(line.split()[1])
        except Exception:
            pass
    return tot


pre = brain_dirs()
prompt = "Run exactly this command and wait for it to finish, then reply DONE: python3 ~/agy-patch/verification/trickle.py"
t0 = time.time()
with open(OUT, "w") as out:
    proc = subprocess.Popen(
        [BIN, "--print", prompt, "--dangerously-skip-permissions",
         "--disable-slash-commands", "--effort", "low", "--model", MODEL,
         "--print-timeout", "180s"],
        cwd="/tmp", stdout=out, stderr=subprocess.STDOUT)
print(f"launched pid={proc.pid} bin={BIN} model={MODEL}", flush=True)
samples = []
while proc.poll() is None and time.time() - t0 < 240:
    time.sleep(0.5)
    mx = 0
    for u in brain_dirs() - pre:
        td = os.path.join(BRAIN, u, ".system_generated", "tasks")
        try:
            for n in os.listdir(td):
                if n.startswith("task-"):
                    mx = max(mx, os.path.getsize(os.path.join(td, n)))
        except OSError:
            pass
    samples.append((time.time() - t0, mx, sum_write_bytes(descendants(proc.pid))))
print(f"agy exit={proc.poll()}")
for u in sorted(brain_dirs() - pre):
    base = os.path.join(BRAIN, u, ".system_generated")
    print(f"NEWBRAIN {u}")
    for root, _dn, fn in os.walk(base):
        for n in fn:
            if n.startswith("task-") or n == "output.txt":
                p = os.path.join(root, n)
                print(f"  size={os.path.getsize(p):,} {os.path.relpath(p, base)}")
print("--- timeline every ~2s ---")
for i, (t, mx, wb) in enumerate(samples):
    if i % 4 == 0:
        print(f"t={t:6.1f}s tasklog={mx:>9,} write_bytes={wb:,}")
print("--- agy output ---")
print(open(OUT).read()[:500])
