"""Exact Comercial KPI ownership; no SQL execution or global path grants."""
import pytest
from modules.worker_ingress import semantic_capabilities as caps

EXPECTED = frozenset({
    "backend/core/kpis_canonicos/service.py",
    "backend/database/migrations/20261130_001_comercial_kpi_catalog_v1.sql",
    "backend/database/migrations/20261130_001_comercial_kpi_catalog_v1_rollback.sql",
})


def test_exact_comercial_kpi_paths():
    assert caps._DEV_CONTEXT_PATH_OWNERSHIP["COMERCIAL_ANALYTICS"] == EXPECTED
    for path in EXPECTED:
        assert caps._dev_validate_path(path, context="COMERCIAL_ANALYTICS") == path


def test_other_domains_cannot_inherit_comercial_paths():
    domains = set(caps._DEV_CONTEXT_PATH_OWNERSHIP) | {"WORKER_CONTROL_PLANE", "WORKER_INGRESS"}
    for domain in domains - {"COMERCIAL_ANALYTICS"}:
        for path in EXPECTED:
            with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
                caps._dev_validate_path(path, context=domain)


def test_no_broad_core_or_migration_permission():
    cap = next(c for c in caps.capability_catalog() if c["code"] == "DEVELOPMENT_MUTATION_BOUNDED")
    assert "backend/core/" not in cap["allowed_path_roots"]
    assert "backend/database/migrations/" not in cap["allowed_path_roots"]
    assert cap["bounded_context_path_ownership"]["COMERCIAL_ANALYTICS"] == sorted(EXPECTED)
    for path in (
        "backend/core/kpis_canonicos/other.py",
        "backend/core/utils/operational_window.py",
        "backend/database/migrations/20261130_002_comercial_other.sql",
    ):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context="COMERCIAL_ANALYTICS")
    for path in EXPECTED:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, allowed_roots=caps._DEV_TEST_ROOTS, context="COMERCIAL_ANALYTICS")


def test_no_sql_execution_operation_granted():
    assert caps._DEV_ALLOWED_OPERATIONS == frozenset({
        "replace_text", "insert_before", "insert_after", "append_once", "write_file"
    })
