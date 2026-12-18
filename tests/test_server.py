import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import subprocess
import sys
import time
import json

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import server_worker as worker
import server_destinations as sd
import hydradrive as ui


class TestServer(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "root"
        self.root.mkdir()
        self.jobs = self.base / "jobs"
        self.p = patch.object(worker, "BASE", self.jobs)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.temp.cleanup()

    def test_paths(self):
        self.assertEqual(worker.folder(str(self.root), str(self.root / "a")), self.root / "a")
        with self.assertRaises(ValueError):
            worker.folder(str(self.root), str(self.root / ".."))
        (self.root / "link").symlink_to(self.base)
        with self.assertRaises(ValueError):
            worker.folder(str(self.root), str(self.root / "link"))

    def test_source(self):
        self.assertEqual(worker.source("MyDrive", ["a b", "O'Neil"]), "MyDrive:a b/O'Neil")
        with self.assertRaises(ValueError):
            worker.source("MyDrive", [".."])
        with self.assertRaises(ValueError):
            worker.source("bad:remote", ["a"])

    def test_mkdir_list(self):
        req = dict(root=str(self.root), path=str(self.root))
        worker.handle(dict(op="mkdir", name="hello ' $(touch evil)", **req))
        self.assertEqual(worker.handle(dict(op="list", **req))["folders"], ["hello ' $(touch evil)"])
        with self.assertRaises(ValueError):
            worker.handle(dict(op="mkdir", name="../bad", **req))
        with self.assertRaises(FileExistsError):
            worker.handle(dict(op="mkdir", name="hello ' $(touch evil)", **req))

    def test_profiles(self):
        server = sd.Server("NAS", "example.org", "user", 22, "", "/data/path", "Drive").validate()
        with patch.object(sd, "PROFILES", self.base / "profiles.json"):
            sd.save_servers([server])
            self.assertEqual(sd.load_servers(), [server])
            self.assertEqual((self.base / "profiles.json").stat().st_mode & 0o777, 0o600)
        self.assertIn("StrictHostKeyChecking=yes", server.ssh())
        self.assertIn("BatchMode=yes", server.ssh())
        with self.assertRaises(ValueError):
            sd.Server("NAS", "-bad", "user", 22, "", "/data", "Drive").validate()

    def test_ssh_protocol_quoting(self):
        server = sd.Server("NAS", "example.org", "user", 22, "", str(self.root), "Drive")
        original = subprocess.run
        def dispatch(args, **kw):
            if args[0] == "ssh":
                return original(["sh", "-c", args[-1]], **kw)
            return original(args, **kw)
        with patch.object(sd.subprocess, "run", side_effect=dispatch):
            server.call("mkdir", path=str(self.root), name="x'; touch INJECTED; #")
            info = server.call("list", path=str(self.root))
        self.assertIn("x'; touch INJECTED; #", info["folders"])
        self.assertFalse(Path("INJECTED").exists())

    def test_launch_and_cancel_protocol(self):
        req = dict(op="start", remote="Drive", parts=["folder"],
                   root=str(self.root), path=str(self.root), worker=sd.WORKER)
        with patch.object(worker.subprocess, "run") as run:
            run.return_value.returncode = 0
            jid = worker.handle(req)
            args = run.call_args.args[0]
            self.assertEqual(args[:4], ["tmux", "new-session", "-d", "-s"])
            self.assertIn(jid, args[-1])
            job = worker.get_job(jid)
            self.assertEqual(job["state"], "queued")
            self.assertTrue(worker.handle(dict(op="cancel", id=jid)))
            self.assertTrue((worker.jobdir(jid) / "cancel").exists())
            run.return_value.returncode = 1
            self.assertEqual(worker.get_job(jid)["state"], "interrupted")

    def test_transfer_real_rclone(self):
        if not __import__("shutil").which("rclone"):
            self.skipTest("rclone unavailable")
        source = self.base / "source"
        source.mkdir()
        (source / "file.txt").write_text("contents")
        dest = self.root / "copy"
        dest.mkdir()
        (dest / "keep.txt").write_text("keep")
        jid = "a"*32
        d = self.jobs / jid
        d.mkdir(parents=True)
        worker.atomic(d / "job.json", dict(id=jid, source=str(source), dest=str(dest),
                        root=str(self.root), state="queued", created=time.time()))
        worker.worker(jid)
        result = json.loads((d / "job.json").read_text())
        self.assertEqual(result["state"], "complete", result)
        self.assertEqual((dest / "file.txt").read_text(), "contents")
        self.assertEqual((dest / "keep.txt").read_text(), "keep")
        self.assertEqual(worker.get_job(jid)["state"], "complete")

    def test_cancel_queued(self):
        jid = "b"*32
        d = self.jobs / jid
        d.mkdir(parents=True)
        worker.atomic(d / "job.json", dict(id=jid, source="Drive:test",
                        dest=str(self.root / "copy"), root=str(self.root), state="queued"))
        (d / "cancel").touch()
        worker.worker(jid)
        self.assertEqual(json.loads((d / "job.json").read_text())["state"], "cancelled")

    def test_local_copy_paths(self):
        loc, dest = ui.copy_paths(["parent"], ("folder", True, 0), self.root)
        self.assertEqual(loc, ["parent", "folder"])
        self.assertEqual(dest, self.root / "folder")
        loc, dest = ui.copy_paths(["parent"], ("..", True, 0), self.root)
        self.assertEqual(dest, self.root / "parent")
        with self.assertRaises(ValueError):
            ui.copy_paths([], None, self.root)


if __name__ == "__main__":
    unittest.main()
