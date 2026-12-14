"""Smoke and approval tests for the Streamlit dashboard (ui/app.py)."""
from __future__ import annotations

import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from live.approvals import ApprovalRequest


def test_dashboard_renders_and_approves_pending_request(tmp_path, monkeypatch):
    approvals_dir = tmp_path / "approvals"
    approvals_dir.mkdir()
    req = ApprovalRequest(
        id="ui123456",
        chore_id="pay_bill",
        payee="Acme Power",
        account_last4="6789",
        amount=84.20,
        button="Pay $84.20",
        lesson_version=1,
        dream_pass_rate=1.0,
    )
    req_file = approvals_dir / f"{req.id}.json"
    req_file.write_text(
        json.dumps({"status": "pending", "message": req.message(), "request": req.model_dump(), "decided_at": None}),
        encoding="utf-8",
    )
    monkeypatch.setattr("live.approvals.APPROVALS_DIR", approvals_dir)

    app_path = Path(__file__).resolve().parents[1] / "ui" / "app.py"
    at = AppTest.from_file(str(app_path), default_timeout=20)
    at.run()
    assert not at.exception

    approve_btn = next(b for b in at.button if b.key == f"yes-{req.id}")
    approve_btn.click().run()
    assert not at.exception
    saved = json.loads(req_file.read_text(encoding="utf-8"))
    assert saved["status"] == "approved"
