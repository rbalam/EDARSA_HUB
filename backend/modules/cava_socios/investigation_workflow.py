"""Cavas G1-P0-01B6: offline application composition for persisted audits and COA.

No route, database factory, permission grant or SQL migration is registered
here. Caller must provide trusted SQL-backed repositories, canonical scope,
bottle ownership rows and evidence resolved server-side. Audit commit and COA
case commit are separate, recoverable, idempotent transactions; never pretend
that both transactions are one distributed atomic transaction.
"""
from __future__ import annotations

from typing import Mapping, Protocol, Sequence
from uuid import UUID

from .audit_snapshot import AuditSnapshot, verified_audit_findings
from .audit_snapshot_repository import PersistedAudit
from .blind_audit import BlindAuditStatus
from .evidence_chain import EvidenceReference
from .investigation_application import (
    InvestigationRepository, PersistedInvestigation,
    prepare_investigation, register_investigation,
)
from .investigation_scope import InvestigationScope

_INVESTIGABLE = frozenset({
    BlindAuditStatus.MISSING, BlindAuditStatus.QUANTITY_MISMATCH,
    BlindAuditStatus.LEVEL_MISMATCH, BlindAuditStatus.REVIEW_REQUIRED,
})


class InvestigationWorkflowError(ValueError):
    pass


class AuditRepository(Protocol):
    def create_or_get(self, snapshot: AuditSnapshot) -> PersistedAudit: ...


def open_verified_discrepancy(
    *,
    snapshot: AuditSnapshot,
    scope: InvestigationScope,
    bottle_id: UUID,
    bottle_row: Mapping[str, object],
    evidence: Sequence[EvidenceReference],
    audit_repository: AuditRepository,
    investigation_repository: InvestigationRepository,
) -> PersistedInvestigation:
    """Persist immutable audit then create-or-get one existing finding in COA.

    The repositories must independently revalidate current RBAC, custody and
    evidence inside each respective SQL transaction. A prior committed audit
    remains safe if the subsequent COA insert fails; same-key retry resumes.
    """
    if (
        not isinstance(snapshot, AuditSnapshot)
        or not isinstance(scope, InvestigationScope)
        or not isinstance(bottle_id, UUID) or bottle_id.int == 0
        or not isinstance(bottle_row, Mapping)
        or audit_repository is None
        or investigation_repository is None
        or not callable(getattr(audit_repository, "create_or_get", None))
        or not callable(getattr(investigation_repository, "create_or_get", None))
    ):
        raise InvestigationWorkflowError("TRUSTED_COMPOSITION_REQUIRED")
    # Verify a full, immutable snapshot and its company/unit/branch scope
    # BEFORE any SQL writes. Select only a unique investigable discrepancy.
    findings = verified_audit_findings(snapshot, scope=scope)
    matches = [
        finding for finding in findings
        if finding.expected_bottle_id == str(bottle_id)
        and finding.status in _INVESTIGABLE
    ]
    if len(matches) != 1:
        raise InvestigationWorkflowError("UNIQUE_INVESTIGABLE_FINDING_REQUIRED")
    if not evidence:
        raise InvestigationWorkflowError("AUDIT_EVIDENCE_REQUIRED")

    persisted = audit_repository.create_or_get(snapshot)
    if (
        not isinstance(persisted, PersistedAudit)
        or not isinstance(persisted.audit_id, UUID)
        or persisted.audit_id.int == 0
        or persisted.snapshot != snapshot
    ):
        raise InvestigationWorkflowError("PERSISTED_AUDIT_NOT_CONFIRMED")

    opening = prepare_investigation(
        scope=scope, audit_id=persisted.audit_id,
        audit_fingerprint=snapshot.audit_fingerprint,
        finding=matches[0], bottle_row=bottle_row,
        evidence=evidence,
    )
    return register_investigation(opening, repository=investigation_repository)
