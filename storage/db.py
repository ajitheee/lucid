"""SQLite store for variants, run results and lessons (plan section 3: simple, local, inspectable)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Iterable, Optional

from core.contracts import Committed, Lesson, RunResult, Variant
from core.settings import db_path

SCHEMA = """
CREATE TABLE IF NOT EXISTS variants (
    id         TEXT PRIMARY KEY,
    chore_id   TEXT NOT NULL,
    seed       INTEGER NOT NULL,
    traps      TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE TABLE IF NOT EXISTS runs (
    run_id             TEXT PRIMARY KEY,
    chore_id           TEXT NOT NULL,
    variant_id         TEXT,
    mode               TEXT NOT NULL,
    lesson_version     INTEGER NOT NULL,
    passed             INTEGER NOT NULL,
    failed_check       TEXT,
    first_failing_step INTEGER,
    committed          TEXT,
    trace_url          TEXT NOT NULL,
    duration_s         REAL NOT NULL,
    steps              INTEGER NOT NULL,
    created_at         TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS runs_by_chore_version ON runs (chore_id, lesson_version);
CREATE TABLE IF NOT EXISTS lessons (
    id         TEXT PRIMARY KEY,
    chore_id   TEXT NOT NULL,
    family     TEXT NOT NULL,
    version    INTEGER NOT NULL,
    kind       TEXT NOT NULL,
    status     TEXT NOT NULL,
    body       TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
"""


class Store:
    """One connection per process. Pass ":memory:" for tests."""

    def __init__(self, path: str | Path | None = None):
        target = str(path) if path is not None else str(db_path())
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(target)
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    # --- variants ---------------------------------------------------------------

    def save_variant(self, variant: Variant) -> None:
        """Variants are reproducible from their seed, so saving one again replaces it."""
        with self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO variants (id, chore_id, seed, traps) VALUES (?, ?, ?, ?)",
                (variant.id, variant.chore_id, variant.seed, json.dumps([t.model_dump() for t in variant.traps])),
            )

    def max_seed(self, chore_id: str) -> int:
        """The highest seed any stored variant of this chore used (0 when there are none)."""
        row = self.conn.execute("SELECT MAX(seed) FROM variants WHERE chore_id = ?", (chore_id,)).fetchone()
        return row[0] or 0

    def get_variant(self, variant_id: str) -> Optional[Variant]:
        row = self.conn.execute("SELECT * FROM variants WHERE id = ?", (variant_id,)).fetchone()
        if row is None:
            return None
        return Variant(id=row["id"], chore_id=row["chore_id"], seed=row["seed"], traps=json.loads(row["traps"]))

    # --- runs -------------------------------------------------------------------

    def save_run(self, result: RunResult) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT INTO runs (run_id, chore_id, variant_id, mode, lesson_version, passed, failed_check,
                                     first_failing_step, committed, trace_url, duration_s, steps)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    result.run_id,
                    result.chore_id,
                    result.variant_id,
                    result.mode,
                    result.lesson_version,
                    int(result.passed),
                    result.failed_check,
                    result.first_failing_step,
                    result.committed.model_dump_json() if result.committed else None,
                    result.trace_url,
                    result.duration_s,
                    result.steps,
                ),
            )

    def set_trace_url(self, run_id: str, trace_url: str) -> None:
        """Runs are saved as they finish; their trace link is known only once traces are flushed."""
        with self.conn:
            self.conn.execute("UPDATE runs SET trace_url = ? WHERE run_id = ?", (trace_url, run_id))

    def runs(
        self,
        chore_id: Optional[str] = None,
        mode: Optional[str] = None,
        lesson_version: Optional[int] = None,
    ) -> list[RunResult]:
        clauses, params = [], []
        for column, value in (("chore_id", chore_id), ("mode", mode), ("lesson_version", lesson_version)):
            if value is not None:
                clauses.append(f"{column} = ?")
                params.append(value)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self.conn.execute(f"SELECT * FROM runs{where} ORDER BY rowid", params).fetchall()
        return [_run_from_row(row) for row in rows]

    def pass_rate(
        self,
        chore_id: str,
        lesson_version: int,
        variant_ids: Optional[Iterable[str]] = None,
    ) -> Optional[float]:
        """Share of dream runs that passed, or None when there are no runs to measure."""
        wanted = set(variant_ids) if variant_ids is not None else None
        runs = [
            r
            for r in self.runs(chore_id=chore_id, mode="dream", lesson_version=lesson_version)
            if wanted is None or r.variant_id in wanted
        ]
        if not runs:
            return None
        return sum(r.passed for r in runs) / len(runs)

    # --- lessons ----------------------------------------------------------------

    def save_lesson(self, lesson: Lesson) -> None:
        with self.conn:
            self.conn.execute(
                """INSERT OR REPLACE INTO lessons (id, chore_id, family, version, kind, status, body)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    lesson.id,
                    lesson.chore_id,
                    lesson.family,
                    lesson.version,
                    lesson.kind,
                    lesson.status,
                    lesson.model_dump_json(),
                ),
            )

    def lessons(self, chore_id: str, status: Optional[str] = None) -> list[Lesson]:
        sql, params = "SELECT body FROM lessons WHERE chore_id = ?", [chore_id]
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        rows = self.conn.execute(sql + " ORDER BY rowid", params).fetchall()
        return [Lesson.model_validate_json(row["body"]) for row in rows]


def _run_from_row(row: sqlite3.Row) -> RunResult:
    return RunResult(
        run_id=row["run_id"],
        chore_id=row["chore_id"],
        variant_id=row["variant_id"],
        mode=row["mode"],
        lesson_version=row["lesson_version"],
        passed=bool(row["passed"]),
        failed_check=row["failed_check"],
        first_failing_step=row["first_failing_step"],
        committed=Committed.model_validate_json(row["committed"]) if row["committed"] else None,
        trace_url=row["trace_url"],
        duration_s=row["duration_s"],
        steps=row["steps"],
    )
