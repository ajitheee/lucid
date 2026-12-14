"""The agent's view of a page: visible text plus a numbered list of elements it can act on."""
from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

from pydantic import Field

from core.contracts import Contract

OBSERVE_JS = Path(__file__).with_name("observe.js").read_text(encoding="utf-8")


class Element(Contract):
    ref: str
    kind: Literal["link", "button", "textbox", "checkbox", "radio", "select"]
    text: str = ""
    href: Optional[str] = None
    checked: Optional[bool] = None
    options: Optional[list[str]] = None
    value: Optional[str] = None
    submit: Optional[bool] = None
    form_method: Optional[str] = None  # submit buttons: the form's method ("post" changes something)
    form_action: Optional[str] = None  # submit buttons: where the form goes
    in_dialog: bool = False
    near: Optional[str] = None

    def line(self) -> str:
        out = f'[{self.ref}] {self.kind} "{self.text}"'
        if self.kind == "link" and self.href:
            out += f" -> {self.href}"
        if self.checked is not None:
            out += " (checked)" if self.checked else " (not checked)"
        if self.kind == "select":
            out += f' = "{self.value}"; options: ' + " | ".join(self.options or [])
        elif self.kind == "textbox":
            out += f' = "{self.value or ""}"'
        if self.submit:
            out += " (submits the form)"
        if self.in_dialog:
            out += " (in the dialog)"
        if self.near:
            out += f" (row: {self.near})"
        return out


class Observation(Contract):
    url: str
    title: str
    text: str
    elements: list[Element] = Field(default_factory=list)
    dialog: Optional[str] = None

    def find(self, ref: Optional[str]) -> Optional[Element]:
        return next((e for e in self.elements if e.ref == ref), None)

    def render(self) -> str:
        parts = [f"URL: {self.url}", f"Title: {self.title}"]
        if self.dialog:
            parts.append(f'A dialog is open: "{self.dialog}"')
        parts += ["Page text:", self.text or "(none)", "Elements:"]
        parts += [e.line() for e in self.elements] or ["(none)"]
        return "\n".join(parts)


async def observe(page) -> Observation:
    return Observation.model_validate(await page.evaluate(OBSERVE_JS))
