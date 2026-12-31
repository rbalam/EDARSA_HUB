"""Sealed READ_ONLY SQL profile for Comercial KPI catalog and Runtime fingerprint."""
import pytest
from tools.mirror_sync import readonly_audit_profiles as profiles


def test_profile_is_allowlisted_and_select_only():
    code = profiles.COMERCIAL_KPI_CATALOG_STATE_V1
    assert profiles.is_allowed_readonly_audit_profile(code)
    check, = profiles.build_readonly_audit_checks(code)
    assert check["type"] == "sql_readonly_audit"
    assert check["source"] == "EDARSAHUB"
    assert check["max_rows"] == 100
    assert len(check["queries"]) == 6
    assert {q["name"] for q in check["queries"]} == {
        "comercial_catalog_identity",
        "comercial_catalog_definitions",
        "comercial_catalog_aliases",
        "comercial_catalog_columns",
        "comercial_catalog_unique_keys",
        "comercial_runtime_definition_fingerprint",
    }
    for q in check["queries"]:
        sql = q["sql"]
        upper = sql.upper()
        assert upper.startswith("SELECT ")
        assert ";" not in sql and "--" not in sql and "/*" not in sql
        for forbidden in (" INSERT ", " UPDATE ", " DELETE ", " MERGE ", " DROP ", " ALTER ", " CREATE ", " EXEC ", " GRANT ", " DENY ", " REVOKE "):
            assert forbidden not in f" {upper} "
        if q["name"] != "comercial_catalog_identity":
            assert "COUNT(*) OVER() AS total_rows" in sql


def test_definitions_include_inactive_records_and_runtime_fingerprint():
    check, = profiles.build_readonly_audit_checks(profiles.COMERCIAL_KPI_CATALOG_STATE_V1)
    by_name = {q["name"]: q["sql"] for q in check["queries"]}
    assert "activo" in by_name["comercial_catalog_definitions"]
    assert "activo" in by_name["comercial_catalog_aliases"]
    assert "WHERE activo=1" not in by_name["comercial_catalog_definitions"]
    assert "WHERE activo=1" not in by_name["comercial_catalog_aliases"]
    assert "OBJECT_DEFINITION" in by_name["comercial_runtime_definition_fingerprint"]
    assert "HASHBYTES('SHA2_256'" in by_name["comercial_runtime_definition_fingerprint"]


def test_unknown_profile_is_not_allowlisted():
    assert not profiles.is_allowed_readonly_audit_profile("comercial_kpi_catalog_unknown")


def test_semantic_profile_reuses_native_queries_and_enforces_domain():
    from modules.worker_ingress import semantic_capabilities as caps

    code = profiles.COMERCIAL_KPI_CATALOG_STATE_V1
    check, = profiles.build_readonly_audit_checks(code)
    profile = caps.sql_readonly_profiles()[code.upper()]
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.read_only is True
    assert profile.bounded_contexts == ("COMERCIAL_ANALYTICS",)
    assert profile.queries == tuple(caps._validate_readonly_sql_query(q) for q in check["queries"])
    request = {
        "bounded_context": "COMERCIAL_ANALYTICS",
        "constraints": {"profile_code": code.upper()},
    }
    result = caps._sql_readonly_profile_audit_builder(request)
    assert result["actions"] == []
    assert result["checks"][0]["queries"] == list(profile.queries)
    request["bounded_context"] = "FINANZAS_CXP"
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        caps._sql_readonly_profile_audit_builder(request)
    request["bounded_context"] = "COMERCIAL_ANALYTICS"
    request["constraints"]["sql"] = "SELECT 1"
    with pytest.raises(caps.SemanticCapabilityError):
        caps._sql_readonly_profile_audit_builder(request)
