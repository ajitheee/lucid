"""CLI entry point for live chore runs: python -m live run <chore> --approver console|file --headed."""
from __future__ import annotations

import argparse
import asyncio
import sys

from core.settings import load_chore, load_env, require_env
from live.approvals import ConsoleApprover, FileApprover
from live.execute import run_live
from live.photon import PhotonApprover
from runner import tracing
from storage.db import Store


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m live", description="Run a live Lucid chore with user approval.")
    sub = parser.add_subparsers(dest="command", required=True)

    run_p = sub.add_parser("run", help="Execute one chore live on the target site.")
    run_p.add_argument("chore", choices=["pay_bill", "cancel_membership", "dispute_charge"], help="Chore id to run.")
    run_p.add_argument(
        "--approver",
        choices=["console", "file", "photon"],
        default="console",
        help="How to ask for approval before the irreversible step.",
    )
    run_p.add_argument("--headed", action="store_true", help="Show the browser window while running.")
    return parser


async def _main(args: argparse.Namespace) -> int:
    load_env()
    require_env("OPENAI_API_KEY")
    tracing.init()

    spec = load_chore(args.chore)
    approver = {"console": ConsoleApprover, "file": FileApprover, "photon": PhotonApprover}[args.approver]()
    if args.approver == "file":
        print("Waiting for approval in the dashboard (Approvals tab) when the agent reaches the final step...")
    store = Store()
    try:
        outcome = await run_live(spec, approver, headless=not args.headed, store=store)
    finally:
        store.close()

    print(f"\n=== Lucid Live Run ({outcome.run_id}) ===")
    for turn in outcome.turns:
        elem = f" -> {turn.element}" if turn.element else ""
        thought = f" ({turn.thought})" if turn.thought else ""
        guard = f" [BLOCKED by {turn.guard.guard}: {turn.guard.reason}]" if turn.guard and turn.guard.blocked else ""
        err = f" [ERROR: {turn.error}]" if turn.error else ""
        print(f"Step {turn.index} [{turn.action}]{elem}{thought}{guard}{err}")

    if outcome.request is not None:
        print(f"\nApproval request: {outcome.request.message()}")
        print(f"Approved: {outcome.approved}")

    if outcome.blocked:
        print(f"\nBlocked writes ({len(outcome.blocked)}):")
        for item in outcome.blocked:
            print(f"  - {item['method']} {item['path']} ({item['reason']})")

    print(f"\nEnded: {outcome.ended}")
    if outcome.error:
        print(f"Error: {outcome.error}")
    if outcome.result is not None:
        print(f"Trace: {outcome.result.trace_url}")
        print(f"Passed: {outcome.result.passed}" + (f" ({outcome.result.failed_check})" if outcome.result.failed_check else ""))
    if outcome.proof_dir is not None:
        print(f"Proof folder: {outcome.proof_dir}")

    return 0 if outcome.ended in ("committed", "declined") else 1


def main() -> None:
    sys.stdout.reconfigure(errors="replace")
    parser = _build_parser()
    args = parser.parse_args()
    if args.command == "run":
        sys.exit(asyncio.run(_main(args)))


if __name__ == "__main__":
    main()
