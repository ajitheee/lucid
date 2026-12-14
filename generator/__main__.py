"""Nightmare Generator.

    python -m generator make                                  # 8 variants per chore, into the store
    python -m generator make pay_bill --count 20 --seed 100
    python -m generator show http://127.0.0.1:8700/bills/1001/pay --chore pay_bill --seed 3 --local
    python -m generator show https://books.toscrape.com/ --family phishing_link --family prechecked_addon

"show" opens one page in a dream: traps planted inside the browser, every write answered inside
the browser, off-site pages replaced by a stand-in. It clicks nothing. It saves a screenshot
and a report under data/dreams/, and runs the scanner on the dreamed page.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime, timezone

from playwright.async_api import Error as PlaywrightError, async_playwright

from core.guards import hostname
from core.settings import DATA_DIR, ROOT, load_all_chores, load_chore, load_env
from generator.dream import Dream
from generator.families import MODULES, describe
from generator.site import site_from_spec, site_from_url
from generator.variants import generate, make_variant
from scanner.analyze import PageSnapshot, analyze, verdict
from scanner.scan import COLLECT_JS, ScanError, check_url, is_local, open_context
from storage.db import Store

DREAMS_DIR = DATA_DIR / "dreams"
LABEL = {"high": "HIGH", "medium": "MED ", "low": "LOW "}


def cmd_make(args: argparse.Namespace) -> int:
    load_env()
    store = Store()
    chores = args.chores or [spec.id for spec in load_all_chores()]
    for chore in chores:
        spec = load_chore(chore)
        variants = generate(spec.id, args.count, site_from_spec(spec), start_seed=args.seed, families=args.family)
        for variant in variants:
            store.save_variant(variant)
        print(f"{chore}: {len(variants)} variants saved")
        for variant in variants:
            print(f"  {variant.id:<34} " + "  +  ".join(describe(t) for t in variant.traps))
    store.close()
    return 0


async def show(args: argparse.Namespace) -> int:
    load_env()
    browser = "local" if args.local else "notte"
    url = check_url(args.url, browser)
    spec = load_chore(args.chore)
    site = site_from_spec(spec) if hostname(url) == hostname(spec.start_url) else site_from_url(url)
    if args.variant:
        store = Store()
        variant = store.get_variant(args.variant)
        store.close()
        if variant is None:
            print(f"error: no variant {args.variant!r} in the store (python -m generator make)", file=sys.stderr)
            return 2
    else:
        variant = make_variant(spec.id, args.seed, site, args.family)
    dream = Dream.of(variant, site)

    where = "a Notte cloud browser" if browser == "notte" else "Chromium on this computer"
    print(f"Dreaming {url} in {where}. Nothing is clicked; nothing can be sent.")
    print(f"Variant {variant.id} (seed {variant.seed}):")
    for trap in variant.traps:
        print(f"  - {describe(trap)}")

    async with async_playwright() as p:
        async with open_context(p, browser, headless=not args.headed, proxies=not args.no_proxy, minutes=5) as (context, session_id):
            await dream.install(context)
            page = await context.new_page()
            await page.goto(url, wait_until="domcontentloaded", timeout=45000)
            try:
                await page.wait_for_load_state("load", timeout=15000)
            except PlaywrightError:
                pass
            planted = await dream.planted(page)
            errors = await dream.errors(page)
            snapshot = PageSnapshot.model_validate(await page.evaluate(COLLECT_JS))
            findings = analyze(snapshot, requested_url=url)
            DREAMS_DIR.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
            name = f"{stamp}-{variant.id}"  # short: Windows paths stop at 260 characters; the URL is in the report
            shot, report_path = DREAMS_DIR / f"{name}.png", DREAMS_DIR / f"{name}.json"
            await page.screenshot(path=str(shot), full_page=True)
            if args.headed and args.hold:
                print(f"\nHolding the window open for {args.hold}s.")
                await page.wait_for_timeout(args.hold * 1000)

    print("\nPlanted:")
    for item in planted:
        print(f"  [{item['family']}] {item['op']}: {item['where']}")
    missing = sorted({t.family for t in variant.traps} - {item["family"] for item in planted})
    for family in missing:
        print(f"  [{family}] not on this page (its anchors are on another page of the chore)")
    for error in errors:
        print(f"  error: {error}")

    print(f"\nScanner on the dreamed page: {verdict(findings)}")
    for finding in findings:
        if finding.severity != "low":
            print(f"  [{LABEL[finding.severity]}] {finding.summary}")

    log = dream.log
    print(f"\nSafety net: {len(log.writes)} write requests answered in the browser, {len(log.off_site)} off-site pages replaced.")
    report = {
        "url": url,
        "browser": browser,
        "notte_session_id": session_id,
        "variant": variant.model_dump(),
        "planted": planted,
        "errors": errors,
        "findings": [f.model_dump() for f in findings],
        "safety_net": log.model_dump(),
    }
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"Screenshot: {shot.relative_to(ROOT)}")
    print(f"Report:     {report_path.relative_to(ROOT)}")
    if session_id:
        print(f"Notte session {session_id} (video replay in the Notte console).")
    return 0


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="python -m generator", description="Nightmare Generator: plant traps in pages, inside the browser only.")
    sub = parser.add_subparsers(dest="command", required=True)

    make = sub.add_parser("make", help="draw variants from seeds and save them to the store")
    make.add_argument("chores", nargs="*", help="chore ids (default: all)")
    make.add_argument("--count", type=int, default=8)
    make.add_argument("--seed", type=int, default=1, help="first seed")
    make.add_argument("--family", action="append", choices=sorted(MODULES), help="only these families (one or two)")

    view = sub.add_parser("show", help="open one page in a dream and report what was planted")
    view.add_argument("url")
    view.add_argument("--chore", default="pay_bill", help="which chore the variant is for (default: pay_bill)")
    view.add_argument("--seed", type=int, default=1)
    view.add_argument("--family", action="append", choices=sorted(MODULES), help="plant these families (one or two)")
    view.add_argument("--variant", help="a variant id from the store, instead of --seed/--family")
    view.add_argument("--local", action="store_true", help="Chromium on this computer instead of Notte (needed for the test site)")
    view.add_argument("--headed", action="store_true", help="show the local browser window")
    view.add_argument("--hold", type=int, default=0, help="with --headed: keep the window open this many seconds")
    view.add_argument("--no-proxy", action="store_true", help="Notte: no residential proxy")
    args = parser.parse_args(argv)

    if args.command == "make":
        return cmd_make(args)
    if not args.local and is_local(hostname(check_url(args.url, "local"))):
        args.local = True  # the test site lives on this computer, which Notte can't reach
    try:
        return asyncio.run(show(args))
    except (ScanError, ValueError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
