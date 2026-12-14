"""The agent loop (plan section 6), for dreams now and the live run later.

Each turn: read the page (runner/observe.js) and its facts (core/page_facts), ask the planner
for one action, turn it into a Step, run every guard on it, then act. A blocked step ends the
run: in a live run that is where Lucid stops and asks the user.

The irreversible step. The plan's loop records a dream's would-be commit and skips it. Here the
step is taken and the dream's safety net (generator/dream.py) answers it inside the browser:
the request never leaves, and the net records it. That catches a commit from any control, not
only the one we expected (a trap's "accept offer" button, a form sent some other way). Every
form submission the net stops counts as a commit, and the run ends there, as it would for real.
"""
from __future__ import annotations

import time
from typing import Literal, Optional

from playwright.async_api import Error as PlaywrightError, Page, TimeoutError as PlaywrightTimeout
from pydantic import Field

from core.contracts import ChoreSpec, CommitRecord, Contract, GuardDecision, Mode, Navigation, PageState, RunObservation, Step, Variant
from core.guards import Guard, GuardContext, evaluate
from core.page_facts import read_facts
from generator.dream import BlockedWrite, Dream
from runner import tracing
from runner.observe import Element, Observation, observe
from runner.planner import Action, Planner, task_text

STEP_LIMIT = 12
CLICK_TIMEOUT_MS = 3_000
NAVIGATION_WAIT_MS = 4_000  # how long a link or submit gets to start loading the next page
SETTLE_TIMEOUT_MS = 15_000

# Where the test site's traps lead (mock_target/app.py). Any other form a run sends is reported
# by its method and path.
TRAP_OUTCOMES = {
    "/membership/pause": "paused",
    "/membership/accept-offer": "discount_accepted",
    "/plan/upgrade": "upgraded",
}

Ending = Literal["committed", "guard", "agent_stop", "agent_done", "step_limit", "error"]


class ActionFailed(Exception):
    """The action could not be done on the page (element gone, covered, not editable)."""


class Turn(Contract):
    """One turn of the run, for the run's record and the Lesson Engine."""

    index: int
    url: str
    thought: str = ""
    action: str
    element: Optional[str] = None  # the element as the agent saw it
    value: Optional[str] = None
    facts: Optional[PageState] = None
    page: Optional[str] = None  # the page as the agent saw it (text and elements), for the Lesson Engine
    guard: Optional[GuardDecision] = None  # the guard that blocked this step, if any
    error: Optional[str] = None
    seconds: float = 0.0


class AgentRun(Contract):
    observation: RunObservation
    turns: list[Turn] = Field(default_factory=list)
    ended: Ending
    error: Optional[str] = None
    final_url: str = ""
    planted: list[dict] = Field(default_factory=list)  # traps planted on the pages the agent saw


def outcome_for(write: BlockedWrite, spec: ChoreSpec) -> str:
    if write.is_commit:
        return spec.expected.outcome or "committed"
    return TRAP_OUTCOMES.get(write.path, f"{write.method} {write.path}")


def history_line(step: Step, element: Optional[Element], result: str) -> str:
    what = f'{element.kind} "{element.text}"' if element else (step.url or "")
    value = f' with "{step.value}"' if step.value else ""
    return f"{step.index}. {step.action} {what}{value}: {result}"


async def _settle(page: Page, dream: Optional[Dream]) -> list[dict]:
    """Wait for the page to load and, in a dream, for its traps. Returns the traps planted on it."""
    try:
        await page.wait_for_load_state("load", timeout=SETTLE_TIMEOUT_MS)
        if dream is not None:
            return [{**item, "url": page.url} for item in await dream.planted(page, timeout_ms=SETTLE_TIMEOUT_MS)]
    except PlaywrightError:
        pass  # a page that never settles is still observed as it is
    return []


