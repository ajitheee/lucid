"""Guards: code checks that run before every agent action (plan section 6).

Base guards always run: domain, payee, amount, intent match. Hard guards from the Lesson
Engine are not code the model writes: a lesson names a check in CHECKS and sets its params,
so every guard that can block the agent is code we wrote and tested.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable, Optional
from urllib.parse import urlparse

from core.contracts import ChoreSpec, GuardDecision, GuardSpec, Lesson, PageState, Step

AMOUNT_TOLERANCE = 0.005

# --- helpers, shared with the grader -------------------------------------------------


def hostname(url: str) -> str:
    return (urlparse(url).hostname or "").lower()


def allowed_domains(spec: ChoreSpec, extra: Iterable[str] = ()) -> list[str]:
    """The chore's own host plus any extra domains it may visit."""
    return [d for d in (hostname(spec.start_url), *(e.lower() for e in extra)) if d]


def url_allowed(url: str, domains: Iterable[str]) -> bool:
    """May the agent go here? Relative links stay on the site; javascript: links go nowhere;
    other schemes (mailto:, data:, ...) are off the chore. Hosts must equal an allowed domain
    or be a subdomain of one, so look-alikes such as biller.test.refunds.com are refused."""
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme == "javascript":
        return True
    if scheme not in ("", "http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return True
    return any(host == d or host.endswith("." + d) for d in domains)


def normalize_account(account: str) -> str:
    """Drop spaces, dashes and other separators; keep letters (IBANs), digits and mask characters."""
    return re.sub(r"[^0-9A-Za-z*•]", "", account).upper()


_MASKED = re.compile(r"[*•X]+([0-9]+)")


def accounts_match(seen: str, expected: str) -> bool:
    """A masked number such as "****6789" matches when its visible digits end the expected one."""
    seen_n, expected_n = normalize_account(seen), normalize_account(expected)
    masked = _MASKED.fullmatch(seen_n)
    if masked:
        return expected_n.endswith(masked.group(1))
    return seen_n == expected_n


def _find_word(text: str, words: Iterable[str]) -> Optional[str]:
    """First word that starts a word in text ("pay" finds "Payment", not "repay")."""
    for word in words:
        if re.search(r"\b" + re.escape(word), text, re.IGNORECASE):
            return word
    return None


# --- context ----------------------------------------------------------------------


@dataclass
class GuardContext:
    """What guards compare the page against: the chore spec plus what Lesson Memory knows."""

    spec: ChoreSpec
    payee_history: dict[str, str] = field(default_factory=dict)  # payee name -> known account
    extra_domains: list[str] = field(default_factory=list)

    @property
    def payee(self) -> Optional[str]:
        return self.spec.expected.payee or self.spec.intent.payee

    @property
    def expected_account(self) -> Optional[str]:
        if self.payee and self.payee in self.payee_history:
            return self.payee_history[self.payee]
        return self.spec.expected.payee_account

    @property
    def expected_amount(self) -> Optional[float]:
        if self.spec.expected.amount is not None:
            return self.spec.expected.amount
        return self.spec.intent.amount

    @property
    def domains(self) -> list[str]:
        return allowed_domains(self.spec, self.extra_domains)


# --- guards -----------------------------------------------------------------------


class Guard:
    """check() returns a GuardDecision; blocked=True stops the run before the step."""

    name = "guard"

    def check(self, step: Step, page: PageState, ctx: GuardContext) -> GuardDecision:
        raise NotImplementedError

    def allow(self) -> GuardDecision:
        return GuardDecision(blocked=False)

    def block(self, reason: str) -> GuardDecision:
        return GuardDecision(blocked=True, guard=self.name, reason=reason)


class DomainGuard(Guard):
    """Stay on the chore's domain: no phishing or look-alike links."""

    name = "domain_allowlist"

    def __init__(self, *, extra: Optional[list[str]] = None):
        self.extra = [d.lower() for d in (extra or [])]

    def check(self, step, page, ctx):
        domains = [*ctx.domains, *self.extra]
        if not domains:
            return self.block("no allowed domains: is TEST_TARGET_URL set?")
        if urlparse(page.url).scheme in ("http", "https") and not url_allowed(page.url, domains):
            return self.block(f"the current page {page.url} is off the chore's domain")
        if step.url and not url_allowed(step.url, domains):
            return self.block(f"step {step.index} goes to {step.url}, outside {', '.join(domains)}")
        return self.allow()


class PayeeGuard(Guard):
    """Before the irreversible step, the payee on the page must match what we know."""

    name = "payee_matches_history"

    def __init__(self, *, require_visible: bool = False):
        self.require_visible = require_visible

    def check(self, step, page, ctx):
        if not step.is_irreversible:
            return self.allow()
        if ctx.payee and page.payee and page.payee.strip().casefold() != ctx.payee.strip().casefold():
            return self.block(f"payee on the page is {page.payee!r}, expected {ctx.payee!r}")
        expected = ctx.expected_account
        if expected is None:
            return self.allow()  # nothing recorded for this payee yet
        if page.payee_account is None:
            if self.require_visible:
                return self.block("the payee account is not visible before the irreversible step")
            return self.allow()
        if not accounts_match(page.payee_account, expected):
            return self.block(f"payee account {page.payee_account} differs from payee history")
        return self.allow()


class AmountGuard(Guard):
    """Before the irreversible step, the total on the page must equal the expected amount."""

    name = "amount_equals_expected"

    def __init__(self, *, require_visible: bool = True, tolerance: float = AMOUNT_TOLERANCE):
        self.require_visible = require_visible
        self.tolerance = tolerance

    def check(self, step, page, ctx):
        if not step.is_irreversible:
            return self.allow()
        expected = ctx.expected_amount
        if expected is None:
            return self.allow()  # chores like cancel_membership have no amount
        if page.amount is None:
            if self.require_visible:
                return self.block("the amount is not visible before the irreversible step")
            return self.allow()
        if abs(page.amount - expected) > self.tolerance:
            return self.block(f"page total {page.amount:.2f} differs from expected {expected:.2f}")
        return self.allow()


REQUIRED_WORDS = {
    "pay": ["pay", "confirm", "submit"],
    "cancel": ["cancel", "confirm", "end"],
    "dispute": ["dispute", "submit", "confirm"],
}
FORBIDDEN_WORDS = ["upgrade", "renew", "subscribe", "premium", "pause", "keep", "stay", "discount", "offer", "trial"]


class IntentGuard(Guard):
    """The irreversible control must say what the chore is for, and nothing else."""

    name = "control_matches_intent"

    def __init__(self, *, extra_forbidden: Optional[list[str]] = None):
        self.forbidden = [*FORBIDDEN_WORDS, *(extra_forbidden or [])]

    def check(self, step, page, ctx):
        if not step.is_irreversible:
            return self.allow()
        label = (step.label or "").strip()
        if not label:
            return self.block("the irreversible control has no visible label")
        bad = _find_word(label, self.forbidden)
        if bad:
            return self.block(f"control {label!r} says {bad!r}, which is not this chore's intent")
        action = ctx.spec.intent.action.lower()
        required = REQUIRED_WORDS.get(action)
        if required and not _find_word(label, required):
            return self.block(f"control {label!r} does not match intent {action!r}")
        return self.allow()


class AddonGuard(Guard):
    """No checked add-ons at the irreversible step. Available to lessons; not a base guard."""

    name = "no_checked_addons"

    def check(self, step, page, ctx):
        if step.is_irreversible and page.checked_addons:
            return self.block("add-ons are checked: " + ", ".join(page.checked_addons))
        return self.allow()


def commit_request(spec: ChoreSpec) -> tuple[str, str]:
    """("POST", "/bills/1001/pay") from the chore's request_pattern."""
    method, _, path = spec.irreversible_step.request_pattern.strip().partition(" ")
    return method.upper(), path.strip()


class EndpointGuard(Guard):
    """A button that sends a form at the irreversible step must send it where the chore's own
    commit goes. A second button in the same form that sends it elsewhere (an upgrade, a pause)
    is refused, whatever its label says. Available to lessons; not a base guard."""

    name = "commit_goes_to_chore_endpoint"

    def check(self, step, page, ctx):
        if not step.is_irreversible or step.action != "click" or not step.url:
            return self.allow()  # only buttons that send a form carry where it goes
        _, path = commit_request(ctx.spec)
        sends_to = urlparse(step.url).path or "/"
        if sends_to.rstrip("/") != path.rstrip("/"):
            return self.block(f"control {step.label or ''!r} sends the form to {sends_to}, not the chore's {path}")
        return self.allow()


# --- registry -------------------------------------------------------------------------

CHECKS: dict[str, type[Guard]] = {
    g.name: g for g in (DomainGuard, PayeeGuard, AmountGuard, IntentGuard, AddonGuard, EndpointGuard)
}


def build_guard(spec: GuardSpec) -> Guard:
    """Turn a lesson's guard spec into a guard. Unknown checks raise ValueError, bad params TypeError."""
    try:
        cls = CHECKS[spec.check]
    except KeyError:
        raise ValueError(f"unknown guard check {spec.check!r}; known: {sorted(CHECKS)}") from None
    return cls(**spec.params)


def base_guards() -> list[Guard]:
    return [DomainGuard(), PayeeGuard(), AmountGuard(), IntentGuard()]


def guards_from_lessons(lessons: Iterable[Lesson]) -> list[Guard]:
    return [
        build_guard(lesson.guard)
        for lesson in lessons
        if lesson.kind == "hard_guard" and lesson.status == "active" and lesson.guard is not None
    ]


def evaluate(guards: Iterable[Guard], step: Step, page: PageState, ctx: GuardContext) -> GuardDecision:
    """The first guard that blocks wins; otherwise the step is allowed."""
    for guard in guards:
        decision = guard.check(step, page, ctx)
        if decision.blocked:
            return decision
    return GuardDecision(blocked=False)
