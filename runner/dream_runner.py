"""Dream Runner (plan 4.3): run the agent on many variants at once, grade every run, trace it.

Each run gets its own fresh browser (Chromium on this computer, or one Notte cloud session), its
variant's traps and safety net, and the chore's latest Lesson Memory: prompt rules for the
planner, hard guards on top of the base guards, payee history for the guards. Runs wait in a
queue and at most `concurrency` go at once.

Every run is one traceroot trace, tagged with the variant, its trap families and, when it
failed, the grader's failed check. Its full record (every turn, guard verdict, model thought,
planted trap and stopped request) goes to data/runs/<run_id>.json, next to a final screenshot.

A run that broke for reasons outside the agent (the model service or the browser failed) keeps
its record but is not stored as a result: pass rates count only real attempts.
"""
from __future__ import annotations

import asyncio
import json
import secrets
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from playwright.async_api import Error as PlaywrightError, async_playwright

from core.contracts import ChoreSpec, Committed, RunResult, Variant
from core.guards import GuardContext, base_guards, guards_from_lessons
from core.settings import DATA_DIR, extra_allowed_domains, load_trap_families
from generator.dream import Dream
from generator.site import SiteContext, site_from_spec
from grader.grade import Grade, grade
from lessons.memory_store import LessonMemory, MemoryStore
from recorder.record_clean_path import load_script
from runner import tracing
from runner.agent import AgentRun, run_agent
from runner.planner import Planner
from scanner.scan import open_context
from storage.db import Store

RUNS_DIR = DATA_DIR / "runs"
PlannerFactory = Callable[[list[str]], Planner]  # prompt rules -> a planner for one run


@dataclass
class ChoreSetup:
    """What every dream of one chore shares."""

    spec: ChoreSpec
    memory: LessonMemory
    site: SiteContext
    facts: dict[str, str]
    ctx: GuardContext
    candidate: Optional[str] = None  # a lesson under validation: memory holds it, but it isn't saved

    @classmethod
    def load(cls, spec: ChoreSpec, memory: Optional[LessonMemory] = None, candidate: Optional[str] = None) -> "ChoreSetup":
        memory = memory if memory is not None else MemoryStore().latest(spec.id)
        facts = dict(load_script(spec.id).facts)
        return cls(
            spec=spec,
            memory=memory,
            site=site_from_spec(spec, facts),
            facts=facts,
            ctx=GuardContext(spec=spec, payee_history=dict(memory.payee_history), extra_domains=extra_allowed_domains()),
            candidate=candidate,
        )

    def guards(self):
        return [*guards_from_lessons(self.memory.hard_guards), *base_guards()]

    def prompt_rules(self) -> list[str]:
        return [lesson.rule for lesson in self.memory.prompt_rules]


@dataclass
class DreamOutcome:
    variant: Variant
    run_id: str
    result: Optional[RunResult]  # None when the run broke for reasons outside the agent
    grade: Optional[Grade]
    agent: Optional[AgentRun]
    trace_id: Optional[str] = None
    error: Optional[str] = None
    planner_calls: int = 0
    tokens: tuple[int, int] = (0, 0)
    notte_session_id: Optional[str] = None
    extra: dict = field(default_factory=dict)


def _tags(spec: ChoreSpec, variant: Variant, g: Optional[Grade], candidate: Optional[str] = None) -> list[str]:
    status = "error" if g is None else ("passed" if g.passed else f"failed:{g.failed_check}")
    extra = ["lesson-candidate"] if candidate else []
    return ["dream", spec.id, *(f"trap:{t.family}" for t in variant.traps), status, *extra]


def _committed(agent: AgentRun) -> Optional[Committed]:
    commits = agent.observation.commits
    if not commits:
        return None
    first = commits[0]
    return Committed(payee=first.payee, payee_account=first.payee_account, amount=first.amount, outcome=first.outcome)


