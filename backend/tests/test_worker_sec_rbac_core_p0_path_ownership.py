"""Exact SEC_RBAC core P0 security & RBACSQLService path ownership contract."""
from __future__ import annotations

import pytest
from modules.worker_ingress import semantic_capabilities as caps

CORE_OWNED = frozenset((
    "backend/core/auth/sql_user_identity.py",
    "backend/core/corporate_filters/request_resolver.py",
    "backend/core/rbac/middleware.py",
    "backend/core/rbac/routes.py",
    "backend/core/rbac/service.py",
    "backend/core/rbac_helper.py",
    "backend/core/rbac_helper_sql.py",
    "backend/core/rbac_sql/service.py",
    "backend/core/security.py",
    "backend/core/user_access_context.py",
))

PREEXISTING_MIGRATIONS = frozenset((
    "backend/database/migrations/20261201_001_sec_rbac_remote_access_catalog.sql",
    "backend/database/migrations/20261201_001_sec_rbac_remote_access_catalog_rollback.sql",
    "backend/database/migrations/20261204_001_frente1_rbac_centro_control_superadmin_catalogos.sql",
    "backend/database/migrations/20261204_001_frente1_rbac_centro_control_superadmin_catalogos_rollback.sql",
    "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a.sql",
    "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a_rollback.sql",
))


def test_sec_rbac_exact_core_paths_and_preexisting_migrations_preserved():
    owned = caps._DEV_CONTEXT_PATH_OWNERSHIP["SEC_RBAC"]
    assert CORE_OWNED | PREEXISTING_MIGRATIONS == owned
    for path in CORE_OWNED:
        assert caps._dev_validate_path(path, context="SEC_RBAC") == path
        allowed_domains = {"SEC_RBAC", "AUTH_RBAC"} if path == "backend/core/auth/sql_user_identity.py" else {"SEC_RBAC"}
        assert all(
            path not in paths
            for domain, paths in caps._DEV_CONTEXT_PATH_OWNERSHIP.items()
            if domain not in allowed_domains
        )


@pytest.mark.parametrize(
    "domain",
    [
        "RH",
        "COMERCIAL_POS",
        "CONEXIONES_COMUNICACIONES",
        "FINANZAS_CXP",
        "INVENTARIOS",
        "WORKER_CONTROL_PLANE",
        "BOS.V1.QUALITY",
    ],
)
def test_other_domains_denied_sec_rbac_core_paths(domain):
    for path in CORE_OWNED:
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(path, context=domain)


def test_no_global_core_root_or_arbitrary_core_files_for_sec_rbac():
    catalog = {entry["code"]: entry for entry in caps.capability_catalog()}
    cap = catalog["DEVELOPMENT_MUTATION_BOUNDED"]
    assert "backend/core/" not in cap["allowed_path_roots"]
    assert "backend/core" not in cap["allowed_path_roots"]
    assert CORE_OWNED <= set(cap["bounded_context_path_ownership"]["SEC_RBAC"])
    for forbidden in (
        "backend/core/db.py",
        "backend/core/server_registry.py",
        "backend/core/inventory_analysis_core.py",
        "backend/server.py",
    ):
        with pytest.raises(caps.SemanticCapabilityError, match="SEMANTIC_DEV_PATH_FORBIDDEN"):
            caps._dev_validate_path(forbidden, context="SEC_RBAC")
