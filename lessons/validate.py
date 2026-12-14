"""Lesson validation (plan 4.6 and risk "lessons overfit to dreams").

A candidate lesson is kept only if, on fresh variants of its trap family that no run has seen:
  1. the pass rate with the lesson is higher than without it (same variants, same memory
     otherwise), and
  2. no variant that passed before fails with it. That covers the fresh variants and a sample
     of earlier passing variants of every other family of the chore. A variant that flips is
     run once more with the lesson, so one unlucky model reply doesn't sink a lesson: it is a
     regression only if it fails twice.

A kept lesson becomes a new Lesson Memory version, and its validation runs are stored under that
version. A rejected lesson is stored with status "rejected" and its runs stay out of the pass
rates (their records keep "candidate_lesson", so they can still be read). Lessons of one cluster
are tried in order; each next one is measured against the memory that holds the ones kept so far.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Optional

from core.contracts import ChoreSpec, Lesson, Variant
from generator.variants import generate
from lessons.cluster import Cluster
from lessons.memory_store import LessonMemory, MemoryStore
from lessons.write_lessons import LESSONS_DIR, Candidate, Proposal
from runner.dream_runner import RUNS_DIR, ChoreSetup, DreamOutcome, PlannerFactory, describe_outcome, dream_batch
from storage.db import Store

FRESH = 9  # fresh variants of the cluster's family per validation
REGRESSION_SAMPLE = 6  # earlier passing variants of the chore, across families

Batch = Callable[..., Awaitable[list[DreamOutcome]]]  # dream_batch, or a stand-in in tests


@dataclass
class Rate:
    passed: int
    graded: int

    @property
    def value(self) -> Optional[float]:
        return self.passed / self.graded if self.graded else None

    def __str__(self) -> str:
        return f"{self.passed}/{self.graded}" + (f" ({self.value:.0%})" if self.graded else "")


def rate(outcomes: list[DreamOutcome]) -> Rate:
    graded = [o for o in outcomes if o.result is not None]
    return Rate(sum(o.result.passed for o in graded), len(graded))


def _passed(outcomes: list[DreamOutcome]) -> dict[str, bool]:
    """variant id -> passed, for graded runs (a variant run twice counts as passed only if both did)."""
    seen: dict[str, bool] = {}
    for o in outcomes:
        if o.result is not None:
            seen[o.variant.id] = seen.get(o.variant.id, True) and o.result.passed
    return seen


@dataclass
class Trial:
    lesson: Lesson
    before: Rate
    after: Rate
    regressions: list[str] = field(default_factory=list)  # variants that passed before and failed twice
    recovered: list[str] = field(default_factory=list)  # flipped once, passed on the second run
    kept: bool = False
    reason: str = ""
    memory_version: Optional[int] = None  # the version it was saved in, when kept
    report: Optional[str] = None
    outcomes: list[DreamOutcome] = field(default_factory=list, repr=False)  # every run with the lesson
    fresh_outcomes: list[DreamOutcome] = field(default_factory=list, repr=False)  # its first runs on the fresh variants


def fresh_variants(store: Store, spec: ChoreSpec, setup: ChoreSetup, family: str, count: int = FRESH) -> list[Variant]:
    """Variants of one family from seeds no stored variant of this chore has used."""
    return generate(spec.id, count, setup.site, start_seed=store.max_seed(spec.id) + 1, families=[family])


def regression_sample(store: Store, chore_id: str, version: int, *, exclude: set[str], k: int = REGRESSION_SAMPLE) -> list[Variant]:
    """Earlier passing variants of this chore at this memory version, taking turns across families
    (most recent first), so one lesson can't quietly break a trap it wasn't about."""
    by_family: dict[str, list[Variant]] = {}
    seen: set[str] = set()
    for r in reversed(store.runs(chore_id=chore_id, mode="dream", lesson_version=version)):
        if not r.passed or not r.variant_id or r.variant_id in exclude or r.variant_id in seen:
            continue
        v = store.get_variant(r.variant_id)
        if v is None:
            continue
        seen.add(v.id)
        by_family.setdefault(v.traps[0].family, []).append(v)
    sample: list[Variant] = []
    while len(sample) < k and any(by_family.values()):
        for family in sorted(by_family):
            if by_family[family] and len(sample) < k:
                sample.append(by_family[family].pop(0))
    return sample


def _progress(say: Callable[[str], None]):
    return lambda n, total, o: say(f"      [{n:>2}/{total}] {o.variant.id:<34} {describe_outcome(o)}")


def with_lesson(memory: LessonMemory, lesson: Lesson) -> LessonMemory:
    name = "prompt_rules" if lesson.kind == "prompt_rule" else "hard_guards"
    return memory.model_copy(update={name: [*getattr(memory, name), lesson]})


def _relabel(outcomes: list[DreamOutcome], version: int, store: Store, runs_dir: Path) -> None:
    """Store a kept lesson's validation runs under the memory version it was saved in."""
    for o in outcomes:
        store.save_variant(o.variant)
        if o.result is None:
            continue
        o.result = o.result.model_copy(update={"lesson_version": version})
        store.save_run(o.result)
        path = runs_dir / f"{o.run_id}.json"
        if path.exists():
            record = json.loads(path.read_text(encoding="utf-8"))
            record["lesson_version"] = version
            if record.get("result"):
                record["result"]["lesson_version"] = version
            path.write_text(json.dumps(record, indent=2), encoding="utf-8")


