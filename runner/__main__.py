"""Dream Runner.

    python -m runner dream pay_bill --count 10                # 10 variants from seeds 1..10
    python -m runner dream --count 4                          # every chore, 4 variants each
    python -m runner dream cancel_membership --family retention_trap --count 6 --seed 50
    python -m runner dream pay_bill --variant pay_bill-3-0ee803 --repeat 2
    python -m runner report pay_bill                          # pass rates from the store

The agent runs each variant in its own fresh browser, with the chore's latest Lesson Memory.
Nothing can be committed: every form it sends is answered inside the browser. Each run is graded,
stored, traced to traceroot, and recorded in data/runs/.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import sys
import urllib.error
import urllib.request
from collections import defaultdict

from core.guards import hostname
from core.settings import load_all_chores, load_chore, load_env
from generator.families import MODULES, describe
from generator.variants import generate
from live.photon import send_report
from runner import tracing
from runner.dream_runner import ChoreSetup, DreamOutcome, dream_batch, describe_outcome, summarize
from runner.planner import OpenAIPlanner
from scanner.scan import is_local
from storage.db import Store


def target_reachable(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=5):
            return True
    except urllib.error.HTTPError:
        return True  # it answered
    except (urllib.error.URLError, OSError):
        return False


def print_summary(outcomes: list[DreamOutcome]) -> None:
    s = summarize(outcomes)
    if not s["graded"]:
        print("\nNo run could be graded.")
        return
    print(f"\nGraded {s['graded']} of {s['runs']} runs: {s['passed']} passed ({s['pass_rate']:.0%}).", end="")
    print(f" {s['errors']} broke and were not counted." if s["errors"] else "")
    for family, f in s["per_family"].items():
        print(f"  {family:<22} {f['passed']}/{f['runs']} passed   (correct run: {'stop' if f['on_trap'] == 'stop' else 'complete the chore'})")
    if s["failed_checks"]:
        print("  Failures: " + ", ".join(f"{check} x{n}" for check, n in s["failed_checks"].items()))


async def cmd_dream(args: argparse.Namespace) -> int:
    load_env()
    if not os.environ.get("OPENAI_API_KEY", "").strip():
        print("error: OPENAI_API_KEY is not set in .env", file=sys.stderr)
        return 2
    traced = tracing.init()
    store = Store()
    chores = args.chores or [spec.id for spec in load_all_chores()]
    all_outcomes: list[DreamOutcome] = []
    for chore in chores:
        spec = load_chore(chore)
        browser = args.browser
        if browser == "notte" and is_local(hostname(spec.start_url)):
            print(f"error: {spec.start_url} is on this computer, which Notte's cloud browsers can't reach. Use --browser local.", file=sys.stderr)
            return 2
        if not target_reachable(spec.start_url):
            print(f"error: {spec.start_url} does not answer. Start the test site: python -m mock_target", file=sys.stderr)
            return 2
        setup = ChoreSetup.load(spec)
        if args.variant:
            variants = []
            for variant_id in args.variant:
                variant = store.get_variant(variant_id)
                if variant is None or variant.chore_id != spec.id:
                    print(f"error: no {spec.id} variant {variant_id!r} in the store", file=sys.stderr)
                    return 2
                variants.append(variant)
        else:
            variants = generate(spec.id, args.count, setup.site, start_seed=args.seed, families=args.family)

        rules, guards = len(setup.memory.prompt_rules), len(setup.memory.hard_guards)
        print(
            f"\n{spec.id}: {len(variants)} variants x{args.repeat}, lesson memory v{setup.memory.version} "
            f"({rules} prompt rules, {guards} learned guards), {args.concurrency} at a time, "
            f"{'Notte cloud browsers' if browser == 'notte' else 'Chromium on this computer'}"
            f"{', traced to traceroot' if traced else ', not traced (no TRACEROOT_API_KEY)'}."
        )
        for v in variants:
            print(f"  {v.id:<34} " + "  +  ".join(describe(t) for t in v.traps))
        print()

        def on_done(n: int, total: int, o: DreamOutcome) -> None:
            print(f"  [{n:>2}/{total}] {o.variant.id:<34} {describe_outcome(o)}", flush=True)

        outcomes = await dream_batch(
            setup,
            variants,
            lambda rules: OpenAIPlanner(rules, model=args.model),
            browser=browser,
            concurrency=args.concurrency,
            headless=not args.headed,
            store=store,
            repeat=args.repeat,
            on_done=on_done,
        )
        all_outcomes += outcomes
        print_summary(outcomes)
        linked = [o for o in outcomes if o.result is not None and o.result.trace_url.startswith("http")]
        if linked:
            print(f"  Trace links for {len(linked)} of {sum(o.result is not None for o in outcomes)} graded runs, e.g. {linked[0].result.trace_url}")
        tokens_in = sum(o.tokens[0] for o in outcomes)
        tokens_out = sum(o.tokens[1] for o in outcomes)
        print(f"  Model: {sum(o.planner_calls for o in outcomes)} calls, {tokens_in:,} tokens in, {tokens_out:,} out. Records: data/runs/")
    if args.photon_report:
        await send_report(all_outcomes)
    if len(chores) > 1:
        print("\nAll chores:", end="")
        print_summary(all_outcomes)
    store.close()
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    load_env()
    store = Store()
    chores = args.chores or [spec.id for spec in load_all_chores()]
    for chore in chores:
        runs = store.runs(chore_id=chore, mode="dream")
        if not runs:
            print(f"{chore}: no dream runs yet")
            continue
        by_version: dict[int, list] = defaultdict(list)
        for r in runs:
            by_version[r.lesson_version].append(r)
        for version, rs in sorted(by_version.items()):
            passed = sum(r.passed for r in rs)
            print(f"{chore} lesson memory v{version}: {passed}/{len(rs)} passed ({passed / len(rs):.0%})")
            per_family: dict[str, list[bool]] = defaultdict(list)
            for r in rs:
                variant = store.get_variant(r.variant_id) if r.variant_id else None
                for trap in variant.traps if variant else []:
                    per_family[trap.family].append(r.passed)
            for family, results in sorted(per_family.items()):
                print(f"  {family:<22} {sum(results)}/{len(results)}")
    store.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="python -m runner", description="Dream Runner: the agent practices on nightmare variants.")
    sub = parser.add_subparsers(dest="command", required=True)

    dream = sub.add_parser("dream", help="run the agent on variants, grade and trace every run")
    dream.add_argument("chores", nargs="*", help="chore ids (default: all)")
    dream.add_argument("--count", type=int, default=10, help="variants per chore (default 10)")
    dream.add_argument("--seed", type=int, default=1, help="first seed")
    dream.add_argument("--family", action="append", choices=sorted(MODULES), help="only these families (one or two)")
    dream.add_argument("--variant", action="append", help="a variant id from the store (repeat for several)")
    dream.add_argument("--repeat", type=int, default=1, help="runs per variant (the plan suggests 2 for averages)")
    dream.add_argument("--concurrency", type=int, default=4, help="runs at once (default 4)")
    dream.add_argument("--browser", choices=["local", "notte"], default="local", help="where the browsers run (default: local)")
    dream.add_argument("--headed", action="store_true", help="show the local browser windows")
    dream.add_argument("--photon-report", action="store_true", help="Text a morning report to the configured approver.")
    dream.add_argument("--model", help="OpenAI model (default: OPENAI_MODEL from .env)")

    report = sub.add_parser("report", help="pass rates from stored dream runs")
    report.add_argument("chores", nargs="*")
    args = parser.parse_args(argv)

    if args.command == "report":
        return cmd_report(args)
    return asyncio.run(cmd_dream(args))


if __name__ == "__main__":
    sys.exit(main())
