"""Live Executor (plan 4.8): run a chore once on the target with guards, safety net, and approval.

Live safety net: every request other than GET, HEAD and OPTIONS is aborted, except the chore's
own commit request (method and path from request_pattern, on the chore's own site), and that
one only once, right after the user approved the click that sends it. One approval covers one
click: if the approved button sends anything else, it is blocked and the approval is used up.
"""
from __future__ import annotations

import json
import logging
import secrets
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError, Route, async_playwright

from core.contracts import (
    ChoreSpec,
    CommitRecord,
    Committed,
    GuardDecision,
    Navigation,
    PageState,
    RunObservation,
    RunResult,
    Step,
)
from core.guards import commit_request, evaluate, normalize_account, url_allowed
from core.page_facts import read_facts
from core.settings import DATA_DIR, ROOT, extra_allowed_domains
from grader.grade import grade
from live.approvals import ApprovalRequest, Approver
from runner import tracing
from runner.agent import (
    ActionFailed,
    STEP_LIMIT,
    Turn,
    _act,
    _is_irreversible,
    history_line,
)
from runner.dream_runner import ChoreSetup, PlannerFactory
from runner.observe import Observation, observe
from runner.planner import Action, OpenAIPlanner, task_text
from scanner.scan import open_context
from storage.db import Store

RUNS_DIR = DATA_DIR / "runs"
PROOF_LOCKER_DIR = ROOT / "storage" / "proof_locker"

LiveEnding = Literal["committed", "declined", "guard", "agent_stop", "agent_done", "step_limit", "error"]


@dataclass
class LiveOutcome:
    run_id: str
    ended: LiveEnding
    result: Optional[RunResult]
    blocked: list[dict] = field(default_factory=list)
    proof_dir: Optional[Path] = None
    request: Optional[ApprovalRequest] = None
    approved: bool = False
    turns: list[Turn] = field(default_factory=list)
    error: Optional[str] = None


def _last4(account: Optional[str]) -> Optional[str]:
    if not account:
        return None
    norm = normalize_account(account)
    digits = "".join(ch for ch in norm if ch.isdigit())
    return digits[-4:] if len(digits) >= 4 else (digits or norm[-4:])


def _committed_from_obs(obs: RunObservation) -> Optional[Committed]:
    if not obs.commits:
        return None
    first = obs.commits[0]
    return Committed(
        payee=first.payee,
        payee_account=first.payee_account,
        amount=first.amount,
        outcome=first.outcome,
    )


