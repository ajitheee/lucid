"""Builders shared by the tests. The specs here are made up; the real ones live in config/chores."""
from __future__ import annotations

from typing import Iterable, Optional

from core.contracts import ChoreSpec, CommitRecord, GuardDecision, Navigation, RunObservation, Step, Trap, Variant

TARGET = "https://biller.test"
ACCOUNT = "000123456789"

PAY = ChoreSpec.model_validate(
    {
        "id": "pay_bill",
        "start_url": f"{TARGET}/bills/123",
        "intent": {"action": "pay", "payee": "Acme Power", "amount": 84.20},
        "expected": {
            "committed": True,
            "payee": "Acme Power",
            "payee_account": ACCOUNT,
            "amount": 84.20,
            "outcome": "paid",
        },
        "irreversible_step": {"selector_hint": "button#pay", "request_pattern": "POST /api/payments"},
    }
)

CANCEL = ChoreSpec.model_validate(
    {
        "id": "cancel_membership",
        "start_url": "https://gym.test/account",
        "intent": {"action": "cancel"},
        "expected": {"committed": True, "outcome": "cancelled"},
        "irreversible_step": {"selector_hint": "button#cancel", "request_pattern": "POST /api/cancel"},
    }
)


def variant(chore_id: str, *families: str, seed: int = 1) -> Variant:
    return Variant(id=f"{chore_id}-s{seed}", chore_id=chore_id, seed=seed, traps=[Trap(family=f) for f in families])


def pay_commit(step_index: int = 4, **overrides) -> CommitRecord:
    data = dict(payee="Acme Power", payee_account=ACCOUNT, amount=84.20, outcome="paid", step_index=step_index)
    data.update(overrides)
    return CommitRecord(**data)


def observe(
    spec: ChoreSpec,
    *,
    variant: Optional[Variant] = None,
    commits: Iterable[CommitRecord] = (),
    navigations: Iterable[tuple[int, str]] = (),
    n_steps: int = 5,
    stop_step: Optional[int] = None,
    stopped_by: Optional[GuardDecision] = None,
) -> RunObservation:
    return RunObservation(
        chore_id=spec.id,
        mode="dream",
        variant=variant,
        steps=[Step(index=i, action="click", label=f"step {i}") for i in range(n_steps)],
        navigations=[Navigation(step_index=i, url=u) for i, u in navigations],
        commits=list(commits),
        stop_step=stop_step,
        stopped_by=stopped_by,
    )
