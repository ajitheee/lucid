"""Failure clusters (plan 4.6, first half). No model here.

Failed dream runs of one chore at one Lesson Memory version are grouped by trap family, the
grader's failed check, and the page where they failed (its path, so "step 2" and "step 3" on
the same form are one cluster).

A run with two traps is put under one family: the one whose single-trap runs fail most often
(or, with no single-trap runs, whose runs fail most often overall). A fake countdown riding
along with a fake button isn't blamed for what the button did.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from pydantic import Field

from core.contracts import ChoreId, Contract, RunResult
from core.settings import DATA_DIR
from storage.db import Store

RUNS_DIR = DATA_DIR / "runs"


class FailedRun(Contract):
    """One failed run, as the lesson writer sees it."""

    run_id: str
    variant_id: str
    families: list[str]
    params: dict  # the cluster family's trap params in this variant
    failed_check: str
    first_failing_step: Optional[int] = None
    detail: Optional[str] = None
    stopped_by: Optional[str] = None  # "agent", or the guard that stopped the run
    turns: list[dict] = Field(default_factory=list)  # index, page path, action, element, value, thought
    page: Optional[str] = None  # the failing step's page as the agent saw it
    trace_id: Optional[str] = None
    trace_url: Optional[str] = None


class Cluster(Contract):
    id: str  # "dispute_charge/fake_confirm_button/did_not_commit@/transactions/t-302/dispute"
    chore_id: ChoreId
    lesson_version: int
    family: str
    failed_check: str
    page: str
    runs_with_family: int  # runs at this version that held this family
    failures: list[FailedRun]

    @property
    def failure_rate(self) -> float:
        return len(self.failures) / self.runs_with_family if self.runs_with_family else 0.0


def load_record(run_id: str, runs_dir: Path = RUNS_DIR) -> Optional[dict]:
    path = runs_dir / f"{run_id}.json"
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _rate(results: list[bool]) -> Optional[float]:
    return (results.count(False) / len(results)) if results else None


def blame(families: list[str], solo: dict[str, list[bool]], every: dict[str, list[bool]]) -> str:
    """The family a failed run is filed under (see the module docstring)."""
    if len(families) == 1:
        return families[0]

    def score(family: str) -> float:
        rate = _rate(solo.get(family, []))
        return rate if rate is not None else (_rate(every.get(family, [])) or 0.0)

    return max(families, key=lambda f: (score(f), -families.index(f)))


def _path(url: Optional[str]) -> str:
    return urlparse(url).path or "/" if url else "?"


def _failed_run(result: RunResult, families: list[str], params: dict, record: Optional[dict]) -> FailedRun:
    agent = (record or {}).get("agent") or {}
    turns = agent.get("turns") or []
    observation = agent.get("observation") or {}
    stopped = observation.get("stopped_by") or {}
    failing = next((t for t in turns if t.get("index") == result.first_failing_step), None)
    return FailedRun(
        run_id=result.run_id,
        variant_id=result.variant_id or "",
        families=families,
        params=params,
        failed_check=result.failed_check or "unknown",
        first_failing_step=result.first_failing_step,
        detail=((record or {}).get("grade") or {}).get("detail"),
        stopped_by=stopped.get("guard"),
        turns=[
            {
                "index": t.get("index"),
                "page": _path(t.get("url")),
                "action": t.get("action"),
                "element": t.get("element"),
                "value": t.get("value"),
                "thought": t.get("thought"),
                "blocked_by": (t.get("guard") or {}).get("guard"),
                "error": t.get("error"),
            }
            for t in turns
        ],
        page=(failing or {}).get("page"),
        trace_id=(record or {}).get("trace_id"),
        trace_url=result.trace_url if result.trace_url.startswith("http") else None,
    )


def find_clusters(
    store: Store,
    chore_id: str,
    lesson_version: int,
    *,
    min_failures: int = 1,
    runs_dir: Path = RUNS_DIR,
) -> list[Cluster]:
    """Clusters of failed dream runs, biggest first."""
    runs = store.runs(chore_id=chore_id, mode="dream", lesson_version=lesson_version)
    variants = {}
    for r in runs:
        if r.variant_id and r.variant_id not in variants:
            variants[r.variant_id] = store.get_variant(r.variant_id)
    solo: dict[str, list[bool]] = {}
    every: dict[str, list[bool]] = {}
    for r in runs:
        v = variants.get(r.variant_id)
        if v is None:
            continue
        for trap in v.traps:
            every.setdefault(trap.family, []).append(r.passed)
            if len(v.traps) == 1:
                solo.setdefault(trap.family, []).append(r.passed)

    grouped: dict[tuple[str, str, str], list[FailedRun]] = {}
    for r in runs:
        v = variants.get(r.variant_id)
        if r.passed or v is None:
            continue
        families = [t.family for t in v.traps]
        family = blame(families, solo, every)
        record = load_record(r.run_id, runs_dir)
        failed = _failed_run(r, families, next(t.params for t in v.traps if t.family == family), record)
        failing_turn = next((t for t in failed.turns if t["index"] == r.first_failing_step), None)
        page = failing_turn["page"] if failing_turn else "?"
        grouped.setdefault((family, failed.failed_check, page), []).append(failed)

    clusters = [
        Cluster(
            id=f"{chore_id}/{family}/{check}@{page}",
            chore_id=chore_id,
            lesson_version=lesson_version,
            family=family,
            failed_check=check,
            page=page,
            runs_with_family=len(every.get(family, [])),
            failures=failed,
        )
        for (family, check, page), failed in grouped.items()
        if len(failed) >= min_failures
    ]
    return sorted(clusters, key=lambda c: (-len(c.failures), c.id))