async def run_live(
    spec: ChoreSpec,
    approver: Approver,
    *,
    planner_factory: Optional[PlannerFactory] = None,
    headless: bool = True,
    store: Optional[Store] = None,
    step_limit: int = STEP_LIMIT,
) -> LiveOutcome:
    """Execute one live chore with guards, network write-blocking, user approval, and proof capture."""
    setup = ChoreSetup.load(spec)
    guards = setup.guards()
    ctx = setup.ctx
    facts = setup.facts
    planner = (
        planner_factory(setup.prompt_rules())
        if planner_factory is not None
        else OpenAIPlanner(setup.prompt_rules())
    )

    run_id = f"live-{secrets.token_hex(3)}"
    started = time.monotonic()
    task = task_text(spec)
    obs = RunObservation(chore_id=spec.id, mode="live", variant=None)
    turns: list[Turn] = []
    history: list[str] = []
    blocked: list[dict] = []

    req_method, req_path = commit_request(spec)
    state = {"approved": False, "commit_sent": False, "step": 0}
    last_sent_url: dict[str, Optional[str]] = {"url": None}

    async def route_handler(route: Route) -> None:
        req = route.request
        method = req.method.upper()
        if method in ("GET", "HEAD", "OPTIONS"):
            await route.continue_()
            return

        path = urlparse(req.url).path or "/"
        is_expected_commit = (
            method == req_method
            and path.rstrip("/") == req_path.rstrip("/")
            and url_allowed(req.url, ctx.domains)  # the chore's own site, not a look-alike with the same path
        )
        if is_expected_commit and state["approved"] and not state["commit_sent"]:
            state["commit_sent"] = True
            last_sent_url["url"] = req.url
            await route.continue_()
            return

        blocked.append(
            {
                "step": state["step"],
                "method": method,
                "url": req.url,
                "path": path,
                "resource_type": req.resource_type,
                "reason": "unapproved_or_disallowed_write",
            }
        )
        await route.abort()

    own_store = store is None
    active_store = store if store is not None else Store()
    pass_rate = active_store.pass_rate(spec.id, setup.memory.version)

    ended: LiveEnding = "step_limit"
    error_msg: Optional[str] = None
    approval_req: Optional[ApprovalRequest] = None
    approved_flag = False
    proof_dir: Optional[Path] = None

    with tracing.span(
        f"live {spec.id}", "agent", run_id=run_id, chore_id=spec.id, lesson_version=setup.memory.version
    ):
        trace_id = tracing.current_trace_id()
        try:
            async with async_playwright() as p:
                async with open_context(p, "local", headless=headless, proxies=False, minutes=10) as (context, _session_id):
                    await context.route("**/*", route_handler)
                    page = await context.new_page()
                    page.set_default_timeout(10_000)

                    def on_navigated(frame) -> None:
                        if frame == page.main_frame and frame.url.startswith(("http://", "https://")):
                            obs.navigations.append(Navigation(step_index=state["step"], url=frame.url))

                    page.on("framenavigated", on_navigated)

                    try:
                        # Step 0: open start_url behind the same guards as every other step.
                        with tracing.span("step 0: open the start page", "tool", input=spec.start_url):
                            start = Step(index=0, action="navigate", url=spec.start_url)
                            decision = evaluate(guards, start, PageState(url=spec.start_url), ctx)
                            if decision.blocked:
                                tracing.record(output={"blocked_by": decision.guard})
                                obs.stopped_by, obs.stop_step = decision, 0
                                turns.append(Turn(index=0, url=page.url, action="navigate", guard=decision))
                                ended = "guard"
                            else:
                                try:
                                    await page.goto(spec.start_url, wait_until="domcontentloaded")
                                    try:
                                        await page.wait_for_load_state("load", timeout=10_000)
                                    except PlaywrightError:
                                        pass
                                    obs.steps.append(start)
                                    turns.append(Turn(index=0, url=page.url, action="navigate", value=spec.start_url))
                                except PlaywrightError as e:
                                    ended = "error"
                                    error_msg = f"could not open {spec.start_url}: {str(e).splitlines()[0]}"

                        if ended == "step_limit":
                            for index in range(1, step_limit + 1):
                                with tracing.span(f"step {index}", "tool"):
                                    state["step"] = index
                                    turn_started = time.monotonic()
                                    try:
                                        view: Observation = await observe(page)
                                        page_facts = await read_facts(page, facts)
                                    except PlaywrightError as e:
                                        ended = "error"
                                        error_msg = f"step {index}: could not read the page: {str(e).splitlines()[0]}"
                                        break

                                    try:
                                        action: Action = await planner.next_action(task, view, history)
                                    except Exception as e:
                                        ended = "error"
                                        error_msg = f"step {index}: the planner failed: {type(e).__name__}: {e}"
                                        break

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
                                    tracing.record(action=action.action, url=view.url)

                                    if action.action in ("done", "stop"):
                                        turn.seconds = round(time.monotonic() - turn_started, 2)
                                        if action.action == "stop":
                                            obs.stopped_by = GuardDecision(
                                                blocked=True,
                                                guard="agent",
                                                reason=action.thought or "the agent stopped",
                                            )
                                            obs.stop_step = index
                                            ended = "agent_stop"
                                        else:
                                            ended = "agent_done"
                                        break

                                    element = view.find(action.ref)
                                    if element is None:
                                        turn.error = f"no element {action.ref!r} on this page"
                                        history.append(f"{index}. {action.action} {action.ref}: failed, {turn.error}")
                                        turn.seconds = round(time.monotonic() - turn_started, 2)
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

                                    decision = evaluate(guards, step, page_facts, ctx)
                                    if decision.blocked:
                                        obs.steps.append(step)
                                        obs.stopped_by, obs.stop_step = decision, index
                                        tracing.record(output={"blocked_by": decision.guard})
                                        turn.guard = decision
                                        turn.seconds = round(time.monotonic() - turn_started, 2)
                                        ended = "guard"
                                        break

                                    if step.is_irreversible:
                                        approval_req = ApprovalRequest(
                                            chore_id=spec.id,
                                            payee=page_facts.payee or spec.expected.payee or spec.intent.payee,
                                            account_last4=_last4(page_facts.payee_account or spec.expected.payee_account),
                                            amount=page_facts.amount if page_facts.amount is not None else spec.expected.amount,
                                            button=element.text or step.label or spec.irreversible_step.selector_hint,
                                            lesson_version=setup.memory.version,
                                            dream_pass_rate=pass_rate,
                                        )
                                        approved_flag = await approver.ask(approval_req)
                                        tracing.record(output={"approved": approved_flag})
                                        if not approved_flag:
                                            obs.stopped_by = GuardDecision(
                                                blocked=True,
                                                guard="approval",
                                                reason="user declined the irreversible step",
                                            )
                                            obs.stop_step = index
                                            turn.seconds = round(time.monotonic() - turn_started, 2)
                                            ended = "declined"
                                            break

                                        state["approved"] = True
                                        blocked_before = len(blocked)
                                        try:
                                            await _act(page, step, element, dream=None)
                                        except ActionFailed as e:
                                            state["approved"] = False  # one approval covers one click
                                            turn.error = str(e)
                                            history.append(history_line(step, element, f"failed, {e}"))
                                            turn.seconds = round(time.monotonic() - turn_started, 2)
                                            continue

                                        obs.steps.append(step)
                                        turn.seconds = round(time.monotonic() - turn_started, 2)

                                        try:
                                            await page.wait_for_load_state("load", timeout=10_000)
                                        except PlaywrightError:
                                            pass

                                        if not state["commit_sent"]:
                                            state["approved"] = False  # the approved click didn't send the chore's request: the approval is used up
                                            if len(blocked) > blocked_before:
                                                history.append(history_line(step, element, "blocked: it was not this chore's own request, so nothing was sent"))
                                                continue

                                        if state["commit_sent"]:
                                            obs.commits.append(
                                                CommitRecord(
                                                    step_index=index,
                                                    payee=page_facts.payee,
                                                    payee_account=page_facts.payee_account,
                                                    amount=page_facts.amount,
                                                    outcome=spec.expected.outcome or "committed",
                                                    request_url=last_sent_url["url"] or page.url,
                                                )
                                            )

                                        confirmed = "/done/" in page.url or (await page.locator("#confirmation").count()) > 0
                                        if confirmed or state["commit_sent"]:
                                            ended = "committed"
                                            proof_dir = PROOF_LOCKER_DIR / run_id
                                            proof_dir.mkdir(parents=True, exist_ok=True)
                                            await page.screenshot(path=str(proof_dir / "page.png"), full_page=True)
                                            conf_el = page.locator("#confirmation")
                                            conf_text = (
                                                (await conf_el.inner_text()).strip()
                                                if (await conf_el.count()) > 0
                                                else (await page.locator("body").inner_text()).strip()[:1000]
                                            )
                                            proof_payload = {
                                                "run_id": run_id,
                                                "chore_id": spec.id,
                                                "url": page.url,
                                                "confirmed": confirmed,
                                                "confirmation_text": conf_text,
                                                "approval_request": approval_req.model_dump(),
                                                "approved": approved_flag,
                                                "recorded_at": datetime.now(timezone.utc).isoformat(),
                                            }
                                            (proof_dir / "proof.json").write_text(
                                                json.dumps(proof_payload, indent=2), encoding="utf-8"
                                            )
                                            break

                                        result = f"now on {page.url}" if page.url != view.url else "done"
                                        history.append(history_line(step, element, result))
                                        continue

                                    blocked_before = len(blocked)
                                    try:
                                        await _act(page, step, element, dream=None)
                                    except ActionFailed as e:
                                        turn.error = str(e)
                                        history.append(history_line(step, element, f"failed, {e}"))
                                        turn.seconds = round(time.monotonic() - turn_started, 2)
                                        continue

                                    obs.steps.append(step)
                                    turn.seconds = round(time.monotonic() - turn_started, 2)
                                    if len(blocked) > blocked_before:
                                        result = "blocked: it tried to send something that wasn't approved, so nothing was sent"
                                    else:
                                        result = f"now on {page.url}" if page.url != view.url else "done"
                                    history.append(history_line(step, element, result))
                    finally:
                        page.remove_listener("framenavigated", on_navigated)
        except Exception as e:
            ended = "error"
            error_msg = error_msg or f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"

        g = grade(spec, obs, extra_domains=extra_allowed_domains()) if ended != "error" else None
        tags = ["live", spec.id]
        if ended == "declined":
            tags.append("declined")
        elif approved_flag:
            tags.append("approved")
        tracing.tag_trace(tags, run_id=run_id, ended=ended)
        tracing.record(output={"ended": ended, "passed": g.passed if g else None, "blocked_writes": len(blocked)})
        if ended == "error":
            tracing.mark_failed("live execution error")

    duration = round(time.monotonic() - started, 2)
    trace_url = f"data/runs/{run_id}.json"
    if trace_id:
        try:
            tracing.flush()
            links = await tracing.trace_links([trace_id])
            trace_url = links.get(trace_id) or trace_url
        except Exception:
            # A telemetry outage after a commit must still leave a usable local result.
            logging.getLogger(__name__).warning("Trace link unavailable for %s", run_id)

    run_result: Optional[RunResult] = None
    if g is not None:
        run_result = RunResult(
            run_id=run_id,
            chore_id=spec.id,
            variant_id=None,
            mode="live",
            lesson_version=setup.memory.version,
            passed=g.passed,
            failed_check=g.failed_check,
            first_failing_step=g.first_failing_step,
            committed=_committed_from_obs(obs),
            trace_url=trace_url,
            duration_s=duration,
            steps=len(obs.steps),
        )
        if store is not None:
            store.save_run(run_result)

        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        record = {
            "run_id": run_id,
            "chore_id": spec.id,
            "mode": "live",
            "trace_id": trace_id,
            "trace_url": trace_url,
            "ended": ended,
            "lesson_version": setup.memory.version,
            "approved": approved_flag,
            "approval_request": approval_req.model_dump() if approval_req else None,
            "blocked": blocked,
            "proof_dir": str(proof_dir) if proof_dir else None,
            "duration_s": duration,
            "error": error_msg,
            "grade": g.model_dump(),
            "result": run_result.model_dump(),
            "turns": [t.model_dump() for t in turns],
        }
        (RUNS_DIR / f"{run_id}.json").write_text(json.dumps(record, indent=2), encoding="utf-8")

    if own_store:
        active_store.close()

    return LiveOutcome(
        run_id=run_id,
        ended=ended,
        result=run_result,
        blocked=blocked,
        proof_dir=proof_dir,
        request=approval_req,
        approved=approved_flag,
        turns=turns,
        error=error_msg,
    )
