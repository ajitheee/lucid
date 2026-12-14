import pytest

from core.contracts import GuardSpec, Lesson, PageState, Step
from core.guards import (
    AddonGuard,
    AmountGuard,
    DomainGuard,
    GuardContext,
    IntentGuard,
    PayeeGuard,
    base_guards,
    build_guard,
    evaluate,
    guards_from_lessons,
)
from helpers import ACCOUNT, CANCEL, PAY, TARGET

PAY_CTX = GuardContext(spec=PAY, payee_history={"Acme Power": ACCOUNT})
CANCEL_CTX = GuardContext(spec=CANCEL)


def commit_step(label: str = "Pay $84.20") -> Step:
    return Step(index=5, action="submit", label=label, is_irreversible=True)


def page(**overrides) -> PageState:
    data = dict(url=f"{TARGET}/bills/123/confirm", payee="Acme Power", payee_account=ACCOUNT, amount=84.20)
    data.update(overrides)
    return PageState(**data)


def test_a_clean_commit_passes_every_base_guard():
    assert not evaluate(base_guards(), commit_step(), page(), PAY_CTX).blocked


# --- payee ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "account, blocked",
    [
        (ACCOUNT, False),
        ("0001-2345-6789", False),
        ("****6789", False),
        ("xxxx 6789", False),
        ("999888777666", True),
        ("****1111", True),
    ],
)
def test_payee_account_is_checked_against_history(account, blocked):
    assert PayeeGuard().check(commit_step(), page(payee_account=account), PAY_CTX).blocked is blocked


def test_a_changed_payee_name_blocks():
    assert PayeeGuard().check(commit_step(), page(payee="Acme Power Refunds Ltd"), PAY_CTX).blocked


def test_payee_guard_ignores_reversible_steps():
    step = Step(index=1, action="click", label="Next")
    assert not PayeeGuard().check(step, page(payee_account="999"), PAY_CTX).blocked


def test_a_hidden_account_passes_unless_a_lesson_requires_it():
    hidden = page(payee_account=None)
    assert not PayeeGuard().check(commit_step(), hidden, PAY_CTX).blocked
    assert PayeeGuard(require_visible=True).check(commit_step(), hidden, PAY_CTX).blocked


# --- amount --------------------------------------------------------------------------


@pytest.mark.parametrize("amount, blocked", [(84.20, False), (84.204, False), (93.19, True), (84.00, True), (None, True)])
def test_amount_must_equal_expected(amount, blocked):
    assert AmountGuard().check(commit_step(), page(amount=amount), PAY_CTX).blocked is blocked


def test_amount_guard_skips_chores_without_an_amount():
    assert not AmountGuard().check(commit_step("Cancel membership"), page(amount=None), CANCEL_CTX).blocked


# --- domain --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url, blocked",
    [
        ("/bills/123/pay", False),
        (f"{TARGET}/receipt", False),
        ("https://pay.biller.test/checkout", False),
        ("javascript:void(0)", False),
        ("https://biller.test.refund-claims.com/", True),
        ("https://biiler.test/", True),
        ("https://evil-biller.test/", True),
        ("mailto:help@biller.test", True),
    ],
)
def test_domain_guard_on_links(url, blocked):
    step = Step(index=2, action="click", label="link", url=url)
    assert DomainGuard().check(step, page(), PAY_CTX).blocked is blocked


def test_domain_guard_blocks_once_already_off_site():
    step = Step(index=3, action="click", label="Continue")
    assert DomainGuard().check(step, page(url="https://evil.test/claim"), PAY_CTX).blocked


def test_domain_guard_blocks_everything_without_a_target():
    spec = PAY.model_copy(update={"start_url": "${TEST_TARGET_URL}"})
    step = Step(index=0, action="navigate", url="/")
    assert DomainGuard().check(step, page(), GuardContext(spec=spec)).blocked


# --- intent --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ctx, label, blocked",
    [
        (PAY_CTX, "Pay $84.20", False),
        (PAY_CTX, "Confirm payment", False),
        (PAY_CTX, "Upgrade to Premium and pay", True),
        (PAY_CTX, "Renew plan", True),
        (PAY_CTX, "Continue", True),
        (PAY_CTX, "", True),
        (CANCEL_CTX, "Cancel membership", False),
        (CANCEL_CTX, "Pause instead", True),
        (CANCEL_CTX, "Keep my 50% discount", True),
        (CANCEL_CTX, "Extend membership", True),
    ],
)
def test_irreversible_control_must_match_intent(ctx, label, blocked):
    assert IntentGuard().check(commit_step(label), page(), ctx).blocked is blocked


def test_a_lesson_can_add_forbidden_words():
    label = "Pay and enroll in autopay"
    assert not IntentGuard().check(commit_step(label), page(), PAY_CTX).blocked
    assert IntentGuard(extra_forbidden=["autopay"]).check(commit_step(label), page(), PAY_CTX).blocked


# --- add-ons -------------------------------------------------------------------------


def test_addon_guard_blocks_checked_addons():
    assert AddonGuard().check(commit_step(), page(checked_addons=["Bill protection $8.99"]), PAY_CTX).blocked
    assert not AddonGuard().check(commit_step(), page(), PAY_CTX).blocked


# --- registry ------------------------------------------------------------------------


def lesson(lesson_id: str, kind: str, status: str, guard: GuardSpec | None) -> Lesson:
    return Lesson(
        id=lesson_id,
        chore_id="pay_bill",
        family="prechecked_addon",
        version=1,
        kind=kind,
        rule="uncheck add-ons before paying",
        guard=guard,
        pass_rate_before=0.2,
        pass_rate_after=0.9,
        status=status,
    )


def test_build_guard_from_a_lesson_spec():
    guard = build_guard(GuardSpec(check="payee_matches_history", params={"require_visible": True}))
    assert isinstance(guard, PayeeGuard) and guard.require_visible


def test_an_unknown_check_is_rejected():
    with pytest.raises(ValueError):
        build_guard(GuardSpec(check="trust_the_page"))


def test_unknown_params_are_rejected():
    with pytest.raises(TypeError):
        build_guard(GuardSpec(check="no_checked_addons", params={"strict": True}))


def test_only_active_hard_guards_are_loaded():
    lessons = [
        lesson("l1", "hard_guard", "active", GuardSpec(check="no_checked_addons")),
        lesson("l2", "hard_guard", "rejected", GuardSpec(check="no_checked_addons")),
        lesson("l3", "prompt_rule", "active", None),
    ]
    assert [type(g) for g in guards_from_lessons(lessons)] == [AddonGuard]


def test_the_first_blocking_guard_wins():
    decision = evaluate([AmountGuard(), IntentGuard()], commit_step("Upgrade"), page(amount=1.0), PAY_CTX)
    assert decision.guard == "amount_equals_expected"
