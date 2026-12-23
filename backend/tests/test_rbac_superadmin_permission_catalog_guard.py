"""Preventive RBAC coverage certification guard (Máxima 17).

Integrates and hardens the AST + read-only HRLectura catalog coverage check into the
canonical code certification test suite without modifying SQL, permissions, or Production.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from scripts.agent_guardrails import validate_rbac_permission_coverage as guard  # noqa: E402


def test_static_rbac_permission_inventory_and_category_separation() -> None:
    report = guard.validate_static_permission_contracts(BACKEND_DIR)
    assert report["ok"] is True, report["violations"]
    assert report["production_touched"] is False
    assert report["total_permissions"] >= 80

    perms = report["permissions"]
    # Key permissions across all 3 canonical governance buckets must be detected
    assert perms["SERVIDORES_EJECUTAR"]["category"] == "TRANSVERSAL_SECURITY"
    assert perms["RBAC_ADMIN"]["category"] == "TRANSVERSAL_SECURITY"
    assert perms["CARGOS_AUTORIZAR"]["category"] == "OPERATIONAL_RESTRICTION"
    assert perms["COMPRAS_FACT_APROBAR"]["category"] == "OPERATIONAL_RESTRICTION"
    assert perms["AUDITORIAS_VER"]["category"] == "FUNCTIONAL_BUSINESS"
    assert "PERMISO_REQUERIDO" not in perms
    assert report["category_counts"]["TRANSVERSAL_SECURITY"] >= 15
    assert report["category_counts"]["OPERATIONAL_RESTRICTION"] >= 8
    assert report["category_counts"]["FUNCTIONAL_BUSINESS"] >= 50


def test_every_required_permission_exists_in_catalog_for_superadmin_when_sql_enabled() -> None:
    """Optional read-only HRLectura verification when EDARSAHUB_VERIFY_SQL_RBAC_GUARD=1 or env configured."""
    if os.environ.get("EDARSAHUB_VERIFY_SQL_RBAC_GUARD", "0") != "1":
        pytest.skip("Set EDARSAHUB_VERIFY_SQL_RBAC_GUARD=1 to run live HRLectura catalog check.")

    report = guard.verify_sql_superadmin_catalog_coverage(
        BACKEND_DIR,
        env_file=BACKEND_DIR / ".env",
    )
    assert report["sql_identity"]["db_name"].upper() == "EDARSAHUB"
    assert report["sql_identity"]["login_name"] == "HRLectura"
    assert report["sql_identity"]["db_user"] == "HRLectura"
    assert report["production_touched"] is False
    assert report["ok"] is True, (
        "Permisos exigidos por backend ausentes o no asignados a SUPERADMIN en catalogo SQL: "
        f"{report['missing_in_superadmin_catalog']}"
    )
