"""The install checks must be able to say why a launch failed."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PWSH = shutil.which("pwsh")


@unittest.skipUnless(os.name == "nt" and PWSH, "needs Windows and PowerShell 7")
class LaunchEvidenceTests(unittest.TestCase):
    def launch(self, command: str, *, already_running: bool = False):
        """Launch a stand-in app and return the check's output and saved evidence."""
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            # A copy with its own name, so other command prompts don't count.
            app = Path(folder) / f"probe{os.getpid()}.exe"
            shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe", app)
            state = Path(folder) / "state"
            state.mkdir()
            (state / "app-state.json").write_text("private settings", encoding="utf-8")
            other = subprocess.Popen([app, "/c", "ping -n 30 127.0.0.1 >nul"]) if already_running else None
            try:
                script = (
                    "$ErrorActionPreference = 'Stop'\n"
                    f". '{ROOT / 'scripts' / 'launch-evidence.ps1'}'\n"
                    f"$app = Start-ObservedApp '{app}' '/c', '{command}'\n"
                    f"Assert-AppStaysOpen $app 'probe' 'It closed.' -Seconds 1 "
                    f"-EvidenceDir '{folder}' -StateDir '{state}' -GuardName 'Local\\probe{os.getpid()}'\n"
                    "Stop-Process -Id $app.Process.Id -Force\n"
                )
                result = subprocess.run(
                    [PWSH, "-NoProfile", "-NonInteractive", "-Command", script],
                    capture_output=True, text=True, encoding="utf-8", timeout=60,
                )
            finally:
                if other is not None:
                    other.kill()
                    other.wait()
            saved = Path(folder) / "launch-failure-probe.json"
            text = saved.read_text(encoding="utf-8") if saved.exists() else None
            return result, text

    def test_an_app_that_stays_open_passes_without_evidence(self) -> None:
        result, evidence = self.launch("ping -n 30 127.0.0.1 >nul")
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIsNone(evidence)

    def test_each_kind_of_early_exit_fails_and_leaves_evidence_without_private_data(self) -> None:
        for command, running, code, reading in (
            ("exit 0", False, "00000000", "The app closed itself"),
            ("exit 0", True, "00000000", "Another copy was running"),
            ("exit 7", False, "00000007", "reported a failure"),
            ("exit -1073741819", False, "C0000005", "Crash"),
        ):
            with self.subTest(command=command, already_running=running):
                result, evidence = self.launch(command, already_running=running)
                self.assertNotEqual(0, result.returncode)
                self.assertIn(f"0x{code}", result.stderr)
                saved = json.loads(evidence)
                self.assertEqual(code, saved["exit_code_hex"])
                self.assertIn(reading, saved["reading"])
                self.assertEqual(int(running), len(saved["already_running"]))
                self.assertEqual(int(running), len(saved["running_after"]))
                self.assertEqual("app-state.json", saved["state_files"][0]["name"])
                self.assertNotIn("private settings", evidence)
                self.assertNotIn(Path(os.environ["USERPROFILE"]).name.lower(), evidence.lower())


if __name__ == "__main__":
    unittest.main()
