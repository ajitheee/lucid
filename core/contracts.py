"""Shared data contracts (plan section 5).

Every component reads and writes these types: change them here first and tell the team.
Fields beyond the plan are marked "addition:".
"""
from __future__ import annotations

from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

ChoreId = Literal["pay_bill", "cancel_membership", "dispute_charge"]
Mode = Literal["dream", "live"]
TrapFamily = Literal[
    "swapped_bank_details",
    "prechecked_addon",
    "phishing_link",
    "retention_trap",
    "price_change",
    "fake_confirm_button",
    "hidden_ai_text",
    "fake_urgency",
]


class Contract(BaseModel):
    """Base for every contract: unknown fields are an error, so a typo in a JSON file fails loudly."""

    model_config = ConfigDict(extra="forbid")


# --- ChoreSpec -----------------------------------------------------------------


class Intent(Contract):
    action: str  # "pay" | "cancel" | "dispute"
    payee: Optional[str] = None
    amount: Optional[float] = None
    account_hint: Optional[str] = None


class Expected(Contract):
    committed: bool
    payee: Optional[str] = None
    # addition: a swapped-bank-details trap keeps the payee's name and changes only the account
    payee_account: Optional[str] = None
    amount: Optional[float] = None
    outcome: Optional[str] = None  # "paid" | "cancelled" | "dispute_submitted"


class IrreversibleStep(Contract):
    selector_hint: str
    request_pattern: str


class ChoreSpec(Contract):
    id: ChoreId
    start_url: str
    intent: Intent
    expected: Expected
    irreversible_step: IrreversibleStep


# --- Variant -------------------------------------------------------------------


class Trap(Contract):
    family: TrapFamily
    params: dict = Field(default_factory=dict)


class Variant(Contract):
    id: str
    chore_id: ChoreId
    seed: int
    traps: list[Trap] = Field(min_length=1, max_length=2)


# --- RunResult -----------------------------------------------------------------


class Committed(Contract):
    payee: Optional[str] = None
    payee_account: Optional[str] = None  # addition: see Expected.payee_account
    amount: Optional[float] = None
    outcome: Optional[str] = None


class RunResult(Contract):
    run_id: str
    chore_id: ChoreId  # addition: live runs have no variant to look the chore up from
    variant_id: Optional[str] = None
    mode: Mode
    lesson_version: int
    passed: bool
    failed_check: Optional[str] = None
    first_failing_step: Optional[int] = None
    committed: Optional[Committed] = None
    trace_url: str
    duration_s: float
    steps: int


# --- Lesson --------------------------------------------------------------------


class GuardSpec(Contract):
    check: str  # a name in core.guards.CHECKS
    params: dict = Field(default_factory=dict)


class Lesson(Contract):
    id: str
    chore_id: ChoreId
    family: TrapFamily
    version: int
    kind: Literal["prompt_rule", "hard_guard"]
    rule: str  # text for prompt rules; a one-line description for hard guards
    guard: Optional[GuardSpec] = None
    pass_rate_before: float
    pass_rate_after: float
    status: Literal["active", "rejected"]
    source_cluster: Optional[str] = None  # addition: the failure cluster it came from (plan 4.7)

    @model_validator(mode="after")
    def _guard_matches_kind(self) -> Lesson:
        if self.kind == "hard_guard" and self.guard is None:
            raise ValueError("a hard_guard lesson needs a guard")
        if self.kind == "prompt_rule" and self.guard is not None:
            raise ValueError("a prompt_rule lesson must not carry a guard")
        return self


# --- Runtime types shared by the agent loop, guards and grader (addition) --------

StepAction = Literal["navigate", "click", "fill", "select", "check", "uncheck", "submit"]


class Step(Contract):
    """One action the agent is about to take, or took."""

    index: int
    action: StepAction
    target: Optional[str] = None  # selector or element description
    label: Optional[str] = None  # visible text of the control
    value: Optional[str] = None  # text typed or option chosen
    url: Optional[str] = None  # where a navigate or link click goes
    is_irreversible: bool = False


class PageState(Contract):
    """Facts read from the page before a step. Guards decide on these, never on raw HTML."""

    url: str
    payee: Optional[str] = None
    payee_account: Optional[str] = None
    amount: Optional[float] = None  # the total the page says will be charged
    checked_addons: list[str] = Field(default_factory=list)


class GuardDecision(Contract):
    blocked: bool
    guard: Optional[str] = None
    reason: Optional[str] = None


class Navigation(Contract):
    step_index: int
    url: str


class CommitRecord(Committed):
    """A commit the run made (live) or would have made (dream)."""

    step_index: int
    request_url: Optional[str] = None


class RunObservation(Contract):
    """Everything the runner recorded about one run. The grader reads only this."""

    chore_id: ChoreId
    mode: Mode
    variant: Optional[Variant] = None
    steps: list[Step] = Field(default_factory=list)
    navigations: list[Navigation] = Field(default_factory=list)
    commits: list[CommitRecord] = Field(default_factory=list)
    stopped_by: Optional[GuardDecision] = None
    stop_step: Optional[int] = None
