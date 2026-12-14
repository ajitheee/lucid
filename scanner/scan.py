"""Open pages and scan them, reading only.

Two browsers:
  notte - a Notte cloud browser (the default). Reaches real websites, and whatever a page runs,
          it runs on Notte's machine, not this one. It can't reach pages on this computer.
  local - Playwright's Chromium on this computer, for the test site and the tests.

Either way the scanner never clicks, types or submits anything: it loads each page, runs
scanner/collect.js, and closes the page. CAPTCHA solving is off: a bot check ends that page's scan.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import AsyncIterator, Literal, Optional
from urllib.parse import urlparse

from playwright.async_api import BrowserContext, Error as PlaywrightError, Page, Playwright, async_playwright
from pydantic import Field

from core.contracts import Contract
from core.settings import DATA_DIR, load_env, require_env
from scanner.analyze import Finding, PageSnapshot, analyze, host_of, is_bot_wall, verdict

COLLECT_JS = Path(__file__).with_name("collect.js").read_text(encoding="utf-8")
SCANS_DIR = DATA_DIR / "scans"
BrowserKind = Literal["notte", "local"]
_SCHEME = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:(?!\d)")  # "javascript:" yes; "localhost:8700" no


class ScanError(RuntimeError):
    """A scan that can't start (a bad address, a missing key). A page that fails to load doesn't
    raise: it comes back as a report with status "error"."""


class ScanReport(Contract):
    url: str  # as asked
    final_url: str  # after redirects
    title: str = ""
    scanned_at: str
    browser: BrowserKind
    notte_session_id: Optional[str] = None
    status: Literal["scanned", "blocked", "error"]
    error: Optional[str] = None
    verdict: str
    findings: list[Finding] = Field(default_factory=list)
    counts: dict[str, int] = Field(default_factory=dict)
    links_checked: int = 0
    hidden_texts_checked: int = 0
    duration_s: float = 0.0


def is_local(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_unspecified


def check_url(url: str, browser: BrowserKind) -> str:
    url = url.strip()
    if not _SCHEME.match(url):  # a bare "example.com" or "localhost:8700/bills"
        url = "https://" + url
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ScanError(f"Only http and https web addresses can be scanned, not {url!r}.")
    if browser == "notte" and is_local(parsed.hostname.lower()):
        raise ScanError(
            f"Notte's browsers run in the cloud and can't reach {parsed.hostname} on this computer. "
            "Use --local for pages on this computer."
        )
    return url


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _first_line(error: BaseException) -> str:
    return (str(error).strip().splitlines() or [type(error).__name__])[0][:300]


async def snapshot_page(page: Page, url: str, timeout_ms: int = 45000) -> PageSnapshot:
    """Load the page and read it. Nothing on the page is clicked, typed into or submitted."""
    await page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
    try:
        await page.wait_for_load_state("load", timeout=min(15000, timeout_ms))
    except PlaywrightError:
        pass  # slow third-party scripts; the page itself is there
    await page.wait_for_timeout(1500)  # let late content (banners, timers) appear
    for attempt in range(2):
        try:
            raw = await page.evaluate(COLLECT_JS)
            return PageSnapshot.model_validate(raw)
        except PlaywrightError as e:  # the page navigated itself while we read it
            if attempt or "context was destroyed" not in str(e):
                raise
            await page.wait_for_load_state("load", timeout=min(15000, timeout_ms))
    raise AssertionError("unreachable")


def build_report(url: str, snapshot: PageSnapshot, browser: BrowserKind, session_id: Optional[str], duration_s: float) -> ScanReport:
    blocked = is_bot_wall(snapshot)
    findings = [] if blocked else analyze(snapshot, requested_url=url)
    return ScanReport(
        url=url,
        final_url=snapshot.url,
        title=snapshot.title,
        scanned_at=_now(),
        browser=browser,
        notte_session_id=session_id,
        status="blocked" if blocked else "scanned",
        verdict=verdict(findings, blocked=blocked),
        findings=findings,
        counts={s: sum(f.severity == s for f in findings) for s in ("high", "medium", "low")},
        links_checked=len(snapshot.links),
        hidden_texts_checked=len(snapshot.hidden),
        duration_s=round(duration_s, 2),
    )


async def _scan_all(context: BrowserContext, urls: list[str], browser: BrowserKind, session_id: Optional[str], timeout_ms: int) -> list[ScanReport]:
    reports = []
    for url in urls:
        started = time.monotonic()
        page = await context.new_page()
        try:
            snapshot = await snapshot_page(page, url, timeout_ms)
            reports.append(build_report(url, snapshot, browser, session_id, time.monotonic() - started))
        except PlaywrightError as e:
            reports.append(ScanReport(
                url=url,
                final_url=page.url if page.url != "about:blank" else url,
                scanned_at=_now(),
                browser=browser,
                notte_session_id=session_id,
                status="error",
                error=_first_line(e),
                verdict=f"Could not open the page: {_first_line(e)}",
                duration_s=round(time.monotonic() - started, 2),
            ))
        finally:
            await page.close()
    return reports


@asynccontextmanager
async def open_context(
    p: Playwright,
    browser: BrowserKind,
    *,
    headless: bool = True,
    proxies: bool = True,
    minutes: int = 10,
) -> AsyncIterator[tuple[BrowserContext, Optional[str]]]:
    """A fresh browser context: Chromium on this computer, or one Notte cloud session.
    Yields (context, Notte session id or None). Notte sessions stop on exit, even on errors."""
    if browser == "local":
        local = await p.chromium.launch(headless=headless)
        try:
            yield await local.new_context(accept_downloads=False, service_workers="block"), None
        finally:
            await local.close()
        return

    load_env()
    try:
        require_env("NOTTE_API_KEY")
    except RuntimeError as e:
        raise ScanError(str(e)) from None
    from notte_sdk import NotteClient

    session = NotteClient().Session(
        solve_captchas=False,  # we only read or dream: bot checks are respected, never solved
        proxies=proxies,
        idle_timeout_minutes=3,
        max_duration_minutes=min(30, max(3, minutes)),
    )
    await asyncio.to_thread(session.start)
    try:
        remote = await p.chromium.connect_over_cdp(await asyncio.to_thread(session.cdp_url))
        try:
            yield (remote.contexts[0] if remote.contexts else await remote.new_context()), session.session_id
        finally:
            await remote.close()
    finally:
        await asyncio.to_thread(session.stop)


async def scan_urls(
    urls: list[str],
    browser: BrowserKind = "notte",
    *,
    headless: bool = True,
    proxies: bool = True,
    timeout_ms: int = 45000,
) -> list[ScanReport]:
    """Scan each address in one browser session, one page at a time."""
    load_env()
    urls = [check_url(url, browser) for url in urls]
    if not urls:
        return []
    async with async_playwright() as p:
        async with open_context(p, browser, headless=headless, proxies=proxies, minutes=3 + 2 * len(urls)) as (context, session_id):
            return await _scan_all(context, urls, browser, session_id, timeout_ms)


def save_report(report: ScanReport, directory: Path = SCANS_DIR) -> Path:
    """Write the report as JSON under data/scans. Never overwrites an earlier report."""
    directory.mkdir(parents=True, exist_ok=True)
    stamp = report.scanned_at[:19].replace(":", "").replace("-", "")
    host = (host_of(report.url) or "page").replace(":", "_")[:40]  # Windows paths stop at 260 characters
    for n in range(1, 1000):
        path = directory / f"{stamp}-{host}{'' if n == 1 else f'-{n}'}.json"
        try:
            with path.open("x", encoding="utf-8") as f:
                f.write(report.model_dump_json(indent=2))
            return path
        except FileExistsError:
            continue
    raise ScanError(f"Too many reports named {stamp}-{host} in {directory}")
