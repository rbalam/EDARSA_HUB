"""Hermetic tests for RH offline audited access contract, no SQL and no routes."""
from dataclasses import replace
from uuid import UUID
import pytest

from modules.rh.integridad_access_policy import CaseAction
from modules.rh.integridad_audited_access import (
    AuditedAccessReceipt, validate_offline_audited_access,
)

CASE_ID=UUID("11111111-1111-4111-8111-111111111111")


class StubTransaction:
    def __init__(self, receipt=None, error=False):
        self.receipt=receipt
        self.error=error
        self.calls=0

    def authorize_audit_and_read(self, *, actor_id, case_id, action):
        self.calls += 1
        if self.error:
            raise RuntimeError("sensitive SQL error")
        return self.receipt


def receipt():
    return AuditedAccessReceipt(
        actor_id=7, case_id=CASE_ID, action=CaseAction.VIEW,
        effective_rbac_checked=True, enterprise_scope_checked=True,
        unit_scope_checked=True, case_assignment_checked=True,
        independent_conflict_review_checked=True, no_revocation_checked=True,
        case_active_checked=True, audit_record_committed=True,
        protected_read_in_same_transaction=True, transaction_committed=True,
    )


def execute(port=None, actor=7, case=CASE_ID, action=CaseAction.VIEW):
    return validate_offline_audited_access(
        actor_id=actor, case_id=case, action=action, transaction_port=port
    )


def test_missing_port_denies_by_default():
    result=execute()
    assert not result.verified_contract and not result.release_enabled
    assert result.reason_code=="TRANSACTION_PORT_NOT_CONFIGURED"


def test_attested_offline_contract_never_enables_data_release():
    port=StubTransaction(receipt())
    result=execute(port)
    assert port.calls==1
    assert result.verified_contract is True
    assert result.release_enabled is False
    assert result.reason_code=="OFFLINE_CONTRACT_VERIFIED_NOT_ACTIVATED"


@pytest.mark.parametrize("field",[
    "effective_rbac_checked","enterprise_scope_checked","unit_scope_checked",
    "case_assignment_checked","independent_conflict_review_checked",
    "no_revocation_checked","case_active_checked",
    "audit_record_committed","protected_read_in_same_transaction",
    "transaction_committed",
])
@pytest.mark.parametrize("value",[False,None,1])
def test_missing_or_nonboolean_security_attestation_denies(field,value):
    changed=replace(receipt(),**{field:value})
    result=execute(StubTransaction(changed))
    assert not result.verified_contract
    assert not result.release_enabled
    assert result.reason_code=="TRANSACTIONAL_SECURITY_NOT_VERIFIED"


@pytest.mark.parametrize("changes",[
    {"actor_id":8},
    {"case_id":UUID("33333333-3333-4333-8333-333333333333")},
    {"action":CaseAction.VIEW_EVIDENCE},
])
def test_mismatched_receipt_denies(changes):
    result=execute(StubTransaction(replace(receipt(),**changes)))
    assert not result.verified_contract and not result.release_enabled


@pytest.mark.parametrize("kwargs",[
    {"actor":True},{"actor":0},{"case":UUID(int=0)},
    {"case":"not-a-uuid"},{"action":"INTEGRIDAD_CASO_VER"},
])
def test_untrusted_inputs_do_not_call_transaction_port(kwargs):
    port=StubTransaction(receipt())
    result=execute(port,**kwargs)
    assert not result.release_enabled
    assert port.calls==0


def test_no_receipt_or_exception_fails_closed_without_leakage():
    for port in (StubTransaction(), StubTransaction(error=True)):
        result=execute(port)
        assert not result.verified_contract and not result.release_enabled
        assert "sensitive" not in repr(result)


def test_contract_never_exposes_payload_or_uses_sql_connections():
    from pathlib import Path
    source=Path(__file__).resolve().parents[1]/"modules/rh/integridad_audited_access.py"
    code=source.read_text(encoding="utf-8")
    assert "get_edarsahub_connection" not in code
    assert "sql_connection(" not in code
    assert "execute_sql(" not in code
    assert "release_enabled: bool" in code
    assert "return AuditedAccessGateResult(True, False," in code
