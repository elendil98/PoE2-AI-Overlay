"""CLI inspector for logs/eval_anomalies.jsonl — groups AI Judge disagreements for targeted rule tuning.

Usage:
    .\\.venv\\Scripts\\python.exe scripts\\inspect_anomalies.py
    .\\.venv\\Scripts\\python.exe scripts\\inspect_anomalies.py --limit 10 --severity major
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from poe2_overlay.config import ANOMALIES_LOG_PATH
from poe2_overlay.core.anomalies_log import load_anomalies


def format_anomalies_report(
    records: list[dict[str, Any]],
    severity_filter: str = "all",
    sample_limit: int = 8,
) -> str:
    if severity_filter != "all":
        records = [r for r in records if str(r.get("severity", "")).lower() == severity_filter]

    if not records:
        return "No anomalies found matching the current filter."

    sev_counts: Counter[str] = Counter(str(r.get("severity", "unknown")) for r in records)
    src_counts: Counter[str] = Counter(str(r.get("eval_source", "unknown")) for r in records)
    ver_counts: Counter[str] = Counter(str(r.get("rules_version", "unknown")) for r in records)
    cause_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in records:
        cause = str(rec.get("suspected_root_cause") or "unspecified").strip() or "unspecified"
        cause_groups[cause].append(rec)

    lines: list[str] = [
        "=" * 82,
        f"POE2 AI-OVERLAY — AI JUDGE ANOMALIES SUMMARY ({len(records)} records)",
        "=" * 82,
        f"Severity     : {dict(sev_counts.most_common())}",
        f"Eval Source  : {dict(src_counts.most_common())}",
        f"Rules Version: {dict(ver_counts.most_common())}",
        "",
        "--- GROUPED BY SUSPECTED ROOT CAUSE ---",
    ]
    for cause, group in sorted(cause_groups.items(), key=lambda kv: len(kv[1]), reverse=True):
        g_sev = Counter(str(r.get("severity", "?")) for r in group)
        sev_txt = ", ".join(f"{k}:{v}" for k, v in g_sev.most_common())
        lines.append(f"  {len(group):3d}x  {cause:32s}  [{sev_txt}]")

    lines.append("")
    lines.append(f"--- MOST RECENT SAMPLES (up to {sample_limit}) ---")
    for rec in reversed(records[-sample_limit:]):
        raw_first = " / ".join(
            ln.strip()
            for ln in str(rec.get("raw_item_text", "")).splitlines()[2:4]
            if ln.strip() and ln.strip() != "--------"
        ) or str(rec.get("raw_item_text", ""))[:60]
        lines.append(
            f"\n[{str(rec.get('severity', '?')).upper()}] {rec.get('timestamp', '')} | "
            f"src={rec.get('eval_source', '?')} | rules={rec.get('rules_version', '?')} | "
            f"cause={rec.get('suspected_root_cause', '?')}"
        )
        lines.append(f"  Item     : {raw_first}")
        lines.append(
            f"  Verdict  : Tool={rec.get('tool_verdict')} ({rec.get('tool_badge') or '-'}) "
            f"-> Expected={rec.get('expected_verdict')}"
        )
        lines.append(f"  Tool Why : {rec.get('tool_reason', '')}")
        lines.append(f"  Judge Why: {rec.get('disagreement_reason', '')}")

    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description="Inspect AI Judge evaluation anomalies.")
    parser.add_argument(
        "--path",
        type=Path,
        default=ANOMALIES_LOG_PATH,
        help=f"Path to eval_anomalies.jsonl (default: {ANOMALIES_LOG_PATH})",
    )
    parser.add_argument(
        "--severity",
        choices=("all", "major", "minor"),
        default="all",
        help="Filter by severity",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=8,
        help="Max recent sample entries to display",
    )
    args = parser.parse_args()
    records = load_anomalies(args.path)
    print(format_anomalies_report(records, severity_filter=args.severity, sample_limit=args.limit))


if __name__ == "__main__":
    main()
