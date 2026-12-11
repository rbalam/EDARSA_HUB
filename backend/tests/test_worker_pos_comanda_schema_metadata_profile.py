"""Guardrails de perfil SQL canonico POS3 G4A.2b, solo metadatos."""
import pytest

from modules.worker_ingress import semantic_capabilities as sem


PROFILE = "COMERCIAL_POS_COMANDA_SCHEMA_METADATA"


def test_profile_registered_as_readonly_sql_under_existing_runner():
    profile = sem.sql_readonly_profiles()[PROFILE]
    assert set(profile.bounded_contexts) == {"COMERCIAL_POS", "WORKER_CONTROL_PLANE"}
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.read_only is True
    assert len(profile.queries) == 5
    assert len({q["name"] for q in profile.queries}) == len(profile.queries)


def test_profile_does_not_read_business_rows_or_execute_dml():
    profile = sem.sql_readonly_profiles()[PROFILE]
    for query in profile.queries:
        sql = query["sql"].upper()
        assert sql.startswith("SELECT ")
        assert "FROM DBO." not in sql
        assert "FROM SYS." in sql or query["name"] == "pos_comanda_identity"
        for forbidden in ("INSERT INTO", "UPDATE ", "DELETE FROM", "DROP TABLE", "ALTER TABLE", "EXEC(", "NOLOCK"):
            assert forbidden not in sql
    assert any("SYS.INDEXES" in q["sql"].upper() for q in profile.queries)
    assert any("SYS.FOREIGN_KEYS" in q["sql"].upper() for q in profile.queries)


@pytest.mark.parametrize("domain", ["COMERCIAL_POS", "WORKER_CONTROL_PLANE"])
def test_capability_uses_canonical_empty_actions(domain):
    plan = sem._sql_readonly_profile_audit_builder({
        "bounded_context": domain,
        "constraints": {"profile_code": PROFILE},
    })
    assert plan["actions"] == []
    assert plan["checks"][0]["type"] == "sql_readonly_audit"
    assert plan["checks"][0]["source"] == "EDARSAHUB"
    assert plan["checks"][0]["profile_code"] == PROFILE


def test_profile_fail_closed_for_foreign_domain_and_arbitrary_sql():
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": "RH",
            "constraints": {"profile_code": PROFILE},
        })
    with pytest.raises(sem.SemanticCapabilityError):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": "COMERCIAL_POS",
            "constraints": {"profile_code": PROFILE, "sql": "SELECT * FROM dbo.Sensitive"},
        })
