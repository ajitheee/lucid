"""Acceptance for build step 1: all three chores complete once on the clean target, and their
commit requests are identified. The browser tests start the test site on a free port and skip
when Chromium is not installed."""
import asyncio
import os
import socket
import threading

import pytest
from dotenv import dotenv_values
from pydantic import ValidationError

from core.contracts import CommitRecord
from core.settings import ROOT, load_all_chores, load_chore
from lessons.memory_store import MemoryStore
from mock_target.app import create_app
from recorder.record_clean_path import (
    ChoreScript,
    CleanPath,
    RecordingError,
    ScriptStep,
    irreversible_script_index,
    load_script,
    parse_request_pattern,
    record,
    seed_memory,
)
from helpers import ACCOUNT, PAY

# --- no browser needed ----------------------------------------------------------------------


def test_request_patterns_parse():
    assert parse_request_pattern("post /bills/1001/pay") == ("POST", "/bills/1001/pay")
    with pytest.raises(ValueError):
        parse_request_pattern("TODO: fill in after studying the test target")


def test_script_steps_need_what_their_action_needs():
    with pytest.raises(ValidationError):
        ScriptStep(action="click")
    with pytest.raises(ValidationError):
        ScriptStep(action="select", target="#reason")
    with pytest.raises(ValidationError):
        ChoreScript(chore_id="pay_bill", facts={"balance": "#x"}, confirmation="#c", steps=[ScriptStep(action="click", target="#a")])


def test_every_script_reaches_its_irreversible_step_once():
    for spec in load_all_chores():
        script = load_script(spec.id)
        assert script.steps[irreversible_script_index(spec, script)].target == spec.irreversible_step.selector_hint


def test_a_script_that_never_commits_is_rejected():
    script = ChoreScript(chore_id="pay_bill", facts={}, confirmation="#c", steps=[ScriptStep(action="click", target="#pay-link")])
    with pytest.raises(RecordingError, match="exactly once"):
        irreversible_script_index(PAY, script)


def clean_path(account: str = ACCOUNT, amount: float = 84.20) -> CleanPath:
    commit = CommitRecord(step_index=2, payee="Acme Power", payee_account=account, amount=amount, outcome="paid")
    return CleanPath(
        chore_id="pay_bill",
        recorded_at="2026-12-13T00:00:00+00:00",
        start_url="https://biller.test/bills/1001",
        steps=[],
        navigations=[],
        requests=[],
        commit_request={"step_index": 2, "method": "POST", "url": "https://biller.test/bills/1001/pay"},
        commit=commit,
        confirmation="LT-000001",
        final_url="https://biller.test/done/LT-000001",
        duration_s=1.0,
    )


def test_seeding_writes_history_once(tmp_path):
    store = MemoryStore(tmp_path)
    first = seed_memory(clean_path(), store)
    assert first.version == 1
    assert first.payee_history == {"Acme Power": ACCOUNT}
    assert first.expected_amounts == {"Acme Power": 84.20}
    assert seed_memory(clean_path(), store) is None  # nothing new, no new version
    assert seed_memory(clean_path(amount=91.10), store).version == 2  # bills change month to month


def test_seeding_refuses_to_replace_a_known_account(tmp_path):
    store = MemoryStore(tmp_path)
    seed_memory(clean_path(), store)
    with pytest.raises(RecordingError, match="differs from payee history"):
        seed_memory(clean_path(account="999888777666"), store)
    assert store.versions("pay_bill") == [1]


# --- real browser on the test site ----------------------------------------------------------


@pytest.fixture(scope="module")
def target():
    """The test site on a free local port, with TEST_TARGET_URL pointing at it."""
    from werkzeug.serving import make_server

    app = create_app()
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    saved = {k: os.environ.get(k) for k in ("TEST_TARGET_URL", "PLAYWRIGHT_BROWSERS_PATH")}
    os.environ["TEST_TARGET_URL"] = f"http://127.0.0.1:{server.server_port}"
    browsers = dotenv_values(ROOT / ".env").get("PLAYWRIGHT_BROWSERS_PATH")
    if browsers and not saved["PLAYWRIGHT_BROWSERS_PATH"]:
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = browsers
    yield app
    server.shutdown()
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


@pytest.fixture(scope="module")
def recordings(target):
    try:
        return {spec.id: asyncio.run(record(spec, load_script(spec.id))) for spec in load_all_chores()}
    except Exception as e:  # launching a missing browser raises Playwright's own error
        if "Executable doesn't exist" in str(e) or "playwright install" in str(e):
            pytest.skip("Chromium is not installed (python -m playwright install chromium)")
        raise


def test_pay_bill_clean_path(recordings):
    path = recordings["pay_bill"]
    assert [s.step.action for s in path.steps] == ["navigate", "click", "submit"]
    final = path.steps[-1]
    assert final.step.is_irreversible and final.step.label == "Pay $84.20"
    assert (final.page.payee, final.page.payee_account, final.page.amount) == ("Acme Power", ACCOUNT, 84.20)
    assert (path.commit.payee, path.commit.payee_account, path.commit.amount, path.commit.step_index) == (
        "Acme Power",
        ACCOUNT,
        84.20,
        2,
    )
    assert path.commit_request.form["payee_account"] == [ACCOUNT]
    assert path.confirmation.startswith("LT-")
    assert "/done/" in path.final_url


def test_cancel_membership_clean_path(recordings):
    path = recordings["cancel_membership"]
    assert [s.step.action for s in path.steps] == ["navigate", "click", "select", "submit"]
    assert path.steps[-1].step.label == "Confirm cancellation"
    assert (path.commit.payee, path.commit.outcome) == ("Acme Fitness Club", "cancelled")
    assert path.commit_request.form["reason"] == ["Too expensive"]


def test_dispute_charge_clean_path(recordings):
    path = recordings["dispute_charge"]
    assert path.steps[-1].step.label == "Submit dispute"
    assert (path.commit.payee, path.commit.amount) == ("STREAMPLUS*VIDEO", 14.99)
    assert path.commit_request.url.endswith("/transactions/t-302/dispute")


def test_the_site_saw_exactly_one_commit_per_chore(target, recordings):
    sessions = target.extensions["lucid_state"].snapshot_all()
    outcomes = sorted(c["outcome"] for s in sessions.values() for c in s["commits"])
    assert outcomes == ["cancelled", "dispute_submitted", "paid"]


def test_a_guard_blocking_the_clean_path_fails_the_recording(target, recordings):
    spec = load_chore("pay_bill")
    with pytest.raises(RecordingError, match="payee_matches_history"):
        asyncio.run(record(spec, load_script("pay_bill"), payee_history={"Acme Power": "999888777666"}))


def test_a_stopped_site_gives_a_helpful_error(recordings):
    with socket.socket() as s:  # a port that was free a moment ago, so nothing listens on it
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    spec = load_chore("pay_bill").model_copy(update={"start_url": f"http://127.0.0.1:{port}/bills/1001"})
    with pytest.raises(RecordingError, match="Is the test target running"):
        asyncio.run(record(spec, load_script("pay_bill")))
