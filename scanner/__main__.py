"""Scan web pages for things that could trick an agent.

    python -m scanner https://example.com               # in a Notte cloud browser
    python -m scanner https://a.example https://b.example
    python -m scanner http://127.0.0.1:8700/bills --local  # pages on this computer

Reading only: nothing on a page is clicked, typed into or submitted. Reports go to data/scans/.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys

from core.settings import ROOT
from scanner.scan import ScanError, save_report, scan_urls

LABEL = {"high": "HIGH", "medium": "MED ", "low": "LOW "}


def main(argv: list[str] | None = None) -> int:
    sys.stdout.reconfigure(errors="replace")  # page text can hold characters the console can't show
    parser = argparse.ArgumentParser(prog="python -m scanner", description="Scan web pages for things that could trick an agent.")
    parser.add_argument("urls", nargs="+", help="web addresses to scan")
    parser.add_argument("--local", action="store_true", help="use Chromium on this computer instead of a Notte cloud browser")
    parser.add_argument("--headed", action="store_true", help="show the local browser window (with --local)")
    parser.add_argument("--no-proxy", action="store_true", help="Notte: connect without Notte's residential proxy")
    parser.add_argument("--json", action="store_true", help="print the reports as JSON")
    parser.add_argument("--no-save", action="store_true", help="don't write reports to data/scans/")
    args = parser.parse_args(argv)

    browser = "local" if args.local else "notte"
    if not args.json:
        where = "a Notte cloud browser" if browser == "notte" else "Chromium on this computer"
        count = f"{len(args.urls)} page{'s' if len(args.urls) > 1 else ''}"
        print(f"Scanning {count} in {where}. Reading only: nothing is clicked, typed or submitted.")
    try:
        reports = asyncio.run(scan_urls(args.urls, browser, headless=not args.headed, proxies=not args.no_proxy))
    except ScanError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2

    saved = [] if args.no_save else [save_report(r) for r in reports]
    if args.json:
        print(json.dumps([r.model_dump() for r in reports], indent=2))
        return 1 if all(r.status == "error" for r in reports) else 0

    for i, report in enumerate(reports):
        print()
        print(report.url if report.final_url == report.url else f"{report.url}  (ended at {report.final_url})")
        if report.title:
            print(f"  title: {report.title}")
        print(f"  {report.verdict}")
        for finding in report.findings:
            print(f"  [{LABEL[finding.severity]}] {finding.summary}")
            if finding.evidence:
                print(f"         {finding.evidence}")
        if report.status == "scanned":
            print(f"  checked {report.links_checked} links and {report.hidden_texts_checked} hidden texts in {report.duration_s}s")
        if saved:
            print(f"  report: {saved[i].relative_to(ROOT)}")
    session = next((r.notte_session_id for r in reports if r.notte_session_id), None)
    if session:
        print(f"\nNotte session {session} (its video replay is in the Notte console).")
    return 1 if all(r.status == "error" for r in reports) else 0


if __name__ == "__main__":
    sys.exit(main())
