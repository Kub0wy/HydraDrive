"""PTY smoke test; SSH transport simulated, actual curses UI exercised."""
from pathlib import Path
import json
import os
import sys
import tempfile
import unittest

try:
    import pexpect
except ImportError:
    pexpect = None

APP = Path(__file__).resolve().parents[1] / "hydradrive.py"
FAKE_SSH = '''import json, os, shlex, sys
from pathlib import Path
req = json.loads(shlex.split(sys.argv[-1])[-1])
root = Path(req["root"])
op = req["op"]
job = {"id":"a"*32,"source":"Drive:Project","dest":str(root/"Project"),"state":"complete","code":0}
if op == "drive": data = [{"Name":"Project","IsDir":True,"Size":-1}]
elif op == "size": data = {"bytes":100,"count":1}
elif op == "list": data = {"entries":[{"name":p.name,"is_dir":p.is_dir(),"size":0 if p.is_dir() else p.stat().st_size} for p in Path(req["path"]).iterdir()],"free":10000000}
elif op == "test": data = {"root":str(root),"free":10000000}
elif op == "mkdir":
    (Path(req["path"])/req["name"]).mkdir()
    data=True
elif op == "start":
    (root/"Project").mkdir(exist_ok=True)
    (root/"Project"/"sound.wav").write_text("sound")
    data=job["id"]
elif op == "jobs": data=[job]
elif op == "job":
    counter=root.parent/"counter"
    n=int(counter.read_text()) if counter.exists() else 0
    counter.write_text(str(n+1))
    data=dict(job, state="running", progress="25 MiB / 100 MiB, 25%, ETA 2m") if n==0 else job
else: data=True
print(json.dumps({"ok":True,"data":data}))
'''


@unittest.skipIf(pexpect is None, "optional pexpect not installed")
class TestTerminal(unittest.TestCase):
    def test_remote_copy_and_browser(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            root = home/"GOOGLE_DRIVE"
            root.mkdir()
            config = home/".config/hydradrive"
            config.mkdir(parents=True)
            (config/"servers.json").write_text(json.dumps([{"name":"Test NAS","host":"test.local","user":"user","port":22,"identity":"","root":str(root),"remote":"Drive"}]))
            binpath=home/"bin"
            binpath.mkdir()
            (binpath/"ssh").write_text("#!"+sys.executable+"\n"+FAKE_SSH)
            (binpath/"rclone").write_text("#!/bin/sh\nexit 0\n")
            for p in binpath.iterdir(): p.chmod(0o700)
            env=dict(os.environ, HOME=temp, TERM="xterm-256color", PATH=str(binpath)+":"+os.environ["PATH"])
            def launch():
                return pexpect.spawn(sys.executable,[str(APP)],env=env,encoding="utf-8",dimensions=(32,120),timeout=10)
            child=launch()
            try:
                child.expect("SERVER: Test NAS")
                child.send("c")
                child.expect("Start remote transfer")
                child.sendline("y")
                child.expect("25.0%")
                child.expect("TRANSFER COMPLETE")
                child.send("\r")
                child.expect("Ready for the next operation")
                child.send("\t")
                child.send("\r")
                child.expect("sound.wav")
                child.send("n")
                child.expect("New folder name")
                child.sendline("Audio")
                child.expect("Folder created")
                child.send("j")
                child.expect("HYDRA DRIVE / JOBS")
                child.expect("Choice:")
                child.sendline("1")
                child.expect("TRANSFER COMPLETE")
                child.send("\r")
                child.expect("Ready for the next operation")
                child.send("q")
                child.expect(pexpect.EOF)
            finally:
                child.close(force=True)
            self.assertTrue((root/"Project"/"Audio").is_dir())
            prefs=json.loads((config/"preferences.json").read_text())
            self.assertEqual(prefs["active_server"],"Test NAS")
            self.assertEqual(prefs["server_paths"]["Test NAS"],str(root/"Project"))
            child=launch()
            try:
                child.expect("sound.wav")
                child.send("q")
                child.expect(pexpect.EOF)
            finally:
                child.close(force=True)


if __name__=="__main__":
    unittest.main()
