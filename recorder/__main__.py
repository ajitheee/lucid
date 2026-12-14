"""python -m recorder [chore ...] [--headed] [--no-seed]

Records the clean path of each chore on the test target (TEST_TARGET_URL), saves it to
recorder/recordings/<chore>.json and seeds payee history in Lesson Memory.
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from core.settings import ROOT, load_all_chores, load_chore, load_env
from lessons.memory_store import MemoryStore
from recorder.record_clean_path import RecordingError, load_script, record, save, seed_memory


async def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m recorder", description="Record clean paths on the test target.")
    parser.add_argument("chores", nargs="*", help="chore ids (default: all)")
    parser.add_argument("--headed", action="store_true", help="show the browser while recording")
    parser.add_argument("--no-seed", action="store_true", help="do not write payee history to Lesson Memory")
    args = parser.parse_args(argv)

    load_env()
    store = MemoryStore()
    specs = [load_chore(c) for c in args.chores] if args.chores else load_all_chores()
    failures = 0
    for spec in specs:
        print(f"\n{spec.id}  ({spec.start_url})")
        try:
            path = await record(
                spec,
                load_script(spec.id),
                payee_history=store.latest(spec.id).payee_history,
                headless=not args.headed,
            )
            saved_to = save(path)
            memory = None if args.no_seed else seed_memory(path, store)
        except (RecordingError, FileNotFoundError) as e:
            failures += 1
            print(f"  FAILED: {e}")
            continue
        c = path.commit
        amount = f"{c.amount:.2f}" if c.amount is not None else "-"
        print(f"  steps:        {len(path.steps)} in {path.duration_s}s")
        print(f"  commit:       {path.commit_request.method} {path.commit_request.url}  (step {c.step_index})")
        print(f"  committed:    {c.payee or '-'} | account {c.payee_account or '-'} | {amount} | {c.outcome}")
        print(f"  confirmation: {path.confirmation}")
        print("  grader:       pass")
        print(f"  saved:        {saved_to.relative_to(ROOT)}")
        print(f"  memory:       {f'v{memory.version}' if memory else 'unchanged'}")
    print(f"\n{len(specs) - failures} of {len(specs)} chores recorded.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
