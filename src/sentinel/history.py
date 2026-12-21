"""Allowlisted local JSONL history for classifier evidence and diagnostics."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time
from typing import Any, BinaryIO, Callable, Iterator
import uuid

from . import __version__
from .app_state import app_data_root
from .classifier import Classification
from .quota import QuotaSnapshot, QuotaWindow, select_five_hour


_SAFE_CATEGORY = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SAFE_VERSION = re.compile(r"^[A-Za-z0-9 ._+/-]{1,80}$")
_SAFE_MODEL = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
_SAFE_REASONING = re.compile(r"^[a-z]{1,16}$")
_SAFE_ATTEMPT_ID = re.compile(r"^[a-f0-9]{32}$")
_SAFE_IDEMPOTENCY_KEY = re.compile(r"^[a-z0-9:_-]{1,96}$")
_ATTEMPT_STATES = {
    "reserved",
    "launch_attempted",
    "request_possibly_sent",
    "verified",
    "failed_recoverable",
    "failed_guarded",
}
_ATTEMPT_MODES = {"rollover", "bootstrap"}
_ALLOWED_ATTEMPT_TRANSITIONS = {
    "reserved": {"launch_attempted", "failed_recoverable"},
    "launch_attempted": {
        "request_possibly_sent",
        "verified",
        "failed_recoverable",
        "failed_guarded",
    },
    "request_possibly_sent": {"verified", "failed_guarded"},
    "verified": set(),
    "failed_recoverable": set(),
    "failed_guarded": set(),
}
_OBSERVED_STATES = {"ANCHORED", "UNANCHORED", "ABSENT", "EXHAUSTED", "UNKNOWN"}
_EVIDENCE_KEYS = {
    "sample_count",
    "elapsed_seconds",
    "reset_span_seconds",
    "reset_advance_seconds",
    "wall_time_advance_seconds",
    "remaining_distance_span_seconds",
    "reset_slope",
    "target_duration_seconds",
    "used_percent",
    "blocked_reason",
    "notification_count",
}


class HistoryStateError(RuntimeError):
    def __init__(self, category: str, message: str):
        super().__init__(message)
        self.category = category


class HistoryIntegrityError(HistoryStateError):
    def __init__(self):
        super().__init__("history_corrupt", "Saved history contains a malformed record.")


class HistoryUnavailableError(HistoryStateError):
    def __init__(self):
        super().__init__("history_unavailable", "Saved history could not be read safely.")


@dataclass(frozen=True)
class TriggerAttempt:
    attempt_id: str
    mode: str
    idempotency_key: str
    boundary_reset_at: int | None
    state: str
    created_at: float
    updated_at: float
    model: str | None = None
    reasoning_effort: str | None = None
    # From the latest state row. A window seen after a send is evidence that a
    # window was running, never proof of which request started it.
    outcome: str | None = None
    observed_state: str | None = None
    window_reset_at: int | None = None


def window_seen(attempt: TriggerAttempt) -> bool:
    """A guarded start after which Codex showed a running window."""
    return (attempt.state == "failed_guarded" and attempt.outcome == "anchor_not_verified"
            and attempt.observed_state == "ANCHORED")


class SafeHistory:
    def __init__(self, path: Path | None = None):
        self.path = path or default_history_path()
        self._memory: dict[str, tuple[object, Any]] = {}

    def _remember(self, key: str, compute: Callable[[], Any]) -> Any:
        """Reuse an answer until the file changes. It only ever grows or is replaced."""
        try:
            stat = self.path.stat()
            signature = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            return compute()
        known = self._memory.get(key)
        if known is None or known[0] != signature:
            known = self._memory[key] = (signature, compute())
        return known[1]

    def repair(self, *, now: float | None = None) -> bool:
        """Drop records that a crash or power cut left unreadable, so scheduling can go on.

        The damaged file is kept next to the repaired one. A lost record may have
        been a start, so ``repaired_at`` holds the next one until that would be over.
        Call this before anything else uses the history.
        """
        try:
            raw = self.path.read_bytes()
        except OSError:
            return False
        kept: list[str] = []
        attempts: dict[str, TriggerAttempt] = {}
        damaged = False
        for line in raw.decode("utf-8", errors="replace").split("\n"):
            text = line.strip("\0\r ")
            if not text:
                damaged = damaged or "\0" in line
                continue
            try:
                row = json.loads(text)
                if not isinstance(row, dict):
                    raise HistoryIntegrityError()
                if row.get("event") == "trigger_state":
                    _apply_trigger_row(attempts, row)
            except (json.JSONDecodeError, RecursionError, HistoryIntegrityError):
                damaged = True
                continue
            damaged = damaged or text != line.rstrip("\r")
            kept.append(text)
        if not damaged:
            if raw and not raw.endswith(b"\n"):
                with self.path.open("ab") as stream:
                    stream.write(b"\n")
            return False
        current = time.time() if now is None else now
        with self.trigger_reservation_guard():
            lost_by = min(self.path.stat().st_mtime, current)
            self.path.with_name(f"{self.path.stem}.damaged{self.path.suffix}").write_bytes(raw)
            kept.append(json.dumps({"event": "history_repaired", "timestamp": _iso_timestamp(current),
                                    "occurred_at": lost_by}, separators=(",", ":")))
            temporary = self.path.with_name(f"{self.path.name}.tmp")
            with temporary.open("w", encoding="utf-8", newline="\n") as stream:
                stream.write("\n".join(kept) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.path)
        return True

    def repaired_at(self) -> float | None:
        """The latest time a record lost in a repair could have been written."""
        times = [row["occurred_at"] for row in self._read_rows(strict=True)
                 if row.get("event") == "history_repaired" and type(row.get("occurred_at")) in (int, float)]
        return max(times, default=None)

    def record_observation(
        self,
        snapshot: QuotaSnapshot,
        classification: Classification,
        codex_version: str,
    ) -> None:
        row = {
            "event": "observation",
            "timestamp": _iso_timestamp(snapshot.observed_at),
            "observed_at": snapshot.observed_at,
            "sentinel_version": __version__,
            "codex_version": _safe_version(codex_version),
            "windows": [_window_to_dict(window) for window in snapshot.windows],
            "valid_structure": snapshot.valid_structure,
            "valid_weekly_only": snapshot.valid_weekly_only,
            "classification": classification.state,
            "confidence": classification.confidence,
            "evidence": _safe_evidence(classification.evidence),
        }
        if isinstance(snapshot.ordinary_usage_allowed, bool):
            row["ordinary_usage_allowed"] = snapshot.ordinary_usage_allowed
        if isinstance(snapshot.spend_control_reached, bool):
            row["spend_control_reached"] = snapshot.spend_control_reached
        self._append(row)

    def record_usage_policy_denial(self, snapshot: QuotaSnapshot) -> None:
        """Preserve a denial even if the remaining samples in a batch fail."""
        row: dict[str, Any] = {"event": "usage_policy"}
        if snapshot.ordinary_usage_allowed is False:
            row["ordinary_usage_allowed"] = False
        if snapshot.spend_control_reached is True:
            row["spend_control_reached"] = True
        if len(row) > 1:
            self._append(row)

    def usage_policy_blocked(self) -> bool:
        """A missing field in a later read cannot clear an explicit denial."""
        ordinary_allowed = spend_reached = None
        for row in reversed(self._read_rows(strict=True)):
            if row.get("event") not in {"observation", "usage_policy"}:
                continue
            if ordinary_allowed is None and isinstance(value := row.get("ordinary_usage_allowed"), bool):
                ordinary_allowed = value
            if spend_reached is None and isinstance(value := row.get("spend_control_reached"), bool):
                spend_reached = value
            if ordinary_allowed is not None and spend_reached is not None:
                break
        return ordinary_allowed is False or spend_reached is True

    def record_error(self, category: str) -> None:
        safe_category = category if _SAFE_CATEGORY.fullmatch(category) else "unexpected_error"
        self._append(
            {
                "event": "error",
                "timestamp": _iso_timestamp(datetime.now(timezone.utc).timestamp()),
                "sentinel_version": __version__,
                "category": safe_category,
            }
        )

    def record_compatibility_event(
        self, *, incident_id: str, runtime_identity: str, category: str,
        event: str, now: float, attempts: int, next_retry_at: float | None,
        opportunity_at: float | None = None,
    ) -> None:
        """Keep only fixed safe fields; never persist exception text or protocol data."""
        if not isinstance(incident_id, str) or not _SAFE_ATTEMPT_ID.fullmatch(incident_id):
            raise HistoryIntegrityError()
        if event not in {"failed", "retry", "recovered", "exhausted", "blocked_start"}:
            raise HistoryIntegrityError()
        if event == "blocked_start" and any(
            row.get("event") == "compatibility_blocked_start"
            and row.get("incident_id") == incident_id
            and row.get("opportunity_at") == opportunity_at
            for row in self._read_rows(strict=True)
        ):
            return
        row = {
            "event": "compatibility_blocked_start" if event == "blocked_start" else "compatibility_incident",
            "phase": event,
            "timestamp": _iso_timestamp(now),
            "occurred_at": float(now),
            "incident_id": incident_id,
            "runtime_key": hashlib.sha256(str(runtime_identity).encode("utf-8")).hexdigest()[:16],
            "category": category if isinstance(category, str) and _SAFE_CATEGORY.fullmatch(category) else "unexpected_error",
            "attempts": max(0, min(int(attempts), 6)),
            "next_retry_at": float(next_retry_at) if next_retry_at is not None else None,
            "opportunity_at": float(opportunity_at) if opportunity_at is not None else None,
        }
        self._append(row)

    def recent_compatibility_events(self, *, limit: int = 10) -> list[dict[str, Any]]:
        return [row for row in self._read_rows(strict=True)
                if row.get("event") in {"compatibility_incident", "compatibility_blocked_start"}][-limit:]

    def record_transition(self, previous: str, current: str) -> None:
        allowed = {"ANCHORED", "UNANCHORED", "ABSENT", "EXHAUSTED", "UNKNOWN"}
        if previous not in allowed or current not in allowed:
            return
        self._append(
            {
                "event": "transition",
                "timestamp": _iso_timestamp(datetime.now(timezone.utc).timestamp()),
                "sentinel_version": __version__,
                "previous": previous,
                "current": current,
            }
        )

    @contextmanager
    def trigger_reservation_guard(self) -> Iterator[None]:
        """Serialize the short duplicate-check and reservation transaction.

        The operating-system lock is released automatically if the app exits,
        so restart recovery continues to rely on the persisted attempt state.
        """
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_name(f"{self.path.name}.lock")
        with lock_path.open("a+b") as stream:
            _lock_file(stream)
            try:
                yield
            finally:
                _unlock_file(stream)

    def reserve_trigger(
        self,
        *,
        mode: str,
        idempotency_key: str,
        boundary_reset_at: int | None,
        model: str,
        reasoning_effort: str,
        now: float,
    ) -> TriggerAttempt:
        if mode not in _ATTEMPT_MODES:
            raise ValueError("Unsupported trigger mode.")
        if not _SAFE_IDEMPOTENCY_KEY.fullmatch(idempotency_key):
            raise ValueError("Unsafe idempotency key.")
        attempt = TriggerAttempt(
            attempt_id=uuid.uuid4().hex,
            mode=mode,
            idempotency_key=idempotency_key,
            boundary_reset_at=int(boundary_reset_at) if boundary_reset_at is not None else None,
            state="reserved",
            created_at=float(now),
            updated_at=float(now),
            model=model if _SAFE_MODEL.fullmatch(model) else "unknown",
            reasoning_effort=reasoning_effort if _SAFE_REASONING.fullmatch(reasoning_effort) else "unknown",
        )
        self._append(
            {
                "event": "trigger_state",
                "timestamp": _iso_timestamp(now),
                "occurred_at": float(now),
                "sentinel_version": __version__,
                "attempt_id": attempt.attempt_id,
                "mode": mode,
                "idempotency_key": idempotency_key,
                "boundary_reset_at": attempt.boundary_reset_at,
                "state": "reserved",
                "model": attempt.model,
                "reasoning_effort": attempt.reasoning_effort,
            }
        )
        return attempt

    def transition_trigger(
        self,
        attempt_id: str,
        state: str,
        *,
        outcome: str | None = None,
        observed_state: str | None = None,
        window_reset_at: int | None = None,
        now: float,
    ) -> None:
        if not _SAFE_ATTEMPT_ID.fullmatch(attempt_id):
            raise ValueError("Unsafe attempt identifier.")
        if state not in _ATTEMPT_STATES or state == "reserved":
            raise ValueError("Unsupported trigger state transition.")
        attempts = {item.attempt_id: item for item in self.trigger_attempts()}
        current = attempts.get(attempt_id)
        if current is None or state not in _ALLOWED_ATTEMPT_TRANSITIONS[current.state]:
            raise HistoryIntegrityError()
        row: dict[str, Any] = {
            "event": "trigger_state",
            "timestamp": _iso_timestamp(now),
            "occurred_at": float(now),
            "sentinel_version": __version__,
            "attempt_id": attempt_id,
            "state": state,
        }
        if outcome is not None:
            row["outcome"] = outcome if _SAFE_CATEGORY.fullmatch(outcome) else "unexpected_error"
        if observed_state is not None:
            row["observed_state"] = (
                observed_state if observed_state in _OBSERVED_STATES else "UNKNOWN"
            )
        if _valid_reset(window_reset_at):
            row["window_reset_at"] = window_reset_at
        self._append(row)

    def trigger_attempts(self) -> list[TriggerAttempt]:
        return list(self._remember("attempts", self._trigger_attempts))

    def _trigger_attempts(self) -> list[TriggerAttempt]:
        attempts: dict[str, TriggerAttempt] = {}
        for row in self._read_rows(strict=True):
            if row.get("event") == "trigger_state":
                _apply_trigger_row(attempts, row)
        return sorted(attempts.values(), key=lambda item: (item.created_at, item.attempt_id))

    def record_trigger_attempt(
        self,
        boundary_reset_at: int,
        model: str,
        reasoning_effort: str,
    ) -> None:
        self._append(
            {
                "event": "trigger_attempt",
                "timestamp": _iso_timestamp(datetime.now(timezone.utc).timestamp()),
                "sentinel_version": __version__,
                "boundary_reset_at": int(boundary_reset_at),
                "model": model if _SAFE_MODEL.fullmatch(model) else "unknown",
                "reasoning_effort": (
                    reasoning_effort if _SAFE_REASONING.fullmatch(reasoning_effort) else "unknown"
                ),
            }
        )

    def record_trigger_result(
        self,
        boundary_reset_at: int,
        outcome: str,
        observed_state: str,
    ) -> None:
        safe_outcome = outcome if _SAFE_CATEGORY.fullmatch(outcome) else "unexpected_error"
        allowed_states = {"ANCHORED", "UNANCHORED", "ABSENT", "EXHAUSTED", "UNKNOWN"}
        self._append(
            {
                "event": "trigger_result",
                "timestamp": _iso_timestamp(datetime.now(timezone.utc).timestamp()),
                "sentinel_version": __version__,
                "boundary_reset_at": int(boundary_reset_at),
                "outcome": safe_outcome,
                "observed_state": observed_state if observed_state in allowed_states else "UNKNOWN",
            }
        )

    def trigger_attempt_count(self, boundary_reset_at: int) -> int:
        return sum(
            1
            for row in self._read_rows(strict=True)
            if row.get("event") == "trigger_attempt"
            and row.get("boundary_reset_at") == int(boundary_reset_at)
        )

    def latest_anchored_reset_before(
        self,
        now: float,
        *,
        max_age_seconds: float | None = None,
    ) -> int | None:
        candidates: list[int] = []
        for row in self._read_rows(strict=True):
            if row.get("event") != "observation" or row.get("classification") != "ANCHORED":
                continue
            observed_at = row.get("observed_at")
            if not isinstance(observed_at, (int, float)) or isinstance(observed_at, bool):
                continue
            if (
                (max_age_seconds is not None and observed_at < now - max_age_seconds)
                or observed_at > now + 60
            ):
                continue
            windows = row.get("windows")
            if not isinstance(windows, list):
                continue
            for window in windows:
                if not isinstance(window, dict):
                    continue
                duration = window.get("duration_minutes")
                reset = window.get("resets_at")
                if (
                    isinstance(duration, int)
                    and 270 <= duration <= 330
                    and isinstance(reset, int)
                    and reset <= now
                ):
                    candidates.append(reset)
        return max(candidates) if candidates else None

    def latest_anchored(self, *, now: float) -> tuple[int, float] | None:
        """(reset, seen at) of the newest window that was proven to be running."""
        found = self._remember("anchored", self._latest_anchored)
        return found if found is not None and found[1] <= now + 60 else None

    def _latest_anchored(self) -> tuple[int, float] | None:
        for row in reversed(self._read_rows()):
            if row.get("event") != "observation" or row.get("classification") != "ANCHORED":
                continue
            try:
                snapshot = _snapshot_from_row(row)
            except (TypeError, ValueError):
                continue
            window = select_five_hour(snapshot).window if snapshot is not None else None
            if window is not None and window.resets_at is not None:
                return window.resets_at, snapshot.observed_at
        return None

    def load_recent(
        self,
        *,
        now: float,
        max_age_seconds: float = 21600,
        limit: int = 4,
    ) -> list[QuotaSnapshot]:
        # Detection asks for this every few seconds, and the file rarely changes.
        newest = self._remember("newest", lambda: self._snapshots(-float("inf"), float("inf"))[-8:])
        if limit > len(newest) or any(item.observed_at > now + 60 for item in newest):
            newest = self._snapshots(now - max_age_seconds, now + 60)
        return [item for item in newest if item.observed_at >= now - max_age_seconds][-max(1, limit) :]

    def _snapshots(self, earliest: float, latest: float) -> list[QuotaSnapshot]:
        snapshots: list[QuotaSnapshot] = []
        for row in self._read_rows():
            try:
                snapshot = _snapshot_from_row(row)
            except (TypeError, ValueError):
                continue
            if snapshot is not None and earliest <= snapshot.observed_at <= latest:
                snapshots.append(snapshot)
        return sorted(snapshots, key=lambda item: item.observed_at)

    def _append(self, row: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(row, separators=(",", ":"), ensure_ascii=True) + "\n")
            if row.get("event") == "trigger_state":
                # This is what stops a second request after a power cut, so it has to be on the disk.
                stream.flush()
                os.fsync(stream.fileno())

    def _read_rows(self, *, strict: bool = False) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except UnicodeDecodeError as exc:
            if strict:
                raise HistoryIntegrityError() from exc
            return []
        except OSError as exc:
            if strict:
                raise HistoryUnavailableError() from exc
            return []
        rows: list[dict[str, Any]] = []
        for line in lines:
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                if strict:
                    raise HistoryIntegrityError() from exc
                continue
            if isinstance(row, dict):
                rows.append(row)
            elif strict:
                raise HistoryIntegrityError()
        return rows


def _apply_trigger_row(attempts: dict[str, TriggerAttempt], row: dict[str, Any]) -> None:
    attempt_id = row.get("attempt_id")
    state = row.get("state")
    occurred_at = row.get("occurred_at")
    if (
        not isinstance(attempt_id, str)
        or not _SAFE_ATTEMPT_ID.fullmatch(attempt_id)
        or state not in _ATTEMPT_STATES
        or not isinstance(occurred_at, (int, float))
        or isinstance(occurred_at, bool)
    ):
        raise HistoryIntegrityError()
    if state == "reserved":
        mode = row.get("mode")
        key = row.get("idempotency_key")
        boundary = row.get("boundary_reset_at")
        if (
            mode not in _ATTEMPT_MODES
            or not isinstance(key, str)
            or not _SAFE_IDEMPOTENCY_KEY.fullmatch(key)
            or (
                boundary is not None
                and (not isinstance(boundary, int) or isinstance(boundary, bool))
            )
        ):
            raise HistoryIntegrityError()
        attempts[attempt_id] = TriggerAttempt(
            attempt_id,
            mode,
            key,
            boundary,
            state,
            float(occurred_at),
            float(occurred_at),
            _optional_safe_text(row.get("model"), _SAFE_MODEL),
            _optional_safe_text(row.get("reasoning_effort"), _SAFE_REASONING),
        )
        return
    current = attempts.get(attempt_id)
    if current is None or state not in _ALLOWED_ATTEMPT_TRANSITIONS[current.state]:
        raise HistoryIntegrityError()
    outcome = row.get("outcome")
    observed = row.get("observed_state")
    reset = row.get("window_reset_at")
    attempts[attempt_id] = replace(
        current, state=state, updated_at=float(occurred_at),
        outcome=outcome if isinstance(outcome, str) and _SAFE_CATEGORY.fullmatch(outcome) else None,
        observed_state=observed if observed in _OBSERVED_STATES else None,
        window_reset_at=reset if _valid_reset(reset) else None,
    )


def _valid_reset(value: Any) -> bool:
    return (isinstance(value, int) and not isinstance(value, bool)
            and 1_000_000_000 <= value <= 10_000_000_000)


def _optional_safe_text(value: Any, pattern: re.Pattern) -> str | None:
    return value if isinstance(value, str) and pattern.fullmatch(value) else None


def default_history_path() -> Path:
    return app_data_root() / "sentinel.jsonl"


def _window_to_dict(window: QuotaWindow) -> dict[str, Any]:
    return {
        "limit_id": window.limit_id,
        "slot": window.slot,
        "used_percent": window.used_percent,
        "duration_minutes": window.duration_minutes,
        "resets_at": window.resets_at,
        "blocked_reason": window.blocked_reason,
    }


def _snapshot_from_row(row: Any) -> QuotaSnapshot | None:
    if not isinstance(row, dict) or row.get("event") != "observation":
        return None
    observed_at = row.get("observed_at")
    raw_windows = row.get("windows")
    if not isinstance(observed_at, (int, float)) or isinstance(observed_at, bool):
        return None
    if not isinstance(raw_windows, list):
        return None
    windows: list[QuotaWindow] = []
    for raw in raw_windows:
        if not isinstance(raw, dict):
            return None
        used = raw.get("used_percent")
        slot = raw.get("slot")
        if not isinstance(used, int) or isinstance(used, bool) or slot not in {"primary", "secondary"}:
            return None
        windows.append(
            QuotaWindow(
                limit_id=raw.get("limit_id") if isinstance(raw.get("limit_id"), str) else None,
                slot=slot,
                used_percent=used,
                duration_minutes=raw.get("duration_minutes") if isinstance(raw.get("duration_minutes"), int) else None,
                resets_at=raw.get("resets_at") if isinstance(raw.get("resets_at"), int) else None,
                blocked_reason=raw.get("blocked_reason") if isinstance(raw.get("blocked_reason"), str) else None,
            )
        )
    return QuotaSnapshot(float(observed_at), tuple(windows),
                         row.get("valid_structure") is True,
                         row.get("valid_weekly_only") is True)


def _safe_evidence(evidence: dict[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    for key in _EVIDENCE_KEYS:
        value = evidence.get(key)
        if isinstance(value, (int, float, bool)) and not isinstance(value, complex):
            safe[key] = value
        elif key == "blocked_reason" and isinstance(value, str) and _SAFE_CATEGORY.fullmatch(value):
            safe[key] = value
    return safe


def _safe_version(value: str) -> str:
    return value if _SAFE_VERSION.fullmatch(value) else "unknown"


def _lock_file(stream: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        return

    import fcntl

    fcntl.flock(stream.fileno(), fcntl.LOCK_EX)


def _unlock_file(stream: BinaryIO) -> None:
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        return

    import fcntl

    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def _iso_timestamp(value: float) -> str:
    return datetime.fromtimestamp(value, tz=timezone.utc).isoformat().replace("+00:00", "Z")
