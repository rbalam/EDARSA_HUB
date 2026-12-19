"""Contract tests for M4 Gate 2: COMPRAS_CANONICAL_SCHEMA_METADATA SQL profile & COMPRAS fixed hermetic pytest suite."""
from __future__ import annotations

import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for p in (REPO_ROOT, BACKEND_ROOT, REPO_ROOT / "tools" / "mirror_sync"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from backend.modules.worker_ingress import semantic_capabilities as sc
from tools.mirror_sync import readonly_audit_profiles as rap


def test_compras_sql_readonly_profile_registered_sealed_and_metadata_only():
    profiles = sc._SQL_READONLY_PROFILES
    assert "COMPRAS_CANONICAL_SCHEMA_METADATA" in profiles
    prof = profiles["COMPRAS_CANONICAL_SCHEMA_METADATA"]
    assert prof.source == "EDARSAHUB"
    assert prof.login_policy == "HRLectura"
    assert prof.read_only is True
    assert "COMPRAS" in prof.bounded_contexts
    assert "WORKER_CONTROL_PLANE" in prof.bounded_contexts
    assert len(prof.queries) == 7

    forbidden = re.compile(r"\b(INSERT|UPDATE|DELETE|MERGE|DROP|ALTER|CREATE|EXEC|TRUNCATE|GRANT|REVOKE)\b", re.I)
    for q in prof.queries:
        sql = str(q["sql"])
        assert not forbidden.search(sql), f"Forbidden SQL keyword in {q['name']}"
        assert "FROM dbo." not in sql, f"Business table read forbidden in metadata-only profile {q['name']}"
        assert any(tok in sql for tok in ("sys.", "DB_NAME()", "SUSER_SNAME()", "HAS_PERMS_BY_NAME"))

    assert rap.is_allowed_readonly_audit_profile("COMPRAS_CANONICAL_SCHEMA_METADATA") is True
    checks = rap.build_readonly_audit_checks("COMPRAS_CANONICAL_SCHEMA_METADATA")
    assert len(checks) == 1
    assert checks[0]["type"] == "sql_readonly_audit"
    assert checks[0]["source"] == "EDARSAHUB"
    assert len(checks[0]["queries"]) == 7


def test_compras_fixed_pytest_suite_registered_hermetic_and_paths_exist():
    suites = sc.pytest_certification_suites()
    assert "COMPRAS" in suites
    suite = suites["COMPRAS"]
    assert suite.bounded_context == "COMPRAS"
    assert suite.isolation == "HERMETIC_READONLY"
    assert suite.requires_sql is False
    assert suite.requires_network is False
    assert suite.allows_server_import is False
    assert len(suite.paths) == 5
    for rel in suite.paths:
        assert (REPO_ROOT / rel).is_file(), f"Missing Compras suite path: {rel}"

    built = sc._worker_pytest_certification_readonly_builder({"bounded_context": "COMPRAS", "constraints": {}})
    assert built["actions"] == []
    assert built["checks"][0]["type"] == "pytest"
    assert built["checks"][0]["isolation"] == "HERMETIC_READONLY"
    assert built["checks"][0]["paths"] == list(suite.paths)


def test_cross_domain_handoff_allows_semantic_assessment_constraint():
    assert "semantic_assessment" in sc._CROSS_DOMAIN_HANDOFF_ALLOWED_CONSTRAINTS
    meta = sc._CAPABILITY_METADATA["CROSS_DOMAIN_HANDOFF_REGISTER"]
    assert "semantic_assessment" in meta["allowed_constraints"]
