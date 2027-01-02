"""The preview's simulation mode: a full Claude schedule that never runs a program."""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
CHECK = r"""
import json, subprocess, sys
sys.path[:0] = [{packaging!r}]
import simulation
simulation.install()
class Refuse(subprocess.Popen):
    def __init__(self, *args, **kwargs):
        raise AssertionError("the simulation tried to run a program")
subprocess.Popen = Refuse
from PySide6.QtCore import QEventLoop, QTimer
from sentinel.agy_schedule import AgySchedule
app, window, panel, service, folder = simulation.build()
controls = window.claude_controls
def wait(real_seconds):
    loop = QEventLoop(); QTimer.singleShot(int(real_seconds * 1000), loop.quit); loop.exec()
simulation.CLOCK.set_speed(600)
controls._save(AgySchedule(True, "continuous", account_tag=simulation.ACCOUNT))
service.message("You", 8.0)
wait(70)
starts = [text for _at, text in service.events if text.startswith("UsageLoop started")]
other = [text for _at, text in service.events if text.startswith("UsageLoop used")]
history = [e.get("state") for e in map(json.loads, open(controls.history.path, encoding="utf-8")) if e.get("state")]
service.switch_on = False
wait(40)
stopped = [text for _at, text in service.events if text.startswith("UsageLoop started")][len(starts):]
print(json.dumps({{"windows": len(service.windows), "starts": len(starts), "joined": len(other),
                  "verified": history.count("verified"), "title": window.windowTitle(),
                  "after_switch": len(stopped), "status": controls.status, "folder": folder.name}}))
"""


@unittest.skipUnless(os.name == "nt", "Windows desktop scheduler")
class SimulationTests(unittest.TestCase):
    def test_a_continuous_schedule_rolls_until_the_project_switch_stops_it(self):
        result = subprocess.run(
            [sys.executable, "-c", CHECK.format(packaging=str(ROOT / "packaging"))], capture_output=True,
            text=True, timeout=240,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "QT_QPA_PLATFORM": "offscreen"})
        self.assertEqual(0, result.returncode, result.stderr[-3000:])
        facts = json.loads(result.stdout.strip().splitlines()[-1])
        # 70 real seconds at 600 times is about 11.7 hours: the window someone opened,
        # then two that the schedule started on its own, each one start only.
        self.assertGreaterEqual(facts["windows"], 3, facts)
        self.assertEqual(facts["windows"] - 1, facts["starts"], facts)
        self.assertEqual(0, facts["joined"], facts)
        self.assertEqual(facts["starts"], facts["verified"], facts)
        self.assertIn("simulation", facts["title"])
        # Then the project switch goes off, and about seven more hours pass with no start.
        self.assertEqual(0, facts["after_switch"], facts)
        self.assertEqual("starts_stopped", facts["status"], facts)


if __name__ == "__main__":
    unittest.main()
