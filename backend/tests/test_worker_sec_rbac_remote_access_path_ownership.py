"""Exact SEC_RBAC remote access migration ownership; no SQL execution."""
import pytest
from modules.worker_ingress import semantic_capabilities as caps

FORWARD = "backend/database/migrations/20261201_001_sec_rbac_remote_access_catalog.sql"
ROLLBACK = "backend/database/migrations/20261201_001_sec_rbac_remote_access_catalog_rollback.sql"
EXPECTED = frozenset((FORWARD, ROLLBACK))
PREVIOUS = frozenset((
    "backend/database/migrations/20261204_001_frente1_rbac_centro_control_superadmin_catalogos.sql",
    "backend/database/migrations/20261204_001_frente1_rbac_centro_control_superadmin_catalogos_rollback.sql",
    "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a.sql",
    "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a_rollback.sql",
))

def test_exact_paths_and_preserved_existing_ownership():
    assert EXPECTED | PREVIOUS <= caps._DEV_CONTEXT_PATH_OWNERSHIP["SEC_RBAC"]
    for path in EXPECTED:
        assert caps._dev_validate_path(path, context="SEC_RBAC") == path
        assert all(path not in paths for domain, paths in caps._DEV_CONTEXT_PATH_OWNERSHIP.items() if domain != "SEC_RBAC")

@pytest.mark.parametrize("domain", ["RH", "COMERCIAL_POS", "WORKER_CONTROL_PLANE", "COMUNICACIONES_DNS_REMOTE", "BOS.V1.QUALITY"])
def test_other_domains_denied(domain):
    for path in EXPECTED:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context=domain)

def test_no_global_root_or_arbitrary_migration():
    catalog = {entry["code"]: entry for entry in caps.capability_catalog()}
    cap = catalog["DEVELOPMENT_MUTATION_BOUNDED"]
    assert "backend/database/migrations/" not in cap["allowed_path_roots"]
    assert EXPECTED <= set(cap["bounded_context_path_ownership"]["SEC_RBAC"])
    for path in (FORWARD + ".bak", "backend/database/migrations/20261201_002_sec_rbac_remote_other.sql"):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context="SEC_RBAC")
    for path in EXPECTED:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, allowed_roots=caps._DEV_TEST_ROOTS, context="SEC_RBAC")

def test_no_sql_execution_operation_granted():
    assert caps._DEV_ALLOWED_OPERATIONS == frozenset({
        "replace_text", "insert_before", "insert_after", "append_once", "write_file"
    })
