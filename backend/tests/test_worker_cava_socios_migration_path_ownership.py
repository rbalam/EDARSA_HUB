"""G1-P0-01B3: exact CAVA_SOCIOS SQL migration ownership; no SQL execution."""
import pytest
from modules.worker_ingress import semantic_capabilities as caps

FORWARD = "backend/database/migrations/20261129_001_cava_socios_physical_discrepancy_cases.sql"
ROLLBACK = "backend/database/migrations/20261129_001_cava_socios_physical_discrepancy_cases_rollback.sql"
EXPECTED = frozenset((FORWARD, ROLLBACK))


def test_only_exact_cava_migrations_owned():
    assert caps._DEV_CONTEXT_PATH_OWNERSHIP["CAVA_SOCIOS"] == EXPECTED
    for path in EXPECTED:
        assert caps._dev_validate_path(path, context="CAVA_SOCIOS") == path


@pytest.mark.parametrize("domain", ["RH", "COMERCIAL_POS", "WORKER_CONTROL_PLANE", "BOS.V1.QUALITY"])
def test_other_domains_denied(domain):
    for path in EXPECTED:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context=domain)


def test_no_global_sql_root_or_arbitrary_migration():
    catalog = {entry["code"]: entry for entry in caps.capability_catalog()}
    cap = catalog["DEVELOPMENT_MUTATION_BOUNDED"]
    assert "backend/database/migrations/" not in cap["allowed_path_roots"]
    assert cap["bounded_context_path_ownership"]["CAVA_SOCIOS"] == sorted(EXPECTED)
    for path in ("backend/database/migrations/20261129_002_cava_socios_other.sql", FORWARD + ".bak"):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context="CAVA_SOCIOS")
    with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_INVALID"):
        caps._dev_validate_path("backend/database/migrations/", context="CAVA_SOCIOS")
    for path in EXPECTED:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, allowed_roots=caps._DEV_TEST_ROOTS, context="CAVA_SOCIOS")


def test_no_sql_execution_capability_granted():
    assert caps._DEV_ALLOWED_OPERATIONS == frozenset({
        "replace_text", "insert_before", "insert_after", "append_once", "write_file"
    })
