"""Tier 0: Local SQLite evaluation cache keyed by (item_hash, profile_hash) with WAL & LRU cap."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Optional

from poe2_overlay.config import DATA_DIR
from poe2_overlay.core.models import EvalResult, Verdict

logger = logging.getLogger("poe2_overlay.cache")

DEFAULT_CACHE_PATH = DATA_DIR / "eval_cache.db"
MAX_CACHE_ENTRIES = 2000


class EvalCache:
    """Persistent, thread-safe SQLite cache for item evaluations and recent history."""

    def __init__(
        self,
        db_path: Path = DEFAULT_CACHE_PATH,
        max_entries: int = MAX_CACHE_ENTRIES,
    ) -> None:
        self.db_path = db_path
        self._max_entries = max(50, max_entries)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=5.0)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        return conn

    def _init_db(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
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
                        potential_note TEXT,
                        trade_hint TEXT,
                        source TEXT NOT NULL,
                        score REAL,
                        tokens_used INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL,
                        PRIMARY KEY (item_hash, profile_hash)
                    )
                    """
                )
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
                conn.execute(
                    "CREATE INDEX IF NOT EXISTS idx_eval_cache_created_at ON eval_cache (created_at DESC)"
                )

    def get(self, item_hash: str, profile_hash: str) -> Optional[EvalResult]:
        with closing(self._connect()) as conn:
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
            except (ValueError, TypeError) as exc:
                logger.debug("Ignoring malformed stat_deltas_json for %s: %s", item_hash, exc)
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
        with closing(self._connect()) as conn:
            with conn:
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
                # Keep table bounded via lightweight LRU eviction
                conn.execute(
                    """
                    DELETE FROM eval_cache
                    WHERE rowid IN (
                        SELECT rowid FROM eval_cache
                        ORDER BY created_at DESC
                        LIMIT -1 OFFSET ?
                    )
                    """,
                    (self._max_entries,),
                )

    def get_recent(self, limit: int = 8) -> list[dict[str, object]]:
        with closing(self._connect()) as conn:
            rows = conn.execute(
                """
                SELECT item_title, item_class, verdict, source, tokens_used, created_at
                FROM eval_cache
                ORDER BY created_at DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
        return [
            {
                "title": r[0],
                "item_class": r[1],
                "verdict": r[2],
                "source": r[3],
                "tokens_used": r[4],
                "created_at": r[5],
            }
            for r in rows
        ]

    def purge_stale_versions(self, current_version: str) -> int:
        """Delete cached evaluations produced by older RULES_VERSION releases; return rows deleted."""
        prefix = f"{current_version}:%"
        with closing(self._connect()) as conn:
            with conn:
                cur = conn.execute(
                    "DELETE FROM eval_cache WHERE profile_hash NOT LIKE ?",
                    (prefix,),
                )
                return max(0, cur.rowcount)

    def clear(self) -> None:
        with closing(self._connect()) as conn:
            with conn:
                conn.execute("DELETE FROM eval_cache")
