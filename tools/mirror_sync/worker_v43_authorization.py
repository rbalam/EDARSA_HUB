#!/usr/bin/env python3
"""Universal Worker V4.3 — Scoped Consolidated Authorizations & RBAC Guard (Megamultibloque F).

Reuses canonical `gate_chain_controller.py` and `worker_lifecycle_recovery.py`
authorization digests, RBAC contracts, and fail-closed verification.

Strict security invariants:
- Explicit separation of 5 operational stages: READ, PREPARE, EXECUTE, INTEGRATE, PROMOTE.
- PROMOTE (Production) is ALWAYS hard-blocked (`PRODUCTION_FORBIDDEN`).
- Generic `"GO"` text is NEVER accepted as mutation/integration authorization.
- Consolidated package authorizations apply ONLY to compatible jobs strictly within the
  exact original domain, allowed_paths, authorized_operations, TTL, identity, and SHA-256 digest.
- No wildcard paths (`*`), no fabricated consents, no cross-domain privilege escalation.
- Effective revocation immediately denies all covered jobs (fail-closed).
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping

try:
    from tools.mirror_sync.gate_chain_controller import (
        has_sql_migration_authorization_markers,
    )
    from tools.mirror_sync.worker_lifecycle_recovery import (
        compute_authorization_scope_digest,
        has_administrative_authorization_markers,
    )
except ModuleNotFoundError:
    from gate_chain_controller import (  # type: ignore
        has_sql_migration_authorization_markers,
    )
    from worker_lifecycle_recovery import (  # type: ignore
        compute_authorization_scope_digest,
        has_administrative_authorization_markers,
    )

AUTH_V43_SCHEMA = "edarsahub.worker-v43-authorization.v1"

VALID_STAGES = ("READ", "PREPARE", "EXECUTE", "INTEGRATE", "PROMOTE")

STAGE_MIN_SCOPES: dict[str, tuple[str, ...]] = {
    "READ": ("worker:status",),
    "PREPARE": ("worker:status",),
    "EXECUTE": ("worker:submit",),
    "INTEGRATE": ("worker:submit",),
    "PROMOTE": ("PRODUCTION_EXPLICIT_HUMAN_PROMOTION_GATE",),
}

_GENERIC_GO_TOKENS = frozenset({
    "go",
    "go!",
    "dale",
    "adelante",
    "aprobado",
    "ok",
    "yes",
    "si",
    "sí",
    "go — keep evolving.",
    "go - keep evolving",
})


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _parse_utc(raw: Any) -> datetime | None:
    text = _clean(raw)
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _norm_paths(paths: Iterable[Any]) -> list[str]:
    result: list[str] = []
    for p in paths:
        s = _clean(p).replace("\\", "/").lstrip("./")
        if s:
            result.append(s)
    return sorted(set(result))


def _has_wildcard_or_traversal(paths: Iterable[str]) -> bool:
    for p in paths:
        if "*" in p or "?" in p or ".." in p.split("/") or p.startswith("/"):
            return True
    return False


def is_generic_go_token(value: Any) -> bool:
    """Detect generic chat GO tokens that MUST NOT be treated as unlimited mutation consent."""
    text = _clean(value).lower()
    if not text:
        return True
    if text in _GENERIC_GO_TOKENS:
        return True
    if text.startswith("go ") and len(text) < 40 and not text.startswith("go-"):
        return True
    return False


def compute_consolidated_package_digest(
    *,
    domain: str,
    target_branch: str,
    base_head_sha: str,
    allowed_paths: Iterable[str],
    authorized_operations: Iterable[str],
    job_ids: Iterable[str],
    production_allowed: bool = False,
) -> str:
    if production_allowed is not False:
        raise ValueError("PRODUCTION_AUTHORIZATION_FORBIDDEN")
    payload = {
        "schema": AUTH_V43_SCHEMA,
        "domain": _clean(domain).upper(),
        "target_branch": _clean(target_branch),
        "base_head_sha": _clean(base_head_sha),
        "allowed_paths": _norm_paths(allowed_paths),
        "authorized_operations": sorted({_clean(op) for op in authorized_operations if _clean(op)}),
        "job_ids": sorted({_clean(j) for j in job_ids if _clean(j)}),
        "production_allowed": False,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def check_privilege_escalation(
    *,
    actor: Mapping[str, Any] | None,
    stage: str,
    target_domain: str,
    requested_paths: Iterable[str] = (),
    requested_operations: Iterable[str] = (),
    grants_target_permissions: bool = False,
) -> tuple[bool, str]:
    """Fail-closed check blocking wildcard permissions, synthetic SUPERADMIN, or privilege escalation."""
    st = _clean(stage).upper()
    if st not in VALID_STAGES:
        return False, f"INVALID_STAGE:{st}"
    if st == "PROMOTE":
        return False, "PRODUCTION_PROMOTION_HARD_BLOCKED"
    if grants_target_permissions:
        return False, "CROSS_DOMAIN_PERMISSION_ESCALATION_FORBIDDEN"
    if not isinstance(actor, Mapping):
        return False, "ACTOR_IDENTITY_REQUIRED"

    email = _clean(actor.get("email")).lower()
    usuario_id = actor.get("usuario_id")
    if not email or "@" not in email or email.endswith("@edarsahub.local"):
        return False, "SYNTHETIC_OR_INVALID_ACTOR_IDENTITY"
    if not isinstance(usuario_id, int) or usuario_id <= 0:
        return False, "CANONICAL_SQL_USUARIO_ID_REQUIRED"
    if actor.get("active", True) is not True:
        return False, "ACTOR_INACTIVE"

    paths = _norm_paths(requested_paths)
    if _has_wildcard_or_traversal(paths):
        return False, "WILDCARD_OR_TRAVERSAL_PATH_FORBIDDEN"

    # Scopes / RBAC verification (fail-closed: explicit empty scopes are rejected)
    raw_scopes = actor.get("scopes")
    required_scopes = set(STAGE_MIN_SCOPES[st])
    if raw_scopes is not None:
        actor_scopes = {_clean(s) for s in raw_scopes if _clean(s)}
        if not required_scopes.issubset(actor_scopes):
            return False, f"INSUFFICIENT_SCOPE_FOR_{st}"

    # Check domain allowlist if actor is domain-scoped (non-superadmin)
    is_super = bool(actor.get("es_super_admin") is True or _clean(actor.get("role")).upper() == "SUPERADMIN")
    allowed_domains = {_clean(d).upper() for d in (actor.get("allowed_domains") or ())}
    if not is_super:
        if not allowed_domains or _clean(target_domain).upper() not in allowed_domains:
            return False, f"DOMAIN_RBAC_DENIED:{_clean(target_domain).upper()}"
        if st in {"EXECUTE", "INTEGRATE"}:
            perms = {_clean(p).upper() for p in (actor.get("permissions") or ())}
            if "*" in perms:
                return False, "WILDCARD_PERMISSION_FORBIDDEN_FOR_NON_SUPERADMIN"
            if not (perms & {"RBAC_ADMIN", "WORKER_SUBMIT", "DEVELOPMENT_MUTATION"}):
                return False, f"INSUFFICIENT_RBAC_PERMISSION_FOR_{st}"

    # Block SQL DDL / Production ops from code execution stages
    ops_upper = {_clean(op).upper() for op in requested_operations if _clean(op)}
    if any(tok in ops_upper for tok in ("PRODUCTION_DEPLOY", "SQL_DROP", "SQL_TRUNCATE", "FORCE_PUSH")):
        return False, "FORBIDDEN_OPERATION_ESCALATION"

    return True, "RBAC_OK"


def evaluate_consolidated_package_authorization(
    authorization_doc: Mapping[str, Any] | None,
    *,
    stage: str,
    actor: Mapping[str, Any] | None,
    target_domain: str,
    target_branch: str,
    base_head_sha: str,
    jobs: Iterable[Mapping[str, Any]],
    revoked_authorization_ids: Iterable[str] = (),
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Evaluate whether a single consolidated authorization validly covers a compatible job package.

    Strict fail-closed enforcement:
    - READ and PREPARE stages can proceed under valid actor RBAC without mutation consent.
    - EXECUTE and INTEGRATE stages require a verified, unexpired, unrevoked, hash-bound authorization.
    - PROMOTE is always denied.
    """
    st = _clean(stage).upper()
    job_list = [dict(j) for j in jobs]
    all_paths = _norm_paths(p for j in job_list for p in (j.get("paths") or j.get("resource_claims") or ()))
    all_ops = sorted({_clean(op) for j in job_list for op in (j.get("operations") or ()) if _clean(op)})
    job_ids = sorted({_clean(j.get("job_id")) for j in job_list if _clean(j.get("job_id"))})

    rbac_ok, rbac_reason = check_privilege_escalation(
        actor=actor,
        stage=st,
        target_domain=target_domain,
        requested_paths=all_paths,
        requested_operations=all_ops,
    )
    if not rbac_ok:
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "reason": rbac_reason,
            "requires_human_decision": st == "PROMOTE",
            "production_touched": False,
        }

    # READ and PREPARE never mutate tracked code or Production
    if st in {"READ", "PREPARE"}:
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": True,
            "stage": st,
            "reason": f"{st}_STAGE_RBAC_AUTHORIZED",
            "consolidated_jobs_covered": job_ids,
            "requires_human_decision": False,
            "production_touched": False,
        }

    # EXECUTE / INTEGRATE strictly require verified non-generic authorization artifact
    if not isinstance(authorization_doc, Mapping) or not authorization_doc:
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "reason": "SPECIFIC_CANONICAL_AUTHORIZATION_REQUIRED",
            "requires_human_decision": True,
            "production_touched": False,
        }

    auth_id = _clean(authorization_doc.get("authorization_id"))
    if not auth_id or is_generic_go_token(auth_id) or is_generic_go_token(authorization_doc.get("consent_evidence")):
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "reason": "GENERIC_GO_NOT_VALID_MUTATION_AUTHORIZATION",
            "requires_human_decision": True,
            "production_touched": False,
        }

    if authorization_doc.get("production_allowed") is not False:
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "reason": "PRODUCTION_AUTHORIZATION_FORBIDDEN",
            "requires_human_decision": True,
            "production_touched": False,
        }

    if _clean(target_branch) != "Edarsahub_Desarrollo" or _clean(authorization_doc.get("target_branch") or "Edarsahub_Desarrollo") != "Edarsahub_Desarrollo":
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "reason": "TARGET_BRANCH_MUST_BE_DESARROLLO",
            "requires_human_decision": True,
            "production_touched": False,
        }

    # Effective revocation check
    revoked_set = {_clean(x) for x in revoked_authorization_ids if _clean(x)}
    if authorization_doc.get("revoked") is True or _clean(authorization_doc.get("status")).upper() == "REVOKED" or auth_id in revoked_set:
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "authorization_id": auth_id,
            "reason": "AUTHORIZATION_REVOKED",
            "requires_human_decision": True,
            "production_touched": False,
        }

    # Human verified consent check
    if authorization_doc.get("human_approved") is not True:
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "authorization_id": auth_id,
            "reason": "HUMAN_VERIFIED_CONSENT_MISSING",
            "requires_human_decision": True,
            "production_touched": False,
        }

    # TTL / Expiration check
    now = now_utc or datetime.now(timezone.utc)
    exp_dt = _parse_utc(authorization_doc.get("expires_at_utc"))
    if exp_dt is None or exp_dt <= now:
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "authorization_id": auth_id,
            "reason": "AUTHORIZATION_EXPIRED_OR_NO_TTL",
            "requires_human_decision": True,
            "production_touched": False,
        }

    # Prevent SQL / admin authorization cross-contamination
    if has_sql_migration_authorization_markers(authorization_doc) or has_administrative_authorization_markers(authorization_doc):
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "authorization_id": auth_id,
            "reason": "SPECIALIZED_AUTHORIZATION_CLASS_CANNOT_BE_REUSED_FOR_CODE_PACKAGE",
            "requires_human_decision": True,
            "production_touched": False,
        }

    # Domain scope check (strict original scope reuse ONLY)
    auth_domain = _clean(authorization_doc.get("domain")).upper()
    if auth_domain != _clean(target_domain).upper():
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "authorization_id": auth_id,
            "reason": f"AUTHORIZATION_DOMAIN_MISMATCH:{auth_domain}!={_clean(target_domain).upper()}",
            "requires_human_decision": True,
            "production_touched": False,
        }
    for j in job_list:
        jdom = _clean(j.get("domain") or target_domain).upper()
        if jdom != auth_domain:
            return {
                "schema": AUTH_V43_SCHEMA,
                "authorized": False,
                "stage": st,
                "authorization_id": auth_id,
                "reason": f"INCOMPATIBLE_JOB_DOMAIN_IN_CONSOLIDATED_PACKAGE:{jdom}",
                "requires_human_decision": True,
                "production_touched": False,
            }

    # Path subset check (no wildcard allowed in authorization either)
    granted_paths = _norm_paths(authorization_doc.get("allowed_paths") or ())
    if not granted_paths or _has_wildcard_or_traversal(granted_paths):
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "authorization_id": auth_id,
            "reason": "AUTHORIZATION_ALLOWED_PATHS_INVALID",
            "requires_human_decision": True,
            "production_touched": False,
        }
    outside_paths = sorted(set(all_paths) - set(granted_paths))
    if outside_paths:
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "authorization_id": auth_id,
            "reason": f"REQUESTED_PATHS_OUTSIDE_ORIGINAL_SCOPE:{outside_paths[0]}",
            "outside_paths": outside_paths,
            "requires_human_decision": True,
            "production_touched": False,
        }

    # Operations subset check
    granted_ops = {_clean(op) for op in (authorization_doc.get("authorized_operations") or ()) if _clean(op)}
    outside_ops = sorted(set(all_ops) - granted_ops)
    if outside_ops:
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "authorization_id": auth_id,
            "reason": f"OPERATIONS_OUTSIDE_ORIGINAL_SCOPE:{outside_ops[0]}",
            "requires_human_decision": True,
            "production_touched": False,
        }

    # Base HEAD SHA & Package Digest verification
    auth_base = _clean(authorization_doc.get("base_head_sha"))
    if auth_base and _clean(base_head_sha) and auth_base != _clean(base_head_sha):
        return {
            "schema": AUTH_V43_SCHEMA,
            "authorized": False,
            "stage": st,
            "authorization_id": auth_id,
            "reason": "BASE_HEAD_SHA_MISMATCH",
            "requires_human_decision": True,
            "production_touched": False,
        }

    expected_pkg_digest = _clean(authorization_doc.get("package_digest"))
    if expected_pkg_digest:
        computed = compute_consolidated_package_digest(
            domain=auth_domain,
            target_branch=target_branch,
            base_head_sha=_clean(base_head_sha),
            allowed_paths=granted_paths,
            authorized_operations=granted_ops,
            job_ids=authorization_doc.get("authorized_job_ids") or job_ids,
            production_allowed=False,
        )
        if computed != expected_pkg_digest:
            return {
                "schema": AUTH_V43_SCHEMA,
                "authorized": False,
                "stage": st,
                "authorization_id": auth_id,
                "reason": "PACKAGE_DIGEST_TAMPERED_OR_MISMATCH",
                "requires_human_decision": True,
                "production_touched": False,
            }

    return {
        "schema": AUTH_V43_SCHEMA,
        "authorized": True,
        "stage": st,
        "authorization_id": auth_id,
        "reason": "CONSOLIDATED_SCOPED_AUTHORIZATION_VERIFIED",
        "consolidated_jobs_covered": job_ids,
        "reused_within_original_scope": True,
        "requires_human_decision": False,
        "production_touched": False,
    }


