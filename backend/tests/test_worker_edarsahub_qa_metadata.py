from types import SimpleNamespace

import pytest
from modules.agent_harness import sql_lab_metadata_policy as policy
from modules.worker_ingress import semantic_capabilities as sem

CODE = "LAB_EDARSAHUB_QA_SCHEMA_METADATA_V1"


def test_qa_profile_is_sealed_pending_authority():
    p = sem.sql_lab_metadata_profiles()[CODE]
    assert p.metadata_only and p.non_production_only and p.read_only
    assert p.attestation is None and p.source == "SERVER"
    assert p.login_policy == "HRLectura" and p.system_family == "EDARSAHUB_QA"
    assert p.queries == sem.sql_lab_metadata_profiles()["LAB_MANAGEMENTPRO_SCHEMA_METADATA_V1"].queries
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_lab_metadata_profile_audit_builder(dict(
            bounded_context="WORKER_CONTROL_PLANE", constraints={"profile_code": CODE}))


@pytest.mark.parametrize("override,reason", [
    ({"database": "EDARSAHUB"}, "LAB_QA_DATABASE_REQUIRED"),
    ({"port": 8018}, "LAB_QA_SQL_ENDPOINT_REQUIRED"),
    ({"port": 8017}, "LAB_QA_SQL_ENDPOINT_REQUIRED"),
    ({"active": True}, "LAB_QA_EXPLICIT_TECHNICAL_SCOPE_REQUIRED"),
    ({"visible_en_operaciones": None}, "LAB_QA_EXPLICIT_TECHNICAL_SCOPE_REQUIRED"),
])
def test_qa_rejects_before_connection(override, reason):
    att = SimpleNamespace(system_family="EDARSAHUB_QA", expected_database="EDARSAHUB_QA", server_id="qa")
    record = dict(id="qa", database="EDARSAHUB_QA", host="qa.invalid", port=1433,
                  username="HRLectura", active=False, visible_en_operaciones=False)
    with pytest.raises(policy.LabMetadataPolicyError, match=reason):
        policy.assert_canonical_server_record_is_isolated_lab({**record, **override}, att, operational_ids=[])
