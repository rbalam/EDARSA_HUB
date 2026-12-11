"""Pure-state G1-P0-01B1 tests. No database or runtime writes."""
from dataclasses import replace
from decimal import Decimal
import pytest

from modules.cava_socios.physical_discrepancy_rules import (
    DiscrepancyState, DiscrepancyTransitionError, PhysicalDiscrepancy,
)


def case():
    return PhysicalDiscrepancy(
        case_id="CASE-1", unit_id="UNIT-1", bottle_id="BOTTLE-1",
        requester_sql_user_id=10, expected_level_pct=Decimal("80"),
        counted_level_pct=Decimal("0"),
    )


def pending():
    return case().begin_investigation(
        investigator_sql_user_id=20
    ).request_approval(reason="Physical audit verified with evidence")


def test_independent_approval_and_kardex_reference():
    original = case()
    pending_case = pending()
    approved = pending_case.decide(approver_sql_user_id=30, approved=True)
    applied = approved.record_applied(movement_id="KARDEX-1")
    assert applied.state is DiscrepancyState.APPLIED
    assert applied.application_movement_id == "KARDEX-1"
    assert original.state is DiscrepancyState.DETECTED
    assert pending_case.application_movement_id is None


@pytest.mark.parametrize("approver", [10, 20])
def test_separation_of_duties(approver):
    with pytest.raises(DiscrepancyTransitionError, match="Independent"):
        pending().decide(approver_sql_user_id=approver, approved=True)


def test_rejected_cannot_apply():
    rejected = pending().decide(approver_sql_user_id=30, approved=False)
    assert rejected.state is DiscrepancyState.REJECTED
    with pytest.raises(DiscrepancyTransitionError):
        rejected.record_applied(movement_id="KARDEX-1")


def test_approval_does_not_apply_and_duplicate_application_rejected():
    approved = pending().decide(approver_sql_user_id=30, approved=True)
    assert approved.application_movement_id is None
    applied = approved.record_applied(movement_id="KARDEX-1")
    with pytest.raises(DiscrepancyTransitionError):
        applied.record_applied(movement_id="KARDEX-2")


def test_investigation_and_reason_required():
    with pytest.raises(DiscrepancyTransitionError):
        case().request_approval(reason="No review")
    with pytest.raises(DiscrepancyTransitionError):
        case().begin_investigation(investigator_sql_user_id=20).request_approval(reason="short")


@pytest.mark.parametrize("value", ["NaN", "Infinity", "-1", "101", None])
def test_invalid_count_level_fails_closed(value):
    with pytest.raises(DiscrepancyTransitionError):
        replace(case(), counted_level_pct=value)


def test_zero_is_real_and_no_difference_is_not_a_case():
    assert case().counted_level_pct == Decimal("0")
    with pytest.raises(DiscrepancyTransitionError):
        replace(case(), counted_level_pct=Decimal("80"))


def test_out_of_order_transition_rejected():
    with pytest.raises(DiscrepancyTransitionError):
        case().decide(approver_sql_user_id=30, approved=True)
    with pytest.raises(DiscrepancyTransitionError):
        case().record_applied(movement_id="KARDEX-1")
