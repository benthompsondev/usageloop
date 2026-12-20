"""Google updates the CLI often. A new build must keep working or say why it can't."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from sentinel.agy import agy_executables, parse_version
from sentinel.agy_trigger import (AGY_MODEL, PROTECTIONS, AgyBlocked, AgyHeadlessRunner,
                                  parse_stream_events, select_model)
from sentinel.windows_signature import signed_by


EMAIL = b"first@example.invalid"
STATUS = b"Signed in as " + EMAIL + b" (Google OAuth)."


class Build:
    """Behaves like the installed CLI as observed on 1.5.31 and 1.5.32."""

    def __init__(self, version=b"1.5.32\n"):
        self.version = version
        self.settings = set(PROTECTIONS)
        self.validates = True
        self.notice = b""
        self.flags = {"--settings", "--sandbox", "--disable-slash-commands", "--model",
                      "--print-timeout", "--output-format", "-p"}
        self.status = STATUS
        self.models = AGY_MODEL + "\tGemini 4 Hydrogen (Medium)\n"
        self.usage = {}
        self.calls = []
        self.prompts = 0

    def launch(self, command, *, timeout, before_launch=None, cancelled=None):
        args = command[1:]
        self.calls.append(args)
        answer = lambda code, out=b"", err=b"": subprocess.CompletedProcess(command, code, out, err)
        if args == ["--version"]:
            return answer(0, self.version)
        unknown = {a for a in args if a.startswith("--") and a not in self.flags | {"--status", "--json"}}
        if unknown:
            return answer(2, err=b"flags provided but not defined: " + unknown.pop().encode())
        if "--settings" in args and self.validates:
            for name, value in json.loads(args[args.index("--settings") + 1]).items():
                if name not in self.settings:
                    return answer(1, err=f'Error: --settings: unknown setting "{name}"'.encode())
                deny = isinstance(value, dict) and isinstance(value.get("deny"), list)
                if value == "usageloop-check" or (isinstance(value, dict) and not deny):
                    return answer(1, err=f'Error: --settings: invalid value for setting "{name}"'.encode())
        if "-p" in args:
            before_launch()
            self.prompts += 1
            return answer(0)
        if "login" in args:
            return answer(0, self.status)
        if "plugin" in args:
            return answer(0, b"[]")
        if "mcp" in args:
            return answer(0, b"No MCP servers configured.\n", self.notice)
        if "models" in args:
            return answer(0, self.models.encode())
        return answer(0, json.dumps(self.usage).encode())


@unittest.skipUnless(os.name == "nt", "Windows scheduler")
class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.executable = self.root / "agy/bin/agy.exe"
        self.executable.parent.mkdir(parents=True)
        self.executable.write_bytes(b"build one")
        self.build = Build()
        self.enterContext(patch.dict(os.environ, {"LOCALAPPDATA": str(self.root), "PATH": ""}))
        self.signed = self.enterContext(patch("sentinel.agy_trigger.signed_by", return_value=True))

    def cli(self, **kwargs):
        runner = AgyHeadlessRunner(self.root / "AntigravityProfile", **kwargs)
        runner._launch = self.build.launch
        return runner

    def blocked(self, action):
        with self.assertRaises(AgyBlocked) as caught:
            action()
        self.assertEqual(0, self.build.prompts)
        return caught.exception

    def test_ordinary_google_updates_need_no_usageloop_release(self):
        for version in (b"1.5.31", b"1.5.32\n", b"1.5.99", b"1.6.0-beta.2", b"2.0.0 (build 41)", b"agy version 3.1.0"):
            with self.subTest(version=version):
                self.build.version = version
                self.executable.write_bytes(b"a different build " + version)
                cli = self.cli()
                cli.preflight()
                self.assertEqual(AGY_MODEL, cli.model)
                self.assertIn(cli.version, version.decode())
        self.assertEqual(0, self.build.prompts)

    def test_unsigned_or_replaced_publisher_is_never_run(self):
        self.signed.return_value = False
        self.assertEqual("runtime_untrusted", str(self.blocked(self.cli().preflight)))
        self.assertEqual([], self.build.calls)
        self.signed.assert_called_with(self.executable, "Google LLC")

    def test_missing_old_and_unreadable_builds_say_which(self):
        self.build.version = b"1.5.30"
        old = self.blocked(self.cli().preflight)
        self.assertEqual(("runtime_outdated", "1.5.30"), (str(old), old.version))
        self.build.version = b"pretend 1.6.0"
        self.assertEqual("runtime_unreadable", str(self.blocked(self.cli().preflight)))
        self.executable.unlink()
        self.assertEqual("runtime_missing", str(self.blocked(self.cli().preflight)))

    def test_another_installed_copy_is_used_when_the_first_is_not_google(self):
        other = self.root / "tools/agy.exe"
        other.parent.mkdir()
        other.write_bytes(b"signed copy")
        self.signed.side_effect = lambda path, _publisher: path == other
        with patch.dict(os.environ, {"PATH": str(other.parent) + os.pathsep + str(other.parent)}):
            self.assertEqual([self.executable, other], list(agy_executables()))
            cli = self.cli()
            cli.preflight()
        self.assertEqual(other, cli.runtime.executable)

    def test_update_during_an_operation_stops_before_the_prompt(self):
        cli = self.cli()
        cli.preflight()
        self.executable.write_bytes(b"the updater replaced this file")
        started = Mock()
        changed = self.blocked(lambda: cli.run(on_request_starting=started))
        self.assertEqual(("runtime_changed", "1.5.32"), (str(changed), changed.version))
        started.assert_not_called()

    def test_each_protection_must_still_be_recognized(self):
        self.cli().check_protections()
        for name in PROTECTIONS:
            with self.subTest(renamed=name):
                self.build.settings = set(PROTECTIONS) - {name}
                problem = self.blocked(self.cli().check_protections)
                self.assertEqual(("protection_unconfirmed", "1.5.32"), (str(problem), problem.version))
        self.build.settings = set(PROTECTIONS)
        self.build.validates = False
        self.assertEqual("useG1Credits", self.blocked(self.cli().check_protections).detail)
        self.build.validates = True
        self.build.notice = b"warning: useG1Credits is deprecated and has no effect"
        self.assertEqual("useG1Credits", self.blocked(self.cli().check_protections).detail)
        self.build.notice = b""
        for flag in ("--sandbox", "--model", "--output-format", "--print-timeout"):
            self.build.flags.remove(flag)
            self.assertEqual("protection_unconfirmed", str(self.blocked(self.cli().check_protections)))
            self.build.flags.add(flag)

    def test_protections_are_checked_before_every_start(self):
        self.build.settings.remove("useG1Credits")
        self.assertEqual("protection_unconfirmed", str(self.blocked(self.cli().preflight)))
        self.assertFalse(any("login" in call for call in self.build.calls))

    def test_saved_schedules_keep_their_account_across_wording_changes(self):
        tag = hashlib.sha256(b"UsageLoop Gemini schedule\0" + STATUS).hexdigest()
        for wording in (STATUS, b"Signed in: first@example.invalid, via Google OAuth\n"):
            self.build.status = wording
            cli = self.cli(account_tag=tag)
            cli.check_account()
            self.assertEqual(tag, cli.account_tag)
        self.build.status = STATUS.replace(b"first", b"second")
        self.assertEqual("account_changed", str(self.blocked(self.cli(account_tag=tag).check_account)))
        for status in (b"Signed in with an API key.", EMAIL + b" (Google Cloud project)",
                       STATUS + b" Previously second@example.invalid"):
            self.build.status = status
            self.assertEqual("sign_in_unconfirmed", str(self.blocked(self.cli().check_account)))

    def test_usage_accepts_added_periods_and_names_an_unknown_format(self):
        five = {"id": "gemini-5h", "window": "5h", "remaining_fraction": 1}
        week = {"id": "gemini-weekly", "window": "weekly", "remaining_fraction": 0.9}
        def report(*buckets, name="Gemini Models", turns=0):
            self.build.usage = {"status": "SUCCESS", "num_turns": turns, "command": {"data": {
                "groups": [{"name": name, "buckets": buckets}]}}}
            return self.cli().read_usage
        self.assertEqual(["5h", "weekly"], [b.window for b in report(five, week)()])
        self.assertEqual(2, len(report(five, week, {"window": "monthly", "remaining_fraction": 1}, name="Gemini models")()))
        self.assertEqual("weekly_only", str(self.blocked(report(week))))
        for read in (report(), report(five), report(five, five, week), report(five, week, name="Gemini"),
                     report(five, week, turns=1), report(five, dict(week, remaining_fraction="90"))):
            problem = self.blocked(read)
            self.assertEqual(("usage_unrecognized", "1.5.32"), (str(problem), problem.version))

    def test_a_plan_section_beside_the_limits_changes_nothing(self):
        # 1.6.1 added a plan to the usage screen.
        self.build.version = b"1.6.1\n"
        buckets = [{"window": "5h", "remaining_fraction": 1}, {"window": "weekly", "remaining_fraction": 0.9}]
        data = {"groups": [{"name": "Gemini Models", "buckets": buckets}], "plan": {"name": "Sample plan"}}
        self.build.usage = {"status": "SUCCESS", "num_turns": 0, "plan": "Sample", "command": {"data": data}}
        cli = self.cli()
        self.assertEqual([("5h", 100), ("weekly", 90)], [(b.window, round(b.remaining)) for b in cli.read_usage()])
        self.assertEqual("1.6.1", cli.version)

    def test_profile_names_what_has_to_be_removed(self):
        config = self.root / "AntigravityProfile/.gemini/config"
        config.mkdir(parents=True)
        mcp = config / "mcp_config.json"
        for harmless in ("", "{}", '{"mcpServers": {}}'):
            mcp.write_text(harmless)
            self.cli()._check_files()
        for unsafe in ('{"mcpServers": {"files": {"command": "x"}}}', "not json"):
            mcp.write_text(unsafe)
            problem = self.blocked(self.cli()._check_files)
            self.assertEqual(("profile_unsafe", str(Path(".gemini/config/mcp_config.json"))),
                             (str(problem), problem.detail))

    def test_old_logs_and_conversations_are_tidied_and_nothing_else(self):
        root = self.root / "AntigravityProfile/.gemini/antigravity-cli"
        for folder in ("conversations", "log", "cache"):
            (root / folder).mkdir(parents=True)
        old, recent = 1_000_000.0, 1_000_000.0 + 6 * 86400
        name = "01234567-89ab-cdef-0123-456789abcdef"
        files = {  # path: (age, kept)
            f"conversations/{name}.db": (old, False), f"conversations/{name}.db-wal": (old, False),
            f"conversations/{name.replace('0', '1')}.db": (recent, True),
            "conversations/important.db": (old, True), "conversations/notes.txt": (old, True),
            "log/cli-20260101_010101.log": (old, False), "log/cli-20260109_010101.log": (recent, True),
            "log/other.log": (old, True), "oauth_creds.json": (old, True), "cache/state.json": (old, True),
            "conversation_summaries.db": (old, True),
        }
        for path, (modified, _kept) in files.items():
            (root / path).write_bytes(b"x")
            os.utime(root / path, (modified, modified))
        outside = self.root / "outside.db"
        outside.write_bytes(b"keep")
        self.cli()._tidy(old + 8 * 86400)
        self.assertEqual({path: kept for path, (_modified, kept) in files.items()},
                         {path: (root / path).exists() for path in files})
        self.assertTrue(outside.exists())

    def test_tidying_never_follows_a_link_or_stops_a_start(self):
        import _winapi
        root = self.root / "AntigravityProfile/.gemini/antigravity-cli"
        root.mkdir(parents=True)
        self.cli()._tidy(time.time())  # nothing there yet
        outside = self.root / "other-conversations"
        outside.mkdir()
        mine = outside / "01234567-89ab-cdef-0123-456789abcdef.db"
        mine.write_bytes(b"someone else's")
        os.utime(mine, (1, 1))
        _winapi.CreateJunction(str(outside), str(root / "conversations"))
        self.addCleanup(os.rmdir, root / "conversations")
        self.cli()._tidy(time.time())
        self.assertTrue(mine.exists())

    def test_redirected_appdata_works_but_links_inside_the_profile_do_not(self):
        import _winapi
        real, moved = self.root / "other-drive", self.root / "AppData"
        (real / "AntigravityProfile").mkdir(parents=True)
        _winapi.CreateJunction(str(real), str(moved))
        self.addCleanup(os.rmdir, moved)
        cli = AgyHeadlessRunner(moved / "AntigravityProfile")
        cli._check_files()
        self.assertEqual(real / "AntigravityProfile", cli.profile)
        outside = self.root / "outside"
        outside.mkdir()
        link = real / "AntigravityProfile/.gemini"
        _winapi.CreateJunction(str(outside), str(link))
        self.addCleanup(os.rmdir, link)
        self.assertEqual(("profile_unsafe", ".gemini"),
                         (lambda e: (str(e), e.detail))(self.blocked(cli._check_files)))

    def test_sign_in_can_be_cancelled_or_time_out_without_leaving_a_process(self):
        cli = AgyHeadlessRunner(self.root / "AntigravityProfile")
        wait = [sys.executable, "-I", "-c", "import time; time.sleep(60)"]
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        began = time.monotonic()
        with self.assertRaisesRegex(AgyBlocked, "cancelled"):
            cli._launch(wait, timeout=60, cancelled=stop.is_set)
        with self.assertRaises(subprocess.TimeoutExpired):
            cli._launch(wait, timeout=0.3)
        self.assertLess(time.monotonic() - began, 20)

        def launch(command, **options):
            if command[-1] == "--version":
                return self.build.launch(command, timeout=1)
            if command[-1] == "--status":
                return subprocess.CompletedProcess(command, 1, b"", b"")
            raise subprocess.TimeoutExpired(command, options["timeout"])
        waiting = Mock()
        cli._launch = launch
        with self.assertRaisesRegex(AgyBlocked, "sign_in_timeout"):
            cli.login(waiting=waiting)
        waiting.assert_called_once_with()

    def test_schedule_resumes_once_the_installed_cli_changes(self):
        from PySide6.QtWidgets import QApplication, QWidget
        from sentinel.agy_controls import AgyControls
        from sentinel.agy_runtime import Outcome
        from sentinel.agy_schedule import AgySchedule
        from sentinel.app_controller import ApplicationController
        from sentinel.app_state import AppSettings, AppStateStore
        from sentinel.schedule import CONTINUOUS
        QApplication.instance() or QApplication([])
        window = QWidget()
        self.addCleanup(window.close)
        window.controller = ApplicationController([], AppStateStore(self.root / "state.json"))
        window.controller.start()
        window.controller.settings = AppSettings(
            antigravity_enabled=True, agy_schedule=AgySchedule(True, CONTINUOUS, account_tag="a" * 64))
        window.antigravity = Mock()
        panel = AgyControls(window)
        from sentinel.agy_controls import _installed_cli

        def check(*_args):
            panel.checked_cli = _installed_cli()

        with patch.object(panel, "run", side_effect=check) as run:
            panel.evaluate()
            for problem in ("runtime_outdated", "runtime_missing", "protection_unconfirmed"):
                run.reset_mock()
                panel._finished(threading.Event(), Outcome(problem, version="1.5.30", detail="useG1Credits"))
                self.assertEqual(problem.startswith("runtime"), panel.needs_cli)
                panel.evaluate()
                run.assert_not_called()
                self.executable.write_bytes(b"updated by Google for " + problem.encode())
                panel.evaluate()
                panel.evaluate()
                run.assert_called_once()
                self.assertEqual("sync", run.call_args.args[0])
            # An uncertain send stays guarded whatever happens to the CLI file.
            run.reset_mock()
            panel._finished(threading.Event(), Outcome("needs_review", sent=True))
            self.executable.write_bytes(b"updated again by Google")
            panel.evaluate()
            run.assert_not_called()

    def test_every_block_reason_has_its_own_message_in_every_language(self):
        from sentinel import i18n
        from sentinel.agy_controls import _message
        from test_languages import LANGUAGE_CODES
        reasons = ("runtime_missing", "runtime_outdated", "runtime_untrusted", "runtime_unreadable",
                   "runtime_changed", "protection_unconfirmed", "usage_unrecognized", "model_unavailable",
                   "sign_in_unconfirmed", "sign_in_timeout", "profile_unsafe", "workspace_unsafe")
        for language in LANGUAGE_CODES:
            with self.subTest(language=language), patch.object(i18n, "_language", language):
                texts = [_message(reason, "9.8.7", "useG1Credits") for reason in reasons]
                self.assertEqual(len(reasons), len(set(texts) - {_message("something_else")}))
                for reason, text in zip(reasons, texts):
                    self.assertNotIn("{", text)
                    self.assertNotIn("1.5.32", text)
                    if reason in {"runtime_outdated", "protection_unconfirmed", "usage_unrecognized",
                                  "sign_in_unconfirmed"}:
                        self.assertIn("9.8.7", text)


class ModelAndStreamTests(unittest.TestCase):
    def test_only_the_everyday_tier_can_replace_the_tested_model(self):
        listing = lambda *names: "\n".join(f"{name}\tLabel" for name in names)
        self.assertEqual(AGY_MODEL, select_model(listing("gemini-9-hydrogen-low", AGY_MODEL)))
        self.assertEqual("gemini-4.5-hydrogen-low", select_model(listing(
            "gemini-4-hydrogen-low", "gemini-4.5-hydrogen-medium", "gemini-4.5-hydrogen-low",
            "gemini-5-neon-low", "gemini-5-hydrogen-xhigh", "gemini-pro-orchestrator")))
        for names in ((), ("gemini-5-neon-low", "gemini-5-carbon-medium"), ("claude-sonnet-5-5-low",),
                      ("not-gemini-5-hydrogen-low",)):
            self.assertIsNone(select_model(listing(*names)))

    def test_stream_checks_the_selected_model_and_refuses_subagents(self):
        def stream(step=None, model="gemini-5-hydrogen-low"):
            values = [("init", {"model": model}), ("step_update", {"step_type": "agent_response", **(step or {})}),
                      ("result", {"status": "SUCCESS", "num_turns": 1, "usage": {"input_tokens": 1}})]
            return b"\n".join(json.dumps({"event": kind, kind: body}).encode() for kind, body in values)
        check = lambda raw: parse_stream_events(raw, 0, "gemini-5-hydrogen-low")
        self.assertEqual("headless_success", check(stream()))
        self.assertEqual("headless_model_mismatch", check(stream(model=AGY_MODEL)))
        for key in ("tool_info", "tool_name", "subagent_info"):
            self.assertEqual("headless_unexpected_step", check(stream({key: {}})))

    def test_version_text(self):
        self.assertEqual((1, 5, 32), parse_version(b"1.5.32\r\n"))
        self.assertEqual((1, 10, 0), parse_version(b"agy 1.10.0+7"))
        for text in (b"", b"1.5", b"1.5.32.1", b"error 1.5.32", b"x1.5.32"):
            self.assertIsNone(parse_version(text))


@unittest.skipUnless(os.name == "nt", "Windows signatures")
class SignatureTests(unittest.TestCase):
    CHROME = Path(os.environ.get("PROGRAMFILES", "C:/")) / "Google/Chrome/Application/chrome.exe"

    def test_publisher_is_read_from_a_trusted_signature(self):
        self.assertFalse(signed_by(Path(sys.executable), "Google LLC"))
        self.assertFalse(signed_by(Path(sys.executable).with_name("missing.exe"), "Google LLC"))
        if not self.CHROME.is_file():
            self.skipTest("No Google-signed file here")
        self.assertTrue(signed_by(self.CHROME, "Google LLC"))
        self.assertFalse(signed_by(self.CHROME, "Example LLC"))

    def test_one_changed_byte_is_refused(self):
        if not self.CHROME.is_file():
            self.skipTest("No Google-signed file here")
        data = bytearray(self.CHROME.read_bytes())
        data[len(data) // 2] ^= 1
        with tempfile.TemporaryDirectory() as folder:
            changed = Path(folder) / "agy.exe"
            changed.write_bytes(data)
            self.assertFalse(signed_by(changed, "Google LLC"))


if __name__ == "__main__":
    unittest.main()
