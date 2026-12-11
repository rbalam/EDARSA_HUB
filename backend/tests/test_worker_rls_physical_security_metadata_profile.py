"""Hermetic contract tests for RLS_PHYSICAL_SECURITY_METADATA SQL readonly profile.

Validates registration via canonical SqlReadonlyProfile / register_sql_readonly_profile(),
domain restriction strictly to RLS_GATE0, HRLectura/EDARSAHUB policy, metadata-only RLS
catalog queries (policies, predicates, tables, schemas, functions), and fail-closed
rejection of foreign domains, caller-supplied SQL, and non-READ_ONLY_SQL modes.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "tools" / "mirror_sync"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from modules.worker_ingress import semantic_capabilities as sem
from tools.mirror_sync import gate_chain_publisher as gcp
from tools.mirror_sync import universal_job_bridge as ujb


def test_rls_physical_security_metadata_profile_registered_and_metadata_only():
    profiles = sem.sql_readonly_profiles()
    assert "RLS_PHYSICAL_SECURITY_METADATA" in profiles
    profile = profiles["RLS_PHYSICAL_SECURITY_METADATA"]

    assert profile.bounded_contexts == ("RLS_GATE0",)
    assert profile.source == "EDARSAHUB"
    assert profile.login_policy == "HRLectura"
    assert profile.read_only is True

    query_map = {q["name"]: q["sql"] for q in profile.queries}
    assert set(query_map) == {
        "rls_identity",
        "rls_security_policies",
        "rls_security_predicates",
        "rls_protected_tables_and_schemas",
        "rls_schemas",
        "rls_predicate_functions",
        "rls_function_parameters",
    }

    assert "DB_NAME()" in query_map["rls_identity"]
    assert "SUSER_SNAME()" in query_map["rls_identity"]
    assert "USER_NAME()" in query_map["rls_identity"]
    assert "FROM sys.security_policies" in query_map["rls_security_policies"]
    assert "FROM sys.security_predicates" in query_map["rls_security_predicates"]
    assert "FROM sys.tables" in query_map["rls_protected_tables_and_schemas"]
    assert "FROM sys.schemas" in query_map["rls_schemas"]
    assert "FROM sys.objects" in query_map["rls_predicate_functions"]
    assert "sys.sql_modules" in query_map["rls_predicate_functions"]
    assert "FROM sys.parameters" in query_map["rls_function_parameters"]

    for name, sql in query_map.items():
        assert sql.startswith("SELECT "), f"{name} must start with SELECT"
        assert ";" not in sql and "--" not in sql and "/*" not in sql
        assert "SELECT *" not in sql.upper()
        assert "FROM dbo." not in sql
        assert not sem._SQL_FORBIDDEN_DML_DDL_RE.search(sql), f"Forbidden keyword in {name}"
        if name != "rls_identity":
            assert "FROM sys." in sql


def test_rls_physical_security_metadata_expands_to_valid_canonical_readonly_sql_job():
    catalog = {item["code"]: item for item in sem.capability_catalog()}
    assert "RLS_PHYSICAL_SECURITY_METADATA" in (
        catalog["SQL_READONLY_PROFILE_AUDIT"]["ownership"]["registered_sql_readonly_profiles"]
    )

    request = {
        "objective": "Auditar metadatos fisicos RLS en EDARSAHUB bajo HRLectura sin leer datos de negocio.",
        "bounded_context": "RLS_GATE0",
        "mode": "READ_ONLY_SQL",
        "capability": "SQL_READONLY_PROFILE_AUDIT",
        "constraints": {"profile_code": "RLS_PHYSICAL_SECURITY_METADATA"},
    }
    plan = sem._sql_readonly_profile_audit_builder(request)
    assert plan["actions"] == []
    assert len(plan["checks"]) == 1
    check = plan["checks"][0]
    assert check["type"] == "sql_readonly_audit"
    assert check["source"] == "EDARSAHUB"
    assert check["profile_code"] == "RLS_PHYSICAL_SECURITY_METADATA"
    assert len(check["queries"]) == 7

    job = {
        "schema": "edarsahub.worker-job.v2",
        "job_id": "RLS-GATE0-PHYSICAL-METADATA-CONTRACT-TEST",
        "target_repo": "rbalam/EDARSA_HUB",
        "target_branch": "Edarsahub_Desarrollo",
        "production_allowed": False,
        "mode": "READ_ONLY_SQL",
        "objective": request["objective"],
        "human_summary_language": "es",
        "requester": {
            "email": "ricardo@edarsa.com.mx",
            "project": "EDARSAHUB",
            "chat": "hermetic-test",
            "source": "edarsahub-worker-ingress",
        },
        "actions": plan["actions"],
        "checks": plan["checks"],
        "scheduling": plan["scheduling"],
    }
    validated = gcp.validate_template(job)
    assert ujb.validate_prepublish_contract(validated) == []


@pytest.mark.parametrize(
    "foreign_domain",
    ["WORKER_CONTROL_PLANE", "COMERCIAL_POS", "RH", "SEC_RBAC", "AUTH_RBAC", "FINANZAS_CXP"],
)
def test_rls_physical_security_metadata_rejects_foreign_domains(foreign_domain):
    req = {
        "bounded_context": foreign_domain,
        "constraints": {"profile_code": "RLS_PHYSICAL_SECURITY_METADATA"},
    }
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_SQL_PROFILE_DOMAIN_FORBIDDEN"):
        sem._sql_readonly_profile_audit_builder(req)


def test_rls_physical_security_metadata_rejects_caller_sql_and_invalid_constraints():
    req = {
        "bounded_context": "RLS_GATE0",
        "constraints": {
            "profile_code": "RLS_PHYSICAL_SECURITY_METADATA",
            "sql": "SELECT TOP 1 * FROM dbo.Usuario_Catalogo",
        },
    }
    with pytest.raises(sem.SemanticCapabilityError, match="SEMANTIC_CONSTRAINTS_UNSUPPORTED"):
        sem._sql_readonly_profile_audit_builder(req)

    cap = sem.resolve_capability("SQL_READONLY_PROFILE_AUDIT")
    assert cap.modes == ("READ_ONLY_SQL",)