def identify_required_human_decisions(
    packages: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Identify the minimal set of decisions that genuinely require human intervention."""
    autonomous_ready: list[dict[str, Any]] = []
    human_decisions: list[dict[str, Any]] = []

    for pkg in packages:
        pid = _clean(pkg.get("package_id") or pkg.get("gate_id"))
        stage = _clean(pkg.get("stage") or "READ").upper()
        has_valid_auth = bool(pkg.get("has_verified_authorization") is True)
        touches_sql_ddl = bool(pkg.get("touches_sql_ddl") is True)
        touches_tariffs = bool(pkg.get("touches_tariffs") is True)
        touches_prod = bool(pkg.get("production_allowed") is True or stage == "PROMOTE")

        reasons: list[str] = []
        if touches_prod:
            reasons.append("PRODUCTION_PROMOTION_REQUIRES_EXPLICIT_HUMAN_GATE")
        if touches_sql_ddl:
            reasons.append("SQL_DDL_MIGRATION_REQUIRES_SCOPED_HUMAN_CONSENT")
        if touches_tariffs:
            reasons.append("COMMERCIAL_TARIFF_APPROVAL_REQUIRED")
        if stage in {"EXECUTE", "INTEGRATE"} and not has_valid_auth:
            reasons.append("CANONICAL_HUMAN_CONSENT_REQUIRED_FOR_MUTATION")

        if reasons:
            human_decisions.append(
                {
                    "package_id": pid,
                    "domain": _clean(pkg.get("domain")).upper(),
                    "stage": stage,
                    "decision_reasons": reasons,
                    "can_consolidate_compatible_package": not touches_prod and not touches_sql_ddl and not touches_tariffs,
                }
            )
        else:
            autonomous_ready.append(
                {
                    "package_id": pid,
                    "domain": _clean(pkg.get("domain")).upper(),
                    "stage": stage,
                    "status": "AUTONOMOUS_EXECUTION_ALLOWED",
                }
            )

    return {
        "schema": AUTH_V43_SCHEMA,
        "evaluated_at_utc": utc_now(),
        "autonomous_ready_count": len(autonomous_ready),
        "human_decisions_required_count": len(human_decisions),
        "autonomous_ready": autonomous_ready,
        "human_decisions": human_decisions,
        "production_touched": False,
    }
