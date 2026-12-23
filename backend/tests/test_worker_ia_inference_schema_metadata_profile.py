"""Hermetic regression for the sealed IA inference schema metadata profile."""

import pytest

from modules.worker_ingress import semantic_capabilities as sem

PROFILE = "IA_INFERENCE_SCHEMA_METADATA"


CATALOG_PROFILE = "IA_INFERENCE_CATALOG_METADATA"


def test_catalog_profile_is_complementary_sealed_metadata():
    profile = sem.sql_readonly_profiles()[CATALOG_PROFILE]
    assert profile.bounded_contexts == ("IA_ASSISTANT", "WORKER_CONTROL_PLANE")
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.read_only is True
    assert CATALOG_PROFILE in {
        p["code"]: p for p in sem.capability_catalog()
    }["SQL_READONLY_PROFILE_AUDIT"]["ownership"]["registered_sql_readonly_profiles"]
    original_four = {
        "ia_catalog_metadata_identity",
        "ia_catalog_metadata_objects",
        "ia_catalog_metadata_columns",
        "ia_catalog_metadata_relationships",
    }
    p1b_six = {
        "ia_authority_currency_columns",
        "ia_authority_currency_relationships",
        "ia_authority_budget_tariff_columns",
        "ia_authority_budget_tariff_relationships",
        "ia_authority_usage_rbac_columns",
        "ia_authority_usage_rbac_relationships",
    }
    assert {q["name"] for q in profile.queries} == (original_four | p1b_six)
    assert "HAS_PERMS_BY_NAME" in profile.queries[0]["sql"]
    for q in profile.queries:
        sql = q["sql"]
        validated = sem._validate_readonly_sql_query(q)
        assert validated == q
        assert 0 < len(validated["sql"]) <= 4000, f"Normalized SQL exceeded 4000 chars for {q['name']}: {len(validated['sql'])}"
        assert "SELECT *" not in sql.upper()
        assert "FROM dbo." not in sql and "JOIN dbo." not in sql
        assert "sys.sql_modules" not in sql
        assert "OBJECT_DEFINITION" not in sql
        assert "PayloadMongo" not in sql
        if q["name"] in original_four and q["name"] != "ia_catalog_metadata_identity":
            assert sql.startswith(sem._IA_INFERENCE_METADATA_SCOPE_SQL.rstrip())
            assert "candidate_objects AS (" in sql
            assert "NOT EXISTS (SELECT 1 FROM target_objects p" in sql
            assert "o.type IN ('U','V')" in sql
            assert "COUNT_BIG(*) OVER() AS total_rows" in sql
            for table in ("Servidores_Conexiones", "Servidores_ConexionEstado",
                          "Sistema_ServidoresConexionEstado", "Sistema_ConfiguracionOperativa"):
                assert "'" + table + "'" in sql
            for term in ("finops", "model", "provider", "proveedor", "token", "budget",
                         "presupuest", "limit", "sistema[_]config", "global[_]config"):
                assert term in sql.lower()
        elif q["name"] in p1b_six:
            assert "o.type IN ('U','V')" in sql
            assert "COUNT_BIG(*) OVER() AS total_rows" in sql
            for table in ("Servidores_Conexiones", "Servidores_ConexionEstado",
                          "Sistema_ServidoresConexionEstado", "Sistema_ConfiguracionOperativa"):
                assert "'" + table + "'" in sql
            if q["name"].endswith("_columns"):
                assert "sys.columns" in sql
            else:
                assert "sys.foreign_key_columns" in sql
    assert "sys.columns" in profile.queries[2]["sql"]
    assert "sys.foreign_key_columns" in profile.queries[3]["sql"]


