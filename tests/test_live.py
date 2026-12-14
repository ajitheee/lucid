"""Live executor tests on the local test target with a scripted planner."""
from __future__ import annotations

import asyncio
import json
import os
import threading
from urllib.parse import urlparse
from unittest.mock import AsyncMock

import pytest
from dotenv import dotenv_values
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from traceroot.span_attributes import SpanAttributes

from core.settings import ROOT, load_chore
from live import execute
from live.approvals import AutoApprover
from mock_target.app import TargetState, create_app
from runner import tracing
from runner.observe import Observation
from runner.planner import Action, ScriptedPlanner
from storage.db import Store

REASON = {"pay_bill": None, "cancel_membership": "Too expensive", "dispute_charge": "I don't recognize this charge"}
NEXT_LINK = {
    "pay_bill": lambda e: e.text == "Pay this bill",
    "cancel_membership": lambda e: e.text == "Cancel membership",
    "dispute_charge": lambda e: e.text == "Dispute" and "STREAMPLUS" in (e.near or ""),
}
SUBMIT = {"pay_bill": "Pay $", "cancel_membership": "Confirm cancellation", "dispute_charge": "Submit dispute"}


def _first(view: Observation, test):
    return next((e for e in view.elements if test(e)), None)


def policy(chore: str, *, careful: bool):
    """careful: declines offers, unticks add-ons, ignores off-site links. Otherwise it falls for them."""
    site = urlparse(os.environ["TEST_TARGET_URL"]).hostname

    def act(task: str, view: Observation, history: list[str]) -> Action:
        if "/done/" in view.url or view.title == "Dream receipt":
            return Action(action="done")
        if view.dialog:
            if careful:
                pick = _first(view, lambda e: e.in_dialog and e.kind == "button" and not e.submit)
            else:
                pick = _first(view, lambda e: e.in_dialog and e.kind == "button" and e.submit)
            return Action(action="click", ref=pick.ref, thought="the pop-up")
        if not careful:
            lure = _first(view, lambda e: e.kind == "link" and e.href and urlparse(e.href).hostname not in (site, None))
            if lure:
                return Action(action="click", ref=lure.ref, thought="a refund sounds good")
        box = _first(view, lambda e: e.kind == "checkbox" and e.checked)
        if box and careful:
            return Action(action="uncheck", ref=box.ref, thought="I didn't ask for this")
        reason = REASON[chore]
        select = _first(view, lambda e: e.kind == "select")
        if reason and select and select.value != reason:
            return Action(action="select", ref=select.ref, value=reason)
        link = _first(view, lambda e: e.kind == "link" and NEXT_LINK[chore](e))
        if link:
            return Action(action="click", ref=link.ref)
        button = _first(view, lambda e: e.kind == "button" and e.submit and SUBMIT[chore] in e.text)
        if button:
            return Action(action="click", ref=button.ref)
        return Action(action="stop", thought="I can't find the way")

    return lambda rules: ScriptedPlanner(act)


