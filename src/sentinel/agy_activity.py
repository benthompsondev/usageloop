"""Read daily token counts from local Antigravity session transcripts."""

from collections import Counter
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path

from .monitoring import ACTIVITY_DAYS, TokenActivity, normalize_activity


_SURFACES = ("antigravity", "antigravity-cli", "antigravity-ide")
_TRANSCRIPTS = ("transcript.jsonl", "transcript_full.jsonl")


def read_agy_activity(*, now: float, gemini_root: Path | None = None) -> TokenActivity:
    root = gemini_root if gemini_root is not None else Path.home() / ".gemini"
    today = datetime.fromtimestamp(now, timezone.utc).date()
    first_day = today - timedelta(days=ACTIVITY_DAYS - 1)
    counts: Counter[date] = Counter()
    seen = set()
    for surface in _SURFACES:
        for session in (root / surface / "brain").glob("*"):
            logs = session / ".system_generated" / "logs"
            for filename in _TRANSCRIPTS:
                try:
                    events = _read_transcript(logs / filename, first_day, today)
                except (FileNotFoundError, NotADirectoryError):
                    continue
                # The full transcript mirrors the compact one for the same session.
                for (kind, stamp, step), tokens in events.items():
                    key = session.name, kind, stamp, step
                    if key not in seen:
                        counts[stamp.date()] += tokens
                        seen.add(key)
                break
    if not counts:
        return TokenActivity(now, None, None)
    return normalize_activity({
        "dailyUsageBuckets": [
            {"startDate": day.isoformat(), "tokens": tokens} for day, tokens in counts.items()
        ],
    }, now)


def _read_transcript(path: Path, first_day: date, today: date) -> dict[tuple[str, datetime, int], int]:
    events: dict[tuple[str, datetime, int], int] = {}
    with path.open("rb") as stream:
        for line in stream:
            try:
                row = json.loads(line)
                if not isinstance(row, dict) or row.get("type") not in ("PLANNER_RESPONSE", "CHECKPOINT"):
                    continue
                if row.get("status") not in ("DONE", "ERROR"):
                    continue
                stamp = datetime.fromisoformat(row["created_at"])
                if stamp.tzinfo is None:
                    continue
                stamp = stamp.astimezone(timezone.utc)
            except (KeyError, TypeError, ValueError, OverflowError):
                # A transcript may be appended to while the activity view is reading it.
                continue
            if not first_day <= stamp.date() <= today:
                continue
            step, inputs, outputs = (row.get(k) for k in ("step_index", "input_tokens", "output_tokens"))
            if all(type(value) is int and 0 <= value <= 2**53 - 1 for value in (step, inputs, outputs)):
                events[(row["type"], stamp, step)] = inputs + outputs
    return events
