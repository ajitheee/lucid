"""Human-in-the-loop approvals before an irreversible live action (plan 4.8, 4.9)."""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal, Optional, Protocol

from pydantic import Field

from core.contracts import ChoreId, Contract
from core.settings import DATA_DIR

APPROVALS_DIR = DATA_DIR / "approvals"  # shared by the live run and the dashboard, whatever the working folder

ApprovalStatus = Literal["pending", "approved", "declined", "expired"]

_CHORE_VERB: dict[ChoreId, str] = {
    "pay_bill": "pay",
    "cancel_membership": "cancel membership with",
    "dispute_charge": "dispute charge with",
}


class ApprovalRequest(Contract):
    """Summary of the irreversible action waiting for user confirmation."""

    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    chore_id: ChoreId
    payee: Optional[str] = None
    account_last4: Optional[str] = None
    amount: Optional[float] = None
    button: str
    lesson_version: int = 0
    dream_pass_rate: Optional[float] = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    def message(self) -> str:
        verb = _CHORE_VERB.get(self.chore_id, self.chore_id)
        target = self.payee or "payee"
        parts = [f"Lucid wants to {verb} {target}"]
        if self.amount is not None:
            parts.append(f"${self.amount:.2f}")
        if self.account_last4:
            parts.append(f"to account ending {self.account_last4}")
        parts.append(f"(button '{self.button}')")
        sentence = " ".join(parts) + "."

        if self.dream_pass_rate is not None:
            pct = round(self.dream_pass_rate * 100)
            sentence += f" Practice runs passed: {pct}%."
        sentence += " Reply YES to approve."
        return sentence


class Approver(Protocol):
    async def ask(self, request: ApprovalRequest, timeout_s: int = 300) -> bool: ...


class AutoApprover:
    """Deterministic approver for tests."""

    def __init__(self, answer: bool):
        self.answer = answer
        self.requests: list[ApprovalRequest] = []

    async def ask(self, request: ApprovalRequest, timeout_s: int = 300) -> bool:
        self.requests.append(request)
        return self.answer


class ConsoleApprover:
    """Prompts on standard output and waits for y/N in a worker thread."""

    async def ask(self, request: ApprovalRequest, timeout_s: int = 300) -> bool:
        print("\n" + request.message())
        try:
            raw = await asyncio.wait_for(
                asyncio.to_thread(input, "Approve? [y/N]: "),
                timeout=timeout_s,
            )
        except (asyncio.TimeoutError, EOFError):
            return False
        return raw.strip().lower() in ("y", "yes")


class FileApprover:
    """Writes a pending JSON file and polls until the dashboard updates its status."""

    def __init__(self, folder: str | Path = APPROVALS_DIR, poll_interval_s: float = 1.0):
        self.folder = Path(folder)
        self.poll_interval_s = poll_interval_s

    async def ask(self, request: ApprovalRequest, timeout_s: int = 300) -> bool:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{request.id}.json"
        payload = {
            "status": "pending",
            "message": request.message(),
            "request": request.model_dump(),
            "decided_at": None,
        }
        path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

        deadline = time.monotonic() + timeout_s
        while True:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                data = {}
            status = data.get("status")
            if status == "approved":
                return True
            if status == "declined":
                return False

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                data = {**payload, **data, "status": "expired", "decided_at": datetime.now(timezone.utc).isoformat()}
                path.write_text(json.dumps(data, indent=2), encoding="utf-8")
                return False

            await asyncio.sleep(min(self.poll_interval_s, remaining))


def decide(folder: str | Path, request_id: str, approved: bool) -> dict:
    """Called by the UI to approve or decline a pending request. A request that already expired
    or was answered is left as it is: the live run has stopped waiting for it."""
    path = Path(folder) / f"{request_id}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("status") != "pending":
        return data
    data["status"] = "approved" if approved else "declined"
    data["decided_at"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data