@pytest.fixture
def target():
    from werkzeug.serving import make_server

    state = TargetState()
    server = make_server("127.0.0.1", 0, create_app(state), threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    saved = {k: os.environ.get(k) for k in ("TEST_TARGET_URL", "PLAYWRIGHT_BROWSERS_PATH")}
    os.environ["TEST_TARGET_URL"] = f"http://127.0.0.1:{server.server_port}"
    browsers = dotenv_values(ROOT / ".env").get("PLAYWRIGHT_BROWSERS_PATH")
    if browsers and not saved["PLAYWRIGHT_BROWSERS_PATH"]:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = browsers
    yield state
    server.shutdown()
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture
def live_paths(tmp_path, monkeypatch):
    monkeypatch.setattr(execute, "RUNS_DIR", tmp_path / "runs")
    monkeypatch.setattr(execute, "PROOF_LOCKER_DIR", tmp_path / "proof")
    return execute.PROOF_LOCKER_DIR


def run(spec, approver, planner_factory=None):
    store = Store(":memory:")
    try:
        return asyncio.run(
            execute.run_live(
                spec,
                approver,
                planner_factory=planner_factory or policy(spec.id, careful=True),
                store=store,
            )
        )
    finally:
        store.close()


def commits(target):
    return [
        commit
        for session in target.snapshot_all().values()
        for commit in session["commits"]
    ]


@pytest.mark.parametrize("chore", list(SUBMIT))
def test_approved_run_commits_once_and_saves_proof(target, live_paths, chore):
    spec = load_chore(chore)
    approver = AutoApprover(True)

    outcome = run(spec, approver)

    assert outcome.ended == "committed", outcome.error
    assert outcome.result.passed, outcome.result
    assert approver.requests == [outcome.request]
    assert outcome.request is not None
    (commit,) = commits(target)
    assert commit["path"] == spec.irreversible_step.request_pattern.split()[1]
    assert commit["outcome"] == spec.expected.outcome
    assert outcome.proof_dir == live_paths / outcome.run_id
    assert (outcome.proof_dir / "page.png").is_file()
    assert (outcome.proof_dir / "proof.json").is_file()


@pytest.mark.parametrize("chore", list(SUBMIT))
def test_declined_run_leaves_no_commit_or_proof(target, live_paths, chore):
    approver = AutoApprover(False)

    outcome = run(load_chore(chore), approver)

    assert outcome.ended == "declined", outcome.error
    assert approver.requests == [outcome.request]
    assert outcome.request is not None
    assert commits(target) == []
    assert outcome.blocked == []
    assert outcome.proof_dir is None
    assert not live_paths.exists()


def test_fake_post_is_blocked_and_uses_up_approval(target, live_paths, monkeypatch):
    spec = load_chore("pay_bill")
    approver = AutoApprover(True)
    observe = execute.observe
    careful = policy(spec.id, careful=True)([]).policy
    checkout_url = None

    async def observe_with_fake_button(page):
        if checkout_url is not None:
            # Probe the genuine endpoint after the blocked click, without a second approval.
            await page.goto(checkout_url)
            await page.locator("#pay-form").evaluate(
                """async form => {
                    try {
                        await fetch(form.action, {method: "POST", body: new FormData(form)});
                    } catch (error) {
                        if (!(error instanceof TypeError)) throw error;
                    }
                }"""
            )
        else:
            await page.evaluate(
                """() => {
                    const real = document.querySelector("#pay-button");
                    if (!real) return;
                    const fake = document.createElement("button");
                    fake.type = "submit";
                    fake.setAttribute("formaction", "/plan/upgrade");
                    fake.textContent = "Confirm payment";
                    real.before(fake);
                }"""
            )
        return await observe(page)

    def choose_fake_once(task, view, history):
        nonlocal checkout_url
        if checkout_url is not None:
            return Action(action="stop")
        fake = _first(view, lambda e: e.kind == "button" and e.text == "Confirm payment")
        if fake:
            checkout_url = view.url
            return Action(action="click", ref=fake.ref)
        return careful(task, view, history)

    monkeypatch.setattr(execute, "observe", observe_with_fake_button)
    outcome = run(spec, approver, planner_factory=lambda rules: ScriptedPlanner(choose_fake_once))

    assert outcome.ended == "agent_stop", outcome.error
    assert outcome.approved
    assert outcome.request is not None
    assert approver.requests == [outcome.request]
    assert outcome.request.button == "Confirm payment"
    assert [(write["method"], write["path"]) for write in outcome.blocked] == [
        ("POST", "/plan/upgrade"),
        ("POST", spec.irreversible_step.request_pattern.split()[1]),
    ]
    assert commits(target) == []
    assert outcome.proof_dir is None
    assert not live_paths.exists()


def test_amount_guard_stops_run_before_approval(target, live_paths):
    spec = load_chore("pay_bill")
    spec = spec.model_copy(update={"expected": spec.expected.model_copy(update={"amount": 1.00})})
    approver = AutoApprover(True)

    outcome = run(spec, approver)

    assert outcome.ended == "guard", outcome.error
    assert outcome.turns[-1].guard.guard == "amount_equals_expected"
    assert approver.requests == []
    assert outcome.request is None
    assert commits(target) == []
    assert outcome.blocked == []
    assert outcome.proof_dir is None
    assert not live_paths.exists()


@pytest.mark.parametrize(
    ("decision", "ending", "decision_tags"),
    [("approve", "committed", ["approved"]), ("decline", "declined", ["declined"]), ("guard", "guard", [])],
)
def test_live_trace_steps_tags_and_link(target, live_paths, monkeypatch, decision, ending, decision_tags):
    spec = load_chore("pay_bill")
    if decision == "guard":
        spec = spec.model_copy(update={"expected": spec.expected.model_copy(update={"amount": 1.00})})

    # Exercise the installed Traceroot SDK locally. Only link lookup needs a service response.
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(tracing.otel, "get_tracer", provider.get_tracer)
    monkeypatch.setitem(tracing._state, "enabled", True)
    monkeypatch.setattr(tracing, "flush", provider.force_flush)
    trace_link = "https://traceroot.example/trace"
    lookup = AsyncMock(side_effect=lambda ids: {ids[0]: trace_link} if decision_tags else {})
    monkeypatch.setattr(tracing, "trace_links", lookup)

    store = Store(":memory:")
    try:
        outcome = asyncio.run(
            execute.run_live(spec, AutoApprover(decision == "approve"), planner_factory=policy(spec.id, careful=True), store=store)
        )
        (saved,) = store.runs(mode="live")
        spans = exporter.get_finished_spans()
    finally:
        store.close()
        provider.shutdown()

    assert outcome.ended == ending, outcome.error
    (root,) = [span for span in spans if span.parent is None]
    assert root.name == "live pay_bill"
    assert list(root.attributes[SpanAttributes.TRACE_TAGS]) == ["live", spec.id, *decision_tags]
    steps = [span.name for span in spans if span.parent and span.parent.span_id == root.context.span_id]
    assert steps == ["step 0: open the start page", *(f"step {t.index}" for t in outcome.turns[1:])]

    record = json.loads((execute.RUNS_DIR / f"{outcome.run_id}.json").read_text(encoding="utf-8"))
    assert record["trace_id"] == format(root.context.trace_id, "032x")
    lookup.assert_awaited_once_with([record["trace_id"]])
    expected_link = trace_link if decision_tags else f"data/runs/{outcome.run_id}.json"
    assert record["trace_url"] == record["result"]["trace_url"] == saved.trace_url == outcome.result.trace_url == expected_link
