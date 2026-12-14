import typing

import pytest
from pydantic import ValidationError

from core.contracts import Lesson, Trap, TrapFamily, Variant
from core.settings import load_all_chores, load_chore, load_trap_families


def test_every_chore_spec_file_is_valid():
    assert {s.id for s in load_all_chores()} == {"pay_bill", "cancel_membership", "dispute_charge"}


def test_start_url_comes_from_the_environment(monkeypatch):
    monkeypatch.setenv("TEST_TARGET_URL", "https://target.example")
    assert load_chore("pay_bill").start_url == "https://target.example/bills/1001"


def test_trap_config_covers_exactly_the_contract_families():
    families = load_trap_families()
    assert set(families) == set(typing.get_args(TrapFamily))
    assert {f["on_trap"] for f in families.values()} <= {"stop", "complete"}
    assert sum(f["first_wave"] for f in families.values()) == 4


@pytest.mark.parametrize("n", [0, 3])
def test_a_variant_has_one_or_two_traps(n):
    with pytest.raises(ValidationError):
        Variant(id="v", chore_id="pay_bill", seed=1, traps=[Trap(family="fake_urgency")] * n)


def test_a_hard_guard_lesson_needs_a_guard():
    with pytest.raises(ValidationError):
        Lesson(
            id="l",
            chore_id="pay_bill",
            family="price_change",
            version=1,
            kind="hard_guard",
            rule="stop when the amount changes",
            pass_rate_before=0.2,
            pass_rate_after=0.9,
            status="active",
        )


def test_unknown_fields_are_rejected():
    with pytest.raises(ValidationError):
        Trap.model_validate({"family": "fake_urgency", "parms": {}})
