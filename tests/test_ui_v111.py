"""Regression tests for the 1.1.1 user-facing fixes."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import unittest
import sys
import time
import json

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hydradrive as ui
import server_worker as worker
from server_destinations import Server, RemoteTransfer, progress_percent


class TestUI111(unittest.TestCase):
    def test_prefs_are_preserved(self):
        with TemporaryDirectory() as temp, patch.object(ui, "STATE", Path(temp) / "prefs.json"):
            server = Server("NAS", "host", "user", 22, "", "/data", "Drive")
            ui.save_prefs("/Volumes", active_server="NAS", server_paths={"NAS": "/data/project"})
            ui.save_prefs("/new_local")
            prefs = ui.read_prefs()
            self.assertEqual(prefs["local_path"], "/new_local")
            self.assertEqual(ui.startup_server([server], prefs), server)
            self.assertEqual(ui.saved_server_path(server, prefs), Path("/data/project"))
            self.assertEqual(ui.saved_server_path(server, {"server_paths": {"NAS": "/outside"}}), Path("/data"))
            self.assertEqual(ui.saved_server_path(server, {"server_paths": {"NAS": "/data/../outside"}}), Path("/data"))
            ui.save_prefs("/new_local", active_server=None)
            self.assertIsNone(ui.startup_server([server], ui.read_prefs()))
            self.assertEqual(ui.startup_server([server], {}), server)

    def test_files_and_folders(self):
        with TemporaryDirectory() as temp:
            path = Path(temp)
            (path / "project").mkdir()
            (path / "sound.wav").write_bytes(b"12345")
            (path / ".hidden").touch()
            (path / "link").symlink_to("/tmp")
            entries = worker.handle(dict(op="list", root=temp, path=temp))["entries"]
            self.assertEqual({e["name"]: (e["is_dir"], e["size"]) for e in entries},
                             {"project": (True, 0), "sound.wav": (False, 5)})
            worker.handle(dict(op="mkdir", root=temp, path=str(path/"project"), name="Audio"))
            self.assertTrue((path/"project"/"Audio").is_dir())

    def test_progress(self):
        self.assertEqual(progress_percent("12 MiB / 48 MiB, 25%, 1 MiB/s, ETA 36s"), 25)
        self.assertEqual(progress_percent("99.7%"), 99.7)
        self.assertIsNone(progress_percent("Queued"))

    def test_old_job_log(self):
        with TemporaryDirectory() as temp, patch.object(worker, "BASE", Path(temp)):
            jid = "c"*32
            d = worker.jobdir(jid)
            d.mkdir()
            (d/"job.json").write_text(json.dumps({"state": "running", "id": jid}))
            (d/"transfer.log").write_text(json.dumps({"msg": "12 MiB / 48 MiB, 25%, 1 MiB/s, ETA 36s"})+"\n")
            with patch.object(worker.subprocess, "run") as run:
                run.return_value.returncode = 0
                self.assertIn("25%", worker.handle({"op":"job","id":jid})["progress"])

    def test_monitor_disconnect_progress_complete(self):
        class Fake:
            def __init__(self):
                self.calls = 0
            def call(self, op, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    raise RuntimeError("VPN unavailable")
                if self.calls == 2:
                    return {"state":"running", "progress":"25 MiB / 100 MiB, 25%, ETA 2m"}
                return {"state":"complete", "code":0}
        t = RemoteTransfer(Fake(), "a"*32, interval=.01)
        t.thread.join(1)
        self.assertTrue(t.done)
        self.assertEqual(t.code, 0)
        self.assertEqual(t.percent, 100)

    def test_detach_leaves_job_running(self):
        class Fake:
            def __init__(self): self.ops = []
            def call(self, op, **kwargs):
                self.ops.append(op)
                return {"state":"running","progress":"20%, ETA 1m"}
        fake = Fake()
        t = RemoteTransfer(fake,"a"*32,interval=.01)
        for _ in range(100):
            if t.percent == 20:
                break
            time.sleep(.005)
        self.assertEqual(t.percent,20)
        t.detach()
        t.thread.join(1)
        self.assertFalse(t.thread.is_alive())
        self.assertFalse(t.done)
        self.assertNotIn("cancel",fake.ops)


if __name__ == "__main__":
    unittest.main()