@pytest.mark.parametrize("domain", ["IA_ASSISTANT", "WORKER_CONTROL_PLANE"])
def test_catalog_profile_builds_only_sealed_readonly_checks(domain):
    plan = sem._sql_readonly_profile_audit_builder({
        "bounded_context": domain,
        "mode": "READ_ONLY_SQL",
        "constraints": {"profile_code": CATALOG_PROFILE},
    })
    assert plan["actions"] == []
    assert len(plan["checks"]) == 1
    check = plan["checks"][0]
    assert check["type"] == "sql_readonly_audit"
    assert check["profile_code"] == CATALOG_PROFILE
    assert check["source"] == "EDARSAHUB"
    assert check["queries"] == list(sem.sql_readonly_profiles()[CATALOG_PROFILE].queries)


@pytest.mark.parametrize("domain", ["RH", "COMERCIAL_POS", "FINANZAS", "JARVIS"])
def test_catalog_profile_rejects_foreign_domains(domain):
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": domain,
            "constraints": {"profile_code": CATALOG_PROFILE},
        })


def test_catalog_profile_rejects_caller_sql():
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_CONSTRAINTS_UNSUPPORTED"):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": "IA_ASSISTANT",
            "constraints": {"profile_code": CATALOG_PROFILE, "sql": "SELECT 1"},
        })


def test_profile_registered_with_exact_domains_and_readonly_policy():
    profile = sem.sql_readonly_profiles()[PROFILE]
    assert profile.bounded_contexts == ("IA_ASSISTANT", "WORKER_CONTROL_PLANE")
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.read_only is True
    assert PROFILE in {
        p["code"]: p for p in sem.capability_catalog()
    }["SQL_READONLY_PROFILE_AUDIT"]["ownership"]["registered_sql_readonly_profiles"]


def test_profile_queries_are_sealed_and_metadata_only():
    queries = sem.sql_readonly_profiles()[PROFILE].queries
    assert {q["name"] for q in queries} == {
        "ia_inference_metadata_identity",
        "ia_inference_metadata_objects",
        "ia_inference_metadata_columns",
        "ia_inference_metadata_relationships",
    }
    assert "HAS_PERMS_BY_NAME" in queries[0]["sql"]
    for q in queries:
        sql = q["sql"]
        assert sem._validate_readonly_sql_query(q) == q
        assert "SELECT *" not in sql.upper()
        assert "FROM dbo." not in sql
        assert "sys.sql_modules" not in sql
        assert "OBJECT_DEFINITION" not in sql
        if q["name"] != "ia_inference_metadata_identity":
            assert sql.startswith("WITH target_objects AS (")
            assert "sys.objects" in sql and "sys.schemas" in sql
            assert "COUNT_BIG(*) OVER() AS total_rows" in sql
            assert "o.type IN ('U','V')" in sql
    assert "sys.columns" in queries[2]["sql"]
    assert "sys.foreign_key_columns" in queries[3]["sql"]


@pytest.mark.parametrize("domain", ["IA_ASSISTANT", "WORKER_CONTROL_PLANE"])
def test_profile_builds_readonly_job_without_actions(domain):
    plan = sem._sql_readonly_profile_audit_builder({
        "bounded_context": domain,
        "mode": "READ_ONLY_SQL",
        "constraints": {"profile_code": PROFILE},
    })
    assert plan["actions"] == []
    assert len(plan["checks"]) == 1
    check = plan["checks"][0]
    assert check["type"] == "sql_readonly_audit"
    assert check["profile_code"] == PROFILE
    assert check["source"] == "EDARSAHUB"
    assert len(check["queries"]) == 4
    assert sem.resolve_capability("SQL_READONLY_PROFILE_AUDIT").modes == (
        "READ_ONLY_SQL",
    )


@pytest.mark.parametrize("domain", ["RH", "COMERCIAL_POS", "FINANZAS", "JARVIS"])
def test_profile_rejects_foreign_domains(domain):
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": domain,
            "constraints": {"profile_code": PROFILE},
        })


def test_profile_rejects_caller_supplied_sql():
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_CONSTRAINTS_UNSUPPORTED"):
        sem._sql_readonly_profile_audit_builder({
            "bounded_context": "IA_ASSISTANT",
            "constraints": {
                "profile_code": PROFILE,
                "sql": "SELECT 1",
            },
        })
