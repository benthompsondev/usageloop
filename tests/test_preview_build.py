"""The review build must never act as, or beside, an installed copy."""

import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]

CHECK = """
import json, runpy, sys
from unittest.mock import MagicMock, patch
sys.path[:0] = [{packaging!r}]
import preview
from sentinel.agy_controls import AgyControls
from sentinel.app_state import windows_app_data_root
from sentinel.desktop import MainWindow
from sentinel import i18n, startup
window, controls = MagicMock(), MagicMock(supported=True, active=None)
for mode in ("bootstrap", "rollover"):
    MainWindow._start_operation(window, "codex", mode)
    AgyControls.run(controls, mode)
with patch("preview.QMessageBox.information") as told:
    allowed = MainWindow._confirm_enable(window) or MainWindow._confirm_bootstrap(window)
print(json.dumps({{
    "root": windows_app_data_root().name, "startup": startup._VALUE_NAME,
    "lock": preview.product.PRODUCT.single_instance_name,
    "settings": i18n.QSettings("UsageLoop", "UsageLoop").applicationName(),
    "codex": window.method_calls, "gemini": [str(c) for c in controls.method_calls], "allowed": allowed,
    "claude": preview.ClaudeControls.offered,
}}))
"""


class PreviewBuildTests(unittest.TestCase):
    def test_identity_is_separate_and_codex_and_gemini_starts_are_held(self):
        result = subprocess.run(
            [sys.executable, "-c", CHECK.format(packaging=str(ROOT / "packaging"))],
            capture_output=True, text=True, timeout=60,
            env={**os.environ, "PYTHONPATH": str(ROOT / "src"), "QT_QPA_PLATFORM": "offscreen"})
        self.assertEqual(0, result.returncode, result.stderr)
        facts = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual("UsageLoop Preview", facts["root"])
        self.assertEqual("UsageLoop Preview", facts["startup"])
        self.assertEqual("UsageLoop Preview", facts["settings"])
        from sentinel.product import PRODUCT
        self.assertNotEqual(PRODUCT.single_instance_name, facts["lock"])
        self.assertEqual([], facts["codex"])
        self.assertEqual(["call.render()", "call.render()"], facts["gemini"])
        self.assertFalse(facts["allowed"])
        self.assertTrue(facts["claude"])

    def test_release_build_keeps_claude_starts_switched_off(self):
        from sentinel.claude_controls import ClaudeControls
        self.assertFalse(ClaudeControls.offered)
        for script in ("build-windows.ps1", "build-linux.sh"):
            path = ROOT / "scripts" / script
            if path.exists():
                self.assertNotIn("--preview", path.read_text(encoding="utf-8"))

    def test_release_build_uses_the_normal_entry_point(self):
        release = (ROOT / "scripts" / "build-windows.ps1").read_text(encoding="utf-8")
        self.assertNotIn("--preview", release)


if __name__ == "__main__":
    unittest.main()
