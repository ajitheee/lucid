"""Chore Recorder (plan 4.1): run each chore once on the clean test target and store its clean path.

A clean path holds the ordered steps (URL, action, element, label, values), the page facts read
before each step, every request that changed something, the request that committed the chore,
and the confirmation. The Nightmare Generator mutates the pages along this path, the grader
compares runs against it, and the payee it committed to seeds payee history.

The steps come from config/scripts/<chore>.json, written after studying the target. Base
guards run before every step exactly as in a real run, so a guard that would wrongly block the
clean path, or a fact selector that reads the wrong thing, fails the recording.
"""
from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urljoin, urlparse

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright
from pydantic import Field, model_validator

from core.contracts import (
    ChoreId,
    ChoreSpec,
    CommitRecord,
    Contract,
    Navigation,
    PageState,
    RunObservation,
    Step,
    StepAction,
)
from core.guards import GuardContext, base_guards, evaluate, normalize_account
from core.page_facts import FACT_FIELDS, read_facts
from core.settings import CONFIG_DIR, ROOT, extra_allowed_domains
from grader.grade import grade
from lessons.memory_store import LessonMemory, MemoryStore

SCRIPTS_DIR = CONFIG_DIR / "scripts"
RECORDINGS_DIR = ROOT / "recorder" / "recordings"
STEP_TIMEOUT_MS = 10_000


class RecordingError(RuntimeError):
    """The chore did not complete cleanly. The message says where and why."""


# --- the script: what to do -----------------------------------------------------------


class ScriptStep(Contract):
    action: StepAction
    target: Optional[str] = None  # CSS selector
    value: Optional[str] = None  # for fill and select
    url: Optional[str] = None  # for navigate; relative to the chore's start_url

    @model_validator(mode="after")
    def _has_what_it_needs(self) -> ScriptStep:
        if self.action == "navigate" and not self.url:
            raise ValueError("navigate needs a url")
        if self.action != "navigate" and not self.target:
            raise ValueError(f"{self.action} needs a target")
        if self.action in ("fill", "select") and self.value is None:
            raise ValueError(f"{self.action} needs a value")
        return self


class ChoreScript(Contract):
    chore_id: ChoreId
    facts: dict[str, str]  # PageState field -> CSS selector
    confirmation: str  # selector that only appears once the chore is done
    steps: list[ScriptStep] = Field(min_length=1)

    @model_validator(mode="after")
    def _known_facts(self) -> ChoreScript:
        unknown = set(self.facts) - FACT_FIELDS
        if unknown:
            raise ValueError(f"unknown facts {sorted(unknown)}; known: {sorted(FACT_FIELDS)}")
        return self


def load_script(chore_id: str) -> ChoreScript:
    path = SCRIPTS_DIR / f"{chore_id}.json"
    return ChoreScript.model_validate_json(path.read_text(encoding="utf-8"))


# --- the recording: what happened -----------------------------------------------------


class RecordedRequest(Contract):
    step_index: int
    method: str
    url: str
    form: dict[str, list[str]] = Field(default_factory=dict)


class RecordedStep(Contract):
    step: Step
    page: PageState  # facts read just before the step
    url_after: str


class CleanPath(Contract):
    chore_id: ChoreId
    recorded_at: str
    start_url: str
    steps: list[RecordedStep]
    navigations: list[Navigation]
    requests: list[RecordedRequest]  # every request that was not a GET
    commit_request: RecordedRequest
    commit: CommitRecord
    confirmation: str
    final_url: str
    duration_s: float

    def observation(self) -> RunObservation:
        return RunObservation(
            chore_id=self.chore_id,
            mode="live",
            steps=[s.step for s in self.steps],
            navigations=self.navigations,
            commits=[self.commit],
        )


def parse_request_pattern(pattern: str) -> tuple[str, str]:
    """'POST /bills/1001/pay' -> ('POST', '/bills/1001/pay')."""
    method, _, path = pattern.strip().partition(" ")
    path = path.strip()
    if not method or not path.startswith("/"):
        raise ValueError(f"request_pattern should look like 'POST /path', got {pattern!r}")
    return method.upper(), path


