"""Canonical SQL DEV/PROD Environment Isolation Guard (P0 M4).

Enforces fail-closed separation between Development, QA Isolated Lab, and Production
SQL targets without exposing credentials, passwords, or full connection strings.
Reuses core.config.edarsahub_config as the single source of SQL configuration.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any, Mapping


DEVELOPMENT_BRANCH = "Edarsahub_Desarrollo"
PRODUCTION_BRANCH = "Edarsahub_Produccion"
CANONICAL_READONLY_LOGIN = "HRLectura"

_PROD_HOST_TOKENS = (
    "prod",
    "production",
    "produccion",
    "live",
)
_PROD_DB_TOKENS = (
    "_prod",
    "edarsahub_prod",
    "produccion",
    "production",
)


class SqlIsolationError(ValueError):
    """Fail-closed SQL DEV/PROD isolation violation."""


@dataclass(frozen=True)
class SqlIsolationVerdict:
    allowed: bool
    environment_class: str
    target_branch: str
    operation_mode: str
    database_redacted: str
    login_policy_ok: bool
    production_touched: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "allowed": self.allowed,
            "environment_class": self.environment_class,
            "target_branch": self.target_branch,
            "operation_mode": self.operation_mode,
            "database_redacted": self.database_redacted,
            "login_policy_ok": self.login_policy_ok,
            "production_touched": self.production_touched,
            "reasons": list(self.reasons),
        }


def _classify_sql_target(host: str, database: str, env_label: str) -> str:
    env_low = str(env_label or "").strip().lower()
    host_low = str(host or "").strip().lower()
    db_low = str(database or "").strip().lower()

    if env_low in {"prod", "production", "produccion"}:
        return "PRODUCTION"
    if any(tok in host_low for tok in _PROD_HOST_TOKENS):
        return "PRODUCTION"
    if any(tok in db_low for tok in _PROD_DB_TOKENS):
        return "PRODUCTION"
    if db_low.endswith("_qa_lab") or db_low.endswith("_synthetic") or env_low in {"qa_lab", "synthetic_lab"}:
        return "QA_ISOLATED_LAB"
    if host_low or db_low:
        return "DEVELOPMENT"
    return "UNCONFIGURED"


def evaluate_sql_dev_prod_isolation(
    *,
    target_branch: str = DEVELOPMENT_BRANCH,
    operation_mode: str = "READ_ONLY",
    production_allowed: bool = False,
    has_scoped_sql_authorization: bool = False,
    has_verified_isolated_target: bool = False,
    sql_host: str | None = None,
    sql_database: str | None = None,
    sql_login: str | None = None,
    runtime_env: str | None = None,
) -> SqlIsolationVerdict:
    """Evaluate SQL DEV/PROD isolation fail-closed without logging any secret."""
    branch = str(target_branch or "").strip()
    mode = str(operation_mode or "READ_ONLY").strip().upper()
    host = str(sql_host if sql_host is not None else os.getenv("EDARSAHUB_SQL_HOST", "")).strip()
    database = str(sql_database if sql_database is not None else os.getenv("EDARSAHUB_SQL_DATABASE", "")).strip()
    login = str(sql_login if sql_login is not None else os.getenv("EDARSAHUB_SQL_USER", "")).strip()
    env_label = str(
        runtime_env if runtime_env is not None else (os.getenv("EDARSAHUB_ENV") or os.getenv("APP_ENV") or "development")
    ).strip()

    env_class = _classify_sql_target(host, database, env_label)
    reasons: list[str] = []

    if production_allowed is True:
        reasons.append("SQL_PRODUCTION_FLAG_FORBIDDEN")

    if branch == PRODUCTION_BRANCH:
        reasons.append("SQL_PRODUCTION_BRANCH_FORBIDDEN")
    elif branch != DEVELOPMENT_BRANCH:
        reasons.append(f"SQL_UNSUPPORTED_BRANCH:{branch}")

    if env_class == "PRODUCTION":
        reasons.append("SQL_PRODUCTION_TARGET_FORBIDDEN_IN_DEVELOPMENT")

    login_policy_ok = True
    if mode == "READ_ONLY":
        if login and login != CANONICAL_READONLY_LOGIN:
            login_policy_ok = False
            reasons.append("SQL_READONLY_REQUIRES_HRLECTURA_LOGIN")
    elif mode in {"WRITE", "MIGRATION"}:
        if not has_scoped_sql_authorization:
            reasons.append("SQL_WRITE_REQUIRES_SCOPED_AUTHORIZATION")
        # Hostname/database tokens and an APP_ENV label are not isolation
        # evidence. Require an independently verified target for SQL writes.
        if not has_verified_isolated_target:
            reasons.append("SQL_ISOLATION_EVIDENCE_REQUIRED")
        if env_class not in {"DEVELOPMENT", "QA_ISOLATED_LAB"}:
            reasons.append(f"SQL_WRITE_ENVIRONMENT_NOT_ISOLATED:{env_class}")
    elif mode == "SYNTHETIC_IN_MEMORY":
        pass
    else:
        reasons.append(f"SQL_OPERATION_MODE_UNSUPPORTED:{mode}")

    db_redacted = database if database else "UNCONFIGURED"
    return SqlIsolationVerdict(
        allowed=len(reasons) == 0,
        environment_class=env_class,
        target_branch=branch,
        operation_mode=mode,
        database_redacted=db_redacted,
        login_policy_ok=login_policy_ok,
        production_touched=False,
        reasons=tuple(dict.fromkeys(reasons)),
    )


def assert_sql_dev_prod_isolated(**kwargs: Any) -> SqlIsolationVerdict:
    """Assert SQL DEV/PROD isolation or raise SqlIsolationError fail-closed."""
    verdict = evaluate_sql_dev_prod_isolation(**kwargs)
    if not verdict.allowed:
        raise SqlIsolationError(verdict.reasons[0] if verdict.reasons else "SQL_ISOLATION_DENIED")
    return verdict


def _truthy_flag(value: Any) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def describe_sql_lab_isolation_posture() -> dict[str, Any]:
    """Evalúa en solo lectura la postura de aislamiento SQL Preview/LAB vs Producción (MB-P0-04)."""
    env_label = str(
        os.getenv("EDARSA_ENV")
        or os.getenv("ENVIRONMENT")
        or os.getenv("APP_ENV")
        or "DEVELOPMENT"
    ).strip().upper()
    target_host = str(os.getenv("EDARSAHUB_SQL_HOST", "")).strip()
    target_db = str(os.getenv("EDARSAHUB_SQL_DATABASE", "")).strip()
    target_user = str(os.getenv("EDARSAHUB_SQL_USER", "")).strip()
    prod_host = str(os.getenv("EDARSAHUB_PRODUCTION_SQL_HOST", "")).strip().lower()
    prod_db = str(os.getenv("EDARSAHUB_PRODUCTION_SQL_DATABASE", "")).strip().lower()

    has_prod_ref = bool(prod_host or prod_db)
    shared_with_prod = (
        (has_prod_ref and target_host.lower() == prod_host and target_db.lower() == prod_db)
        or (not has_prod_ref and target_db.lower() == "edarsahub")
    )
    verified_isolated_target = bool(
        has_prod_ref
        and not shared_with_prod
        and target_db.lower() not in {"", "edarsahub"}
    )
    allow_flag = _truthy_flag(os.getenv("EDARSAHUB_ALLOW_RUNTIME_DDL"))
    verdict = evaluate_sql_dev_prod_isolation(
        operation_mode="MIGRATION",
        production_allowed=False,
        has_scoped_sql_authorization=allow_flag,
        has_verified_isolated_target=verified_isolated_target,
        sql_host=target_host,
        sql_database=target_db,
        sql_login=target_user,
        runtime_env=env_label,
    )
    return {
        "schema": "edarsahub.sql-runtime-safety-posture.v1",
        "environment": env_label,
        "runtime_ddl_flag": allow_flag,
        "runtime_ddl_allowed": bool(verdict.allowed and verified_isolated_target and not shared_with_prod),
        "shared_database_risk": bool(shared_with_prod),
        "verified_isolated_lab_target": verified_isolated_target,
        "database_name": target_db or None,
        "isolation_decision": verdict.to_dict(),
    }


def is_runtime_ddl_allowed() -> bool:
    """Fail-closed: prohíbe DDL en runtime salvo opt-in explícito sobre LAB aislado."""
    if not _truthy_flag(os.getenv("EDARSAHUB_ALLOW_RUNTIME_DDL")):
        return False
    return bool(describe_sql_lab_isolation_posture().get("runtime_ddl_allowed", False))
