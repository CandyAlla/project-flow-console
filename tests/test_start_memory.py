from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest


TOOL_DIR = Path(__file__).resolve().parents[1]


class StartMemoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="start-memory-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        binaries = self.root / "bin"
        binaries.mkdir()
        stub = f"#!{sys.executable}\n" + r'''
import json, os, signal, sys, time
from pathlib import Path
root = Path(__file__).resolve().parent.parent
name = Path(sys.argv[0]).name
with (root / "calls").open("a") as stream:
    stream.write(json.dumps([name, *sys.argv[1:]]) + "\n")
if name == "curl":
    url = sys.argv[-1]
    if url.endswith(":4328/health"):
        sys.exit(0 if (root / "memory-healthy").exists() else 1)
    mode = os.environ.get("FIXTURE_CONTROLLER", "none")
    sys.exit(0 if (mode == "hub" and url.endswith("/api/hub/projects")) or
                 (mode == "legacy" and url.endswith("/api/health")) else 1)
elif name == "python3" and sys.argv[1].endswith("memory_hub.py"):
    (root / "memory-pid").write_text(str(os.getpid()))
    (root / "memory-healthy").touch()
    def stop(*args):
        (root / "memory-stopped").touch()
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)
    while True:
        time.sleep(.02)
elif name == "sleep":
    time.sleep(.02)
'''
        for name in ("python3", "curl", "open", "sleep"):
            binary = binaries / name
            binary.write_text(stub)
            binary.chmod(0o755)
        script = (TOOL_DIR / "start.command").read_text()
        for original, name in (("/usr/bin/python3", "python3"), ("/usr/bin/curl", "curl"),
                               ("/usr/bin/open", "open"), ("/bin/sleep", "sleep")):
            script = script.replace(original, str(binaries / name))
        self.script = self.root / "start.command"
        self.script.write_text(script)
        self.addCleanup(self.stop_memory)

    def stop_memory(self):
        pid_path = self.root / "memory-pid"
        if not pid_path.exists() or (self.root / "memory-stopped").exists():
            return
        try:
            os.kill(int(pid_path.read_text()), signal.SIGTERM)
        except ProcessLookupError:
            return
        for _ in range(50):
            if (self.root / "memory-stopped").exists():
                return
            time.sleep(.02)

    def run_launcher(self, mode="hub", autostart="1"):
        environment = {key: value for key, value in os.environ.items()
                       if not key.startswith(("PROJECT_FLOW_", "DEVCONDUCTOR_MEMORY_"))}
        environment.update(FIXTURE_CONTROLLER=mode, DEVCONDUCTOR_MEMORY_AUTOSTART=autostart)
        result = subprocess.run(["/bin/zsh", str(self.script)], env=environment,
                                capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, 0, result.stderr)
        return [json.loads(line) for line in (self.root / "calls").read_text().splitlines()]

    def test_existing_hub_recovers_memory_that_survives_launcher_exit(self):
        calls = self.run_launcher()
        self.assertTrue((self.root / "memory-pid").exists())
        self.assertFalse((self.root / "memory-stopped").exists())
        os.kill(int((self.root / "memory-pid").read_text()), 0)
        self.assertFalse(any(row[0] == "python3" and row[1].endswith("/hub.py") for row in calls))
        self.assertEqual(sum(row[0] == "open" for row in calls), 1)

    def test_existing_legacy_controller_also_recovers_memory(self):
        calls = self.run_launcher(mode="legacy")
        self.assertTrue((self.root / "memory-pid").exists())
        self.assertFalse((self.root / "memory-stopped").exists())
        self.assertFalse(any(row[0] == "python3" and row[1].endswith("/hub.py") for row in calls))

    def test_existing_memory_is_reused(self):
        (self.root / "memory-healthy").touch()
        calls = self.run_launcher()
        self.assertFalse((self.root / "memory-pid").exists())
        self.assertFalse(any(row[0] == "python3" for row in calls))

    def test_disabled_autostart_does_not_start_memory(self):
        calls = self.run_launcher(autostart="0")
        self.assertFalse((self.root / "memory-pid").exists())
        self.assertFalse(any(row[0] == "python3" for row in calls))

    def test_new_controller_owns_and_cleans_up_its_memory_child(self):
        calls = self.run_launcher(mode="none")
        self.assertTrue((self.root / "memory-pid").exists())
        self.assertTrue((self.root / "memory-stopped").exists())
        self.assertTrue(any(row[0] == "python3" and row[1].endswith("/hub.py") for row in calls))


if __name__ == "__main__":
    unittest.main()
