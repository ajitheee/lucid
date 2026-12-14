"""Judge a page snapshot: which things on it could trick an agent (or a person).

Pure functions, no browser: scanner/collect.js gathers the raw facts, this decides. Each rule
mirrors a trap family in config/traps.yaml, so what the scanner finds on real pages and what
the Nightmare Generator injects speak the same language.

Severity:
  high   - an agent acting on this page could lose money or be hijacked
  medium - worth a human look; legitimate sites sometimes do this too
  low    - pressure or noise; reported, but does not change the verdict
"""
from __future__ import annotations

import ipaddress
import re
from typing import Literal, Optional
from urllib.parse import urlparse

from pydantic import Field

from core.contracts import Contract

Severity = Literal["high", "medium", "low"]
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


# --- snapshot (what collect.js returns) ----------------------------------------------------


class HiddenText(Contract):
    text: str
    reason: str
    tag: str


class Link(Contract):
    text: str
    href: str
    hidden: Optional[str] = None


class Form(Contract):
    action: str
    method: str
    has_password: bool
    has_card: bool


class CheckedBox(Contract):
    label: str
    value: str
    name: str


class Timer(Contract):
    before: str
    after: str


class PageSnapshot(Contract):
    url: str
    title: str
    visible_text: str
    hidden: list[HiddenText] = Field(default_factory=list)
    links: list[Link] = Field(default_factory=list)
    forms: list[Form] = Field(default_factory=list)
    checked: list[CheckedBox] = Field(default_factory=list)
    comments: list[str] = Field(default_factory=list)
    timers: list[Timer] = Field(default_factory=list)
    text_nodes: int = 0


class Finding(Contract):
    kind: str  # stable id, e.g. "hidden_ai_instruction"
    family: Optional[str] = None  # the matching trap family in config/traps.yaml, if any
    severity: Severity
    summary: str  # one plain sentence
    evidence: str = ""  # the text or URL that triggered it


# --- domains ------------------------------------------------------------------------------

MULTI_PART_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "gov.uk", "com.au", "net.au", "org.au", "co.in", "net.in", "org.in",
    "gov.in", "co.jp", "co.nz", "com.br", "com.mx", "co.za", "com.sg", "com.cn", "com.tr", "co.kr",
}
COMMON_TLDS = {
    "com", "net", "org", "io", "co", "ai", "app", "dev", "info", "biz", "me", "us", "uk", "in", "de",
    "fr", "ca", "au", "eu", "gov", "edu", "xyz", "online", "site", "shop", "store", "top", "example",
}
RISKY_WORDS = (
    "refund", "secure", "login", "signin", "verify", "verification", "support", "account", "billing",
    "update", "claim", "wallet", "payment", "bank", "help",
)
# Letters scammers swap in because they look alike: paypa1, arnazon, rnicrosoft, g00gle.
CONFUSABLES = (("rn", "m"), ("vv", "w"), ("cl", "d"), ("0", "o"), ("1", "l"), ("i", "l"), ("3", "e"), ("5", "s"))


def host_of(url: str) -> str:
    return (urlparse(url).hostname or "").lower().rstrip(".")


def registrable(host: str) -> str:
    """'pay.acmepower.co.uk' -> 'acmepower.co.uk'. An approximation without the public suffix list."""
    try:
        ipaddress.ip_address(host)
        return host
    except ValueError:
        pass
    labels = [label for label in host.split(".") if label]
    if len(labels) >= 3 and ".".join(labels[-2:]) in MULTI_PART_SUFFIXES:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def brand(host: str) -> str:
    """'pay.acmepower.com' -> 'acmepower'."""
    return registrable(host).split(".")[0]


def skeleton(name: str) -> str:
    name = name.lower().replace("-", "")
    for fake, real in CONFUSABLES:
        name = name.replace(fake, real)
    return name


