#!/usr/bin/env python3
"""Run a real, isolated CLI workflow; never contact an installed coordinator."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]

def main():
    with tempfile.TemporaryDirectory(prefix="zp9-demo-") as temp:
        state = Path(temp) / "state"
        state.mkdir(mode=0o700)
        sock = state / "coord.sock"
        daemon = subprocess.Popen(
            [sys.executable, "-I", "-B", str(ROOT / "zp9_coord_daemon.py"),
             "--state-dir", str(state)],
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        try:
            for _ in range(80):
                if sock.exists():
                    break
                if daemon.poll() is not None:
                    raise RuntimeError("Demo daemon exited")
                time.sleep(0.1)
            if not sock.exists():
                raise RuntimeError("Demo socket not ready")
            def call(args, expected=0):
                result = subprocess.run(
                    [sys.executable, "-I", "-B", str(ROOT / "zp9-coord"),
                     "--socket", str(sock)] + args, capture_output=True, text=True, timeout=15)
                reply = json.loads(result.stdout)
                if result.returncode != expected or reply["ok"] != (expected == 0):
                    raise RuntimeError("Unexpected demo result: " + str(reply))
                print("$ zp9-coord " + " ".join(args), flush=True)
                selected = {k: reply[k] for k in ("ok", "owner", "epoch", "error", "released", "status") if k in reply}
                print(json.dumps(selected, sort_keys=True), flush=True)
                print(flush=True)
                return reply
            first = call(["lock-acquire", "--key", "task:demo", "--type", "task",
                          "--actor", "builder", "--lease", "60"])
            assert first["owner"] == "builder"
            conflict = call(["lock-acquire", "--key", "task:demo", "--type", "task",
                             "--actor", "reviewer", "--lease", "60"], 2)
            assert conflict["error"] == "LOCK_HELD"
            baton = call(["baton-take", "--actor", "next-lead", "--expect-epoch", "1"])
            assert baton["epoch"] == 2
            stale = call(["task-upsert", "--id", "demo", "--project", "demo", "--title",
                          "Demo", "--status", "IN_PROGRESS", "--actor", "lead", "--epoch", "1"], 2)
            assert stale["error"] == "STALE_EPOCH"
            call(["lock-release", "--key", "task:demo", "--actor", "builder"])
            print("Demo complete: duplicate claim and stale epoch rejected.", flush=True)
        finally:
            daemon.terminate()
            try:
                daemon.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                daemon.kill()
                daemon.communicate()

if __name__ == "__main__":
    main()
