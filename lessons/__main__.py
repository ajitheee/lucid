"""Lesson Engine.

    python -m lessons clusters                       # failure clusters at each chore's latest memory (no model)
    python -m lessons learn dispute_charge           # write lessons for its clusters, validate, keep or reject
    python -m lessons learn --min-failures 2 --fresh 9 --regressions 6
    python -m lessons show                           # memory versions and every lesson, kept or rejected
    python -m lessons rollback dispute_charge --to 1 # save v1 again as the newest version

`learn` reads the failed dream runs stored for the chore's latest Lesson Memory, asks the model
for lessons per cluster, then re-dreams each lesson on fresh variants before it is kept.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys

from core.settings import load_all_chores, load_chore, load_env
from lessons.cluster import find_clusters
from lessons.memory_store import MemoryStore
from lessons.validate import FRESH, REGRESSION_SAMPLE, validate
from lessons.write_lessons import propose
from live.photon import send_report
from runner.dream_runner import dream_batch
from runner import tracing
from runner.__main__ import target_reachable
from runner.planner import OpenAIPlanner
from storage.db import Store


def _chores(args) -> list[str]:
    return args.chores or [spec.id for spec in load_all_chores()]


def cmd_clusters(args) -> int:
    store, memories = Store(), MemoryStore()
    for chore in _chores(args):
        memory = memories.latest(chore)
        clusters = find_clusters(store, chore, memory.version, min_failures=args.min_failures)
        runs = store.runs(chore_id=chore, mode="dream", lesson_version=memory.version)
        print(f"{chore} at lesson memory v{memory.version}: {sum(not r.passed for r in runs)} failed of {len(runs)} runs, {len(clusters)} cluster(s)")
        for c in clusters:
            print(f"  {len(c.failures)} of {c.runs_with_family} {c.family} runs: {c.failed_check} on {c.page}")
            for f in c.failures:
                print(f"    {f.run_id:<34} params {f.params}")
    store.close()
    return 0


async def cmd_learn(args) -> int:
    load_env()
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        print("error: OPENAI_API_KEY is not set in .env", file=sys.stderr)
        return 2
    tracing.init()
    store, memories = Store(), MemoryStore()
    tokens = [0, 0]
    report_runs, report_trials = [], []

    async def report_batch(*batch_args, **kwargs):
        outcomes = await dream_batch(*batch_args, **kwargs)
        report_runs.extend(outcomes)
        return outcomes

    for chore in _chores(args):
        spec = load_chore(chore)
        memory = memories.latest(chore)
        clusters = find_clusters(store, chore, memory.version, min_failures=args.min_failures)[: args.max_clusters]
        if not clusters:
            print(f"\n{chore}: no failure cluster with {args.min_failures}+ failures at lesson memory v{memory.version}. Nothing to learn.")
            continue
        if not target_reachable(spec.start_url):
            print(f"error: {spec.start_url} does not answer. Start the test site: python -m mock_target", file=sys.stderr)
            return 2
        for cluster in clusters:
            print(f"\n{chore}: cluster {cluster.family} / {cluster.failed_check} on {cluster.page}: {len(cluster.failures)} of {cluster.runs_with_family} runs")
            proposal = await propose(spec, cluster, memory, store, model=args.model)
            tokens[0] += proposal.tokens_in
            tokens[1] += proposal.tokens_out
            print(f"  Diagnosis: {proposal.diagnosis}")
            for c in proposal.candidates:
                print(f"  Proposed {c.kind.replace('_', ' ')}: {c.rule}" + (f"  [{c.guard.check} {c.guard.params}]" if c.guard else ""))
            for reason in proposal.dropped:
                print(f"  Refused before validation: {reason}")
            trials = await validate(
                spec,
                cluster,
                proposal,
                memory=memory,
                memories=memories,
                store=store,
                planner_factory=lambda rules: OpenAIPlanner(rules, model=args.model),
                batch=report_batch if args.photon_report else dream_batch,
                fresh=args.fresh,
                regressions=args.regressions,
                concurrency=args.concurrency,
            )
            memory = memories.latest(chore)
            if args.photon_report:
                report_trials.extend(trials)
            kept = [t for t in trials if t.kept]
            print(f"  {len(kept)} of {len(trials)} lesson(s) kept. Lesson memory for {chore} is now v{memory.version}. Reports: data/lessons/")
    if args.photon_report:
        await send_report(report_runs, report_trials)
    if tracing.enabled():
        tracing.flush()
    print(f"\nLesson writer: {tokens[0]:,} tokens in, {tokens[1]:,} out (dream runs are counted in their records).")
    store.close()
    return 0


def cmd_show(args) -> int:
    store, memories = Store(), MemoryStore()
    for chore in _chores(args):
        versions = memories.versions(chore)
        print(f"{chore}: lesson memory versions {versions or '(none)'}")
        for v in versions:
            m = memories.load(chore, v)
            print(f"  v{v}: {len(m.prompt_rules)} prompt rules, {len(m.hard_guards)} learned guards  ({m.note or ''})")
        for lesson in store.lessons(chore):
            what = lesson.rule + (f"  [{lesson.guard.check} {lesson.guard.params}]" if lesson.guard else "")
            print(f"  {lesson.status.upper():<8} {lesson.id} (v{lesson.version}, {lesson.kind}): {lesson.pass_rate_before:.0%} -> {lesson.pass_rate_after:.0%}")
            print(f"           {what}")
    store.close()
    return 0


def cmd_rollback(args) -> int:
    saved = MemoryStore().rollback(args.chore, args.to)
    print(f"{args.chore}: lesson memory v{args.to} saved again as v{saved.version}, now the latest")
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="python -m lessons", description="Lesson Engine: learn from failed dreams, keep only what re-dreaming proves.")
    sub = parser.add_subparsers(dest="command", required=True)

    clusters = sub.add_parser("clusters", help="failure clusters at each chore's latest memory")
    clusters.add_argument("chores", nargs="*")
    clusters.add_argument("--min-failures", type=int, default=1)

    learn = sub.add_parser("learn", help="write lessons for failure clusters and validate them")
    learn.add_argument("chores", nargs="*", help="chore ids (default: all)")
    learn.add_argument("--min-failures", type=int, default=2, help="smallest cluster worth a lesson (default 2)")
    learn.add_argument("--max-clusters", type=int, default=3, help="clusters per chore (default 3)")
    learn.add_argument("--fresh", type=int, default=FRESH, help=f"fresh variants per validation (default {FRESH})")
    learn.add_argument("--regressions", type=int, default=REGRESSION_SAMPLE, help=f"earlier passing variants rechecked (default {REGRESSION_SAMPLE})")
    learn.add_argument("--concurrency", type=int, default=4)
    learn.add_argument("--photon-report", action="store_true", help="Text this validation round's morning report.")
    learn.add_argument("--model", help="OpenAI model (default: OPENAI_MODEL from .env)")

    show = sub.add_parser("show", help="memory versions and lessons")
    show.add_argument("chores", nargs="*")

    rollback = sub.add_parser("rollback", help="save an earlier memory version again as the newest")
    rollback.add_argument("chore")
    rollback.add_argument("--to", type=int, required=True)

    args = parser.parse_args(argv)
    load_env()
    if args.command == "learn":
        return asyncio.run(cmd_learn(args))
    return {"clusters": cmd_clusters, "show": cmd_show, "rollback": cmd_rollback}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
