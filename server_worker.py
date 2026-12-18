"""HydraDrive remote protocol. Runs as the SSH user, never as root."""
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid

os.umask(0o077)
BASE = Path.home() / ".local/state/hydradrive/jobs"
ACTIVE = ("queued", "running")


def atomic(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, path)


def folder(root, path):
    root = Path(root).resolve(strict=True)
    target = Path(path).resolve()
    if not root.is_dir() or (target != root and root not in target.parents):
        raise ValueError("Path outside configured destination root")
    return target


def source(remote, parts):
    if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]*", remote):
        raise ValueError("Invalid rclone remote")
    if any(not p or p in (".", "..") or "/" in p or "\x00" in p for p in parts):
        raise ValueError("Invalid source folder")
    return remote + ":" + "/".join(parts)


def rclone(args):
    result = subprocess.run(["rclone"] + args, capture_output=True, text=True, timeout=600)
    if result.returncode:
        raise RuntimeError(result.stderr.strip()[-1000:] or "rclone failed")
    return json.loads(result.stdout)


def session(jid):
    return "hydradrive-" + jid


def jobdir(jid):
    if not re.fullmatch(r"[0-9a-f]{32}", jid):
        raise ValueError("Invalid transfer ID")
    return BASE / jid


def get_job(jid):
    d = jobdir(jid)
    data = json.loads((d / "job.json").read_text())
    if data["state"] in ACTIVE:
        live = subprocess.run(["tmux", "has-session", "-t", "=" + session(jid)],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if live.returncode:
            # Do not persist inferred state: a worker finishing concurrently is authoritative.
            data = json.loads((d / "job.json").read_text())
            if data["state"] in ACTIVE:
                data["state"] = "interrupted"
    try:
        with (d / "transfer.log").open("rb") as f:
            f.seek(max(0, f.seek(0, 2) - 32768))
            lines = f.read().decode("utf-8", "replace").splitlines()
        for line in reversed(lines):
            try:
                msg = json.loads(line).get("msg", "")
            except ValueError:
                msg = line
            if "Transferred:" in msg or "ETA" in msg or re.search(r"\d+(?:\.\d+)?%.*(?:/s|Bytes)", msg):
                data["progress"] = msg.replace("\n", " ")
                break
        data["tail"] = lines[-8:]
    except OSError:
        pass
    return data


def worker(jid):
    d = jobdir(jid)
    meta = d / "job.json"
    job = json.loads(meta.read_text())
    lock = (BASE / "queue.lock").open("a")
    proc = None
    def stopped():
        return (d / "cancel").exists()
    def finish(state, code=None, error=None):
        job.update(state=state, code=code, ended=time.time())
        if error:
            job["error"] = str(error)
        atomic(meta, job)
    try:
        while True:
            if stopped():
                finish("cancelled")
                return
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(.5)
        if stopped():
            finish("cancelled")
            return
        dest = folder(job["root"], job["dest"])
        if dest != Path(job["dest"]):
            raise ValueError("Destination changed after job creation")
        if not dest.parent.is_dir():
            raise ValueError("Destination parent is missing")
        job.update(state="running", started=time.time())
        atomic(meta, job)
        cmd = ["rclone", "copy", job["source"], str(dest), "--drive-shared-with-me",
               "--transfers", "4", "--checkers", "8", "--retries", "10",
               "--stats", "2s", "--stats-one-line", "--stats-log-level", "NOTICE",
               "--log-level", "INFO", "--use-json-log"]
        with (d / "transfer.log").open("a") as log:
            proc = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            while proc.poll() is None:
                if stopped():
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                        proc.wait(timeout=15)
                    except ProcessLookupError:
                        pass
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                        proc.wait()
                    finish("cancelled", proc.returncode)
                    return
                time.sleep(.5)
        finish("complete" if proc.returncode == 0 else "failed", proc.returncode)
    except Exception as exc:
        finish("failed", error=exc)
    finally:
        lock.close()


def handle(req):
    op = req["op"]
    if op == "test":
        for cmd in ("rclone", "tmux"):
            if not shutil.which(cmd):
                raise RuntimeError(cmd + " not installed on server")
        remotes = subprocess.check_output(["rclone", "listremotes"], text=True, timeout=20).splitlines()
        if req["remote"] + ":" not in remotes:
            raise ValueError("rclone remote not configured on server")
        path = folder(req["root"], req["root"])
        if not os.access(path, os.W_OK | os.X_OK):
            raise ValueError("Destination root not writable")
        return {"root": str(path), "free": shutil.disk_usage(path).free}
    if op == "drive":
        return rclone(["lsjson", source(req["remote"], req["parts"]), "--drive-shared-with-me", "--max-depth", "1"])
    if op == "size":
        return rclone(["size", source(req["remote"], req["parts"]), "--drive-shared-with-me", "--json"])
    if op in ("list", "mkdir", "start"):
        path = folder(req["root"], req["path"])
        if not path.is_dir():
            raise ValueError("Destination folder not found")
        if op == "list":
            entries = []
            for p in path.iterdir():
                try:
                    if p.name.startswith(".") or p.is_symlink():
                        continue
                    if p.is_dir():
                        entries.append({"name": p.name, "is_dir": True, "size": 0})
                    elif p.is_file():
                        entries.append({"name": p.name, "is_dir": False, "size": p.stat().st_size})
                except OSError:
                    pass
            return {"folders": [e["name"] for e in entries if e["is_dir"]],
                    "entries": entries, "free": shutil.disk_usage(path).free}
        if not os.access(path, os.W_OK | os.X_OK):
            raise ValueError("Destination not writable")
        if op == "mkdir":
            name = req["name"]
            if not name or name in (".", "..") or "/" in name or "\x00" in name:
                raise ValueError("Invalid folder name")
            (path / name).mkdir()
            return True
        parts = req["parts"]
        src = source(req["remote"], parts)
        if not parts:
            raise ValueError("Select a folder")
        dest = path / parts[-1]
        if dest.is_symlink() or folder(req["root"], dest) != dest:
            raise ValueError("Destination is a symlink")
        BASE.mkdir(parents=True, exist_ok=True)
        jid = uuid.uuid4().hex
        d = jobdir(jid)
        d.mkdir()
        # Persist only non-secret job metadata. Worker source is installed in this private job dir.
        (d / "worker.py").write_text(req["worker"])
        meta = {"id": jid, "source": src, "dest": str(dest), "root": str(Path(req["root"]).resolve()),
                "state": "queued", "created": time.time()}
        atomic(d / "job.json", meta)
        cmd = shlex.join([sys.executable, str(d / "worker.py"), "--worker", jid])
        try:
            subprocess.run(["tmux", "new-session", "-d", "-s", session(jid), cmd],
                           check=True, capture_output=True, text=True, timeout=15)
        except Exception as exc:
            meta.update(state="failed", error=str(exc))
            atomic(d / "job.json", meta)
            raise
        return jid
    if op == "job":
        return get_job(req["id"])
    if op == "jobs":
        if not BASE.exists():
            return []
        rows = []
        for d in BASE.iterdir():
            if d.is_dir() and re.fullmatch(r"[0-9a-f]{32}", d.name):
                try:
                    rows.append(get_job(d.name))
                except (OSError, ValueError):
                    continue
        return sorted(rows, key=lambda x: x["created"], reverse=True)
    if op == "cancel":
        job = get_job(req["id"])
        if job["state"] not in ACTIVE:
            raise ValueError("Job is not active")
        (jobdir(req["id"]) / "cancel").touch()
        return True
    raise ValueError("Unknown operation")


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        worker(sys.argv[2])
    else:
        try:
            print(json.dumps({"ok": True, "data": handle(json.loads(sys.argv[1]))}, ensure_ascii=False))
        except Exception as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
