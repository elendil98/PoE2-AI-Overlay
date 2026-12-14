"""Tier 0: Local SQLite evaluation cache keyed by (item_hash, profile_hash)."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Optional

from poe2_overlay.config import DATA_DIR
from poe2_overlay.core.models import EvalResult, Verdict

DEFAULT_CACHE_PATH = DATA_DIR / "eval_cache.db"


class EvalCache:
    """Persistent, zero-dependency SQLite cache for item evaluations and recent history."""

    def __init__(self, db_path: Path = DEFAULT_CACHE_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), timeout=5.0)

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS eval_cache (
                    item_hash TEXT NOT NULL,
                    profile_hash TEXT NOT NULL,
                    item_title TEXT NOT NULL,
                    item_class TEXT NOT NULL,
                    verdict TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    comparison_badge TEXT,
                    stat_deltas_json TEXT,
                    trade_hint TEXT,
                    source TEXT NOT NULL,
                    score REAL,
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    created_at REAL NOT NULL,
                    PRIMARY KEY (item_hash, profile_hash)
                )
                """
            )
            # Lightweight migration for existing DBs created before comparison_badge/stat_deltas
            cols = {
                row[1]
                for row in conn.execute("PRAGMA table_info(eval_cache)").fetchall()
            }
            if "comparison_badge" not in cols:
                conn.execute("ALTER TABLE eval_cache ADD COLUMN comparison_badge TEXT")
            if "stat_deltas_json" not in cols:
                conn.execute("ALTER TABLE eval_cache ADD COLUMN stat_deltas_json TEXT")
            if "potential_note" not in cols:
                conn.execute("ALTER TABLE eval_cache ADD COLUMN potential_note TEXT")
            conn.commit()

    def get(self, item_hash: str, profile_hash: str) -> Optional[EvalResult]:
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT verdict, summary, comparison_badge, stat_deltas_json, potential_note, trade_hint, score
                FROM eval_cache
                WHERE item_hash = ? AND profile_hash = ?
                """,
                (item_hash, profile_hash),
            ).fetchone()
        if not row:
            return None
        verdict_val, summary, comp_badge, deltas_json, potential_note, trade_hint, score = row
        try:
            verdict = Verdict(verdict_val)
        except ValueError:
            verdict = Verdict.INFO
        deltas: list[str] = []
        if deltas_json:
            try:
                deltas = json.loads(deltas_json)
            except Exception:
                deltas = []
        return EvalResult(
            verdict=verdict,
            summary=summary,
            comparison_badge=comp_badge,
            stat_deltas=deltas,
            potential_note=potential_note,
            trade_hint=trade_hint,
            source="cache",
            score=score,
            tokens_used=0,
        )

    def put(
        self,
        item_hash: str,
        profile_hash: str,
        item_title: str,
        item_class: str,
        result: EvalResult,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO eval_cache (
                    item_hash, profile_hash, item_title, item_class,
                    verdict, summary, comparison_badge, stat_deltas_json,
                    potential_note, trade_hint, source, score, tokens_used, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    item_hash,
                    profile_hash,
                    item_title,
                    item_class,
                    result.verdict.value,
                    result.summary,
                    result.comparison_badge,
                    json.dumps(result.stat_deltas),
                    result.potential_note,
                    result.trade_hint,
                    result.source,
                    result.score,
                    result.tokens_used,
                    time.time(),
                ),
            )
            conn.commit()

    def get_recent(self, limit: int = 15) -> list[dict[str, object]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT item_title, item_class, verdict, summary, source, tokens_used, created_at
                FROM eval_cache
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "item_title": r[0],
                "item_class": r[1],
                "verdict": r[2],
                "summary": r[3],
                "source": r[4],
                "tokens_used": r[5],
                "created_at": r[6],
            }
            for r in rows
        ]
