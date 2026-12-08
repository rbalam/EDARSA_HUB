"""Exact two-path allowlist for RH Asistencia Gate3A migration staging."""
from modules.worker_ingress.semantic_capabilities import _DEV_CONTEXT_PATH_OWNERSHIP

def test_sec_rbac_rh_asistencia_sql_migration_paths_exactly_allowlisted():
    paths = _DEV_CONTEXT_PATH_OWNERSHIP["SEC_RBAC"]
    assert "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a.sql" in paths
    assert "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a_rollback.sql" in paths
    assert len(paths) == 4
    assert "backend/database/migrations/" not in paths
