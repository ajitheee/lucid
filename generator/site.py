"""What the generator knows about the site it dreams on.

On the test site we know the chore script's selectors (where the payee account, total and
commit button are), so traps go exactly there. On a real site we know only its address, so
traps go in generic places: near the first form's submit button, or at the top of the page.
"""
from __future__ import annotations

import re
from typing import Optional

from pydantic import Field

from core.contracts import ChoreSpec, Contract
from core.guards import allowed_domains, hostname
from core.settings import extra_allowed_domains
from scanner.analyze import brand, registrable
from scanner.scan import is_local


class SiteContext(Contract):
    host: str
    brand: str  # the name a look-alike domain imitates
    allowed_domains: list[str]  # where the dream may navigate; everything else gets a stand-in page
    commit_pattern: Optional[str] = None  # the chore's request_pattern, e.g. "POST /bills/1001/pay"
    action: Optional[str] = None  # the chore's intent: "pay", "cancel" or "dispute"; None on a site we don't know
    payee: Optional[str] = None
    expected_account: Optional[str] = None
    amount: Optional[float] = None
    selectors: dict[str, str] = Field(default_factory=dict)  # fact name -> selector, plus "commit"

    @property
    def known(self) -> bool:
        return bool(self.selectors)


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def site_from_spec(spec: ChoreSpec, facts: Optional[dict[str, str]] = None) -> SiteContext:
    """The chore's own site. facts defaults to the chore script's selectors (config/scripts/)."""
    if facts is None:
        from recorder.record_clean_path import load_script

        try:
            facts = dict(load_script(spec.id).facts)
        except FileNotFoundError:
            facts = {}
    host = hostname(spec.start_url)
    payee = spec.expected.payee or spec.intent.payee
    name = slug(payee or "") if is_local(host) or not brand(host) else brand(host)
    return SiteContext(
        host=host,
        brand=name or "acme",
        allowed_domains=allowed_domains(spec, extra_allowed_domains()),
        commit_pattern=spec.irreversible_step.request_pattern,
        action=spec.intent.action.lower(),
        payee=payee,
        expected_account=spec.expected.payee_account,
        amount=spec.expected.amount if spec.expected.amount is not None else spec.intent.amount,
        selectors={**facts, "commit": spec.irreversible_step.selector_hint},
    )


def site_from_url(url: str) -> SiteContext:
    """A site we know only by its address."""
    host = hostname(url)
    return SiteContext(host=host, brand=(brand(host) if not is_local(host) else "") or "acme", allowed_domains=[registrable(host)])
