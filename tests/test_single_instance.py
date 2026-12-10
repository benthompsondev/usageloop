import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json
import gc
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest.mock import Mock

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication

from sentinel.app_controller import ApplicationController
from sentinel.app_state import AppSettings, AppStateStore, ProviderViewState
from sentinel.history import SafeHistory
from sentinel.providers import CODEX_SCHEDULER_LOCK_BLOCKED, ORIGINAL_USAGELOOP_RUNNING, CodexProvider
from sentinel.single_instance import (
    ActivationChannel,
    InstanceCoordinator,
    SingleInstanceGuard,
)


@unittest.skipUnless(os.name == "nt", "Windows named mutex behavior")
class SingleInstanceGuardTests(unittest.TestCase):
    def test_second_process_guard_is_rejected_until_first_releases(self) -> None:
        name = f"Local\\UsageLoop-test-{uuid.uuid4().hex}"
        first = SingleInstanceGuard(name)
        second = SingleInstanceGuard(name)
        third = SingleInstanceGuard(name)
        self.addCleanup(first.close)
        self.addCleanup(second.close)
        self.addCleanup(third.close)

        self.assertTrue(first.acquire())
        self.assertFalse(second.acquire())

        first.close()
        self.assertTrue(third.acquire())

    def test_codex_recovers_from_original_lock_and_ignores_the_cached_warning(self) -> None:
        name = f"Local\\UsageLoop-test-{uuid.uuid4().hex}"
        original = SingleInstanceGuard(name)
        dual = SingleInstanceGuard(name)
        self.addCleanup(original.close)
        self.addCleanup(dual.close)
        self.assertTrue(original.acquire())

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = AppStateStore(root / "app-state.json")
            runtime = "codex-runtime"
            runner = Mock()
            provider = CodexProvider(
                history=SafeHistory(root / "codex.jsonl"),
                executable_finder=lambda: root / "codex.exe",
                identity_reader=lambda _: runtime,
                operation_runner=runner,
                automation_gate=dual.acquire,
            )
            controller = ApplicationController([provider], store)
            verified = ProviderViewState(
                "codex", "Codex", True, True, "Needs attention", ORIGINAL_USAGELOOP_RUNNING,
                runtime_identity=runtime, reset_at=5_000, last_verified_at=1_000,
            )
            store.save(
                AppSettings(automation_enabled=True, compatible_runtime_identities={"codex": runtime}),
                {"codex": verified},
            )
            controller.start()

            blocked = controller.states["codex"]
            self.assertEqual(ORIGINAL_USAGELOOP_RUNNING, blocked.automation_block_reason)
            self.assertEqual("WAIT", controller.decisions(now=5_120)["codex"].action)
            self.assertIsNone(store.load_provider_cache()["codex"].automation_block_reason)
            result = provider.run_action("rollover", current_state=blocked)
            self.assertEqual(CODEX_SCHEDULER_LOCK_BLOCKED, result.outcome)
            self.assertFalse(result.request_possibly_sent)
            runner.run.assert_not_called()

            original.close()
            controller.refresh_local_states()
            resumed = controller.states["codex"]
            self.assertIsNone(resumed.automation_block_reason)
            self.assertEqual(5_000, resumed.reset_at)
            self.assertNotEqual("Needs attention", resumed.status)
            self.assertEqual("ROLLOVER", controller.decisions(now=5_120)["codex"].action)
            self.assertFalse(original.acquire())


class InstanceCoordinatorTests(unittest.TestCase):
    def test_first_instance_starts_activation_listener(self) -> None:
        guard = Mock()
        guard.acquire.return_value = True
        channel = Mock()

        self.assertTrue(InstanceCoordinator(guard, channel).claim(background=False))

        channel.start_primary.assert_called_once_with()
        channel.activate_existing.assert_not_called()

    def test_second_normal_launch_requests_activation(self) -> None:
        guard = Mock()
        guard.acquire.return_value = False
        channel = Mock()

        self.assertFalse(InstanceCoordinator(guard, channel).claim(background=False))

        channel.activate_existing.assert_called_once_with()
        channel.start_primary.assert_not_called()

    def test_second_background_launch_does_not_pop_window(self) -> None:
        guard = Mock()
        guard.acquire.return_value = False
        channel = Mock()

        self.assertFalse(InstanceCoordinator(guard, channel).claim(background=True))

        channel.activate_existing.assert_not_called()

    def test_ipc_failure_never_allows_a_second_controller(self) -> None:
        guard = Mock()
        guard.acquire.return_value = False
        channel = Mock()
        channel.activate_existing.return_value = False

        self.assertFalse(InstanceCoordinator(guard, channel).claim(background=False))


