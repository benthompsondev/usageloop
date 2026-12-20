"""Check the newest Codex and Antigravity CLI releases against UsageLoop, with no account.

Each CLI runs from an empty profile, signed out, through the same code the app
uses. Nothing here submits a prompt or reads anyone's usage. A pass means the
commands, names and safety settings UsageLoop relies on still exist. It can't
show that a signed-in start works.

    python scripts/check_providers.py --codex path/to/codex --agy path/to/agy.exe
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sentinel.models import ModelChoice, select_trigger_model  # noqa: E402
from sentinel.product import PRODUCT  # noqa: E402
from sentinel.protocol import AppServerClient, AuthenticationUnavailableError  # noqa: E402
from sentinel.transport import CodexProcessTransport, build_codex_command, read_codex_version  # noqa: E402
from sentinel.trigger import AppServerTrigger  # noqa: E402

REPLY_FIELDS = {
    "GetAccountRateLimitsResponse": ("rateLimits", "rateLimitsByLimitId"),
    "RateLimitSnapshot": ("primary", "secondary", "limitId"),
    "RateLimitWindow": ("usedPercent", "windowDurationMins", "resetsAt"),
}


def check_codex(executable: Path, report) -> None:
    with tempfile.TemporaryDirectory(prefix="UsageLoop-", ignore_cleanup_errors=True) as folder:
        os.environ["CODEX_HOME"] = folder
        report(f"Codex: {read_codex_version(executable)}", True)

        client = AppServerClient(CodexProcessTransport(executable), client_version=PRODUCT.version)
        try:
            client.initialize()
            report("starts and answers UsageLoop's first message", True)
            try:
                client.read_rate_limits()
                report("asks for a sign-in before showing usage", False, "it answered without one")
            except AuthenticationUnavailableError:
                report("asks for a sign-in before showing usage", True)
            except Exception as error:  # Anything else would reach people as a wrong message.
                report("asks for a sign-in before showing usage", False, f"{type(error).__name__}: {error}")
            models = client.list_models()
            choice = select_trigger_model(models)
            report("offers a model UsageLoop would use for a start", choice is not None,
                   choice.model if choice else f"{len(models)} models listed")
        finally:
            client.close()

        schema = Path(folder) / "schema"
        subprocess.run(build_codex_command(executable, "app-server", "generate-json-schema", "--out", str(schema)),
                       check=True, capture_output=True, timeout=120)
        trigger = AppServerTrigger(client, Path(folder))
        choice = choice or ModelChoice("any", "low")
        for name, sent in (("ThreadStartParams", trigger.thread_parameters(choice)),
                           ("TurnStartParams", trigger.turn_parameters("thread", choice))):
            described = json.loads((schema / "v2" / f"{name}.json").read_text(encoding="utf-8"))
            unknown = set(sent) - set(described["properties"])
            missing = set(described.get("required", ())) - set(sent)
            report(f"{name} still takes what a start sends", not unknown | missing,
                   ", ".join([f"unknown: {key}" for key in sorted(unknown)]
                             + [f"now required: {key}" for key in sorted(missing)]))
        reply = json.loads((schema / "v2" / "GetAccountRateLimitsResponse.json").read_text(encoding="utf-8"))
        shapes = {"GetAccountRateLimitsResponse": reply, **reply["definitions"]}
        for name, fields in REPLY_FIELDS.items():
            gone = set(fields) - set(shapes.get(name, {}).get("properties", ()))
            report(f"{name} still has the fields UsageLoop reads", not gone, ", ".join(sorted(gone)))


def check_agy(executable: Path, report) -> None:
    from sentinel.agy import parse_version, version_text
    from sentinel.agy_trigger import (
        AGY_PUBLISHER, MINIMUM_START_VERSION, AgyBlocked, AgyHeadlessRunner, AgyRuntime)
    from sentinel.providers import file_runtime_identity
    from sentinel.windows_signature import signed_by

    with tempfile.TemporaryDirectory(prefix="UsageLoop-check-", ignore_cleanup_errors=True) as folder:
        runner = AgyHeadlessRunner(Path(folder) / "AntigravityProfile")
        runner.profile.mkdir()
        version = parse_version(runner._launch([str(executable), "--version"], timeout=60).stdout)
        report(f"Antigravity CLI: {version_text(version) if version else 'version not recognized'}",
               version is not None and version >= MINIMUM_START_VERSION)
        report("is signed by Google", signed_by(executable, AGY_PUBLISHER))
        runner.runtime = AgyRuntime(executable, file_runtime_identity(executable), version_text(version or (0,)))
        try:
            runner.check_protections()
            report("still recognizes every protection a start needs", True)
        except AgyBlocked as error:
            report("still recognizes every protection a start needs", False, error.detail)
        report("says it's signed out", runner._call("login", "--status").returncode != 0)
        plugins = runner._read("plugin", "list", "--json")
        report("lists no plugins in an empty profile", json.loads(plugins) == [])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--codex", type=Path)
    parser.add_argument("--agy", type=Path, help="Windows only, like Gemini starts")
    args = parser.parse_args()
    if not args.codex and not args.agy:
        parser.error("pass --codex, --agy or both")
    failed = []

    def report(what: str, passed: bool, detail: str = "") -> None:
        print(f"{'ok  ' if passed else 'FAIL'}  {what}{f' ({detail})' if detail else ''}", flush=True)
        if not passed:
            failed.append(what)

    for executable, check in ((args.codex, check_codex), (args.agy, check_agy)):
        if executable is None:
            continue
        try:
            check(executable.resolve(strict=True), report)
        except Exception as error:  # Report the other provider too.
            report(f"{executable.name} check finished", False, f"{type(error).__name__}: {error}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
