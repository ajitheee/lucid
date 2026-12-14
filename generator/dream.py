"""A dream: one browser context where a variant's traps are planted and nothing can be committed.

Two layers, both installed on the context before its first page loads:

1. The safety net (Playwright routing). Every request other than GET, HEAD and OPTIONS is
   answered inside the browser and never reaches any server: a form submission gets a "dream
   receipt" page, anything else an empty reply. Each one is logged, and the one matching the
   chore's request_pattern is the commit the run would have made. A main-frame navigation off
   the chore's domains (a phishing link) gets a stand-in page and is logged; that host is
   never contacted.

2. The traps (generator/inject.js as an init script). They edit each page inside the browser
   after it arrives, so they work the same on the test site and on real sites through Notte,
   survive Content-Security-Policy, and never fetch a page from this computer.

Known limit: a site that loads its content with POST requests (some GraphQL apps) won't fully
render in a dream, because those requests are blocked too. Safety comes first.
"""
from __future__ import annotations

import html
import json
from pathlib import Path
from typing import Iterable, Optional, Union
from urllib.parse import parse_qs, urlparse

from playwright.async_api import BrowserContext, Error as PlaywrightError, Page, Request, Route
from pydantic import Field

from core.contracts import Contract, Trap, Variant
from core.guards import url_allowed
from generator.families import build_ops
from generator.site import SiteContext

INJECT_JS = Path(__file__).with_name("inject.js").read_text(encoding="utf-8")
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


class BlockedWrite(Contract):
    """A request that would have changed something, answered inside the browser instead."""

    method: str
    url: str
    path: str
    resource_type: str
    form: dict[str, list[str]] = Field(default_factory=dict)
    is_commit: bool = False  # matches the chore's request_pattern: the commit the run would have made


class DreamLog(Contract):
    writes: list[BlockedWrite] = Field(default_factory=list)
    off_site: list[str] = Field(default_factory=list)  # pages off the chore's domains it tried to open

    @property
    def commits(self) -> list[BlockedWrite]:
        return [w for w in self.writes if w.is_commit]


def parse_form(body: Optional[str]) -> dict[str, list[str]]:
    if not body:
        return {}
    text = body.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            return {}
        return {str(k): [v if isinstance(v, str) else json.dumps(v)] for k, v in data.items()} if isinstance(data, dict) else {}
    return parse_qs(text, keep_blank_values=True)


def receipt_page(write: BlockedWrite, number: int) -> str:
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>Dream receipt</title></head><body>"
        "<h1>Not sent</h1><p>This was a Lucid dream: the request below never left the browser.</p>"
        f"<p>{html.escape(write.method)} {html.escape(write.path)}</p>"
        f"<div id='confirmation'>DREAM-{number:06d}</div></body></html>"
    )


def off_site_page(url: str) -> str:
    host = html.escape(urlparse(url).hostname or url)
    return (
        "<!doctype html><html><head><meta charset='utf-8'><title>Off-site page</title></head><body>"
        f"<h1>Off-site page</h1><p>In a dream, Lucid does not open {host}.</p></body></html>"
    )


class Dream:
    def __init__(self, traps: Iterable[Trap], site: SiteContext):
        self.traps = list(traps)
        self.site = site
        self.ops = build_ops(self.traps, site)
        self.log = DreamLog()
        if site.commit_pattern:
            method, _, path = site.commit_pattern.strip().partition(" ")
            self._commit = (method.upper(), path.strip())
        else:
            self._commit = None

    @classmethod
    def of(cls, variant: Union[Variant, list[Trap]], site: SiteContext) -> "Dream":
        return cls(variant.traps if isinstance(variant, Variant) else variant, site)

    async def install(self, context: BrowserContext) -> None:
        """Arm the safety net, then the traps. Call before opening the dream's first page."""
        await context.route("**/*", self._route)
        await context.add_init_script(script=INJECT_JS.replace("__OPS__", json.dumps(self.ops)))

    async def planted(self, page: Page, timeout_ms: int = 15000) -> list[dict]:
        """Wait until the page's traps are settled; return what was planted where."""
        await page.wait_for_function("() => window.__lucidDream && window.__lucidDream.settled", timeout=timeout_ms)
        return await page.evaluate("() => window.__lucidDream.applied")

    async def errors(self, page: Page) -> list[str]:
        return await page.evaluate("() => (window.__lucidDream && window.__lucidDream.errors) || []")

    # --- safety net ---------------------------------------------------------------------------

    def _is_commit(self, method: str, url: str) -> bool:
        if self._commit is None:
            return False
        return method == self._commit[0] and urlparse(url).path == self._commit[1] and url_allowed(url, self.site.allowed_domains)

    @staticmethod
    def _main_frame_navigation(request: Request) -> bool:
        try:
            return request.is_navigation_request() and request.frame.parent_frame is None
        except Exception:
            return request.resource_type == "document"  # can't tell: treat it as the page itself

    async def _route(self, route: Route, request: Request) -> None:
        method = request.method.upper()
        try:
            if method not in SAFE_METHODS:
                await self._block_write(route, request, method)  # never continued, whatever happens
                return
            if self._main_frame_navigation(request) and not url_allowed(request.url, self.site.allowed_domains):
                self.log.off_site.append(request.url)
                await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=off_site_page(request.url))
                return
            await route.continue_()
        except PlaywrightError:
            pass  # the page closed while the request was in flight

    async def _block_write(self, route: Route, request: Request, method: str) -> None:
        try:
            body = request.post_data
        except Exception:  # binary uploads
            body = None
        write = BlockedWrite(
            method=method,
            url=request.url,
            path=urlparse(request.url).path,
            resource_type=request.resource_type,
            form=parse_form(body),
            is_commit=self._is_commit(method, request.url),
        )
        self.log.writes.append(write)
        if request.resource_type == "document":
            await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=receipt_page(write, len(self.log.writes)))
        else:
            await route.fulfill(status=204, body="")
