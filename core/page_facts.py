"""Read PageState from a live page with per-chore CSS selectors.

Shared by the recorder, the dream runner and the live executor, so guards always decide on
facts read the same way. Takes any Playwright async Page; does not import Playwright itself.
"""
from __future__ import annotations

import re
from typing import Any, Optional

from core.contracts import PageState

FACT_FIELDS = {"payee", "payee_account", "amount", "checked_addons"}
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")


def parse_money(text: str) -> Optional[float]:
    """"$1,234.56" -> 1234.56. None when the text holds no number."""
    match = _NUMBER.search(text.replace(",", ""))
    return float(match.group()) if match else None


def _clean(text: str) -> str:
    return " ".join(text.split())


async def read_facts(page: Any, selectors: dict[str, str]) -> PageState:
    """Facts for the page as it is now. A selector that matches nothing leaves its fact empty."""
    facts: dict[str, Any] = {"url": page.url}
    for field, selector in selectors.items():
        locator = page.locator(selector)
        if field == "checked_addons":
            boxes = await locator.all()
            facts[field] = [
                _clean(await box.evaluate("e => (e.closest('label') || {}).innerText || e.value || ''"))
                for box in boxes
            ]
            continue
        if await locator.count() == 0:
            continue
        text = _clean(await locator.first.inner_text())
        facts[field] = parse_money(text) if field == "amount" else (text or None)
    return PageState(**facts)
