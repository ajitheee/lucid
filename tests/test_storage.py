import pytest

from core.contracts import Committed, GuardSpec, Lesson, RunResult
from helpers import ACCOUNT, variant
from lessons.memory_store import LessonMemory, MemoryStore
from storage.db import Store


def run(run_id: str, passed: bool, version: int = 1, variant_id: str | None = "pay_bill-s1", mode: str = "dream") -> RunResult:
    return RunResult(
        run_id=run_id,
        chore_id="pay_bill",
        variant_id=variant_id,
        mode=mode,
        lesson_version=version,
        passed=passed,
        failed_check=None if passed else "amount_mismatch",
        committed=Committed(amount=84.2, outcome="paid") if passed else None,
        trace_url=f"https://traces.example/{run_id}",
        duration_s=12.5,
        steps=7,
    )


def rule(lesson_id: str = "l1") -> Lesson:
    return Lesson(
        id=lesson_id,
        chore_id="pay_bill",
        family="prechecked_addon",
        version=1,
        kind="prompt_rule",
        rule="Uncheck every optional add-on before paying.",
        pass_rate_before=0.3,
        pass_rate_after=0.9,
        status="active",
        source_cluster="prechecked_addon/amount_mismatch",
    )


def test_runs_round_trip_and_pass_rate():
    store = Store(":memory:")
    store.save_variant(variant("pay_bill", "phishing_link"))
    for i, ok in enumerate([True, False, True, True]):
        store.save_run(run(f"r{i}", ok))
    store.save_run(run("r9", False, version=2))
    store.save_run(run("live1", True, variant_id=None, mode="live"))

    assert store.pass_rate("pay_bill", 1) == 0.75
    assert store.pass_rate("pay_bill", 2) == 0.0
    assert store.pass_rate("pay_bill", 3) is None
    assert store.pass_rate("pay_bill", 1, variant_ids=["other"]) is None
    assert [r.run_id for r in store.runs(mode="live")] == ["live1"]
    assert store.runs(chore_id="pay_bill", lesson_version=1)[0].committed.amount == 84.2
    assert store.get_variant("pay_bill-s1").traps[0].family == "phishing_link"
    assert store.get_variant("missing") is None


def test_lessons_round_trip():
    store = Store(":memory:")
    guard = rule("l2").model_copy(update={"kind": "hard_guard", "guard": GuardSpec(check="no_checked_addons")})
    store.save_lesson(rule())
    store.save_lesson(guard)
    assert store.lessons("pay_bill") == [rule(), guard]
    assert store.lessons("pay_bill", status="rejected") == []


def test_memory_versions_are_immutable_and_rollback_adds_a_version(tmp_path):
    memory = MemoryStore(tmp_path)
    start = memory.latest("pay_bill")
    assert start.version == 0 and memory.versions("pay_bill") == []

    v1 = memory.save(start.model_copy(update={"payee_history": {"Acme Power": ACCOUNT}}), note="clean path recorded")
    assert (v1.version, v1.parent_version) == (1, None)

    v2 = memory.save(v1.model_copy(update={"prompt_rules": [rule()]}))
    assert (v2.version, v2.parent_version) == (2, 1)
    assert memory.latest("pay_bill").prompt_rules == [rule()]

    v3 = memory.rollback("pay_bill", 1)
    assert (v3.version, v3.parent_version, v3.note) == (3, 1, "rollback to v1")
    assert v3.prompt_rules == [] and v3.payee_history == {"Acme Power": ACCOUNT}
    assert memory.versions("pay_bill") == [1, 2, 3]
    assert memory.load("pay_bill", 2).prompt_rules == [rule()]


def test_memory_refuses_rejected_or_misfiled_lessons():
    with pytest.raises(ValueError):
        LessonMemory(chore_id="pay_bill", prompt_rules=[rule().model_copy(update={"status": "rejected"})])
    with pytest.raises(ValueError):
        LessonMemory(chore_id="pay_bill", hard_guards=[rule()])