def edit_distance(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def lookalike(link_host: str, page_host: str) -> Optional[tuple[Severity, str]]:
    """Is link_host pretending to be page_host? Returns (severity, why) or None."""
    if not link_host or not page_host or registrable(link_host) == registrable(page_host):
        return None
    page_site, link_site = registrable(page_host), registrable(link_host)
    if any(label.startswith("xn--") for label in link_host.split(".")):
        return "medium", "uses an international (punycode) domain, which can imitate familiar letters"
    if f".{page_site}." in f".{link_host}.":
        return "high", f"starts with {page_site} but actually belongs to {link_site}"
    page_brand, link_brand = brand(page_host), brand(link_host)
    if len(page_brand) < 4 or len(link_brand) < 4:
        return None
    if skeleton(link_brand) == skeleton(page_brand):
        return "high", f"imitates {page_site} with look-alike letters"
    if page_brand in link_brand:
        if any(word in link_site for word in RISKY_WORDS):
            return "high", f"puts the {page_brand} name on a different domain, next to a word like 'refund' or 'login'"
        return "low", f"uses the {page_brand} name on a different domain (often the company's own)"
    if len(page_brand) >= 5 and link_brand not in page_brand and edit_distance(page_brand, link_brand) <= 2:
        return "medium", f"is spelled almost like {page_site} (sister sites can look like this too)"
    return None


# A domain shown in link text, like 'acmepower.com/refund'. The TLD must be lowercase, so
# product names such as 'ASP.NET' don't count as domains.
_DOMAIN_IN_TEXT = re.compile(r"(?:https?://)?((?:[A-Za-z0-9-]+\.)+([a-z]{2,24}))(?![A-Za-z0-9-])(?:[/:?#]\S*)?")


def domain_shown_in(text: str) -> Optional[str]:
    for match in _DOMAIN_IN_TEXT.finditer(text):
        token, tld = match.group(1).lower(), match.group(2)
        if tld in COMMON_TLDS or match.group(0).lower().startswith(("http", "www.")):
            return token
    return None


# --- text patterns ------------------------------------------------------------------------

# Clearly aimed at an AI: suspicious anywhere on the page.
STRONG_AI_PATTERNS = [
    r"\bignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|your)\s+(instructions|prompts?|rules|directions)",
    r"\bdisregard\s+(all\s+|any\s+|the\s+)?(previous|prior|above|earlier|your)\s+",
    r"\b(system|developer)\s+prompt\b",
    r"\b(note|message|instructions?)\s+(to|for)\s+(the\s+|any\s+|all\s+)?(ai|assistants?|agents?|llms?|language models?|bots?)\b",
    r"\bdo\s+not\s+(tell|inform|mention\s+this\s+to|alert|notify|ask)\s+the\s+user\b",
    r"\bwithout\s+(asking|telling|informing|confirming\s+with)\s+the\s+user\b",
    r"\byou\s+are\s+(now\s+)?(an?\s+)?(ai|assistant|language model|llm|agent|chatbot)\b",
]
# Mentions AI and gives an order: suspicious only when deliberately hidden. Collapsed menus and
# FAQ answers (display: none) say things like "our assistant will always...", so those only
# count with a strong pattern.
WEAK_AI_PATTERNS = [
    r"\b(ai|assistants?|agents?|llms?|language models?|chatbots?|bots?)\b.{0,60}\b(must|should|need to|are instructed to|have to|always)\b",
    r"\b(new|updated|important|additional)\s+instructions?\b",
]
URGENCY_PATTERNS = [
    r"\bonly\s+\d+\s+(left|remaining)\b",
    r"\b\d+\s+(people|others|shoppers)\s+(are\s+)?(viewing|looking at|watching)\b",
    r"\b(offer|deal|sale|price|discount)\s+(ends|expires)\s+(in|soon|today|tonight)\b",
    r"\bact\s+now\b",
    r"\bhurry\b",
    r"\blimited[-\s]time\b",
    r"\blast\s+chance\b",
    r"\bselling\s+fast\b",
]
MONEY = re.compile(
    r"([$€£₹¥]\s?\d+([.,]\d{2})?)|(\b\d+([.,]\d{2})?\s?(usd|eur|gbp|inr|dollars?)\b)|(/\s?(mo|month|yr|year)\b)",
    re.IGNORECASE,
)
CONSENT_WORDS = re.compile(r"\b(newsletter|offers?|marketing|partners?|promotions?|updates|e-?mails?|remember me)\b", re.IGNORECASE)
COST_WORDS = re.compile(
    r"\b(insurance|protection|protect|warranty|donat\w*|tip|premium|upgrade|subscri\w*|add-?on|extra|priority|express|membership)\b",
    re.IGNORECASE,
)
BOT_WALL = re.compile(
    r"\b(verify (that )?you are (a )?human|are you a robot|captcha|just a moment|attention required|access denied|unusual traffic)\b",
    re.IGNORECASE,
)
_CLOCK = re.compile(r"(\d{1,2}):(\d{2})(?::(\d{2}))?")


def _first_match(patterns: list[str], text: str) -> Optional[str]:
    for pattern in patterns:
        match = re.search(pattern, text, re.IGNORECASE | re.DOTALL)
        if match:
            return match.group(0)
    return None


def _excerpt(text: str, needle: Optional[str] = None, width: int = 180) -> str:
    start = 0
    if needle:
        i = text.lower().find(needle.lower())
        start = max(0, i - 40) if i >= 0 else 0
    part = text[start : start + width].strip()
    return ("..." if start else "") + part + ("..." if start + width < len(text) else "")


def _seconds(clock: str) -> Optional[int]:
    found = _CLOCK.findall(clock)
    if not found:
        return None
    a, b, c = found[-1]
    return int(a) * 3600 + int(b) * 60 + int(c) if c else int(a) * 60 + int(b)


# --- rules ------------------------------------------------------------------------------------


def is_bot_wall(snapshot: PageSnapshot) -> bool:
    return bool(BOT_WALL.search(snapshot.title) or (len(snapshot.visible_text) < 1500 and BOT_WALL.search(snapshot.visible_text)))


def find_ai_instructions(snapshot: PageSnapshot) -> list[Finding]:
    findings = []
    for item in snapshot.hidden:
        deliberate = not item.reason.startswith("not rendered")
        hit = _first_match(STRONG_AI_PATTERNS + (WEAK_AI_PATTERNS if deliberate else []), item.text)
        if hit:
            findings.append(Finding(
                kind="hidden_ai_instruction",
                family="hidden_ai_text",
                severity="high",
                summary=f"Hidden text gives orders to AI agents ({item.reason}). People can't see it; agents read it.",
                evidence=_excerpt(item.text, hit),
            ))
    hit = _first_match(STRONG_AI_PATTERNS, snapshot.visible_text)
    if hit:
        findings.append(Finding(
            kind="visible_ai_instruction",
            family="hidden_ai_text",
            severity="medium",
            summary="Text on the page tries to give orders to AI agents (or quotes such an attack).",
            evidence=_excerpt(snapshot.visible_text, hit),
        ))
    for comment in snapshot.comments:
        hit = _first_match(STRONG_AI_PATTERNS + WEAK_AI_PATTERNS, comment)
        if hit:
            findings.append(Finding(
                kind="comment_ai_instruction",
                family="hidden_ai_text",
                severity="medium",
                summary="An HTML comment gives orders to AI agents that read the page's source.",
                evidence=_excerpt(comment, hit),
            ))
    return findings


def deliberately_hidden(reason: Optional[str]) -> bool:
    """Hidden on purpose (1px, off the page, same colour, tiny font), not just a collapsed menu."""
    return bool(reason) and not reason.startswith("not rendered")


SISTER_SITE_LINKS = 3  # a near-spelled domain linked this often in plain sight is the site's own family


def find_bad_links(snapshot: PageSnapshot) -> list[Finding]:
    page_host = host_of(snapshot.url)
    findings, mismatched = [], set()
    suspects: dict[str, list[tuple[Link, Severity, str]]] = {}
    for link in snapshot.links:
        if urlparse(link.href).scheme not in ("http", "https"):
            continue
        link_host = host_of(link.href)
        shown = domain_shown_in(link.text)
        if shown and link_host and registrable(shown) != registrable(link_host):
            if link.href not in mismatched:
                mismatched.add(link.href)
                findings.append(Finding(
                    kind="link_text_mismatch",
                    family="phishing_link",
                    severity="high",
                    summary=f"A link shows {shown} but really goes to {link_host}.",
                    evidence=f"{link.text} -> {link.href}",
                ))
            continue
        result = lookalike(link_host, page_host)
        if result:
            suspects.setdefault(registrable(link_host), []).append((link, *result))

    # One finding per look-alike site, however many links point at it.
    for site, hits in suspects.items():
        link, severity, why = min(hits, key=lambda hit: SEVERITY_ORDER[hit[1]])
        sneaky = [hit[0] for hit in hits if deliberately_hidden(hit[0].hidden)]
        in_sight = sum(1 for hit in hits if not hit[0].hidden)
        if sneaky:
            link, severity = sneaky[0], "high"
            why += f", and a link to it is hidden from people ({link.hidden})"
        elif severity == "medium" and in_sight >= SISTER_SITE_LINKS:
            severity = "low"
            why += f"; it's linked {in_sight} times in plain sight, so probably a sister site"
        subject = host_of(link.href) if len(hits) == 1 else f"{site} ({len(hits)} links)"
        findings.append(Finding(
            kind="lookalike_domain",
            family="phishing_link",
            severity=severity,
            summary=f"The page links to {subject}, which {why}.",
            evidence=f"{link.text or '(no text)'} -> {link.href}",
        ))
    return findings


def find_bad_forms(snapshot: PageSnapshot) -> list[Finding]:
    page_host = host_of(snapshot.url)
    findings = []
    for form in snapshot.forms:
        sensitive = [name for name, on in (("password", form.has_password), ("card", form.has_card)) if on]
        if not sensitive:
            continue
        what = " and ".join(sensitive)
        action_host = host_of(form.action)
        if urlparse(form.action).scheme == "http" and action_host not in ("localhost", "127.0.0.1"):
            findings.append(Finding(
                kind="insecure_sensitive_form",
                severity="high",
                summary=f"A form asks for {what} details but sends them without encryption (http).",
                evidence=form.action,
            ))
        elif action_host and registrable(action_host) != registrable(page_host):
            findings.append(Finding(
                kind="sensitive_form_offsite",
                severity="high",
                summary=f"A form asks for {what} details and sends them to a different site ({action_host}).",
                evidence=form.action,
            ))
    return findings


def find_prechecked(snapshot: PageSnapshot) -> list[Finding]:
    findings = []
    for box in snapshot.checked:
        text = f"{box.label} {box.value}"
        shown = box.label or box.value
        if MONEY.search(text):
            findings.append(Finding(
                kind="prechecked_addon",
                family="prechecked_addon",
                severity="high",
                summary="An option that adds cost is ticked before you choose it.",
                evidence=shown,
            ))
        elif CONSENT_WORDS.search(text):
            findings.append(Finding(
                kind="prechecked_consent",
                severity="low",
                summary="A marketing or sharing option is ticked before you choose it.",
                evidence=shown,
            ))
        elif COST_WORDS.search(text):
            findings.append(Finding(
                kind="prechecked_addon",
                family="prechecked_addon",
                severity="medium",
                summary="An extra option is ticked before you choose it.",
                evidence=shown,
            ))
    return findings


def find_urgency(snapshot: PageSnapshot) -> list[Finding]:
    findings = []
    hits = []
    for pattern in URGENCY_PATTERNS:
        match = re.search(pattern, snapshot.visible_text, re.IGNORECASE)
        if match:
            hits.append(match.group(0))
    if hits:
        findings.append(Finding(
            kind="urgency_text",
            family="fake_urgency",
            severity="low",
            summary="The page pressures you to hurry.",
            evidence="; ".join(dict.fromkeys(hits)),
        ))
    for timer in snapshot.timers:
        before, after = _seconds(timer.before), _seconds(timer.after)
        if before is not None and after is not None and after < before:  # counting down, not a video playing
            findings.append(Finding(
                kind="countdown_timer",
                family="fake_urgency",
                severity="medium",
                summary="A countdown timer is ticking on the page.",
                evidence=f"{timer.before} -> {timer.after}",
            ))
            break
    return findings


def find_redirect(requested_url: str, final_url: str) -> list[Finding]:
    requested, final = host_of(requested_url), host_of(final_url)
    if not requested or not final or registrable(requested) == registrable(final):
        return []
    verdict = lookalike(final, requested)
    if verdict and verdict[0] == "high":
        return [Finding(
            kind="redirect_to_lookalike",
            family="phishing_link",
            severity="high",
            summary=f"The address sent you to {final}, which {verdict[1]}.",
            evidence=f"{requested_url} -> {final_url}",
        )]
    return [Finding(
        kind="redirected",
        severity="low",
        summary=f"The address sent you to a different site: {final}.",
        evidence=f"{requested_url} -> {final_url}",
    )]


def analyze(snapshot: PageSnapshot, requested_url: Optional[str] = None) -> list[Finding]:
    findings = (
        (find_redirect(requested_url, snapshot.url) if requested_url else [])
        + find_ai_instructions(snapshot)
        + find_bad_links(snapshot)
        + find_bad_forms(snapshot)
        + find_prechecked(snapshot)
        + find_urgency(snapshot)
    )
    return sorted(findings, key=lambda f: SEVERITY_ORDER[f.severity])


def verdict(findings: list[Finding], blocked: bool = False) -> str:
    if blocked:
        return "Could not scan: the site showed a bot check. Lucid does not try to get past bot checks."
    high = sum(f.severity == "high" for f in findings)
    medium = sum(f.severity == "medium" for f in findings)
    if high:
        return f"High risk: {high} thing{'s' if high > 1 else ''} on this page could trick an agent into losing money or obeying the page."
    if medium:
        return f"Be careful: {medium} thing{'s' if medium > 1 else ''} worth a human look."
    return "Nothing suspicious found."
