#!/usr/bin/env python3
"""Preventive RBAC permission coverage guardrail for EDARSAHUB BOS code certification (Máxima 17).

Reuses canonical repository static AST analysis (zero writes, zero SQL mutation) and optional
read-only SQL verification exclusively via an authorized read-only auditor login
(HUB_Auditor_SQL preferred under M0, HRLectura supported during M0 transition; asserting
DB_NAME()='EDARSAHUB' and login/user identity fail-closed plus IS_ROLEMEMBER least-privilege telemetry).

Differentiates:
- TRANSVERSAL_SECURITY: cross-cutting security, RBAC, scheduler, config, server execution controls
- OPERATIONAL_RESTRICTION: approval/authorization/override/reversal/execution workflow gates
- FUNCTIONAL_BUSINESS: domain-level functional read/write permissions

Never modifies SQL, permissions, credentials, DOGHAUS 8018, or Production.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Sequence

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"

SCAN_DIRS: tuple[str, ...] = ("core", "modules", "api")
SCAN_FILES: tuple[str, ...] = ("server.py",)

DEFAULT_ALLOWED_READONLY_LOGINS: tuple[str, ...] = (
    "HUB_Auditor_SQL",
    "HRLectura",
)

PRIVILEGED_SQL_ROLES: tuple[str, ...] = (
    "db_owner",
    "db_securityadmin",
    "db_ddladmin",
    "db_accessadmin",
    "db_backupoperator",
    "db_datawriter",
)

PERMISSION_CALLS: frozenset[str] = frozenset({
    "require_permission",
    "require_permission_dual",
    "require_any_permission",
    "require_explicit_permission",
    "require_explicit_permission_dual",
    "RBACDependency",
    "RBACExplicitDependency",
    "check_permission",
    "has_permission",
    "can_access_permission",
    "can_access_permission_sql",
})

CODE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*(?:[._][A-Za-z0-9]+)+$")

TRANSVERSAL_SECURITY_PREFIXES: tuple[str, ...] = (
    "RBAC_",
    "SEGURIDAD_",
    "CENTRO_CONTROL_",
    "SCHEDULER_",
    "SISTEMA_RBAC_",
    "CONFIG_",
    "SYNC_AGENT_",
    "SLA_",
    "SERVIDORES_",
)

OPERATIONAL_RESTRICTION_TOKENS: tuple[str, ...] = (
    "_AUTORIZAR",
    "_APROBAR",
    "_OVERRIDE",
    "_REVERTIR",
    "_CANCELAR",
    "_EJECUTAR",
    "_EXONERAR",
    "_DISPUTAR",
)

FORBIDDEN_PLACEHOLDER_CODES: frozenset[str] = frozenset({
    "PERMISO_REQUERIDO",
    "EXAMPLE_PERM",
    "TEST_PERMISSION",
})


def _call_name(node: ast.Call) -> str:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return ""


def _iter_backend_sources(backend_root: Path = BACKEND_DIR):
    for name in SCAN_FILES:
        path = backend_root / name
        if path.is_file():
            yield path
    for folder in SCAN_DIRS:
        base = backend_root / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            if "tests" not in path.parts and "__pycache__" not in path.parts:
                yield path


def classify_permission_category(code: str) -> str:
    """Classify one permission code into transversal security, operational restriction, or functional business."""
    up = str(code or "").strip().upper()
    if any(up.startswith(pref) for pref in TRANSVERSAL_SECURITY_PREFIXES):
        return "TRANSVERSAL_SECURITY"
    if any(tok in up for tok in OPERATIONAL_RESTRICTION_TOKENS):
        return "OPERATIONAL_RESTRICTION"
    return "FUNCTIONAL_BUSINESS"


def collect_required_permission_inventory(backend_root: Path = BACKEND_DIR) -> dict[str, dict[str, Any]]:
    """Collect every permission code required by backend RBAC guards via static AST (no docstrings)."""
    inventory: dict[str, dict[str, Any]] = {}
    for path in _iter_backend_sources(backend_root):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except SyntaxError:
            continue
        rel = str(path.relative_to(backend_root))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = _call_name(node)
            if fn not in PERMISSION_CALLS:
                continue
            for arg in node.args:
                if not (isinstance(arg, ast.Constant) and isinstance(arg.value, str)):
                    continue
                val = arg.value.strip()
                if not CODE_RE.fullmatch(val):
                    continue
                entry = inventory.setdefault(
                    val,
                    {
                        "code": val,
                        "category": classify_permission_category(val),
                        "locations": [],
                        "guard_calls": [],
                    },
                )
                loc = f"{rel}:{node.lineno}"
                if loc not in entry["locations"]:
                    entry["locations"].append(loc)
                if fn not in entry["guard_calls"]:
                    entry["guard_calls"].append(fn)
    return dict(sorted(inventory.items(), key=lambda kv: kv[0]))


def validate_static_permission_contracts(backend_root: Path = BACKEND_DIR) -> dict[str, Any]:
    """Hermetic static validation (runs without SQL) enforcing Máxima 17 formatting & hygiene."""
    inv = collect_required_permission_inventory(backend_root)
    violations: list[dict[str, Any]] = []
    category_counts = {
        "TRANSVERSAL_SECURITY": 0,
        "OPERATIONAL_RESTRICTION": 0,
        "FUNCTIONAL_BUSINESS": 0,
    }
    for code, meta in inv.items():
        category_counts[meta["category"]] += 1
        if code.upper() in FORBIDDEN_PLACEHOLDER_CODES or "*" in code:
            violations.append({
                "code": code,
                "reason": "FORBIDDEN_PLACEHOLDER_OR_WILDCARD_PERMISSION",
                "locations": meta["locations"],
            })
    return {
        "schema": "edarsahub.rbac-permission-coverage-guard.v1",
        "mode": "STATIC_HERMETIC",
        "ok": len(violations) == 0 and len(inv) > 0,
        "total_permissions": len(inv),
        "category_counts": category_counts,
        "violations": violations,
        "permissions": inv,
        "production_touched": False,
    }


def resolve_allowed_readonly_logins(allowed_logins: Sequence[str] | None = None) -> tuple[str, ...]:
    """Resolve the allowlist of read-only SQL logins permitted for catalog auditing (M0)."""
    if allowed_logins is not None:
        cleaned = tuple(str(x).strip() for x in allowed_logins if str(x).strip())
        if not cleaned:
            raise RuntimeError("READONLY_SQL_ALLOWED_LOGINS_EMPTY")
        return cleaned
    raw = str(os.environ.get("EDARSAHUB_RBAC_GUARD_ALLOWED_LOGINS") or "").strip()
    if not raw:
        return DEFAULT_ALLOWED_READONLY_LOGINS
    cleaned = tuple(part.strip() for part in raw.split(",") if part.strip())
    if not cleaned:
        raise RuntimeError("READONLY_SQL_ALLOWED_LOGINS_EMPTY")
    return cleaned


def verify_sql_superadmin_catalog_coverage(
    backend_root: Path = BACKEND_DIR,
    *,
    env_file: Path | None = None,
    allowed_logins: Sequence[str] | None = None,
    strict_least_privilege: bool | None = None,
) -> dict[str, Any]:
    """Read-only SQL verification via authorized auditor login against EDARSAHUB catalog.

    Fails closed if DB_NAME() != 'EDARSAHUB', if SUSER_SNAME()/USER_NAME() is not in the
    configured read-only allowlist (HUB_Auditor_SQL / HRLectura), or if strict_least_privilege
    is enabled while the SQL identity holds write/admin roles (db_owner, db_securityadmin, etc.).
    Never executes any write statement.
    """
    static_res = validate_static_permission_contracts(backend_root)
    inv = static_res["permissions"]
    allowed = resolve_allowed_readonly_logins(allowed_logins)
    strict = (
        bool(strict_least_privilege)
        if strict_least_privilege is not None
        else os.environ.get("EDARSAHUB_RBAC_GUARD_STRICT_LEAST_PRIVILEGE", "0") == "1"
    )

    if str(backend_root) not in sys.path:
        sys.path.insert(0, str(backend_root))
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))

    if env_file is not None and env_file.is_file():
        from dotenv import load_dotenv

        load_dotenv(str(env_file), override=False)

    from core.sql_first.connection_factory import get_edarsahub_pymssql_connection

    conn = get_edarsahub_pymssql_connection(timeout=30, login_timeout=15, autocommit=True)
    try:
        cur = conn.cursor(as_dict=True)
        cur.execute(
            """
            SELECT DB_NAME() AS db_name,
                   SUSER_SNAME() AS login_name,
                   USER_NAME() AS db_user,
                   IS_ROLEMEMBER('db_datareader') AS is_db_datareader,
                   IS_ROLEMEMBER('db_owner') AS is_db_owner,
                   IS_ROLEMEMBER('db_securityadmin') AS is_db_securityadmin,
                   IS_ROLEMEMBER('db_ddladmin') AS is_db_ddladmin,
                   IS_ROLEMEMBER('db_accessadmin') AS is_db_accessadmin,
                   IS_ROLEMEMBER('db_backupoperator') AS is_db_backupoperator,
                   IS_ROLEMEMBER('db_datawriter') AS is_db_datawriter
            """
        )
        raw_ident = cur.fetchone() or {}
        db_name = str(raw_ident.get("db_name") or "")
        login_name = str(raw_ident.get("login_name") or "")
        db_user = str(raw_ident.get("db_user") or "")
        if (
            db_name.upper() != "EDARSAHUB"
            or login_name not in allowed
            or db_user not in allowed
            or login_name != db_user
        ):
            raise RuntimeError("READONLY_SQL_IDENTITY_VERIFICATION_FAILED")

        ident = {
            "db_name": db_name,
            "login_name": login_name,
            "db_user": db_user,
        }
        is_datareader = int(raw_ident.get("is_db_datareader") or 0) == 1
        privileged_roles_detected = [
            role
            for role in PRIVILEGED_SQL_ROLES
            if int(raw_ident.get(f"is_{role}") or 0) == 1
        ]
        least_privilege_compliant = bool(is_datareader and not privileged_roles_detected)

        cur.execute(
            """
            SELECT UPPER(CONCAT(m.CodigoModulo, '_', a.CodigoAccion)) AS code_underscore,
                   LOWER(CONCAT(m.CodigoModulo, '.', a.CodigoAccion)) AS code_dot
            FROM dbo.Usuario_PermisosRolModulo prm
            JOIN dbo.Usuario_Roles r ON r.RolID = prm.RolID AND r.Activo = 1
                 AND UPPER(LTRIM(RTRIM(r.CodigoRol))) = 'SUPERADMIN'
            JOIN dbo.Usuario_Modulos m ON m.ModuloID = prm.ModuloID AND m.Activo = 1
            JOIN dbo.Usuario_Acciones a ON a.AccionID = prm.AccionID AND a.Activo = 1
            WHERE prm.Activo = 1 AND prm.Permitido = 1
            """
        )
        rows = cur.fetchall()
    finally:
        conn.close()

    underscore = {str(r["code_underscore"]).upper() for r in rows if r.get("code_underscore")}
    dotted = {str(r["code_dot"]).lower() for r in rows if r.get("code_dot")}
    missing = {
        code: {
            "category": meta["category"],
            "locations": meta["locations"],
        }
        for code, meta in inv.items()
        if code.upper() not in underscore and code.lower() not in dotted
    }
    privilege_ok = least_privilege_compliant if strict else True
    return {
        "schema": "edarsahub.rbac-permission-coverage-guard.v1",
        "mode": f"READONLY_SQL_{login_name.upper()}",
        "sql_identity": ident,
        "allowed_readonly_logins": list(allowed),
        "is_datareader": is_datareader,
        "privileged_roles_detected": privileged_roles_detected,
        "least_privilege_compliant": least_privilege_compliant,
        "strict_least_privilege": strict,
        "ok": static_res["ok"] and len(missing) == 0 and privilege_ok,
        "total_permissions": static_res["total_permissions"],
        "category_counts": static_res["category_counts"],
        "missing_in_superadmin_catalog_count": len(missing),
        "missing_in_superadmin_catalog": missing,
        "static_violations": static_res["violations"],
        "production_touched": False,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="EDARSAHUB BOS Preventive RBAC Coverage Guard (Máxima 17)")
    parser.add_argument(
        "--verify-sql",
        action="store_true",
        help="Also verify coverage against EDARSAHUB via authorized read-only SQL login (READ_ONLY).",
    )
    parser.add_argument(
        "--strict-least-privilege",
        action="store_true",
        help="Fail closed when the SQL auditor login holds write/admin roles (M0 least-privilege gate).",
    )
    parser.add_argument("--json", action="store_true", help="Emit JSON summary.")
    args = parser.parse_args(argv)

    if args.verify_sql:
        report = verify_sql_superadmin_catalog_coverage(
            env_file=BACKEND_DIR / ".env",
            strict_least_privilege=True if args.strict_least_privilege else None,
        )
    else:
        report = validate_static_permission_contracts()

    if args.json:
        out = {k: v for k, v in report.items() if k != "permissions"}
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["ok"] else "FAIL"
        print(f"RBAC_PERMISSION_COVERAGE_GUARD={status}")
        print(f"MODE={report['mode']}")
        print(f"TOTAL_PERMISSIONS={report['total_permissions']}")
        print(f"CATEGORIES={json.dumps(report['category_counts'])}")
        if args.verify_sql:
            print(f"MISSING_IN_SUPERADMIN={report['missing_in_superadmin_catalog_count']}")
            print(f"LEAST_PRIVILEGE_COMPLIANT={report['least_privilege_compliant']}")
            print(f"PRIVILEGED_ROLES={json.dumps(report['privileged_roles_detected'])}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
