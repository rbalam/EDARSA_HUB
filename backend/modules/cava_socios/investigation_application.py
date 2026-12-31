"""Cavas -> COA investigation creation contract, with no implicit persistence.

Only trusted server-side audit findings, authenticated contextual RBAC and
canonical bottle/evidence records may enter this boundary. This is not a route,
an authorization decision, a SQL repository or a replacement for the Kardex.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import json
import re
from typing import Any, Mapping, Protocol, Sequence
from uuid import UUID

from .blind_audit import AuditFinding, BlindAuditStatus
from .evidence_chain import EvidenceKind, EvidenceReference, sha256_bytes, verify_chain
from .investigation_scope import InvestigationScope, bind_bottle_to_investigation
from .physical_discrepancy_rules import DiscrepancyState


class InvestigationApplicationError(ValueError):
    pass


class InvestigationPersistenceUnavailable(RuntimeError):
    pass


def _digest(value: Any) -> str:
    return sha256_bytes(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8"))


def _hash(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise InvestigationApplicationError("INVALID_AUDIT_FINGERPRINT")
    return value


def _level(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        raise InvestigationApplicationError("INVALID_LEVEL")
    try:
        level = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise InvestigationApplicationError("INVALID_LEVEL") from exc
    if not level.is_finite() or not 0 <= level <= 100:
        raise InvestigationApplicationError("INVALID_LEVEL")
    return "0" if level == 0 else format(level.normalize(), "f")


@dataclass(frozen=True)
class InvestigationOpening:
    scope: InvestigationScope
    audit_id: UUID
    bottle_id: UUID
    socio_id: UUID
    status: BlindAuditStatus
    expected_quantity: int
    observed_quantity: int
    expected_level_pct: str | None
    observed_level_pct: str | None
    observation_id: str | None
    reason: str
    audit_fingerprint: str
    evidence_ids: tuple[str, ...]
    evidence_chain_head: str
    idempotency_scope: str
    request_fingerprint: str
    state: DiscrepancyState = DiscrepancyState.DETECTED


@dataclass(frozen=True)
class PersistedInvestigation:
    expediente_id: int
    public_uuid: UUID
    idempotency_scope: str
    request_fingerprint: str


class InvestigationRepository(Protocol):
    def create_or_get(self, opening: InvestigationOpening) -> PersistedInvestigation:
        """Atomically create COA header, opening event and Cavas link in SQL.

        Enforce UNIQUE idempotency scope in SQL, check the stored fingerprint
        on retries and reject changed content. Revalidate RBAC, actor, canonical
        scope, bottle/socio ownership and persisted audit/evidence in the same
        authorized operation. Return only committed rows. Never adjust stock,
        charge, resolve an authorization or write a second expediente.
        """
        ...


def prepare_investigation(
    *, scope: InvestigationScope, audit_id: UUID, audit_fingerprint: str,
    finding: AuditFinding, bottle_row: Mapping[str, Any],
    evidence: Sequence[EvidenceReference],
) -> InvestigationOpening:
    """Prepare a stable opening from already resolved, server-side inputs.

    Opening a case does not authorize resolution. Missing/unknown levels stay
    unknown and unexpected bottles require identification first.
    """
    if not isinstance(scope, InvestigationScope):
        raise InvestigationApplicationError("CANONICAL_SCOPE_REQUIRED")
    if not isinstance(audit_id, UUID) or audit_id.int == 0:
        raise InvestigationApplicationError("PERSISTED_AUDIT_ID_REQUIRED")
    audit_fingerprint = _hash(audit_fingerprint)
    if not isinstance(finding, AuditFinding) or finding.status not in (
        BlindAuditStatus.MISSING, BlindAuditStatus.QUANTITY_MISMATCH,
        BlindAuditStatus.LEVEL_MISMATCH, BlindAuditStatus.REVIEW_REQUIRED,
    ):
        raise InvestigationApplicationError("INVESTIGABLE_FINDING_REQUIRED")
    try:
        bottle_id = UUID(str(finding.expected_bottle_id))
    except (ValueError, TypeError, AttributeError) as exc:
        raise InvestigationApplicationError("CANONICAL_BOTTLE_REQUIRED") from exc
    socio_id = bind_bottle_to_investigation(
        scope, bottle_id=bottle_id, bottle_row=bottle_row,
    )
    eq, oq = finding.expected_quantity, finding.observed_quantity
    if type(eq) is not int or eq != 1 or type(oq) is not int or oq < 0:
        raise InvestigationApplicationError("INVALID_BOTTLE_QUANTITY")
    el, ol = _level(finding.expected_level_pct), _level(finding.observed_level_pct)
    if finding.status is BlindAuditStatus.MISSING and (
        oq != 0 or ol is not None or finding.observation_id is not None
    ):
        raise InvestigationApplicationError("INCONSISTENT_MISSING_BOTTLE")
    if finding.status is not BlindAuditStatus.MISSING and (
        not isinstance(finding.observation_id, str) or not finding.observation_id.strip()
    ):
        raise InvestigationApplicationError("OBSERVATION_REQUIRED")
    if finding.status is BlindAuditStatus.QUANTITY_MISMATCH and eq == oq:
        raise InvestigationApplicationError("INCONSISTENT_QUANTITY_MISMATCH")
    if finding.status is BlindAuditStatus.LEVEL_MISMATCH and el == ol:
        raise InvestigationApplicationError("INCONSISTENT_LEVEL_MISMATCH")
    if not isinstance(finding.reason, str) or not finding.reason.strip():
        raise InvestigationApplicationError("FINDING_REASON_REQUIRED")
    refs = tuple(evidence)
    if not refs or not all(isinstance(x, EvidenceReference) for x in refs):
        raise InvestigationApplicationError("AUDIT_EVIDENCE_REQUIRED")
    if len({x.evidence_id for x in refs}) != len(refs):
        raise InvestigationApplicationError("DUPLICATE_EVIDENCE")
    for ref in refs:
        try:
            subject = UUID(ref.subject_id)
        except (ValueError, TypeError, AttributeError) as exc:
            raise InvestigationApplicationError("EVIDENCE_SUBJECT_MISMATCH") from exc
        if ref.subject_type != "BOTTLE" or subject != bottle_id:
            raise InvestigationApplicationError("EVIDENCE_SUBJECT_MISMATCH")
    if not any(x.kind is EvidenceKind.AUDIT and x.source_record_id == str(audit_id)
               for x in refs):
        raise InvestigationApplicationError("EVIDENCE_AUDIT_MISMATCH")
    if not verify_chain(*refs):
        raise InvestigationApplicationError("INVALID_EVIDENCE_CHAIN")
    ids = tuple(x.evidence_id for x in refs)
    chain_head = refs[-1].chain_hash
    # One canonical bottle per audit and unit. Do not scope uniqueness to a
    # requesting actor or a retry token, which would allow duplicate cases.
    key = _digest(["cava-investigation-v1", str(scope.unidad_negocio_id),
                   str(audit_id), str(bottle_id)])
    fingerprint = _digest({
        "version": 1, "idempotency_scope": key,
        "empresa_id": scope.empresa_id, "sucursal_id": scope.sucursal_id,
        "usuario_id": scope.usuario_id, "socio_id": str(socio_id),
        "audit_fingerprint": audit_fingerprint, "status": finding.status.value,
        "expected_quantity": eq, "observed_quantity": oq,
        "expected_level_pct": el, "observed_level_pct": ol,
        "observation_id": finding.observation_id, "reason": finding.reason.strip(),
        "evidence_ids": ids, "evidence_chain_head": chain_head,
    })
    return InvestigationOpening(
        scope=scope, audit_id=audit_id, bottle_id=bottle_id, socio_id=socio_id,
        status=finding.status, expected_quantity=eq, observed_quantity=oq,
        expected_level_pct=el, observed_level_pct=ol,
        observation_id=finding.observation_id, reason=finding.reason.strip(),
        audit_fingerprint=audit_fingerprint, evidence_ids=ids,
        evidence_chain_head=chain_head, idempotency_scope=key,
        request_fingerprint=fingerprint,
    )


def register_investigation(
    opening: InvestigationOpening, *, repository: InvestigationRepository | None = None,
) -> PersistedInvestigation:
    """No success without an explicitly supplied, certified SQL adapter.

    A future application endpoint must resolve permissions and the trusted
    inputs above; this function does not itself establish authorization.
    """
    if not isinstance(opening, InvestigationOpening) or opening.state is not DiscrepancyState.DETECTED:
        raise InvestigationApplicationError("DETECTED_OPENING_REQUIRED")
    if repository is None:
        raise InvestigationPersistenceUnavailable("CAVA_COA_SQL_PERSISTENCE_NOT_CERTIFIED")
    result = repository.create_or_get(opening)
    if (
        not isinstance(result, PersistedInvestigation)
        or type(result.expediente_id) is not int or result.expediente_id <= 0
        or not isinstance(result.public_uuid, UUID) or result.public_uuid.int == 0
        or result.idempotency_scope != opening.idempotency_scope
        or result.request_fingerprint != opening.request_fingerprint
    ):
        raise InvestigationPersistenceUnavailable("CAVA_COA_SQL_COMMIT_NOT_CONFIRMED")
    return result