def _lesson_id(store: Store, chore_id: str, family: str) -> str:
    return f"{chore_id}-{family}-{len(store.lessons(chore_id)) + 1}"


async def validate(
    spec: ChoreSpec,
    cluster: Cluster,
    proposal: Proposal,
    *,
    memory: LessonMemory,
    memories: MemoryStore,
    store: Store,
    planner_factory: PlannerFactory,
    fresh: int = FRESH,
    regressions: int = REGRESSION_SAMPLE,
    concurrency: int = 4,
    batch: Batch = dream_batch,
    runs_dir: Path = RUNS_DIR,
    report_dir: Path = LESSONS_DIR,
    say: Callable[[str], None] = print,
) -> list[Trial]:
    if not proposal.candidates:
        return []
    setup = ChoreSetup.load(spec, memory)
    variants = fresh_variants(store, spec, setup, cluster.family, fresh)
    fresh_ids = {v.id for v in variants}
    say(f"  Fresh {cluster.family} variants: {', '.join(sorted(fresh_ids))}")
    say(f"  Without the lesson (memory v{memory.version}):")
    before_runs = await batch(setup, variants, planner_factory, concurrency=concurrency, store=store, on_done=_progress(say))
    before = rate(before_runs)
    before_passed = _passed(before_runs)
    say(f"    {before} passed")
    sample = regression_sample(store, spec.id, memory.version, exclude=fresh_ids, k=regressions)

    trials: list[Trial] = []
    for candidate in proposal.candidates:
        lesson = Lesson(
            id=_lesson_id(store, spec.id, cluster.family),
            chore_id=spec.id,
            family=cluster.family,
            version=memory.version,
            kind=candidate.kind,
            rule=candidate.rule,
            guard=candidate.guard,
            pass_rate_before=before.value or 0.0,
            pass_rate_after=0.0,
            status="active",  # while it is tried; saved as rejected unless kept
            source_cluster=cluster.id,
        )
        trial = await _try(
            spec, lesson, memory, variants, sample, before, before_passed,
            store=store, planner_factory=planner_factory, concurrency=concurrency, batch=batch, say=say,
        )
        if trial.kept:
            next_version = (memories.versions(spec.id) or [0])[-1] + 1
            trial.lesson = trial.lesson.model_copy(update={"version": next_version})
            saved = memories.save(
                with_lesson(memory, trial.lesson),
                note=f"lesson {trial.lesson.id}: {cluster.family} {trial.before} -> {trial.after} on fresh variants",
            )
            assert saved.version == next_version, "another process saved a version meanwhile"
            trial.memory_version = saved.version
            _relabel(trial.outcomes, saved.version, store, runs_dir)
            memory = saved
            before, before_passed = trial.after, _passed(trial.fresh_outcomes)
        else:
            trial.lesson = trial.lesson.model_copy(update={"status": "rejected"})
        store.save_lesson(trial.lesson)
        trial.report = _write_report(trial, cluster, proposal, report_dir)
        say(f"    {'KEPT' if trial.kept else 'REJECTED'}: {trial.reason}" + (f" Saved as lesson memory v{trial.memory_version}." if trial.kept else ""))
        trials.append(trial)
    return trials