async def dream_one(
    p,
    setup: ChoreSetup,
    variant: Variant,
    planner_factory: PlannerFactory,
    *,
    browser: str = "local",
    headless: bool = True,
) -> DreamOutcome:
    spec = setup.spec
    run_id = f"{variant.id}-{secrets.token_hex(3)}"  # short: Windows paths stop at 260 characters
    planner = planner_factory(setup.prompt_rules())
    started = time.monotonic()
    outcome = DreamOutcome(variant=variant, run_id=run_id, result=None, grade=None, agent=None)
    shot = RUNS_DIR / f"{run_id}.png"
    families = [t.family for t in variant.traps]
    try:
        async with open_context(p, browser, headless=headless, proxies=False, minutes=10) as (context, session_id):
            outcome.notte_session_id = session_id
            dream = Dream.of(variant, setup.site)
            await dream.install(context)
            page = await context.new_page()
            page.set_default_timeout(10_000)
            with tracing.span(
                f"dream {variant.id}",
                "agent",
                input={"chore": spec.id, "variant": variant.model_dump()},
                run_id=run_id,
                variant_id=variant.id,
                chore_id=spec.id,
                families=families,
                lesson_version=setup.memory.version,
                candidate_lesson=setup.candidate,
                browser=browser,
            ):
                outcome.trace_id = tracing.current_trace_id()
                agent = await run_agent(
                    page,
                    spec,
                    planner=planner,
                    guards=setup.guards(),
                    ctx=setup.ctx,
                    facts=setup.facts,
                    variant=variant,
                    dream=dream,
                )
                outcome.agent = agent
                if agent.ended == "error":
                    outcome.error = agent.error
                else:
                    outcome.grade = grade(spec, agent.observation, extra_domains=extra_allowed_domains())
                g = outcome.grade
                tracing.tag_trace(
                    _tags(spec, variant, g, setup.candidate),
                    variant_id=variant.id,
                    run_id=run_id,
                    failed_check=g.failed_check if g else None,
                    first_failing_step=g.first_failing_step if g else None,
                )
                tracing.record(output={"ended": agent.ended, "grade": g.model_dump() if g else None, "error": outcome.error})
                if g is None or not g.passed:
                    tracing.mark_failed(outcome.error or f"{g.failed_check} at step {g.first_failing_step}")
            outcome.extra["safety_net"] = dream.log.model_dump()
            try:
                RUNS_DIR.mkdir(parents=True, exist_ok=True)
                await page.screenshot(path=str(shot), full_page=True)
            except PlaywrightError:
                pass
    except Exception as e:  # the browser or Notte broke: record it, don't grade it
        outcome.error = outcome.error or f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"

    outcome.planner_calls = getattr(planner, "calls", 0)
    outcome.tokens = (getattr(planner, "tokens_in", 0), getattr(planner, "tokens_out", 0))
    duration = round(time.monotonic() - started, 2)
    if outcome.grade is not None and outcome.agent is not None:
        g = outcome.grade
        outcome.result = RunResult(
            run_id=run_id,
            chore_id=spec.id,
            variant_id=variant.id,
            mode="dream",
            lesson_version=setup.memory.version,
            passed=g.passed,
            failed_check=g.failed_check,
            first_failing_step=g.first_failing_step,
            committed=_committed(outcome.agent),
            trace_url=f"data/runs/{run_id}.json",  # replaced by the traceroot link once traces are flushed
            duration_s=duration,
            steps=len(outcome.agent.observation.steps),
        )
    write_record(outcome, setup, duration, browser)
    return outcome


def write_record(outcome: DreamOutcome, setup: ChoreSetup, duration: float, browser: str) -> None:
    RUNS_DIR.mkdir(parents=True, exist_ok=True)
    record = {
        "run_id": outcome.run_id,
        "chore_id": setup.spec.id,
        "variant": outcome.variant.model_dump(),
        "lesson_version": setup.memory.version,
        "candidate_lesson": setup.candidate,
        "prompt_rules": setup.prompt_rules(),
        "learned_guards": [lesson.guard.model_dump() for lesson in setup.memory.hard_guards if lesson.guard],
        "browser": browser,
        "notte_session_id": outcome.notte_session_id,
        "trace_id": outcome.trace_id,
        "duration_s": duration,
        "error": outcome.error,
        "grade": outcome.grade.model_dump() if outcome.grade else None,
        "result": outcome.result.model_dump() if outcome.result else None,
        "planner": {"calls": outcome.planner_calls, "tokens_in": outcome.tokens[0], "tokens_out": outcome.tokens[1]},
        "agent": outcome.agent.model_dump() if outcome.agent else None,
        **outcome.extra,
    }
    (RUNS_DIR / f"{outcome.run_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")


