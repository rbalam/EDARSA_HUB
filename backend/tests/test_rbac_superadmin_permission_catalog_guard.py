"""Preventive RBAC coverage certification guard (Máxima 17) & M0 SQL least-privilege checks.

Integrates and hardens the AST + read-only catalog coverage check into the canonical code
certification test suite without modifying SQL, permissions, credentials, or Production.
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


class _FakeReadOnlyCursor:
    def __init__(self, ident_row: dict, catalog_rows: list[dict]) -> None:
        self._ident_row = ident_row
        self._catalog_rows = catalog_rows
        self._step = 0

    def execute(self, sql: str) -> None:
        assert "INSERT" not in sql.upper()
        assert "UPDATE" not in sql.upper()
        assert "DELETE" not in sql.upper()
        assert "ALTER" not in sql.upper()
        self._step += 1

    def fetchone(self) -> dict:
        return dict(self._ident_row)

    def fetchall(self) -> list[dict]:
        return list(self._catalog_rows)


class _FakeReadOnlyConn:
    def __init__(self, ident_row: dict, catalog_rows: list[dict]) -> None:
        self._ident_row = ident_row
        self._catalog_rows = catalog_rows
        self.closed = False

    def cursor(self, as_dict: bool = True) -> _FakeReadOnlyCursor:
        assert as_dict is True
        return _FakeReadOnlyCursor(self._ident_row, self._catalog_rows)

    def close(self) -> None:
        self.closed = True


def _full_catalog_rows() -> list[dict]:
    inv = guard.collect_required_permission_inventory(BACKEND_DIR)
    return [
        {"code_underscore": code.upper(), "code_dot": code.lower()}
        for code in inv
    ]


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


def test_m0_sql_guard_accepts_hub_auditor_sql_least_privilege_strict(monkeypatch) -> None:
    import core.sql_first.connection_factory as cf

    fake_conn = _FakeReadOnlyConn(
        {
            "db_name": "EDARSAHUB",
            "login_name": "HUB_Auditor_SQL",
            "db_user": "HUB_Auditor_SQL",
            "is_db_datareader": 1,
            "is_db_owner": 0,
            "is_db_securityadmin": 0,
            "is_db_ddladmin": 0,
            "is_db_accessadmin": 0,
            "is_db_backupoperator": 0,
            "is_db_datawriter": 0,
        },
        _full_catalog_rows(),
    )
    monkeypatch.setattr(cf, "get_edarsahub_pymssql_connection", lambda **_kw: fake_conn)

    report = guard.verify_sql_superadmin_catalog_coverage(
        BACKEND_DIR,
        strict_least_privilege=True,
    )
    assert fake_conn.closed is True
    assert report["ok"] is True
    assert report["mode"] == "READONLY_SQL_HUB_AUDITOR_SQL"
    assert report["is_datareader"] is True
    assert report["privileged_roles_detected"] == []
    assert report["least_privilege_compliant"] is True
    assert report["strict_least_privilege"] is True
    assert report["production_touched"] is False


def test_m0_sql_guard_flags_elevated_hrlectura_and_fails_closed_in_strict_mode(monkeypatch) -> None:
    import core.sql_first.connection_factory as cf

    ident = {
        "db_name": "EDARSAHUB",
        "login_name": "HRLectura",
        "db_user": "HRLectura",
        "is_db_datareader": 1,
        "is_db_owner": 1,
        "is_db_securityadmin": 1,
        "is_db_ddladmin": 1,
        "is_db_accessadmin": 0,
        "is_db_backupoperator": 0,
        "is_db_datawriter": 1,
    }
    rows = _full_catalog_rows()
    monkeypatch.setattr(cf, "get_edarsahub_pymssql_connection", lambda **_kw: _FakeReadOnlyConn(ident, rows))

    advisory = guard.verify_sql_superadmin_catalog_coverage(
        BACKEND_DIR,
        strict_least_privilege=False,
    )
    assert advisory["ok"] is True
    assert advisory["least_privilege_compliant"] is False
    assert advisory["privileged_roles_detected"] == [
        "db_owner",
        "db_securityadmin",
        "db_ddladmin",
        "db_datawriter",
    ]

    strict = guard.verify_sql_superadmin_catalog_coverage(
        BACKEND_DIR,
        strict_least_privilege=True,
    )
    assert strict["ok"] is False
    assert strict["least_privilege_compliant"] is False
    assert strict["strict_least_privilege"] is True


def test_m0_sql_guard_rejects_unauthorized_sql_login_fail_closed(monkeypatch) -> None:
    import core.sql_first.connection_factory as cf

    for bad_login in ("sa", "HUB_Escritura"):
        fake_conn = _FakeReadOnlyConn(
            {
                "db_name": "EDARSAHUB",
                "login_name": bad_login,
                "db_user": bad_login,
                "is_db_datareader": 1,
                "is_db_owner": 1,
                "is_db_securityadmin": 0,
                "is_db_ddladmin": 0,
                "is_db_accessadmin": 0,
                "is_db_backupoperator": 0,
                "is_db_datawriter": 1,
            },
            [],
        )
        monkeypatch.setattr(cf, "get_edarsahub_pymssql_connection", lambda **_kw: fake_conn)
        with pytest.raises(RuntimeError, match="READONLY_SQL_IDENTITY_VERIFICATION_FAILED"):
            guard.verify_sql_superadmin_catalog_coverage(BACKEND_DIR)
        assert fake_conn.closed is True


def test_every_required_permission_exists_in_catalog_for_superadmin_when_sql_enabled() -> None:
    """Optional read-only SQL verification when EDARSAHUB_VERIFY_SQL_RBAC_GUARD=1."""
    if os.environ.get("EDARSAHUB_VERIFY_SQL_RBAC_GUARD", "0") != "1":
        pytest.skip("Set EDARSAHUB_VERIFY_SQL_RBAC_GUARD=1 to run live read-only catalog check.")

    report = guard.verify_sql_superadmin_catalog_coverage(
        BACKEND_DIR,
        env_file=BACKEND_DIR / ".env",
    )
    assert report["sql_identity"]["db_name"].upper() == "EDARSAHUB"
    assert report["sql_identity"]["login_name"] in guard.resolve_allowed_readonly_logins()
    assert report["sql_identity"]["db_user"] == report["sql_identity"]["login_name"]
    assert report["production_touched"] is False
    assert report["ok"] is True, (
        "Permisos exigidos por backend ausentes o no asignados a SUPERADMIN en catalogo SQL: "
        f"{report['missing_in_superadmin_catalog']}"
    )