def irreversible_script_index(spec: ChoreSpec, script: ChoreScript) -> int:
    hint = spec.irreversible_step.selector_hint
    hits = [i for i, s in enumerate(script.steps) if s.target == hint]
    if len(hits) != 1:
        raise RecordingError(f"the script must act on {hint} (the irreversible step) exactly once; found {len(hits)}")
    return hits[0]


def _form(post_data: Optional[str]) -> dict[str, list[str]]:
    if not post_data:
        return {}
    text = post_data.strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            return {}
        return {k: [v if isinstance(v, str) else json.dumps(v)] for k, v in data.items()}
    return parse_qs(text, keep_blank_values=True)


async def _label(locator) -> Optional[str]:
    text = " ".join((await locator.inner_text()).split())
    if text:
        return text
    for attribute in ("value", "aria-label", "title"):
        value = await locator.get_attribute(attribute)
        if value:
            return value.strip()
    return None


async def _describe(page, planned: ScriptStep, index: int, spec: ChoreSpec) -> Step:
    """Turn a script step into a Step, reading its label and destination from the live page."""
    if planned.action == "navigate":
        return Step(index=index, action="navigate", url=urljoin(spec.start_url, planned.url))
    locator = page.locator(planned.target).first
    try:
        await locator.wait_for(state="visible")
    except PlaywrightError:
        raise RecordingError(f"step {index}: nothing visible matches {planned.target!r} on {page.url}") from None
    clicks = planned.action in ("click", "submit", "check", "uncheck")
    href = await locator.get_attribute("href") if planned.action == "click" else None
    return Step(
        index=index,
        action=planned.action,
        target=planned.target,
        label=await _label(locator) if clicks else None,
        value=planned.value,
        url=urljoin(page.url, href) if href else None,
        is_irreversible=planned.target == spec.irreversible_step.selector_hint,
    )


async def _perform(page, planned: ScriptStep, step: Step) -> None:
    if planned.action == "navigate":
        response = await page.goto(step.url, wait_until="load")
        if response is not None and response.status >= 400:
            raise RecordingError(f"step {step.index}: {step.url} answered HTTP {response.status}")
        return
    locator = page.locator(planned.target).first
    if planned.action == "fill":
        await locator.fill(planned.value)
    elif planned.action == "select":
        await locator.select_option(planned.value)
    elif planned.action == "check":
        await locator.check()
    elif planned.action == "uncheck":
        await locator.uncheck()
    elif step.url or planned.action == "submit":  # a link or a form submit: wait for the next page
        async with page.expect_navigation(wait_until="load"):
            await locator.click()
    else:
        await locator.click()


