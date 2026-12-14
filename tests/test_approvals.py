"""Tests for live/approvals.py. Async code runs with asyncio.run, like the rest of the suite
(no pytest-asyncio needed)."""
from __future__ import annotations

import asyncio
import json

from live.approvals import APPROVALS_DIR, ApprovalRequest, AutoApprover, FileApprover, decide


def _sample_request() -> ApprovalRequest:
    return ApprovalRequest(
        chore_id="pay_bill",
        payee="Acme Power",
        account_last4="6789",
        amount=84.20,
        button="Pay $84.20",
        lesson_version=1,
        dream_pass_rate=1.0,
    )


def test_message_includes_amount_and_last4():
    msg = _sample_request().message()
    assert msg == "Lucid wants to pay Acme Power $84.20 to account ending 6789 (button 'Pay $84.20'). Practice runs passed: 100%. Reply YES to approve."


def test_auto_approver():
    req = _sample_request()
    yes, no = AutoApprover(True), AutoApprover(False)
    assert asyncio.run(yes.ask(req)) is True
    assert asyncio.run(no.ask(req)) is False
    assert yes.requests == [req]


def _answer_soon(tmp_path, req, approved: bool):
    async def go():
        approver = FileApprover(folder=tmp_path, poll_interval_s=0.05)

        async def answer():
            target = tmp_path / f"{req.id}.json"
            while not target.exists():
                await asyncio.sleep(0.02)
            decide(tmp_path, req.id, approved=approved)

        task = asyncio.create_task(answer())
        result = await approver.ask(req, timeout_s=2)
        await task
        return result

    return asyncio.run(go())


def test_file_approver_approved(tmp_path):
    req = _sample_request()
    assert _answer_soon(tmp_path, req, True) is True
    saved = json.loads((tmp_path / f"{req.id}.json").read_text(encoding="utf-8"))
    assert saved["status"] == "approved" and saved["decided_at"]
    assert saved["request"]["amount"] == 84.20 and "84.20" in saved["message"]


def test_file_approver_declined(tmp_path):
    req = _sample_request()
    assert _answer_soon(tmp_path, req, False) is False
    saved = json.loads((tmp_path / f"{req.id}.json").read_text(encoding="utf-8"))
    assert saved["status"] == "declined"


def test_file_approver_timeout_and_a_late_answer_changes_nothing(tmp_path):
    req = _sample_request()
    approver = FileApprover(folder=tmp_path, poll_interval_s=0.05)
    assert asyncio.run(approver.ask(req, timeout_s=0.15)) is False
    saved = json.loads((tmp_path / f"{req.id}.json").read_text(encoding="utf-8"))
    assert saved["status"] == "expired"
    assert decide(tmp_path, req.id, approved=True)["status"] == "expired"  # too late: the run stopped waiting


def test_the_default_folder_is_the_projects_data_folder():
    assert FileApprover().folder == APPROVALS_DIR and APPROVALS_DIR.parts[-2:] == ("data", "approvals")
