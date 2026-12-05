"""Gate 2C: only the two inventory production migration files may be edited.

This test authorizes no SQL execution, no global path root, and no other domains.
"""
import pytest
from modules.worker_ingress import semantic_capabilities as caps

FORWARD = "backend/database/migrations/20261205_001_inventarios_tablajeria_transformacion_tipos.sql"
ROLLBACK = "backend/database/migrations/20261205_001_inventarios_tablajeria_transformacion_tipos_rollback.sql"
OWNED = frozenset({FORWARD, ROLLBACK})


def test_exact_inventory_production_migration_ownership():
    assert caps._DEV_CONTEXT_PATH_OWNERSHIP["INVENTARIOS"] == OWNED
    for path in OWNED:
        assert caps._dev_validate_path(path, context="INVENTARIOS") == path


@pytest.mark.parametrize("domain", ["TABLAJERIA", "WORKER_INGRESS", "WORKER_CONTROL_PLANE", "SEC_RBAC", "COMERCIAL_POS", "RH"])
def test_foreign_domains_cannot_change_inventory_migrations(domain):
    for path in OWNED:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context=domain)


def test_no_migration_directory_grant_or_extra_files():
    capability = next(c for c in caps.capability_catalog() if c["code"] == "DEVELOPMENT_MUTATION_BOUNDED")
    assert "backend/database/migrations/" not in capability["allowed_path_roots"]
    assert capability["bounded_context_path_ownership"]["INVENTARIOS"] == sorted(OWNED)
    for denied in ("backend/database/migrations/20261205_002_inventarios_extra.sql", FORWARD + ".bak"):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(denied, context="INVENTARIOS")
    for path in OWNED:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, allowed_roots=caps._DEV_TEST_ROOTS, context="INVENTARIOS")


def test_registry_ownership_does_not_authorize_sql_execution():
    assert caps._DEV_ALLOWED_OPERATIONS == frozenset({
        "replace_text", "insert_before", "insert_after", "append_once", "write_file"
    })
    migration = next(c for c in caps.capability_catalog() if c["code"] == "SQL_MIGRATION_DEVELOPMENT")
    assert "authorization_ref" in migration["required_constraints"]