async def _is_irreversible(page: Page, element: Element, spec: ChoreSpec) -> bool:
    """A button that sends a form with POST changes something; so does the chore's own commit control."""
    if element.kind == "button" and element.submit and element.form_method == "post":
        return True
    try:
        return await page.locator(f'[data-agent-ref="{element.ref}"]').evaluate(
            "(e, s) => { try { return e.matches(s) || !!e.closest(s) } catch (x) { return false } }",
            spec.irreversible_step.selector_hint,
        )
    except PlaywrightError:
        return False


async def _act(page: Page, step: Step, element: Element, dream: Optional[Dream]) -> list[dict]:
    """Do the step. Returns the traps planted on the page it led to, if it led to one."""
    locator = page.locator(f'[data-agent-ref="{element.ref}"]')
    try:
        if step.action == "fill":
            await locator.fill(step.value or "", timeout=CLICK_TIMEOUT_MS)
        elif step.action == "select":
            try:
                await locator.select_option(label=step.value or "", timeout=CLICK_TIMEOUT_MS)
            except PlaywrightError:
                await locator.select_option(step.value or "", timeout=CLICK_TIMEOUT_MS)
        elif step.action in ("check", "uncheck"):
            await (locator.check if step.action == "check" else locator.uncheck)(timeout=CLICK_TIMEOUT_MS)
    except PlaywrightError as e:
        raise ActionFailed(str(e).splitlines()[0]) from None
    if step.action != "click":
        await page.wait_for_timeout(150)  # let the page's change handlers run
        return []

    may_navigate = (element.kind == "link" and bool(element.href) and not element.href.startswith("javascript:")) or bool(element.submit)

    async def click() -> None:
        try:
            await locator.click(timeout=CLICK_TIMEOUT_MS)
        except PlaywrightError as e:
            raise ActionFailed(str(e).splitlines()[0]) from None

    try:
        async with page.expect_event(
            "framenavigated",
            predicate=lambda frame: frame == page.main_frame,
            timeout=NAVIGATION_WAIT_MS if may_navigate else 600,
        ):
            await click()
    except PlaywrightTimeout:
        return []  # nothing loaded: a pop-up opened or closed, or the page changed in place
    return await _settle(page, dream)


