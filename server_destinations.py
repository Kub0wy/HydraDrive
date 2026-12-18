"""Client-side SSH profiles and remote HydraDrive operations."""
from dataclasses import dataclass, asdict
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import subprocess
import tempfile

PROFILES = Path.home() / ".config/hydradrive/servers.json"
WORKER = Path(__file__).with_name("server_worker.py").read_text()


@dataclass(frozen=True)
class Server:
    name: str
    host: str
    user: str
    port: int
    identity: str
    root: str
    remote: str

    def validate(self):
        if not self.name.strip() or any(not c.isprintable() for c in self.name):
            raise ValueError("Enter a server name")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", self.host):
            raise ValueError("Enter a hostname or IP (without user or port)")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]*", self.user):
            raise ValueError("Invalid SSH user")
        if not 1 <= self.port <= 65535:
            raise ValueError("Invalid port")
        if not PurePosixPath(self.root).is_absolute():
            raise ValueError("Enter an absolute server folder path")
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_. -]*", self.remote):
            raise ValueError("Invalid rclone remote name")
        if self.identity and not Path(self.identity).expanduser().is_file():
            raise ValueError("SSH key file not found")
        return self

    def ssh(self, interactive=False):
        args = ["ssh", "-p", str(self.port), "-o", "ConnectTimeout=8",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=2",
                "-o", "StrictHostKeyChecking=" + ("ask" if interactive else "yes"),
                "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no"]
        if not interactive:
            args += ["-o", "BatchMode=yes"]
        if self.identity:
            args += ["-i", str(Path(self.identity).expanduser()), "-o", "IdentitiesOnly=yes"]
        return args + ["-l", self.user, "--", self.host]

    def call(self, op, **kwargs):
        self.validate()
        req = dict(op=op, remote=self.remote, root=self.root, **kwargs)
        if op == "start":
            req["worker"] = WORKER
        command = shlex.join(["python3", "-c", WORKER, json.dumps(req, ensure_ascii=False)])
        limit = 620 if op == "size" else 60
        result = subprocess.run(self.ssh() + [command], capture_output=True, text=True, timeout=limit)
        if result.returncode:
            raise RuntimeError(result.stderr.strip()[-600:] or "SSH failed")
        try:
            response = json.loads(result.stdout)
        except ValueError:
            raise RuntimeError("Invalid server response (check Python 3 and SSH shell)")
        if not response["ok"]:
            raise RuntimeError(response["error"])
        return response["data"]


def load_servers():
    try:
        data = json.loads(PROFILES.read_text())
        return [Server(**item) for item in data]
    except FileNotFoundError:
        return []


def save_servers(servers):
    PROFILES.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", dir=PROFILES.parent, delete=False) as out:
        json.dump([asdict(s) for s in servers], out, ensure_ascii=False, indent=2)
        tmp = out.name
    os.chmod(tmp, 0o600)
    os.replace(tmp, PROFILES)


def progress_percent(message):
    """First percent in rclone's one-line byte counters, not a file counter."""
    match = re.search(r"(\d+(?:\.\d+)?)\s*%", str(message))
    return min(100.0, float(match.group(1))) if match else None


class RemoteTransfer:
    """Monitor a detached remote job without tying its lifetime to this client."""
    def __init__(self, server, jid, source="", dest="", interval=2):
        import threading
        self.server = server
        self.jid = jid
        self.source = source
        self.dest = dest
        self.stats = "Waiting for server status..."
        self.percent = None
        self.done = False
        self.code = None
        self.cancelled = False
        self.auth_error = False
        self.state = "connecting"
        self.messages = []
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.cancel_event = threading.Event()
        self.interval = interval
        self.thread = threading.Thread(target=self.monitor, daemon=True)
        self.thread.start()

    def monitor(self):
        while not self.stop_event.is_set():
            try:
                if self.cancel_event.is_set():
                    self.cancel_event.clear()
                    try:
                        self.server.call("cancel", id=self.jid)
                    except Exception as exc:
                        with self.lock:
                            self.messages = ["Cancel request failed: " + str(exc)]
                job = self.server.call("job", id=self.jid)
                with self.lock:
                    self.state = job["state"]
                    self.source = job.get("source", self.source)
                    self.dest = job.get("dest", self.dest)
                    self.stats = job.get("progress") or {
                        "queued": "Queued: waiting for another server transfer",
                        "running": "Starting transfer; waiting for rclone counters...",
                        "complete": "Copy finished",
                        "interrupted": "Server job was interrupted",
                        "cancelled": "Cancelled",
                        "failed": "Transfer failed",
                    }.get(self.state, self.state)
                    value = progress_percent(self.stats)
                    if value is not None:
                        self.percent = value
                    self.messages = []
                    for line in job.get("tail", []):
                        try:
                            info = json.loads(line)
                            if info.get("level") in ("error", "warning") or "Copied" in info.get("msg", ""):
                                self.messages.append(info.get("msg", ""))
                        except (ValueError, AttributeError):
                            pass
                    if job.get("error"):
                        self.messages.append(job["error"])
                    if self.state not in ("queued", "running"):
                        self.code = 0 if self.state == "complete" else job.get("code") or 1
                        self.cancelled = self.state == "cancelled"
                        if self.state == "complete":
                            self.percent = 100.0
                        self.done = True
                        return
            except Exception as exc:
                with self.lock:
                    self.state = "disconnected"
                    self.stats = "Connection lost; server job may still be running. Retrying..."
                    self.messages = [str(exc)]
            self.stop_event.wait(self.interval)

    def cancel(self):
        self.cancel_event.set()

    def detach(self):
        self.stop_event.set()
