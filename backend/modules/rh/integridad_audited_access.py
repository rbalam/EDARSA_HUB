"""Offline RH confidential-access transaction contract; NOT connected to routes.

No SQL connection, write or confidential payload reader is implemented here.
A later, separately authorized gate must implement this port using the canonical
EDARSAHUB SQL transaction infrastructure and demonstrate real concurrency safety.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from uuid import UUID

from modules.rh.integridad_access_policy import CaseAction


@dataclass(frozen=True)
class AuditedAccessReceipt:
    """Attestation returned only by a future server-owned canonical SQL port.

    The port must enforce all checks *inside the same isolation-protected
    transaction* that writes RH_Integridad_CasoAccesoAuditoria and reads data.
    A receipt alone never authorizes a route to release case information.
    """
    actor_id: int
    case_id: UUID
    action: CaseAction
    effective_rbac_checked: bool
    enterprise_scope_checked: bool
    unit_scope_checked: bool
    case_assignment_checked: bool
    independent_conflict_review_checked: bool
    no_revocation_checked: bool
    case_active_checked: bool
    audit_record_committed: bool
    protected_read_in_same_transaction: bool
    transaction_committed: bool


class CanonicalAuditedCaseTransaction(Protocol):
    """Future server-owned port, never HTTP/JWT supplied.

    Must revalidate effective canonical SQL RBAC, actor activity, enterprise
    and unit scope, active confidential case, independent conflict reviewer,
    assignment, and any permanent revocation, all in an isolated transaction.
    Must insert required audit record and perform protected read in SAME
    transaction. On any failure must roll back and release no payload.
    Do not use the HRLectura read-only connection for audit writes.
    """
    def authorize_audit_and_read(
        self, *, actor_id: int, case_id: UUID, action: CaseAction
    ) -> AuditedAccessReceipt | None:
        ...


@dataclass(frozen=True)
class AuditedAccessGateResult:
    verified_contract: bool
    release_enabled: bool
    reason_code: str


def validate_offline_audited_access(
    *, actor_id: int, case_id: UUID, action: CaseAction,
    transaction_port: CanonicalAuditedCaseTransaction | None = None,
) -> AuditedAccessGateResult:
    """Validate the offline contract, never enable protected data release.

    An arbitrary injected Python port is NOT proof of a durable SQL commit.
    This function always keeps release_enabled=False until a separate gate
    certifies a server-owned port and independently wires confidential routes.
    """
    def deny(reason: str) -> AuditedAccessGateResult:
        return AuditedAccessGateResult(False, False, reason)

    if type(actor_id) is not int or actor_id <= 0:
        return deny("INVALID_ACTOR")
    if not isinstance(case_id, UUID) or case_id.int == 0:
        return deny("INVALID_CASE")
    if not isinstance(action, CaseAction):
        return deny("INVALID_ACTION")
    if transaction_port is None:
        return deny("TRANSACTION_PORT_NOT_CONFIGURED")
    try:
        receipt = transaction_port.authorize_audit_and_read(
            actor_id=actor_id, case_id=case_id, action=action
        )
        if not isinstance(receipt, AuditedAccessReceipt):
            return deny("AUDIT_RECEIPT_UNAVAILABLE")
        if receipt.actor_id != actor_id or receipt.case_id != case_id or receipt.action is not action:
            return deny("AUDIT_RECEIPT_IDENTITY_MISMATCH")
        attestations = (
            receipt.effective_rbac_checked, receipt.enterprise_scope_checked,
            receipt.unit_scope_checked, receipt.case_assignment_checked,
            receipt.independent_conflict_review_checked,
            receipt.no_revocation_checked, receipt.case_active_checked,
            receipt.audit_record_committed,
            receipt.protected_read_in_same_transaction,
            receipt.transaction_committed,
        )
        if any(value is not True for value in attestations):
            return deny("TRANSACTIONAL_SECURITY_NOT_VERIFIED")
        # Evidence from a mock/port is not an independently certified DB transaction.
        return AuditedAccessGateResult(True, False, "OFFLINE_CONTRACT_VERIFIED_NOT_ACTIVATED")
    except Exception:
        return deny("TRANSACTIONAL_ACCESS_UNAVAILABLE")