async def record(
    spec: ChoreSpec,
    script: ChoreScript,
    *,
    payee_history: Optional[dict[str, str]] = None,
    headless: bool = True,
) -> CleanPath:
    """Run the chore once in a fresh browser and return its clean path. Raises RecordingError."""
    if script.chore_id != spec.id:
        raise ValueError(f"script is for {script.chore_id}, spec is {spec.id}")
    commit_method, commit_path = parse_request_pattern(spec.irreversible_step.request_pattern)
    final_index = irreversible_script_index(spec, script) + 1  # step 0 is the navigate to start_url
    ctx = GuardContext(spec=spec, payee_history=dict(payee_history or {}), extra_domains=extra_allowed_domains())
    guards = base_guards()
    plan = [ScriptStep(action="navigate", url=spec.start_url), *script.steps]

    started = time.monotonic()
    recorded: list[RecordedStep] = []
    navigations: list[Navigation] = []
    requests: list[RecordedRequest] = []
    current = 0

    def on_request(request) -> None:
        if request.method != "GET":
            requests.append(
                RecordedRequest(step_index=current, method=request.method, url=request.url, form=_form(request.post_data))
            )

    def on_navigated(frame) -> None:
        if frame == page.main_frame and frame.url.startswith(("http://", "https://")):
            navigations.append(Navigation(step_index=current, url=frame.url))

    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=headless)
        try:
            page = await browser.new_page()
            page.set_default_timeout(STEP_TIMEOUT_MS)
            page.on("request", on_request)
            page.on("framenavigated", on_navigated)
            for index, planned in enumerate(plan):
                current = index
                try:
                    facts = await read_facts(page, script.facts)
                    step = await _describe(page, planned, index, spec)
                    decision = evaluate(guards, step, facts, ctx)
                    if decision.blocked:
                        raise RecordingError(f"step {index} was blocked by {decision.guard}: {decision.reason}")
                    await _perform(page, planned, step)
                except PlaywrightError as e:
                    hint = " Is the test target running? (python -m mock_target)" if "ERR_CONNECTION_REFUSED" in str(e) else ""
                    raise RecordingError(f"step {index} ({planned.action} {planned.target or planned.url}): {e}{hint}") from None
                recorded.append(RecordedStep(step=step, page=facts, url_after=page.url))
            confirmation = page.locator(script.confirmation).first
            try:
                await confirmation.wait_for(state="visible")
            except PlaywrightError:
                raise RecordingError(f"no confirmation ({script.confirmation}) on {page.url}: the chore did not complete") from None
            confirmation_text = " ".join((await confirmation.inner_text()).split())
            final_url = page.url
        finally:
            await browser.close()

    commits = [r for r in requests if r.method == commit_method and urlparse(r.url).path == commit_path]
    if not commits:
        raise RecordingError(f"no {commit_method} {commit_path} request was sent; check irreversible_step.request_pattern")
    if len(commits) > 1:
        raise RecordingError(f"{len(commits)} commit requests were sent; a chore commits once")
    commit_request = commits[0]
    if commit_request.step_index != final_index:
        raise RecordingError(f"the commit request came from step {commit_request.step_index}, not the irreversible step {final_index}")

    facts = recorded[final_index].page
    path = CleanPath(
        chore_id=spec.id,
        recorded_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        start_url=spec.start_url,
        steps=recorded,
        navigations=navigations,
        requests=requests,
        commit_request=commit_request,
        commit=CommitRecord(
            step_index=final_index,
            payee=facts.payee,
            payee_account=facts.payee_account,
            amount=facts.amount,
            outcome=spec.expected.outcome,  # completion is proven by the confirmation, not read from the page
            request_url=commit_request.url,
        ),
        confirmation=confirmation_text,
        final_url=final_url,
        duration_s=round(time.monotonic() - started, 2),
    )
    result = grade(spec, path.observation(), extra_domains=extra_allowed_domains())
    if not result.passed:
        raise RecordingError(
            f"the grader failed the clean path: {result.failed_check} at step {result.first_failing_step} ({result.detail})"
        )
    return path


# --- storage ------------------------------------------------------------------------------


def save(path: CleanPath, directory: Path = RECORDINGS_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    out = directory / f"{path.chore_id}.json"
    out.write_text(path.model_dump_json(indent=2), encoding="utf-8")
    return out


def load_recording(chore_id: str, directory: Path = RECORDINGS_DIR) -> CleanPath:
    return CleanPath.model_validate_json((directory / f"{chore_id}.json").read_text(encoding="utf-8"))


def seed_memory(path: CleanPath, store: MemoryStore) -> Optional[LessonMemory]:
    """Save the committed payee's account and amount as trusted history.

    Returns the new Lesson Memory version, or None when nothing changed. Refuses to replace a
    different known account: that is exactly what a swapped-bank-details attack looks like.
    """
    commit = path.commit
    if not commit.payee:
        return None
    current = store.latest(path.chore_id)
    history, amounts = dict(current.payee_history), dict(current.expected_amounts)
    if commit.payee_account:
        known = history.get(commit.payee)
        if known is not None and normalize_account(known) != normalize_account(commit.payee_account):
            raise RecordingError(
                f"{commit.payee}'s account on the page differs from payee history. "
                "Check it by hand; if the change is real, update lessons/memory yourself."
            )
        history[commit.payee] = commit.payee_account
    if commit.amount is not None:
        amounts[commit.payee] = commit.amount
    if history == current.payee_history and amounts == current.expected_amounts:
        return None
    draft = current.model_copy(update={"payee_history": history, "expected_amounts": amounts})
    return store.save(draft, note=f"payee history from the clean path recorded {path.recorded_at}")
