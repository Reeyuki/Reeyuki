#!/usr/bin/env python3
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SITE_ID = "aded844c-02d8-4aaa-864e-bc470ddc5216"
KV = "191b956abf4d4fd98d7046c718b35726"
STATE_DIR = Path.home() / ".local/state/guestbook-sync"


def merge(kv, netlify, seen):
    kv_ids = {x["id"] for x in kv}
    new = [x for x in netlify if x["id"] not in kv_ids and x["id"] not in seen]
    return sorted(kv + new, key=lambda x: x["id"]), new


def run(args, env=None, capture=True):
    return subprocess.run(args, env=env, stdin=subprocess.DEVNULL, timeout=180,
                          text=True, stdout=subprocess.PIPE if capture else None,
                          stderr=subprocess.PIPE if capture else None)


def read_list(path):
    try:
        with open(path, encoding="utf-8") as f:
            value = json.load(f)
        return value if isinstance(value, list) else None
    except (OSError, ValueError):
        return None


def notify(msg):
    print(msg, flush=True)
    try:
        run(["notify-send", "-u", "critical", "-a", "guestbook-sync", "Guestbook sync", msg])
    except (OSError, subprocess.TimeoutExpired):
        pass


def kv_read():
    p = run(["npx", "-y", "wrangler", "kv", "key", "get", "messages",
             f"--namespace-id={KV}", "--remote", "--text"])
    if p.returncode:
        return None
    try:
        value = json.loads(p.stdout)
        return value if isinstance(value, list) else None
    except ValueError:
        return None


def main():
    if sys.argv[1:] == ["--test"]:
        a = {"id": 3, "name": "a", "message": "a", "timestamp": "", "approved": True}
        b = dict(a, id=1)
        merged, new = merge([a], [a, b], set())
        merged2, new2 = merge([a], [b], {1})
        assert [x["id"] for x in merged] == [1, 3] and len(new) == 1
        assert merged2 == [a] and not new2
        print("guestbook-sync self-test passed")
        return 0
    if sys.argv[1:] == ["--ack"]:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        (STATE_DIR / "acked").touch()
        return 0
    if sys.argv[1:]:
        return 2
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    done = STATE_DIR / "done"
    if done.exists() and not (STATE_DIR / "acked").exists():
        notify(done.read_text().strip())
    with tempfile.TemporaryDirectory() as td:
        netfile = Path(td) / "netlify.json"
        env = os.environ.copy()
        env["NETLIFY_SITE_ID"] = SITE_ID
        try:
            p = run(["npx", "-y", "netlify-cli", "blobs:get", "guestbook", "messages", "-O", str(netfile)], env)
        except (OSError, subprocess.TimeoutExpired):
            p = None
        net = read_list(netfile) if p and p.returncode == 0 else None
        if net is None:
            stamp = STATE_DIR / "netlify-unreachable"
            now = time.time()
            try:
                old = float(stamp.read_text())
            except (OSError, ValueError):
                old = 0
            if now - old >= 86400:
                notify("Netlify still unreachable, comments not synced yet")
                stamp.write_text(str(now))
            return 1
        current = kv_read()
        if current is None:
            return 1
        seenfile = STATE_DIR / "seen.json"
        if seenfile.exists():
            try:
                seen = set(json.loads(seenfile.read_text()))
            except (OSError, ValueError, TypeError):
                return 1
        else:
            seen = {x["id"] for x in current}
        # Re-read immediately before composing the write, reducing concurrent overwrite risk.
        latest = kv_read()
        if latest is None:
            return 1
        merged, new = merge(latest, net, seen)
        if new:
            backup = STATE_DIR / f"backup-{int(time.time())}.json"
            backup.write_text(json.dumps(latest, ensure_ascii=False, indent=2) + "\n")
            out = Path(td) / "merged.json"
            out.write_text(json.dumps(merged, ensure_ascii=False) + "\n")
            try:
                p = run(["npx", "-y", "wrangler", "kv", "key", "put", "messages",
                         "--path", str(out), f"--namespace-id={KV}", "--remote"])
            except (OSError, subprocess.TimeoutExpired):
                return 1
            if p.returncode:
                return 1
        ids = seen | {x["id"] for x in net} | {x["id"] for x in latest}
        seenfile.write_text(json.dumps(sorted(ids)) + "\n")
        if new:
            msg = f"Merged {len(new)} comments from Netlify. Run: guestbook-sync --ack"
            done.write_text(msg)
            (STATE_DIR / "acked").unlink(missing_ok=True)
            notify(msg)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except subprocess.TimeoutExpired:
        sys.exit(1)