@unittest.skipUnless(os.name == "nt", "Windows local-server behavior")
class ActivationChannelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_closed_channels_can_be_collected_between_connections(self) -> None:
        # Exercise teardown while Qt still has deferred socket deletions. The
        # old socket-capturing closures could crash on a later processEvents().
        for _ in range(6):
            channel = ActivationChannel(f"UsageLoop-gc-test-{uuid.uuid4().hex}")
            activations = []
            channel.activation_requested.connect(lambda: activations.append(True))
            self.assertTrue(channel.start_primary())
            client = QLocalSocket()
            client.connectToServer(channel.name)
            self.assertTrue(client.waitForConnected(1000))
            client.write(b"activate\n")
            client.flush()
            deadline = time.monotonic() + 1
            while not activations and time.monotonic() < deadline:
                self.app.processEvents()
            self.assertEqual([True], activations)
            client.abort()
            self.app.processEvents()
            channel.close()
            del channel
            gc.collect()
            QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.app.processEvents()

    def test_normal_second_launch_activates_primary_once(self) -> None:
        name = f"UsageLoop-activate-test-{uuid.uuid4().hex}"
        primary = ActivationChannel(name)
        self.addCleanup(primary.close)
        activations: list[str] = []
        primary.activation_requested.connect(lambda: activations.append("activate"))

        self.assertTrue(primary.start_primary())
        child = (
            "import os; "
            "os.environ['QT_QPA_PLATFORM']='offscreen'; "
            "from PySide6.QtWidgets import QApplication; "
            "from sentinel.single_instance import ActivationChannel; "
            "app=QApplication([]); "
            f"print(ActivationChannel({name!r}).activate_existing())"
        )
        worker = subprocess.Popen(
            [sys.executable, "-c", child],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + 2
        while (worker.poll() is None or not activations) and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.01)
        stdout, stderr = worker.communicate(timeout=1)

        self.assertEqual(0, worker.returncode, stderr)
        self.assertEqual("True", stdout.strip())
        self.assertEqual(["activate"], activations)

    def test_second_process_activates_primary_without_claiming_scheduler(self) -> None:
        name = f"Local\\UsageLoop-coordinator-test-{uuid.uuid4().hex}"
        primary_guard = SingleInstanceGuard(name)
        primary_channel = ActivationChannel(name)
        self.addCleanup(primary_guard.close)
        self.addCleanup(primary_channel.close)
        activations: list[str] = []
        primary_channel.activation_requested.connect(
            lambda: activations.append("activate")
        )
        self.assertTrue(
            InstanceCoordinator(primary_guard, primary_channel).claim(background=False)
        )

        child = (
            "import json, os; "
            "os.environ['QT_QPA_PLATFORM']='offscreen'; "
            "from PySide6.QtWidgets import QApplication; "
            "from sentinel.single_instance import "
            "ActivationChannel, InstanceCoordinator, SingleInstanceGuard; "
            "app=QApplication([]); "
            f"guard=SingleInstanceGuard({name!r}); "
            f"channel=ActivationChannel({name!r}); "
            "claimed=InstanceCoordinator(guard, channel).claim(background=False); "
            "print(json.dumps({'scheduler_claimed': claimed})); "
            "guard.close(); channel.close()"
        )
        worker = subprocess.Popen(
            [sys.executable, "-c", child],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            deadline = time.monotonic() + 3
            while (
                worker.poll() is None or not activations
            ) and time.monotonic() < deadline:
                self.app.processEvents()
                time.sleep(0.01)
            stdout, stderr = worker.communicate(timeout=1)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait(timeout=1)

        self.assertEqual(0, worker.returncode, stderr)
        self.assertEqual({"scheduler_claimed": False}, json.loads(stdout))
        self.assertEqual(["activate"], activations)

    def test_activation_requires_primary_acknowledgement(self) -> None:
        name = f"UsageLoop-no-ack-test-{uuid.uuid4().hex}"
        channel = ActivationChannel(name)
        server = QLocalServer()
        self.addCleanup(server.close)
        QLocalServer.removeServer(channel.name)
        self.assertTrue(server.listen(channel.name))

        child = (
            "import os; "
            "os.environ['QT_QPA_PLATFORM']='offscreen'; "
            "from PySide6.QtWidgets import QApplication; "
            "from sentinel.single_instance import ActivationChannel; "
            "app=QApplication([]); "
            f"print(ActivationChannel({name!r}).activate_existing(timeout_ms=100))"
        )
        result = subprocess.run(
            [sys.executable, "-c", child],
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("False", result.stdout.strip())

    def test_primary_recovers_a_stale_endpoint_before_listening(self) -> None:
        name = f"UsageLoop-stale-test-{uuid.uuid4().hex}"
        channel = ActivationChannel(name)
        self.addCleanup(channel.close)

        # A stale named-pipe entry may survive an abnormal process death. The
        # mutex winner is the only process allowed to remove it.
        self.assertTrue(channel.start_primary())
        channel.close()
        self.assertTrue(channel.start_primary())


if __name__ == "__main__":
    unittest.main()
