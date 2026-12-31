"""RH WhatsApp G1.3C2 immutable OTP SQL metadata profile contract."""
import pytest
from modules.worker_ingress import semantic_capabilities as sem
from tools.mirror_sync import readonly_audit_profiles as native

CODE = "RH_WHATSAPP_OTP_SCHEMA_METADATA_V1"

def test_profile_registered_in_both_canonical_catalogs():
    assert native.is_allowed_readonly_audit_profile(CODE)
    p = sem.sql_readonly_profiles()[CODE]
    assert p.source == "EDARSAHUB" and p.login_policy == "HRLectura" and p.read_only
    assert set(p.bounded_contexts) == {"RH", "WORKER_CONTROL_PLANE"}
    assert len(p.queries) == 9
    fixed = native.build_readonly_audit_checks(CODE)
    assert len(fixed) == 1 and fixed[0]["source"] == "EDARSAHUB"
    assert [q["name"] for q in fixed[0]["queries"]] == [q["name"] for q in p.queries]
    assert [q["sql"] for q in fixed[0]["queries"]] == [q["sql"] for q in p.queries]

def test_metadata_only_and_absent_object_safe():
    queries = sem.sql_readonly_profiles()[CODE].queries
    for query in queries:
        sql = query["sql"].upper()
        assert sql.startswith("SELECT ")
        assert "FROM DBO." not in sql and "JOIN DBO." not in sql
        assert ";" not in sql and "--" not in sql
        assert "SYS." in sql or query["name"] in {"rh_otp_identity", "rh_otp_permissions"}
        assert "RH_WHATSAPP_OTP_CHALLENGES" in sql
    assert "OBJECT_ID(" in queries[0]["sql"]

def test_scope_fail_closed():
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder({"bounded_context":"FINANZAS_CXP","constraints":{"profile_code":CODE}})
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder({"bounded_context":"RH","constraints":{"profile_code":CODE,"sql":"SELECT 1"}})
