from datetime import datetime, timezone, timedelta
from unittest.mock import patch

import pytest
from modules.agent_harness import qa_dba_binding as qa
from modules.worker_ingress import semantic_capabilities as sem


def scope():
    return dict(operation=qa.OP, profile_code=qa.PROFILE, server_id="11111111-2222-3333-4444-555555555555",
                expected_server_name="LAB-QA", database="EDARSAHUB_QA", login="HRLectura",
                host="10.0.0.12", port=1433, handoff_id="HO-DBA-EXAMPLE", isolation_confirmed=True)


def grant():
    now = datetime.now(timezone.utc) - timedelta(seconds=5)
    return dict(gate_id=qa.GATE, authorization_id="GO-" + qa.GATE, scope=dict(domains=[qa.DOMAIN], allowed_paths=[]),
                administrative_scope=scope(), authorized_operations=[qa.OP], mutation_authorized=False,
                authorization_class=qa.gates.ADMINISTRATIVE_AUTHORIZATION_CLASS, administrative_mutation_authorized=True,
                revoked=False, production_allowed=False, production_touched=False, actor_roles=["SUPERADMIN"],
                consent_evidence=dict(dual_channel_verified=True, approval_verified=True,
                                      consent_request_id="CONSENT-TEST", approval_id="APPROVAL-TEST"),
                granted_by="dba@example.invalid", granted_at_utc=now.strftime("%Y-%m-%dT%H:%M:%SZ"),
                expires_at_utc=(now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"))


@pytest.mark.parametrize("delta", [
    {"port": 8018}, {"port": 8017}, {"login": "other"}, {"database": "EDARSAHUB"},
    {"host": "127.0.0.1"}, {"host": "192.0.2.1"}, {"isolation_confirmed": 1}, {"unknown": True},
])
def test_reject_wrong_scope(delta):
    with pytest.raises(qa.gates.GateAuthorizationError):
        qa.normalize({**scope(), **delta})


@pytest.mark.parametrize("delta", [
    {"revoked": True}, {"production_allowed": True}, {"mutation_authorized": True},
    {"actor_roles": ["OTHER"]}, {"consent_evidence": {}}, {"scope": {"domains": ["DOGHAUS"]}},
])
def test_deny_invalid_grant(delta):
    with pytest.raises(qa.gates.GateAuthorizationError):
        qa.issue({**grant(), **delta})


def test_binding_cannot_authorize_itself(tmp_path):
    doc = grant()
    qa.issue(doc)
    assert doc["lab_attestation_binding_sha256"] == qa.build(doc).binding_sha256
    assert qa.resolve(tmp_path) is None
    with patch.object(qa.gates, "_read_json_safe", return_value=doc):
        assert qa.resolve(tmp_path, server={"host": "10.0.0.13", "port": 1433}) is None
        assert qa.resolve(tmp_path) is None


def test_exact_signed_scope():
    def digest(s):
        return qa.gates.compute_authorization_scope_digest(
            domain=qa.DOMAIN, gate_id=qa.GATE, objective="QA metadata only", authorized_operations=[qa.OP],
            allowed_paths=[], source_sha256={}, base_head_sha="a"*40, ttl_hours=1,
            verification_tests=["backend/tests/test_worker_qa_dba_binding.py"], rollback_plan="revoke",
            authorization_class=qa.gates.ADMINISTRATIVE_AUTHORIZATION_CLASS, administrative_scope=s)
    assert digest(scope()) != digest({**scope(), "host": "10.0.0.13"})
    with patch.object(qa, "resolve", return_value=None):
        assert sem.sql_lab_metadata_profiles()[qa.PROFILE].attestation is None

def test_resolution_rechecks_authority_and_revocation(tmp_path):
    doc = grant()
    doc.update(ttl_hours=1, sql_usuario_id=7, objective="QA metadata only",
               base_head_sha="a"*40, verification_tests=["backend/tests/test_worker_qa_dba_binding.py"],
               rollback_plan="revoke")
    doc["scope_digest"] = qa.gates.compute_authorization_scope_digest(
        domain=qa.DOMAIN, gate_id=qa.GATE, objective=doc["objective"], authorized_operations=[qa.OP],
        allowed_paths=[], source_sha256={}, base_head_sha=doc["base_head_sha"], ttl_hours=1,
        verification_tests=doc["verification_tests"], rollback_plan="revoke",
        authorization_class=doc["authorization_class"], administrative_scope=scope())
    qa.issue(doc)
    with patch.object(qa.gates, "_read_json_safe", return_value=doc), \
         patch.object(qa.gates, "_verify_materialized_scoped_consent") as proof, \
         patch.object(qa.policy, "verify_dba_accreditation_authority") as authority:
        assert qa.resolve(tmp_path, server=scope()) == qa.build(doc)
        proof.assert_called_once()
        authority.assert_called_once()
        doc["administrative_scope"]["host"] = "10.0.0.13"
        assert qa.resolve(tmp_path) is None
        doc["administrative_scope"] = scope()
        doc["revoked"] = True
        assert qa.resolve(tmp_path) is None
