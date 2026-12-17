"""Read-only subset of dongyue-19's Antigravity adapter (UsageLoop #14).

Only recognized quota fields reach the dashboard.
The separate scheduler uses stricter admission checks than this display parser.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re
from typing import Iterable, Iterator


MINIMUM_VERSION = (1, 5, 22)


def agy_executables() -> Iterator[Path]:
    """Installed CLIs, starting with the folder Google's installer uses."""
    # Never rely on Windows' implicit current-directory search or shell wrappers.
    name = "agy.exe" if os.name == "nt" else "agy"
    directories = [Path(p.strip('"')) for p in os.get_exec_path() if p]
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        directories.insert(0, Path(os.environ["LOCALAPPDATA"]) / "agy" / "bin")
    elif os.name != "nt":
        directories.append(Path.home() / ".local" / "bin")
    yield from trusted_files(directory / name for directory in directories)


def trusted_files(candidates: Iterable[Path]) -> Iterator[Path]:
    """Real programs at absolute paths, once each, never one from the current folder."""
    seen = set()
    for path in candidates:
        if not path.is_absolute():
            continue
        try:
            candidate = path.resolve(strict=True)
            if (candidate not in seen and candidate.is_file() and os.access(candidate, os.X_OK)
                    and candidate.parent != Path.cwd().resolve()
                    and (os.name != "nt" or candidate.suffix.lower() == ".exe")):
                seen.add(candidate)
                yield candidate
        except (OSError, RuntimeError):
            continue


def find_agy_executable() -> Path | None:
    return next(agy_executables(), None)


def parse_version(output: bytes) -> tuple[int, int, int] | None:
    """Read a version, allowing a build or prerelease suffix after the number."""
    match = re.match(rb"(?:agy(?: version)? )?v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})(?![\d.])", output.strip())
    return tuple(map(int, match.groups())) if match else None


def version_text(version: tuple[int, int, int]) -> str:
    return ".".join(map(str, version))


@dataclass(frozen=True)
class Bucket:
    window: str
    remaining: float
    reset_at: float | None
    group: str = "Gemini"

    def countdown(self, now: float) -> float | None:
        # A full unused bucket can return now + duration on every check.
        # Display the reported amount without implying a clock has started.
        if self.remaining == 100 or self.reset_at is None or self.reset_at <= now:
            return None
        return self.reset_at - now


def _bucket_fraction(bucket: dict) -> float:
    for key in ("remaining_fraction", "remainingFraction", "remaining_percent", "remainingPercent"):
        if key in bucket:
            value = bucket[key]
            scale = 100 if key.lower().endswith("percent") else 1
            if type(value) in (int, float) and 0 <= value <= scale:
                return value / scale
            break
    raise ValueError("Missing or invalid quota")


def parse_usage_payload(output: bytes, now: float) -> tuple[Bucket, ...]:
    payload = json.loads(output)
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        raise ValueError("Unsuccessful quota check")
    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        raise ValueError("Missing model groups")
    results = []
    for name, label in (("gemini models", "Gemini"), ("claude and gpt models", "Claude / GPT")):
        matches = [g for g in groups if isinstance(g, dict)
                   and str(g.get("name")).strip().casefold() == name]
        if len(matches) != 1 or not isinstance(matches[0].get("buckets"), list):
            continue
        for window in ("5h", "weekly"):
            items = [b for b in matches[0]["buckets"]
                     if isinstance(b, dict) and b.get("window") == window]
            if len(items) != 1:
                continue
            try:
                results.append(_parse_bucket(items[0], window, label, now))
            except (ValueError, OSError, OverflowError):
                # One malformed or expired limit cannot erase another group.
                continue
    if not results:
        raise ValueError("No unambiguous current quota")
    return tuple(results)


def _parse_bucket(item: dict, window: str, group: str, now: float) -> Bucket:
    reset = item.get("reset_time")
    deadline = None
    if reset is not None:
        if not isinstance(reset, str):
            raise ValueError("Invalid reset")
        stamp = datetime.fromisoformat(reset)
        if stamp.tzinfo is None or stamp.timestamp() <= now:
            raise ValueError("Stale or ambiguous reset")
        deadline = stamp.timestamp()
    return Bucket(window, _bucket_fraction(item) * 100, deadline, group)