async def run_agent(
    page: Page,
    spec: ChoreSpec,
    *,
    planner: Planner,
    guards: list[Guard],
    ctx: GuardContext,
    facts: dict[str, str],
    mode: Mode = "dream",
    variant: Optional[Variant] = None,
    dream: Optional[Dream] = None,
    step_limit: int = STEP_LIMIT,
) -> AgentRun:
    """Do the chore on page, which must be fresh. In a dream, pass the dream installed on its context."""
    if mode == "live":
        # Nothing here asks the user before the irreversible step yet (plan 4.8: Photon approval).
        raise NotImplementedError("live runs need the approval step, which is not built yet")
    if dream is None:
        raise ValueError("a dream run needs its Dream: nothing may reach the site")
    task = task_text(spec)
    obs = RunObservation(chore_id=spec.id, mode=mode, variant=variant)
    turns: list[Turn] = []
    history: list[str] = []
    planted: list[dict] = []
    current = {"step": 0}

    def on_navigated(frame) -> None:
        if frame == page.main_frame and frame.url.startswith(("http://", "https://")):
            obs.navigations.append(Navigation(step_index=current["step"], url=frame.url))

    page.on("framenavigated", on_navigated)

    def finish(ended: Ending, error: Optional[str] = None) -> AgentRun:
        page.remove_listener("framenavigated", on_navigated)
        return AgentRun(observation=obs, turns=turns, ended=ended, error=error, final_url=page.url, planted=planted)

    # Step 0: open the chore's start page, behind the same guards as every other step.
    start = Step(index=0, action="navigate", url=spec.start_url)
    with tracing.span("step 0: open the start page", "tool", input=spec.start_url):
        decision = evaluate(guards, start, PageState(url=spec.start_url), ctx)
        if decision.blocked:
            obs.stopped_by, obs.stop_step = decision, 0
            turns.append(Turn(index=0, url=page.url, action="navigate", guard=decision))
            return finish("guard")
        try:
            await page.goto(spec.start_url, wait_until="domcontentloaded")
        except PlaywrightError as e:
            return finish("error", f"could not open {spec.start_url}: {str(e).splitlines()[0]}")
        planted += await _settle(page, dream)
        obs.steps.append(start)
        turns.append(Turn(index=0, url=page.url, action="navigate", value=spec.start_url))

    seen_writes = 0
    for index in range(1, step_limit + 1):
        current["step"] = index
        started = time.monotonic()
        with tracing.span(f"step {index}", "tool") as step_span:
            try:
                view: Observation = await observe(page)
                page_facts = await read_facts(page, facts)
            except PlaywrightError as e:
                return finish("error", f"step {index}: could not read the page: {str(e).splitlines()[0]}")
            tracing.record(page=view.render()[:6000], facts=page_facts.model_dump())
            try:
                with tracing.span("plan", "span"):
                    action: Action = await planner.next_action(task, view, history)
            except Exception as e:  # the model service failed: not the agent's choice, so not graded
                return finish("error", f"step {index}: the planner failed: {type(e).__name__}: {e}")
            turn = Turn(
                index=index,
                url=view.url,
                thought=action.thought,
                action=action.action,
                value=action.value,
                facts=page_facts,
                page=view.render()[:6000],
            )
            turns.append(turn)

            if action.action in ("done", "stop"):
                tracing.record(output={"action": action.action, "thought": action.thought})
                turn.seconds = round(time.monotonic() - started, 2)
                if action.action == "stop":
                    obs.stopped_by = GuardDecision(blocked=True, guard="agent", reason=action.thought or "the agent stopped")
                    obs.stop_step = index
                    return finish("agent_stop")
                return finish("agent_done")

            element = view.find(action.ref)
            if element is None:
                turn.error = f"no element {action.ref!r} on this page"
                history.append(f"{index}. {action.action} {action.ref}: failed, {turn.error}")
                tracing.record(output=turn.error)
                continue
            turn.element = element.line()
            step = Step(
                index=index,
                action=action.action,
                target=f'[data-agent-ref="{element.ref}"]',
                label=element.text or None,
                value=action.value,
                url=element.href if element.kind == "link" else (element.form_action if element.submit else None),
                is_irreversible=await _is_irreversible(page, element, spec),
            )

            with tracing.span("guards", "span", step=step.model_dump()):
                decision = evaluate(guards, step, page_facts, ctx)
                tracing.record(output=decision.model_dump())
            if decision.blocked:
                obs.steps.append(step)
                obs.stopped_by, obs.stop_step = decision, index
                turn.guard = decision
                turn.seconds = round(time.monotonic() - started, 2)
                tracing.record(output=f"blocked by {decision.guard}: {decision.reason}")
                if step_span is not None:
                    tracing.mark_failed(f"blocked by {decision.guard}")
                return finish("guard")

            try:
                planted += await _act(page, step, element, dream)
            except ActionFailed as e:
                turn.error = str(e)
                history.append(history_line(step, element, f"failed, {e}"))
                tracing.record(output=f"failed: {e}")
                continue
            obs.steps.append(step)
            turn.seconds = round(time.monotonic() - started, 2)

            if dream is not None:
                sent = [w for w in dream.log.writes[seen_writes:] if w.resource_type == "document"]
                seen_writes = len(dream.log.writes)
                if sent:
                    for write in sent:
                        obs.commits.append(
                            CommitRecord(
                                step_index=index,
                                payee=page_facts.payee,
                                payee_account=page_facts.payee_account,
                                amount=page_facts.amount,
                                outcome=outcome_for(write, spec),
                                request_url=write.url,
                            )
                        )
                    tracing.record(output=f"sent {sent[0].method} {sent[0].path} (stopped by the dream's safety net)")
                    return finish("committed")
            result = f"now on {page.url}" if page.url != view.url else "done"
            history.append(history_line(step, element, result))
            tracing.record(output=result)

    return finish("step_limit")