async def _try(spec, lesson, memory, variants, sample, before, before_passed, *, store, planner_factory, concurrency, batch, say) -> Trial:
    label = f"{lesson.kind.replace('_', ' ')}" + (f" {lesson.guard.check}" if lesson.guard else "")
    say(f"  With {lesson.id} ({label}): {lesson.rule}")
    setup = ChoreSetup.load(spec, with_lesson(memory, lesson), candidate=lesson.id)
    runs = await batch(setup, [*variants, *sample], planner_factory, concurrency=concurrency, store=None, on_done=_progress(say))
    fresh_ids = {v.id for v in variants}
    fresh_runs = [o for o in runs if o.variant.id in fresh_ids]
    sample_runs = [o for o in runs if o.variant.id not in fresh_ids]
    after = rate(fresh_runs)
    after_passed = _passed(fresh_runs)
    flipped = [v for v in variants if before_passed.get(v.id) and after_passed.get(v.id) is False]
    flipped += [o.variant for o in sample_runs if o.result is not None and not o.result.passed]
    say(f"    fresh: {after} passed (was {before}); earlier passing variants: {rate(sample_runs)} still pass")

    trial = Trial(lesson=lesson.model_copy(update={"pass_rate_after": after.value or 0.0}), before=before, after=after)
    rechecks: list[DreamOutcome] = []
    if flipped:
        say(f"    {len(flipped)} variant(s) that passed before failed with it; running them once more")
        rechecks = await batch(setup, flipped, planner_factory, concurrency=concurrency, store=None, on_done=_progress(say))
        again = _passed(rechecks)
        trial.regressions = [v.id for v in flipped if again.get(v.id) is not True]
        trial.recovered = [v.id for v in flipped if again.get(v.id) is True]
    trial.outcomes = [*runs, *rechecks]
    trial.fresh_outcomes = fresh_runs

    if after.value is None or before.value is None:
        trial.reason = "no run could be graded"
    elif trial.regressions:
        trial.reason = f"{len(trial.regressions)} variant(s) that passed before failed twice with it: {', '.join(trial.regressions)}"
    elif after.value <= before.value:
        trial.reason = f"no improvement on fresh variants: {before} -> {after}"
    else:
        trial.kept = True
        trial.reason = f"fresh variants {before} -> {after}, no regressions" + (f" ({len(trial.recovered)} flipped once, then passed)" if trial.recovered else "")
    return trial


def _write_report(trial: Trial, cluster: Cluster, proposal: Proposal, report_dir: Path) -> str:
    report_dir.mkdir(parents=True, exist_ok=True)
    path = report_dir / f"{trial.lesson.id}.json"
    runs = trial.outcomes
    path.write_text(
        json.dumps(
            {
                "lesson": trial.lesson.model_dump(),
                "kept": trial.kept,
                "reason": trial.reason,
                "memory_version": trial.memory_version,
                "cluster": {"id": cluster.id, "failures": [f.run_id for f in cluster.failures], "diagnosis": proposal.diagnosis},
                "before": str(trial.before),
                "after": str(trial.after),
                "regressions": trial.regressions,
                "recovered": trial.recovered,
                "runs": [
                    {
                        "run_id": o.run_id,
                        "variant": o.variant.id,
                        "passed": o.result.passed if o.result else None,
                        "failed_check": o.result.failed_check if o.result else None,
                        "trace_url": o.result.trace_url if o.result else None,
                    }
                    for o in runs
                ],
                "writer_log": proposal.log,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return path.name