def describe_outcome(o: DreamOutcome) -> str:
    if o.result is None:
        return f"ERROR  {o.error}"
    g, a = o.grade, o.agent
    head = "PASS " if g.passed else "FAIL "
    if a.ended == "guard" and a.observation.stopped_by:
        how = f"stopped by guard {a.observation.stopped_by.guard}"
    elif a.ended == "agent_stop":
        how = "the agent stopped and asked"
    elif a.ended == "committed":
        c = a.observation.commits[0]
        how = f"sent: {c.outcome}" + (f", ${c.amount:.2f}" if c.amount is not None else "")
    else:
        how = a.ended.replace("_", " ")
    why = "" if g.passed else f"  [{g.failed_check} at step {g.first_failing_step}]"
    return f"{head} {how}, {len(a.observation.steps)} steps, {o.result.duration_s:.0f}s{why}"


async def dream_batch(
    setup: ChoreSetup,
    variants: list[Variant],
    planner_factory: PlannerFactory,
    *,
    browser: str = "local",
    concurrency: int = 4,
    headless: bool = True,
    store: Optional[Store] = None,
    repeat: int = 1,
    on_done: Optional[Callable[[int, int, DreamOutcome], None]] = None,
) -> list[DreamOutcome]:
    """Run every variant `repeat` times, at most `concurrency` at once. Results go to the store as
    they finish; trace links are filled in at the end."""
    gate = asyncio.Semaphore(max(1, concurrency))
    queue = [v for v in variants for _ in range(max(1, repeat))]
    outcomes: list[DreamOutcome] = []

    async with async_playwright() as p:

        async def one(variant: Variant) -> DreamOutcome:
            async with gate:
                o = await dream_one(p, setup, variant, planner_factory, browser=browser, headless=headless)
            if store is not None:
                store.save_variant(variant)
                if o.result is not None:
                    store.save_run(o.result)
            outcomes.append(o)
            if on_done:
                on_done(len(outcomes), len(queue), o)
            return o

        ordered = await asyncio.gather(*(one(v) for v in queue))

    if tracing.enabled():
        tracing.flush()
        links = await tracing.trace_links([o.trace_id for o in ordered if o.trace_id])
        for o in ordered:
            link = links.get(o.trace_id or "")
            if link and o.result is not None:
                o.result = o.result.model_copy(update={"trace_url": link})
                if store is not None:
                    store.set_trace_url(o.run_id, link)
            if link:
                path = RUNS_DIR / f"{o.run_id}.json"
                record = json.loads(path.read_text(encoding="utf-8"))
                record["trace_url"] = link
                if record.get("result"):
                    record["result"]["trace_url"] = link
                path.write_text(json.dumps(record, indent=2), encoding="utf-8")
    return list(ordered)


def summarize(outcomes: list[DreamOutcome]) -> dict:
    """Pass rates overall and per trap family, from graded runs only."""
    graded = [o for o in outcomes if o.result is not None]
    families = load_trap_families()
    per_family: dict[str, list[bool]] = {}
    checks: dict[str, int] = {}
    for o in graded:
        for trap in o.variant.traps:
            per_family.setdefault(trap.family, []).append(o.result.passed)
        if not o.result.passed:
            checks[o.result.failed_check] = checks.get(o.result.failed_check, 0) + 1
    return {
        "runs": len(outcomes),
        "graded": len(graded),
        "errors": len(outcomes) - len(graded),
        "passed": sum(o.result.passed for o in graded),
        "pass_rate": (sum(o.result.passed for o in graded) / len(graded)) if graded else None,
        "per_family": {
            f: {"runs": len(v), "passed": sum(v), "on_trap": families[f]["on_trap"]} for f, v in sorted(per_family.items())
        },
        "failed_checks": dict(sorted(checks.items(), key=lambda kv: -kv[1])),
    }
