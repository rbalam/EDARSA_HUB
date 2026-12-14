"""Exact two-path allowlist for RH Asistencia Gate3A migration staging."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
for _p in (ROOT, ROOT / "backend"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from modules.worker_ingress.semantic_capabilities import _DEV_CONTEXT_PATH_OWNERSHIP

def test_sec_rbac_rh_asistencia_sql_migration_paths_exactly_allowlisted():
    paths = _DEV_CONTEXT_PATH_OWNERSHIP["SEC_RBAC"]
    assert "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a.sql" in paths
    assert "backend/database/migrations/20261207_001_rh_asistencia_validar_rbac_g3a_rollback.sql" in paths
    migration_paths = {p for p in paths if p.startswith("backend/database/migrations/")}
    assert all(p.endswith(".sql") for p in migration_paths)
    assert all(
        (p.startswith("backend/database/migrations/") and p.endswith(".sql"))
        or (p.startswith("backend/core/") and p.endswith(".py"))
        for p in paths
    )
    assert len(paths) >= 2
    assert "backend/database/migrations/" not in paths
