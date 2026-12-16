"""Structured JSONL anomaly log for background LLM-as-a-Judge disagreements with automatic rotation."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

from poe2_overlay.config import ANOMALIES_LOG_PATH, SCAN_HISTORY_PATH
from poe2_overlay.core.io_utils import atomic_write_text

logger = logging.getLogger("poe2_overlay.anomalies")

MAX_ANOMALY_LINES = 1000
MAX_SCAN_HISTORY_LINES = 5000
_LOG_LOCK = threading.Lock()
_SCAN_LOCK = threading.Lock()


class AnomalyRecord(BaseModel):
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    rules_version: str
    primary_model: str
    judge_model: str
    eval_source: str  # "local" or "ai"
    raw_item_text: str
    equipped_item_text: Optional[str] = None
    profile_snapshot: dict[str, Any] = Field(default_factory=dict)
    tool_verdict: str
    tool_badge: Optional[str] = None
    tool_reason: str
    expected_verdict: str
    severity: Literal["none", "minor", "major"]
    disagreement_reason: str
    suspected_root_cause: str


def append_anomaly(
    record: AnomalyRecord,
    log_path: Path = ANOMALIES_LOG_PATH,
    max_lines: int = MAX_ANOMALY_LINES,
) -> int:
    """Thread-safely append one anomaly JSON line and rotate automatically above max_lines.

    Returns the total number of records stored in the log after the write.
    """
    line = record.model_dump_json()
    with _LOG_LOCK:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        existing: list[str] = []
        if log_path.exists():
            try:
                existing = [
                    ln
                    for ln in log_path.read_text(encoding="utf-8").splitlines()
                    if ln.strip()
                ]
            except OSError as exc:
                logger.warning("Failed reading anomaly log %s: %s", log_path, exc)
                existing = []

        existing.append(line)
        if len(existing) > max_lines:
            existing = existing[-max_lines:]
            atomic_write_text(log_path, "\n".join(existing) + "\n")
        else:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        return len(existing)


def ensure_anomalies_log(log_path: Path = ANOMALIES_LOG_PATH) -> Path:
    """Create logs/ and an empty eval_anomalies.jsonl file if missing."""
    with _LOG_LOCK:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not log_path.exists():
            log_path.write_text("", encoding="utf-8")
    return log_path


def count_anomalies(log_path: Path = ANOMALIES_LOG_PATH) -> int:
    """Return the current number of logged anomaly records."""
    if not log_path.exists():
        return 0
    try:
        with log_path.open("r", encoding="utf-8") as fh:
            return sum(1 for ln in fh if ln.strip())
    except OSError:
        return 0


def load_anomalies(log_path: Path = ANOMALIES_LOG_PATH) -> list[dict[str, Any]]:
    """Load all valid JSONL anomaly records from disk."""
    if not log_path.exists():
        return []
    records: list[dict[str, Any]] = []
    try:
        for ln in log_path.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    records.append(obj)
            except json.JSONDecodeError:
                continue
    except OSError as exc:
        logger.warning("Failed reading anomaly log %s: %s", log_path, exc)
    return records


# ---------------------------------------------------------------------------
# Flight Recorder: logs/scan_history.jsonl (for offline batch multi-model Judge)
# ---------------------------------------------------------------------------


class ScanSnapshotRecord(BaseModel):
    scan_id: str
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds")
    )
    rules_version: str
    primary_model: str = ""
    eval_source: str  # "local" or "ai"
    target_slot: Optional[str] = None
    raw_item_text: str
    equipped_item_text: Optional[str] = None
    profile_snapshot: dict[str, Any] = Field(default_factory=dict)
    tool_verdict: str
    tool_badge: Optional[str] = None
    tool_reason: str
    judged_by: Optional[str] = None
    judge_verdict: Optional[str] = None


def compute_scan_id(
    raw_item_text: str,
    equipped_item_text: Optional[str],
    rules_version: str,
) -> str:
    """Deterministic 16-char hash of (raw_item_text + equipped_item_text + rules_version)."""
    blob = f"{rules_version}\x1f{raw_item_text.strip()}\x1f{(equipped_item_text or '').strip()}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def ensure_scan_history_log(log_path: Path = SCAN_HISTORY_PATH) -> Path:
    """Create logs/ and an empty scan_history.jsonl file if missing."""
    with _SCAN_LOCK:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if not log_path.exists():
            log_path.write_text("", encoding="utf-8")
    return log_path


def load_scan_history(log_path: Path = SCAN_HISTORY_PATH) -> list[dict[str, Any]]:
    """Load all valid JSONL scan snapshots from disk."""
    if not log_path.exists():
        return []
    records: list[dict[str, Any]] = []
    try:
        for ln in log_path.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                obj = json.loads(ln)
                if isinstance(obj, dict):
                    records.append(obj)
            except json.JSONDecodeError:
                continue
    except OSError as exc:
        logger.warning("Failed reading scan history %s: %s", log_path, exc)
    return records


def save_scan_history(
    records: list[dict[str, Any]],
    log_path: Path = SCAN_HISTORY_PATH,
) -> None:
    """Atomically rewrite scan_history.jsonl (used by batch_judge.py after updating judged_by)."""
    with _SCAN_LOCK:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        body = "\n".join(json.dumps(r, ensure_ascii=False) for r in records)
        if body:
            body += "\n"
        atomic_write_text(log_path, body)


def record_scan_snapshot(
    record: ScanSnapshotRecord,
    log_path: Path = SCAN_HISTORY_PATH,
    max_lines: int = MAX_SCAN_HISTORY_LINES,
) -> bool:
    """Thread-safely record one scan snapshot to scan_history.jsonl, deduplicating by scan_id.

    Returns True if appended, False if a record with the same scan_id already exists.
    """
    with _SCAN_LOCK:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        existing_lines: list[str] = []
        if log_path.exists():
            try:
                for ln in log_path.read_text(encoding="utf-8").splitlines():
                    stripped = ln.strip()
                    if not stripped:
                        continue
                    existing_lines.append(stripped)
                    try:
                        obj = json.loads(stripped)
                        if isinstance(obj, dict) and obj.get("scan_id") == record.scan_id:
                            return False
                    except json.JSONDecodeError:
                        continue
            except OSError as exc:
                logger.warning("Failed reading scan history %s: %s", log_path, exc)

        new_line = record.model_dump_json()
        existing_lines.append(new_line)
        if len(existing_lines) > max_lines:
            existing_lines = existing_lines[-max_lines:]
            atomic_write_text(log_path, "\n".join(existing_lines) + "\n")
        else:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(new_line + "\n")
        return True


def count_unjudged_scans(log_path: Path = SCAN_HISTORY_PATH) -> int:
    """Return number of recorded scans with judged_by is None."""
    return sum(1 for r in load_scan_history(log_path) if not r.get("judged_by"))
