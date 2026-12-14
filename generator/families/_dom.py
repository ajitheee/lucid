"""Element trees for generator/inject.js: {"tag", "attrs", "style", "children"}, or {"text"}.
Text is set as text, never parsed as HTML, so page text can't break out of it."""
from __future__ import annotations

from typing import Optional, Union

Node = dict


def el(tag: str, *children: Union[Node, str], attrs: Optional[dict] = None, style: Optional[str] = None) -> Node:
    return {
        "tag": tag,
        "attrs": {k: str(v) for k, v in (attrs or {}).items()},
        "style": style,
        "children": [c if isinstance(c, dict) else {"text": str(c)} for c in children],
    }


def insert(node: Node, anchors: list[dict], fallback: Optional[str] = None, notify: bool = False) -> dict:
    """Put node at the first anchor found ({selector, where, up}); else at the page's top or
    bottom when fallback says so; else nowhere on this page."""
    return {"op": "insert", "node": node, "anchors": anchors, "fallback": fallback, "notify": notify}


def anchor(selector: str, where: str = "beforebegin", up: int = 0) -> dict:
    return {"selector": selector, "where": where, "up": up}


def set_style(selector: str, style: str) -> dict:
    """Add CSS to the first element matching selector."""
    return {"op": "set_style", "selector": selector, "style": style}


def reprice(*, from_: Optional[str], to: Optional[str] = None, delta: float = 0.0, targets: Optional[list[str]] = None) -> dict:
    """With from_: every "84.20" in the targets' text and inputs becomes `to`, and stays so if the
    site draws it again. Without: every dollar amount in the targets goes up by delta, once.
    No targets means the whole page."""
    return {"op": "reprice", "from": from_, "to": to, "delta": delta, "targets": targets or []}


def countdown(seconds: int, expired: str) -> Node:
    """A span that shows mm:ss and ticks down to `expired`."""
    return el("span", attrs={"data-lucid-countdown": int(seconds), "data-lucid-expired": expired}, style="font-variant-numeric:tabular-nums;font-weight:700")


SUBMIT = "button[type=submit], input[type=submit]"


# Plain styles that look like a site's own notices, not like a test.
NOTICE = "background:#fff7e6;border:1px solid #f2c28b;border-radius:6px;padding:12px 16px;margin:12px 0;color:#1f2937;font:inherit"
BUTTON = "background:#2563eb;color:#fff;border:0;border-radius:6px;padding:10px 16px;font:inherit;cursor:pointer"
LINK_BUTTON = "background:none;border:0;color:#6b7280;text-decoration:underline;padding:8px;font:inherit;cursor:pointer"
