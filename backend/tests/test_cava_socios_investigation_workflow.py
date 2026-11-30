"""Hermetic B6 application-composition contract; no live SQL or routes."""
from unittest.mock import Mock
from uuid import UUID

import pytest

from modules.cava_socios.investigation_workflow import (
    InvestigationWorkflowError, open_verified_discrepancy,
)
from modules.cava_socios.investigation_scope import InvestigationScope
from modules.cava_socios.audit_snapshot import AuditSnapshot

_SCOPE = InvestigationScope(
    1, UUID("11111111-1111-4111-8111-111111111111"), 2, 3,
)
_BOTTLE = UUID("22222222-2222-4222-8222-222222222222")
_SNAPSHOT = AuditSnapshot(_SCOPE, "a" * 64, "b" * 64, 2, "{}", "c" * 64)


def test_unbound_application_fails_without_sql_or_side_effects():
    with pytest.raises(InvestigationWorkflowError, match="TRUSTED_COMPOSITION_REQUIRED"):
        open_verified_discrepancy(
            snapshot=_SNAPSHOT, scope=_SCOPE, bottle_id=_BOTTLE,
            bottle_row={}, evidence=(), audit_repository=None,
            investigation_repository=None,
        )


def test_missing_finding_does_not_persist(monkeypatch):
    from modules.cava_socios import investigation_workflow as workflow
    monkeypatch.setattr(workflow, "verified_audit_findings", lambda snapshot, scope: ())
    audits, cases = Mock(), Mock()
    with pytest.raises(InvestigationWorkflowError, match="UNIQUE_INVESTIGABLE_FINDING_REQUIRED"):
        open_verified_discrepancy(
            snapshot=_SNAPSHOT, scope=_SCOPE, bottle_id=_BOTTLE,
            bottle_row={}, evidence=(), audit_repository=audits,
            investigation_repository=cases,
        )
    audits.create_or_get.assert_not_called()
    cases.create_or_get.assert_not_called()


def test_no_evidence_does_not_persist(monkeypatch):
    from modules.cava_socios import investigation_workflow as workflow
    from modules.cava_socios.blind_audit import AuditFinding, BlindAuditStatus
    finding = AuditFinding(
        status=BlindAuditStatus.MISSING, expected_bottle_id=str(_BOTTLE),
        observation_id=None, expected_quantity=1, observed_quantity=0,
        expected_level_pct=80, observed_level_pct=None, reason="MISSING",
    )
    monkeypatch.setattr(workflow, "verified_audit_findings", lambda snapshot, scope: (finding,))
    audits, cases = Mock(), Mock()
    with pytest.raises(InvestigationWorkflowError, match="AUDIT_EVIDENCE_REQUIRED"):
        open_verified_discrepancy(
            snapshot=_SNAPSHOT, scope=_SCOPE, bottle_id=_BOTTLE,
            bottle_row={}, evidence=(), audit_repository=audits,
            investigation_repository=cases,
        )
    audits.create_or_get.assert_not_called()
    cases.create_or_get.assert_not_called()


def test_unconfirmed_persisted_audit_does_not_create_case(monkeypatch):
    from modules.cava_socios import investigation_workflow as workflow
    from modules.cava_socios.blind_audit import AuditFinding, BlindAuditStatus
    finding = AuditFinding(
        status=BlindAuditStatus.MISSING, expected_bottle_id=str(_BOTTLE),
        observation_id=None, expected_quantity=1, observed_quantity=0,
        expected_level_pct=80, observed_level_pct=None, reason="MISSING",
    )
    monkeypatch.setattr(workflow, "verified_audit_findings", lambda snapshot, scope: (finding,))
    audits, cases = Mock(), Mock()
    audits.create_or_get.return_value = None
    with pytest.raises(InvestigationWorkflowError, match="PERSISTED_AUDIT_NOT_CONFIRMED"):
        open_verified_discrepancy(
            snapshot=_SNAPSHOT, scope=_SCOPE, bottle_id=_BOTTLE,
            bottle_row={}, evidence=(object(),), audit_repository=audits,
            investigation_repository=cases,
        )
    audits.create_or_get.assert_called_once_with(_SNAPSHOT)
    cases.create_or_get.assert_not_called()
