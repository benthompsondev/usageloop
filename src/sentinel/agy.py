"""Read-only subset of dongyue-19's Antigravity adapter (UsageLoop #14).

Only Gemini quota fields cross the process boundary into the dashboard.
There is intentionally no provider registration, prompt or scheduler here.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import re


def find_agy_executable() -> Path | None:
    # Never rely on Windows' implicit current-directory search or shell wrappers.
    name = "agy.exe" if os.name == "nt" else "agy"
    directories = [Path(p.strip('"')) for p in os.get_exec_path() if p]
    if os.name == "nt" and os.environ.get("LOCALAPPDATA"):
        directories.insert(0, Path(os.environ["LOCALAPPDATA"]) / "agy" / "bin")
    elif os.name != "nt":
        directories.append(Path.home() / ".local" / "bin")
    for directory in directories:
        if not directory.is_absolute():
            continue
        try:
            candidate = (directory / name).resolve(strict=True)
            if (candidate.is_file() and os.access(candidate, os.X_OK)
                    and candidate.parent != Path.cwd().resolve()
                    and (os.name != "nt" or candidate.suffix.lower() == ".exe")):
                return candidate
        except (OSError, RuntimeError):
            continue
    return None


def compatible_version(output: bytes) -> bool:
    match = re.fullmatch(rb"(?:agy\s+)?v?(\d{1,5})\.(\d{1,5})\.(\d{1,5})", output.strip())
    return match is not None and tuple(map(int, match.groups())) >= (1, 5, 22)


@dataclass(frozen=True)
class Bucket:
    window: str
    remaining: float
    reset_at: float | None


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
    candidates = [g for g in groups if isinstance(g, dict)
                  and str(g.get("name")).strip().casefold() == "gemini models"]
    if len(candidates) != 1 or not isinstance(candidates[0].get("buckets"), list):
        raise ValueError("Ambiguous Gemini quota")
    values = {}
    for item in candidates[0]["buckets"]:
        if not isinstance(item, dict) or item.get("window") not in ("5h", "weekly"):
            continue
        window = item["window"]
        if window in values:
            raise ValueError("Duplicate quota")
        reset = item.get("reset_time")
        deadline = None
        if reset is not None:
            if not isinstance(reset, str):
                raise ValueError("Invalid reset")
            stamp = datetime.fromisoformat(reset)
            if stamp.tzinfo is None or stamp.timestamp() <= now:
                raise ValueError("Stale or ambiguous reset")
            deadline = stamp.timestamp()
        values[window] = Bucket(window, _bucket_fraction(item) * 100, deadline)
    if not values:
        raise ValueError("Missing Gemini quota")
    return tuple(values[key] for key in ("5h", "weekly") if key in values)
