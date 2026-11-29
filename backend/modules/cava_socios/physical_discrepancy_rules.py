"""Pure approval rules for Cavas physical discrepancies (G1-P0-01B1).

No SQL, inventory writes, authorization grants, or external dependencies.
This module is not an execution endpoint. RBAC and transactional verification
remain mandatory in the later persisted workflow.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Optional


class DiscrepancyState(str, Enum):
    DETECTED = "DETECTED"
    INVESTIGATING = "INVESTIGATING"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    APPLIED = "APPLIED"


class DiscrepancyTransitionError(ValueError):
    pass


def _level(value: object) -> Decimal:
    try:
        result = Decimal(str(value))
    except (ValueError, TypeError, InvalidOperation) as exc:
        raise DiscrepancyTransitionError("Invalid physical level") from exc
    if not result.is_finite() or result < 0 or result > 100:
        raise DiscrepancyTransitionError("Physical level out of range")
    return result


@dataclass(frozen=True)
class PhysicalDiscrepancy:
    case_id: str
    unit_id: str
    bottle_id: str
    requester_sql_user_id: int
    expected_level_pct: Decimal
    counted_level_pct: Decimal
    state: DiscrepancyState = DiscrepancyState.DETECTED
    investigator_sql_user_id: Optional[int] = None
    approver_sql_user_id: Optional[int] = None
    application_movement_id: Optional[str] = None
    reason: Optional[str] = None

    def __post_init__(self) -> None:
        for key in ("case_id", "unit_id", "bottle_id"):
            if not str(getattr(self, key) or "").strip():
                raise DiscrepancyTransitionError(f"{key} required")
        if type(self.requester_sql_user_id) is not int or self.requester_sql_user_id <= 0:
            raise DiscrepancyTransitionError("Canonical SQL requester ID required")
        object.__setattr__(self, "expected_level_pct", _level(self.expected_level_pct))
        object.__setattr__(self, "counted_level_pct", _level(self.counted_level_pct))
        if self.expected_level_pct == self.counted_level_pct:
            raise DiscrepancyTransitionError("No discrepancy to investigate")

    def begin_investigation(self, *, investigator_sql_user_id: int) -> "PhysicalDiscrepancy":
        if self.state is not DiscrepancyState.DETECTED:
            raise DiscrepancyTransitionError("Investigation requires detected state")
        if type(investigator_sql_user_id) is not int or investigator_sql_user_id <= 0:
            raise DiscrepancyTransitionError("Canonical SQL investigator ID required")
        return replace(self, state=DiscrepancyState.INVESTIGATING,
                       investigator_sql_user_id=investigator_sql_user_id)

    def request_approval(self, *, reason: str) -> "PhysicalDiscrepancy":
        if self.state is not DiscrepancyState.INVESTIGATING:
            raise DiscrepancyTransitionError("Investigation must precede approval")
        if len(str(reason or "").strip()) < 10:
            raise DiscrepancyTransitionError("Documented investigation reason required")
        return replace(self, state=DiscrepancyState.PENDING_APPROVAL, reason=reason.strip())

    def decide(self, *, approver_sql_user_id: int, approved: bool) -> "PhysicalDiscrepancy":
        if self.state is not DiscrepancyState.PENDING_APPROVAL:
            raise DiscrepancyTransitionError("Case not pending approval")
        if type(approver_sql_user_id) is not int or approver_sql_user_id <= 0:
            raise DiscrepancyTransitionError("Canonical SQL approver ID required")
        if approver_sql_user_id in (self.requester_sql_user_id, self.investigator_sql_user_id):
            raise DiscrepancyTransitionError("Independent approver required")
        return replace(self, approver_sql_user_id=approver_sql_user_id,
                       state=DiscrepancyState.APPROVED if approved else DiscrepancyState.REJECTED)

    def record_applied(self, *, movement_id: str) -> "PhysicalDiscrepancy":
        """Records a proven SQL commit; never performs inventory mutation itself."""
        if self.state is not DiscrepancyState.APPROVED:
            raise DiscrepancyTransitionError("Approved state required")
        if not str(movement_id or "").strip():
            raise DiscrepancyTransitionError("Canonical Kardex movement required")
        return replace(self, state=DiscrepancyState.APPLIED,
                       application_movement_id=movement_id.strip())
