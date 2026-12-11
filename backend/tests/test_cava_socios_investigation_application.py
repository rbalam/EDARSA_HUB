"""Offline Cavas->COA opening contract; fake repositories only in tests."""
from dataclasses import replace
from datetime import datetime, timezone
from uuid import UUID

import pytest

from modules.cava_socios.blind_audit import AuditFinding, BlindAuditStatus
from modules.cava_socios.evidence_chain import EvidenceKind, build_evidence
from modules.cava_socios.investigation_application import (
    InvestigationApplicationError, InvestigationPersistenceUnavailable,
    PersistedInvestigation, prepare_investigation, register_investigation,
)
from modules.cava_socios.investigation_scope import InvestigationScope, InvestigationScopeError
from modules.cava_socios.physical_discrepancy_rules import DiscrepancyState

UNIT = UUID(int=1)
BOTTLE = UUID(int=2)
SOCIO = UUID(int=3)
AUDIT = UUID(int=4)
NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)
SCOPE = InvestigationScope(10, UNIT, 11, 12)
ROW = {"BotellaID": str(BOTTLE), "EmpresaID": str(UNIT), "SocioID": str(SOCIO)}
FINDING = AuditFinding(BlindAuditStatus.LEVEL_MISMATCH, str(BOTTLE), "obs-1",
                       1, 1, 80.0, 0.0, "level outside tolerance")

def ref(**changes):
    args = dict(evidence_id="E1", kind=EvidenceKind.AUDIT, subject_type="BOTTLE",
                subject_id=str(BOTTLE), occurred_at=NOW, captured_at=NOW,
                storage_reference="test-ref", content=b"fixture", mime_type="image/jpeg",
                source_record_id=str(AUDIT))
    args.update(changes)
    return build_evidence(**args)

def opening(**changes):
    args = dict(scope=SCOPE, audit_id=AUDIT, audit_fingerprint="a" * 64,
                finding=FINDING, bottle_row=ROW, evidence=(ref(),))
    args.update(changes)
    return prepare_investigation(**args)

def test_stable_opening_and_changed_fingerprint_without_new_key():
    first = opening()
    assert first == opening()
    assert first.state is DiscrepancyState.DETECTED
    assert first.socio_id == SOCIO
    assert first.observed_level_pct == "0"
    assert first.expected_level_pct == "80"
    changed = opening(finding=replace(FINDING, observed_level_pct=10.0))
    assert changed.idempotency_scope == first.idempotency_scope
    assert changed.request_fingerprint != first.request_fingerprint
    changed_actor = opening(scope=replace(SCOPE, usuario_id=99))
    assert changed_actor.idempotency_scope == first.idempotency_scope
    assert changed_actor.request_fingerprint != first.request_fingerprint

def test_missing_bottle_preserves_unknown_level_not_zero_consumption():
    missing = replace(FINDING, status=BlindAuditStatus.MISSING, observation_id=None,
                      observed_quantity=0, observed_level_pct=None)
    assert opening(finding=missing).observed_level_pct is None

def test_unknown_level_kept_unknown():
    assert opening(finding=replace(FINDING, expected_level_pct=None)).expected_level_pct is None

@pytest.mark.parametrize("status", [BlindAuditStatus.MATCH, BlindAuditStatus.UNEXPECTED])
def test_noninvestigable_status_rejected(status):
    with pytest.raises(InvestigationApplicationError):
        opening(finding=replace(FINDING, status=status))

@pytest.mark.parametrize("level", [float("nan"), float("inf"), -1, 101, True])
def test_invalid_levels_rejected(level):
    with pytest.raises(InvestigationApplicationError, match="INVALID_LEVEL"):
        opening(finding=replace(FINDING, observed_level_pct=level))

def test_cross_unit_bottle_rejected():
    with pytest.raises(InvestigationScopeError):
        opening(bottle_row={**ROW, "EmpresaID": str(UUID(int=999))})

@pytest.mark.parametrize("changes", [
    {"subject_id": str(UUID(int=99))}, {"source_record_id": "wrong-audit"},
    {"kind": EvidenceKind.MOVEMENT}, {"subject_type": "OTHER"},
])
def test_wrong_evidence_rejected(changes):
    with pytest.raises(InvestigationApplicationError):
        opening(evidence=(ref(**changes),))

def test_missing_duplicate_or_broken_evidence_rejected():
    one = ref()
    two = ref(evidence_id="E2", previous=one)
    assert opening(evidence=(one, two)).evidence_chain_head == two.chain_hash
    for refs in ((), (one, one), (two, one), (two,)):
        with pytest.raises(InvestigationApplicationError):
            opening(evidence=refs)

def test_missing_adapter_fail_closed():
    with pytest.raises(InvestigationPersistenceUnavailable, match="NOT_CERTIFIED"):
        register_investigation(opening())

def test_only_matching_committed_receipt_accepted():
    record = opening()
    receipt = PersistedInvestigation(1, UUID(int=5), record.idempotency_scope,
                                     record.request_fingerprint)
    class Repo:
        def __init__(self, result):
            self.result = result
        def create_or_get(self, command):
            assert command == record
            return self.result
    assert register_investigation(record, repository=Repo(receipt)) == receipt
    for bad in (None, replace(receipt, expediente_id=0),
                replace(receipt, request_fingerprint="b" * 64),
                replace(receipt, idempotency_scope="c" * 64)):
        with pytest.raises(InvestigationPersistenceUnavailable):
            register_investigation(record, repository=Repo(bad))

def test_inconsistent_missing_and_quantity_rejected():
    with pytest.raises(InvestigationApplicationError):
        opening(finding=replace(FINDING, status=BlindAuditStatus.MISSING))
    with pytest.raises(InvestigationApplicationError):
        opening(finding=replace(FINDING, status=BlindAuditStatus.QUANTITY_MISMATCH))

def test_approval_state_is_not_opening():
    with pytest.raises(InvestigationApplicationError):
        register_investigation(replace(opening(), state=DiscrepancyState.APPROVED))
