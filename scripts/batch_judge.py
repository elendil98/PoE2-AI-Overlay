"""Offline Multi-Model Batch AI Judge for logs/scan_history.jsonl.

Processes recorded unjudged scans in batches across multiple Gemini models (default: 20 per model),
rotating automatically to the next model on 429 RESOURCE_EXHAUSTED or 503 UNAVAILABLE.
Updates logs/scan_history.jsonl incrementally so interrupted runs are 100% resumable.

Usage:
    .\\.venv\\Scripts\\python.exe scripts\\batch_judge.py
    .\\.venv\\Scripts\\python.exe scripts\\batch_judge.py --per-model-limit 20 --models gemini-3.8-flash,gemini-3.7-flash,gemini-3.5-flash
    .\\.venv\\Scripts\\python.exe scripts\\batch_judge.py --rules-version v7
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from poe2_overlay.ai.base import AIJudgeResponse
from poe2_overlay.ai.gemini_provider import (
    fetch_available_gemini_models,
    rank_models_for_judge,
    run_gemini_judge,
)
from poe2_overlay.ai.prompts import JUDGE_SYSTEM_PROMPT
from poe2_overlay.config import ANOMALIES_LOG_PATH, SCAN_HISTORY_PATH, get_gemini_api_key
from poe2_overlay.core.anomalies_log import (
    AnomalyRecord,
    append_anomaly,
    load_scan_history,
    save_scan_history,
)

JudgeFn = Callable[[str, str, str, str], tuple[AIJudgeResponse, int]]


@dataclass
class BatchSummary:
    processed_by_model: dict[str, int] = field(default_factory=dict)
    rate_limited_models: list[str] = field(default_factory=list)
    unavailable_models: list[str] = field(default_factory=list)
    errors_by_model: dict[str, int] = field(default_factory=dict)
    agrees: int = 0
    anomalies_logged: int = 0
    remaining_unjudged: int = 0


def _build_payload_from_scan(rec: dict[str, Any]) -> str:
    payload = {
        "profile": rec.get("profile_snapshot") or {},
        "target_slot": rec.get("target_slot"),
        "equipped_item_text": rec.get("equipped_item_text"),
        "candidate_item_text": rec.get("raw_item_text", ""),
        "tool_evaluation": {
            "verdict": rec.get("tool_verdict", ""),
            "comparison_badge": rec.get("tool_badge"),
            "reason": rec.get("tool_reason", ""),
            "source": rec.get("eval_source", "local"),
        },
    }
    return json.dumps(payload, separators=(",", ":"))


def run_batch_judge(
    *,
    api_key: str,
    models: list[str],
    per_model_limit: int = 20,
    rules_version: Optional[str] = None,
    scan_history_path: Path = SCAN_HISTORY_PATH,
    anomalies_path: Path = ANOMALIES_LOG_PATH,
    judge_fn: Optional[JudgeFn] = None,
    verbose: bool = True,
) -> BatchSummary:
    """Process unjudged scans across multiple Gemini models with automatic rotation on 429/503."""
    summary = BatchSummary()
    all_records = load_scan_history(scan_history_path)

    pending_indices = [
        idx
        for idx, rec in enumerate(all_records)
        if not rec.get("judged_by")
        and (rules_version is None or str(rec.get("rules_version", "")) == rules_version)
    ]

    if not pending_indices:
        summary.remaining_unjudged = 0
        return summary

    cursor = 0
    total_pending = len(pending_indices)

    for model in models:
        if cursor >= total_pending:
            break
        used_for_model = 0
        summary.processed_by_model.setdefault(model, 0)

        while cursor < total_pending and used_for_model < per_model_limit:
            rec_idx = pending_indices[cursor]
            rec = all_records[rec_idx]
            payload_json = _build_payload_from_scan(rec)

            try:
                if judge_fn is not None:
                    resp, _tokens = judge_fn(api_key, model, JUDGE_SYSTEM_PROMPT, payload_json)
                else:
                    resp, _tokens = run_gemini_judge(
                        api_key=api_key,
                        model=model,
                        system_prompt=JUDGE_SYSTEM_PROMPT,
                        user_payload_json=payload_json,
                        timeout_seconds=60.0,
                    )
            except Exception as exc:
                err_txt = str(exc)
                err_up = err_txt.upper()
                if "429" in err_txt or "RESOURCE_EXHAUSTED" in err_up:
                    summary.rate_limited_models.append(model)
                    if verbose:
                        print(f"[{model}] 429 RESOURCE_EXHAUSTED — rotating to next model.")
                    break
                if "503" in err_txt or "UNAVAILABLE" in err_up:
                    summary.unavailable_models.append(model)
                    if verbose:
                        print(f"[{model}] 503 UNAVAILABLE — rotating to next model.")
                    break
                summary.errors_by_model[model] = summary.errors_by_model.get(model, 0) + 1
                if verbose:
                    print(f"[{model}] Error on scan {rec.get('scan_id')}: {type(exc).__name__}: {exc}")
                # Skip to next model if the model itself returned 404 NOT_FOUND
                if "404" in err_txt or "NOT_FOUND" in err_up:
                    break
                cursor += 1
                continue

            # Mark judged & persist incrementally so progress is never lost
            rec["judged_by"] = model
            rec["judge_verdict"] = "AGREE" if resp.agrees_with_tool else resp.expected_verdict
            save_scan_history(all_records, log_path=scan_history_path)

            used_for_model += 1
            summary.processed_by_model[model] += 1
            cursor += 1

            if resp.agrees_with_tool:
                summary.agrees += 1
                if verbose:
                    print(f"[{model}] ({used_for_model}/{per_model_limit}) AGREE — {rec.get('tool_verdict')} ({rec.get('scan_id')})")
            else:
                anom = AnomalyRecord(
                    rules_version=str(rec.get("rules_version", "")),
                    primary_model=str(rec.get("primary_model", "")),
                    judge_model=model,
                    eval_source=str(rec.get("eval_source", "local")),
                    raw_item_text=str(rec.get("raw_item_text", "")),
                    equipped_item_text=rec.get("equipped_item_text"),
                    profile_snapshot=rec.get("profile_snapshot") or {},
                    tool_verdict=str(rec.get("tool_verdict", "")),
                    tool_badge=rec.get("tool_badge"),
                    tool_reason=str(rec.get("tool_reason", "")),
                    expected_verdict=resp.expected_verdict,
                    severity=resp.severity,
                    disagreement_reason=resp.disagreement_reason,
                    suspected_root_cause=resp.suspected_root_cause,
                )
                append_anomaly(anom, log_path=anomalies_path)
                summary.anomalies_logged += 1
                if verbose:
                    print(
                        f"[{model}] ({used_for_model}/{per_model_limit}) DISAGREE [{resp.severity}] "
                        f"tool={rec.get('tool_verdict')} -> expected={resp.expected_verdict} "
                        f"({resp.suspected_root_cause})"
                    )

    summary.remaining_unjudged = sum(
        1
        for rec in all_records
        if not rec.get("judged_by")
        and (rules_version is None or str(rec.get("rules_version", "")) == rules_version)
    )
    return summary


def format_batch_summary(summary: BatchSummary) -> str:
    total_done = sum(summary.processed_by_model.values())
    lines = [
        "=" * 74,
        "POE2 AI-OVERLAY — OFFLINE BATCH JUDGE SUMMARY",
        "=" * 74,
        f"Total processed    : {total_done} (AGREE: {summary.agrees}, ANOMALIES: {summary.anomalies_logged})",
        f"Remaining in queue : {summary.remaining_unjudged}",
    ]
    if summary.processed_by_model:
        lines.append("Processed per model:")
        for m, cnt in summary.processed_by_model.items():
            tags: list[str] = []
            if m in summary.rate_limited_models:
                tags.append("429 quota reached")
            if m in summary.unavailable_models:
                tags.append("503 unavailable")
            tag_str = f"  [{', '.join(tags)}]" if tags else ""
            lines.append(f"  - {m:28s}: {cnt:3d}{tag_str}")
    if summary.anomalies_logged > 0:
        lines.append(
            "Tip: run `.\\.venv\\Scripts\\python.exe scripts\\inspect_anomalies.py` to review grouped anomalies."
        )
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Offline Multi-Model Batch AI Judge for PoE2 AI-Overlay.")
    parser.add_argument(
        "--per-model-limit",
        type=int,
        default=20,
        help="Max scans to verify per model in this batch (default: 20)",
    )
    parser.add_argument(
        "--models",
        type=str,
        default="",
        help="Comma-separated list of Gemini models (defaults to live discovered models ranked for Judge)",
    )
    parser.add_argument(
        "--rules-version",
        type=str,
        default=None,
        help="Optional filter to judge only scans from a specific RULES_VERSION (e.g. v7)",
    )
    parser.add_argument(
        "--scan-history",
        type=Path,
        default=SCAN_HISTORY_PATH,
        help=f"Path to scan_history.jsonl (default: {SCAN_HISTORY_PATH})",
    )
    parser.add_argument(
        "--anomalies-log",
        type=Path,
        default=ANOMALIES_LOG_PATH,
        help=f"Path to eval_anomalies.jsonl (default: {ANOMALIES_LOG_PATH})",
    )
    args = parser.parse_args()

    api_key = get_gemini_api_key()
    if not api_key:
        print("Error: GEMINI_API_KEY is not set in .env or environment.", file=sys.stderr)
        return 1

    if args.models.strip():
        models = [m.strip() for m in args.models.split(",") if m.strip()]
    else:
        discovered, _ = fetch_available_gemini_models(api_key=api_key, timeout_seconds=5.0)
        # Skip slow experimental gemini-4-* models by default unless explicitly requested via --models
        stable = [m for m in discovered if not m.lower().startswith("gemini-4-")]
        models = rank_models_for_judge(stable or discovered)

    if not models:
        print("Error: no Gemini models available to run batch judge.", file=sys.stderr)
        return 1

    print(f"Starting Batch Judge across {len(models)} model(s): {', '.join(models)}")
    summary = run_batch_judge(
        api_key=api_key,
        models=models,
        per_model_limit=max(1, args.per_model_limit),
        rules_version=args.rules_version,
        scan_history_path=args.scan_history,
        anomalies_path=args.anomalies_log,
    )
    print("\n" + format_batch_summary(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
