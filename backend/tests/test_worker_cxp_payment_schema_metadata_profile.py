"""Offline contract checks for the sealed CxP metadata profile."""
import re

import pytest

from modules.worker_ingress import semantic_capabilities as caps


CODE = "FINANZAS_CXP_PAYMENT_SCHEMA_METADATA"
TABLES = ["Finanzas_CxP_PagosOrigenQueue","Finanzas_CxP_DecisionesPago","Finanzas_CxP_Sync","Finanzas_Pagos","Finanzas_CuentasPorPagar","Usuario_Autorizaciones","Usuario_AutorizacionesDetalle","Usuario_TiposAutorizacion","Unidades_Negocio"]
NAMES = ["cxp_identity","cxp_visibility","cxp_columns","cxp_indexes","cxp_foreign_keys","cxp_constraints","cxp_check_constraints","cxp_triggers"]


def test_cxp_profile_identity_scope_and_fixed_queries():
    profile = caps.sql_readonly_profiles()[CODE]
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.read_only is True
    assert profile.bounded_contexts == ("FINANZAS_CXP",)
    assert [q["name"] for q in profile.queries] == NAMES
    for q in profile.queries:
        assert caps._validate_readonly_sql_query(q) == q
        sql = q["sql"]
        assert not re.search(r"\b(?:FROM|JOIN)\s+dbo\s*\.", sql, re.I)
        assert "sys.sql_modules" not in sql
        if q["name"] != "cxp_identity":
            assert all(f"('{table}')" in sql for table in TABLES)
            assert set(re.findall(r"\('([A-Za-z_][A-Za-z_0-9]*)'\)", sql.split(" AS v(table_name)")[0])) == set(TABLES)
            assert "COUNT(*) OVER() AS total_rows" in sql


def test_cxp_visibility_and_exact_guard_metadata():
    queries = {q["name"]: q["sql"] for q in caps.sql_readonly_profiles()[CODE].queries}
    assert "NOT_VISIBLE_OR_ABSENT" in queries["cxp_visibility"]
    assert "LEFT JOIN sys.tables" in queries["cxp_visibility"]
    assert "HAS_PERMS_BY_NAME" in queries["cxp_visibility"]
    assert "expected_guard_filter_matches" in queries["cxp_indexes"]
    assert "UX_Finanzas_CxP_Queue_Decision_Activo" in queries["cxp_indexes"]
    assert "UX_Finanzas_Pagos_PagoOrigenQueueID" in queries["cxp_indexes"]
    assert "ELSE NULL END AS expected_guard_filter_matches" in queries["cxp_indexes"]
    assert "fk.is_not_trusted" in queries["cxp_foreign_keys"]
    assert "tr.is_disabled" in queries["cxp_triggers"]


def test_cxp_profile_builder_enforces_domain_and_no_arbitrary_sql():
    request = {
        "objective": "Read sealed CxP metadata",
        "bounded_context": "FINANZAS_CXP",
        "mode": "READ_ONLY_SQL",
        "capability": "SQL_READONLY_PROFILE_AUDIT",
        "constraints": {"profile_code": CODE},
    }
    spec = caps._sql_readonly_profile_audit_builder(request)
    assert spec["actions"] == []
    assert len(spec["checks"]) == 1
    assert spec["checks"][0]["source"] == "EDARSAHUB"
    assert spec["checks"][0]["queries"] == list(caps.sql_readonly_profiles()[CODE].queries)
    for context in ("FINANZAS", "COMERCIAL_POS", "WORKER_CONTROL_PLANE"):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
            caps._sql_readonly_profile_audit_builder(dict(request, bounded_context=context))
    with pytest.raises(caps.SemanticCapabilityError):
        caps._sql_readonly_profile_audit_builder(dict(request, constraints={"profile_code": CODE, "sql": "SELECT 1 AS n"}))
