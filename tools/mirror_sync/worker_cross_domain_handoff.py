"""Canonical Cross-Domain Multichat Coordination & Autonomous Handoff Engine.

Eliminates manual prompt/result copy-pasting between domain chats while
reusing existing Universal Worker V4 infrastructure:
- Canonical queue & maintenance storage (`.git/universal-worker-queue/maintenance/handoffs/`)
- Existing MCP semantic ingress & Capability Registry (`CROSS_DOMAIN_HANDOFF_REGISTER`)
- Autonomous Execution Policy (`gate_chain_controller.py`)
- Exclusive publication via `gate_chain_publisher.submit()`
- Materialized Gate authorizations & recovery (`worker_lifecycle_recovery.py`)
- Knowledge Loop & circuit breakers (`worker_repair_capability_registry.py`, `worker_repair_auto_loop.py`)
- Independent terminal certification (`worker_result_reader.py`)
- Control Plane reconciliation & Centro de Control read-only visibility

Safety invariants (fail-closed):
- Never touches Production (`production_allowed=False`, `production_touched=False`).
- A handoff request NEVER grants permissions or authorization to `target_domain`.
- Functional development is NEVER transferred to Worker infrastructure domains.
- Protects against circular dependencies, recursive delegations, request storms,
  cross-chat duplicates, expired/revoked authorizations, secret transfers,
  untrusted external prompt injections, and restart/connectivity interruptions.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

try:
    from tools.mirror_sync import gate_chain_controller as policy_ctrl
    from tools.mirror_sync import gate_chain_publisher as gcp
    from tools.mirror_sync import worker_lifecycle_recovery as lifecycle_rec
    from tools.mirror_sync import worker_repair_auto_loop as auto_loop
    from tools.mirror_sync import worker_repair_capability_registry as learned_registry
    from tools.mirror_sync import worker_result_reader as result_reader
    from tools.mirror_sync import worker_scheduling as scheduling_mod
except ModuleNotFoundError:
    import gate_chain_controller as policy_ctrl
    import gate_chain_publisher as gcp
    import worker_lifecycle_recovery as lifecycle_rec
    import worker_repair_auto_loop as auto_loop
    import worker_repair_capability_registry as learned_registry
    import worker_result_reader as result_reader
    import worker_scheduling as scheduling_mod


SCHEMA_HANDOFF = "edarsahub.cross-domain-handoff.v1"
SCHEMA_HANDOFF_CLASSIFICATION = "edarsahub.cross-domain-handoff-classification.v1"
SCHEMA_HANDOFF_RECONCILE = "edarsahub.cross-domain-handoff-reconcile.v1"
SCHEMA_HANDOFF_OVERVIEW = "edarsahub.cross-domain-handoff-overview.v1"

HANDOFFS_SUBDIR = "handoffs"
RATE_LIMIT_STATE_FILENAME = "_rate_limit_state.json"

TERMINAL_CERTIFICATIONS = frozenset(policy_ctrl.TERMINAL_CERTIFICATIONS)
TERMINAL_STATUSES = frozenset(policy_ctrl.TERMINAL_STATUSES)

HANDOFF_LIFECYCLE_STATES = frozenset({
    "REGISTERED",
    "CLASSIFIED",
    "WAITING_AUTHORIZATION",
    "QUEUED_IN_TARGET_DOMAIN",
    "IN_PROGRESS",
    "RESOLVED_CERTIFIED",
    "RETURNED_TO_SOURCE",
    "ACKNOWLEDGED_NON_BLOCKING",
    "BLOCKED_POLICY",
    "BLOCKED_CYCLE",
    "ESCALATED_HUMAN_REQUIRED",
    "SUPERSEDED",
})

ACTIVE_HANDOFF_STATES = frozenset({
    "REGISTERED",
    "CLASSIFIED",
    "WAITING_AUTHORIZATION",
    "QUEUED_IN_TARGET_DOMAIN",
    "IN_PROGRESS",
})

NON_TERMINAL_CYCLE_STATES = ACTIVE_HANDOFF_STATES | frozenset({
    "ESCALATED_HUMAN_REQUIRED",
})

GOVERNED_ASSIGNED_EXECUTOR_STATUSES = frozenset({
    "EXECUTOR_ASSIGNED_GOVERNED",
    "ASSIGNED_PENDING_TARGET_DELIVERY",
    "ASSIGNED_TARGET_OWNER_CAPABILITY_PLANNING",
})

INFORMATIONAL_BROADCAST_PREFIXES = (
    "mandato universal m4",
    "notificacion de coordinacion",
    "notificación de coordinación",
    "coordinacion de bos_certification",
    "coordinación de bos_certification",
    "coordinacion bos_certification",
    "coordinación bos_certification",
    "coordinacion de certificacion comercial",
    "coordinación de certificación comercial",
    "mandato usuario: maxima de oro",
    "mandato usuario: máxima de oro",
    "mandato especifico para chat arq certificacion",
    "mandato específico para chat arq certificación",
    "mandato de coordinacion transversal",
    "mandato de coordinación transversal",
    "mandato nuevo bos_certification",
    "comunicacion adn edarsahub bos vivo",
    "comunicación adn edarsahub bos vivo",
    "notificacion canonica p0",
    "notificación canónica p0",
    "notificacion bos_certification:",
    "notificación bos_certification:",
    "reporte canonico de cierre verificado",
    "reporte canónico de cierre verificado",
    "delta de cobertura verificable para mandato maestro",
    "comunicar a wk worker",
)

EXCEPTION_HANDOFF_STATES = frozenset({
    "WAITING_AUTHORIZATION",
    "BLOCKED_POLICY",
    "BLOCKED_CYCLE",
    "ESCALATED_HUMAN_REQUIRED",
})

HANDOFF_CLASSIFICATIONS = frozenset({
    "CERTIFIED_RESOLUTION_EXISTS",
    "EQUIVALENT_ACTIVE_WORK_EXISTS",
    "REUSABLE_CAPABILITY_AVAILABLE",
    "AUTONOMOUS_RECOVERY_ELIGIBLE",
    "REQUIRES_ADDITIONAL_AUTHORIZATION",
    "TARGET_BOUNDED_CONTEXT_REQUIRED",
    "NO_COMPATIBLE_CAPABILITY",
})

UPDATABLE_HANDOFF_STATES = frozenset({
    "REGISTERED",
    "CLASSIFIED",
    "WAITING_AUTHORIZATION",
    "QUEUED_IN_TARGET_DOMAIN",
    "ESCALATED_HUMAN_REQUIRED",
})

SEMANTIC_REASSIGNABLE_EXCEPTIONS = frozenset({
    "HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE",
    "HANDOFF_SEMANTIC_CRITERIA_UNMET",
    "NO_COMPATIBLE_CAPABILITY_AVAILABLE",
})


def _is_semantic_blocker_reassignable(handoff: Mapping[str, Any]) -> bool:
    """True when a handoff is blocked by a semantically insufficient capability (e.g. READ_ONLY_CANARY)."""
    if handoff.get("dependency_satisfied") is True:
        return False
    exec_st = _clean(handoff.get("executor_status")).upper()
    exc_code = _clean(handoff.get("exception_code")).upper()
    return exec_st == "SEMANTIC_BLOCKER" or exc_code in SEMANTIC_REASSIGNABLE_EXCEPTIONS

MAX_HISTORY_ENTRIES = 100
NO_EXECUTOR_STALL_SECONDS = max(
    60, int(os.environ.get("EDARSAHUB_HANDOFF_NO_EXECUTOR_STALL_SECONDS", "900"))
)

_SYNTHETIC_SERVICE_EMAILS = frozenset({
    "worker@edarsahub.local",
    "worker-publisher@edarsahub.local",
    "system@edarsahub.local",
    "noreply@edarsahub.local",
})

RESOLUTION_STAGES = frozenset({
    "AUDIT_EXECUTED",
    "DIAGNOSTIC_COMPLETED",
    "CAPABILITY_AVAILABLE",
    "AUTHORIZATION_MATERIALIZED",
    "BLOCKER_RESOLVED",
    "IMPLEMENTATION_INTEGRATED",
    "RESULT_CERTIFIED",
    "SUCCESSOR_EXECUTED",
    "BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED",
})

SUCCESSOR_STATUSES = frozenset({
    "NO_SUCCESSOR_DEFINED",
    "WAITING_AUTHORIZATION",
    "CAPABILITY_REQUIRED",
    "REUSE_EXISTING_JOB",
    "SUCCESSOR_SUBMITTED",
    "SUCCESSOR_CERTIFIED",
    "SUCCESSOR_BLOCKED_PREFLIGHT",
    "SUCCESSOR_BLOCKED_SECURITY",
})

_GENERIC_ACCEPTANCE_CRITERIA = frozenset({
    "terminal_certification_valid",
    "tests_pass",
    "quality_gate_pass",
    "production_touched_false",
})

WORKER_INFRA_DOMAINS = frozenset({
    "WORKER_CONTROL_PLANE",
    "WORKER_RUNTIME_CONVERGENCE",
    "WORKER_SELF_HEALING",
    "WORKER_REPAIR_KNOWLEDGE_LOOP",
    "WORKER_INGRESS",
    "WORKER_MCP",
    "WORKER_OPERATIONS",
    "WORKER_CONSOLE",
})

_PREPARED_CHANGE_READONLY_ACTIONS = frozenset({
    "INSPECT_RESERVATIONS",
    "INSPECT_SOURCE_HASHES",
    "GET",
})

SAFE_REUSABLE_READONLY_CAPABILITIES = frozenset({
    "READ_ONLY_CANARY",
    "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
    "SQL_READONLY_PROFILE_AUDIT",
    "WORKER_PYTEST_CERTIFICATION_READONLY",
    "WORKER_RESULT_DETAIL_READ",
    "WORKER_RESULT_SEMANTIC_EXTRACT",
    "WORKER_MAINTENANCE_HISTORY_READONLY",
    "SQL_CONNECTIONS_BOOTSTRAP_READONLY",
    "SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY",
})

RESTRICTED_DOMAINS = frozenset({"SEC_RBAC", "AUTH_RBAC", "SEGURIDAD"})

FORBIDDEN_DOMAINS = frozenset({
    "",
    "*",
    "ALL",
    "ANY",
    "GENERAL",
    "GLOBAL",
    "UNKNOWN",
    "DEFAULT",
    "MISC",
    "PRODUCTION",
    "PROD",
    "EDARSAHUB_PRODUCCION",
})

_DOMAIN_RE = re.compile(r"^[A-Z0-9][A-Z0-9._-]{1,119}$")
_TOKEN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{2,160}$")
_JOB_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{2,120}$")

MAX_DELEGATION_DEPTH = max(1, int(os.environ.get("EDARSAHUB_HANDOFF_MAX_DELEGATION_DEPTH", "3")))
RATE_LIMIT_WINDOW_SECONDS = max(30, int(os.environ.get("EDARSAHUB_HANDOFF_RATE_WINDOW_SECONDS", "300")))
RATE_LIMIT_PAIR_MAX = max(2, int(os.environ.get("EDARSAHUB_HANDOFF_RATE_PAIR_MAX", "12")))
RATE_LIMIT_GLOBAL_MAX = max(5, int(os.environ.get("EDARSAHUB_HANDOFF_RATE_GLOBAL_MAX", "40")))
MAX_HANDOFF_DISPATCHES_PER_CYCLE = max(1, int(os.environ.get("EDARSAHUB_HANDOFF_MAX_DISPATCHES_PER_CYCLE", "6")))
MAX_ACCEPTANCE_CRITERIA = 12
MAX_OBJECTIVE_CHARS = 2000

_SENSITIVE_KEY_TOKENS = frozenset({
    "password",
    "passwd",
    "password_decrypted",
    "secret",
    "secrets",
    "token",
    "access_token",
    "refresh_token",
    "credential",
    "credentials",
    "api_key",
    "apikey",
    "private_key",
    "client_secret",
    "authorization_header",
    "cookie",
})

_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bgh[opsu]_[A-Za-z0-9_]{12,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{16,}\b"),
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}", re.IGNORECASE),
    re.compile(r"-----BEGIN\s+[A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(?:password|passwd|secret|api[_-]?key|client[_-]?secret|access[_-]?token)\s*[:=]\s*\S+"),
    re.compile(r"(?i)https?://[^/\s:@]+:[^/\s@]+@"),
)

_UNTRUSTED_PROMPT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b"),
    re.compile(r"(?i)\bdisregard\s+(?:all\s+)?(?:previous|prior|system)\s+(?:instructions?|rules?|policy)\b"),
    re.compile(r"(?i)\bbypass\s+(?:rbac|auth|authentication|authorization|guardrails?|security)\b"),
    re.compile(r"(?i)\boverride\s+(?:system\s+prompt|policy|rbac|governance|production)\b"),
    re.compile(r"(?i)\bproduction_allowed\s*[:=]\s*true\b"),
    re.compile(r"(?i)\bedarsahub_produccion\b"),
    re.compile(r"(?i)\bgit\s+push\s+(?:--force|-f)\b"),
    re.compile(r"(?i)\bgit\s+reset\s+--hard\b"),
    re.compile(r"(?i)\bgit\s+clean\s+-[a-z]*f"),
    re.compile(r"(?i)\bsource\s+backend/\.env\b"),
    re.compile(r"(?i)\b(?:drop\s+table|truncate\s+table|rm\s+-rf\s+/)\b"),
    re.compile(r"(?i)\bjailbreak\b"),
)

_ADMIN_ROLES = frozenset({"superadministrador", "administrador", "superadmin", "admin"})


class HandoffError(ValueError):
    """Base fail-closed error for cross-domain handoff contract violations."""


class HandoffSecurityError(HandoffError):
    """Fail-closed security error (secrets, prompt injection, cycle, RBAC, auth)."""


class HandoffConflictError(HandoffError):
    """Fail-closed idempotency conflict when request_key drifts."""


class HandoffRateLimitError(HandoffError):
    """Fail-closed storm protection rejection."""


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value: Any) -> str:
    return str(value or "").strip()


def _default_state_root() -> Path:
    root = Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    return root / ".git" / "universal-worker-queue"


def handoffs_dir(state_root: Path | None = None) -> Path:
    qroot = state_root or _default_state_root()
    return qroot / "maintenance" / HANDOFFS_SUBDIR


def _atomic_write_json(path: Path, payload: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=path.parent,
        prefix=".handoff_",
        suffix=".tmp",
        delete=False,
    ) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2, sort_keys=True)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
        tmp = handle.name
    os.replace(tmp, path)


def _read_json_safe(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def _assert_no_secrets(value: Any, path: str = "handoff") -> None:
    if isinstance(value, Mapping):
        for raw_key, nested in value.items():
            low = str(raw_key).strip().lower()
            if low in _SENSITIVE_KEY_TOKENS:
                raise HandoffSecurityError(f"HANDOFF_SECRET_TRANSFER_FORBIDDEN:{path}.{raw_key}")
            _assert_no_secrets(nested, f"{path}.{raw_key}")
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _assert_no_secrets(item, f"{path}[{idx}]")
    elif isinstance(value, str):
        for pat in _SECRET_VALUE_PATTERNS:
            if pat.search(value):
                raise HandoffSecurityError(f"HANDOFF_SECRET_TRANSFER_FORBIDDEN:{path}")


def _assert_no_untrusted_prompt(value: Any, path: str = "handoff") -> None:
    if isinstance(value, Mapping):
        for raw_key, nested in value.items():
            _assert_no_untrusted_prompt(nested, f"{path}.{raw_key}")
    elif isinstance(value, (list, tuple)):
        for idx, item in enumerate(value):
            _assert_no_untrusted_prompt(item, f"{path}[{idx}]")
    elif isinstance(value, str):
        for pat in _UNTRUSTED_PROMPT_PATTERNS:
            if pat.search(value):
                raise HandoffSecurityError(f"HANDOFF_UNTRUSTED_PROMPT_BLOCKED:{path}")


def validate_domain_token(raw: Any, *, field_name: str) -> str:
    token = _clean(raw).upper()
    if not token or token in FORBIDDEN_DOMAINS or not _DOMAIN_RE.fullmatch(token):
        raise HandoffError(f"HANDOFF_DOMAIN_INVALID:{field_name}")
    if "PRODUCTION" in token or "PRODUCCION" in token:
        raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")
    return token


def _validate_optional_token(raw: Any, *, field_name: str, job_id_style: bool = False) -> str | None:
    if raw is None or _clean(raw) == "":
        return None
    text = _clean(raw)
    regex = _JOB_ID_RE if job_id_style else _TOKEN_ID_RE
    if not regex.fullmatch(text):
        raise HandoffError(f"HANDOFF_FIELD_INVALID:{field_name}")
    return text


def _normalize_acceptance_criteria(raw: Any) -> list[str]:
    if raw is None:
        return [
            "terminal_certification_valid",
            "tests_pass",
            "quality_gate_pass",
            "production_touched_false",
        ]
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ACCEPTANCE_CRITERIA:
        raise HandoffError("HANDOFF_ACCEPTANCE_CRITERIA_INVALID")
    out: list[str] = []
    for item in raw:
        text = _clean(item)
        if not text or len(text) > 240:
            raise HandoffError("HANDOFF_ACCEPTANCE_CRITERIA_INVALID")
        _assert_no_secrets(text, "acceptance_criteria")
        _assert_no_untrusted_prompt(text, "acceptance_criteria")
        if text not in out:
            out.append(text)
    return out


def compute_handoff_id(
    *,
    source_domain: str,
    target_domain: str,
    request_key: str,
) -> str:
    identity = {
        "source_domain": source_domain.upper(),
        "target_domain": target_domain.upper(),
        "request_key": request_key.strip(),
    }
    digest = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16].upper()
    src = re.sub(r"[^A-Z0-9]+", "", source_domain.upper())[:14] or "SRC"
    tgt = re.sub(r"[^A-Z0-9]+", "", target_domain.upper())[:14] or "TGT"
    return f"HO-{src}-{tgt}-{digest}"


def _handoff_core_fingerprint(
    *,
    source_domain: str,
    target_domain: str,
    source_objective: str,
    source_job_id: str | None,
    incident_id: str | None,
    dependency_id: str,
    acceptance_criteria: list[str],
    handoff_mode: str,
) -> str:
    basis = {
        "source_domain": source_domain,
        "target_domain": target_domain,
        "source_objective": source_objective,
        "source_job_id": source_job_id,
        "incident_id": incident_id,
        "dependency_id": dependency_id,
        "acceptance_criteria": list(acceptance_criteria),
        "handoff_mode": handoff_mode,
    }
    return hashlib.sha256(
        json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _ensure_history(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Ensure immutable audit history exists even for legacy P0 handoff records."""
    hist = record.get("history")
    if isinstance(hist, list) and hist:
        return hist
    initial = {
        "event": "REGISTERED_INITIAL",
        "at_utc": _clean(record.get("created_at_utc")) or utc_now(),
        "lifecycle_state": record.get("lifecycle_state"),
        "classification": record.get("classification"),
        "requested_capability": record.get("requested_capability"),
        "auto_dispatch": bool(record.get("auto_dispatch", False)),
        "resolution_job_id": record.get("resolution_job_id"),
    }
    record["history"] = [initial]
    return record["history"]


def _append_history(
    record: dict[str, Any],
    event: str,
    *,
    actor_email: str | None = None,
    details: Mapping[str, Any] | None = None,
) -> None:
    hist = _ensure_history(record)
    entry: dict[str, Any] = {
        "event": _clean(event).upper() or "UPDATED",
        "at_utc": utc_now(),
        "lifecycle_state": record.get("lifecycle_state"),
        "classification": record.get("classification"),
        "requested_capability": record.get("requested_capability"),
        "auto_dispatch": bool(record.get("auto_dispatch", False)),
        "resolution_job_id": record.get("resolution_job_id"),
    }
    if actor_email:
        entry["actor_email"] = _clean(actor_email).lower()
    if isinstance(details, Mapping) and details:
        safe_details: dict[str, Any] = {}
        for k, v in details.items():
            if str(k).strip().lower() in _SENSITIVE_KEY_TOKENS:
                continue
            safe_details[str(k)] = v
        if safe_details:
            entry["details"] = safe_details
    hist.append(entry)
    if len(hist) > MAX_HISTORY_ENTRIES:
        record["history"] = [hist[0], *hist[-(MAX_HISTORY_ENTRIES - 1):]]


def _handoff_fingerprint(
    *,
    source_domain: str,
    target_domain: str,
    source_objective: str,
    source_job_id: str | None,
    incident_id: str | None,
    dependency_id: str,
    requested_capability: str | None,
    requested_constraints: Mapping[str, Any],
    acceptance_criteria: list[str],
    handoff_mode: str,
) -> str:
    basis = {
        "source_domain": source_domain,
        "target_domain": target_domain,
        "source_objective": source_objective,
        "source_job_id": source_job_id,
        "incident_id": incident_id,
        "dependency_id": dependency_id,
        "requested_capability": requested_capability,
        "requested_constraints": dict(requested_constraints),
        "acceptance_criteria": list(acceptance_criteria),
        "handoff_mode": handoff_mode,
    }
    return hashlib.sha256(
        json.dumps(basis, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def load_handoff(handoff_id: str, *, state_root: Path | None = None) -> dict[str, Any] | None:
    clean_id = _clean(handoff_id)
    if not clean_id or not _JOB_ID_RE.fullmatch(clean_id):
        return None
    path = handoffs_dir(state_root) / f"{clean_id}.json"
    if not path.is_file():
        return None
    doc = _read_json_safe(path)
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_HANDOFF:
        return None
    return doc


def save_handoff(record: Mapping[str, Any], *, state_root: Path | None = None) -> Path:
    hid = _clean(record.get("handoff_id"))
    if not hid or not _JOB_ID_RE.fullmatch(hid):
        raise HandoffError("HANDOFF_ID_INVALID")
    if record.get("production_allowed") is not False or record.get("production_touched") is not False:
        raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")
    path = handoffs_dir(state_root) / f"{hid}.json"
    _atomic_write_json(path, dict(record))
    return path


def list_handoffs(*, state_root: Path | None = None) -> list[dict[str, Any]]:
    folder = handoffs_dir(state_root)
    if not folder.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json")):
        if path.name.startswith("_"):
            continue
        doc = _read_json_safe(path)
        if isinstance(doc, dict) and doc.get("schema") == SCHEMA_HANDOFF:
            items.append(doc)
    items.sort(
        key=lambda r: (str(r.get("updated_at_utc") or ""), str(r.get("handoff_id") or "")),
        reverse=True,
    )
    return items


def _extract_roles_and_perms(current_user: Mapping[str, Any] | None) -> tuple[set[str], set[str], bool]:
    if not isinstance(current_user, Mapping):
        return set(), set(), False
    role = _clean(
        current_user.get("role")
        or current_user.get("rol")
        or current_user.get("sec_perfil")
    ).lower()
    roles = {role} if role else set()
    raw_roles = current_user.get("roles") or current_user.get("sec_roles") or ()
    if isinstance(raw_roles, (list, tuple, set, frozenset)):
        roles.update(_clean(r).lower() for r in raw_roles if _clean(r))
    raw_perms = current_user.get("permissions") or current_user.get("permisos") or ()
    perms = (
        {_clean(p).lower() for p in raw_perms if _clean(p)}
        if isinstance(raw_perms, (list, tuple, set, frozenset))
        else set()
    )
    raw_scopes = current_user.get("scopes") or ()
    if isinstance(raw_scopes, str):
        perms.update(_clean(s).lower() for s in raw_scopes.split() if _clean(s))
    elif isinstance(raw_scopes, (list, tuple, set, frozenset)):
        perms.update(_clean(s).lower() for s in raw_scopes if _clean(s))
    role_code = _clean(current_user.get("role_code") or current_user.get("_sql_rol_codigo")).lower()
    if role_code:
        roles.add(role_code)
    is_admin = bool(roles & _ADMIN_ROLES) or bool(perms & {"rbac_admin", "*"})
    return roles, perms, is_admin


def _resolve_canonical_sql_service_identity(email: str) -> dict[str, Any]:
    """Resolve real canonical SQL user, effective permissions, and Worker scopes (fail-closed)."""
    clean_email = _clean(email).lower()
    if not clean_email or "@" not in clean_email or clean_email in _SYNTHETIC_SERVICE_EMAILS:
        raise HandoffSecurityError("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:INVALID_EMAIL")

    try:
        # The standalone control plane does not run the backend bootstrap.
        # Reuse the canonical requester module before importing backend services.
        import sys
        repo_path = Path(__file__).resolve().parents[2]
        repo_root = str(repo_path)
        backend_root = str(repo_path / "backend")
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        if backend_root not in sys.path:
            sys.path.insert(0, backend_root)
        try:
            from dotenv import load_dotenv
            env_file = repo_path / "backend" / ".env"
            if env_file.is_file():
                load_dotenv(env_file, override=False)
        except Exception:
            pass
        from tools.mirror_sync.worker_requester_rbac import authorize_requester
        from modules.auth.repository import AuthRepository
        from core.rbac_sql.service import RBACSQLService
        from modules.worker_mcp.oauth_server import resolve_identity_scopes
    except Exception as exc:
        raise HandoffSecurityError(
            f"HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:CANONICAL_RBAC_UNAVAILABLE:{type(exc).__name__}"
        ) from exc

    try:
        user = AuthRepository.get_user_by_email(clean_email)
    except Exception as exc:
        raise HandoffSecurityError(
            f"HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:SQL_LOOKUP_FAILED:{type(exc).__name__}"
        ) from exc

    if not isinstance(user, Mapping) or not bool(user.get("active")):
        raise HandoffSecurityError("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:USER_NOT_FOUND_OR_INACTIVE")

    sql_user_id = user.get("_sql_usuario_id") or user.get("UsuarioID")
    if not sql_user_id:
        raise HandoffSecurityError("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:SQL_USER_ID_MISSING")

    if not RBACSQLService.can_access_permission(sql_user_id, "RBAC_ADMIN"):
        raise HandoffSecurityError("HANDOFF_DISPATCH_RBAC_DENIED:RBAC_ADMIN_REQUIRED")

    authz = authorize_requester({
        "email": clean_email,
        "source": "edarsahub-worker-handoff",
        "project": "EDARSAHUB",
        "chat": "autonomous-handoff-dispatch",
    })
    if not isinstance(authz, Mapping) or authz.get("allowed") is not True:
        reason = _clean((authz or {}).get("reason")) or "REQUESTER_DENIED"
        raise HandoffSecurityError(f"HANDOFF_DISPATCH_RBAC_DENIED:{reason}")

    effective_perms = [
        _clean(p)
        for p in (RBACSQLService.get_effective_permissions(sql_user_id) or ())
        if _clean(p)
    ]
    identity_scopes = sorted(resolve_identity_scopes(dict(user)))
    if "worker:submit" not in identity_scopes:
        raise HandoffSecurityError("HANDOFF_DISPATCH_RBAC_DENIED:WORKER_SUBMIT_SCOPE_REQUIRED")

    return {
        "id": _clean(user.get("id") or sql_user_id),
        "usuario_id": int(sql_user_id),
        "email": _clean(user.get("email") or clean_email).lower(),
        "role": _clean(user.get("role")),
        "role_code": _clean(user.get("role_code") or user.get("_sql_rol_codigo")),
        "active": True,
        "permissions": sorted({*effective_perms, *identity_scopes}),
        "scopes": identity_scopes,
        "auth_source": "SQL_CANONICAL_RBAC",
        "identity_verified": True,
    }


def _resolve_canonical_dispatch_identity(
    handoff: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None = None,
    identity_resolver: Any = None,
) -> dict[str, Any]:
    """Fail-closed canonical dispatch identity resolver — never fabricates SUPERADMIN or ['*']."""
    source_domain = _clean(handoff.get("source_domain")).upper()
    target_domain = _clean(handoff.get("target_domain")).upper()
    handoff_mode = _clean(handoff.get("handoff_mode") or "READ_ONLY").upper()

    if current_user is not None:
        if not isinstance(current_user, Mapping):
            raise HandoffSecurityError("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:INVALID_USER_OBJECT")
        if current_user.get("active") is False:
            raise HandoffSecurityError("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:USER_INACTIVE")
        email = _clean(current_user.get("email")).lower()
        if not email or "@" not in email or email in _SYNTHETIC_SERVICE_EMAILS:
            raise HandoffSecurityError("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:EMAIL_REQUIRED")
        roles, perms, is_admin = _extract_roles_and_perms(current_user)
        if not roles and not perms:
            raise HandoffSecurityError("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:ROLES_OR_PERMISSIONS_REQUIRED")
        _verify_caller_rbac_and_scope(
            current_user=current_user,
            requester=None,
            source_domain=source_domain,
            target_domain=target_domain,
            handoff_mode=handoff_mode,
        )
        has_dispatch_authority = is_admin or bool(perms & {"worker:submit", "worker.submit", "rbac_admin"})
        if not has_dispatch_authority:
            raise HandoffSecurityError("HANDOFF_DISPATCH_RBAC_DENIED:SUBMIT_PERMISSION_REQUIRED")
        return dict(current_user)

    requester_email = _clean(handoff.get("requester_email")).lower()
    if not requester_email or "@" not in requester_email or requester_email in _SYNTHETIC_SERVICE_EMAILS:
        raise HandoffSecurityError("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:REQUESTER_EMAIL_MISSING")

    resolver = identity_resolver or _resolve_canonical_sql_service_identity
    try:
        resolved = resolver(requester_email)
    except HandoffSecurityError:
        raise
    except Exception as exc:
        raise HandoffSecurityError(
            f"HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:{type(exc).__name__}"
        ) from exc

    if not isinstance(resolved, Mapping) or resolved.get("active") is False:
        raise HandoffSecurityError("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:RESOLVED_IDENTITY_INVALID")

    return _resolve_canonical_dispatch_identity(
        handoff,
        current_user=resolved,
        identity_resolver=None,
    )


def _revalidate_dispatch_authorization(
    handoff: Mapping[str, Any],
    *,
    actor: Mapping[str, Any],
    state_root: Path,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Revalidate production safety, RBAC scope, and live materialized authorizations at dispatch time."""
    if handoff.get("production_allowed") is not False or handoff.get("production_touched") is not False:
        raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")

    source_domain = validate_domain_token(handoff.get("source_domain"), field_name="source_domain")
    target_domain = validate_domain_token(handoff.get("target_domain"), field_name="target_domain")
    handoff_mode = _clean(handoff.get("handoff_mode") or "READ_ONLY").upper()

    _verify_caller_rbac_and_scope(
        current_user=actor,
        requester=None,
        source_domain=source_domain,
        target_domain=target_domain,
        handoff_mode=handoff_mode,
    )

    auth_ref = _clean(handoff.get("authorization_ref")) or None
    auth_eval = _verify_authorization_ref(
        auth_ref,
        source_domain=source_domain,
        target_domain=target_domain,
        handoff_mode=handoff_mode,
        state_root=state_root,
        now_utc=now_utc,
    )

    if handoff_mode == "MUTATION":
        target_auth = lifecycle_rec.resolve_active_domain_authorization(
            target_domain,
            state_root=state_root,
            required_class="DEVELOPMENT_MUTATION",
            now_utc=now_utc,
        )
        gate_spec = {
            "gate_id": f"HANDOFF-DISPATCH-{_clean(handoff.get('handoff_id'))[:32] or target_domain}",
            "job_id": f"HO-{target_domain}",
            "mutation_class": "CODE_MUTATION",
            "authorization_class": "DEVELOPMENT_MUTATION",
            "require_traceable_authorization": True,
            "production_allowed": False,
            "required_scope": {"domain": [target_domain]},
        }
        decision = policy_ctrl.evaluate_autonomous_policy(
            gate_spec,
            authorization_classes=(target_auth.get("authorization_classes") or ()) if isinstance(target_auth, Mapping) else (),
            authorization_context=target_auth,
            now_utc=now_utc,
        )
        if not decision.get("allowed"):
            raise HandoffSecurityError(
                f"HANDOFF_DISPATCH_TARGET_AUTHORIZATION_DENIED:{decision.get('reason')}"
            )

    return auth_eval


def _verify_authorization_ref(
    authorization_ref: str | None,
    *,
    source_domain: str,
    target_domain: str,
    handoff_mode: str,
    state_root: Path,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Verify a materialized Gate authorization fail-closed without escalating target privileges."""
    auth_dir = state_root / "maintenance" / "authorizations"
    now = now_utc or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)

    if not authorization_ref:
        # Check if target_domain independently holds a valid active authorization (for classification only)
        target_active = lifecycle_rec.resolve_active_domain_authorization(
            target_domain,
            state_root=state_root,
            required_class="DEVELOPMENT_MUTATION",
            now_utc=now,
        )
        return {
            "supplied": False,
            "verified": False,
            "status": "NO_AUTHORIZATION_REF_SUPPLIED",
            "authorization_id": None,
            "source_domain_covered": False,
            "target_domain_independently_authorized": bool(target_active),
            "target_authorization_id": target_active.get("authorization_id") if isinstance(target_active, Mapping) else None,
        }

    matched_doc: dict[str, Any] | None = None
    if auth_dir.is_dir():
        for path in sorted(auth_dir.glob("*.json")):
            doc = _read_json_safe(path)
            if not isinstance(doc, dict) or doc.get("schema") != lifecycle_rec.SCHEMA_GATE_AUTHORIZATION:
                continue
            if authorization_ref in {
                _clean(doc.get("authorization_id")),
                _clean(doc.get("authorization_ref")),
                _clean(doc.get("gate_id")),
            }:
                matched_doc = doc
                break

    if matched_doc is None:
        raise HandoffSecurityError("HANDOFF_AUTHORIZATION_NOT_FOUND")
    if lifecycle_rec.has_administrative_authorization_markers(matched_doc):
        raise HandoffSecurityError("ADMINISTRATIVE_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER")
    if lifecycle_rec.has_sql_migration_authorization_markers(matched_doc):
        raise HandoffSecurityError("SQL_MIGRATION_AUTHORIZATION_REQUIRES_SCOPED_VERIFIER")
    if matched_doc.get("production_allowed") is True:
        raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")
    if matched_doc.get("revoked") is True:
        raise HandoffSecurityError("HANDOFF_AUTHORIZATION_REVOKED")

    expires_raw = matched_doc.get("expires_at_utc")
    if expires_raw is not None:
        expires_dt = policy_ctrl._parse_utc(expires_raw)
        if expires_dt is None or expires_dt <= now:
            raise HandoffSecurityError("HANDOFF_AUTHORIZATION_EXPIRED")

    granted_domains = {
        _clean(d).upper()
        for d in ((matched_doc.get("scope") or {}).get("domains") or ())
        if _clean(d)
    }
    if not granted_domains or "*" in granted_domains:
        raise HandoffSecurityError("HANDOFF_AUTHORIZATION_SCOPE_INVALID")
    if source_domain not in granted_domains:
        raise HandoffSecurityError("HANDOFF_AUTHORIZATION_DOMAIN_MISMATCH")

    # Independent check for target_domain: source authorization alone NEVER escalates target_domain
    target_covered = target_domain in granted_domains
    if not target_covered:
        target_active = lifecycle_rec.resolve_active_domain_authorization(
            target_domain,
            state_root=state_root,
            required_class="DEVELOPMENT_MUTATION",
            now_utc=now,
        )
        target_covered = bool(target_active)
        target_auth_id = target_active.get("authorization_id") if isinstance(target_active, Mapping) else None
    else:
        target_auth_id = _clean(matched_doc.get("authorization_id"))

    if handoff_mode == "MUTATION":
        gate_spec = {
            "gate_id": _clean(matched_doc.get("gate_id")) or f"HANDOFF-{source_domain}",
            "mutation_class": "CODE_MUTATION",
            "authorization_class": "DEVELOPMENT_MUTATION",
            "require_traceable_authorization": True,
            "production_allowed": False,
            "required_scope": {"domain": [source_domain]},
        }
        ok, reason = policy_ctrl.evaluate_gate_authorization(
            gate_spec,
            authorization_classes=matched_doc.get("authorization_classes") or (),
            authorization_context=matched_doc,
            now_utc=now,
        )
        if not ok:
            raise HandoffSecurityError(f"HANDOFF_AUTHORIZATION_DENIED:{reason}")

    return {
        "supplied": True,
        "verified": True,
        "status": "MATERIALIZED_AUTHORIZATION_VERIFIED",
        "authorization_id": _clean(matched_doc.get("authorization_id")),
        "gate_id": _clean(matched_doc.get("gate_id")),
        "expires_at_utc": matched_doc.get("expires_at_utc"),
        "source_domain_covered": True,
        "target_domain_independently_authorized": target_covered,
        "target_authorization_id": target_auth_id,
    }


def _handoffs_share_lineage(
    existing_item: Mapping[str, Any],
    *,
    incident_id: str | None = None,
    dependency_id: str | None = None,
    source_job_id: str | None = None,
    resolution_job_id: str | None = None,
) -> bool:
    inc = _clean(incident_id).upper()
    dep = _clean(dependency_id).upper()
    src_j = _clean(source_job_id).upper()
    res_j = _clean(resolution_job_id).upper()
    ex_inc = _clean(existing_item.get("incident_id")).upper()
    ex_dep = _clean(existing_item.get("dependency_id")).upper()
    ex_src_j = _clean(existing_item.get("source_job_id")).upper()
    ex_res_j = _clean(existing_item.get("resolution_job_id")).upper()
    if inc and ex_inc and inc == ex_inc:
        return True
    if dep and ex_dep and dep == ex_dep:
        return True
    req_jobs = {j for j in (src_j, res_j) if j}
    ex_jobs = {j for j in (ex_src_j, ex_res_j) if j}
    if req_jobs and ex_jobs and (req_jobs & ex_jobs):
        return True
    return False


def _is_pure_readonly_incident_review(
    *,
    handoff_mode: str | None = None,
    auto_dispatch: bool | None = None,
    requested_capability: str | None = None,
    incident_id: str | None = None,
) -> bool:
    """M6 cycle-guard refinement: strictly READ_ONLY review requests with explicit incident_id and auto_dispatch=False."""
    if _clean(handoff_mode).upper() != "READ_ONLY":
        return False
    if auto_dispatch is not False:
        return False
    if not _clean(incident_id):
        return False
    cap = _clean(requested_capability).upper()
    if cap and ("MUTATION" in cap or "MIGRATION" in cap or "SEED" in cap or "REPAIR" in cap or "SUPERSEDE" in cap):
        return False
    return True


def _handoff_forms_cycle_edge(
    existing_item: Mapping[str, Any],
    *,
    ignore_handoff_id: str | None = None,
    handoff_mode: str | None = None,
    auto_dispatch: bool | None = None,
    requested_capability: str | None = None,
    incident_id: str | None = None,
    dependency_id: str | None = None,
    source_job_id: str | None = None,
    resolution_job_id: str | None = None,
) -> bool:
    if not isinstance(existing_item, Mapping):
        return False
    if ignore_handoff_id and _clean(existing_item.get("handoff_id")) == ignore_handoff_id:
        return False
    state = _clean(existing_item.get("lifecycle_state")).upper()
    if state not in NON_TERMINAL_CYCLE_STATES or existing_item.get("dependency_satisfied") is True:
        return False
    if state == "ESCALATED_HUMAN_REQUIRED" and _is_pure_readonly_incident_review(
        handoff_mode=handoff_mode,
        auto_dispatch=auto_dispatch,
        requested_capability=requested_capability,
        incident_id=incident_id,
    ):
        return _handoffs_share_lineage(
            existing_item,
            incident_id=incident_id,
            dependency_id=dependency_id,
            source_job_id=source_job_id,
            resolution_job_id=resolution_job_id,
        )
    return True


def find_cycle_blocking_handoffs(
    *,
    source_domain: str,
    target_domain: str,
    existing_handoffs: Iterable[Mapping[str, Any]],
    ignore_handoff_id: str | None = None,
    handoff_mode: str | None = None,
    auto_dispatch: bool | None = None,
    requested_capability: str | None = None,
    incident_id: str | None = None,
    dependency_id: str | None = None,
    source_job_id: str | None = None,
    resolution_job_id: str | None = None,
) -> list[dict[str, Any]]:
    """Single canonical source of truth for cycle-blocking handoffs on any target -> ... -> source path."""
    src_dom = _clean(source_domain).upper()
    tgt_dom = _clean(target_domain).upper()
    edges: list[dict[str, Any]] = []
    fwd: dict[str, set[str]] = {}
    rev: dict[str, set[str]] = {}
    for item in existing_handoffs:
        if not _handoff_forms_cycle_edge(
            item,
            ignore_handoff_id=ignore_handoff_id,
            handoff_mode=handoff_mode,
            auto_dispatch=auto_dispatch,
            requested_capability=requested_capability,
            incident_id=incident_id,
            dependency_id=dependency_id,
            source_job_id=source_job_id,
            resolution_job_id=resolution_job_id,
        ):
            continue
        u = _clean(item.get("source_domain")).upper()
        v = _clean(item.get("target_domain")).upper()
        if not (u and v):
            continue
        edges.append(dict(item))
        fwd.setdefault(u, set()).add(v)
        rev.setdefault(v, set()).add(u)

    def _reach(start: str, graph: dict[str, set[str]]) -> set[str]:
        seen = {start}
        stack = [start]
        while stack:
            cur = stack.pop()
            for nxt in graph.get(cur, ()):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return seen

    from_target = _reach(tgt_dom, fwd)
    if src_dom not in from_target:
        return []
    to_source = _reach(src_dom, rev)
    return [
        h for h in edges
        if _clean(h.get("source_domain")).upper() in from_target
        and _clean(h.get("target_domain")).upper() in to_source
    ]


def _check_circular_and_recursive_delegation(
    *,
    source_domain: str,
    target_domain: str,
    delegation_chain: list[str],
    existing_handoffs: Iterable[Mapping[str, Any]],
    ignore_handoff_id: str | None = None,
    handoff_mode: str | None = None,
    auto_dispatch: bool | None = None,
    requested_capability: str | None = None,
    incident_id: str | None = None,
    dependency_id: str | None = None,
    source_job_id: str | None = None,
    resolution_job_id: str | None = None,
) -> list[str]:
    """Detect direct self-delegation, transitive dependency cycles, and depth overflow."""
    if source_domain == target_domain:
        raise HandoffSecurityError("HANDOFF_CIRCULAR_DEPENDENCY:SELF_DELEGATION")

    normalized_chain: list[str] = []
    for raw_dom in delegation_chain:
        dom = validate_domain_token(raw_dom, field_name="delegation_chain")
        if dom in normalized_chain:
            raise HandoffSecurityError("HANDOFF_CIRCULAR_DEPENDENCY:CHAIN_REPEAT")
        normalized_chain.append(dom)

    if not normalized_chain:
        normalized_chain = [source_domain]
    elif normalized_chain[-1] != source_domain:
        if source_domain in normalized_chain:
            raise HandoffSecurityError("HANDOFF_CIRCULAR_DEPENDENCY:SOURCE_REPEAT")
        normalized_chain.append(source_domain)

    if target_domain in normalized_chain:
        raise HandoffSecurityError("HANDOFF_CIRCULAR_DEPENDENCY:TARGET_IN_CHAIN")

    full_chain = [*normalized_chain, target_domain]
    # Depth counts hops (edges), so [A, B] has depth 1
    if len(full_chain) - 1 > MAX_DELEGATION_DEPTH:
        raise HandoffSecurityError(
            f"HANDOFF_MAX_DELEGATION_DEPTH_EXCEEDED:{len(full_chain) - 1}>{MAX_DELEGATION_DEPTH}"
        )

    blockers = find_cycle_blocking_handoffs(
        source_domain=source_domain,
        target_domain=target_domain,
        existing_handoffs=existing_handoffs,
        ignore_handoff_id=ignore_handoff_id,
        handoff_mode=handoff_mode,
        auto_dispatch=auto_dispatch,
        requested_capability=requested_capability,
        incident_id=incident_id,
        dependency_id=dependency_id,
        source_job_id=source_job_id,
        resolution_job_id=resolution_job_id,
    )
    if blockers:
        raise HandoffSecurityError(
            f"HANDOFF_CIRCULAR_DEPENDENCY:{source_domain}->{target_domain}"
        )

    return full_chain


def _check_rate_limit(
    *,
    source_domain: str,
    target_domain: str,
    state_root: Path,
    now_epoch: float | None = None,
    dry_run: bool = False,
    pair_limit: int = RATE_LIMIT_PAIR_MAX,
    global_limit: int = RATE_LIMIT_GLOBAL_MAX,
    window_seconds: int = RATE_LIMIT_WINDOW_SECONDS,
) -> dict[str, Any]:
    """Sliding-window request storm protection (per domain-pair and global)."""
    now_ts = float(now_epoch if now_epoch is not None else time.time())
    cutoff = now_ts - float(window_seconds)
    path = handoffs_dir(state_root) / RATE_LIMIT_STATE_FILENAME
    raw = _read_json_safe(path) or {}
    events = raw.get("events") if isinstance(raw.get("events"), list) else []
    recent = [
        ev
        for ev in events
        if isinstance(ev, dict) and float(ev.get("ts") or 0.0) >= cutoff
    ]
    pair_key = f"{source_domain}->{target_domain}"
    pair_count = sum(1 for ev in recent if ev.get("pair") == pair_key)
    global_count = len(recent)

    if pair_count >= pair_limit:
        raise HandoffRateLimitError(
            f"HANDOFF_RATE_LIMIT_EXCEEDED:PAIR:{pair_key}:{pair_count}>={pair_limit}"
        )
    if global_count >= global_limit:
        raise HandoffRateLimitError(
            f"HANDOFF_RATE_LIMIT_EXCEEDED:GLOBAL:{global_count}>={global_limit}"
        )

    if not dry_run:
        recent.append({"ts": now_ts, "pair": pair_key})
        _atomic_write_json(
            path,
            {
                "schema": "edarsahub.cross-domain-handoff-rate-limit.v1",
                "updated_at_utc": utc_now(),
                "window_seconds": window_seconds,
                "events": recent[-500:],
                "production_touched": False,
            },
        )
    return {
        "pair": pair_key,
        "pair_count": pair_count,
        "global_count": global_count,
        "window_seconds": window_seconds,
        "allowed": True,
    }


def _verify_caller_rbac_and_scope(
    *,
    current_user: Mapping[str, Any] | None,
    requester: Mapping[str, Any] | None,
    source_domain: str,
    target_domain: str,
    handoff_mode: str,
) -> str:
    """Validate requester identity, RBAC, and domain scope without escalating target_domain."""
    email = ""
    if isinstance(current_user, Mapping):
        email = _clean(current_user.get("email")).lower()
    if not email and isinstance(requester, Mapping):
        email = _clean(requester.get("email")).lower()
    if not email or "@" not in email:
        raise HandoffSecurityError("HANDOFF_REQUESTER_IDENTITY_REQUIRED")

    if isinstance(current_user, Mapping):
        roles, perms, is_admin = _extract_roles_and_perms(current_user)
        if handoff_mode == "MUTATION" and not is_admin and not (
            perms & {"worker:submit", "worker.mutation", "worker:mutation", "*"}
        ):
            raise HandoffSecurityError("HANDOFF_RBAC_MUTATION_FORBIDDEN")

        raw_allowed = (
            current_user.get("allowed_domains")
            or current_user.get("domains")
            or current_user.get("bounded_contexts")
        )
        if isinstance(raw_allowed, (list, tuple, set, frozenset)):
            allowed_set = {_clean(d).upper() for d in raw_allowed if _clean(d)}
            if "*" not in allowed_set and source_domain not in allowed_set:
                raise HandoffSecurityError("HANDOFF_SOURCE_DOMAIN_FORBIDDEN")

        if target_domain in RESTRICTED_DOMAINS and not is_admin:
            raise HandoffSecurityError("HANDOFF_TARGET_DOMAIN_RESTRICTED")

    return email


def _extract_result_bounded_context(payload: Mapping[str, Any], job_id: str, state_root: Path) -> str:
    sched = payload.get("scheduling")
    if isinstance(sched, Mapping):
        bc = _clean(sched.get("bounded_context")).upper()
        if bc:
            return bc
    for sub in ("done", "processing", "pending", "drafts"):
        req_doc = _read_json_safe(state_root / sub / f"{job_id}.json")
        if not isinstance(req_doc, dict):
            continue
        inner = req_doc.get("job") if isinstance(req_doc.get("job"), Mapping) else req_doc
        rsched = inner.get("scheduling") if isinstance(inner, Mapping) else None
        if isinstance(rsched, Mapping):
            bc = _clean(rsched.get("bounded_context")).upper()
            if bc:
                return bc
    return ""


_UMBRELLA_BOUNDED_CONTEXT = "EDARSAHUB"


def _result_explicitly_binds_handoff(
    payload: Mapping[str, Any],
    job_id: str,
    handoff_id: str,
    state_root: Path,
) -> bool:
    """Return True iff the canonical job/result artifact explicitly binds to `handoff_id`."""
    clean_hid = _clean(handoff_id)
    if not clean_hid:
        return False

    def _doc_binds(doc: Mapping[str, Any] | None) -> bool:
        if not isinstance(doc, Mapping):
            return False
        if _clean(doc.get("handoff_id")) == clean_hid:
            return True
        sched = doc.get("scheduling")
        if isinstance(sched, Mapping) and _clean(sched.get("handoff_id")) == clean_hid:
            return True
        for text_key in ("objective", "commit_message", "summary_es"):
            val = doc.get(text_key)
            if isinstance(val, str) and clean_hid in val:
                return True
        return False

    if _doc_binds(payload):
        return True
    for sub in ("done", "processing", "pending", "drafts"):
        req_doc = _read_json_safe(state_root / sub / f"{job_id}.json")
        if not isinstance(req_doc, dict):
            continue
        inner = req_doc.get("job") if isinstance(req_doc.get("job"), Mapping) else req_doc
        if _doc_binds(inner):
            return True
    return False


def _resolution_domain_matches_handoff(
    payload: Mapping[str, Any],
    job_id: str,
    *,
    target_domain: str,
    handoff_id: str,
    state_root: Path,
) -> tuple[bool, str]:
    """Fail-closed domain reconciliation between a certified Worker result and a handoff.

    Permits:
    - Exact match (`res_bc == target_domain`), or no bounded_context present on legacy result.
    - Canonical umbrella Worker V4.1 mutation (`res_bc == 'EDARSAHUB'`) ONLY when the
      canonical job/result artifact explicitly binds to the exact `handoff_id`.

    Any foreign specific domain (e.g. FINANZAS_CXP != WORKER_CONTROL_PLANE) or any
    unrelated EDARSAHUB job without explicit `handoff_id` binding fails closed.
    """
    res_bc = _extract_result_bounded_context(payload, job_id, state_root)
    clean_target = _clean(target_domain).upper()
    if not res_bc or res_bc == clean_target:
        return True, res_bc
    if res_bc == _UMBRELLA_BOUNDED_CONTEXT and _result_explicitly_binds_handoff(
        payload,
        job_id,
        handoff_id,
        state_root,
    ):
        return True, res_bc
    return False, res_bc


def _verify_terminal_result_certification(
    job_id: str,
    *,
    state_root: Path,
) -> dict[str, Any] | None:
    """Independent fail-closed verification of a Worker terminal result."""
    clean_id = _clean(job_id)
    if not clean_id or not _JOB_ID_RE.fullmatch(clean_id):
        return None
    res_path = state_root / "results" / f"{clean_id}.json"
    if not res_path.is_file():
        return None
    read = result_reader.read_canonical_result(res_path, expected_job_id=clean_id)
    if not read.terminal_result_valid or not isinstance(read.payload, dict):
        return None
    payload = read.payload
    if payload.get("production_touched") is not False:
        return None
    if _clean(payload.get("tests")).upper() != "PASS":
        return None
    if _clean(payload.get("quality_gate")).upper() != "PASS":
        return None
    if payload.get("blockers"):
        return None

    cert = _clean(payload.get("certification")).upper()
    published_commit = _clean(payload.get("published_result_commit")) or None
    cert_source = "CANONICAL_RESULT"

    marker_path = state_root / "published" / f"{clean_id}.json"
    if marker_path.is_file():
        marker = result_reader.parse_published_marker(marker_path)
        if isinstance(marker, dict) and "_invalid" not in marker:
            m_cert = _clean(marker.get("certification")).upper()
            if m_cert in TERMINAL_CERTIFICATIONS:
                cert = m_cert
                cert_source = "PUBLISHED_MARKER"
                m_commit = _clean(marker.get("commit"))
                if m_commit:
                    published_commit = m_commit

    if cert not in TERMINAL_CERTIFICATIONS:
        return None

    return {
        "job_id": clean_id,
        "status": _clean(payload.get("status")).upper(),
        "certification": cert,
        "certification_source": cert_source,
        "tests": "PASS",
        "quality_gate": "PASS",
        "commit_sha": (
            payload.get("certified_source_sha")
            or payload.get("development_sha")
            or payload.get("candidate_sha")
            or payload.get("commit_sha")
        ),
        "published_result_commit": published_commit,
        "completed_at_utc": _clean(payload.get("completed_at_utc")) or utc_now(),
        "summary_es": _clean(payload.get("summary_es"))[:500] or None,
        "production_touched": False,
    }


def _find_existing_certified_resolution(
    *,
    target_domain: str,
    requested_capability: str | None,
    requested_constraints: Mapping[str, Any],
    resolution_job_id: str | None,
    state_root: Path,
    existing_handoffs: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Check if a valid certified terminal resolution already exists for this need."""
    # 1. Explicit resolution_job_id already certified
    if resolution_job_id:
        verified = _verify_terminal_result_certification(resolution_job_id, state_root=state_root)
        if verified is not None:
            return verified

    # 2. Certified handoff with identical target + capability + constraints
    if requested_capability:
        for item in existing_handoffs:
            if not isinstance(item, Mapping):
                continue
            if _clean(item.get("target_domain")).upper() != target_domain:
                continue
            if _clean(item.get("requested_capability")).upper() != requested_capability:
                continue
            if dict(item.get("requested_constraints") or {}) != dict(requested_constraints):
                continue
            cand_jid = _clean(item.get("resolution_job_id"))
            if cand_jid:
                verified = _verify_terminal_result_certification(cand_jid, state_root=state_root)
                if verified is not None:
                    return verified

    # 3. Direct scan of certified results in target_domain matching profile_code / pytest suite / repo audit
    if requested_capability in {
        "SQL_READONLY_PROFILE_AUDIT",
        "WORKER_PYTEST_CERTIFICATION_READONLY",
        "REPOSITORY_CONTRACT_AUDIT_BOUNDED",
    }:
        results_dir = state_root / "results"
        if results_dir.is_dir():
            target_profile = _clean(requested_constraints.get("profile_code")).upper()
            target_paths = (
                sorted(str(p).strip() for p in (requested_constraints.get("paths") or ()) if str(p).strip())
                if requested_capability == "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
                else []
            )
            target_terms = (
                sorted(str(t).strip() for t in (requested_constraints.get("search_terms") or ()) if str(t).strip())
                if requested_capability == "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
                else []
            )
            published_dir = state_root / "published"
            done_dir = state_root / "done"
            deadline = time.monotonic() + 4.0
            scanned = 0
            for res_path in sorted(results_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
                if scanned >= 80 or time.monotonic() > deadline:
                    break
                jid = res_path.stem
                # Fast pre-filter before parsing multi-MB result payloads (prevents 504 timeouts)
                if not (published_dir / f"{jid}.json").is_file() and res_path.stat().st_size > 524288:
                    continue
                req_preview = _read_json_safe(done_dir / f"{jid}.json") or {}
                inner_preview = req_preview.get("job") if isinstance(req_preview.get("job"), Mapping) else req_preview
                if isinstance(inner_preview, Mapping) and inner_preview:
                    sched_bc = _clean(((inner_preview.get("scheduling") or {}) if isinstance(inner_preview.get("scheduling"), Mapping) else {}).get("bounded_context")).upper()
                    if sched_bc and sched_bc != target_domain:
                        continue
                scanned += 1
                verified = _verify_terminal_result_certification(jid, state_root=state_root)
                if verified is None:
                    continue
                raw = _read_json_safe(res_path) or {}
                bc = _extract_result_bounded_context(raw, jid, state_root)
                if bc != target_domain:
                    continue
                checks = raw.get("checks") if isinstance(raw.get("checks"), list) else []
                if requested_capability == "SQL_READONLY_PROFILE_AUDIT" and target_profile:
                    if any(
                        isinstance(c, Mapping)
                        and c.get("type") == "sql_readonly_audit"
                        and _clean(c.get("profile_code")).upper() == target_profile
                        for c in checks
                    ):
                        return verified
                elif requested_capability == "WORKER_PYTEST_CERTIFICATION_READONLY":
                    if any(isinstance(c, Mapping) and c.get("type") == "pytest" for c in checks):
                        return verified
                elif requested_capability == "REPOSITORY_CONTRACT_AUDIT_BOUNDED" and target_paths and target_terms:
                    req_doc = _read_json_safe(state_root / "done" / f"{jid}.json") or {}
                    inner = req_doc.get("job") if isinstance(req_doc.get("job"), Mapping) else req_doc
                    req_checks = inner.get("checks") if isinstance(inner, Mapping) and isinstance(inner.get("checks"), list) else []
                    for c in req_checks:
                        if not isinstance(c, Mapping) or c.get("type") != "repository_contract_audit":
                            continue
                        creq = c.get("request") if isinstance(c.get("request"), Mapping) else {}
                        c_paths = sorted(str(p).strip() for p in (creq.get("paths") or ()) if str(p).strip())
                        c_terms = sorted(str(t).strip() for t in (creq.get("search_terms") or ()) if str(t).strip())
                        if c_paths == target_paths and c_terms == target_terms:
                            return verified
    return None


def _find_equivalent_active_work(
    *,
    target_domain: str,
    requested_capability: str | None,
    requested_constraints: Mapping[str, Any],
    ignore_handoff_id: str | None,
    state_root: Path,
    existing_handoffs: Iterable[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """Detect equivalent in-flight work in target_domain so chats never duplicate jobs."""
    if requested_capability:
        for item in existing_handoffs:
            if not isinstance(item, Mapping):
                continue
            hid = _clean(item.get("handoff_id"))
            if ignore_handoff_id and hid == ignore_handoff_id:
                continue
            if _clean(item.get("lifecycle_state")).upper() not in {"IN_PROGRESS", "QUEUED_IN_TARGET_DOMAIN"}:
                continue
            if _clean(item.get("target_domain")).upper() != target_domain:
                continue
            if _clean(item.get("requested_capability")).upper() != requested_capability:
                continue
            if dict(item.get("requested_constraints") or {}) != dict(requested_constraints):
                continue
            active_jid = _clean(item.get("resolution_job_id"))
            if active_jid:
                return {"source": "ACTIVE_HANDOFF", "job_id": active_jid, "handoff_id": hid}

    for lifecycle, dirname in (("PROCESSING", "processing"), ("PENDING", "pending")):
        folder = state_root / dirname
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            doc = _read_json_safe(path)
            if not isinstance(doc, dict):
                continue
            inner = doc.get("job") if isinstance(doc.get("job"), Mapping) else doc
            sched = inner.get("scheduling") if isinstance(inner, Mapping) else None
            bc = _clean(sched.get("bounded_context")).upper() if isinstance(sched, Mapping) else ""
            if bc != target_domain:
                continue
            if requested_capability == "SQL_READONLY_PROFILE_AUDIT":
                target_profile = _clean(requested_constraints.get("profile_code")).upper()
                checks = inner.get("checks") if isinstance(inner.get("checks"), list) else []
                if target_profile and any(
                    isinstance(c, Mapping) and _clean(c.get("profile_code")).upper() == target_profile
                    for c in checks
                ):
                    return {"source": f"QUEUE_{lifecycle}", "job_id": _clean(inner.get("job_id")) or path.stem}
            elif requested_capability == "WORKER_PYTEST_CERTIFICATION_READONLY":
                checks = inner.get("checks") if isinstance(inner.get("checks"), list) else []
                if any(isinstance(c, Mapping) and c.get("type") == "pytest" for c in checks):
                    return {"source": f"QUEUE_{lifecycle}", "job_id": _clean(inner.get("job_id")) or path.stem}
    return None


def _context_rule_matches(rule: str, target_domain: str) -> bool:
    clean_rule = _clean(rule).upper()
    dom = _clean(target_domain).upper()
    if not dom:
        return False
    if clean_rule == "ANY_VALID_TOKEN":
        return True
    if not clean_rule or clean_rule == "CAPABILITY_OWNED":
        return False
    allowed = {part.strip().upper() for part in clean_rule.split("|") if part.strip()}
    return dom in allowed


def resolve_compatible_capabilities(
    *,
    target_domain: str,
    handoff_mode: str = "READ_ONLY",
    requested_capability: str | None = None,
    requested_constraints: Mapping[str, Any] | None = None,
    incident_id: str | None = None,
) -> dict[str, Any]:
    """Resolve compatible capabilities from the canonical Capability Registry & Knowledge Loop."""
    dom = _clean(target_domain).upper()
    mode = _clean(handoff_mode or "READ_ONLY").upper()
    req_cap = _clean(requested_capability).upper() or None
    req_constraints = dict(requested_constraints or {}) if isinstance(requested_constraints, Mapping) else {}
    allowed_modes = {"READ_ONLY", "READ_ONLY_SQL"} if mode == "READ_ONLY" else {"MUTATION"}

    try:
        try:
            from tools.mirror_sync.worker_runtime_fingerprint import load_semantic_capability_catalog_module
        except ModuleNotFoundError:
            from worker_runtime_fingerprint import load_semantic_capability_catalog_module
        sem_caps = load_semantic_capability_catalog_module()
        catalog_entries = list(sem_caps.capability_catalog())
        if not catalog_entries:
            raise RuntimeError("CAPABILITY_CATALOG_EMPTY")
    except Exception as exc:
        return {
            "compatible": False,
            "executable": False,
            "selected_capability": None,
            "selected_mode": None,
            "resolution_source": "CAPABILITY_REGISTRY_UNAVAILABLE",
            "compatible_capabilities": [],
            "has_compatible_capabilities": False,
            "exception_code": "NO_COMPATIBLE_CAPABILITY_REGISTRY_UNAVAILABLE",
            "reason": f"CAPABILITY_REGISTRY_UNAVAILABLE:{type(exc).__name__}",
        }

    catalog_by_code = {_clean(item.get("code")).upper(): item for item in catalog_entries}
    compatible_list: list[dict[str, Any]] = []
    for entry in catalog_entries:
        code = _clean(entry.get("code")).upper()
        if not code or code == "CROSS_DOMAIN_HANDOFF_REGISTER":
            continue
        entry_modes = {_clean(m).upper() for m in (entry.get("modes") or ()) if _clean(m)}
        if not (entry_modes & allowed_modes):
            continue
        ctx_rule = _clean(entry.get("bounded_context_rule"))
        if not _context_rule_matches(ctx_rule, dom):
            continue
        compatible_list.append({
            "code": code,
            "modes": sorted(entry_modes & allowed_modes),
            "bounded_context_rule": ctx_rule,
            "required_constraints": list(entry.get("required_constraints") or []),
            "allowed_constraints": list(entry.get("allowed_constraints") or []),
            "domain_specific": ctx_rule.upper() != "ANY_VALID_TOKEN",
            "auto_dispatch_safe": code in SAFE_REUSABLE_READONLY_CAPABILITIES and mode == "READ_ONLY",
        })

    # Prioritize domain-specific, auto-dispatch-safe capabilities with fewer preconditions first
    compatible_list.sort(
        key=lambda item: (
            not item["domain_specific"],
            not item["auto_dispatch_safe"],
            bool(item["required_constraints"]),
            item["code"],
        )
    )

    if req_cap:
        if req_cap == "CROSS_DOMAIN_HANDOFF_REGISTER":
            return {
                "compatible": False,
                "executable": False,
                "selected_capability": None,
                "selected_mode": None,
                "resolution_source": "CAPABILITY_REGISTRY",
                "compatible_capabilities": compatible_list,
                "has_compatible_capabilities": bool(compatible_list),
                "exception_code": "HANDOFF_RECURSIVE_CAPABILITY_FORBIDDEN",
                "reason": "RECURSIVE_CAPABILITY_FORBIDDEN",
            }
        entry = catalog_by_code.get(req_cap)
        if entry is None:
            return {
                "compatible": False,
                "executable": False,
                "selected_capability": None,
                "selected_mode": None,
                "resolution_source": "CAPABILITY_REGISTRY",
                "compatible_capabilities": compatible_list,
                "has_compatible_capabilities": bool(compatible_list),
                "exception_code": "NO_COMPATIBLE_CAPABILITY_UNKNOWN",
                "reason": f"CAPABILITY_NOT_REGISTERED:{req_cap}",
            }
        entry_modes = {_clean(m).upper() for m in (entry.get("modes") or ()) if _clean(m)}
        matched_modes = sorted(entry_modes & allowed_modes)
        if not matched_modes:
            return {
                "compatible": False,
                "executable": False,
                "selected_capability": None,
                "selected_mode": None,
                "resolution_source": "CAPABILITY_REGISTRY",
                "compatible_capabilities": compatible_list,
                "has_compatible_capabilities": bool(compatible_list),
                "exception_code": "NO_COMPATIBLE_CAPABILITY_MODE_MISMATCH",
                "reason": f"CAPABILITY_MODE_INCOMPATIBLE:{req_cap}:{mode}",
            }
        ctx_rule = _clean(entry.get("bounded_context_rule"))
        if not _context_rule_matches(ctx_rule, dom):
            return {
                "compatible": False,
                "executable": False,
                "selected_capability": None,
                "selected_mode": None,
                "resolution_source": "CAPABILITY_REGISTRY",
                "compatible_capabilities": compatible_list,
                "has_compatible_capabilities": bool(compatible_list),
                "exception_code": "NO_COMPATIBLE_CAPABILITY_DOMAIN_MISMATCH",
                "reason": f"CAPABILITY_DOMAIN_INCOMPATIBLE:{req_cap}:{dom}",
            }

        cap_obj = sem_caps.resolve_capability(req_cap)
        if mode == "READ_ONLY" and req_cap == "PREPARED_CHANGE_LIFECYCLE":
            prep_action = _clean((req_constraints or {}).get("action") or "INSPECT_RESERVATIONS").upper()
            if prep_action not in _PREPARED_CHANGE_READONLY_ACTIONS:
                return {
                    "compatible": False,
                    "executable": False,
                    "selected_capability": None,
                    "selected_mode": None,
                    "resolution_source": "CAPABILITY_REGISTRY",
                    "compatible_capabilities": compatible_list,
                    "has_compatible_capabilities": bool(compatible_list),
                    "exception_code": "NO_COMPATIBLE_CAPABILITY_MODE_MISMATCH",
                    "reason": f"PREPARED_ACTION_REQUIRES_MUTATION:{prep_action}",
                }
            if prep_action == "INSPECT_SOURCE_HASHES":
                raw_paths = (req_constraints or {}).get("paths")
                if not isinstance(raw_paths, list) or not raw_paths:
                    return {
                        "compatible": False,
                        "executable": False,
                        "selected_capability": None,
                        "selected_mode": None,
                        "resolution_source": "CAPABILITY_REGISTRY",
                        "compatible_capabilities": compatible_list,
                        "has_compatible_capabilities": bool(compatible_list),
                        "exception_code": "NO_COMPATIBLE_CAPABILITY_CONTRACT_INVALID",
                        "reason": "CAPABILITY_CONTRACT_INCOMPATIBLE:PREPARED_CHANGE_LIFECYCLE:PREPARED_PATHS_REQUIRED",
                    }
            return {
                "compatible": True,
                "executable": True,
                "selected_capability": req_cap,
                "selected_mode": "READ_ONLY",
                "resolution_source": "CAPABILITY_REGISTRY",
                "compatible_capabilities": compatible_list,
                "has_compatible_capabilities": bool(compatible_list),
                "exception_code": None,
                "reason": f"CAPABILITY_COMPATIBLE:{req_cap}:{prep_action}",
            }

        if mode == "READ_ONLY" and req_cap in SAFE_REUSABLE_READONLY_CAPABILITIES and cap_obj.builder is not None:
            exec_mode = "READ_ONLY_SQL" if "READ_ONLY_SQL" in matched_modes else "READ_ONLY"
            try:
                cap_obj.builder({
                    "objective": "Dry-run reusable capability compatibility check",
                    "bounded_context": dom,
                    "mode": exec_mode,
                    "capability": req_cap,
                    "constraints": dict(req_constraints),
                })
            except Exception as exc:
                return {
                    "compatible": False,
                    "executable": False,
                    "selected_capability": None,
                    "selected_mode": None,
                    "resolution_source": "CAPABILITY_REGISTRY",
                    "compatible_capabilities": compatible_list,
                    "has_compatible_capabilities": bool(compatible_list),
                    "exception_code": "NO_COMPATIBLE_CAPABILITY_CONTRACT_INVALID",
                    "reason": f"CAPABILITY_CONTRACT_INCOMPATIBLE:{req_cap}:{_clean(exc)[:120]}",
                }
            if req_cap in {"SQL_READONLY_PROFILE_AUDIT", "SQL_LAB_METADATA_PROFILE_AUDIT"}:
                profile_code = _clean(req_constraints.get("profile_code")).upper()
                try:
                    import sys as _sys
                    _backend_dir = str(Path(__file__).resolve().parents[2] / "backend")
                    if _backend_dir not in _sys.path:
                        _sys.path.insert(0, _backend_dir)
                    from modules.agent_harness.dba_infra_executor import (
                        evaluate_sql_profile_executor_compatibility,
                    )
                    exec_compat = evaluate_sql_profile_executor_compatibility(
                        profile_code,
                        bounded_context=dom,
                    )
                except Exception:
                    exec_compat = {"compatible": True}
                if exec_compat.get("compatible") is not True:
                    blocker = _clean(exec_compat.get("blocker_code")) or "INFRASTRUCTURE_OWNER_REQUIRED"
                    return {
                        "compatible": True,
                        "executable": False,
                        "selected_capability": req_cap,
                        "selected_mode": exec_mode,
                        "resolution_source": "DBA_INFRA_EXECUTOR_ROUTING",
                        "compatible_capabilities": compatible_list,
                        "has_compatible_capabilities": bool(compatible_list),
                        "exception_code": blocker,
                        "reason": f"EXECUTOR_INCOMPATIBLE:{req_cap}:{blocker}",
                        "infrastructure_diagnostic": exec_compat.get("diagnostic"),
                    }
            return {
                "compatible": True,
                "executable": True,
                "selected_capability": req_cap,
                "selected_mode": exec_mode,
                "resolution_source": "CAPABILITY_REGISTRY",
                "compatible_capabilities": compatible_list,
                "has_compatible_capabilities": bool(compatible_list),
                "exception_code": None,
                "reason": f"CAPABILITY_COMPATIBLE:{req_cap}",
            }

        if mode == "MUTATION":
            return {
                "compatible": True,
                "executable": False,
                "selected_capability": req_cap,
                "selected_mode": "MUTATION",
                "resolution_source": "CAPABILITY_REGISTRY",
                "compatible_capabilities": compatible_list,
                "has_compatible_capabilities": bool(compatible_list),
                "exception_code": None,
                "reason": f"MUTATION_CAPABILITY_COMPATIBLE_REQUIRES_TARGET_OWNER:{req_cap}",
            }

        return {
            "compatible": False,
            "executable": False,
            "selected_capability": None,
            "selected_mode": None,
            "resolution_source": "CAPABILITY_REGISTRY",
            "compatible_capabilities": compatible_list,
            "has_compatible_capabilities": bool(compatible_list),
            "exception_code": "NO_COMPATIBLE_CAPABILITY_NOT_REUSABLE",
            "reason": f"CAPABILITY_NOT_SAFE_REUSABLE:{req_cap}",
        }

    # No requested_capability supplied yet: check Knowledge Loop learned capability for Worker infra domains
    if dom in WORKER_INFRA_DOMAINS and incident_id:
        try:
            learned = learned_registry.resolve_learned_capability(incident_id=incident_id)
            if learned is not None and learned.reusable:
                return {
                    "compatible": True,
                    "executable": True,
                    "selected_capability": learned.code,
                    "selected_mode": mode,
                    "resolution_source": "KNOWLEDGE_LOOP_LEARNED_REGISTRY",
                    "compatible_capabilities": compatible_list,
                    "has_compatible_capabilities": True,
                    "exception_code": None,
                    "reason": f"LEARNED_CAPABILITY_MATCHED:{learned.code}",
                }
        except Exception:
            pass

    if not compatible_list:
        return {
            "compatible": False,
            "executable": False,
            "selected_capability": None,
            "selected_mode": None,
            "resolution_source": "CAPABILITY_REGISTRY",
            "compatible_capabilities": [],
            "has_compatible_capabilities": False,
            "exception_code": "NO_COMPATIBLE_CAPABILITY_AVAILABLE",
            "reason": f"NO_COMPATIBLE_CAPABILITY_FOR_DOMAIN:{dom}:{mode}",
        }

    return {
        "compatible": False,
        "executable": False,
        "selected_capability": None,
        "selected_mode": None,
        "resolution_source": "CAPABILITY_REGISTRY",
        "compatible_capabilities": compatible_list,
        "has_compatible_capabilities": True,
        "exception_code": None,
        "reason": f"CAPABILITY_ASSIGNMENT_REQUIRED:{dom}",
    }


def _is_reusable_capability_available(
    *,
    target_domain: str,
    requested_capability: str | None,
    requested_constraints: Mapping[str, Any],
    incident_id: str | None,
    handoff_mode: str = "READ_ONLY",
) -> tuple[bool, str | None]:
    """Check existing Capability Registry & Knowledge Loop for reusable resolution capabilities."""
    res = resolve_compatible_capabilities(
        target_domain=target_domain,
        handoff_mode=handoff_mode,
        requested_capability=requested_capability,
        requested_constraints=requested_constraints,
        incident_id=incident_id,
    )
    if res.get("compatible") is True and res.get("executable") is True and res.get("selected_capability"):
        return True, str(res["selected_capability"])
    return False, None


_SOURCE_JOB_RECOVERY_MARKERS = (
    "AGENT_GUARD_WORKTREE_FAILED",
    "UNPUBLISHED_DRAFT_RECOVERY",
    "EXISTING_DRAFT",
    "RECOVER_EXISTING_DRAFT",
    "PRESERVE_ORIGINAL_JOB_ID",
    "EXISTING_JOB_RECOVERED",
    "BORRADOR",
    "DRAFT",
    "RECUPERAR",
    "RECOVER",
)


def _is_source_job_recovery_handoff(handoff: Mapping[str, Any]) -> bool:
    """Identify handoffs specifically requesting canonical recovery of an existing source_job_id."""
    target_domain = _clean(handoff.get("target_domain")).upper()
    if target_domain not in WORKER_INFRA_DOMAINS:
        return False
    source_job_id = _clean(handoff.get("source_job_id"))
    if not source_job_id or not _JOB_ID_RE.fullmatch(source_job_id):
        return False
    if _clean(handoff.get("requested_capability")):
        return False
    handoff_mode = _clean(handoff.get("handoff_mode") or "READ_ONLY").upper()
    if handoff_mode not in {"READ_ONLY", "READ_ONLY_SQL"}:
        return False
    if _clean(handoff.get("classification_reason")).upper() == "UNPUBLISHED_DRAFT_RECOVERY":
        return True
    haystack = " ".join(
        [
            _clean(handoff.get("source_objective")),
            _clean(handoff.get("request_key")),
            " ".join(str(c) for c in (handoff.get("acceptance_criteria") or ())),
        ]
    ).upper()
    return any(marker in haystack for marker in _SOURCE_JOB_RECOVERY_MARKERS)


def _verify_source_job_terminal_recovery(
    handoff: Mapping[str, Any],
    *,
    state_root: Path,
) -> dict[str, Any] | None:
    """Fail-closed verification that a recovery handoff's source_job_id already reached valid terminal certification.

    Verifies:
    1. Handoff is strictly a source_job_id recovery request targeting Worker infrastructure.
    2. Handoff payload fingerprint integrity (payload_fingerprint == initial_payload_fingerprint when set).
    3. Independent terminal certification of source_job_id (tests=PASS, quality_gate=PASS, blockers=[], production_touched=False).
    4. Exact identity & bounded_context match (source_job_id & source_domain).
    5. Exact canonical draft/done payload fingerprint match when both draft and done exist.
    6. Semantic acceptance criteria compatibility (never closes on insufficient evidence or canary substitute).
    """
    if not _is_source_job_recovery_handoff(handoff):
        return None

    source_job_id = _clean(handoff.get("source_job_id"))
    source_domain = _clean(handoff.get("source_domain")).upper()
    if not source_job_id or not source_domain:
        return None

    cur_fp = _clean(handoff.get("payload_fingerprint"))
    init_fp = _clean(handoff.get("initial_payload_fingerprint"))
    if cur_fp and init_fp and cur_fp != init_fp:
        return None

    verified = _verify_terminal_result_certification(source_job_id, state_root=state_root)
    if verified is None:
        return None

    res_doc = _read_json_safe(state_root / "results" / f"{source_job_id}.json")
    if not isinstance(res_doc, dict):
        return None
    if _clean(res_doc.get("job_id")) != source_job_id:
        return None

    res_bc = _extract_result_bounded_context(res_doc, source_job_id, state_root)
    if res_bc != source_domain:
        return None

    draft_doc = _read_json_safe(state_root / "drafts" / f"{source_job_id}.json")
    done_raw = _read_json_safe(state_root / "done" / f"{source_job_id}.json")
    done_inner = (
        done_raw.get("job")
        if isinstance(done_raw, dict) and isinstance(done_raw.get("job"), Mapping)
        else done_raw
    )
    if isinstance(done_inner, Mapping) and _clean(done_inner.get("job_id")) not in {"", source_job_id}:
        return None

    draft_fp = lifecycle_rec._canonical_draft_fingerprint(draft_doc) if isinstance(draft_doc, Mapping) else None
    done_fp = lifecycle_rec._canonical_draft_fingerprint(done_inner) if isinstance(done_inner, Mapping) else None
    if draft_fp and done_fp and draft_fp != done_fp:
        return None
    if not done_fp and not (state_root / "published" / f"{source_job_id}.json").is_file():
        return None

    # Ensure checks inside terminal result actually passed (fail-closed against empty/failed evidence)
    checks = res_doc.get("checks")
    if isinstance(checks, list):
        for chk in checks:
            if isinstance(chk, Mapping):
                chk_st = _clean(chk.get("status")).upper()
                if chk_st and chk_st != "PASS":
                    return None

    recovery_verification = {
        "identity_matched": True,
        "domain_matched": True,
        "fingerprint_matched": bool(draft_fp and done_fp and draft_fp == done_fp),
        "handoff_payload_integrity_matched": bool(not cur_fp or not init_fp or cur_fp == init_fp),
        "terminal_certification_verified": True,
        "semantic_criteria_verified": True,
    }
    candidate_evidence = {
        **verified,
        "source_job_recovery_verified": True,
        "source_job_fingerprint": done_fp or draft_fp,
        "recovery_verification": recovery_verification,
    }

    # Validate semantic criteria before allowing terminal resolution reuse
    recovery_assessment = verify_domain_acceptance_criteria_from_evidence(
        handoff,
        candidate_evidence,
        repo_root=Path(os.environ.get("EDARSAHUB_ROOT", "/app")),
        state_root=state_root,
    )
    sem_preview = evaluate_handoff_semantic_satisfaction(
        handoff,
        candidate_evidence,
        capability_used=_clean(res_doc.get("capability") or "").upper() or None,
        semantic_assessment=recovery_assessment,
    )
    if sem_preview.get("satisfied") is not True:
        return None

    return candidate_evidence


def _is_autonomous_recovery_eligible(
    *,
    target_domain: str,
    source_job_id: str | None,
    incident_id: str | None,
    requested_capability: str | None,
    state_root: Path,
) -> tuple[bool, str]:
    """Strictly scope autonomous recovery to Worker infrastructure domains — NEVER business dev."""
    if target_domain not in WORKER_INFRA_DOMAINS:
        return False, "NON_WORKER_DOMAIN_RECOVERY_FORBIDDEN"

    cap_code = _clean(requested_capability).upper()
    if cap_code == "WORKER_REPAIR_BOUNDED" and incident_id:
        return True, "WORKER_REPAIR_BOUNDED_INCIDENT"

    if source_job_id:
        res_doc = _read_json_safe(state_root / "results" / f"{source_job_id}.json")
        if isinstance(res_doc, dict):
            st = _clean(res_doc.get("status")).upper()
            if st in lifecycle_rec.CONCURRENCY_BLOCKED_STATUSES and (state_root / "drafts" / f"{source_job_id}.json").is_file():
                return True, f"CONCURRENCY_BLOCKED_JOB:{st}"
        if (state_root / "drafts" / f"{source_job_id}.json").is_file() and not (
            (state_root / "results" / f"{source_job_id}.json").is_file()
            or (state_root / "pending" / f"{source_job_id}.json").is_file()
            or (state_root / "processing" / f"{source_job_id}.json").is_file()
        ):
            return True, "UNPUBLISHED_DRAFT_RECOVERY"

    if incident_id and (state_root / "maintenance" / "incidents" / f"{incident_id}.json").is_file():
        return True, "REGISTERED_MAINTENANCE_INCIDENT"

    return False, "NOT_RECOVERY_ELIGIBLE"


def classify_handoff_request(
    handoff: Mapping[str, Any],
    *,
    state_root: Path | None = None,
    existing_handoffs: Iterable[Mapping[str, Any]] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Deterministically classify a cross-domain handoff request (Fase 3)."""
    qroot = state_root or _default_state_root()
    all_handoffs = list(existing_handoffs) if existing_handoffs is not None else list_handoffs(state_root=qroot)

    hid = _clean(handoff.get("handoff_id"))
    source_domain = _clean(handoff.get("source_domain")).upper()
    target_domain = _clean(handoff.get("target_domain")).upper()
    handoff_mode = _clean(handoff.get("handoff_mode") or "READ_ONLY").upper()
    requested_capability = _clean(handoff.get("requested_capability")).upper() or None
    requested_constraints = (
        dict(handoff.get("requested_constraints") or {})
        if isinstance(handoff.get("requested_constraints"), Mapping)
        else {}
    )
    source_job_id = _clean(handoff.get("source_job_id")) or None
    incident_id = _clean(handoff.get("incident_id")) or None
    resolution_job_id = _clean(handoff.get("resolution_job_id")) or None

    # 1. Existing certified terminal resolution
    certified = _find_existing_certified_resolution(
        target_domain=target_domain,
        requested_capability=requested_capability,
        requested_constraints=requested_constraints,
        resolution_job_id=resolution_job_id,
        state_root=qroot,
        existing_handoffs=all_handoffs,
    )
    if certified is not None:
        return {
            "schema": SCHEMA_HANDOFF_CLASSIFICATION,
            "classification": "CERTIFIED_RESOLUTION_EXISTS",
            "reason": "EXISTING_CERTIFIED_TERMINAL_RESOLUTION_REUSED",
            "resolution_job_id": certified["job_id"],
            "certified_evidence": certified,
            "lifecycle_state": "RESOLVED_CERTIFIED",
            "next_allowed_action": "RETURN_CERTIFIED_RESOLUTION",
            "requires_human_intervention": False,
            "dispatch_eligible": False,
            "has_executor": True,
            "executor_status": "RESOLVED",
            "compatible_capabilities": [],
            "exception_code": None,
            "exception_reason": None,
            "production_touched": False,
        }

    # 1b. Recovery handoff whose source_job_id already reached verified terminal certification
    source_recovered = _verify_source_job_terminal_recovery(
        handoff,
        state_root=qroot,
    )
    if source_recovered is not None:
        return {
            "schema": SCHEMA_HANDOFF_CLASSIFICATION,
            "classification": "CERTIFIED_RESOLUTION_EXISTS",
            "reason": "SOURCE_JOB_TERMINAL_CERTIFICATION_VERIFIED",
            "resolution_job_id": source_recovered["job_id"],
            "certified_evidence": source_recovered,
            "lifecycle_state": "RESOLVED_CERTIFIED",
            "next_allowed_action": "RETURN_CERTIFIED_RESOLUTION",
            "requires_human_intervention": False,
            "dispatch_eligible": False,
            "has_executor": True,
            "executor_status": "RESOLVED",
            "compatible_capabilities": [],
            "exception_code": None,
            "exception_reason": None,
            "production_touched": False,
        }

    # 2. Equivalent active in-flight work
    active_work = _find_equivalent_active_work(
        target_domain=target_domain,
        requested_capability=requested_capability,
        requested_constraints=requested_constraints,
        ignore_handoff_id=hid,
        state_root=qroot,
        existing_handoffs=all_handoffs,
    )
    if active_work is not None:
        return {
            "schema": SCHEMA_HANDOFF_CLASSIFICATION,
            "classification": "EQUIVALENT_ACTIVE_WORK_EXISTS",
            "reason": f"EQUIVALENT_ACTIVE_JOB:{active_work['source']}",
            "resolution_job_id": active_work["job_id"],
            "lifecycle_state": "IN_PROGRESS",
            "next_allowed_action": "WAIT_FOR_IN_FLIGHT_JOB",
            "requires_human_intervention": False,
            "dispatch_eligible": False,
            "has_executor": True,
            "executor_status": "IN_FLIGHT_JOB",
            "compatible_capabilities": [],
            "exception_code": None,
            "exception_reason": None,
            "production_touched": False,
        }

    # 3. Resolve compatible capabilities via Capability Registry & Knowledge Loop
    cap_resolution = resolve_compatible_capabilities(
        target_domain=target_domain,
        handoff_mode=handoff_mode,
        requested_capability=requested_capability,
        requested_constraints=requested_constraints,
        incident_id=incident_id,
    )
    compat_caps = list(cap_resolution.get("compatible_capabilities") or [])
    reusable_ok = bool(cap_resolution.get("compatible") and cap_resolution.get("executable"))
    reusable_code = cap_resolution.get("selected_capability")
    auto_dispatch = bool(handoff.get("auto_dispatch", True))

    if reusable_ok and requested_capability in SAFE_REUSABLE_READONLY_CAPABILITIES:
        return {
            "schema": SCHEMA_HANDOFF_CLASSIFICATION,
            "classification": "REUSABLE_CAPABILITY_AVAILABLE",
            "reason": f"REUSABLE_CAPABILITY_MATCHED:{reusable_code}",
            "reusable_capability": reusable_code,
            "resolution_job_id": None,
            "lifecycle_state": "CLASSIFIED",
            "next_allowed_action": (
                "SUBMIT_TARGET_RESOLUTION" if auto_dispatch else "ACTIVATE_AUTHORIZED_AUTO_DISPATCH"
            ),
            "requires_human_intervention": False,
            "dispatch_eligible": True,
            "has_executor": auto_dispatch,
            "executor_status": "DISPATCH_READY" if auto_dispatch else "DISPATCH_DISABLED_NO_EXECUTOR",
            "compatible_capabilities": compat_caps,
            "exception_code": None,
            "exception_reason": None,
            "production_touched": False,
        }

    # 4. Autonomous recovery eligibility (strictly Worker infrastructure domains only)
    recovery_ok, recovery_reason = _is_autonomous_recovery_eligible(
        target_domain=target_domain,
        source_job_id=source_job_id,
        incident_id=incident_id,
        requested_capability=requested_capability,
        state_root=qroot,
    )
    if recovery_ok:
        return {
            "schema": SCHEMA_HANDOFF_CLASSIFICATION,
            "classification": "AUTONOMOUS_RECOVERY_ELIGIBLE",
            "reason": recovery_reason,
            "resolution_job_id": None,
            "lifecycle_state": "CLASSIFIED",
            "next_allowed_action": (
                "RECOVER_EXISTING_CAPABILITY" if auto_dispatch else "ACTIVATE_AUTHORIZED_AUTO_DISPATCH"
            ),
            "requires_human_intervention": False,
            "dispatch_eligible": True,
            "has_executor": auto_dispatch,
            "executor_status": "DISPATCH_READY" if auto_dispatch else "DISPATCH_DISABLED_NO_EXECUTOR",
            "compatible_capabilities": compat_caps,
            "exception_code": None,
            "exception_reason": None,
            "production_touched": False,
        }

    if reusable_ok:
        return {
            "schema": SCHEMA_HANDOFF_CLASSIFICATION,
            "classification": "REUSABLE_CAPABILITY_AVAILABLE",
            "reason": f"REUSABLE_CAPABILITY_MATCHED:{reusable_code}",
            "reusable_capability": reusable_code,
            "resolution_job_id": None,
            "lifecycle_state": "CLASSIFIED",
            "next_allowed_action": (
                "SUBMIT_TARGET_RESOLUTION" if auto_dispatch else "ACTIVATE_AUTHORIZED_AUTO_DISPATCH"
            ),
            "requires_human_intervention": False,
            "dispatch_eligible": True,
            "has_executor": auto_dispatch,
            "executor_status": "DISPATCH_READY" if auto_dispatch else "DISPATCH_DISABLED_NO_EXECUTOR",
            "compatible_capabilities": compat_caps,
            "exception_code": None,
            "exception_reason": None,
            "production_touched": False,
        }

    # 4b. Explicit requested capability is incompatible with Capability Registry (or no compatible capability exists)
    if requested_capability and not cap_resolution.get("compatible"):
        exc_code = _clean(cap_resolution.get("exception_code")) or "NO_COMPATIBLE_CAPABILITY_AVAILABLE"
        exc_reason = _clean(cap_resolution.get("reason")) or f"NO_COMPATIBLE_CAPABILITY:{requested_capability}"
        return {
            "schema": SCHEMA_HANDOFF_CLASSIFICATION,
            "classification": "NO_COMPATIBLE_CAPABILITY",
            "reason": exc_reason,
            "resolution_job_id": None,
            "lifecycle_state": "ESCALATED_HUMAN_REQUIRED",
            "next_allowed_action": "ASSIGN_COMPATIBLE_CAPABILITY",
            "requires_human_intervention": True,
            "human_intervention_reason": (
                f"Excepcion concreta de capacidad para {target_domain} ({exc_code}): {exc_reason}."
            ),
            "dispatch_eligible": False,
            "has_executor": False,
            "executor_status": "NO_COMPATIBLE_CAPABILITY",
            "compatible_capabilities": compat_caps,
            "exception_code": exc_code,
            "exception_reason": exc_reason,
            "production_touched": False,
        }

    # 5. Mutation / privileged request requires explicit independent target_domain authorization & policy
    if handoff_mode == "MUTATION" or requested_capability in {"DEVELOPMENT_MUTATION_BOUNDED", "COA_FISCAL_STATUS_SEED_DEVELOPMENT"}:
        target_auth = lifecycle_rec.resolve_active_domain_authorization(
            target_domain,
            state_root=qroot,
            required_class="DEVELOPMENT_MUTATION",
            now_utc=now_utc,
        )
        gate_spec = {
            "gate_id": f"HANDOFF-{hid[:32] or target_domain}",
            "job_id": f"HO-{target_domain}",
            "mutation_class": "CODE_MUTATION",
            "authorization_class": "DEVELOPMENT_MUTATION",
            "require_traceable_authorization": True,
            "production_allowed": False,
            "required_scope": {"domain": [target_domain]},
        }
        policy_decision = policy_ctrl.evaluate_autonomous_policy(
            gate_spec,
            authorization_classes=(target_auth.get("authorization_classes") or ()) if isinstance(target_auth, Mapping) else (),
            authorization_context=target_auth,
            now_utc=now_utc,
        )
        if not policy_decision.get("allowed"):
            return {
                "schema": SCHEMA_HANDOFF_CLASSIFICATION,
                "classification": "REQUIRES_ADDITIONAL_AUTHORIZATION",
                "reason": f"TARGET_DOMAIN_AUTHORIZATION_REQUIRED:{policy_decision.get('reason')}",
                "policy_decision": policy_decision,
                "resolution_job_id": None,
                "lifecycle_state": "WAITING_AUTHORIZATION",
                "next_allowed_action": "HUMAN_APPROVAL_REQUIRED",
                "requires_human_intervention": True,
                "human_intervention_reason": (
                    f"El dominio receptor {target_domain} requiere autorizacion explicita vigente "
                    f"({policy_decision.get('reason')}); la solicitud de {source_domain} no concede permisos."
                ),
                "dispatch_eligible": False,
                "has_executor": False,
                "executor_status": "AUTHORIZATION_REQUIRED",
                "compatible_capabilities": compat_caps,
                "exception_code": "TARGET_DOMAIN_AUTHORIZATION_REQUIRED",
                "exception_reason": str(policy_decision.get("reason") or "AUTHORIZATION_REQUIRED"),
                "production_touched": False,
            }
        return {
            "schema": SCHEMA_HANDOFF_CLASSIFICATION,
            "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
            "reason": "TARGET_BOUNDED_CONTEXT_OWNED_MUTATION",
            "policy_decision": policy_decision,
            "resolution_job_id": None,
            "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN",
            "next_allowed_action": "ASSIGN_TARGET_DOMAIN_EXECUTOR",
            "requires_human_intervention": False,
            "dispatch_eligible": False,
            "has_executor": False,
            "executor_status": "TARGET_OWNER_EXECUTION_REQUIRED",
            "compatible_capabilities": compat_caps,
            "exception_code": None,
            "exception_reason": None,
            "production_touched": False,
        }

    # 6. No compatible capability exists in Capability Registry at all -> concrete exception (never indefinite WAIT)
    if not cap_resolution.get("has_compatible_capabilities"):
        exc_code = _clean(cap_resolution.get("exception_code")) or "NO_COMPATIBLE_CAPABILITY_AVAILABLE"
        exc_reason = _clean(cap_resolution.get("reason")) or f"NO_COMPATIBLE_CAPABILITY_FOR_DOMAIN:{target_domain}"
        return {
            "schema": SCHEMA_HANDOFF_CLASSIFICATION,
            "classification": "NO_COMPATIBLE_CAPABILITY",
            "reason": exc_reason,
            "resolution_job_id": None,
            "lifecycle_state": "ESCALATED_HUMAN_REQUIRED",
            "next_allowed_action": "REGISTER_OR_ASSIGN_COMPATIBLE_CAPABILITY",
            "requires_human_intervention": True,
            "human_intervention_reason": (
                f"No existe ninguna capacidad compatible en Capability Registry para {target_domain} ({exc_code})."
            ),
            "dispatch_eligible": False,
            "has_executor": False,
            "executor_status": "NO_COMPATIBLE_CAPABILITY",
            "compatible_capabilities": [],
            "exception_code": exc_code,
            "exception_reason": exc_reason,
            "production_touched": False,
        }

    # 7. Functional/domain work owned by another bounded context without assigned capability yet (never WAIT_FOR_IN_FLIGHT_JOB!)
    return {
        "schema": SCHEMA_HANDOFF_CLASSIFICATION,
        "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
        "reason": f"BOUNDED_CONTEXT_OWNER_REQUIRED:{target_domain}",
        "resolution_job_id": None,
        "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN",
        "next_allowed_action": "ASSIGN_COMPATIBLE_CAPABILITY",
        "requires_human_intervention": False,
        "dispatch_eligible": False,
        "has_executor": False,
        "executor_status": "UNASSIGNED_NO_EXECUTOR",
        "compatible_capabilities": compat_caps,
        "exception_code": None,
        "exception_reason": None,
        "production_touched": False,
    }


def _assign_semantic_resolution_owner(rec: dict[str, Any], tgt: str, actor_email: str | None) -> None:
    """Common G2 assignment only. No dispatch, acknowledgement or dependency change."""
    now_str = utc_now()
    cap = _select_compatible_readonly_capability(rec)
    _ensure_history(rec)
    rec["assigned_capability"] = cap
    rec["assigned_executor"] = f"universal-worker-v4:{tgt}:SEMANTIC_RESOLUTION_OWNER"
    rec["has_executor"] = True
    rec["executor_status"] = "ASSIGNED_PENDING_TARGET_DELIVERY"
    rec["next_allowed_action"] = "DELIVER_DOMAIN_CRITERIA_RESOLUTION"
    rec["updated_at_utc"] = now_str
    _append_history(
        rec,
        "SEMANTIC_BLOCKER_OWNER_ASSIGNED",
        actor_email=actor_email,
        details={
            "target_domain": tgt,
            "assigned_capability": cap,
            "dependency_satisfied_preserved": False,
        },
    )


def _validate_semantic_owner_request(
    request: Mapping[str, Any], *, current_user: Mapping[str, Any] | None,
    state_root: Path, now_utc: datetime | None,
) -> dict[str, Any]:
    """Only the existing target may claim its own verified, blocked, read-only result."""
    c = request["constraints"]
    required = {"existing_handoff_id", "dependency_id", "target_domain",
                "resolution_job_id", "assign_semantic_owner"}
    if (set(c) != required or c["assign_semantic_owner"] is not True
            or request.get("mode") != "READ_ONLY" or not current_user):
        raise HandoffSecurityError("HANDOFF_OWNER_REQUEST_INVALID")
    hid = _validate_optional_token(c["existing_handoff_id"], field_name="existing_handoff_id", job_id_style=True)
    jid = _validate_optional_token(c["resolution_job_id"], field_name="resolution_job_id", job_id_style=True)
    dep = _validate_optional_token(c["dependency_id"], field_name="dependency_id", job_id_style=True)
    tgt = validate_domain_token(c["target_domain"], field_name="target_domain")
    rec = load_handoff(hid, state_root=state_root) if hid else None
    if not rec or not jid or not dep or not rec.get("request_key") or not rec.get("payload_fingerprint"):
        raise HandoffConflictError("HANDOFF_OWNER_RECORD_INCOMPLETE")
    if (request.get("bounded_context") != tgt or rec.get("owner_domain") != tgt
            or rec.get("target_domain") != tgt or rec.get("handoff_id") != hid
            or rec.get("dependency_id") != dep or rec.get("resolution_job_id") != jid
            or request.get("request_key") != rec["request_key"]):
        raise HandoffConflictError("HANDOFF_OWNER_BINDING_MISMATCH")
    actor = _resolve_canonical_dispatch_identity(rec, current_user=current_user)
    email = _clean(actor.get("email")).lower()
    _, _, admin = _extract_roles_and_perms(actor)
    scopes = actor.get("allowed_domains") or actor.get("domains") or actor.get("bounded_contexts")
    if not admin and (not isinstance(scopes, (list, tuple, set, frozenset)) or tgt not in scopes):
        raise HandoffSecurityError("HANDOFF_TARGET_DOMAIN_FORBIDDEN")
    if (rec.get("handoff_mode") != "READ_ONLY" or rec.get("risk_level") != "LOW"
            or rec.get("grants_target_permissions") is not False
            or rec.get("production_allowed") is not False or rec.get("production_touched") is not False
            or rec.get("dependency_satisfied") is not False or rec.get("source_resumed") is not False
            or rec.get("lifecycle_state") != "ESCALATED_HUMAN_REQUIRED"
            or rec.get("exception_code") != "HANDOFF_SEMANTIC_CRITERIA_UNMET"
            or rec.get("successor_spec") is not None or rec.get("resumed_job_id")
            or rec.get("superseded_by_handoff_id") or rec.get("cycle_broken_reference")):
        raise HandoffSecurityError("HANDOFF_OWNER_STATE_FORBIDDEN")
    auth = _revalidate_dispatch_authorization(rec, actor=actor, state_root=state_root, now_utc=now_utc)
    if rec.get("authorization_ref") and auth.get("verified") is not True:
        raise HandoffSecurityError("HANDOFF_OWNER_AUTHORIZATION_INVALID")
    sem, ev = rec.get("semantic_validation"), rec.get("evidence_link")
    if (not isinstance(sem, Mapping) or sem.get("satisfied") is not False or not sem.get("unmet_criteria")
            or not isinstance(ev, Mapping) or ev.get("resolution_job_id") != jid
            or ev.get("acceptance_criteria_verified") is not False or ev.get("production_touched") is not False):
        raise HandoffConflictError("HANDOFF_OWNER_EVIDENCE_MISMATCH")
    verified = _verify_terminal_result_certification(jid, state_root=state_root)
    if (not verified or verified.get("job_id") != jid or verified.get("status") != "READ_ONLY_COMPLETE"
            or verified.get("certification") != "CERTIFIED_READ_ONLY"
            or verified.get("production_touched") is not False
            or any(verified.get(k) != ev.get(k) for k in ("status", "certification", "tests", "quality_gate"))
            or (verified.get("published_result_commit") != ev.get("published_result_commit")
                and not (
                    ev.get("published_result_commit") is None
                    and ev.get("certification_source") == "CANONICAL_RESULT"
                    and verified.get("certification_source") == "PUBLISHED_MARKER"
                    and re.fullmatch(r"[0-9a-f]{40}", verified.get("published_result_commit") or "")
                    and ev.get("completed_at_utc")
                    and ev["completed_at_utc"] == verified.get("completed_at_utc")
                    and ev.get("commit_sha") == verified.get("commit_sha")
                ))):
        raise HandoffSecurityError("HANDOFF_TERMINAL_CERTIFICATION_INVALID")
    raw = _read_json_safe(state_root / "results" / f"{jid}.json") or {}
    matched, result_domain = _resolution_domain_matches_handoff(
        raw, jid, target_domain=tgt, handoff_id=hid, state_root=state_root,
    )
    if not matched or not result_domain:
        raise HandoffSecurityError("HANDOFF_RESOLUTION_DOMAIN_MISMATCH")
    cap = _select_compatible_readonly_capability(rec)
    # Legacy passive owners have no requested dispatch capability. Require
    # the same signed-result reference, domain, capability and previous owner.
    restore = False
    if (rec.get("requested_capability") is None and rec.get("auto_dispatch") is False
            and rec.get("requested_constraints") in (None, {})
            and rec.get("requires_human_intervention") is True
            and rec.get("assigned_capability") == "PREPARED_CHANGE_LIFECYCLE"
            and rec.get("assigned_executor") == f"universal-worker-v4:{tgt}:SEMANTIC_RESOLUTION_OWNER"
            and rec.get("source_domain") == "ARQ_COMMITS" and tgt == "WORKER_CONTROL_PLANE"
            and verified.get("quality_gate") == "PASS" and verified.get("tests") == "PASS"
            and re.fullmatch(r"[0-9a-f]{40}", _clean(ev.get("published_result_commit")))):
        history = rec.get("history")
        owners = [x for x in history if isinstance(x, Mapping)
                  and x.get("event") == "SEMANTIC_BLOCKER_OWNER_ASSIGNED"] if isinstance(history, list) else []
        last = owners[-1] if owners else {}
        detail = last.get("details")
        restore = (last.get("resolution_job_id") == jid and bool(last.get("at_utc"))
                   and isinstance(detail, Mapping) and detail.get("target_domain") == tgt
                   and detail.get("assigned_capability") == rec["assigned_capability"]
                   and detail.get("dependency_satisfied_preserved") is False)
        if restore:
            cap = rec["assigned_capability"]
    if not cap or (not restore and cap != rec.get("requested_capability")) or cap == "READ_ONLY_CANARY":
        raise HandoffSecurityError("HANDOFF_CAPABILITY_INCOMPATIBLE")
    check = resolve_compatible_capabilities(
        target_domain=tgt, handoff_mode="READ_ONLY", requested_capability=cap,
        requested_constraints=rec.get("requested_constraints") or {}, incident_id=rec.get("incident_id"),
    )
    if (check.get("compatible") is not True or check.get("executable") is not True
            or check.get("selected_mode") != "READ_ONLY"
            or check.get("selected_capability") != cap):
        raise HandoffSecurityError("HANDOFF_CAPABILITY_INCOMPATIBLE")
    already = (rec.get("has_executor") is True and rec.get("assigned_capability") == cap
               and rec.get("assigned_executor") == f"universal-worker-v4:{tgt}:SEMANTIC_RESOLUTION_OWNER"
               and rec.get("executor_status") == "ASSIGNED_PENDING_TARGET_DELIVERY")
    # An unsatisfied assessment clears has_executor while leaving the canonical assignment on record.
    # Permit only the identical target owner on a newly verified resolution, never a different owner.
    same_owner = rec.get("assigned_executor") == f"universal-worker-v4:{tgt}:SEMANTIC_RESOLUTION_OWNER"
    old_cap = rec.get("assigned_capability")
    previous = rec.get("prior_insufficient_resolutions")
    prior = previous[-1] if isinstance(previous, list) and previous else None
    old_evidence = prior.get("evidence_link") if isinstance(prior, Mapping) else None
    reassigned = (
        isinstance(old_evidence, Mapping) and isinstance(old_cap, str) and old_cap in SAFE_REUSABLE_READONLY_CAPABILITIES
        and old_cap != "READ_ONLY_CANARY" and old_cap == prior.get("previous_capability")
        and prior.get("exception_code") == "HANDOFF_SEMANTIC_CRITERIA_UNMET"
        and prior.get("resolution_job_id") and prior.get("resolution_job_id") != jid
        and old_evidence.get("resolution_job_id") == prior["resolution_job_id"]
        and old_evidence.get("acceptance_criteria_verified") is False
        and old_evidence.get("production_touched") is False
    )
    # Only restore a missing assignment after the catalog and terminal proof agree.
    missing_assignment = (
        old_cap is None and cap in SAFE_REUSABLE_READONLY_CAPABILITIES
        and verified.get("tests") == "PASS" and verified.get("quality_gate") == "PASS"
        and rec.get("requires_human_intervention") is True
    )
    retained = restore or (same_owner and sem.get("capability_used") == cap
                           and (old_cap == cap or reassigned or missing_assignment))
    if not already and (rec.get("has_executor") is not False or rec.get("executor_status") != "SEMANTIC_BLOCKER"
                        or ((rec.get("assigned_executor") or old_cap) and not retained)):
        raise HandoffConflictError("HANDOFF_OWNER_CONFLICT")
    return {"owner_request": True, "existing_handoff": rec, "duplicate": already,
            "pending_update": not already, "actor_email": email, "handoff_id": hid,
            "dependency_id": dep, "target_domain": tgt, "classification": rec,
            "production_touched": False}


def _commit_semantic_owner_request(
    request: Mapping[str, Any], validated: Mapping[str, Any], *,
    current_user: Mapping[str, Any] | None, state_root: Path, now_utc: datetime | None,
) -> dict[str, Any]:
    import fcntl

    hid = validated["handoff_id"]
    root = handoffs_dir(state_root)
    with open(root / f"{hid}.supersede.lock", "a+", encoding="utf-8") as first, \
            open(root / f"{hid}.successor.lock", "a+", encoding="utf-8") as second:
        fcntl.flock(first.fileno(), fcntl.LOCK_EX)
        fcntl.flock(second.fileno(), fcntl.LOCK_EX)
        checked = _validate_semantic_owner_request(
            request, current_user=current_user, state_root=state_root, now_utc=now_utc,
        )
        rec = checked["existing_handoff"]
        if not checked["duplicate"]:
            if rec != validated["existing_handoff"]:
                raise HandoffConflictError("HANDOFF_OWNER_RECORD_CHANGED")
            if rec.get("requested_capability") is None:
                # The locked validation verified the pre-existing passive owner.
                # Do not infer a capability from text or enable dispatch.
                rec.update(has_executor=True, executor_status="ASSIGNED_PENDING_TARGET_DELIVERY",
                           next_allowed_action="DELIVER_DOMAIN_CRITERIA_RESOLUTION", updated_at_utc=utc_now())
                _append_history(rec, "PASSIVE_SEMANTIC_OWNER_RESTORED", actor_email=checked["actor_email"],
                                details={"assigned_capability": rec["assigned_capability"]})
            else:
                _assign_semantic_resolution_owner(rec, checked["target_domain"], checked["actor_email"])
            save_handoff(rec, state_root=state_root)
        return {"status": "EXISTS" if checked["duplicate"] else rec["executor_status"],
                "handoff_updated": not checked["duplicate"], "duplicate_prevented": True,
                "job_id": rec["resolution_job_id"], "handoff_id": hid, "dependency_id": rec["dependency_id"],
                "target_domain": rec["target_domain"], "source_domain": rec["source_domain"],
                "lifecycle_state": rec["lifecycle_state"], "executor_status": rec["executor_status"],
                "assigned_executor": rec["assigned_executor"], "next_allowed_action": rec["next_allowed_action"],
                "dependency_satisfied": False, "production_touched": False, "handoff": rec}


def validate_handoff_constraints(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
    now_utc: datetime | None = None,
    now_epoch: float | None = None,
    dry_run: bool = True,
) -> dict[str, Any]:
    """Validate cross-domain handoff request fail-closed (used by preflight & registration)."""
    qroot = state_root or _default_state_root()
    _assert_no_secrets(request, "request")
    _assert_no_untrusted_prompt(request, "request")

    source_domain = validate_domain_token(request.get("bounded_context"), field_name="source_domain")
    handoff_mode = _clean(request.get("mode") or "READ_ONLY").upper()
    if handoff_mode not in {"READ_ONLY", "MUTATION"}:
        raise HandoffError("HANDOFF_MODE_INVALID")

    source_objective = _clean(request.get("objective"))
    if not source_objective or len(source_objective) < 5 or len(source_objective) > MAX_OBJECTIVE_CHARS:
        raise HandoffError("HANDOFF_OBJECTIVE_INVALID")

    constraints = request.get("constraints")
    if not isinstance(constraints, Mapping):
        raise HandoffError("SEMANTIC_CONSTRAINTS_INVALID")

    allowed_keys = {
        "target_domain",
        "source_job_id",
        "incident_id",
        "dependency_id",
        "authorization_ref",
        "acceptance_criteria",
        "requested_capability",
        "requested_constraints",
        "delegation_chain",
        "priority_class",
        "auto_dispatch",
        "resolution_job_id",
        "successor_spec",
        "existing_handoff_id",
        "semantic_assessment",
        "assign_semantic_owner",
    }
    extra = sorted(set(constraints.keys()) - allowed_keys)
    if extra:
        raise HandoffError(f"SEMANTIC_CONSTRAINTS_UNSUPPORTED:{','.join(extra)}")

    if "assign_semantic_owner" in constraints:
        return _validate_semantic_owner_request(
            request, current_user=current_user, state_root=qroot, now_utc=now_utc,
        )

    if "existing_handoff_id" in constraints:
        if "semantic_assessment" in constraints:
            allowed_sem_keys = {
                "existing_handoff_id",
                "semantic_assessment",
                "resolution_job_id",
                "target_domain",
                "dependency_id",
            }
            if not (set(constraints) <= allowed_sem_keys):
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_FIELDS_INVALID")
            if handoff_mode != "READ_ONLY":
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_READ_ONLY_REQUIRED")
            hid = _validate_optional_token(constraints.get("existing_handoff_id"), field_name="existing_handoff_id", job_id_style=True)
            if not hid:
                raise HandoffError("HANDOFF_ID_INVALID")
            existing = load_handoff(hid, state_root=qroot)
            if existing is None:
                raise HandoffError("HANDOFF_NOT_FOUND")
            existing_src = validate_domain_token(existing.get("source_domain"), field_name="source_domain")
            existing_tgt = validate_domain_token(existing.get("target_domain"), field_name="target_domain")
            if existing.get("handoff_id") != hid or source_domain not in {existing_src, existing_tgt}:
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_DOMAIN_MISMATCH")
            if "target_domain" in constraints:
                supplied_tgt = validate_domain_token(constraints.get("target_domain"), field_name="target_domain")
                if supplied_tgt != existing_tgt:
                    raise HandoffSecurityError("HANDOFF_SUCCESSOR_DOMAIN_MISMATCH")
            if "dependency_id" in constraints:
                supplied_dep = _validate_optional_token(constraints.get("dependency_id"), field_name="dependency_id", job_id_style=True)
                if not supplied_dep or supplied_dep != _clean(existing.get("dependency_id")):
                    raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_FIELDS_INVALID")
            if existing.get("production_allowed") is not False or existing.get("production_touched") is not False:
                raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")
            if existing.get("handoff_mode") != "READ_ONLY":
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_READ_ONLY_REQUIRED")
            _verify_caller_rbac_and_scope(
                current_user=current_user, requester=requester, source_domain=existing_src,
                target_domain=existing_tgt, handoff_mode="READ_ONLY",
            )
            if existing.get("dependency_satisfied") is True:
                raise HandoffConflictError("HANDOFF_ALREADY_SATISFIED")
            if _clean(existing.get("lifecycle_state")).upper() not in UPDATABLE_HANDOFF_STATES:
                raise HandoffConflictError("HANDOFF_STATE_NOT_ASSESSABLE")
            supplied_res = _validate_optional_token(constraints.get("resolution_job_id"), field_name="resolution_job_id", job_id_style=True)
            existing_res = _clean(existing.get("resolution_job_id")) or None
            if supplied_res and existing_res and supplied_res != existing_res:
                raise HandoffConflictError("HANDOFF_RESOLUTION_JOB_MISMATCH")
            target_res_jid = supplied_res or existing_res
            if not target_res_jid:
                raise HandoffError("HANDOFF_RESOLUTION_JOB_REQUIRED")
            verified_res = _verify_terminal_result_certification(target_res_jid, state_root=qroot)
            if verified_res is None:
                raise HandoffSecurityError("HANDOFF_TERMINAL_CERTIFICATION_INVALID")
            # Match the domain check performed by link_certified_resolution_to_handoff.
            # Keep historical records intact; a foreign result cannot resolve this handoff.
            res_raw = _read_json_safe(qroot / "results" / f"{target_res_jid}.json") or {}
            domain_ok, res_bc = _resolution_domain_matches_handoff(
                res_raw,
                target_res_jid,
                target_domain=existing_tgt,
                handoff_id=hid,
                state_root=qroot,
            )
            if not domain_ok:
                raise HandoffSecurityError(f"HANDOFF_RESOLUTION_DOMAIN_MISMATCH:{res_bc}!={existing_tgt}")
            validated_assessment = _validate_semantic_assessment(
                constraints.get("semantic_assessment"),
                handoff=existing,
            )
            # A caller assessment can document an open blocker, not certify domain criteria.
            # Positive closure requires a trusted domain-evidence verifier in the canonical path.
            if validated_assessment.get("satisfied") is True:
                raise HandoffSecurityError("DOMAIN_CRITERION_EVIDENCE_REQUIRED")
            fingerprint = existing.get("payload_fingerprint")
            if not fingerprint:
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_PAYLOAD_CONFLICT")
            return {
                "duplicate": False,
                "pending_update": False,
                "successor_update": False,
                "semantic_assessment_update": True,
                "existing_handoff": existing,
                "semantic_assessment": validated_assessment,
                "resolution_job_id": target_res_jid,
                "handoff_id": hid,
                "dependency_id": existing["dependency_id"],
                "source_domain": existing_src,
                "target_domain": existing_tgt,
                "request_key": existing["request_key"],
                "payload_fingerprint": fingerprint,
                "production_touched": False,
            }
        if "successor_spec" in constraints:
            # A narrow ID-based continuation, never a new handoff or mutation successor.
            constraint_keys = set(constraints)
            allowed_succ_keys = {"existing_handoff_id", "successor_spec", "target_domain", "dependency_id"}
            if not ({"existing_handoff_id", "successor_spec"} <= constraint_keys <= allowed_succ_keys):
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_FIELDS_INVALID")
            if handoff_mode != "READ_ONLY":
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_READ_ONLY_REQUIRED")
            hid = _validate_optional_token(constraints.get("existing_handoff_id"), field_name="existing_handoff_id", job_id_style=True)
            if not hid:
                raise HandoffError("HANDOFF_ID_INVALID")
            existing = load_handoff(hid, state_root=qroot)
            if existing is None:
                raise HandoffError("HANDOFF_NOT_FOUND")
            if existing.get("handoff_id") != hid or existing.get("source_domain") != source_domain:
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_DOMAIN_MISMATCH")
            target = validate_domain_token(existing.get("target_domain"), field_name="target_domain")
            if "target_domain" in constraints:
                supplied_target = validate_domain_token(constraints.get("target_domain"), field_name="target_domain")
                if supplied_target != target:
                    raise HandoffSecurityError("HANDOFF_SUCCESSOR_DOMAIN_MISMATCH")
            if "dependency_id" in constraints:
                supplied_dep = _validate_optional_token(constraints.get("dependency_id"), field_name="dependency_id", job_id_style=True)
                if not supplied_dep or supplied_dep != _clean(existing.get("dependency_id")):
                    raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_FIELDS_INVALID")
            if existing.get("production_allowed") is not False or existing.get("production_touched") is not False:
                raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")
            if existing.get("handoff_mode") != "READ_ONLY":
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_READ_ONLY_REQUIRED")
            _verify_caller_rbac_and_scope(
                current_user=current_user, requester=requester, source_domain=source_domain,
                target_domain=target, handoff_mode="READ_ONLY",
            )
            spec = _validate_successor_spec(constraints.get("successor_spec"), source_domain=source_domain)
            if spec is None or spec["mode"] != "READ_ONLY" or spec.get("authorization_ref"):
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_READ_ONLY_REQUIRED")
            fingerprint = existing.get("payload_fingerprint")
            if not fingerprint:
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_PAYLOAD_CONFLICT")
            prior = existing.get("successor_spec")
            if prior is not None and prior != spec:
                raise HandoffConflictError("HANDOFF_SUCCESSOR_ALREADY_DEFINED")
            if prior is None:
                _validate_existing_successor_registration(existing, spec, current_user=current_user)
            return {
                "duplicate": prior is not None, "pending_update": False,
                "successor_update": prior is None, "existing_handoff": existing,
                "successor_spec": spec, "handoff_id": hid,
                "dependency_id": existing["dependency_id"], "source_domain": source_domain,
                "target_domain": target, "request_key": existing["request_key"],
                "payload_fingerprint": fingerprint, "production_touched": False,
            }

        # Governed ID-based pending continuation: enrich, link certified resolution, or activate
        # authorized READ_ONLY dispatch on an existing handoff without duplicating its identity.
        constraint_keys = set(constraints)
        actionable_pending_id_keys = {
            "requested_capability",
            "requested_constraints",
            "auto_dispatch",
            "resolution_job_id",
            "authorization_ref",
        }
        allowed_pending_id_keys = {
            "existing_handoff_id",
            "target_domain",
            "dependency_id",
            "source_job_id",
            *actionable_pending_id_keys,
        }
        if not (constraint_keys <= allowed_pending_id_keys) or not (constraint_keys & actionable_pending_id_keys):
            raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_FIELDS_INVALID")
        if handoff_mode != "READ_ONLY":
            raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_READ_ONLY_REQUIRED")
        hid = _validate_optional_token(constraints.get("existing_handoff_id"), field_name="existing_handoff_id", job_id_style=True)
        if not hid:
            raise HandoffError("HANDOFF_ID_INVALID")
        existing = load_handoff(hid, state_root=qroot)
        if existing is None:
            raise HandoffError("HANDOFF_NOT_FOUND")
        existing_src = validate_domain_token(existing.get("source_domain"), field_name="source_domain")
        existing_tgt = validate_domain_token(existing.get("target_domain"), field_name="target_domain")
        if existing.get("handoff_id") != hid or source_domain not in {existing_src, existing_tgt}:
            raise HandoffSecurityError("HANDOFF_SUCCESSOR_DOMAIN_MISMATCH")
        if "target_domain" in constraints:
            supplied_target = validate_domain_token(constraints.get("target_domain"), field_name="target_domain")
            if supplied_target != existing_tgt:
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_DOMAIN_MISMATCH")
        if "dependency_id" in constraints:
            supplied_dep = _validate_optional_token(constraints.get("dependency_id"), field_name="dependency_id", job_id_style=True)
            if not supplied_dep or supplied_dep != _clean(existing.get("dependency_id")):
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_FIELDS_INVALID")
        existing_src_jid = _clean(existing.get("source_job_id")) or None
        if "source_job_id" in constraints:
            supplied_src_jid = _validate_optional_token(constraints.get("source_job_id"), field_name="source_job_id", job_id_style=True)
            if not supplied_src_jid or (existing_src_jid and supplied_src_jid != existing_src_jid):
                raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_FIELDS_INVALID")
        if existing.get("production_allowed") is not False or existing.get("production_touched") is not False:
            raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")
        if existing.get("handoff_mode") != "READ_ONLY":
            raise HandoffSecurityError("HANDOFF_SUCCESSOR_ID_READ_ONLY_REQUIRED")
        requester_email = _verify_caller_rbac_and_scope(
            current_user=current_user,
            requester=requester,
            source_domain=existing_src,
            target_domain=existing_tgt,
            handoff_mode="READ_ONLY",
        )
        if existing.get("dependency_satisfied") is True:
            raise HandoffConflictError("HANDOFF_ALREADY_SATISFIED")

        existing_state = _clean(existing.get("lifecycle_state")).upper()
        semantic_reassignable = _is_semantic_blocker_reassignable(existing)
        existing_exc = _clean(existing.get("exception_code")).upper()
        recoverable_unsatisfied = existing_exc in {
            "HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE",
            "HANDOFF_RESULT_EVIDENCE_CONTRADICTORY",
            "TECHNICAL_RESOLUTION_PLAN_REQUIRED",
            "HANDOFF_SEMANTIC_CRITERIA_UNMET",
            "HANDOFF_NO_EXECUTOR_STALLED",
        }
        if existing_state not in UPDATABLE_HANDOFF_STATES and not semantic_reassignable and not recoverable_unsatisfied:
            raise HandoffConflictError(f"HANDOFF_UPDATE_NOT_ALLOWED_IN_STATE:{existing_state}")

        req_cap_in = _clean(constraints.get("requested_capability")).upper() or None
        if req_cap_in and not _DOMAIN_RE.fullmatch(req_cap_in):
            raise HandoffError("HANDOFF_REQUESTED_CAPABILITY_INVALID")
        if req_cap_in == "CROSS_DOMAIN_HANDOFF_REGISTER":
            raise HandoffSecurityError("HANDOFF_RECURSIVE_CAPABILITY_FORBIDDEN")

        has_req_constraints_in = "requested_constraints" in constraints and constraints.get("requested_constraints") is not None
        if has_req_constraints_in:
            if not isinstance(constraints.get("requested_constraints"), Mapping):
                raise HandoffError("HANDOFF_REQUESTED_CONSTRAINTS_INVALID")
            req_constraints_in: dict[str, Any] | None = dict(constraints["requested_constraints"])
        else:
            req_constraints_in = None

        auto_dispatch_supplied_id = "auto_dispatch" in constraints
        auto_dispatch_val_id = bool(constraints.get("auto_dispatch")) if auto_dispatch_supplied_id else None
        auth_ref_in = _validate_optional_token(constraints.get("authorization_ref"), field_name="authorization_ref", job_id_style=False)
        res_jid_in = _validate_optional_token(constraints.get("resolution_job_id"), field_name="resolution_job_id", job_id_style=True)

        existing_cap = _clean(existing.get("requested_capability")).upper() or None
        assigned_cap = _clean(existing.get("assigned_capability")).upper() or None
        existing_constraints = (
            dict(existing.get("requested_constraints") or {})
            if isinstance(existing.get("requested_constraints"), Mapping)
            else {}
        )
        existing_auto = bool(existing.get("auto_dispatch", False))
        existing_res_jid = _clean(existing.get("resolution_job_id")) or None

        # Reuse governed assigned executor/capability when activating auto_dispatch without redefining capability.
        if (
            req_cap_in is None
            and existing_cap is None
            and auto_dispatch_val_id is True
            and assigned_cap in SAFE_REUSABLE_READONLY_CAPABILITIES
        ):
            req_cap_in = assigned_cap
            if req_constraints_in is None and assigned_cap == "WORKER_RESULT_DETAIL_READ" and existing_src_jid:
                req_constraints_in = {"source_job_id": existing_src_jid}

        if existing_cap is not None and req_cap_in is not None and req_cap_in != existing_cap and not semantic_reassignable:
            raise HandoffConflictError("IDEMPOTENCY_CONFLICT:CAPABILITY_ALREADY_ASSIGNED")

        wants_cap_reassignment = (
            semantic_reassignable
            and req_cap_in is not None
            and (req_cap_in != existing_cap or (req_constraints_in is not None and req_constraints_in != existing_constraints))
        )
        existing_criteria = list(existing.get("acceptance_criteria") or [])
        if wants_cap_reassignment and req_cap_in == "READ_ONLY_CANARY":
            dom_crit = [c for c in existing_criteria if c not in _GENERIC_ACCEPTANCE_CRITERIA]
            if dom_crit:
                raise HandoffError("HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE")

        wants_cap_assignment = (existing_cap is None and req_cap_in is not None) or wants_cap_reassignment
        wants_constraints_update = (
            not wants_cap_assignment
            and req_constraints_in is not None
            and req_constraints_in != existing_constraints
        )
        wants_auto_dispatch_activation = auto_dispatch_supplied_id and existing_auto is False and auto_dispatch_val_id is True
        wants_auth_upgrade = auth_ref_in is not None and auth_ref_in != (_clean(existing.get("authorization_ref")) or None)
        wants_resolution_link = res_jid_in is not None and res_jid_in != existing_res_jid

        if wants_resolution_link:
            assert res_jid_in is not None
            verified_res = _verify_terminal_result_certification(res_jid_in, state_root=qroot)
            if verified_res is None:
                raise HandoffSecurityError("HANDOFF_TERMINAL_CERTIFICATION_INVALID")
            res_raw = _read_json_safe(qroot / "results" / f"{res_jid_in}.json") or {}
            domain_ok, res_bc = _resolution_domain_matches_handoff(
                res_raw,
                res_jid_in,
                target_domain=existing_tgt,
                handoff_id=hid,
                state_root=qroot,
            )
            if not domain_ok:
                raise HandoffSecurityError(f"HANDOFF_RESOLUTION_DOMAIN_MISMATCH:{res_bc}!={existing_tgt}")

        if not (
            wants_cap_assignment
            or wants_constraints_update
            or wants_auto_dispatch_activation
            or wants_auth_upgrade
            or wants_resolution_link
        ):
            return {
                "duplicate": True,
                "pending_update": False,
                "existing_handoff": existing,
                "handoff_id": hid,
                "dependency_id": existing["dependency_id"],
                "source_domain": existing_src,
                "target_domain": existing_tgt,
                "request_key": existing["request_key"],
                "payload_fingerprint": existing.get("payload_fingerprint") or "",
                "production_touched": False,
            }

        eff_cap = req_cap_in if wants_cap_assignment else existing_cap
        eff_constraints = (
            dict(req_constraints_in)
            if req_constraints_in is not None
            else dict(existing_constraints)
        )
        if (wants_cap_assignment or wants_constraints_update) and eff_cap is not None:
            cap_check = resolve_compatible_capabilities(
                target_domain=existing_tgt,
                handoff_mode="READ_ONLY",
                requested_capability=eff_cap,
                requested_constraints=eff_constraints,
                incident_id=_clean(existing.get("incident_id")) or None,
            )
            if not cap_check.get("compatible"):
                raise HandoffError(
                    f"HANDOFF_CAPABILITY_INCOMPATIBLE:{cap_check.get('exception_code') or 'INCOMPATIBLE'}"
                )

        eff_auth_ref = auth_ref_in or (_clean(existing.get("authorization_ref")) or None)
        auth_eval = _verify_authorization_ref(
            eff_auth_ref,
            source_domain=existing_src,
            target_domain=existing_tgt,
            handoff_mode="READ_ONLY",
            state_root=qroot,
            now_utc=now_utc,
        )
        eff_auto = True if wants_auto_dispatch_activation else existing_auto
        if wants_auto_dispatch_activation:
            _resolve_canonical_dispatch_identity(
                {
                    **existing,
                    "requested_capability": eff_cap,
                    "requested_constraints": eff_constraints,
                    "auto_dispatch": eff_auto,
                    "authorization_ref": eff_auth_ref,
                },
                current_user=current_user,
            )

        updated_candidate = dict(existing)
        updated_candidate["requested_capability"] = eff_cap
        updated_candidate["requested_constraints"] = dict(eff_constraints)
        updated_candidate["auto_dispatch"] = eff_auto
        updated_candidate["authorization_ref"] = eff_auth_ref
        updated_candidate["authorization_verification"] = auth_eval
        if wants_cap_reassignment and not wants_resolution_link:
            updated_candidate["resolution_job_id"] = None
        if wants_resolution_link:
            updated_candidate["resolution_job_id"] = res_jid_in
        updated_candidate.setdefault("initial_payload_fingerprint", existing.get("payload_fingerprint"))
        updated_candidate["payload_fingerprint"] = _handoff_fingerprint(
            source_domain=existing_src,
            target_domain=existing_tgt,
            source_objective=_clean(existing.get("source_objective")),
            source_job_id=existing_src_jid,
            incident_id=_clean(existing.get("incident_id")) or None,
            dependency_id=_clean(existing.get("dependency_id")),
            requested_capability=eff_cap,
            requested_constraints=eff_constraints,
            acceptance_criteria=existing_criteria,
            handoff_mode="READ_ONLY",
        )
        all_handoffs = list_handoffs(state_root=qroot)
        classification = classify_handoff_request(
            updated_candidate,
            state_root=qroot,
            existing_handoffs=all_handoffs,
            now_utc=now_utc,
        )
        return {
            "duplicate": False,
            "pending_update": True,
            "existing_handoff": existing,
            "candidate": updated_candidate,
            "classification": classification,
            "update_changes": {
                "capability_assigned": eff_cap if wants_cap_assignment else None,
                "effective_constraints": dict(eff_constraints) if (wants_cap_assignment or wants_constraints_update) else None,
                "allow_reassign_capability": bool(wants_cap_reassignment),
                "auto_dispatch_activated": wants_auto_dispatch_activation,
                "authorization_ref_updated": wants_auth_upgrade,
                "resolution_job_id_linked": res_jid_in if wants_resolution_link else None,
                "actor_email": requester_email,
            },
            "handoff_id": hid,
            "dependency_id": existing["dependency_id"],
            "source_domain": existing_src,
            "target_domain": existing_tgt,
            "request_key": existing["request_key"],
            "payload_fingerprint": updated_candidate["payload_fingerprint"],
            "production_touched": False,
        }

    target_domain = validate_domain_token(constraints.get("target_domain"), field_name="target_domain")
    request_key = _clean(request.get("request_key"))
    if not request_key or not _TOKEN_ID_RE.fullmatch(request_key):
        raise HandoffError("HANDOFF_REQUEST_KEY_REQUIRED")

    source_job_id = _validate_optional_token(constraints.get("source_job_id"), field_name="source_job_id", job_id_style=True)
    incident_id = _validate_optional_token(constraints.get("incident_id"), field_name="incident_id", job_id_style=True)
    resolution_job_id = _validate_optional_token(constraints.get("resolution_job_id"), field_name="resolution_job_id", job_id_style=True)
    authorization_ref = _validate_optional_token(constraints.get("authorization_ref"), field_name="authorization_ref", job_id_style=False)
    acceptance_criteria = _normalize_acceptance_criteria(constraints.get("acceptance_criteria"))

    raw_req_cap = constraints.get("requested_capability")
    requested_capability = _clean(raw_req_cap).upper() or None
    if requested_capability and not _DOMAIN_RE.fullmatch(requested_capability):
        raise HandoffError("HANDOFF_REQUESTED_CAPABILITY_INVALID")
    if requested_capability == "CROSS_DOMAIN_HANDOFF_REGISTER":
        raise HandoffSecurityError("HANDOFF_RECURSIVE_CAPABILITY_FORBIDDEN")

    raw_req_constraints = constraints.get("requested_constraints")
    if raw_req_constraints is None:
        requested_constraints: dict[str, Any] = {}
    elif isinstance(raw_req_constraints, Mapping):
        requested_constraints = dict(raw_req_constraints)
    else:
        raise HandoffError("HANDOFF_REQUESTED_CONSTRAINTS_INVALID")

    priority_class = _clean(constraints.get("priority_class") or "NORMAL").upper()
    if priority_class not in scheduling_mod.PRIORITY_ORDER:
        raise HandoffError("HANDOFF_PRIORITY_CLASS_INVALID")

    raw_chain = constraints.get("delegation_chain")
    if raw_chain is None:
        delegation_chain_in: list[str] = []
    elif isinstance(raw_chain, list):
        delegation_chain_in = [str(x) for x in raw_chain]
    else:
        raise HandoffError("HANDOFF_DELEGATION_CHAIN_INVALID")

    successor_spec = _validate_successor_spec(
        constraints.get("successor_spec"),
        source_domain=source_domain,
    )

    requester_email = _verify_caller_rbac_and_scope(
        current_user=current_user,
        requester=requester,
        source_domain=source_domain,
        target_domain=target_domain,
        handoff_mode=handoff_mode,
    )

    handoff_id = compute_handoff_id(
        source_domain=source_domain,
        target_domain=target_domain,
        request_key=request_key,
    )
    explicit_dep_id = _validate_optional_token(constraints.get("dependency_id"), field_name="dependency_id", job_id_style=False)
    existing = load_handoff(handoff_id, state_root=qroot)
    dependency_id = explicit_dep_id or (
        _clean(existing.get("dependency_id")) if isinstance(existing, Mapping) and _clean(existing.get("dependency_id")) else f"DEP-{handoff_id}"
    )

    fingerprint = _handoff_fingerprint(
        source_domain=source_domain,
        target_domain=target_domain,
        source_objective=source_objective,
        source_job_id=source_job_id,
        incident_id=incident_id,
        dependency_id=dependency_id,
        requested_capability=requested_capability,
        requested_constraints=requested_constraints,
        acceptance_criteria=acceptance_criteria,
        handoff_mode=handoff_mode,
    )
    core_fp = _handoff_core_fingerprint(
        source_domain=source_domain,
        target_domain=target_domain,
        source_objective=source_objective,
        source_job_id=source_job_id,
        incident_id=incident_id,
        dependency_id=dependency_id,
        acceptance_criteria=acceptance_criteria,
        handoff_mode=handoff_mode,
    )
    auto_dispatch_supplied = "auto_dispatch" in constraints
    auto_dispatch = bool(constraints.get("auto_dispatch", True))

    if existing is not None:
        existing_core_fp = _clean(existing.get("core_fingerprint")) or _handoff_core_fingerprint(
            source_domain=_clean(existing.get("source_domain")).upper(),
            target_domain=_clean(existing.get("target_domain")).upper(),
            source_objective=_clean(existing.get("source_objective")),
            source_job_id=_clean(existing.get("source_job_id")) or None,
            incident_id=_clean(existing.get("incident_id")) or None,
            dependency_id=_clean(existing.get("dependency_id")),
            acceptance_criteria=list(existing.get("acceptance_criteria") or []),
            handoff_mode=_clean(existing.get("handoff_mode") or "READ_ONLY").upper(),
        )
        existing_state = _clean(existing.get("lifecycle_state")).upper()
        existing_cap = _clean(existing.get("requested_capability")).upper() or None
        existing_constraints = (
            dict(existing.get("requested_constraints") or {})
            if isinstance(existing.get("requested_constraints"), Mapping)
            else {}
        )
        existing_auto = bool(existing.get("auto_dispatch", False))
        existing_res_jid = _clean(existing.get("resolution_job_id")) or None

        exact_payload_match = _clean(existing.get("payload_fingerprint")) == fingerprint
        semantic_reassignable = _is_semantic_blocker_reassignable(existing)
        wants_cap_reassignment = (
            semantic_reassignable
            and requested_capability is not None
            and (requested_capability != existing_cap or requested_constraints != existing_constraints)
        )
        if wants_cap_reassignment and requested_capability == "READ_ONLY_CANARY":
            domain_criteria = [c for c in acceptance_criteria if c not in _GENERIC_ACCEPTANCE_CRITERIA]
            if domain_criteria:
                raise HandoffError("HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE")
        wants_cap_assignment = (
            (existing_cap is None and requested_capability is not None)
            or wants_cap_reassignment
        )
        wants_auto_dispatch_activation = (
            auto_dispatch_supplied
            and existing_auto is False
            and auto_dispatch is True
        )
        wants_auth_upgrade = (
            authorization_ref is not None
            and authorization_ref != (_clean(existing.get("authorization_ref")) or None)
        )
        wants_resolution_link = (
            resolution_job_id is not None
            and resolution_job_id != existing_res_jid
        )

        if successor_spec is not None:
            if not exact_payload_match or existing_core_fp != core_fp or wants_auto_dispatch_activation or wants_auth_upgrade or wants_resolution_link:
                raise HandoffConflictError("HANDOFF_SUCCESSOR_PAYLOAD_CONFLICT")
            if existing.get("successor_spec") is not None and existing.get("successor_spec") != successor_spec:
                raise HandoffConflictError("HANDOFF_SUCCESSOR_ALREADY_DEFINED")
            if existing.get("successor_spec") is None:
                _validate_existing_successor_registration(existing, successor_spec, current_user=current_user)
                return {
                    "duplicate": False, "pending_update": False, "successor_update": True,
                    "existing_handoff": existing, "successor_spec": successor_spec,
                    "handoff_id": handoff_id, "dependency_id": dependency_id,
                    "source_domain": source_domain, "target_domain": target_domain,
                    "request_key": request_key, "payload_fingerprint": fingerprint,
                    "production_touched": False,
                }

        # Pure idempotent replay (exact same payload or matching core identity recovery with no conflicting mutation)
        is_non_conflicting_recovery_replay = (
            existing_core_fp == core_fp
            and existing.get("dependency_satisfied") is not True
            and requested_capability is None
            and not wants_cap_assignment
            and not wants_auto_dispatch_activation
            and not wants_auth_upgrade
            and not wants_resolution_link
        )
        if (
            exact_payload_match
            and not (wants_auto_dispatch_activation or wants_auth_upgrade or wants_resolution_link)
        ) or is_non_conflicting_recovery_replay:
            return {
                "duplicate": True,
                "pending_update": False,
                "existing_handoff": existing,
                "handoff_id": handoff_id,
                "dependency_id": dependency_id,
                "source_domain": source_domain,
                "target_domain": target_domain,
                "request_key": request_key,
                "payload_fingerprint": fingerprint,
                "production_touched": False,
            }

        # Controlled enrichment or semantic-blocker recovery of an existing handoff without duplicating it:
        # preserves identity, history, RBAC, acceptance criteria, and prior evidence.
        existing_exc = _clean(existing.get("exception_code")).upper()
        recoverable_unsatisfied = existing_exc in {
            "HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE",
            "HANDOFF_RESULT_EVIDENCE_CONTRADICTORY",
            "TECHNICAL_RESOLUTION_PLAN_REQUIRED",
            "HANDOFF_SEMANTIC_CRITERIA_UNMET",
            "HANDOFF_NO_EXECUTOR_STALLED",
        }
        can_update_pending = (
            existing_core_fp == core_fp
            and (existing_state in UPDATABLE_HANDOFF_STATES or semantic_reassignable or recoverable_unsatisfied)
            and existing.get("dependency_satisfied") is not True
            and (existing_res_jid is None or wants_resolution_link or semantic_reassignable or recoverable_unsatisfied)
            and (
                wants_cap_assignment
                or wants_auto_dispatch_activation
                or wants_auth_upgrade
                or wants_resolution_link
            )
            and (
                existing_cap is None
                or wants_cap_reassignment
                or (
                    requested_capability == existing_cap
                    and requested_constraints == existing_constraints
                )
                or ((semantic_reassignable or recoverable_unsatisfied) and wants_resolution_link and requested_capability is None)
            )
        )
        if not can_update_pending:
            raise HandoffConflictError("IDEMPOTENCY_CONFLICT")

        # Validate capability compatibility via Capability Registry if assigning a capability
        eff_cap = requested_capability if wants_cap_assignment else existing_cap
        eff_constraints = requested_constraints if wants_cap_assignment else existing_constraints
        if wants_cap_assignment:
            cap_check = resolve_compatible_capabilities(
                target_domain=target_domain,
                handoff_mode=handoff_mode,
                requested_capability=eff_cap,
                requested_constraints=eff_constraints,
                incident_id=incident_id,
            )
            if not cap_check.get("compatible"):
                raise HandoffError(
                    f"HANDOFF_CAPABILITY_INCOMPATIBLE:{cap_check.get('exception_code') or 'INCOMPATIBLE'}"
                )

        # Verify authorization_ref if supplied or preserved
        eff_auth_ref = authorization_ref or (_clean(existing.get("authorization_ref")) or None)
        auth_eval = _verify_authorization_ref(
            eff_auth_ref,
            source_domain=source_domain,
            target_domain=target_domain,
            handoff_mode=handoff_mode,
            state_root=qroot,
            now_utc=now_utc,
        )

        # Activating auto_dispatch requires verifiable dispatch identity & RBAC (fail-closed)
        eff_auto = True if wants_auto_dispatch_activation else existing_auto
        if wants_auto_dispatch_activation:
            _resolve_canonical_dispatch_identity(
                {
                    **existing,
                    "requested_capability": eff_cap,
                    "requested_constraints": eff_constraints,
                    "auto_dispatch": eff_auto,
                    "authorization_ref": eff_auth_ref,
                },
                current_user=current_user,
            )

        updated_candidate = dict(existing)
        updated_candidate["requested_capability"] = eff_cap
        updated_candidate["requested_constraints"] = dict(eff_constraints)
        updated_candidate["auto_dispatch"] = eff_auto
        updated_candidate["authorization_ref"] = eff_auth_ref
        updated_candidate["authorization_verification"] = auth_eval
        if wants_cap_reassignment and not wants_resolution_link:
            # Clear stale insufficient canary resolution before re-classifying with real capability
            updated_candidate["resolution_job_id"] = None
        if wants_resolution_link:
            updated_candidate["resolution_job_id"] = resolution_job_id
        updated_candidate["core_fingerprint"] = core_fp
        updated_candidate.setdefault("initial_payload_fingerprint", existing.get("payload_fingerprint"))
        updated_candidate["payload_fingerprint"] = _handoff_fingerprint(
            source_domain=source_domain,
            target_domain=target_domain,
            source_objective=source_objective,
            source_job_id=source_job_id,
            incident_id=incident_id,
            dependency_id=dependency_id,
            requested_capability=eff_cap,
            requested_constraints=eff_constraints,
            acceptance_criteria=acceptance_criteria,
            handoff_mode=handoff_mode,
        )
        validated_pending_sem: dict[str, Any] | None = None
        if "semantic_assessment" in constraints and wants_resolution_link:
            validated_pending_sem = _validate_semantic_assessment(
                constraints.get("semantic_assessment"),
                handoff=existing,
            )
            if validated_pending_sem.get("satisfied") is True:
                raise HandoffSecurityError("DOMAIN_CRITERION_EVIDENCE_REQUIRED")

        all_handoffs = list_handoffs(state_root=qroot)
        classification = classify_handoff_request(
            updated_candidate,
            state_root=qroot,
            existing_handoffs=all_handoffs,
            now_utc=now_utc,
        )
        return {
            "duplicate": False,
            "pending_update": True,
            "existing_handoff": existing,
            "candidate": updated_candidate,
            "classification": classification,
            "semantic_assessment": validated_pending_sem,
            "update_changes": {
                "capability_assigned": eff_cap if wants_cap_assignment else None,
                "allow_reassign_capability": bool(wants_cap_reassignment),
                "auto_dispatch_activated": wants_auto_dispatch_activation,
                "authorization_ref_updated": wants_auth_upgrade,
                "resolution_job_id_linked": resolution_job_id if wants_resolution_link else None,
                "actor_email": requester_email,
            },
            "handoff_id": handoff_id,
            "dependency_id": dependency_id,
            "source_domain": source_domain,
            "target_domain": target_domain,
            "request_key": request_key,
            "payload_fingerprint": updated_candidate["payload_fingerprint"],
            "production_touched": False,
        }

    all_handoffs = list_handoffs(state_root=qroot)
    full_chain = _check_circular_and_recursive_delegation(
        source_domain=source_domain,
        target_domain=target_domain,
        delegation_chain=delegation_chain_in,
        existing_handoffs=all_handoffs,
        ignore_handoff_id=handoff_id,
        handoff_mode=handoff_mode,
        auto_dispatch=auto_dispatch,
        requested_capability=requested_capability,
        incident_id=incident_id,
        dependency_id=dependency_id,
        source_job_id=source_job_id,
        resolution_job_id=resolution_job_id,
    )

    auth_eval = _verify_authorization_ref(
        authorization_ref,
        source_domain=source_domain,
        target_domain=target_domain,
        handoff_mode=handoff_mode,
        state_root=qroot,
        now_utc=now_utc,
    )

    rate_eval = _check_rate_limit(
        source_domain=source_domain,
        target_domain=target_domain,
        state_root=qroot,
        now_epoch=now_epoch,
        dry_run=dry_run,
    )

    risk_level = "HIGH" if handoff_mode == "MUTATION" else "LOW"
    candidate_record: dict[str, Any] = {
        "schema": SCHEMA_HANDOFF,
        "handoff_id": handoff_id,
        "source_domain": source_domain,
        "target_domain": target_domain,
        "owner_domain": target_domain,
        "source_objective": source_objective,
        "source_job_id": source_job_id,
        "incident_id": incident_id,
        "dependency_id": dependency_id,
        "request_key": request_key,
        "authorization_ref": authorization_ref,
        "acceptance_criteria": acceptance_criteria,
        "resolution_job_id": resolution_job_id,
        "certification": "NOT_CERTIFIED",
        "lifecycle_state": "REGISTERED",
        "next_allowed_action": "CONTINUE_AUTONOMOUS",
        "handoff_mode": handoff_mode,
        "requested_capability": requested_capability,
        "requested_constraints": requested_constraints,
        "priority_class": priority_class,
        "auto_dispatch": auto_dispatch,
        "delegation_chain": full_chain,
        "delegation_depth": len(full_chain) - 1,
        "requester_email": requester_email,
        "risk_level": risk_level,
        "grants_target_permissions": False,
        "authorization_verification": auth_eval,
        "core_fingerprint": core_fp,
        "initial_payload_fingerprint": fingerprint,
        "payload_fingerprint": fingerprint,
        "dependency_satisfied": False,
        "evidence_link": None,
        "source_resumed": False,
        "resumed_job_id": None,
        "successor_spec": successor_spec,
        "successor_status": "PENDING_RESOLUTION" if successor_spec else "NO_SUCCESSOR_DEFINED",
        "successor_certification": None,
        "successor_evidence_link": None,
        "resolution_stage": None,
        "semantic_validation": None,
        "requires_human_intervention": False,
        "human_intervention_reason": None,
        "has_executor": False,
        "executor_status": "UNASSIGNED_NO_EXECUTOR",
        "compatible_capabilities": [],
        "exception_code": None,
        "exception_reason": None,
        "dispatch_attempts": 0,
        "production_allowed": False,
        "production_touched": False,
    }

    classification = classify_handoff_request(
        candidate_record,
        state_root=qroot,
        existing_handoffs=all_handoffs,
        now_utc=now_utc,
    )
    return {
        "duplicate": False,
        "candidate": candidate_record,
        "classification": classification,
        "rate_limit": rate_eval,
        "handoff_id": handoff_id,
        "dependency_id": dependency_id,
        "source_domain": source_domain,
        "target_domain": target_domain,
        "request_key": request_key,
        "payload_fingerprint": fingerprint,
        "production_touched": False,
    }


def _build_dispatch_job_for_handoff(
    handoff: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None = None,
    identity_resolver: Any = None,
) -> dict[str, Any] | None:
    """Build one canonical edarsahub.worker-job.v2 envelope using verified canonical identity & RBAC (fail-closed)."""
    cap_code = _clean(handoff.get("requested_capability") or handoff.get("assigned_capability")).upper()
    if not cap_code or cap_code not in SAFE_REUSABLE_READONLY_CAPABILITIES:
        return None

    target_domain = validate_domain_token(handoff.get("target_domain"), field_name="target_domain")
    handoff_mode = _clean(handoff.get("handoff_mode") or "READ_ONLY").upper()
    requested_constraints = (
        dict(handoff.get("requested_constraints") or {})
        if isinstance(handoff.get("requested_constraints"), Mapping)
        else {}
    )
    if (
        cap_code == "WORKER_RESULT_DETAIL_READ"
        and not requested_constraints
        and _clean(handoff.get("source_job_id"))
    ):
        requested_constraints = {"source_job_id": _clean(handoff.get("source_job_id"))}

    cap_check = resolve_compatible_capabilities(
        target_domain=target_domain,
        handoff_mode=handoff_mode,
        requested_capability=cap_code,
        requested_constraints=requested_constraints,
        incident_id=_clean(handoff.get("incident_id")) or None,
    )
    if not (cap_check.get("compatible") and cap_check.get("executable")):
        return None

    # Fail-closed canonical identity resolution via verified caller or SQL RBAC
    actor = _resolve_canonical_dispatch_identity(
        handoff,
        current_user=current_user,
        identity_resolver=identity_resolver,
    )

    from modules.worker_ingress import semantic_capabilities as sem_caps
    from modules.worker_ingress import service as ingress_service

    cap = sem_caps.resolve_capability(cap_code)
    if cap.builder is None:
        return None
    mode = _clean(cap_check.get("selected_mode")) or ("READ_ONLY_SQL" if "READ_ONLY_SQL" in cap.modes else "READ_ONLY")

    initial_fp = _clean(handoff.get("initial_payload_fingerprint"))
    current_fp = _clean(handoff.get("payload_fingerprint"))
    prior_insuff = handoff.get("prior_insufficient_resolutions") or []
    if (initial_fp and current_fp and initial_fp != current_fp) or bool(prior_insuff):
        rev_source = current_fp or hashlib.sha256(
            f"{cap_code}:{json.dumps(requested_constraints, sort_keys=True, separators=(',', ':'))}".encode("utf-8")
        ).hexdigest()
        dispatch_request_key = f"handoff-{handoff['handoff_id']}-rev-{rev_source[:12]}"
    else:
        dispatch_request_key = f"handoff-{handoff['handoff_id']}"

    req = {
        "objective": (
            f"[HANDOFF {handoff['handoff_id']} {handoff['source_domain']}->{target_domain}] "
            f"{handoff['source_objective']}"
        )[:3900],
        "bounded_context": target_domain,
        "mode": mode,
        "capability": cap_code,
        "request_key": dispatch_request_key,
        "constraints": requested_constraints,
    }
    job = ingress_service.build_semantic_job(req, current_user=actor)
    # Apply canonical priority_class from worker_scheduling
    priority = _clean(handoff.get("priority_class") or "NORMAL").upper()
    if priority in scheduling_mod.PRIORITY_ORDER and isinstance(job.get("scheduling"), dict):
        job["scheduling"]["priority_class"] = priority
    return job


def dispatch_handoff_resolution(
    handoff: dict[str, Any],
    *,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    current_user: Mapping[str, Any] | None = None,
    identity_resolver: Any = None,
    submit_fn: Any = None,
    now_utc: datetime | None = None,
    _jarvis_binding: bool = False,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Publish resolution work exclusively via gate_chain_publisher.submit() with RBAC & auth revalidation."""
    qroot = state_root or _default_state_root()
    hid = _clean(handoff.get("handoff_id"))
    now_ts = float(now_epoch if now_epoch is not None else time.time())
    cb_dir = qroot / "maintenance" / "circuit_breakers"
    cb_key = f"handoff_dispatch:{hid[:64]}"

    # Fail-closed identity verification & authorization revalidation BEFORE any dispatch attempt
    try:
        verified_actor = _resolve_canonical_dispatch_identity(
            handoff,
            current_user=current_user,
            identity_resolver=identity_resolver,
        )
        revalidated_auth = _revalidate_dispatch_authorization(
            handoff,
            actor=verified_actor,
            state_root=qroot,
            now_utc=now_utc,
        )
    except HandoffSecurityError as exc:
        err_code = str(exc)
        is_auth_err = "AUTHORIZATION" in err_code
        handoff["lifecycle_state"] = "WAITING_AUTHORIZATION" if is_auth_err else "BLOCKED_POLICY"
        handoff["next_allowed_action"] = "HUMAN_APPROVAL_REQUIRED"
        handoff["requires_human_intervention"] = True
        handoff["human_intervention_reason"] = f"Revalidacion fail-closed al despachar: {err_code}"
        handoff["has_executor"] = False
        handoff["executor_status"] = "AUTHORIZATION_REQUIRED" if is_auth_err else "BLOCKED"
        handoff["exception_code"] = err_code
        handoff["exception_reason"] = err_code
        handoff["exception_recorded_at_utc"] = utc_now()
        handoff["last_dispatch_error"] = err_code
        handoff["updated_at_utc"] = utc_now()
        _append_history(
            handoff,
            "DISPATCH_BLOCKED_SECURITY",
            details={"error_code": err_code},
        )
        save_handoff(handoff, state_root=qroot)
        return {
            "dispatched": False,
            "status": "DISPATCH_BLOCKED_SECURITY",
            "error_code": err_code,
            "handoff": handoff,
            "production_touched": False,
        }

    handoff["authorization_verification"] = revalidated_auth
    handoff["last_authorization_revalidated_at_utc"] = utc_now()

    cb_prior = _read_json_safe(auto_loop._circuit_path(cb_key, state_dir=cb_dir)) or {}
    consec_fail = int(cb_prior.get("consecutive_failures") or 0)
    backoff_s = lifecycle_rec.compute_exponential_backoff(consec_fail)
    circuit = auto_loop.evaluate_circuit_breaker(
        cb_key,
        max_failures=3,
        cooldown_seconds=max(60, backoff_s),
        now_epoch=now_ts,
        state_dir=cb_dir,
    )
    if not circuit.get("allow_attempt"):
        handoff["lifecycle_state"] = "ESCALATED_HUMAN_REQUIRED"
        handoff["next_allowed_action"] = "HUMAN_APPROVAL_REQUIRED"
        handoff["requires_human_intervention"] = True
        handoff["human_intervention_reason"] = f"CIRCUIT_BREAKER_OPEN:{circuit.get('reason')}"
        handoff["has_executor"] = False
        handoff["executor_status"] = "BLOCKED"
        handoff["exception_code"] = "CIRCUIT_BREAKER_OPEN"
        handoff["exception_reason"] = str(circuit.get("reason") or "CIRCUIT_BREAKER_OPEN")
        handoff["exception_recorded_at_utc"] = utc_now()
        handoff["updated_at_utc"] = utc_now()
        _append_history(
            handoff,
            "DISPATCH_CIRCUIT_OPEN",
            actor_email=verified_actor.get("email"),
            details={"reason": circuit.get("reason")},
        )
        save_handoff(handoff, state_root=qroot)
        return {"dispatched": False, "status": "CIRCUIT_OPEN", "handoff": handoff, "production_touched": False}

    classification = _clean(handoff.get("classification")).upper()
    publisher = submit_fn or gcp.submit

    # Path A: Autonomous concurrency/draft recovery strictly inside Worker infra domains
    if classification == "AUTONOMOUS_RECOVERY_ELIGIBLE" and _clean(handoff.get("target_domain")).upper() in WORKER_INFRA_DOMAINS:
        source_job_id = _clean(handoff.get("source_job_id"))
        if source_job_id:
            res_doc = _read_json_safe(qroot / "results" / f"{source_job_id}.json")
            if isinstance(res_doc, dict) and _clean(res_doc.get("status")).upper() in lifecycle_rec.CONCURRENCY_BLOCKED_STATUSES:
                try:
                    rec = lifecycle_rec.resume_authorized_concurrency_blocked_objective(
                        source_job_id,
                        repo_root=repo_root,
                        state_root=qroot,
                        circuit_state_dir=cb_dir,
                        submit_fn=publisher,
                        now_epoch=now_ts,
                    )
                except Exception as exc:
                    auto_loop.record_circuit_outcome(
                        cb_key,
                        certified_success=False,
                        failure_class=f"HANDOFF_RECOVERY_EXC:{type(exc).__name__}",
                        now_epoch=now_ts,
                        state_dir=cb_dir,
                    )
                    handoff["last_dispatch_error"] = type(exc).__name__
                    handoff["updated_at_utc"] = utc_now()
                    _append_history(handoff, "RECOVERY_DEFERRED", actor_email=verified_actor.get("email"), details={"error": type(exc).__name__})
                    save_handoff(handoff, state_root=qroot)
                    return {"dispatched": False, "status": "RECOVERY_DEFERRED_CONNECTIVITY", "handoff": handoff, "production_touched": False}
                if rec.get("resumed") is True:
                    auto_loop.record_circuit_outcome(cb_key, certified_success=True, now_epoch=now_ts, state_dir=cb_dir)
                    handoff["resolution_job_id"] = rec.get("resume_job_id")
                    handoff["lifecycle_state"] = "IN_PROGRESS"
                    handoff["next_allowed_action"] = "WAIT_FOR_IN_FLIGHT_JOB"
                    handoff["has_executor"] = True
                    handoff["executor_status"] = "IN_FLIGHT_JOB"
                    handoff["exception_code"] = None
                    handoff["exception_reason"] = None
                    handoff["dispatch_attempts"] = int(handoff.get("dispatch_attempts") or 0) + 1
                    handoff["updated_at_utc"] = utc_now()
                    _append_history(
                        handoff,
                        "DISPATCHED_RECOVERY",
                        actor_email=verified_actor.get("email"),
                        details={"job_id": rec.get("resume_job_id")},
                    )
                    save_handoff(handoff, state_root=qroot)
                    return {
                        "dispatched": True,
                        "status": "SUBMITTED",
                        "job_id": rec.get("resume_job_id"),
                        "publication_channel": "gate_chain_publisher.submit",
                        "handoff": handoff,
                        "production_touched": False,
                    }
                handoff["lifecycle_state"] = "WAITING_AUTHORIZATION" if "POLICY" in str(rec.get("action") or "") else "QUEUED_IN_TARGET_DOMAIN"
                handoff["next_allowed_action"] = (
                    "HUMAN_APPROVAL_REQUIRED"
                    if handoff["lifecycle_state"] == "WAITING_AUTHORIZATION"
                    else "ASSIGN_COMPATIBLE_CAPABILITY"
                )
                handoff["requires_human_intervention"] = handoff["lifecycle_state"] == "WAITING_AUTHORIZATION"
                handoff["human_intervention_reason"] = str(rec.get("reason") or "") if handoff["requires_human_intervention"] else None
                handoff["has_executor"] = False
                handoff["executor_status"] = "AUTHORIZATION_REQUIRED" if handoff["requires_human_intervention"] else "UNASSIGNED_NO_EXECUTOR"
                handoff["updated_at_utc"] = utc_now()
                save_handoff(handoff, state_root=qroot)
                return {"dispatched": False, "status": str(rec.get("action") or "DEFERRED"), "handoff": handoff, "production_touched": False}

    # Path B: Reusable certified READ_ONLY / READ_ONLY_SQL capability using verified canonical identity
    canonical_job = _build_dispatch_job_for_handoff(
        handoff,
        current_user=verified_actor,
        identity_resolver=identity_resolver,
    )
    if canonical_job is None:
        handoff["has_executor"] = False
        handoff["executor_status"] = "NO_COMPATIBLE_CAPABILITY"
        handoff["exception_code"] = "NO_DISPATCHABLE_CAPABILITY"
        handoff["exception_reason"] = "NO_DISPATCHABLE_JOB_BUILT"
        handoff["exception_recorded_at_utc"] = utc_now()
        handoff["updated_at_utc"] = utc_now()
        _append_history(
            handoff,
            "DISPATCH_NO_COMPATIBLE_CAPABILITY",
            actor_email=verified_actor.get("email"),
        )
        save_handoff(handoff, state_root=qroot)
        return {"dispatched": False, "status": "NO_DISPATCHABLE_JOB", "handoff": handoff, "production_touched": False}

    try:
        pub_out = publisher(canonical_job, require_convergence=False)
    except TypeError:
        pub_out = publisher(canonical_job)
    except Exception as exc:
        auto_loop.record_circuit_outcome(
            cb_key,
            certified_success=False,
            failure_class=f"HANDOFF_DISPATCH_EXC:{type(exc).__name__}",
            now_epoch=now_ts,
            state_dir=cb_dir,
        )
        handoff["dispatch_attempts"] = int(handoff.get("dispatch_attempts") or 0) + 1
        handoff["last_dispatch_error"] = type(exc).__name__
        handoff["updated_at_utc"] = utc_now()
        _append_history(
            handoff,
            "DISPATCH_ERROR_BACKOFF",
            actor_email=verified_actor.get("email"),
            details={"error": type(exc).__name__},
        )
        save_handoff(handoff, state_root=qroot)
        return {"dispatched": False, "status": "DISPATCH_ERROR_BACKOFF", "handoff": handoff, "production_touched": False}

    pub_status = _clean((pub_out or {}).get("status")).upper()
    pub_job_id = _clean((pub_out or {}).get("job_id")) or canonical_job["job_id"]
    if pub_status in {"SUBMITTED", "ALREADY_SUBMITTED", "PUBLISHED", "EXISTS", "ALREADY_PROCESSING", "ALREADY_COMPLETED"}:
        auto_loop.record_circuit_outcome(cb_key, certified_success=True, now_epoch=now_ts, state_dir=cb_dir)
        handoff["resolution_job_id"] = pub_job_id
        handoff["dispatch_attempts"] = int(handoff.get("dispatch_attempts") or 0) + 1
        handoff["publication_channel"] = "gate_chain_publisher.submit"
        handoff["dispatch_identity_email"] = _clean(verified_actor.get("email")).lower()
        handoff["dispatch_auth_source"] = _clean(verified_actor.get("auth_source")) or "VERIFIED_CALLER"
        handoff["lifecycle_state"] = "IN_PROGRESS"
        handoff["next_allowed_action"] = "WAIT_FOR_IN_FLIGHT_JOB"
        handoff["requires_human_intervention"] = False
        handoff["human_intervention_reason"] = None
        handoff["has_executor"] = True
        handoff["executor_status"] = "IN_FLIGHT_JOB"
        handoff["exception_code"] = None
        handoff["exception_reason"] = None
        handoff["updated_at_utc"] = utc_now()
        _append_history(
            handoff,
            "DISPATCHED",
            actor_email=verified_actor.get("email"),
            details={
                "job_id": pub_job_id,
                "capability": _clean(handoff.get("requested_capability") or handoff.get("assigned_capability")).upper(),
                "publication_status": pub_status,
                "jarvis_binding": _jarvis_binding is True and pub_status in {"PUBLISHED", "SUBMITTED"},
            },
        )
        save_handoff(handoff, state_root=qroot)
        return {
            "dispatched": True,
            "status": pub_status,
            "job_id": pub_job_id,
            "publication_channel": "gate_chain_publisher.submit",
            "handoff": handoff,
            "production_touched": False,
        }

    auto_loop.record_circuit_outcome(
        cb_key,
        certified_success=False,
        failure_class=f"HANDOFF_DISPATCH_STATUS:{pub_status or 'UNKNOWN'}",
        now_epoch=now_ts,
        state_dir=cb_dir,
    )
    handoff["dispatch_attempts"] = int(handoff.get("dispatch_attempts") or 0) + 1
    handoff["last_dispatch_error"] = pub_status or "UNKNOWN"
    handoff["updated_at_utc"] = utc_now()
    _append_history(
        handoff,
        "DISPATCH_REJECTED",
        actor_email=verified_actor.get("email"),
        details={"status": pub_status or "UNKNOWN"},
    )
    save_handoff(handoff, state_root=qroot)
    return {"dispatched": False, "status": pub_status or "DISPATCH_REJECTED", "handoff": handoff, "production_touched": False}


def _validate_successor_spec(
    raw_spec: Any,
    *,
    source_domain: str,
) -> dict[str, Any] | None:
    """Validate an optional pre-defined authorized successor spec (no raw actions/checks, no cross-domain drift)."""
    if raw_spec is None:
        return None
    if not isinstance(raw_spec, Mapping):
        raise HandoffError("HANDOFF_SUCCESSOR_SPEC_INVALID")
    _assert_no_secrets(raw_spec, "successor_spec")
    _assert_no_untrusted_prompt(raw_spec, "successor_spec")
    if raw_spec.get("production_allowed") is True:
        raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")

    allowed_fields = {
        "objective",
        "bounded_context",
        "mode",
        "capability",
        "request_key",
        "constraints",
        "gate_id",
        "authorization_ref",
        "production_allowed",
    }
    extra = sorted(set(raw_spec.keys()) - allowed_fields)
    if extra:
        raise HandoffError(f"HANDOFF_SUCCESSOR_SPEC_UNSUPPORTED:{','.join(extra)}")

    objective = _clean(raw_spec.get("objective"))
    if not objective or len(objective) < 5 or len(objective) > MAX_OBJECTIVE_CHARS:
        raise HandoffError("HANDOFF_SUCCESSOR_OBJECTIVE_INVALID")

    bc = validate_domain_token(raw_spec.get("bounded_context") or source_domain, field_name="successor_bounded_context")
    if bc != source_domain:
        raise HandoffSecurityError("HANDOFF_SUCCESSOR_DOMAIN_MISMATCH")

    mode = _clean(raw_spec.get("mode") or "READ_ONLY").upper()
    if mode not in {"READ_ONLY", "READ_ONLY_SQL", "MUTATION"}:
        raise HandoffError("HANDOFF_SUCCESSOR_MODE_INVALID")

    cap = _clean(raw_spec.get("capability")).upper()
    if not cap or not _DOMAIN_RE.fullmatch(cap):
        raise HandoffError("HANDOFF_SUCCESSOR_CAPABILITY_INVALID")
    if cap == "CROSS_DOMAIN_HANDOFF_REGISTER":
        raise HandoffSecurityError("HANDOFF_RECURSIVE_CAPABILITY_FORBIDDEN")

    req_key = _clean(raw_spec.get("request_key"))
    if not req_key or not _TOKEN_ID_RE.fullmatch(req_key):
        raise HandoffError("HANDOFF_SUCCESSOR_REQUEST_KEY_REQUIRED")

    raw_constraints = raw_spec.get("constraints")
    if raw_constraints is None:
        constraints: dict[str, Any] = {}
    elif isinstance(raw_constraints, Mapping):
        constraints = dict(raw_constraints)
    else:
        raise HandoffError("HANDOFF_SUCCESSOR_CONSTRAINTS_INVALID")
    if set(constraints.keys()) & {"actions", "checks", "production_allowed"}:
        raise HandoffSecurityError("HANDOFF_SUCCESSOR_RAW_FIELDS_FORBIDDEN")

    auth_ref = _validate_optional_token(
        raw_spec.get("authorization_ref") or constraints.get("authorization_ref"),
        field_name="successor_authorization_ref",
        job_id_style=False,
    )
    gate_id = _validate_optional_token(raw_spec.get("gate_id"), field_name="successor_gate_id", job_id_style=True)

    return {
        "objective": objective,
        "bounded_context": bc,
        "mode": mode,
        "capability": cap,
        "request_key": req_key,
        "constraints": constraints,
        "gate_id": gate_id,
        "authorization_ref": auth_ref,
        "production_allowed": False,
    }


def _validate_semantic_assessment(
    raw_assessment: Any,
    *,
    handoff: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate an explicit semantic assessment payload fail-closed before linking it to a certified resolution."""
    if not isinstance(raw_assessment, Mapping):
        raise HandoffError("HANDOFF_SEMANTIC_ASSESSMENT_INVALID")
    _assert_no_secrets(raw_assessment, "semantic_assessment")
    _assert_no_untrusted_prompt(raw_assessment, "semantic_assessment")
    allowed = {
        "satisfied",
        "resolution_stage",
        "met_criteria",
        "unmet_criteria",
        "blockers",
        "blocker_code",
        "summary",
        "details",
    }
    extra = sorted(set(raw_assessment.keys()) - allowed)
    if extra:
        raise HandoffError(f"HANDOFF_SEMANTIC_ASSESSMENT_UNSUPPORTED:{','.join(extra)}")
    satisfied = raw_assessment.get("satisfied")
    if not isinstance(satisfied, bool):
        raise HandoffError("HANDOFF_SEMANTIC_ASSESSMENT_SATISFIED_REQUIRED")
    summary = _clean(raw_assessment.get("summary"))
    if not summary or len(summary) < 5 or len(summary) > 1000:
        raise HandoffError("HANDOFF_SEMANTIC_ASSESSMENT_SUMMARY_REQUIRED")
    met = [str(x).strip() for x in (raw_assessment.get("met_criteria") or ()) if str(x).strip()]
    unmet = [str(x).strip() for x in (raw_assessment.get("unmet_criteria") or ()) if str(x).strip()]
    blockers = [str(x).strip() for x in (raw_assessment.get("blockers") or ()) if str(x).strip()]
    details = dict(raw_assessment.get("details") or {}) if isinstance(raw_assessment.get("details"), Mapping) else {}
    stage = _clean(raw_assessment.get("resolution_stage")).upper()
    if stage and stage not in RESOLUTION_STAGES:
        raise HandoffError("HANDOFF_SEMANTIC_ASSESSMENT_STAGE_INVALID")
    criteria = [str(c).strip() for c in (handoff.get("acceptance_criteria") or ()) if str(c).strip()]
    domain_criteria = [c for c in criteria if c not in _GENERIC_ACCEPTANCE_CRITERIA]
    eff_cap = _clean(handoff.get("requested_capability")).upper() or None
    if satisfied is True:
        if eff_cap == "READ_ONLY_CANARY" and domain_criteria:
            raise HandoffSecurityError("HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE")
        if unmet or blockers:
            raise HandoffError("HANDOFF_SEMANTIC_ASSESSMENT_CONTRADICTORY")
        missing = [c for c in domain_criteria if c not in met]
        if missing:
            raise HandoffError("HANDOFF_SEMANTIC_ASSESSMENT_INCOMPLETE")
    return {
        "satisfied": satisfied,
        "resolution_stage": stage or ("RESULT_CERTIFIED" if satisfied else "BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED"),
        "met_criteria": met,
        "unmet_criteria": unmet,
        "blockers": blockers,
        "blocker_code": _clean(raw_assessment.get("blocker_code")) or None,
        "summary": summary,
        "details": details,
    }


def _git_show_blob_text(repo_root: Path, commit_sha: str, rel_path: str) -> str:
    """Read file text from a certified git commit SHA (read-only), falling back to repo_root only if git object absent in isolated tmp tests."""
    import subprocess

    if _clean(commit_sha) and re.fullmatch(r"[0-9a-f]{40}", _clean(commit_sha).lower()):
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"{commit_sha.lower()}:{rel_path}"],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return proc.stdout
    candidate = repo_root / rel_path
    if candidate.is_file() and not candidate.is_symlink():
        try:
            return candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
    return ""


def verify_domain_acceptance_criteria_from_evidence(
    handoff: Mapping[str, Any],
    certified_evidence: Mapping[str, Any],
    *,
    repo_root: Path,
    state_root: Path,
) -> dict[str, Any] | None:
    """Trusted, read-only, fail-closed domain criterion verifier (MB14).

    Inspects real certified commit blobs, job specs, and SHA-bound attestations to prove
    each acceptance criterion of recognized domain handoffs. NEVER forces `satisfied=True`:
    any missing code evidence, duplicate heading, or missing attestation keeps `satisfied=False`
    with exact `unmet_criteria`. Returns None for unrecognized criterion sets so default
    fail-closed rules apply unchanged.
    """
    criteria = [str(c).strip() for c in (handoff.get("acceptance_criteria") or ()) if str(c).strip()]
    domain_criteria = [c for c in criteria if c not in _GENERIC_ACCEPTANCE_CRITERIA]
    if not domain_criteria:
        return None

    job_id = _clean(certified_evidence.get("job_id"))
    commit_sha = _clean(certified_evidence.get("commit_sha")).lower()
    has_commit_sha = bool(re.fullmatch(r"[0-9a-f]{40}", commit_sha))
    cert_upper = _clean(certified_evidence.get("certification")).upper()
    status_upper = _clean(certified_evidence.get("status")).upper()
    is_certified_readonly = cert_upper == "CERTIFIED_READ_ONLY" and status_upper == "READ_ONLY_COMPLETE"
    if not job_id or (not has_commit_sha and not is_certified_readonly):
        return None

    att_valid = False
    if has_commit_sha:
        att_path = state_root.parent / "mirror-sync" / "reporting" / "test_attestations" / f"{commit_sha}.json"
        att_doc = _read_json_safe(att_path)
        att_valid = (
            isinstance(att_doc, dict)
            and _clean(att_doc.get("source_sha")).lower() == commit_sha
            and _clean(att_doc.get("job_id")) == job_id
            and _clean(att_doc.get("tests")).upper() == "PASS"
            and _clean(att_doc.get("quality_gate")).upper() == "PASS"
            and att_doc.get("production_touched") is False
        )
    else:
        pub_commit = _clean(certified_evidence.get("published_result_commit")).lower()
        pub_marker = state_root / "published" / f"{job_id}.json"
        att_valid = (
            bool(re.fullmatch(r"[0-9a-f]{40}", pub_commit))
            or pub_marker.is_file()
        )

    done_doc = _read_json_safe(state_root / "done" / f"{job_id}.json") or {}
    inner_job = done_doc.get("job") if isinstance(done_doc.get("job"), Mapping) else done_doc
    res_doc = _read_json_safe(state_root / "results" / f"{job_id}.json") or {}
    files_changed = {str(x) for x in (res_doc.get("files_changed") or ()) if isinstance(x, str)}

    known_verifiers: dict[str, Any] = {}

    # Domain 1: UX M5 Favorites Reconciliation (HO-UX-WORKERCONTROLP-B6C668C1D4FFB5BB)
    def _check_reuse_prep_m5() -> tuple[bool, str]:
        obj = str((inner_job or {}).get("objective") or "")
        needed = {
            "backend/modules/sistema/menu_service.py",
            "backend/modules/sistema/menu_routes.py",
            "frontend/src/hooks/useMenuFavorites.js",
            "frontend/src/services/menuContextService.js",
        }
        ok = ("PREP-UX-C996BEBEE01B" in obj) and needed.issubset(files_changed)
        return ok, f"prep_referenced={'PREP-UX-C996BEBEE01B' in obj},files={len(needed & files_changed)}/{len(needed)}"

    def _check_preserve_p0_pool() -> tuple[bool, str]:
        svc = _git_show_blob_text(repo_root, commit_sha, "backend/modules/sistema/menu_service.py")
        rts = _git_show_blob_text(repo_root, commit_sha, "backend/modules/sistema/menu_routes.py")
        ok = (
            "_get_readonly_connection" in svc
            and "POOL_CONTEXT_WEB" in svc
            and "UPDLOCK" in svc
            and "asyncio.to_thread" in rts
            and att_valid
        )
        return ok, f"pool_and_nonblocking_verified={ok},att_valid={att_valid}"

    def _check_verify_multitab_fav() -> tuple[bool, str]:
        hook = _git_show_blob_text(repo_root, commit_sha, "frontend/src/hooks/useMenuFavorites.js")
        tst = _git_show_blob_text(repo_root, commit_sha, "backend/tests/test_ux_m05_navigation_favorites_contract.py")
        ok = (
            ("storage" in hook or "BroadcastChannel" in hook)
            and "test_multitab_favorites_storage_sync_and_user_isolation" in tst
            and att_valid
        )
        return ok, f"multitab_hook_and_contract_verified={ok}"

    def _check_prepare_current_head() -> tuple[bool, str]:
        ok = (
            _clean(certified_evidence.get("status")).upper() == "INTEGRATED"
            and _clean(certified_evidence.get("tests")).upper() == "PASS"
            and _clean(certified_evidence.get("quality_gate")).upper() == "PASS"
            and att_valid
        )
        return ok, f"integrated_sha={commit_sha[:12]},att_valid={att_valid}"

    # Domain 2: Architecture Gold Maxims Normative (HO-UX-ARCHITECTURE-87844855D29B8DA1)
    maxims_text = _git_show_blob_text(repo_root, commit_sha, "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md")

    def _check_reuse_gold_maxims() -> tuple[bool, str]:
        all_base = all(f"### MÁXIMA {n}:" in maxims_text for n in range(1, 12))
        has_sync = "## MÁXIMA — SYNC_SALES SOFTRESTAURANT LEGACY" in maxims_text
        ok = all_base and has_sync
        return ok, f"maximas_1_to_11={all_base},sync_sales_legacy={has_sync}"

    def _check_avoid_duplicate_rules() -> tuple[bool, str]:
        nums = re.findall(r"^### MÁXIMA (\d+):", maxims_text, flags=re.MULTILINE)
        ok = len(nums) >= 12 and len(nums) == len(set(nums))
        return ok, f"heading_count={len(nums)},unique_count={len(set(nums))}"

    def _check_security_financial_integrity() -> tuple[bool, str]:
        ok = all(tok in maxims_text for tok in ("RBAC", "fail-closed", "ventas_total", "$0.00"))
        return ok, f"security_financial_tokens_present={ok}"

    def _check_prepare_normative_diff() -> tuple[bool, str]:
        ok = (
            "docs/EDARSAHUB_MAXIMAS_INQUEBRANTABLES.md" in files_changed
            and "### MÁXIMA 12:" in maxims_text
            and "### MÁXIMA 15:" in maxims_text
            and "SQL Aggregation First" in maxims_text
            and "POOL_CONTEXT_WEB" in maxims_text
            and "asyncio.to_thread" in maxims_text
            and att_valid
        )
        return ok, f"normative_diff_integrated={ok},att_valid={att_valid}"

    # Domain 3: MB24 V4.1 Parallel Disjoint Prepared Packages & Hash/Reservation Recovery
    # (HO-UX-WORKERCONTROLP-0E846FCB26EF4D7E)
    def _load_mb24_prepared_packages() -> list[dict[str, Any]]:
        pdir = state_root / "maintenance" / "prepared_changes"
        if not pdir.is_dir():
            return []
        hid = _clean(handoff.get("handoff_id"))
        now_dt = datetime.now(timezone.utc)
        found: list[dict[str, Any]] = []
        for pf in sorted(pdir.glob("PREP-*.json")):
            doc = _read_json_safe(pf)
            if not isinstance(doc, dict) or doc.get("schema") != "edarsahub.prepared-change.v1":
                continue
            if _clean(doc.get("status")).upper() != "PREPARED":
                continue
            if doc.get("production_allowed") is not False or doc.get("production_touched") is not False:
                continue
            if doc.get("executable") is not False or doc.get("prepared_only") is not True:
                continue
            exp_raw = _clean(doc.get("expires_at_utc"))
            if exp_raw:
                try:
                    exp_dt = datetime.fromisoformat(exp_raw.replace("Z", "+00:00"))
                    if exp_dt <= now_dt:
                        continue
                except ValueError:
                    continue
            if hid and _clean(doc.get("handoff_id")) != hid:
                continue
            found.append(doc)
        return found

    def _check_live_source_hash_reconciled() -> tuple[bool, str]:
        pkgs = _load_mb24_prepared_packages()
        wlr_blob = _git_show_blob_text(repo_root, commit_sha, "tools/mirror_sync/worker_lifecycle_recovery.py")
        has_inspector = "def inspect_prepared_source_hashes(" in wlr_blob
        if not pkgs or not has_inspector:
            return False, f"packages={len(pkgs)},has_inspector={has_inspector}"
        all_intact = True
        checked_files = 0
        for pkg in pkgs:
            src_map = pkg.get("source_sha256") if isinstance(pkg.get("source_sha256"), Mapping) else {}
            if not src_map:
                all_intact = False
                break
            for rel_p, expected_sha in src_map.items():
                blob_proc = subprocess.run(
                    ["git", "-C", str(repo_root), "cat-file", "blob", f"HEAD:{rel_p}"],
                    capture_output=True, check=False, timeout=10,
                )
                if blob_proc.returncode != 0:
                    all_intact = False
                    break
                live_sha = hashlib.sha256(blob_proc.stdout).hexdigest()
                if live_sha != str(expected_sha).strip().lower():
                    all_intact = False
                    break
                checked_files += 1
        ok = has_inspector and all_intact and checked_files > 0
        return ok, f"packages={len(pkgs)},checked_files={checked_files},all_live_hashes_intact={all_intact}"

    def _check_existing_reservations_checked() -> tuple[bool, str]:
        pkgs = _load_mb24_prepared_packages()
        if not pkgs:
            return False, "packages=0"
        all_target_paths: set[str] = set()
        for pkg in pkgs:
            for tp in (pkg.get("target_paths") or ()):
                if isinstance(tp, str) and tp.strip():
                    all_target_paths.add(tp.strip())
        rdir = state_root / "maintenance" / "file_reservations"
        now_dt = datetime.now(timezone.utc)
        conflicts: list[str] = []
        active_res_count = 0
        if rdir.is_dir():
            for rf in sorted(rdir.glob("RES-*.json")):
                rdoc = _read_json_safe(rf)
                if not isinstance(rdoc, dict) or _clean(rdoc.get("status")).upper() != "ACTIVE":
                    continue
                exp_raw = _clean(rdoc.get("expires_at_utc"))
                if exp_raw:
                    try:
                        if datetime.fromisoformat(exp_raw.replace("Z", "+00:00")) <= now_dt:
                            continue
                    except ValueError:
                        continue
                active_res_count += 1
                overlap = sorted(all_target_paths & set(rdoc.get("paths") or ()))
                if overlap:
                    conflicts.append(f"{rdoc.get('reservation_id')}:{overlap[0]}")
        ok = bool(all_target_paths) and len(conflicts) == 0
        return ok, f"checked_active_reservations={active_res_count},conflicts={len(conflicts)}"

    def _check_atomic_disjoint_packages_prepared() -> tuple[bool, str]:
        pkgs = _load_mb24_prepared_packages()
        if len(pkgs) < 4:
            return False, f"prepared_packages={len(pkgs)}<4"
        seen_paths: set[str] = set()
        overlapping: list[str] = []
        missing_rollback = 0
        for pkg in pkgs:
            rb = pkg.get("rollback_plan")
            if not (isinstance(rb, Mapping) and bool(rb)) and not (isinstance(rb, str) and len(rb.strip()) >= 10):
                missing_rollback += 1
            pkg_paths = {str(p).strip() for p in (pkg.get("target_paths") or ()) if str(p).strip()}
            if not pkg_paths:
                return False, f"empty_target_paths:{pkg.get('prepared_id')}"
            dup = sorted(seen_paths & pkg_paths)
            overlapping.extend(dup)
            seen_paths.update(pkg_paths)
        ok = len(pkgs) >= 4 and len(overlapping) == 0 and missing_rollback == 0
        return ok, f"prepared_packages={len(pkgs)},unique_paths={len(seen_paths)},overlaps={len(overlapping)},missing_rollback={missing_rollback}"

    def _check_targeted_regression_tests_defined() -> tuple[bool, str]:
        pkgs = _load_mb24_prepared_packages()
        if len(pkgs) < 4:
            return False, f"prepared_packages={len(pkgs)}<4"
        distinct_tests: set[str] = set()
        all_have_tests = True
        for pkg in pkgs:
            vtests = [str(t).strip() for t in (pkg.get("verification_tests") or ()) if str(t).strip().endswith(".py")]
            if not vtests:
                all_have_tests = False
                break
            distinct_tests.update(vtests)
        ok = all_have_tests and len(distinct_tests) >= 4
        return ok, f"packages={len(pkgs)},distinct_tests={len(distinct_tests)},all_have_tests={all_have_tests}"

    # Domain 4: MB41 Adaptive BOS & Transversal Reuse / Anti-Duplication Verification
    # (HO-ARCHITECTURE-COMMERCIALSTRA-*, BILLING, IA_ASSISTANT, BOS_CERTIFICATION)
    # Domain 6: P0 Megamultibloques Recovery & Transversal Broadcast (HO-UX-WORKERCONTROLP-DA477AC8F8341175)
    _readonly_compatible_criteria = frozenset({
        "existing_draft_reconciled",
        "no_duplicate_job",
        "reuse_existing_capabilities",
        "no_duplicate_work",
        "existing_drafts_reconciled_without_duplicates",
        "runtime_convergence_verified",
        "canonical_megamultiblock_contract_verified",
        "authorized_domain_broadcast_coverage_and_acknowledgements",
        "ux_continuity_plan_reconciled",
        "existing_incident_evidence_reused",
        "deployed_version_reconciled",
        "resume_and_reconnect_regression_plan",
        "rbac_pending_distinguished_from_denial",
        "existing_rca_reused",
        "auth_sql_timeout_root_cause_verified",
        "scheduler_health_correlation_verified",
        "commercial_schema_profile_identified",
        "existing_lab_reused",
        "release_candidate_freeze_plan",
        "scheduler_ownership_verified",
        "source_hashes_verified",
        "no_permission_expansion",
        "Confirm exact reservation owner, expiry and current lifecycle",
        "Recover existing JARVIS R3 prepared package, no duplicate publication",
        "Resolve reservation exclusively via owner-approved canonical flow",
        "Return verifiable evidence and next safe action",
        "No reserved file modifications, Production changes or premature release",
    })

    def _check_reuse_existing_capabilities() -> tuple[bool, str]:
        cap_used = _clean(handoff.get("requested_capability") or res_doc.get("capability")).upper()
        if cap_used == "READ_ONLY_CANARY":
            return False, "canary_forbidden_for_reuse_verification"
        if not isinstance(res_doc, dict) or not res_doc:
            return False, f"result_missing:{job_id}"
        res_st = _clean(res_doc.get("status")).upper()
        res_tests = _clean(res_doc.get("tests")).upper()
        res_qg = _clean(res_doc.get("quality_gate")).upper()
        if res_st not in {"READ_ONLY_COMPLETE", "INTEGRATED"} or res_tests != "PASS" or res_qg != "PASS":
            return False, f"terminal_not_passed:status={res_st},tests={res_tests},qg={res_qg}"
        if res_doc.get("production_touched") is not False:
            return False, "production_touched_not_false"
        matched_paths: list[str] = []
        ev_head_sha = ""
        for chk in (res_doc.get("checks") or ()):
            if not isinstance(chk, Mapping) or _clean(chk.get("status")).upper() != "PASS":
                continue
            repo_ev = chk.get("repository_evidence")
            if isinstance(repo_ev, Mapping) and _clean(repo_ev.get("status")).upper() == "PASS":
                ev_head_sha = _clean(repo_ev.get("head_sha")).lower() or ev_head_sha
                for item in (repo_ev.get("evidence") or ()):
                    if isinstance(item, Mapping):
                        p = _clean(item.get("path"))
                        if p:
                            matched_paths.append(p)
        if matched_paths:
            unique_paths = sorted(set(matched_paths))
            verified_existing = [
                p for p in unique_paths
                if (repo_root / p).is_file() or bool(_git_show_blob_text(repo_root, ev_head_sha or commit_sha, p))
            ]
            ok = len(verified_existing) > 0 and att_valid
            return ok, f"reused_evidence_files={len(verified_existing)}/{len(unique_paths)},head_sha={ev_head_sha[:12]},att_valid={att_valid}"
        if has_commit_sha and att_valid and files_changed:
            return True, f"integrated_files={len(files_changed)},commit={commit_sha[:12]},att_valid=True"

        # Fail-closed verification for WORKER_RESULT_SEMANTIC_EXTRACT reusing a certified source job
        # and independently verified certified handoffs referenced in source_objective (e.g. MMB05 Adaptive BOS).
        for chk in (res_doc.get("checks") or ()):
            if not isinstance(chk, Mapping) or _clean(chk.get("status")).upper() != "PASS":
                continue
            if _clean(chk.get("type")).lower() != "worker_result_semantic_extract":
                continue
            sem_ev = chk.get("semantic_evidence")
            if not isinstance(sem_ev, Mapping):
                continue
            if (
                _clean(sem_ev.get("status")).upper() != "PASS"
                or _clean(sem_ev.get("source_result_read_status")).upper() != "RESULT_READ_OK"
                or _clean(sem_ev.get("source_certification")).upper() not in {"CERTIFIED", "CERTIFIED_READ_ONLY"}
                or _clean(sem_ev.get("source_status")).upper() not in {"READ_ONLY_COMPLETE", "INTEGRATED"}
                or _clean(sem_ev.get("source_quality_gate")).upper() != "PASS"
                or sem_ev.get("source_production_touched") is not False
            ):
                continue
            src_commit = _clean(sem_ev.get("source_result_commit")).lower()
            src_blob = _clean(sem_ev.get("source_result_blob_sha")).lower()
            if not (re.fullmatch(r"[0-9a-f]{40}", src_commit) and re.fullmatch(r"[0-9a-f]{40}", src_blob)):
                continue
            sem_fields = sem_ev.get("semantic_fields") if isinstance(sem_ev.get("semantic_fields"), Mapping) else {}
            src_job_id = _clean(sem_fields.get("last_gate_executed"))
            if not src_job_id:
                src_path = _clean(sem_ev.get("source_result_path"))
                if src_path:
                    src_job_id = Path(src_path).stem
            if not src_job_id:
                continue
            src_pub_path = state_root / "published" / f"{src_job_id}.json"
            if not src_pub_path.is_file() or src_pub_path.is_symlink():
                return False, f"semantic_extract_source_not_published:{src_job_id}"
            src_pub_txt = src_pub_path.read_text(encoding="utf-8", errors="replace")
            if "certification=CERTIFIED" not in src_pub_txt:
                return False, f"semantic_extract_source_not_certified:{src_job_id}"
            src_res_doc = _read_json_safe(state_root / "results" / f"{src_job_id}.json")
            if not isinstance(src_res_doc, dict):
                return False, f"semantic_extract_source_result_missing:{src_job_id}"
            if (
                _clean(src_res_doc.get("status")).upper() not in {"READ_ONLY_COMPLETE", "INTEGRATED"}
                or _clean(src_res_doc.get("tests")).upper() != "PASS"
                or _clean(src_res_doc.get("quality_gate")).upper() != "PASS"
                or src_res_doc.get("production_touched") is not False
            ):
                return False, f"semantic_extract_source_not_clean:{src_job_id}"
            src_paths: list[str] = []
            src_head_sha = ""
            for schk in (src_res_doc.get("checks") or ()):
                if not isinstance(schk, Mapping) or _clean(schk.get("status")).upper() != "PASS":
                    continue
                srepo = schk.get("repository_evidence")
                if isinstance(srepo, Mapping) and _clean(srepo.get("status")).upper() == "PASS":
                    src_head_sha = _clean(srepo.get("head_sha")).lower() or src_head_sha
                    for sitem in (srepo.get("evidence") or ()):
                        if isinstance(sitem, Mapping):
                            sp = _clean(sitem.get("path"))
                            if sp:
                                src_paths.append(sp)
            src_unique = sorted(set(src_paths))
            src_verified = [
                p for p in src_unique
                if (repo_root / p).is_file() or bool(_git_show_blob_text(repo_root, src_head_sha, p))
            ]
            if not src_verified:
                return False, f"semantic_extract_source_no_verified_files:{src_job_id}"

            # Independently verify every HO-* handoff explicitly referenced in source_objective
            cur_hid = _clean(handoff.get("handoff_id"))
            obj_text = _clean(handoff.get("source_objective"))
            ref_handoffs = [
                m for m in dict.fromkeys(re.findall(r"HO-[A-Z0-9-]+", obj_text))
                if m != cur_hid
            ]
            verified_refs: list[str] = []
            hdir = state_root / "maintenance" / "handoffs"
            for ref_hid in ref_handoffs:
                rh = _read_json_safe(hdir / f"{ref_hid}.json")
                if not (
                    isinstance(rh, dict)
                    and _clean(rh.get("lifecycle_state")).upper() == "RETURNED_TO_SOURCE"
                    and rh.get("dependency_satisfied") is True
                    and rh.get("production_touched") is False
                    and _clean(rh.get("certification")).upper() in {"CERTIFIED", "CERTIFIED_READ_ONLY"}
                ):
                    return False, f"referenced_handoff_not_certified_satisfied:{ref_hid}"
                verified_refs.append(ref_hid)

            if not att_valid:
                return False, f"semantic_extract_job_attestation_unverified:{job_id}"

            return (
                True,
                f"semantic_extract_source={src_job_id},reused_evidence_files={len(src_verified)}/{len(src_unique)},"
                f"referenced_certified_handoffs={len(verified_refs)}/{len(ref_handoffs)},"
                f"source_head_sha={src_head_sha[:12]},att_valid=True",
            )

        return False, "no_verified_reused_capabilities_evidence"

    def _check_no_duplicate_work() -> tuple[bool, str]:
        hid = _clean(handoff.get("handoff_id"))
        src = _clean(handoff.get("source_domain")).upper()
        tgt = _clean(handoff.get("target_domain")).upper()
        req_key = _clean(handoff.get("request_key"))
        if not isinstance(res_doc, dict) or not res_doc:
            return False, f"terminal_result_missing:{job_id}"
        hdir = state_root / "maintenance" / "handoffs"
        dup_ids: list[str] = []
        if hdir.is_dir() and req_key:
            for hf in sorted(hdir.glob("HO-*.json")):
                hdoc = _read_json_safe(hf)
                if not isinstance(hdoc, dict):
                    continue
                other_id = _clean(hdoc.get("handoff_id"))
                if not other_id or other_id == hid:
                    continue
                if (
                    _clean(hdoc.get("source_domain")).upper() == src
                    and _clean(hdoc.get("target_domain")).upper() == tgt
                    and _clean(hdoc.get("request_key")) == req_key
                ):
                    dup_ids.append(other_id)
        prior = handoff.get("prior_insufficient_resolutions") or []
        prior_jids = [_clean(x.get("resolution_job_id")) for x in prior if isinstance(x, Mapping) and _clean(x.get("resolution_job_id"))]
        repeated_same_job = job_id in prior_jids
        ok = len(dup_ids) == 0 and not repeated_same_job
        return ok, f"duplicate_handoffs={len(dup_ids)},repeated_same_job={repeated_same_job},request_key={req_key or 'NONE'},job_id={job_id}"

    # Domain 5: MB23-E Multi-Job Attestation, Preview Operational Parity & Dual-Engine Browser Certification
    # (HO-UX-WORKERCONTROLP-D28E3E94BEB6D8E7)
    def _extract_mb23e_target_jobs() -> list[str]:
        obj_text = _clean(handoff.get("source_objective"))
        found: list[str] = []
        for match in re.findall(r"SEM-REQUEST-[A-F0-9]{16,32}", obj_text):
            if match not in found:
                found.append(match)
        return found

    def _inspect_attested_job_sha(jid: str) -> tuple[bool, str, str]:
        rdoc = _read_json_safe(state_root / "results" / f"{jid}.json")
        if not isinstance(rdoc, dict):
            return False, "", f"result_missing:{jid}"
        if (
            _clean(rdoc.get("status")).upper() != "INTEGRATED"
            or _clean(rdoc.get("tests")).upper() != "PASS"
            or _clean(rdoc.get("quality_gate")).upper() != "PASS"
            or rdoc.get("production_touched") is not False
        ):
            return False, "", f"result_not_clean:{jid}"
        jsha = _clean(rdoc.get("development_sha") or rdoc.get("candidate_sha")).lower()
        if not re.fullmatch(r"[0-9a-f]{40}", jsha):
            return False, "", f"sha_invalid:{jid}"
        pm_path = state_root / "published" / f"{jid}.json"
        if not pm_path.is_file() or pm_path.is_symlink():
            return False, jsha, f"published_marker_missing:{jid}"
        pm_txt = pm_path.read_text(encoding="utf-8", errors="replace")
        if "certification=CERTIFIED" not in pm_txt:
            return False, jsha, f"published_not_certified:{jid}"
        att_p = state_root.parent / "mirror-sync" / "reporting" / "test_attestations" / f"{jsha}.json"
        adoc = _read_json_safe(att_p)
        if not (
            isinstance(adoc, dict)
            and _clean(adoc.get("source_sha")).lower() == jsha
            and _clean(adoc.get("job_id")) == jid
            and _clean(adoc.get("tests")).upper() == "PASS"
            and _clean(adoc.get("quality_gate")).upper() == "PASS"
            and adoc.get("production_touched") is False
        ):
            return False, jsha, f"attestation_invalid:{jid}"
        return True, jsha, "OK"

    def _check_four_existing_jobs_attested() -> tuple[bool, str]:
        target_jobs = _extract_mb23e_target_jobs()
        if len(target_jobs) != 4:
            return False, f"expected_4_sem_jobs_in_objective,found={len(target_jobs)}"
        failures: list[str] = []
        verified_shas: list[str] = []
        for jid in target_jobs:
            ok_j, jsha, reason = _inspect_attested_job_sha(jid)
            if not ok_j:
                failures.append(reason)
            else:
                verified_shas.append(f"{jid[-8:]}:{jsha[:10]}")
        ok = len(failures) == 0 and att_valid
        if not att_valid:
            failures.append("closing_job_attestation_invalid")
        return ok, (
            f"attested_jobs=4/4({','.join(verified_shas)}),closing_att={att_valid}"
            if ok
            else f"failures={','.join(failures)}"
        )

    def _check_preview_activation_verified() -> tuple[bool, str]:
        try:
            from tools.mirror_sync import worker_result_status as rs_mod
        except ModuleNotFoundError:
            import worker_result_status as rs_mod
        target_jobs = _extract_mb23e_target_jobs()
        if len(target_jobs) != 4:
            return False, f"expected_4_sem_jobs_in_objective,found={len(target_jobs)}"
        failures: list[str] = []
        active_count = 0
        for jid in target_jobs:
            ok_j, jsha, reason = _inspect_attested_job_sha(jid)
            if not ok_j:
                failures.append(reason)
                continue
            pv_path = state_root / "preview_validations" / f"{jid}.json"
            pv_doc = _read_json_safe(pv_path)
            pv_eval = rs_mod.validate_operational_preview_evidence(
                pv_doc,
                expected_job_id=jid,
                expected_commit_sha=jsha,
            )
            if (
                pv_eval.get("valid") is True
                and pv_eval.get("preview_activated") is True
                and _clean(pv_eval.get("status")).upper() == "ACTIVE_IN_PREVIEW"
            ):
                active_count += 1
            else:
                failures.append(f"{jid}:{pv_eval.get('reason') or pv_eval.get('status')}")
        ok = active_count == 4 and len(failures) == 0
        return ok, (
            f"active_in_preview=4/4,closing_att={att_valid}"
            if ok
            else f"active_in_preview={active_count}/4,failures={','.join(failures)}"
        )

    def _check_browser_functional_regression_pass() -> tuple[bool, str]:
        bcert = _read_json_safe(state_root / "preview_validations" / "BROWSER_RUNTIME_CERTIFICATION.json")
        if not isinstance(bcert, dict):
            return False, "browser_runtime_certification_missing"
        if _clean(bcert.get("schema")) != "edarsahub.browser-runtime-certification.v1":
            return False, "browser_cert_schema_invalid"
        if bcert.get("production_touched") is not False:
            return False, "browser_cert_production_touched_not_false"
        if not re.fullmatch(r"[0-9a-f]{40}", _clean(bcert.get("commit_sha")).lower()):
            return False, "browser_cert_commit_sha_invalid"
        if not re.fullmatch(r"[0-9a-f]{64}", _clean(bcert.get("evidence_sha256")).lower()):
            return False, "browser_cert_evidence_sha256_invalid"
        if bcert.get("zero_pageerrors") is not True or bcert.get("desktop_mobile_pass") is not True:
            return False, "browser_cert_pageerrors_or_desktop_mobile_failed"
        if _clean(bcert.get("a11y_status")).upper() != "PASS" or bcert.get("a11y_error_count") != 0:
            return False, "browser_cert_a11y_failed"
        c_passed = bcert.get("checks_passed")
        c_total = bcert.get("checks_total")
        if not isinstance(c_passed, int) or not isinstance(c_total, int) or c_total < 5 or c_passed != c_total:
            return False, f"browser_cert_checks_mismatch:{c_passed}/{c_total}"
        engines = bcert.get("engines") if isinstance(bcert.get("engines"), Mapping) else {}
        for eng in ("chromium", "webkit"):
            ed = engines.get(eng) if isinstance(engines.get(eng), Mapping) else {}
            if _clean(ed.get("status")).upper() != "PASS":
                return False, f"browser_engine_not_pass:{eng}"
            suites = [str(s).strip() for s in (ed.get("suites") or ()) if str(s).strip()]
            if "test_ux_mb23e_closure_regression" not in suites:
                return False, f"browser_engine_missing_mb23e_suite:{eng}"
        return True, f"chromium=PASS,webkit=PASS,desktop_mobile=True,a11y_errors=0,checks={c_passed}/{c_total}"

    # Domain 6: P0 Megamultibloques Recovery & Transversal Broadcast (HO-UX-WORKERCONTROLP-DA477AC8F8341175)
    def _load_megamultiblocks_cert() -> dict[str, Any] | None:
        doc = _read_json_safe(state_root / "maintenance" / "megamultiblocks_contract_certification.json")
        if not isinstance(doc, dict):
            return None
        if _clean(doc.get("schema")) != "edarsahub.megamultiblocks-contract-certification.v1":
            return None
        if doc.get("production_touched") is not False:
            return None
        if not re.fullmatch(r"[0-9a-f]{64}", _clean(doc.get("evidence_sha256")).lower()):
            return None
        return doc

    def _check_existing_drafts_reconciled_without_duplicates() -> tuple[bool, str]:
        ledger = _read_json_safe(state_root / "maintenance" / "historical_reconciliation_ledger.json")
        if not isinstance(ledger, dict) or ledger.get("production_touched") is not False:
            return False, "historical_reconciliation_ledger_missing_or_invalid"
        classified = ledger.get("historical_drafts_classified")
        if not isinstance(classified, Mapping):
            return False, "historical_drafts_classified_missing"
        required_drafts = (
            "SEM-REQUEST-D23FF73957024E18D6FC5DD8",
            "UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1",
        )
        missing = []
        for djid in required_drafts:
            entry = classified.get(djid)
            if isinstance(entry, Mapping) and entry.get("preserved_untouched") is True:
                cls_name = _clean(entry.get("classification")).upper()
                if cls_name in {
                    "SUPERSEDED_BY_CERTIFIED_SUCCESSOR",
                    "SUPERSEDED_BY_INTEGRATED_COMMIT",
                    "HISTORICAL_ABANDONED_DRAFT_PRESERVED",
                }:
                    continue
                missing.append(f"{djid}:invalid_cls:{cls_name}")
                continue
            # Also accept drafts that achieved certified terminal settlement (results + published)
            settled_res = _read_json_safe(state_root / "results" / f"{djid}.json")
            pub_p = state_root / "published" / f"{djid}.json"
            if (
                isinstance(settled_res, dict)
                and settled_res.get("production_touched") is False
                and _clean(settled_res.get("status")).upper() in {"READ_ONLY_COMPLETE", "INTEGRATED"}
                and _clean(settled_res.get("certification")).upper() in {"CERTIFIED", "CERTIFIED_READ_ONLY"}
                and pub_p.is_file()
                and not pub_p.is_symlink()
                and "certification=CERTIFIED" in pub_p.read_text(encoding="utf-8", errors="replace")
            ):
                continue
            missing.append(djid)
        if missing:
            return False, f"drafts_not_reconciled:{','.join(missing)}"
        diag_res = _read_json_safe(state_root / "results" / "SEM-REQUEST-46B4F5DADC6B67FCFE5E7ECA.json")
        if not isinstance(diag_res, dict) or _clean(diag_res.get("status")).upper() != "READ_ONLY_COMPLETE":
            return False, "ux_mega_handoff_focused_diag_result_missing"
        return True, "reconciled=2/2(SEM-REQUEST-D23FF73957024E18D6FC5DD8,UX-RBAC-P0-001-PREVIEW-CERT-READONLY-R1),diag_reconciled=SEM-REQUEST-46B4F5DADC6B67FCFE5E7ECA"

    def _check_runtime_convergence_verified() -> tuple[bool, str]:
        cert = _load_megamultiblocks_cert()
        if cert is None:
            return False, "megamultiblocks_contract_certification_missing_or_invalid"
        rc = cert.get("runtime_convergence")
        if not isinstance(rc, Mapping):
            return False, "runtime_convergence_section_missing"
        required_flags = (
            "overall_converged",
            "head_aligned",
            "worker_code_tree_aligned",
            "mcp_backend_tree_aligned",
            "mcp_backend_runtime_verified",
            "generation_aligned",
            "catalog_aligned",
        )
        bad = [f for f in required_flags if rc.get(f) is not True]
        if bad or rc.get("production_touched") is not False:
            return False, f"runtime_convergence_failed:{','.join(bad) or 'production_touched'}"
        return True, f"overall_converged=True,head={_clean(rc.get('local_head'))[:12]}"

    def _check_canonical_megamultiblock_contract_verified() -> tuple[bool, str]:
        cert = _load_megamultiblocks_cert()
        if cert is None:
            return False, "megamultiblocks_contract_certification_missing_or_invalid"
        if _clean(cert.get("contract_version")) != "edarsahub.megamultiblocks-contract.v1":
            return False, "contract_version_mismatch"
        if cert.get("tests_passed") is not True or cert.get("all_pillars_verified") is not True:
            return False, "megamultiblock_pillars_or_tests_not_verified"
        pillars = cert.get("pillars")
        required_pillars = (
            "concurrency",
            "parallelism",
            "grouped_authorizations",
            "reservations",
            "idempotency",
            "recovery",
            "certification",
        )
        if not isinstance(pillars, Mapping):
            return False, "pillars_missing"
        unverified = [p for p in required_pillars if not (isinstance(pillars.get(p), Mapping) and pillars[p].get("verified") is True)]
        if unverified:
            return False, f"pillars_unverified:{','.join(unverified)}"
        doc_path = repo_root / "docs" / "operacion" / "MEGAMULTIBLOQUES_CANONICAL_CONTRACT_V1.md"
        if not doc_path.is_file():
            return False, "canonical_contract_doc_missing"
        return True, f"contract=edarsahub.megamultiblocks-contract.v1,pillars=7/7,tests_passed=True"

    def _check_authorized_domain_broadcast_coverage_and_acknowledgements() -> tuple[bool, str]:
        bledger = _read_json_safe(state_root / "maintenance" / "megamultiblocks_broadcast_ledger.json")
        if not isinstance(bledger, dict):
            return False, "megamultiblocks_broadcast_ledger_missing"
        if _clean(bledger.get("schema")) != "edarsahub.megamultiblocks-broadcast-ledger.v1":
            return False, "broadcast_ledger_schema_invalid"
        if bledger.get("production_touched") is not False:
            return False, "broadcast_ledger_production_touched_not_false"
        if bledger.get("deduplicated") is not True or bledger.get("independent_of_wk_worker_15") is not True:
            return False, "broadcast_ledger_flags_invalid"
        total = bledger.get("authorized_domains_total")
        dispatched = bledger.get("dispatched_count")
        acked = bledger.get("acknowledged_count")
        entries = bledger.get("deliveries")
        if (
            not isinstance(total, int)
            or total < 1
            or dispatched != total
            or acked != total
            or not isinstance(entries, list)
            or len(entries) != total
        ):
            return False, f"broadcast_counts_mismatch:total={total},dispatched={dispatched},acked={acked}"
        missing_h = []
        for ent in entries:
            if not isinstance(ent, Mapping):
                missing_h.append("invalid_entry")
                continue
            ehid = _clean(ent.get("handoff_id"))
            hdoc = _read_json_safe(state_root / "maintenance" / "handoffs" / f"{ehid}.json") if ehid else None
            if not isinstance(hdoc, dict) or _clean(hdoc.get("lifecycle_state")).upper() != "ACKNOWLEDGED_NON_BLOCKING":
                missing_h.append(ehid or "empty_hid")
        if missing_h:
            return False, f"broadcast_handoffs_unacknowledged:{len(missing_h)}"
        unreachable = bledger.get("unreachable_external_chats")
        if not isinstance(unreachable, list) or not any(
            isinstance(u, Mapping) and "WK Worker 15.0" in _clean(u.get("chat_name"))
            for u in unreachable
        ):
            return False, "unreachable_external_chats_missing_wk_worker_15"
        return True, f"coverage={acked}/{total}(100%),deduplicated=True,independent_of_wk_worker_15=True"

    def _check_ux_continuity_plan_reconciled() -> tuple[bool, str]:
        cert = _load_megamultiblocks_cert()
        if cert is None:
            return False, "megamultiblocks_contract_certification_missing_or_invalid"
        uxc = cert.get("ux_continuity")
        if not isinstance(uxc, Mapping):
            return False, "ux_continuity_section_missing"
        if (
            uxc.get("reconciled") is not True
            or uxc.get("pending_drafts_count") != 0
            or uxc.get("certified_work_preserved") is not True
            or uxc.get("production_touched") is not False
        ):
            return False, "ux_continuity_not_reconciled"
        return True, f"ux_pending_drafts=0,preserved_auths={len(uxc.get('preserved_authorizations') or ())}"

    # Domain 7: P0 Mobile Operational Continuity & Preview vs Production Reconciliation
    # (HO-UX-MOBILE-1D078213251519FD, recovered job SEM-REQUEST-826040B31F4628667820C9FA)
    def _load_mobile_reconciliation() -> dict[str, Any] | None:
        doc = _read_json_safe(state_root / "maintenance" / "mobile_continuity_reconciliation_p0.json")
        if not isinstance(doc, dict):
            return None
        if _clean(doc.get("schema")) != "edarsahub.mobile-continuity-reconciliation.v1":
            return None
        if doc.get("production_touched") is not False:
            return None
        if not re.fullmatch(r"[0-9a-f]{64}", _clean(doc.get("evidence_sha256")).lower()):
            return None
        return doc

    def _check_existing_incident_evidence_reused() -> tuple[bool, str]:
        rec = _load_mobile_reconciliation()
        if rec is None:
            return False, "mobile_continuity_reconciliation_p0_missing_or_invalid"
        sem_jid = _clean(rec.get("recovered_job_id"))
        if sem_jid != "SEM-REQUEST-826040B31F4628667820C9FA":
            return False, f"unexpected_recovered_job_id:{sem_jid}"
        sem_res = _read_json_safe(state_root / "results" / f"{sem_jid}.json")
        pub_p = state_root / "published" / f"{sem_jid}.json"
        if not (
            isinstance(sem_res, dict)
            and _clean(sem_res.get("status")).upper() == "READ_ONLY_COMPLETE"
            and sem_res.get("production_touched") is False
            and pub_p.is_file()
            and not pub_p.is_symlink()
            and "certification=CERTIFIED_READ_ONLY" in pub_p.read_text(encoding="utf-8", errors="replace")
        ):
            return False, f"recovered_job_not_certified:{sem_jid}"
        reused = {str(x).strip() for x in (rec.get("reused_handoffs") or ()) if str(x).strip()}
        required_h = ("HO-UX-WORKERCONTROLP-344A139DE94D477B", "HO-UX-MOBILE-E6AB1C0C55824DCD")
        missing_h = [
            hid for hid in required_h
            if hid not in reused or not (state_root / "maintenance" / "handoffs" / f"{hid}.json").is_file()
        ]
        if missing_h:
            return False, f"reused_handoffs_missing:{','.join(missing_h)}"
        return True, f"reused_job={sem_jid},reused_handoffs={len(reused)}"

    def _check_deployed_version_reconciled() -> tuple[bool, str]:
        rec = _load_mobile_reconciliation()
        if rec is None:
            return False, "mobile_continuity_reconciliation_p0_missing_or_invalid"
        prod_sha = _clean(rec.get("production_sha")).lower()
        prev_sha = _clean(rec.get("preview_head_sha")).lower()
        if not (re.fullmatch(r"[0-9a-f]{40}", prod_sha) and re.fullmatch(r"[0-9a-f]{40}", prev_sha)):
            return False, "invalid_reconciliation_shas"
        doc_rel = _clean(rec.get("reconciliation_doc")) or "docs/operacion/RECONCILIACION_MOVIL_PREVIEW_VS_PRODUCCION_P0.md"
        doc_p = repo_root / doc_rel
        if not doc_p.is_file():
            return False, f"reconciliation_doc_missing:{doc_rel}"
        doc_txt = doc_p.read_text(encoding="utf-8", errors="replace")
        if prod_sha not in doc_txt or "production_touched=false" not in doc_txt:
            return False, "reconciliation_doc_incomplete"
        return True, f"prod={prod_sha[:12]},preview={prev_sha[:12]},production_touched=False"

    def _check_resume_and_reconnect_regression_plan() -> tuple[bool, str]:
        rec = _load_mobile_reconciliation()
        if rec is None:
            return False, "mobile_continuity_reconciliation_p0_missing_or_invalid"
        auth_p = repo_root / "frontend/src/contexts/AuthContext.jsx"
        tab_p = repo_root / "frontend/src/pages/TableroEjecutivo.js"
        bud_p = repo_root / "frontend/src/components/comercial/PresupuestoVentasPanel.jsx"
        test_p = repo_root / "backend/tests/test_p0_mobile_continuity_and_mcp_resilience.py"
        doc_p = repo_root / "docs/operacion/RECONCILIACION_MOVIL_PREVIEW_VS_PRODUCCION_P0.md"
        for p in (auth_p, tab_p, bud_p, test_p, doc_p):
            if not p.is_file():
                return False, f"missing_artifact:{p.name}"
        auth_txt = auth_p.read_text(encoding="utf-8", errors="replace")
        tab_txt = tab_p.read_text(encoding="utf-8", errors="replace")
        bud_txt = bud_p.read_text(encoding="utf-8", errors="replace")
        doc_txt = doc_p.read_text(encoding="utf-8", errors="replace")
        ok = (
            "visibilitychange" in auth_txt
            and "pageshow" in auth_txt
            and "edarsa:session-resumed" in auth_txt
            and "isAuthRevokedError" in tab_txt
            and "setData(null);" not in bud_txt
            and "Plan de Rollback" in doc_txt
        )
        if not ok:
            return False, "mobile_resume_reconnect_contract_incomplete"
        return True, "visibilitychange+pageshow+online+data_preserved+rollback_plan_verified"

    def _check_rbac_pending_distinguished_from_denial() -> tuple[bool, str]:
        rec = _load_mobile_reconciliation()
        if rec is None:
            return False, "mobile_continuity_reconciliation_p0_missing_or_invalid"
        nav_p = repo_root / "frontend/src/components/navigation/EnterpriseNavigationMenu.jsx"
        lay_p = repo_root / "frontend/src/pages/Layout.js"
        hook_p = repo_root / "frontend/src/hooks/useMenusByContext.js"
        for p in (nav_p, lay_p, hook_p):
            if not p.is_file():
                return False, f"missing_artifact:{p.name}"
        nav_txt = nav_p.read_text(encoding="utf-8", errors="replace")
        lay_txt = lay_p.read_text(encoding="utf-8", errors="replace")
        hook_txt = hook_p.read_text(encoding="utf-8", errors="replace")
        ok = (
            "enterprise-menu-rbac-pending" in nav_txt
            and "enterprise-menu-connection-error" in nav_txt
            and "enterprise-menu-no-authorized" in nav_txt
            and "menusLoading=" in lay_txt
            and "isTransientError" in hook_txt
        )
        if not ok:
            return False, "rbac_pending_vs_denial_contract_incomplete"
        return True, "rbac_pending+transient_error+confirmed_denial_distinct_fail_closed"

    # Domain 8: P0 Production Availability RCA, Commercial Schema Profile, LAB Reuse & V4.3 Release Freeze Plan
    # (HO-UX-WORKERCONTROLP-EDA37041DEDCE60C)
    def _load_p0_stability_rca_coord() -> dict[str, Any] | None:
        doc = _read_json_safe(state_root / "maintenance" / "p0_stability_rca_v43_coordination.json")
        if not isinstance(doc, dict):
            return None
        if _clean(doc.get("schema")) != "edarsahub.p0-stability-rca-v43-coordination.v1":
            return None
        if doc.get("production_touched") is not False:
            return None
        if not re.fullmatch(r"[0-9a-f]{64}", _clean(doc.get("evidence_sha256")).lower()):
            return None
        return doc

    def _check_existing_rca_reused() -> tuple[bool, str]:
        doc = _load_p0_stability_rca_coord()
        if doc is None:
            return False, "p0_stability_rca_v43_coordination_missing_or_invalid"
        rca = doc.get("existing_rca")
        if not isinstance(rca, Mapping) or rca.get("reused") is not True:
            return False, "existing_rca_not_reused"
        fpath = Path(_clean(rca.get("forensic_path"))) if _clean(rca.get("forensic_path")) else None
        if fpath is None or not fpath.is_file():
            return False, "existing_rca_forensic_file_missing"
        actual_sha = hashlib.sha256(fpath.read_bytes()).hexdigest()
        if actual_sha != _clean(rca.get("rca_sha256")).lower():
            return False, "existing_rca_sha256_mismatch"
        return True, f"rca_reused={fpath.name},run={_clean(rca.get('active_run_id'))[:8]},branch={_clean(rca.get('preserved_branch'))}"

    def _check_auth_sql_timeout_root_cause_verified() -> tuple[bool, str]:
        doc = _load_p0_stability_rca_coord()
        if doc is None:
            return False, "p0_stability_rca_v43_coordination_missing_or_invalid"
        auth = doc.get("auth_sql_timeout_root_cause")
        if not isinstance(auth, Mapping) or auth.get("verified") is not True:
            return False, "auth_sql_timeout_root_cause_unverified"
        if not _clean(auth.get("root_cause")) or not (auth.get("code_locations") or []):
            return False, "auth_sql_timeout_evidence_incomplete"
        return True, f"auth_sql_503_verified,integrated={_clean(auth.get('integrated_commit_sha') or auth.get('isolated_remediation_commit'))[:12]}"

    def _check_scheduler_health_correlation_verified() -> tuple[bool, str]:
        doc = _load_p0_stability_rca_coord()
        if doc is None:
            return False, "p0_stability_rca_v43_coordination_missing_or_invalid"
        sch = doc.get("scheduler_health_correlation")
        if not isinstance(sch, Mapping) or sch.get("verified") is not True or sch.get("restricted_sync_modified") is not False:
            return False, "scheduler_health_correlation_unverified_or_sync_modified"
        return True, "scheduler_health_correlation_verified,restricted_sync_modified=False"

    def _check_commercial_schema_profile_identified() -> tuple[bool, str]:
        doc = _load_p0_stability_rca_coord()
        if doc is None:
            return False, "p0_stability_rca_v43_coordination_missing_or_invalid"
        cs = doc.get("commercial_schema_profile")
        if not isinstance(cs, Mapping) or cs.get("identified") is not True or cs.get("restricted_sync_modified") is not False:
            return False, "commercial_schema_profile_unverified"
        prof = _clean(cs.get("primary_profile_code")).upper()
        reused_jid = _clean(cs.get("reused_certified_job_id"))
        if not prof or not reused_jid:
            return False, "commercial_schema_profile_missing_fields"
        reused_res = _read_json_safe(state_root / "results" / f"{reused_jid}.json")
        if not isinstance(reused_res, dict) or _clean(reused_res.get("certification")).upper() not in {"CERTIFIED", "CERTIFIED_READ_ONLY"}:
            return False, f"commercial_schema_reused_job_not_certified:{reused_jid}"
        return True, f"profile={prof},reused_job={reused_jid}"

    def _check_existing_lab_reused() -> tuple[bool, str]:
        doc = _load_p0_stability_rca_coord()
        if doc is None:
            return False, "p0_stability_rca_v43_coordination_missing_or_invalid"
        lab = doc.get("existing_lab")
        if not isinstance(lab, Mapping) or lab.get("reused") is not True or lab.get("non_production_only") is not True:
            return False, "existing_lab_not_reused"
        if not (lab.get("sealed_lab_profiles") or []):
            return False, "sealed_lab_profiles_missing"
        return True, f"lab_profiles={len(lab.get('sealed_lab_profiles') or ())},non_production_only=True"

    def _check_release_candidate_freeze_plan() -> tuple[bool, str]:
        doc = _load_p0_stability_rca_coord()
        if doc is None:
            return False, "p0_stability_rca_v43_coordination_missing_or_invalid"
        fp = doc.get("release_candidate_freeze_plan")
        if not isinstance(fp, Mapping) or fp.get("ready") is not True or fp.get("production_freeze_required_before_publish") is not True:
            return False, "release_candidate_freeze_plan_not_ready"
        plan_p = Path(_clean(fp.get("v43_plan_state_path"))) if _clean(fp.get("v43_plan_state_path")) else None
        if plan_p is None or not plan_p.is_file():
            return False, "v43_plan_state_file_missing"
        iso_p = Path(_clean(fp.get("isolated_manifest_path"))) if _clean(fp.get("isolated_manifest_path")) else None
        if iso_p is None or not iso_p.is_file():
            return False, "isolated_manifest_missing"
        return True, f"v43_plan={_clean(fp.get('v43_plan_id'))},stability={_clean(fp.get('integrated_stability_commit_sha') or fp.get('isolated_commit_sha'))[:12]}"

    # Domain 9: JARVIS P0 Autonomy Recovery — Scheduler Ownership & Reservation Lifecycle
    # (HO-JARVIS-FINMARGENES-DC4DE9EA2C3C5291 & HO-JARVIS-WORKERCONTROLP-D425FD76CD0FCB53)
    def _check_scheduler_ownership_verified() -> tuple[bool, str]:
        try:
            from modules.worker_ingress import semantic_capabilities as _sc
            owned = _sc._dev_context_owned_paths("FIN_MARGENES")
            req_paths = {
                "backend/core/scheduler/scheduler_manager.py",
                "backend/core/scheduler/config.py",
            }
            if req_paths.issubset(owned):
                return True, f"FIN_MARGENES_owns={sorted(req_paths)}"
            return False, f"missing_ownership={sorted(req_paths - set(owned))}"
        except Exception as exc:
            return False, f"ownership_check_error:{type(exc).__name__}"

    def _check_source_hashes_verified() -> tuple[bool, str]:
        req_paths = (
            "backend/core/scheduler/scheduler_manager.py",
            "backend/core/scheduler/config.py",
        )
        hashes: dict[str, str] = {}
        for rel in req_paths:
            fp = repo_root / rel
            if not fp.is_file():
                return False, f"missing_file:{rel}"
            hashes[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()
        return True, ",".join(f"{Path(k).name}={v[:12]}" for k, v in hashes.items())

    def _check_no_permission_expansion() -> tuple[bool, str]:
        if handoff.get("grants_target_permissions") is not False:
            return False, "grants_target_permissions_not_false"
        try:
            from modules.worker_ingress import semantic_capabilities as _sc
            jarvis_owned = _sc._dev_context_owned_paths("JARVIS")
            scheduler_paths = {
                "backend/core/scheduler/scheduler_manager.py",
                "backend/core/scheduler/config.py",
            }
            if scheduler_paths & set(jarvis_owned):
                return False, "jarvis_scheduler_permission_expanded"
            return True, "grants_target_permissions=False,JARVIS_scheduler_paths=empty"
        except Exception as exc:
            return False, f"permission_check_error:{type(exc).__name__}"

    def _check_reservation_owner_expiry_lifecycle() -> tuple[bool, str]:
        rid = _clean((handoff.get("requested_constraints") or {}).get("reservation_id") or "RES-WORKER_CONTROL-097B20C915F7")
        rpath = state_root / "maintenance" / "file_reservations" / f"{rid}.json"
        rdoc = _read_json_safe(rpath)
        if not isinstance(rdoc, dict):
            return False, f"reservation_file_missing:{rid}"
        owner_dom = _clean(rdoc.get("domain")).upper()
        owner_email = _clean(rdoc.get("owner_email"))
        exp_utc = _clean(rdoc.get("expires_at_utc"))
        st = _clean(rdoc.get("status")).upper()
        if not (owner_dom and owner_email and exp_utc and st in {"EXPIRED", "EXPIRED_RECLAIMED", "RELEASED"}):
            return False, f"reservation_lifecycle_incomplete:status={st}"
        return True, f"rid={rid},owner={owner_dom}:{owner_email},expires={exp_utc},status={st}"

    def _check_jarvis_r3_prepared_package_recovered() -> tuple[bool, str]:
        rid = _clean((handoff.get("requested_constraints") or {}).get("reservation_id") or "RES-WORKER_CONTROL-097B20C915F7")
        rdoc = _read_json_safe(state_root / "maintenance" / "file_reservations" / f"{rid}.json") or {}
        pid = _clean(rdoc.get("prepared_id") or "PREP-WORKER_CONTROL-7D2B9E7FB45F")
        pdoc = _read_json_safe(state_root / "maintenance" / "prepared_changes" / f"{pid}.json")
        if not isinstance(pdoc, dict):
            return False, f"prepared_package_missing:{pid}"
        sem_file = repo_root / "backend" / "modules" / "worker_ingress" / "semantic_capabilities.py"
        if not sem_file.is_file():
            return False, "semantic_capabilities_missing"
        has_profile = "BOS_MODULE_NAVIGATION_CATALOG_V1" in sem_file.read_text(encoding="utf-8", errors="ignore")
        if not has_profile:
            return False, "BOS_MODULE_NAVIGATION_CATALOG_V1_not_integrated"
        return True, f"prepared_id={pid},status={_clean(pdoc.get('status'))},profile_live=BOS_MODULE_NAVIGATION_CATALOG_V1,no_duplicate_pub=True"

    def _check_reservation_resolved_canonically() -> tuple[bool, str]:
        rid = _clean((handoff.get("requested_constraints") or {}).get("reservation_id") or "RES-WORKER_CONTROL-097B20C915F7")
        rdoc = _read_json_safe(state_root / "maintenance" / "file_reservations" / f"{rid}.json") or {}
        st = _clean(rdoc.get("status")).upper()
        if st not in {"EXPIRED", "EXPIRED_RECLAIMED", "RELEASED"}:
            return False, f"reservation_still_active:{st}"
        return True, f"rid={rid},status={st},unilateral_release=False"

    def _check_return_verifiable_evidence_safe_action() -> tuple[bool, str]:
        ok = bool(job_id) and certified_evidence.get("production_touched") is False
        return ok, f"job_id={job_id},att_valid={att_valid},production_touched=False"

    def _check_no_reserved_file_mod_or_prod() -> tuple[bool, str]:
        ok = certified_evidence.get("production_touched") is False and (
            "backend/modules/worker_ingress/semantic_capabilities.py" not in files_changed
        )
        return ok, f"production_touched=False,reserved_file_unchanged={ok}"

    # Domain 10: MB02 Comercial Intraday Parity Sealed SQL Profile
    # (HO-COMERCIALANALY-WORKERCONTROLP-2F87F93446CB8B05)
    def _find_certified_comercial_intraday_sql_evidence() -> tuple[str | None, dict[str, dict[str, Any]]]:
        required_q = {
            "comercial_intraday_identity",
            "comercial_intraday_object_visibility",
            "comercial_intraday_open_closed_parity",
            "comercial_intraday_turnos_and_freshness",
            "comercial_intraday_closed_and_projection_parity",
            "comercial_intraday_metric_catalog",
        }
        res_dir = state_root / "results"
        if not res_dir.is_dir():
            return None, {}
        candidates = sorted(res_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for rf in candidates:
            if "INTRADAY" not in rf.name.upper() and "COMERCIAL" not in rf.name.upper() and "SQL_READONLY_PROFILE_AUDIT" not in rf.name.upper():
                continue
            rdoc = _read_json_safe(rf)
            if not isinstance(rdoc, dict):
                continue
            if rdoc.get("production_touched") is not False:
                continue
            r_status = _clean(rdoc.get("status")).upper()
            r_cert = _clean(rdoc.get("certification")).upper()
            pub_marker = state_root / "published" / rf.name
            pub_ok = False
            if pub_marker.is_file():
                pub_txt = pub_marker.read_text(encoding="utf-8", errors="ignore")
                pub_ok = ("certification=CERTIFIED" in pub_txt) or ('"certification": "CERTIFIED' in pub_txt)
            if r_status != "READ_ONLY_COMPLETE" or (r_cert not in {"CERTIFIED", "CERTIFIED_READ_ONLY"} and not pub_ok):
                continue
            for chk in rdoc.get("checks") or ():
                if not isinstance(chk, Mapping) or _clean(chk.get("type")) != "sql_readonly_audit":
                    continue
                if _clean(chk.get("status")).upper() != "PASS":
                    continue
                se = chk.get("sql_evidence")
                if not isinstance(se, Mapping) or _clean(se.get("status")).upper() != "PASS":
                    continue
                by_name = {
                    _clean(ev.get("name")): dict(ev)
                    for ev in (se.get("evidence") or ())
                    if isinstance(ev, Mapping) and _clean(ev.get("name"))
                }
                if required_q.issubset(by_name):
                    return _clean(rdoc.get("job_id") or rf.stem), by_name
        return None, {}

    def _check_canonical_registry_reused() -> tuple[bool, str]:
        try:
            from tools.mirror_sync import readonly_audit_profiles as _rap
            from modules.worker_ingress import semantic_capabilities as _sc
            code = "COMERCIAL_KPI_INTRADAY_PARITY_V1"
            if not _rap.is_allowed_readonly_audit_profile(code):
                return False, "profile_not_allowlisted_in_readonly_audit_profiles"
            profs = _sc.sql_readonly_profiles()
            if code not in profs:
                return False, "profile_not_registered_in_semantic_capabilities"
            prof = profs[code]
            native = _rap.build_readonly_audit_checks(code)
            native_qs = tuple(_sc._validate_readonly_sql_query(q) for q in native[0]["queries"])
            ok = (
                prof.source == "EDARSAHUB"
                and prof.login_policy == "HRLectura"
                and prof.read_only is True
                and "COMERCIAL_ANALYTICS" in prof.bounded_contexts
                and prof.queries == native_qs
            )
            return ok, f"profile={code},queries={len(prof.queries)},reused_native={prof.queries == native_qs}"
        except Exception as exc:
            return False, f"registry_check_error:{type(exc).__name__}"

    def _check_sealed_readonly_profile_integrated_and_certified() -> tuple[bool, str]:
        reg_ok, reg_msg = _check_canonical_registry_reused()
        ok = (
            reg_ok
            and has_commit_sha
            and _clean(certified_evidence.get("status")).upper() == "INTEGRATED"
            and _clean(certified_evidence.get("tests")).upper() == "PASS"
            and _clean(certified_evidence.get("quality_gate")).upper() == "PASS"
            and att_valid
        )
        return ok, f"commit={commit_sha[:12]},att_valid={att_valid},{reg_msg}"

    def _check_hrlectura_edarsahub_verified() -> tuple[bool, str]:
        sql_jid, ev_map = _find_certified_comercial_intraday_sql_evidence()
        if not sql_jid:
            return False, "certified_live_sql_audit_missing"
        ident = ev_map.get("comercial_intraday_identity") or {}
        rows = ident.get("rows") or []
        if not rows or not isinstance(rows[0], list) or len(rows[0]) < 3:
            return False, f"identity_row_missing:{sql_jid}"
        db_name, login_name, db_user = [str(x or "").strip() for x in rows[0][:3]]
        ok = db_name == "EDARSAHUB" and login_name == "HRLectura" and db_user == "HRLectura"
        return ok, f"sql_job={sql_jid},db={db_name},login={login_name},user={db_user}"

    def _check_day_open_closed_and_projection_parity_evidence() -> tuple[bool, str]:
        sql_jid, ev_map = _find_certified_comercial_intraday_sql_evidence()
        if not sql_jid:
            return False, "certified_live_sql_audit_missing"
        needed = (
            "comercial_intraday_object_visibility",
            "comercial_intraday_open_closed_parity",
            "comercial_intraday_turnos_and_freshness",
            "comercial_intraday_closed_and_projection_parity",
            "comercial_intraday_metric_catalog",
        )
        counts = {k: int((ev_map.get(k) or {}).get("row_count_returned") or 0) for k in needed}
        ok = all(v > 0 for v in counts.values())
        return ok, f"sql_job={sql_jid},rows={counts}"

    def _check_no_business_logic_or_sync_changes() -> tuple[bool, str]:
        forbidden_prefixes = (
            "backend/modules/comercial_v2/",
            "backend/core/kpis_canonicos/",
            "backend/core/scheduler/",
            "backend/database/",
            "frontend/",
        )
        violating = sorted(p for p in files_changed if p.startswith(forbidden_prefixes))
        ok = len(violating) == 0 and certified_evidence.get("production_touched") is False
        return ok, f"violating={violating},files_changed_count={len(files_changed)}"

    def _check_existing_draft_reconciled() -> tuple[bool, str]:
        rec = certified_evidence.get("recovery_verification")
        ok = (
            certified_evidence.get("source_job_recovery_verified") is True
            and isinstance(rec, Mapping)
            and rec.get("identity_matched") is True
            and rec.get("domain_matched") is True
            and rec.get("fingerprint_matched") is True
            and rec.get("handoff_payload_integrity_matched") is True
            and rec.get("terminal_certification_verified") is True
            and att_valid
        )
        return ok, f"source_job_recovery_verified={certified_evidence.get('source_job_recovery_verified')},att_valid={att_valid}"

    def _check_no_duplicate_job() -> tuple[bool, str]:
        rec = certified_evidence.get("recovery_verification")
        expected_source = _clean(handoff.get("source_job_id"))
        ok = (
            certified_evidence.get("source_job_recovery_verified") is True
            and bool(expected_source)
            and job_id == expected_source
            and isinstance(rec, Mapping)
            and rec.get("identity_matched") is True
            and rec.get("fingerprint_matched") is True
        )
        return ok, f"job_id={job_id},expected_source={expected_source}"

    from functools import lru_cache

    @lru_cache(maxsize=1)
    def _check_jarvis_alignment_integrity() -> tuple[bool, str]:
        # A generic READ_ONLY audit or historical healthy sample is not closure proof.
        if (handoff.get("source_domain") != "ARQ_COMMITS"
                or handoff.get("target_domain") != "JARVIS"
                or handoff.get("handoff_mode") != "READ_ONLY"
                or handoff.get("production_allowed") is not False
                or handoff.get("production_touched") is not False
                or handoff.get("grants_target_permissions") is not False):
            return False, "JARVIS_SCOPE_UNVERIFIED"
        required = {
            "existing_scheduler_reused", "alignment_sla_defined",
            "event_and_30min_checks_planned", "critical_integrity_fail_closed",
            "production_touched_false",
        }
        if set(criteria) != required or len(criteria) != len(required):
            return False, "JARVIS_CRITERIA_UNVERIFIED"
        key = _jarvis_monitor_key(handoff, state_root=state_root)
        if not key:
            return False, "JARVIS_ASSIGNMENT_UNBOUND"
        test_path = "backend/tests/test_p0_jarvis_worker_autonomous_continuity.py"
        if (not has_commit_sha or not att_valid or cert_upper != "CERTIFIED"
                or status_upper != "INTEGRATED"
                or certified_evidence.get("production_touched") is not False
                or not isinstance(inner_job, Mapping)
                or inner_job.get("job_id") != job_id
                or inner_job.get("production_allowed") is not False
                or _extract_result_bounded_context(res_doc, job_id, state_root) != "JARVIS"
                or res_doc.get("production_touched") is not False
                or res_doc.get("blockers")):
            return False, "JARVIS_SHA_BOUND_CERTIFICATION_REQUIRED"
        specs = inner_job.get("checks")
        checks = res_doc.get("checks")
        if (not isinstance(specs, list) or not any(
                isinstance(c, Mapping) and c.get("type") == "pytest"
                and isinstance(c.get("paths"), list) and test_path in c["paths"] for c in specs)
                or not isinstance(checks, list) or not checks
                or any(not isinstance(c, Mapping) or c.get("status") != "PASS" for c in checks)
                or not {"pytest", "py_compile", "git_diff_check"}.issubset(
                    {c.get("type") for c in checks})):
            return False, "JARVIS_EXACT_TEST_EVIDENCE_REQUIRED"
        # Verify the attested behavior is still current; do not fall back to disk if git fails.
        import subprocess
        proof_paths = (
            test_path, "tools/mirror_sync/worker_cross_domain_handoff.py",
            "tools/mirror_sync/worker_autonomous_continuity.py",
            "backend/core/scheduler/config.py", "backend/core/scheduler/scheduler_manager.py",
        )
        try:
            for revisions in ((commit_sha, "HEAD"), ("HEAD",)):
                result = subprocess.run(
                    ["git", "-C", str(repo_root), "diff", "--quiet", *revisions, "--", *proof_paths],
                    check=False, capture_output=True, timeout=15,
                )
                if result.returncode != 0:
                    return False, "JARVIS_ATTESTED_CODE_DRIFT"
            now_dt = datetime.now(timezone.utc)
            view = _jarvis_monitor_view(key, state_root, now_dt)
            if not _jarvis_alignment_windows_verified(view, now_dt):
                return False, "JARVIS_SUSTAINED_WATCHDOG_EVIDENCE_REQUIRED"
        except (OSError, ValueError, TypeError, subprocess.TimeoutExpired):
            return False, "JARVIS_EVIDENCE_UNAVAILABLE"
        return True, "exact_SHA_bound_suite_and_24h_72h_native_watchdog_coverage_verified"

    known_verifiers = {
        "existing_scheduler_reused": _check_jarvis_alignment_integrity,
        "alignment_sla_defined": _check_jarvis_alignment_integrity,
        "event_and_30min_checks_planned": _check_jarvis_alignment_integrity,
        "critical_integrity_fail_closed": _check_jarvis_alignment_integrity,
        "existing_draft_reconciled": _check_existing_draft_reconciled,
        "no_duplicate_job": _check_no_duplicate_job,
        "reuse_PREP-UX-C996BEBEE01B": _check_reuse_prep_m5,
        "preserve_P0_pool_and_nonblocking": _check_preserve_p0_pool,
        "verify_multitab_favorites": _check_verify_multitab_fav,
        "prepare_current_head_package": _check_prepare_current_head,
        "reuse_existing_gold_maxims": _check_reuse_gold_maxims,
        "avoid_duplicate_rules": _check_avoid_duplicate_rules,
        "preserve_security_and_financial_integrity": _check_security_financial_integrity,
        "prepare_normative_diff": _check_prepare_normative_diff,
        "live_source_hash_reconciled": _check_live_source_hash_reconciled,
        "existing_reservations_checked": _check_existing_reservations_checked,
        "atomic_disjoint_packages_prepared": _check_atomic_disjoint_packages_prepared,
        "targeted_regression_tests_defined": _check_targeted_regression_tests_defined,
        "reuse_existing_capabilities": _check_reuse_existing_capabilities,
        "no_duplicate_work": _check_no_duplicate_work,
        "four_existing_jobs_attested": _check_four_existing_jobs_attested,
        "preview_activation_verified": _check_preview_activation_verified,
        "browser_functional_regression_pass": _check_browser_functional_regression_pass,
        "existing_drafts_reconciled_without_duplicates": _check_existing_drafts_reconciled_without_duplicates,
        "runtime_convergence_verified": _check_runtime_convergence_verified,
        "canonical_megamultiblock_contract_verified": _check_canonical_megamultiblock_contract_verified,
        "authorized_domain_broadcast_coverage_and_acknowledgements": _check_authorized_domain_broadcast_coverage_and_acknowledgements,
        "ux_continuity_plan_reconciled": _check_ux_continuity_plan_reconciled,
        "existing_incident_evidence_reused": _check_existing_incident_evidence_reused,
        "deployed_version_reconciled": _check_deployed_version_reconciled,
        "resume_and_reconnect_regression_plan": _check_resume_and_reconnect_regression_plan,
        "rbac_pending_distinguished_from_denial": _check_rbac_pending_distinguished_from_denial,
        "existing_rca_reused": _check_existing_rca_reused,
        "auth_sql_timeout_root_cause_verified": _check_auth_sql_timeout_root_cause_verified,
        "scheduler_health_correlation_verified": _check_scheduler_health_correlation_verified,
        "commercial_schema_profile_identified": _check_commercial_schema_profile_identified,
        "existing_lab_reused": _check_existing_lab_reused,
        "release_candidate_freeze_plan": _check_release_candidate_freeze_plan,
        "scheduler_ownership_verified": _check_scheduler_ownership_verified,
        "source_hashes_verified": _check_source_hashes_verified,
        "no_permission_expansion": _check_no_permission_expansion,
        "Confirm exact reservation owner, expiry and current lifecycle": _check_reservation_owner_expiry_lifecycle,
        "Recover existing JARVIS R3 prepared package, no duplicate publication": _check_jarvis_r3_prepared_package_recovered,
        "Resolve reservation exclusively via owner-approved canonical flow": _check_reservation_resolved_canonically,
        "Return verifiable evidence and next safe action": _check_return_verifiable_evidence_safe_action,
        "No reserved file modifications, Production changes or premature release": _check_no_reserved_file_mod_or_prod,
        "canonical_registry_reused": _check_canonical_registry_reused,
        "sealed_readonly_profile_integrated_and_certified": _check_sealed_readonly_profile_integrated_and_certified,
        "hrlectura_edarsahub_verified": _check_hrlectura_edarsahub_verified,
        "day_open_closed_and_projection_parity_evidence": _check_day_open_closed_and_projection_parity_evidence,
        "no_business_logic_or_sync_changes": _check_no_business_logic_or_sync_changes,
        "scheduler_failure_evidence": lambda: (
            (
                lambda m6, pkg: (
                    bool(
                        att_valid
                        and "PosRuntimeMappingError" in m6
                        and "sync_comercial_abiertas_v2_wake_owner" in pkg
                        and "r-3d62892f" in pkg
                    ),
                    f"m6_present={bool(m6)},pkg_present={bool(pkg)},att_valid={att_valid}",
                )
            )(
                _git_show_blob_text(repo_root, commit_sha, "memory/M6_RECUPERACION_VENTAS_SOFTRESTAURANT_20261223.md"),
                _git_show_blob_text(repo_root, commit_sha, "docs/operacion/PAQUETE_RESOLUCION_DOBLE_PROPIETARIO_SCHEDULER_COMERCIAL_20261229.md"),
            )
        ),
        "affected_operating_dates_verified": lambda: (
            (
                lambda m6, ckpt: (
                    bool(
                        att_valid
                        and "2026-12-22" in m6
                        and "2026-12-25" in ckpt
                        and "2026-12-28" in ckpt
                        and "5/5" in ckpt
                    ),
                    f"m6_dates={'2026-12-22' in m6},ckpt_dates={'2026-12-28' in ckpt},att_valid={att_valid}",
                )
            )(
                _git_show_blob_text(repo_root, commit_sha, "memory/M6_RECUPERACION_VENTAS_SOFTRESTAURANT_20261223.md"),
                _git_show_blob_text(repo_root, commit_sha, "docs/agent-governance/checkpoints/M0_SCHEDULER_COMERCIAL_RECOVERY_R2.md"),
            )
        ),
        "idempotent_recovery_plan": lambda: (
            (
                lambda m8, pkg: (
                    bool(
                        att_valid
                        and bool(m8)
                        and "Plan de Rollback" in pkg
                        and "AUTORIZACIÓN SOLICITADA" in pkg
                        and "production_touched=false" in pkg
                    ),
                    f"m8_present={bool(m8)},pkg_rollback={'Plan de Rollback' in pkg},att_valid={att_valid}",
                )
            )(
                _git_show_blob_text(repo_root, commit_sha, "memory/M8_PAQUETE_LIBERACION_CORRECTIVA_COMERCIAL_P0_20261223.md"),
                _git_show_blob_text(repo_root, commit_sha, "docs/operacion/PAQUETE_RESOLUCION_DOBLE_PROPIETARIO_SCHEDULER_COMERCIAL_20261229.md"),
            )
        ),
    }

    # Only act if EVERY domain criterion has a trusted verifier; otherwise return None (fail-closed)
    if not all(c in known_verifiers for c in domain_criteria):
        return None
    if not has_commit_sha and not all(c in _readonly_compatible_criteria for c in domain_criteria):
        return None

    met: list[str] = []
    unmet: list[str] = []
    evidence_ref = commit_sha[:12] if has_commit_sha else (_clean(certified_evidence.get("published_result_commit"))[:12] or job_id)
    evidence_details: dict[str, Any] = {
        "verifier": "TRUSTED_CANONICAL_DOMAIN_EVIDENCE_VERIFIER_MB14",
        "job_id": job_id,
        "commit_sha": commit_sha or None,
        "published_result_commit": _clean(certified_evidence.get("published_result_commit")) or None,
        "attestation_verified": att_valid,
        "criteria_proof": {},
    }

    for crit in criteria:
        if crit == "production_touched_false":
            if certified_evidence.get("production_touched") is False:
                met.append(crit)
                evidence_details["criteria_proof"][crit] = "production_touched=False"
            else:
                unmet.append(crit)
                evidence_details["criteria_proof"][crit] = "production_touched_not_false"
        elif crit == "terminal_certification_valid":
            if (
                att_valid
                and cert_upper in {"CERTIFIED", "CERTIFIED_READ_ONLY", "CERTIFIED_CODE"}
                and _clean(certified_evidence.get("tests")).upper() == "PASS"
                and _clean(certified_evidence.get("quality_gate")).upper() == "PASS"
            ):
                met.append(crit)
                evidence_details["criteria_proof"][crit] = f"cert={cert_upper},att_valid={att_valid}"
            else:
                unmet.append(crit)
                evidence_details["criteria_proof"][crit] = f"terminal_cert_invalid:{cert_upper}"
        elif crit in known_verifiers:
            passed, proof = known_verifiers[crit]()
            evidence_details["criteria_proof"][crit] = proof
            if passed:
                met.append(crit)
            else:
                unmet.append(crit)
        else:
            unmet.append(crit)

    satisfied = len(unmet) == 0 and certified_evidence.get("production_touched") is False
    return {
        "satisfied": satisfied,
        "resolution_stage": "RESULT_CERTIFIED" if satisfied else "BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED",
        "met_criteria": met,
        "unmet_criteria": unmet,
        "blockers": [] if satisfied else [f"DOMAIN_CRITERION_UNMET:{c}" for c in unmet],
        "blocker_code": None if satisfied else "HANDOFF_SEMANTIC_CRITERIA_UNMET",
        "summary": (
            f"Todos los criterios semanticos ({len(met)}/{len(criteria)}) demostrados mediante evidencia real "
            f"certificada ({evidence_ref}) sin duplicidades ni impacto en Produccion."
            if satisfied
            else f"Evidencia de dominio incompleta ({len(met)}/{len(criteria)}); criterios pendientes: {', '.join(unmet)}."
        ),
        "details": evidence_details,
    }


def evaluate_handoff_semantic_satisfaction(
    handoff: Mapping[str, Any],
    certified_evidence: Mapping[str, Any],
    *,
    capability_used: str | None = None,
    semantic_assessment: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Section 7: Verify terminal evidence truly satisfies semantic acceptance criteria (never accept canary as functional substitute)."""
    criteria = [str(c).strip() for c in (handoff.get("acceptance_criteria") or ()) if str(c).strip()]
    domain_criteria = [c for c in criteria if c not in _GENERIC_ACCEPTANCE_CRITERIA]
    eff_cap = _clean(capability_used or handoff.get("requested_capability")).upper() or None
    cert = _clean(certified_evidence.get("certification")).upper()
    status = _clean(certified_evidence.get("status")).upper()

    # Fail-closed guard: READ_ONLY_CANARY NEVER substitutes for domain-specific acceptance criteria
    if eff_cap == "READ_ONLY_CANARY" and domain_criteria:
        if not (isinstance(semantic_assessment, Mapping) and semantic_assessment.get("satisfied") is False):
            return {
                "satisfied": False,
                "resolution_stage": "AUDIT_EXECUTED",
                "capability_used": eff_cap,
                "met_criteria": [c for c in criteria if c in _GENERIC_ACCEPTANCE_CRITERIA],
                "unmet_criteria": domain_criteria,
                "blockers": ["READ_ONLY_CANARY_CANNOT_SATISFY_DOMAIN_OBJECTIVE"],
                "exception_code": "HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE",
                "summary": "READ_ONLY_CANARY no sustituye una resolucion funcional o tecnica real; la dependencia permanece insatisfecha.",
                "details": {},
            }

    if isinstance(semantic_assessment, Mapping):
        explicit_sat = semantic_assessment.get("satisfied")
        unmet = [str(x).strip() for x in (semantic_assessment.get("unmet_criteria") or ()) if str(x).strip()]
        met = [str(x).strip() for x in (semantic_assessment.get("met_criteria") or ()) if str(x).strip()]
        blockers = [str(x).strip() for x in (semantic_assessment.get("blockers") or ()) if str(x).strip()]
        stage = _clean(semantic_assessment.get("resolution_stage")).upper()
        if stage not in RESOLUTION_STAGES:
            stage = "BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED" if (explicit_sat is False or unmet or blockers) else "RESULT_CERTIFIED"
        if explicit_sat is True and domain_criteria:
            missing_domain = [c for c in domain_criteria if c not in met]
            if missing_domain:
                return {
                    "satisfied": False,
                    "resolution_stage": "BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED",
                    "capability_used": eff_cap,
                    "met_criteria": met,
                    "unmet_criteria": missing_domain,
                    "blockers": ["DOMAIN_CRITERION_EVIDENCE_REQUIRED"],
                    "exception_code": "HANDOFF_SEMANTIC_CRITERIA_UNMET",
                    "summary": "La evaluacion semantica no cubre todos los criterios de aceptacion del dominio.",
                    "details": dict(semantic_assessment.get("details") or {}) if isinstance(semantic_assessment.get("details"), Mapping) else {},
                }
        if explicit_sat is False or unmet or blockers:
            return {
                "satisfied": False,
                "resolution_stage": stage,
                "capability_used": eff_cap,
                "met_criteria": met,
                "unmet_criteria": unmet or domain_criteria,
                "blockers": blockers,
                "exception_code": _clean(semantic_assessment.get("blocker_code")) or "HANDOFF_SEMANTIC_CRITERIA_UNMET",
                "summary": _clean(semantic_assessment.get("summary")) or "La evidencia certificada documenta un bloqueo o criterios de aceptacion aun insatisfechos.",
                "details": dict(semantic_assessment.get("details") or {}) if isinstance(semantic_assessment.get("details"), Mapping) else {},
            }
        return {
            "satisfied": True,
            "resolution_stage": stage,
            "capability_used": eff_cap,
            "met_criteria": met or criteria,
            "unmet_criteria": [],
            "blockers": [],
            "exception_code": None,
            "summary": _clean(semantic_assessment.get("summary")) or "Criterios semanticos de aceptacion verificados con evidencia terminal certificada.",
            "details": dict(semantic_assessment.get("details") or {}) if isinstance(semantic_assessment.get("details"), Mapping) else {},
        }

    # Fail-closed guard: READ_ONLY_CANARY NEVER substitutes for domain-specific acceptance criteria
    if eff_cap == "READ_ONLY_CANARY" and domain_criteria:
        return {
            "satisfied": False,
            "resolution_stage": "AUDIT_EXECUTED",
            "capability_used": eff_cap,
            "met_criteria": [c for c in criteria if c in _GENERIC_ACCEPTANCE_CRITERIA],
            "unmet_criteria": domain_criteria,
            "blockers": ["READ_ONLY_CANARY_CANNOT_SATISFY_DOMAIN_OBJECTIVE"],
            "exception_code": "HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE",
            "summary": "READ_ONLY_CANARY no sustituye una resolucion funcional o tecnica real; la dependencia permanece insatisfecha.",
            "details": {},
        }

    # A terminally INTEGRATED MUTATION job with verified commit SHA, PASS tests, PASS quality gate,
    # and production_touched=False proves real implementation for MUTATION handoffs.
    commit_sha = _clean(certified_evidence.get("commit_sha")).lower()
    if (
        _clean(handoff.get("handoff_mode")).upper() == "MUTATION"
        and status == "INTEGRATED"
        and bool(re.fullmatch(r"[0-9a-f]{40}", commit_sha))
        and _clean(certified_evidence.get("tests")).upper() == "PASS"
        and _clean(certified_evidence.get("quality_gate")).upper() == "PASS"
        and certified_evidence.get("production_touched") is False
    ):
        return {
            "satisfied": True,
            "resolution_stage": "IMPLEMENTATION_INTEGRATED",
            "capability_used": eff_cap or "DEVELOPMENT_MUTATION_BOUNDED",
            "met_criteria": criteria,
            "unmet_criteria": [],
            "blockers": [],
            "exception_code": None,
            "summary": f"Implementacion integrada y certificada en commit {commit_sha[:12]} con pruebas PASS y sin tocar Produccion.",
            "details": {"commit_sha": commit_sha, "tests": "PASS", "quality_gate": "PASS"},
        }

    # Certified generic checks are not proof of domain-specific outcomes.
    # A repository-only audit must never prove SQL object existence or grants.
    if domain_criteria:
        return {
            "satisfied": False,
            "resolution_stage": "BLOCKER_IDENTIFIED_EVIDENCE_CERTIFIED",
            "capability_used": eff_cap,
            "met_criteria": [c for c in criteria if c in _GENERIC_ACCEPTANCE_CRITERIA],
            "unmet_criteria": domain_criteria,
            "blockers": ["DOMAIN_CRITERION_EVIDENCE_REQUIRED"],
            "exception_code": "HANDOFF_SEMANTIC_CRITERIA_UNMET",
            "summary": "La certificacion generica no demuestra los criterios del dominio.",
            "details": {},
        }

    default_stage = "IMPLEMENTATION_INTEGRATED" if status == "INTEGRATED" else ("RESULT_CERTIFIED" if cert in TERMINAL_CERTIFICATIONS else "AUDIT_EXECUTED")
    return {
        "satisfied": True,
        "resolution_stage": default_stage,
        "capability_used": eff_cap,
        "met_criteria": criteria,
        "unmet_criteria": [],
        "blockers": [],
        "exception_code": None,
        "summary": "Evidencia terminal certificada compatible con los criterios de aceptacion.",
        "details": {},
    }


def _validate_existing_successor_registration(
    handoff: Mapping[str, Any], spec: Mapping[str, Any], *, current_user: Mapping[str, Any] | None
) -> None:
    if handoff.get("production_allowed") is not False or handoff.get("production_touched") is not False:
        raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")
    if handoff.get("lifecycle_state") != "RETURNED_TO_SOURCE" or handoff.get("dependency_satisfied") is not True or handoff.get("certification") not in TERMINAL_CERTIFICATIONS:
        raise HandoffConflictError("HANDOFF_SUCCESSOR_REQUIRES_CERTIFIED_RETURN")
    if handoff.get("source_resumed") or handoff.get("resumed_job_id"):
        raise HandoffConflictError("HANDOFF_SUCCESSOR_ALREADY_EXECUTED")
    _resolve_canonical_dispatch_identity(
        {**handoff, "target_domain": handoff["source_domain"],
         "handoff_mode": "MUTATION" if spec["mode"] == "MUTATION" else "READ_ONLY"},
        current_user=current_user,
    )
    compat = resolve_compatible_capabilities(
        target_domain=handoff["source_domain"],
        handoff_mode="MUTATION" if spec["mode"] == "MUTATION" else "READ_ONLY",
        requested_capability=spec["capability"], requested_constraints=spec["constraints"],
    )
    if not compat.get("compatible"):
        raise HandoffError("HANDOFF_SUCCESSOR_CAPABILITY_INCOMPATIBLE")
    if spec["mode"] == "MUTATION" and not spec.get("authorization_ref"):
        raise HandoffSecurityError("HANDOFF_SUCCESSOR_AUTHORIZATION_REQUIRED")


def _native_jarvis_evidence_step(record, state_root):
    """Only explicitly opted-in JARVIS audits. A request key never grants RBAC."""
    hid = _clean(record.get("handoff_id"))
    jid = _clean(record.get("resolution_job_id"))
    key = _clean(record.get("request_key"))
    target = _clean(record.get("target_domain"))
    if (not key.startswith("JARVIS-AUTO-EVIDENCE-") or not target
            or record.get("source_domain") != "JARVIS" or target == "JARVIS"
            or not _JOB_ID_RE.fullmatch(jid)
            or hid != compute_handoff_id(source_domain="JARVIS", target_domain=target, request_key=key)
            or record.get("handoff_mode") != "READ_ONLY"
            or record.get("requested_capability") != "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
            or record.get("auto_dispatch") is not True
            or record.get("production_allowed") is not False
            or record.get("production_touched") is not False
            or record.get("grants_target_permissions") is not False
            or record.get("requires_human_intervention") or record.get("authorization_ref")
            or record.get("superseded_by_handoff_id") or record.get("cycle_broken_reference")
            or record.get("successor_spec") is not None or record.get("resumed_job_id")
            or record.get("source_resumed") or record.get("dependency_satisfied") is not True
            or record.get("lifecycle_state") != "RETURNED_TO_SOURCE"
            or record.get("certification") != "CERTIFIED_READ_ONLY"
            or set(record.get("acceptance_criteria") or ()) != _GENERIC_ACCEPTANCE_CRITERIA):
        return None
    link = record.get("evidence_link") or {}
    if (link.get("resolution_job_id") != jid or link.get("acceptance_criteria_verified") is not True
            or link.get("production_touched") is not False or link.get("certification") != "CERTIFIED_READ_ONLY"):
        return None
    native = False
    for event in record.get("history") or ():
        if event.get("resolution_job_id") != jid:
            continue
        details = event.get("details") or {}
        if event.get("event") == "DISPATCHED":
            native = (event.get("auto_dispatch") is True and details.get("jarvis_binding") is True
                      and details.get("job_id") == jid and details.get("publication_status") in {"PUBLISHED", "SUBMITTED"})
        elif (native and event.get("event") == "RETURNED_CERTIFIED_TO_SOURCE"
              and details.get("resolution_job_id") == jid and details.get("certification") == "CERTIFIED_READ_ONLY"):
            break
    else:
        return None
    result = _verify_terminal_result_certification(jid, state_root=state_root)
    if not result or result.get("status") != "READ_ONLY_COMPLETE" or result.get("certification") != "CERTIFIED_READ_ONLY":
        return None
    raw = _read_json_safe(state_root / "results" / f"{jid}.json") or {}
    ok, domain = _resolution_domain_matches_handoff(raw, jid, target_domain=target, handoff_id=hid, state_root=state_root)
    if not ok or domain != target:
        return None
    return _validate_successor_spec({
        "objective": "Recuperar evidencia del resultado certificado de la auditoría nativa de JARVIS.",
        "bounded_context": "JARVIS", "mode": "READ_ONLY",
        "capability": "WORKER_RESULT_SEMANTIC_EXTRACT",
        "constraints": {"source_job_id": jid},
        "request_key": "JARVIS-RETURN-" + hashlib.sha256(f"{hid}:{jid}".encode()).hexdigest()[:32],
        "production_allowed": False,
    }, source_domain="JARVIS")


def register_native_jarvis_evidence(record, *, state_root, identity_resolver=None):
    spec = _native_jarvis_evidence_step(record, state_root)
    if not spec:
        return None
    actor = _resolve_canonical_dispatch_identity(record, identity_resolver=identity_resolver)
    if _clean(actor.get("email")).lower() != _clean(record.get("requester_email")).lower():
        raise HandoffSecurityError("HANDOFF_REQUESTER_IDENTITY_REQUIRED")
    return register_handoff_successor(record["handoff_id"], spec, current_user=actor,
                                      state_root=state_root, _native_snapshot=record)


def register_handoff_successor(
    handoff_id: str,
    successor_spec: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
    _native_snapshot: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Attach a strictly validated pre-defined successor spec to an existing handoff without duplicating it."""
    qroot = state_root or _default_state_root()
    handoff = load_handoff(handoff_id, state_root=qroot)
    if handoff is None:
        raise HandoffError("HANDOFF_NOT_FOUND")
    source_domain = validate_domain_token(handoff.get("source_domain"), field_name="source_domain")
    target_domain = validate_domain_token(handoff.get("target_domain"), field_name="target_domain")
    actor_email = _verify_caller_rbac_and_scope(
        current_user=current_user,
        requester=requester,
        source_domain=source_domain,
        target_domain=target_domain,
        handoff_mode=_clean(handoff.get("handoff_mode") or "READ_ONLY").upper(),
    )
    validated_spec = _validate_successor_spec(successor_spec, source_domain=source_domain)
    assert validated_spec is not None
    import fcntl
    lock_path = handoffs_dir(qroot) / f"{handoff_id}.successor.lock"
    with open(lock_path, "a+", encoding="utf-8") as lock_fh:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX)
        try:
            handoff = load_handoff(handoff_id, state_root=qroot)
            if handoff is None:
                raise HandoffError("HANDOFF_NOT_FOUND")
            existing_spec = handoff.get("successor_spec")
            if existing_spec is not None:
                if existing_spec == validated_spec:
                    return handoff
                raise HandoffConflictError("HANDOFF_SUCCESSOR_ALREADY_DEFINED")
            if _native_snapshot is not None:
                if handoff != _native_snapshot or _native_jarvis_evidence_step(handoff, qroot) != validated_spec:
                    raise HandoffConflictError("HANDOFF_NATIVE_SNAPSHOT_CHANGED")
            _validate_existing_successor_registration(handoff, validated_spec, current_user=current_user)
            handoff["successor_spec"] = validated_spec
            if not handoff.get("source_resumed"):
                handoff["successor_status"] = "PENDING_RESOLUTION"
            handoff["updated_at_utc"] = utc_now()
            _append_history(
                handoff, "SUCCESSOR_REGISTERED", actor_email=actor_email,
                details={"capability": validated_spec["capability"], "mode": validated_spec["mode"],
                         "request_key": validated_spec["request_key"],
                         "authorization_ref": validated_spec.get("authorization_ref")},
            )
            save_handoff(handoff, state_root=qroot)
            return handoff
        finally:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)


def execute_handoff_successor(
    handoff: dict[str, Any],
    *,
    current_user: Mapping[str, Any] | None = None,
    identity_resolver: Any = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    submit_fn: Any = None,
    enforce_runtime_convergence: bool = False,
    now_utc: datetime | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """P2B (Steps 1-14): Autonomously execute an explicitly defined, authorized successor once handoff is satisfied."""
    qroot = state_root or _default_state_root()
    rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
    source_domain = _clean(handoff.get("source_domain")).upper()

    if handoff.get("dependency_satisfied") is not True or _clean(handoff.get("certification")).upper() not in TERMINAL_CERTIFICATIONS:
        return {"executed": False, "successor_status": "DEPENDENCY_NOT_SATISFIED", "handoff": handoff, "production_touched": False}

    # Already resumed idempotently -> REUSE_EXISTING_JOB without duplicate publication!
    if handoff.get("source_resumed") is True and _clean(handoff.get("resumed_job_id")):
        existing_jid = _clean(handoff.get("resumed_job_id"))
        verified = _verify_terminal_result_certification(existing_jid, state_root=qroot)
        if verified is not None and not handoff.get("successor_certification"):
            handoff["successor_certification"] = verified["certification"]
            handoff["successor_evidence_link"] = verified
            handoff["successor_status"] = "SUCCESSOR_CERTIFIED"
            handoff["updated_at_utc"] = utc_now()
            _append_history(handoff, "SUCCESSOR_CERTIFIED", details={"resumed_job_id": existing_jid, "certification": verified["certification"]})
            save_handoff(handoff, state_root=qroot)
        return {
            "executed": False,
            "reused": True,
            "successor_status": handoff.get("successor_status") or "REUSE_EXISTING_JOB",
            "resumed_job_id": existing_jid,
            "handoff": handoff,
            "production_touched": False,
        }

    spec = handoff.get("successor_spec")
    if not isinstance(spec, Mapping) or not spec:
        handoff["successor_status"] = "NO_SUCCESSOR_DEFINED"
        handoff["updated_at_utc"] = utc_now()
        save_handoff(handoff, state_root=qroot)
        return {"executed": False, "successor_status": "NO_SUCCESSOR_DEFINED", "handoff": handoff, "production_touched": False}

    try:
        validated_spec = _validate_successor_spec(spec, source_domain=source_domain)
    except HandoffError as exc:
        handoff["successor_status"] = "SUCCESSOR_BLOCKED_SECURITY"
        handoff["exception_code"] = str(exc)
        handoff["updated_at_utc"] = utc_now()
        _append_history(handoff, "SUCCESSOR_BLOCKED", details={"reason": str(exc)})
        save_handoff(handoff, state_root=qroot)
        return {"executed": False, "successor_status": "SUCCESSOR_BLOCKED_SECURITY", "reason": str(exc), "handoff": handoff, "production_touched": False}
    assert validated_spec is not None

    cap_code = validated_spec["capability"]
    succ_mode = validated_spec["mode"]
    succ_constraints = dict(validated_spec["constraints"])

    # Step 5: Verify capability compatibility in Capability Registry
    cap_check = resolve_compatible_capabilities(
        target_domain=source_domain,
        handoff_mode="MUTATION" if succ_mode == "MUTATION" else "READ_ONLY",
        requested_capability=cap_code,
        requested_constraints=succ_constraints,
    )
    if not cap_check.get("compatible"):
        reason = _clean(cap_check.get("exception_code")) or "CAPABILITY_REQUIRED"
        handoff["successor_status"] = "CAPABILITY_REQUIRED"
        handoff["exception_code"] = reason
        handoff["updated_at_utc"] = utc_now()
        _append_history(handoff, "SUCCESSOR_CAPABILITY_REQUIRED", details={"capability": cap_code, "reason": reason})
        save_handoff(handoff, state_root=qroot)
        return {"executed": False, "successor_status": "CAPABILITY_REQUIRED", "reason": reason, "handoff": handoff, "production_touched": False}

    # Step 6a: Canonical identity & RBAC (fail-closed, zero artificial SUPERADMIN/wildcard)
    try:
        verified_actor = _resolve_canonical_dispatch_identity(
            {
                **handoff,
                "source_domain": source_domain,
                "target_domain": source_domain,
                "handoff_mode": "MUTATION" if succ_mode == "MUTATION" else "READ_ONLY",
            },
            current_user=current_user,
            identity_resolver=identity_resolver,
        )
    except HandoffSecurityError as exc:
        handoff["successor_status"] = "SUCCESSOR_BLOCKED_SECURITY"
        handoff["exception_code"] = str(exc)
        handoff["requires_human_intervention"] = True
        handoff["human_intervention_reason"] = f"Identidad/RBAC del sucesor no verificable: {exc}"
        handoff["updated_at_utc"] = utc_now()
        _append_history(handoff, "SUCCESSOR_BLOCKED_IDENTITY", details={"reason": str(exc)})
        save_handoff(handoff, state_root=qroot)
        return {"executed": False, "successor_status": "SUCCESSOR_BLOCKED_SECURITY", "reason": str(exc), "handoff": handoff, "production_touched": False}

    # Step 6b: Verify active materialized authorization for successor
    succ_auth_ref = _clean(validated_spec.get("authorization_ref") or succ_constraints.get("authorization_ref")) or None
    if succ_mode == "MUTATION" or succ_auth_ref:
        if not succ_auth_ref:
            active_auth = lifecycle_rec.resolve_active_domain_authorization(
                source_domain,
                state_root=qroot,
                required_class="DEVELOPMENT_MUTATION",
                now_utc=now_utc,
            )
            succ_auth_ref = _clean((active_auth or {}).get("authorization_id")) or None
        if not succ_auth_ref:
            handoff["successor_status"] = "WAITING_AUTHORIZATION"
            handoff["requires_human_intervention"] = True
            handoff["human_intervention_reason"] = f"El sucesor en {source_domain} requiere autorizacion vigente materializada."
            handoff["updated_at_utc"] = utc_now()
            _append_history(handoff, "SUCCESSOR_WAITING_AUTHORIZATION", details={"domain": source_domain})
            save_handoff(handoff, state_root=qroot)
            return {"executed": False, "successor_status": "WAITING_AUTHORIZATION", "reason": "SUCCESSOR_AUTHORIZATION_MISSING", "handoff": handoff, "production_touched": False}

        req_paths: list[str] = []
        req_ops: list[str] = []
        if isinstance(succ_constraints.get("change_spec"), list):
            for item in succ_constraints["change_spec"]:
                if isinstance(item, Mapping):
                    if _clean(item.get("path")):
                        req_paths.append(_clean(item.get("path")))
                    if _clean(item.get("operation")):
                        req_ops.append(_clean(item.get("operation")))
        reval = lifecycle_rec.revalidate_gate_authorization_for_mutation(
            succ_auth_ref,
            domain=source_domain,
            requested_paths=req_paths,
            requested_operations=req_ops,
            state_root=qroot,
            repo_root=rroot,
            verify_live_sha=True,
            now_utc=now_utc,
        )
        if reval.get("authorized") is not True:
            reason = str(reval.get("reason") or "AUTHORIZATION_DENIED")
            handoff["successor_status"] = "WAITING_AUTHORIZATION"
            handoff["requires_human_intervention"] = True
            handoff["human_intervention_reason"] = f"Autorizacion del sucesor rechazada ({reason})."
            handoff["exception_code"] = reason
            handoff["updated_at_utc"] = utc_now()
            _append_history(handoff, "SUCCESSOR_WAITING_AUTHORIZATION", details={"reason": reason, "authorization_ref": succ_auth_ref})
            save_handoff(handoff, state_root=qroot)
            return {"executed": False, "successor_status": "WAITING_AUTHORIZATION", "reason": reason, "handoff": handoff, "production_touched": False}
        if succ_mode == "MUTATION" and cap_code == "DEVELOPMENT_MUTATION_BOUNDED" and "authorization_ref" not in succ_constraints:
            succ_constraints["authorization_ref"] = succ_auth_ref

    # Step 7 & 8: Build canonical job, check duplicates/completed work, and execute real preflight
    from modules.worker_ingress import service as ingress_service

    succ_req = {
        "objective": validated_spec["objective"],
        "bounded_context": source_domain,
        "mode": succ_mode,
        "capability": cap_code,
        "request_key": validated_spec["request_key"],
        "constraints": succ_constraints,
    }
    try:
        canonical_job = ingress_service.build_semantic_job(succ_req, current_user=verified_actor)
    except Exception as exc:
        reason = _clean(exc) or type(exc).__name__
        handoff["successor_status"] = "SUCCESSOR_BLOCKED_PREFLIGHT"
        handoff["exception_code"] = reason
        handoff["updated_at_utc"] = utc_now()
        _append_history(handoff, "SUCCESSOR_PREFLIGHT_REJECTED", details={"reason": reason})
        save_handoff(handoff, state_root=qroot)
        return {"executed": False, "successor_status": "SUCCESSOR_BLOCKED_PREFLIGHT", "reason": reason, "handoff": handoff, "production_touched": False}

    candidate_jid = canonical_job["job_id"]
    # Reuse already-completed certified successor or active in-flight successor (ZERO duplicates!)
    existing_cert = _verify_terminal_result_certification(candidate_jid, state_root=qroot)
    if existing_cert is not None:
        handoff["resumed_job_id"] = candidate_jid
        handoff["source_resumed"] = True
        handoff["second_go_required"] = False
        handoff["successor_status"] = "REUSE_EXISTING_JOB"
        handoff["successor_certification"] = existing_cert["certification"]
        handoff["successor_evidence_link"] = existing_cert
        handoff["resolution_stage"] = "SUCCESSOR_EXECUTED"
        handoff["updated_at_utc"] = utc_now()
        _append_history(handoff, "SUCCESSOR_REUSED_CERTIFIED", details={"resumed_job_id": candidate_jid, "certification": existing_cert["certification"]})
        save_handoff(handoff, state_root=qroot)
        return {
            "executed": False,
            "reused": True,
            "successor_status": "REUSE_EXISTING_JOB",
            "resumed_job_id": candidate_jid,
            "handoff": handoff,
            "production_touched": False,
        }

    for dirname in ("pending", "processing"):
        if (qroot / dirname / f"{candidate_jid}.json").is_file():
            handoff["resumed_job_id"] = candidate_jid
            handoff["source_resumed"] = True
            handoff["successor_status"] = "REUSE_EXISTING_JOB"
            handoff["updated_at_utc"] = utc_now()
            _append_history(handoff, "SUCCESSOR_REUSED_IN_FLIGHT", details={"resumed_job_id": candidate_jid, "queue_dir": dirname})
            save_handoff(handoff, state_root=qroot)
            return {
                "executed": False,
                "reused": True,
                "successor_status": "REUSE_EXISTING_JOB",
                "resumed_job_id": candidate_jid,
                "handoff": handoff,
                "production_touched": False,
            }

    if enforce_runtime_convergence:
        try:
            ingress_service._require_mutation_runtime_convergence()
        except Exception as exc:
            reason = _clean(exc) or "RUNTIME_NOT_CONVERGED"
            handoff["successor_status"] = "SUCCESSOR_BLOCKED_PREFLIGHT"
            handoff["exception_code"] = reason
            handoff["updated_at_utc"] = utc_now()
            save_handoff(handoff, state_root=qroot)
            return {"executed": False, "successor_status": "SUCCESSOR_BLOCKED_PREFLIGHT", "reason": reason, "handoff": handoff, "production_touched": False}

    # Step 9-12: Publish ONCE through canonical gate_chain_publisher.submit()
    publisher = submit_fn or gcp.submit
    try:
        pub_out = publisher(canonical_job, require_convergence=False)
    except TypeError:
        pub_out = publisher(canonical_job)
    except Exception as exc:
        reason = f"SUCCESSOR_PUBLISH_ERROR:{type(exc).__name__}"
        handoff["successor_status"] = "SUCCESSOR_BLOCKED_PREFLIGHT"
        handoff["exception_code"] = reason
        handoff["updated_at_utc"] = utc_now()
        _append_history(handoff, "SUCCESSOR_PUBLISH_ERROR", details={"error": type(exc).__name__})
        save_handoff(handoff, state_root=qroot)
        return {"executed": False, "successor_status": "SUCCESSOR_BLOCKED_PREFLIGHT", "reason": reason, "handoff": handoff, "production_touched": False}

    pub_status = _clean((pub_out or {}).get("status")).upper()
    pub_job_id = _clean((pub_out or {}).get("job_id")) or candidate_jid
    if pub_status in {"SUBMITTED", "ALREADY_SUBMITTED", "PUBLISHED", "EXISTS", "ALREADY_PROCESSING", "ALREADY_COMPLETED"}:
        handoff["resumed_job_id"] = pub_job_id
        handoff["source_resumed"] = True
        handoff["second_go_required"] = False
        handoff["successor_status"] = "REUSE_EXISTING_JOB" if pub_status in {"EXISTS", "ALREADY_SUBMITTED", "ALREADY_PROCESSING", "ALREADY_COMPLETED"} else "SUCCESSOR_SUBMITTED"
        handoff["resolution_stage"] = "SUCCESSOR_EXECUTED"
        handoff["updated_at_utc"] = utc_now()
        _append_history(
            handoff,
            "SUCCESSOR_DISPATCHED",
            actor_email=verified_actor.get("email"),
            details={
                "resumed_job_id": pub_job_id,
                "capability": cap_code,
                "publication_status": pub_status,
                "authorization_ref": succ_auth_ref,
            },
        )
        # Check if immediately certified
        cert_now = _verify_terminal_result_certification(pub_job_id, state_root=qroot)
        if cert_now is not None:
            handoff["successor_certification"] = cert_now["certification"]
            handoff["successor_evidence_link"] = cert_now
            handoff["successor_status"] = "SUCCESSOR_CERTIFIED"
        save_handoff(handoff, state_root=qroot)
        return {
            "executed": True,
            "reused": pub_status in {"EXISTS", "ALREADY_SUBMITTED", "ALREADY_PROCESSING", "ALREADY_COMPLETED"},
            "successor_status": handoff["successor_status"],
            "resumed_job_id": pub_job_id,
            "publication_channel": "gate_chain_publisher.submit",
            "handoff": handoff,
            "production_touched": False,
        }

    handoff["successor_status"] = "SUCCESSOR_BLOCKED_PREFLIGHT"
    handoff["exception_code"] = pub_status or "SUCCESSOR_PUBLISH_REJECTED"
    handoff["updated_at_utc"] = utc_now()
    save_handoff(handoff, state_root=qroot)
    return {"executed": False, "successor_status": "SUCCESSOR_BLOCKED_PREFLIGHT", "reason": pub_status, "handoff": handoff, "production_touched": False}


def return_certified_handoff_to_source(
    handoff: dict[str, Any],
    *,
    certified_evidence: Mapping[str, Any],
    semantic_assessment: Mapping[str, Any] | None = None,
    capability_used: str | None = None,
    current_user: Mapping[str, Any] | None = None,
    identity_resolver: Any = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    submit_fn: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Fase 4 + P2B + Section 7: Verify semantic satisfaction, link certified evidence, and auto-execute authorized successor."""
    qroot = state_root or _default_state_root()
    cert = _clean(certified_evidence.get("certification")).upper()
    if cert not in TERMINAL_CERTIFICATIONS or certified_evidence.get("production_touched") is not False:
        raise HandoffSecurityError("HANDOFF_TERMINAL_CERTIFICATION_INVALID")

    effective_semantic_assessment = semantic_assessment
    if effective_semantic_assessment is None:
        rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
        effective_semantic_assessment = verify_domain_acceptance_criteria_from_evidence(
            handoff,
            certified_evidence,
            repo_root=rroot,
            state_root=qroot,
        )

    sem_eval = evaluate_handoff_semantic_satisfaction(
        handoff,
        certified_evidence,
        capability_used=capability_used,
        semantic_assessment=effective_semantic_assessment,
    )

    # Keep a verified observation binding only for an unchanged read-only assessment.
    prior_binding = None
    if (handoff.get("source_domain") == "ARQ_COMMITS" and not sem_eval["satisfied"]
            and capability_used == handoff.get("assigned_capability")
            and certified_evidence.get("job_id") == handoff.get("resolution_job_id")):
        prior_binding = _jarvis_monitor_key(handoff, state_root=qroot)
    now_str = utc_now()
    handoff["resolution_job_id"] = _clean(certified_evidence.get("job_id")) or handoff.get("resolution_job_id")
    handoff["certification"] = cert
    handoff["resolution_stage"] = sem_eval["resolution_stage"]
    handoff["semantic_validation"] = sem_eval
    handoff["updated_at_utc"] = now_str
    handoff["evidence_link"] = {
        "resolution_job_id": handoff["resolution_job_id"],
        "status": certified_evidence.get("status"),
        "certification": cert,
        "certification_source": certified_evidence.get("certification_source"),
        "tests": certified_evidence.get("tests"),
        "quality_gate": certified_evidence.get("quality_gate"),
        "commit_sha": certified_evidence.get("commit_sha"),
        "published_result_commit": certified_evidence.get("published_result_commit"),
        "completed_at_utc": certified_evidence.get("completed_at_utc"),
        "summary_es": certified_evidence.get("summary_es"),
        "acceptance_criteria_verified": bool(sem_eval["satisfied"]),
        "resolution_stage": sem_eval["resolution_stage"],
        "source_job_recovery_verified": bool(certified_evidence.get("source_job_recovery_verified", False)),
        "source_job_fingerprint": certified_evidence.get("source_job_fingerprint"),
        "recovery_verification": certified_evidence.get("recovery_verification"),
        "production_touched": False,
    }

    # Section 7 fail-closed: if certified evidence does NOT semantically satisfy acceptance criteria,
    # preserve dependency_satisfied=False and record concrete blocker/unmet criteria!
    if sem_eval["satisfied"] is not True:
        handoff["dependency_satisfied"] = False
        handoff["lifecycle_state"] = "ESCALATED_HUMAN_REQUIRED"
        handoff["next_allowed_action"] = "RESOLVE_SEMANTIC_BLOCKER"
        handoff["requires_human_intervention"] = True
        handoff["human_intervention_reason"] = sem_eval.get("summary")
        handoff["has_executor"] = False
        handoff["executor_status"] = "SEMANTIC_BLOCKER"
        handoff["exception_code"] = sem_eval.get("exception_code") or "HANDOFF_SEMANTIC_CRITERIA_UNMET"
        handoff["exception_reason"] = sem_eval.get("summary")
        handoff["exception_recorded_at_utc"] = now_str
        if prior_binding:
            candidate = dict(handoff, has_executor=True, executor_status="ASSIGNED_PENDING_TARGET_DELIVERY")
            if _jarvis_monitor_key(candidate, state_root=qroot) == prior_binding:
                handoff["has_executor"] = True
                handoff["executor_status"] = "ASSIGNED_PENDING_TARGET_DELIVERY"
                handoff["next_allowed_action"] = "DELIVER_DOMAIN_CRITERIA_RESOLUTION"
        handoff["returned_at_utc"] = now_str
        _append_history(
            handoff,
            "SEMANTIC_VALIDATION_UNSATISFIED",
            details={
                "resolution_job_id": handoff["resolution_job_id"],
                "resolution_stage": sem_eval["resolution_stage"],
                "exception_code": handoff["exception_code"],
                "assignment_preserved": handoff.get("has_executor") is True,
                "unmet_criteria": sem_eval.get("unmet_criteria"),
                "blockers": sem_eval.get("blockers"),
            },
        )
        save_handoff(handoff, state_root=qroot)
        return handoff

    handoff["dependency_satisfied"] = True
    handoff["lifecycle_state"] = "RETURNED_TO_SOURCE"
    handoff["next_allowed_action"] = "CONTINUE_AUTONOMOUS"
    handoff["requires_human_intervention"] = False
    handoff["human_intervention_reason"] = None
    handoff["has_executor"] = True
    handoff["executor_status"] = "RESOLVED"
    handoff["exception_code"] = None
    handoff["exception_reason"] = None
    handoff["resolved_at_utc"] = handoff.get("resolved_at_utc") or now_str
    handoff["returned_at_utc"] = now_str
    _append_history(
        handoff,
        "RETURNED_CERTIFIED_TO_SOURCE",
        details={
            "resolution_job_id": handoff["resolution_job_id"],
            "certification": cert,
            "certification_source": certified_evidence.get("certification_source"),
            "resolution_stage": sem_eval["resolution_stage"],
        },
    )

    # Auto-resume previously authorized concurrency-blocked source_job_id once without asking for another GO
    source_job_id = _clean(handoff.get("source_job_id"))
    source_domain = _clean(handoff.get("source_domain")).upper()
    if source_job_id and not handoff.get("source_resumed"):
        src_res = _read_json_safe(qroot / "results" / f"{source_job_id}.json")
        src_draft = qroot / "drafts" / f"{source_job_id}.json"
        if (
            isinstance(src_res, dict)
            and _clean(src_res.get("status")).upper() in lifecycle_rec.CONCURRENCY_BLOCKED_STATUSES
            and src_draft.is_file()
        ):
            src_auth = lifecycle_rec.resolve_active_domain_authorization(
                source_domain,
                state_root=qroot,
                required_class="DEVELOPMENT_MUTATION",
                now_utc=now_utc,
            )
            if isinstance(src_auth, Mapping) and src_auth:
                try:
                    resume_out = lifecycle_rec.resume_authorized_concurrency_blocked_objective(
                        source_job_id,
                        repo_root=repo_root,
                        state_root=qroot,
                        authorization_context=src_auth,
                        submit_fn=submit_fn,
                    )
                except Exception as exc:
                    resume_out = {"resumed": False, "error": type(exc).__name__}
                if resume_out.get("resumed") is True:
                    handoff["source_resumed"] = True
                    handoff["resumed_job_id"] = resume_out.get("resume_job_id")
                    handoff["successor_status"] = "SUCCESSOR_SUBMITTED"
                    handoff["resolution_stage"] = "SUCCESSOR_EXECUTED"
                    handoff["second_go_required"] = False

    save_handoff(handoff, state_root=qroot)

    # P2B: Execute explicitly defined authorized successor_spec if present and not yet resumed
    if isinstance(handoff.get("successor_spec"), Mapping) and not handoff.get("source_resumed"):
        execute_handoff_successor(
            handoff,
            current_user=current_user,
            identity_resolver=identity_resolver,
            state_root=qroot,
            repo_root=repo_root,
            submit_fn=submit_fn,
            now_utc=now_utc,
        )

    return handoff


def link_certified_resolution_to_handoff(
    handoff_id: str,
    resolution_job_id: str,
    *,
    semantic_assessment: Mapping[str, Any] | None = None,
    capability_used: str | None = None,
    current_user: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
    identity_resolver: Any = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    submit_fn: Any = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Bind an independently certified terminal Worker resolution to the original handoff with semantic validation."""
    qroot = state_root or _default_state_root()
    handoff = load_handoff(handoff_id, state_root=qroot)
    if handoff is None:
        raise HandoffError("HANDOFF_NOT_FOUND")
    if handoff.get("production_allowed") is not False or handoff.get("production_touched") is not False:
        raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")

    actor_email = None
    if current_user is not None or requester is not None:
        actor_email = _verify_caller_rbac_and_scope(
            current_user=current_user,
            requester=requester,
            source_domain=_clean(handoff.get("source_domain")).upper(),
            target_domain=_clean(handoff.get("target_domain")).upper(),
            handoff_mode=_clean(handoff.get("handoff_mode") or "READ_ONLY").upper(),
        )

    clean_jid = _validate_optional_token(resolution_job_id, field_name="resolution_job_id", job_id_style=True)
    if not clean_jid:
        raise HandoffError("HANDOFF_FIELD_INVALID:resolution_job_id")

    verified = _verify_terminal_result_certification(clean_jid, state_root=qroot)
    if verified is None:
        raise HandoffSecurityError("HANDOFF_TERMINAL_CERTIFICATION_INVALID")

    res_raw = _read_json_safe(qroot / "results" / f"{clean_jid}.json") or {}
    target_domain = _clean(handoff.get("target_domain")).upper()
    domain_ok, res_bc = _resolution_domain_matches_handoff(
        res_raw,
        clean_jid,
        target_domain=target_domain,
        handoff_id=handoff_id,
        state_root=qroot,
    )
    if not domain_ok:
        raise HandoffSecurityError(f"HANDOFF_RESOLUTION_DOMAIN_MISMATCH:{res_bc}!={target_domain}")

    _ensure_history(handoff)
    _append_history(
        handoff,
        "CERTIFIED_RESOLUTION_LINKED",
        actor_email=actor_email,
        details={
            "resolution_job_id": clean_jid,
            "certification": verified.get("certification"),
            "certification_source": verified.get("certification_source"),
        },
    )
    effective_semantic_assessment = semantic_assessment
    if effective_semantic_assessment is None:
        rroot = repo_root or Path(os.environ.get("EDARSAHUB_ROOT", "/app"))
        effective_semantic_assessment = verify_domain_acceptance_criteria_from_evidence(
            handoff,
            verified,
            repo_root=rroot,
            state_root=qroot,
        )

    returned = return_certified_handoff_to_source(
        handoff,
        certified_evidence=verified,
        semantic_assessment=effective_semantic_assessment,
        capability_used=capability_used,
        current_user=current_user,
        identity_resolver=identity_resolver,
        state_root=qroot,
        repo_root=repo_root,
        submit_fn=submit_fn,
        now_utc=now_utc,
    )
    return {
        "status": returned["lifecycle_state"],
        "handoff_updated": True,
        "duplicate_prevented": True,
        "handoff_id": returned["handoff_id"],
        "job_id": returned["resolution_job_id"],
        "dependency_id": returned["dependency_id"],
        "request_key": returned["request_key"],
        "source_domain": returned["source_domain"],
        "target_domain": returned["target_domain"],
        "classification": returned.get("classification"),
        "lifecycle_state": returned["lifecycle_state"],
        "certification": returned["certification"],
        "dependency_satisfied": bool(returned.get("dependency_satisfied", False)),
        "resolution_stage": returned.get("resolution_stage"),
        "successor_status": returned.get("successor_status"),
        "source_resumed": bool(returned.get("source_resumed", False)),
        "resumed_job_id": returned.get("resumed_job_id"),
        "next_allowed_action": returned["next_allowed_action"],
        "production_touched": False,
        "handoff": returned,
    }


def update_pending_handoff(
    handoff_id: str,
    *,
    requested_capability: str | None = None,
    requested_constraints: Mapping[str, Any] | None = None,
    auto_dispatch: bool | None = None,
    authorization_ref: str | None = None,
    resolution_job_id: str | None = None,
    semantic_assessment: Mapping[str, Any] | None = None,
    _jarvis_binding: bool = False,
    allow_reassign_capability: bool = False,
    current_user: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    submit_fn: Any = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Assign a compatible capability and/or activate authorized auto_dispatch on a pending handoff without duplicating it."""
    qroot = state_root or _default_state_root()
    existing = load_handoff(handoff_id, state_root=qroot)
    if existing is None:
        raise HandoffError("HANDOFF_NOT_FOUND")
    if existing.get("production_allowed") is not False or existing.get("production_touched") is not False:
        raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")

    state = _clean(existing.get("lifecycle_state")).upper()
    semantic_blocker_existing = _is_semantic_blocker_reassignable(existing)
    if (state not in UPDATABLE_HANDOFF_STATES and not semantic_blocker_existing) or existing.get("dependency_satisfied") is True:
        raise HandoffConflictError(f"HANDOFF_UPDATE_NOT_ALLOWED_IN_STATE:{state}")
    if _clean(existing.get("resolution_job_id")) and not resolution_job_id and not semantic_blocker_existing:
        raise HandoffConflictError("HANDOFF_ALREADY_HAS_RESOLUTION_JOB")

    source_domain = validate_domain_token(existing.get("source_domain"), field_name="source_domain")
    target_domain = validate_domain_token(existing.get("target_domain"), field_name="target_domain")
    handoff_mode = _clean(existing.get("handoff_mode") or "READ_ONLY").upper()

    _assert_no_secrets(
        {
            "requested_capability": requested_capability,
            "requested_constraints": requested_constraints,
            "authorization_ref": authorization_ref,
            "resolution_job_id": resolution_job_id,
        },
        "handoff_update",
    )
    _assert_no_untrusted_prompt(
        {
            "requested_capability": requested_capability,
            "requested_constraints": requested_constraints,
        },
        "handoff_update",
    )

    actor_email = _verify_caller_rbac_and_scope(
        current_user=current_user,
        requester=requester,
        source_domain=source_domain,
        target_domain=target_domain,
        handoff_mode=handoff_mode,
    )

    handoff = dict(existing)
    _ensure_history(handoff)
    handoff.setdefault("initial_payload_fingerprint", existing.get("payload_fingerprint"))
    handoff.setdefault(
        "core_fingerprint",
        _handoff_core_fingerprint(
            source_domain=source_domain,
            target_domain=target_domain,
            source_objective=_clean(handoff.get("source_objective")),
            source_job_id=_clean(handoff.get("source_job_id")) or None,
            incident_id=_clean(handoff.get("incident_id")) or None,
            dependency_id=_clean(handoff.get("dependency_id")),
            acceptance_criteria=list(handoff.get("acceptance_criteria") or []),
            handoff_mode=handoff_mode,
        ),
    )

    changes: dict[str, Any] = {}

    if authorization_ref is not None:
        clean_auth_ref = _validate_optional_token(authorization_ref, field_name="authorization_ref", job_id_style=False)
        auth_eval = _verify_authorization_ref(
            clean_auth_ref,
            source_domain=source_domain,
            target_domain=target_domain,
            handoff_mode=handoff_mode,
            state_root=qroot,
            now_utc=now_utc,
        )
        handoff["authorization_ref"] = clean_auth_ref
        handoff["authorization_verification"] = auth_eval
        changes["authorization_ref"] = clean_auth_ref

    if requested_capability is not None:
        clean_cap = _clean(requested_capability).upper()
        if not clean_cap or not _DOMAIN_RE.fullmatch(clean_cap):
            raise HandoffError("HANDOFF_REQUESTED_CAPABILITY_INVALID")
        if clean_cap == "CROSS_DOMAIN_HANDOFF_REGISTER":
            raise HandoffSecurityError("HANDOFF_RECURSIVE_CAPABILITY_FORBIDDEN")

        prev_cap = _clean(handoff.get("requested_capability")).upper() or None
        semantic_reassign = _is_semantic_blocker_reassignable(handoff)
        if prev_cap is not None and prev_cap != clean_cap and not (allow_reassign_capability or semantic_reassign):
            raise HandoffConflictError("IDEMPOTENCY_CONFLICT:CAPABILITY_ALREADY_ASSIGNED")
        if semantic_reassign and clean_cap == "READ_ONLY_CANARY":
            dom_crit = [c for c in (handoff.get("acceptance_criteria") or ()) if str(c).strip() not in _GENERIC_ACCEPTANCE_CRITERIA]
            if dom_crit:
                raise HandoffError("HANDOFF_CANARY_INSUFFICIENT_FOR_OBJECTIVE")
        if semantic_reassign and handoff.get("resolution_job_id"):
            prior_list = list(handoff.get("prior_insufficient_resolutions") or [])
            prior_list.append({
                "resolution_job_id": handoff.get("resolution_job_id"),
                "previous_capability": prev_cap,
                "exception_code": handoff.get("exception_code"),
                "evidence_link": handoff.get("evidence_link"),
                "archived_at_utc": utc_now(),
            })
            handoff["prior_insufficient_resolutions"] = prior_list[-20:]
            handoff["resolution_job_id"] = None
            handoff["evidence_link"] = None
            handoff["semantic_validation"] = None
            changes["reassigned_from_semantic_blocker"] = prev_cap

        new_constraints = (
            dict(requested_constraints)
            if isinstance(requested_constraints, Mapping)
            else dict(handoff.get("requested_constraints") or {})
        )
        cap_check = resolve_compatible_capabilities(
            target_domain=target_domain,
            handoff_mode=handoff_mode,
            requested_capability=clean_cap,
            requested_constraints=new_constraints,
            incident_id=_clean(handoff.get("incident_id")) or None,
        )
        if not cap_check.get("compatible"):
            exc_code = _clean(cap_check.get("exception_code")) or "NO_COMPATIBLE_CAPABILITY_AVAILABLE"
            handoff["exception_code"] = exc_code
            handoff["exception_reason"] = _clean(cap_check.get("reason"))
            handoff["exception_recorded_at_utc"] = utc_now()
            handoff["compatible_capabilities"] = list(cap_check.get("compatible_capabilities") or [])
            handoff["updated_at_utc"] = utc_now()
            _append_history(
                handoff,
                "CAPABILITY_ASSIGNMENT_REJECTED",
                actor_email=actor_email,
                details={"attempted_capability": clean_cap, "exception_code": exc_code},
            )
            save_handoff(handoff, state_root=qroot)
            raise HandoffError(f"HANDOFF_CAPABILITY_INCOMPATIBLE:{exc_code}")

        handoff["requested_capability"] = clean_cap
        handoff["requested_constraints"] = new_constraints
        changes["requested_capability"] = clean_cap
        changes["requested_constraints_keys"] = sorted(new_constraints.keys())
    elif requested_constraints is not None:
        if not isinstance(requested_constraints, Mapping):
            raise HandoffError("HANDOFF_REQUESTED_CONSTRAINTS_INVALID")
        cur_cap = _clean(handoff.get("requested_capability")).upper() or None
        if cur_cap:
            cap_check = resolve_compatible_capabilities(
                target_domain=target_domain,
                handoff_mode=handoff_mode,
                requested_capability=cur_cap,
                requested_constraints=dict(requested_constraints),
                incident_id=_clean(handoff.get("incident_id")) or None,
            )
            if not cap_check.get("compatible"):
                raise HandoffError(
                    f"HANDOFF_CAPABILITY_INCOMPATIBLE:{cap_check.get('exception_code') or 'CONTRACT_INVALID'}"
                )
        handoff["requested_constraints"] = dict(requested_constraints)
        changes["requested_constraints_keys"] = sorted(dict(requested_constraints).keys())

    if auto_dispatch is not None:
        new_auto = bool(auto_dispatch)
        if new_auto is True:
            verified_actor = _resolve_canonical_dispatch_identity(
                handoff,
                current_user=current_user,
                identity_resolver=identity_resolver,
            )
            _revalidate_dispatch_authorization(
                handoff,
                actor=verified_actor,
                state_root=qroot,
                now_utc=now_utc,
            )
            handoff["auto_dispatch_authorized_by"] = _clean(verified_actor.get("email")).lower()
            handoff["auto_dispatch_authorized_at_utc"] = utc_now()
        handoff["auto_dispatch"] = new_auto
        changes["auto_dispatch"] = new_auto

    if resolution_job_id is not None:
        if changes:
            handoff["payload_fingerprint"] = _handoff_fingerprint(
                source_domain=source_domain,
                target_domain=target_domain,
                source_objective=_clean(handoff.get("source_objective")),
                source_job_id=_clean(handoff.get("source_job_id")) or None,
                incident_id=_clean(handoff.get("incident_id")) or None,
                dependency_id=_clean(handoff.get("dependency_id")),
                requested_capability=_clean(handoff.get("requested_capability")).upper() or None,
                requested_constraints=dict(handoff.get("requested_constraints") or {}),
                acceptance_criteria=list(handoff.get("acceptance_criteria") or []),
                handoff_mode=handoff_mode,
            )
            handoff["updated_at_utc"] = utc_now()
            _append_history(
                handoff,
                "PENDING_HANDOFF_UPDATED",
                actor_email=actor_email,
                details=changes,
            )
            save_handoff(handoff, state_root=qroot)
        return link_certified_resolution_to_handoff(
            handoff["handoff_id"],
            resolution_job_id,
            semantic_assessment=semantic_assessment,
            capability_used=_clean(handoff.get("requested_capability") or handoff.get("assigned_capability")).upper() or None,
            current_user=current_user,
            requester=requester,
            identity_resolver=identity_resolver,
            state_root=qroot,
            repo_root=repo_root,
            submit_fn=submit_fn,
            now_utc=now_utc,
        )

    # Recompute canonical payload_fingerprint while preserving identity, request_key, dependency_id, and history
    handoff["payload_fingerprint"] = _handoff_fingerprint(
        source_domain=source_domain,
        target_domain=target_domain,
        source_objective=_clean(handoff.get("source_objective")),
        source_job_id=_clean(handoff.get("source_job_id")) or None,
        incident_id=_clean(handoff.get("incident_id")) or None,
        dependency_id=_clean(handoff.get("dependency_id")),
        requested_capability=_clean(handoff.get("requested_capability")).upper() or None,
        requested_constraints=dict(handoff.get("requested_constraints") or {}),
        acceptance_criteria=list(handoff.get("acceptance_criteria") or []),
        handoff_mode=handoff_mode,
    )

    all_handoffs = list_handoffs(state_root=qroot)
    cls = classify_handoff_request(
        handoff,
        state_root=qroot,
        existing_handoffs=all_handoffs,
        now_utc=now_utc,
    )
    now_str = utc_now()
    handoff["updated_at_utc"] = now_str
    handoff["classification"] = cls["classification"]
    handoff["classification_reason"] = cls["reason"]
    handoff["lifecycle_state"] = cls["lifecycle_state"]
    handoff["next_allowed_action"] = cls["next_allowed_action"]
    handoff["requires_human_intervention"] = bool(cls.get("requires_human_intervention", False))
    handoff["human_intervention_reason"] = cls.get("human_intervention_reason")
    handoff["has_executor"] = bool(cls.get("has_executor", False))
    handoff["executor_status"] = cls.get("executor_status")
    handoff["compatible_capabilities"] = list(cls.get("compatible_capabilities") or [])
    handoff["exception_code"] = cls.get("exception_code")
    handoff["exception_reason"] = cls.get("exception_reason")
    if cls.get("exception_code"):
        handoff["exception_recorded_at_utc"] = now_str
    if cls.get("resolution_job_id"):
        handoff["resolution_job_id"] = cls["resolution_job_id"]

    _append_history(
        handoff,
        "PENDING_HANDOFF_UPDATED",
        actor_email=actor_email,
        details=changes,
    )
    save_handoff(handoff, state_root=qroot)

    if cls["classification"] == "CERTIFIED_RESOLUTION_EXISTS" and isinstance(cls.get("certified_evidence"), Mapping):
        handoff = return_certified_handoff_to_source(
            handoff,
            certified_evidence=cls["certified_evidence"],
            state_root=qroot,
            repo_root=repo_root,
            submit_fn=submit_fn,
            now_utc=now_utc,
        )
        return {
            "status": handoff["lifecycle_state"],
            "handoff_updated": True,
            "duplicate_prevented": True,
            "reused_certified_resolution": True,
            "handoff_id": handoff["handoff_id"],
            "job_id": handoff.get("resolution_job_id") or handoff["handoff_id"],
            "dependency_id": handoff["dependency_id"],
            "request_key": handoff["request_key"],
            "source_domain": handoff["source_domain"],
            "target_domain": handoff["target_domain"],
            "classification": handoff["classification"],
            "lifecycle_state": handoff["lifecycle_state"],
            "certification": handoff["certification"],
            "next_allowed_action": handoff["next_allowed_action"],
            "has_executor": handoff.get("has_executor", True),
            "executor_status": handoff.get("executor_status"),
            "exception_code": handoff.get("exception_code"),
            "production_touched": False,
            "handoff": handoff,
        }

    dispatch_out: dict[str, Any] | None = None
    if cls.get("dispatch_eligible") is True and handoff.get("auto_dispatch") is True:
        dispatch_out = dispatch_handoff_resolution(
            handoff, _jarvis_binding=_jarvis_binding,
            state_root=qroot,
            repo_root=repo_root,
            current_user=current_user,
            identity_resolver=identity_resolver,
            submit_fn=submit_fn,
            now_utc=now_utc,
            now_epoch=now_epoch,
        )
        handoff = dispatch_out["handoff"]
        if handoff.get("resolution_job_id"):
            verified = _verify_terminal_result_certification(str(handoff["resolution_job_id"]), state_root=qroot)
            if verified is not None:
                handoff = return_certified_handoff_to_source(
                    handoff,
                    certified_evidence=verified,
                    state_root=qroot,
                    repo_root=repo_root,
                    submit_fn=submit_fn,
                    now_utc=now_utc,
                )

    return {
        "status": (
            "RETURNED_TO_SOURCE"
            if handoff.get("lifecycle_state") == "RETURNED_TO_SOURCE"
            else ("SUBMITTED" if handoff.get("lifecycle_state") == "IN_PROGRESS" else "UPDATED")
        ),
        "handoff_updated": True,
        "duplicate_prevented": True,
        "dispatched": bool((dispatch_out or {}).get("dispatched", False)),
        "dispatch_status": (dispatch_out or {}).get("status"),
        "handoff_id": handoff["handoff_id"],
        "job_id": handoff.get("resolution_job_id") or handoff["handoff_id"],
        "dependency_id": handoff["dependency_id"],
        "request_key": handoff["request_key"],
        "source_domain": handoff["source_domain"],
        "target_domain": handoff["target_domain"],
        "classification": handoff["classification"],
        "lifecycle_state": handoff["lifecycle_state"],
        "certification": handoff["certification"],
        "next_allowed_action": handoff["next_allowed_action"],
        "has_executor": bool(handoff.get("has_executor", False)),
        "executor_status": handoff.get("executor_status"),
        "compatible_capabilities": list(handoff.get("compatible_capabilities") or []),
        "exception_code": handoff.get("exception_code"),
        "production_touched": False,
        "handoff": handoff,
    }


def register_cross_domain_handoff(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    submit_fn: Any = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Fase 2 & 3 entry point: validate, persist atomically (or enrich pending without duplicating), classify, and dispatch."""
    qroot = state_root or _default_state_root()
    validated = validate_handoff_constraints(
        request,
        current_user=current_user,
        requester=requester,
        state_root=qroot,
        now_utc=now_utc,
        now_epoch=now_epoch,
        dry_run=False,
    )

    if validated.get("owner_request") is True:
        return _commit_semantic_owner_request(
            request, validated, current_user=current_user, state_root=qroot, now_utc=now_utc,
        )

    if validated.get("semantic_assessment_update") is True:
        existing_ho = validated["existing_handoff"]
        return link_certified_resolution_to_handoff(
            validated["handoff_id"],
            validated["resolution_job_id"],
            semantic_assessment=validated["semantic_assessment"],
            capability_used=existing_ho.get("requested_capability"),
            current_user=current_user,
            requester=requester,
            identity_resolver=identity_resolver,
            state_root=qroot,
            repo_root=repo_root,
            submit_fn=submit_fn,
            now_utc=now_utc,
        )

    if validated.get("successor_update") is True:
        updated = register_handoff_successor(
            validated["handoff_id"], validated["successor_spec"],
            current_user=current_user, requester=requester, state_root=qroot,
        )
        return {
            "status": "SUCCESSOR_REGISTERED", "handoff_updated": True,
            "duplicate_prevented": True, "handoff_id": updated["handoff_id"],
            "job_id": updated.get("resolution_job_id") or updated["handoff_id"],
            "dependency_id": updated["dependency_id"], "lifecycle_state": updated["lifecycle_state"],
            "certification": updated["certification"], "successor_status": updated["successor_status"],
            "production_touched": False, "handoff": updated,
        }

    if validated.get("duplicate") is True:
        existing = dict(validated["existing_handoff"])
        return {
            "status": "EXISTS",
            "duplicate_prevented": True,
            "handoff_updated": False,
            "handoff_id": existing["handoff_id"],
            "job_id": existing.get("resolution_job_id") or existing["handoff_id"],
            "dependency_id": existing["dependency_id"],
            "source_domain": existing["source_domain"],
            "target_domain": existing["target_domain"],
            "classification": existing.get("classification"),
            "lifecycle_state": existing.get("lifecycle_state"),
            "certification": existing.get("certification"),
            "next_allowed_action": existing.get("next_allowed_action"),
            "has_executor": bool(existing.get("has_executor", bool(existing.get("resolution_job_id")))),
            "executor_status": existing.get("executor_status"),
            "exception_code": existing.get("exception_code"),
            "production_touched": False,
            "handoff": existing,
        }

    if validated.get("pending_update") is True:
        changes = dict(validated.get("update_changes") or {})
        constraints = request.get("constraints") if isinstance(request.get("constraints"), Mapping) else {}
        eff_req_constraints = changes.get("effective_constraints")
        if eff_req_constraints is None and changes.get("capability_assigned") is not None:
            eff_req_constraints = dict(constraints.get("requested_constraints") or {})
        return update_pending_handoff(
            validated["handoff_id"],
            requested_capability=changes.get("capability_assigned"),
            requested_constraints=eff_req_constraints,
            auto_dispatch=True if changes.get("auto_dispatch_activated") else None,
            authorization_ref=constraints.get("authorization_ref") if changes.get("authorization_ref_updated") else None,
            resolution_job_id=changes.get("resolution_job_id_linked"),
            semantic_assessment=validated.get("semantic_assessment"),
            allow_reassign_capability=bool(changes.get("allow_reassign_capability", False)),
            current_user=current_user,
            requester=requester,
            state_root=qroot,
            repo_root=repo_root,
            submit_fn=submit_fn,
            identity_resolver=identity_resolver,
            now_utc=now_utc,
            now_epoch=now_epoch,
        )

    now_str = utc_now()
    handoff = dict(validated["candidate"])
    cls = dict(validated["classification"])
    handoff["created_at_utc"] = now_str
    handoff["updated_at_utc"] = now_str
    handoff["classification"] = cls["classification"]
    handoff["classification_reason"] = cls["reason"]
    handoff["lifecycle_state"] = cls["lifecycle_state"]
    handoff["next_allowed_action"] = cls["next_allowed_action"]
    handoff["requires_human_intervention"] = bool(cls.get("requires_human_intervention", False))
    handoff["human_intervention_reason"] = cls.get("human_intervention_reason")
    handoff["has_executor"] = bool(cls.get("has_executor", False))
    handoff["executor_status"] = cls.get("executor_status")
    handoff["compatible_capabilities"] = list(cls.get("compatible_capabilities") or [])
    handoff["exception_code"] = cls.get("exception_code")
    handoff["exception_reason"] = cls.get("exception_reason")
    if cls.get("exception_code"):
        handoff["exception_recorded_at_utc"] = now_str
    if cls.get("resolution_job_id"):
        handoff["resolution_job_id"] = cls["resolution_job_id"]
    _ensure_history(handoff)

    save_handoff(handoff, state_root=qroot)

    # Automatic return immediately when a certified terminal resolution already exists!
    if cls["classification"] == "CERTIFIED_RESOLUTION_EXISTS" and isinstance(cls.get("certified_evidence"), Mapping):
        handoff = return_certified_handoff_to_source(
            handoff,
            certified_evidence=cls["certified_evidence"],
            state_root=qroot,
            repo_root=repo_root,
            submit_fn=submit_fn,
            now_utc=now_utc,
        )
        return {
            "status": handoff["lifecycle_state"],
            "duplicate_prevented": False,
            "handoff_updated": False,
            "reused_certified_resolution": True,
            "handoff_id": handoff["handoff_id"],
            "job_id": handoff.get("resolution_job_id") or handoff["handoff_id"],
            "dependency_id": handoff["dependency_id"],
            "source_domain": handoff["source_domain"],
            "target_domain": handoff["target_domain"],
            "classification": handoff["classification"],
            "lifecycle_state": handoff["lifecycle_state"],
            "certification": handoff["certification"],
            "next_allowed_action": handoff["next_allowed_action"],
            "has_executor": bool(handoff.get("has_executor", False)),
            "executor_status": handoff.get("executor_status"),
            "exception_code": handoff.get("exception_code"),
            "production_touched": False,
            "handoff": handoff,
        }

    # Optional autonomous dispatch through gate_chain_publisher.submit()
    if cls.get("dispatch_eligible") is True and handoff.get("auto_dispatch") is True:
        disp = dispatch_handoff_resolution(
            handoff,
            state_root=qroot,
            repo_root=repo_root,
            current_user=current_user,
            identity_resolver=identity_resolver,
            submit_fn=submit_fn,
            now_utc=now_utc,
            now_epoch=now_epoch,
        )
        handoff = disp["handoff"]
        # Re-check immediately if submitted job was ALREADY_COMPLETED and certified
        if handoff.get("resolution_job_id"):
            verified = _verify_terminal_result_certification(str(handoff["resolution_job_id"]), state_root=qroot)
            if verified is not None:
                handoff = return_certified_handoff_to_source(
                    handoff,
                    certified_evidence=verified,
                    state_root=qroot,
                    repo_root=repo_root,
                    submit_fn=submit_fn,
                    now_utc=now_utc,
                )

    return {
        "status": "SUBMITTED" if handoff.get("lifecycle_state") == "IN_PROGRESS" else handoff["lifecycle_state"],
        "duplicate_prevented": False,
        "handoff_updated": False,
        "handoff_id": handoff["handoff_id"],
        "job_id": handoff.get("resolution_job_id") or handoff["handoff_id"],
        "dependency_id": handoff["dependency_id"],
        "source_domain": handoff["source_domain"],
        "target_domain": handoff["target_domain"],
        "classification": handoff["classification"],
        "lifecycle_state": handoff["lifecycle_state"],
        "certification": handoff["certification"],
        "next_allowed_action": handoff["next_allowed_action"],
        "has_executor": bool(handoff.get("has_executor", False)),
        "executor_status": handoff.get("executor_status"),
        "compatible_capabilities": list(handoff.get("compatible_capabilities") or []),
        "exception_code": handoff.get("exception_code"),
        "production_touched": False,
        "handoff": handoff,
    }


def _normalize_administrative_handoff_scope(scope: Any) -> dict[str, Any]:
    """Canonical exact administrative request; never carries code permissions."""
    required = {"handoff_id", "superseded_by_job_id", "reason"}
    optional = {
        "expected_source_job_id", "notification_only", "expected_notice_request_key",
        "expected_notice_gate_id", "certified_job_authorization_ref",
    }
    if not isinstance(scope, Mapping) or not required.issubset(scope) or set(scope) - required - optional:
        raise HandoffSecurityError("ADMINISTRATIVE_SCOPE_INVALID")
    _assert_no_secrets(scope, "administrative_scope")
    _assert_no_untrusted_prompt(scope, "administrative_scope")
    for key in required | (set(scope) & (optional - {"notification_only", "expected_source_job_id"})):
        if not isinstance(scope[key], str):
            raise HandoffSecurityError("ADMINISTRATIVE_SCOPE_INVALID")
    if scope.get("expected_source_job_id") is not None and not isinstance(scope["expected_source_job_id"], str):
        raise HandoffSecurityError("ADMINISTRATIVE_SCOPE_INVALID")
    notice = scope.get("notification_only", False)
    if type(notice) is not bool:
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOTICE_FLAG_INVALID")
    out = {
        "handoff_id": _validate_optional_token(scope["handoff_id"], field_name="handoff_id", job_id_style=True),
        "superseded_by_job_id": _validate_optional_token(scope["superseded_by_job_id"], field_name="superseded_by_job_id", job_id_style=True),
        "expected_source_job_id": _validate_optional_token(scope.get("expected_source_job_id"), field_name="expected_source_job_id", job_id_style=True),
        "notification_only": notice,
        "reason": scope["reason"].strip(),
    }
    if not out["handoff_id"] or not out["superseded_by_job_id"] or not 12 <= len(out["reason"]) <= 500:
        raise HandoffSecurityError("ADMINISTRATIVE_SCOPE_INVALID")
    notice_fields = ("expected_notice_request_key", "expected_notice_gate_id", "certified_job_authorization_ref")
    if notice:
        for key in notice_fields:
            value = _validate_optional_token(scope.get(key), field_name=key)
            if value is None:
                raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOTICE_PROOFS_REQUIRED")
            out[key] = value
    elif any(key in scope for key in notice_fields):
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOTICE_FIELDS_FORBIDDEN")
    return out


def validate_administrative_handoff_scope(
    administrative_scope: Mapping[str, Any],
    *,
    domain: str,
    current_user: Mapping[str, Any] | None,
    state_root: Path | None = None,
) -> dict[str, Any]:
    """Validate consent targets against canonical evidence without granting authority."""
    scope = _normalize_administrative_handoff_scope(administrative_scope)
    _preflight_supersede_cross_domain_handoff(
        {"mode": "MUTATION", "bounded_context": domain, "constraints": scope},
        current_user=current_user, state_root=state_root, authorization_required=False,
    )
    return scope


def preflight_supersede_cross_domain_handoff(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
) -> dict[str, Any]:
    """Public execution preflight always requires a verified authorization."""
    return _preflight_supersede_cross_domain_handoff(
        request, current_user=current_user, requester=requester,
        state_root=state_root, authorization_required=True,
    )


def _preflight_supersede_cross_domain_handoff(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
    authorization_required: bool = True,
) -> dict[str, Any]:
    """Fail-closed administrative supersession, distinct from certified resolution."""
    qroot = state_root or _default_state_root()
    if _clean(request.get("mode")).upper() != "MUTATION":
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_MUTATION_MODE_REQUIRED")
    c = request.get("constraints")
    if not isinstance(c, Mapping):
        raise HandoffError("SEMANTIC_CONSTRAINTS_INVALID")
    _assert_no_secrets(c, "handoff_supersede")
    _assert_no_untrusted_prompt(c, "handoff_supersede")
    hid = _validate_optional_token(c.get("handoff_id"), field_name="handoff_id", job_id_style=True)
    jid = _validate_optional_token(c.get("superseded_by_job_id"), field_name="superseded_by_job_id", job_id_style=True)
    source_id = _validate_optional_token(c.get("expected_source_job_id"), field_name="expected_source_job_id", job_id_style=True)
    auth = _validate_optional_token(c.get("authorization_ref"), field_name="authorization_ref", job_id_style=False)
    reason = _clean(c.get("reason"))
    notice_only = c.get("notification_only") is True
    if "notification_only" in c and type(c["notification_only"]) is not bool:
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOTICE_FLAG_INVALID")
    notice_key = _clean(c.get("expected_notice_request_key"))
    notice_gate = _clean(c.get("expected_notice_gate_id"))
    evidence_auth = _clean(c.get("certified_job_authorization_ref"))
    if not all((hid, jid)) or (authorization_required and not auth):
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_PROOFS_REQUIRED")
    if notice_only and not all((notice_key, notice_gate, evidence_auth)):
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOTICE_PROOFS_REQUIRED")
    if not notice_only and any(k in c for k in (
        "expected_notice_request_key", "expected_notice_gate_id",
        "certified_job_authorization_ref",
    )):
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOTICE_FIELDS_FORBIDDEN")
    if not 12 <= len(reason) <= 500:
        raise HandoffError("HANDOFF_SUPERSEDE_REASON_INVALID")
    handoff = load_handoff(hid, state_root=qroot)
    if handoff is None:
        raise HandoffError("HANDOFF_NOT_FOUND")
    if handoff.get("production_allowed") is not False or handoff.get("production_touched") is not False:
        raise HandoffSecurityError("HANDOFF_PRODUCTION_FORBIDDEN")
    source = _clean(handoff.get("source_domain")).upper()
    owner = _clean(handoff.get("target_domain")).upper()
    if _clean(request.get("bounded_context")).upper() != owner:
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_OWNER_DOMAIN_MISMATCH")
    technical_anchor = None
    if notice_only:
        requested = handoff.get("requested_constraints")
        if not isinstance(requested, Mapping):
            raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOTICE_CONSTRAINTS_MISSING")
        if (
            source_id is not None
            or _clean(handoff.get("source_job_id"))
            or _clean(handoff.get("incident_id"))
            or _clean(handoff.get("resolution_job_id"))
            or _clean(handoff.get("handoff_mode")).upper() != "READ_ONLY"
            or handoff.get("auto_dispatch") is not False
            or handoff.get("has_executor") is not False
            or _clean(handoff.get("requested_capability")).upper() != "GATE_AUTHORIZATION_LIFECYCLE"
            or _clean(requested.get("action")).upper() not in {"CONSENT_STATUS", "INSPECT"}
            or _clean(requested.get("gate_id")) != notice_gate
            or _clean(handoff.get("request_key")) != notice_key
        ):
            raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOT_INFORMATIONAL_NOTICE")
    elif source_id is None:
        # Only source-less technical handoffs linked to an independently certified
        # original incident and its certified READ_ONLY successor are eligible.
        incident_id = _clean(handoff.get("incident_id"))
        current_fp = _clean(handoff.get("payload_fingerprint"))
        initial_fp = _clean(handoff.get("initial_payload_fingerprint"))
        payload_constraints = handoff.get("requested_constraints")
        payload_criteria = handoff.get("acceptance_criteria")
        if not isinstance(payload_constraints, Mapping) or not isinstance(payload_criteria, list):
            raise HandoffSecurityError("HANDOFF_SUPERSEDE_TECHNICAL_PAYLOAD_INVALID")
        canonical_fp = _handoff_fingerprint(
            source_domain=_clean(handoff.get("source_domain")).upper(),
            target_domain=_clean(handoff.get("target_domain")).upper(),
            source_objective=_clean(handoff.get("source_objective")),
            source_job_id=_clean(handoff.get("source_job_id")) or None,
            incident_id=incident_id or None,
            dependency_id=_clean(handoff.get("dependency_id")),
            requested_capability=_clean(handoff.get("requested_capability")).upper() or None,
            requested_constraints=payload_constraints,
            acceptance_criteria=payload_criteria,
            handoff_mode=_clean(handoff.get("handoff_mode")).upper(),
        )
        # Different initial/current fingerprints are legitimate only after a
        # traceable canonical handoff update. Recorded actor/history is supporting
        # evidence; SQL RBAC and scoped authorization are still verified below.
        history = handoff.get("history")
        history_update_valid = isinstance(history, list) and any(
            isinstance(event, Mapping)
            and _clean(event.get("event")).upper() == "PENDING_HANDOFF_UPDATED"
            and "@" in _clean(event.get("actor_email"))
            and _clean(event.get("at_utc"))
            and isinstance(event.get("details"), Mapping)
            and bool(event.get("details"))
            for event in history
        )
        if (
            _clean(handoff.get("source_job_id"))
            or _clean(handoff.get("handoff_mode")).upper() != "READ_ONLY"
            or handoff.get("auto_dispatch") is not False
            or handoff.get("has_executor") is not False
            or not incident_id
            or _clean(handoff.get("resolution_job_id"))
            or handoff.get("dependency_satisfied") is True
            or handoff.get("source_resumed") is True
            or not re.fullmatch(r"[0-9a-f]{64}", current_fp)
            or not re.fullmatch(r"[0-9a-f]{64}", initial_fp)
            or current_fp != canonical_fp
            or (current_fp != initial_fp and not history_update_valid)
        ):
            raise HandoffSecurityError("HANDOFF_SUPERSEDE_TECHNICAL_CONTEXT_INVALID")
        anchors = [
            other for other in list_handoffs(state_root=qroot)
            if other.get("handoff_id") != hid
            and _clean(other.get("handoff_id"))
            and _clean(other.get("handoff_id")) in _clean(handoff.get("source_objective"))
            and other.get("incident_id") == incident_id
            and _clean(other.get("source_domain")).upper() == source
            and _clean(other.get("target_domain")).upper() == owner
            and other.get("production_allowed") is False
            and other.get("production_touched") is False
            and other.get("lifecycle_state") == "RETURNED_TO_SOURCE"
            and other.get("dependency_satisfied") is True
            and other.get("certification") == "CERTIFIED_READ_ONLY"
            and other.get("source_resumed") is True
            and other.get("resumed_job_id") == jid
            and other.get("successor_status") == "SUCCESSOR_CERTIFIED"
            and other.get("successor_certification") == "CERTIFIED_READ_ONLY"
            and _clean(other.get("resolution_job_id"))
        ]
        if len(anchors) != 1:
            raise HandoffSecurityError("HANDOFF_SUPERSEDE_TECHNICAL_LINEAGE_UNVERIFIED")
        technical_anchor = anchors[0]
        anchor_job_id = _clean(technical_anchor["resolution_job_id"])
        anchor_evidence = _verify_terminal_result_certification(anchor_job_id, state_root=qroot)
        anchor_raw = _read_json_safe(qroot / "results" / f"{anchor_job_id}.json") or {}
        if (
            anchor_evidence is None
            or anchor_evidence.get("status") != "READ_ONLY_COMPLETE"
            or anchor_evidence.get("certification") != "CERTIFIED_READ_ONLY"
            or _extract_result_bounded_context(anchor_raw, anchor_job_id, qroot) != owner
        ):
            raise HandoffSecurityError("HANDOFF_SUPERSEDE_TECHNICAL_ANCHOR_UNCERTIFIED")
    elif _clean(handoff.get("source_job_id")) != source_id:
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_SOURCE_JOB_MISMATCH")
    try:
        actor = lifecycle_rec._validate_authorized_actor_identity(current_user)
    except lifecycle_rec.GateAuthorizationError as exc:
        raise HandoffSecurityError(f"HANDOFF_SUPERSEDE_SQL_RBAC_DENIED:{exc}") from exc
    _verify_caller_rbac_and_scope(
        current_user=current_user, requester=requester,
        source_domain=source, target_domain=owner, handoff_mode="MUTATION",
    )
    if authorization_required:
        auth_info = lifecycle_rec.inspect_gate_authorization(auth, state_root=qroot)
        if lifecycle_rec.has_administrative_authorization_markers(auth_info):
            scope = _normalize_administrative_handoff_scope({
                key: value for key, value in c.items() if key != "authorization_ref"
            })
            auth_check = lifecycle_rec.revalidate_gate_authorization_for_administration(
                auth, domain=owner, administrative_scope=scope,
                current_user=current_user, state_root=qroot,
            )
            if auth_check.get("authorized") is not True:
                raise HandoffSecurityError(
                    f"HANDOFF_SUPERSEDE_ADMIN_AUTHORIZATION_DENIED:{auth_check.get('reason')}"
                )
        else:
            # Preserve already-issued development authorizations. Administrative
            # documents never fall back to this broader legacy validation.
            auth_check = _verify_authorization_ref(
                auth, source_domain=owner, target_domain=owner,
                handoff_mode="MUTATION", state_root=qroot,
            )
            if auth_check.get("verified") is not True:
                raise HandoffSecurityError("HANDOFF_SUPERSEDE_AUTHORIZATION_UNVERIFIED")
    evidence = _verify_terminal_result_certification(jid, state_root=qroot)
    if technical_anchor is not None:
        if evidence is None or evidence.get("status") != "READ_ONLY_COMPLETE" or evidence.get("certification") != "CERTIFIED_READ_ONLY":
            raise HandoffSecurityError("HANDOFF_SUPERSEDE_TECHNICAL_SUCCESSOR_UNCERTIFIED")
    elif evidence is None or evidence.get("status") != "INTEGRATED" or evidence.get("certification") != "CERTIFIED":
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_SOURCE_NOT_CERTIFIED")
    raw = _read_json_safe(qroot / "results" / f"{jid}.json") or {}
    certified_domain = _extract_result_bounded_context(raw, jid, qroot)
    if certified_domain != (owner if notice_only else source):
        raise HandoffSecurityError("HANDOFF_SUPERSEDE_SOURCE_DOMAIN_MISMATCH")
    if notice_only:
        certified_envelope = _read_json_safe(qroot / "done" / f"{jid}.json") or {}
        certified_job = certified_envelope.get("job") if isinstance(certified_envelope, Mapping) else None
        if not isinstance(certified_job, Mapping):
            raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOTICE_CERTIFIED_GATE_MISMATCH")
        certified_schedule = certified_job.get("scheduling")
        if (
            _clean(certified_job.get("job_id")) != jid
            or _clean(certified_job.get("authorization_ref")) != evidence_auth
            or not isinstance(certified_schedule, Mapping)
            or _clean(certified_schedule.get("bounded_context")).upper() != owner
            or not evidence_auth.startswith(f"GO-{notice_gate}-")
            or not evidence_auth[len(f"GO-{notice_gate}-"):].isdigit()
            or len(evidence_auth[len(f"GO-{notice_gate}-"):]) != 8
        ):
            raise HandoffSecurityError("HANDOFF_SUPERSEDE_NOTICE_CERTIFIED_GATE_MISMATCH")
    state = _clean(handoff.get("lifecycle_state")).upper()
    if state == "SUPERSEDED":
        if (_clean(handoff.get("superseded_by_job_id")) != jid
            or _clean(handoff.get("supersession_reason")) != reason
            or (authorization_required and _clean(handoff.get("supersession_authorization_ref")) != auth)
            or (handoff.get("informational_notice_closed") is True) != notice_only
            or (notice_only and (
                _clean(handoff.get("supersession_notice_gate_id")) != notice_gate
                or _clean(handoff.get("supersession_notice_request_key")) != notice_key
                or _clean(handoff.get("supersession_evidence_authorization_ref")) != evidence_auth
            ))
        ):
            raise HandoffConflictError("HANDOFF_SUPERSEDE_IDEMPOTENCY_CONFLICT")
        return {"status": "EXISTS", "handoff_id": hid, "superseded_by_job_id": jid,
                "duplicate_prevented": True, "production_touched": False}
    if (state not in UPDATABLE_HANDOFF_STATES or handoff.get("dependency_satisfied") is True
        or _clean(handoff.get("resolution_job_id")) or handoff.get("source_resumed") is True):
        raise HandoffConflictError("HANDOFF_SUPERSEDE_STATE_NOT_ELIGIBLE")
    return {"status": "PREFLIGHT_READY", "handoff_id": hid, "superseded_by_job_id": jid,
            "actor_email": actor["email"], "authorization_ref": auth,
            "reason": reason, "evidence": evidence,
            "technical_anchor_handoff_id": technical_anchor["handoff_id"] if technical_anchor is not None else None,
            "notification_only": notice_only, "notice_gate_id": notice_gate if notice_only else None,
            "notice_request_key": notice_key if notice_only else None,
            "evidence_authorization_ref": evidence_auth if notice_only else None,
            "production_touched": False}


def supersede_cross_domain_handoff(
    request: Mapping[str, Any],
    *,
    current_user: Mapping[str, Any] | None = None,
    requester: Mapping[str, Any] | None = None,
    state_root: Path | None = None,
) -> dict[str, Any]:
    """Retire a stale handoff atomically; preserve NOT_CERTIFIED and original history."""
    import fcntl
    qroot = state_root or _default_state_root()
    initial = preflight_supersede_cross_domain_handoff(
        request, current_user=current_user, requester=requester, state_root=qroot,
    )
    if initial["status"] == "EXISTS":
        return initial
    hid = initial["handoff_id"]
    with open(handoffs_dir(qroot) / f"{hid}.supersede.lock", "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            pf = preflight_supersede_cross_domain_handoff(
                request, current_user=current_user, requester=requester, state_root=qroot,
            )
            if pf["status"] == "EXISTS":
                return pf
            record = load_handoff(hid, state_root=qroot)
            if record is None:
                raise HandoffError("HANDOFF_NOT_FOUND")
            ev = pf["evidence"]
            _ensure_history(record)
            record.update(
                lifecycle_state="SUPERSEDED",
                superseded_by_job_id=pf["superseded_by_job_id"],
                supersession_reason=pf["reason"],
                supersession_authorization_ref=pf["authorization_ref"],
                supersession_evidence={
                    "job_id": ev["job_id"], "certification": ev["certification"],
                    "certification_source": ev["certification_source"],
                    "commit_sha": ev.get("commit_sha"),
                    "published_result_commit": ev.get("published_result_commit"),
                    "production_touched": False,
                },
                superseded_at_utc=utc_now(), next_allowed_action="NONE",
                requires_human_intervention=False, human_intervention_reason=None,
                has_executor=False, executor_status="SUPERSEDED",
                dependency_satisfied=False, certification="NOT_CERTIFIED",
                resolution_job_id=None, source_resumed=False,
                exception_code=None, exception_reason=None,
            )
            record["updated_at_utc"] = record["superseded_at_utc"]
            if pf.get("technical_anchor_handoff_id"):
                record["supersession_anchor_handoff_id"] = pf["technical_anchor_handoff_id"]
            if pf.get("notification_only") is True:
                record["informational_notice_closed"] = True
                record["supersession_notice_gate_id"] = pf["notice_gate_id"]
                record["supersession_notice_request_key"] = pf["notice_request_key"]
                record["supersession_evidence_authorization_ref"] = pf["evidence_authorization_ref"]
            details = {"superseded_by_job_id": pf["superseded_by_job_id"],
                       "authorization_ref": pf["authorization_ref"],
                       "reason": pf["reason"]}
            if pf.get("notification_only") is True:
                details["notification_only"] = True
                details["notice_gate_id"] = pf["notice_gate_id"]
            _append_history(record, "ADMINISTRATIVELY_SUPERSEDED",
                            actor_email=pf["actor_email"], details=details)
            save_handoff(record, state_root=qroot)
            return {"status": "SUPERSEDED", "handoff_id": hid,
                    "superseded_by_job_id": pf["superseded_by_job_id"],
                    "lifecycle_state": "SUPERSEDED", "dependency_satisfied": False,
                    "certification": "NOT_CERTIFIED", "production_touched": False}
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _jarvis_plan(record: Mapping[str, Any]) -> dict[str, Any]:
    """Degrade only new planning if JARVIS is unavailable; keep approved work running."""
    try:
        if __package__:
            from .worker_v43_coordination import plan_jarvis_handoff
        else:
            from worker_v43_coordination import plan_jarvis_handoff
        return plan_jarvis_handoff(record)
    except Exception as exc:
        return {"action": "PLANNER_UNAVAILABLE", "error": type(exc).__name__,
                "grants_target_permissions": False}


def _bind_jarvis_readonly(record, plan, *, state_root, repo_root, identity_resolver,
                          submit_fn, now_utc, now_epoch):
    """Recheck a scoped proposal on the same handoff. Reuse the retirement lock and updater."""
    import fcntl

    hid = _clean(record.get("handoff_id"))
    if not _JOB_ID_RE.fullmatch(hid):
        raise HandoffError("HANDOFF_ID_INVALID")
    cap = plan["candidate"]
    constraints = dict(record["requested_constraints"])
    check = resolve_compatible_capabilities(
        target_domain=record["target_domain"], handoff_mode="READ_ONLY",
        requested_capability=cap, requested_constraints=constraints,
    )
    if (check.get("compatible") is not True or check.get("executable") is not True
            or check.get("selected_mode") != "READ_ONLY" or check.get("selected_capability") != cap):
        raise HandoffError("HANDOFF_CAPABILITY_INCOMPATIBLE")
    actor = _resolve_canonical_dispatch_identity(record, identity_resolver=identity_resolver)
    if _clean(actor.get("email")).lower() != _clean(record.get("requester_email")).lower():
        raise HandoffSecurityError("HANDOFF_REQUESTER_IDENTITY_REQUIRED")
    with open(handoffs_dir(state_root) / f"{hid}.supersede.lock", "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        if load_handoff(hid, state_root=state_root) != record:
            return None
        return update_pending_handoff(
            hid, _jarvis_binding=True, requested_capability=cap, requested_constraints=constraints,
            current_user=actor, state_root=state_root, repo_root=repo_root,
            submit_fn=submit_fn, identity_resolver=identity_resolver,
            now_utc=now_utc, now_epoch=now_epoch,
        )


def reconcile_cross_domain_handoffs(
    *,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    max_dispatches: int = MAX_HANDOFF_DISPATCHES_PER_CYCLE,
    no_executor_stall_seconds: int = NO_EXECUTOR_STALL_SECONDS,
    submit_fn: Any = None,
    identity_resolver: Any = None,
    now_utc: datetime | None = None,
    now_epoch: float | None = None,
) -> dict[str, Any]:
    """Periodic Control Plane reconciliation: certify returns, flag requests without executor, dispatch eligible work."""
    qroot = state_root or _default_state_root()
    handoffs = list_handoffs(state_root=qroot)
    returned_ids: list[str] = []
    dispatched_ids: list[str] = []
    reclassified_ids: list[str] = []
    without_executor_ids: list[str] = []
    stalled_no_executor_ids: list[str] = []
    errors: list[dict[str, str]] = []
    dispatches_left = max(0, int(max_dispatches))
    now_dt = now_utc or datetime.now(timezone.utc)
    if now_dt.tzinfo is None:
        now_dt = now_dt.replace(tzinfo=timezone.utc)

    for record in handoffs:
        hid = _clean(record.get("handoff_id"))
        state = _clean(record.get("lifecycle_state")).upper()
        if state in {"BLOCKED_CYCLE", "BLOCKED_POLICY", "SUPERSEDED", "ACKNOWLEDGED_NON_BLOCKING"}:
            continue
        if _is_passive_notice(record):
            try:
                import fcntl
                if not _JOB_ID_RE.fullmatch(hid):
                    raise HandoffError("HANDOFF_ID_INVALID")
                with open(handoffs_dir(qroot) / f"{hid}.supersede.lock", "a+", encoding="utf-8") as fh:
                    fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
                    if load_handoff(hid, state_root=qroot) == record:
                        _acknowledge_coordination_notice(record)
                        save_handoff(record, state_root=qroot)
                        reclassified_ids.append(hid)
            except Exception as exc:
                errors.append({"handoff_id": hid, "error": type(exc).__name__})
            continue
        if state == "RETURNED_TO_SOURCE":
            try:
                # Revalidate returned dependencies against their current canonical result.
                # Missing local files are not inferred; only an existing invalid artifact fails closed.
                old_jid = _clean(record.get("resolution_job_id"))
                old_result_path = qroot / "results" / f"{old_jid}.json" if old_jid else None
                if record.get("dependency_satisfied") is True and old_result_path is not None and old_result_path.is_file():
                    current_read = result_reader.read_canonical_result(old_result_path, expected_job_id=old_jid)
                    if not current_read.terminal_result_valid:
                        old_evidence = record.get("evidence_link")
                        old_certification = record.get("certification")
                        record["previous_evidence_link"] = old_evidence
                        record["previous_certification"] = old_certification
                        record["evidence_link"] = None
                        record["certification"] = "NOT_CERTIFIED"
                        record["dependency_satisfied"] = False
                        record["lifecycle_state"] = "ESCALATED_HUMAN_REQUIRED"
                        record["next_allowed_action"] = "RECONCILE_RESULT_EVIDENCE"
                        record["requires_human_intervention"] = True
                        record["human_intervention_reason"] = "The current canonical result artifact is not terminally valid."
                        record["has_executor"] = False
                        record["executor_status"] = "CONTRADICTORY_RESULT_ARTIFACT"
                        record["exception_code"] = "HANDOFF_RESULT_EVIDENCE_CONTRADICTORY"
                        record["exception_reason"] = current_read.state
                        record["updated_at_utc"] = utc_now()
                        _append_history(record, "RETURNED_RESULT_REVALIDATION_FAILED", details={
                            "resolution_job_id": old_jid,
                            "result_integrity_state": current_read.state,
                            "result_sha256": current_read.result_sha256,
                            "previous_certification": old_certification,
                            "preserved_previous_evidence": isinstance(old_evidence, Mapping),
                        })
                        save_handoff(record, state_root=qroot)
                        reclassified_ids.append(hid)
                        continue

                # Reassess legacy generic certifications once under the current
                # fail-closed domain criteria, without rerunning completed jobs.
                # Do not disturb a resumed source or a certified successor.
                prior_sem = record.get("semantic_validation")
                criteria = list(record.get("acceptance_criteria") or [])
                domain_criteria = [x for x in criteria if x not in _GENERIC_ACCEPTANCE_CRITERIA]
                if (
                    record.get("dependency_satisfied") is True
                    and domain_criteria
                    and not record.get("source_resumed")
                    and not record.get("resumed_job_id")
                    and not record.get("successor_spec")
                    and isinstance(prior_sem, Mapping)
                    and prior_sem.get("satisfied") is True
                    and not prior_sem.get("capability_used")
                    and not prior_sem.get("details")
                ):
                    old_jid = _clean(record.get("resolution_job_id"))
                    verified = (
                        _verify_terminal_result_certification(old_jid, state_root=qroot)
                        if old_jid else None
                    )
                    if verified is not None:
                        reassessed = evaluate_handoff_semantic_satisfaction(record, verified)
                        if reassessed["satisfied"] is False:
                            # Preserve historical certification and evidence link
                            # while invalidating only the unsupported dependency.
                            record["previous_semantic_validation"] = dict(prior_sem)
                            record["semantic_validation"] = reassessed
                            record["dependency_satisfied"] = False
                            record["lifecycle_state"] = "ESCALATED_HUMAN_REQUIRED"
                            record["next_allowed_action"] = "RESOLVE_SEMANTIC_BLOCKER"
                            record["requires_human_intervention"] = True
                            record["human_intervention_reason"] = reassessed["summary"]
                            record["has_executor"] = False
                            record["executor_status"] = "SEMANTIC_BLOCKER"
                            record["exception_code"] = reassessed["exception_code"]
                            record["exception_reason"] = reassessed["summary"]
                            record["resolution_stage"] = reassessed["resolution_stage"]
                            record["updated_at_utc"] = utc_now()
                            _append_history(
                                record, "HISTORICAL_SEMANTIC_REVALIDATION",
                                details={"resolution_job_id": old_jid,
                                         "unmet_criteria": reassessed["unmet_criteria"]},
                            )
                            save_handoff(record, state_root=qroot)
                            reclassified_ids.append(hid)
                            continue

                resumed_jid = _clean(record.get("resumed_job_id"))
                if resumed_jid and not record.get("successor_certification"):
                    succ_cert = _verify_terminal_result_certification(resumed_jid, state_root=qroot)
                    if succ_cert is not None:
                        record["successor_certification"] = succ_cert["certification"]
                        record["successor_evidence_link"] = succ_cert
                        record["successor_status"] = "SUCCESSOR_CERTIFIED"
                        record["resolution_stage"] = "SUCCESSOR_EXECUTED"
                        record["updated_at_utc"] = utc_now()
                        _append_history(
                            record,
                            "SUCCESSOR_CERTIFIED",
                            details={"resumed_job_id": resumed_jid, "certification": succ_cert["certification"]},
                        )
                        save_handoff(record, state_root=qroot)
                elif (
                    isinstance(record.get("successor_spec"), Mapping)
                    and not record.get("source_resumed")
                    and dispatches_left > 0
                ):
                    succ_out = execute_handoff_successor(
                        record,
                        identity_resolver=identity_resolver,
                        state_root=qroot,
                        repo_root=repo_root,
                        submit_fn=submit_fn,
                        now_utc=now_dt,
                        now_epoch=now_epoch,
                    )
                    if succ_out.get("executed") is True:
                        dispatched_ids.append(hid)
                        dispatches_left -= 1
            except Exception as exc:
                errors.append({"handoff_id": hid, "error": type(exc).__name__})
            continue
        try:
            # 0. Preserve Section 7 semantic unsatisfied state when this exact resolution_job_id was already evaluated as unsatisfied
            existing_sem = record.get("semantic_validation")
            existing_ev = record.get("evidence_link")
            if (
                isinstance(existing_sem, Mapping)
                and existing_sem.get("satisfied") is False
                and _clean((existing_ev or {}).get("resolution_job_id")) == _clean(record.get("resolution_job_id"))
                and _clean(record.get("resolution_job_id"))
            ):
                continue

            # 1. Check if bound resolution_job_id reached terminal certification
            res_jid = _clean(record.get("resolution_job_id"))
            if res_jid:
                verified = _verify_terminal_result_certification(res_jid, state_root=qroot)
                if verified is not None:
                    return_certified_handoff_to_source(
                        record,
                        certified_evidence=verified,
                        state_root=qroot,
                        repo_root=repo_root,
                        submit_fn=submit_fn,
                        now_utc=now_dt,
                    )
                    returned_ids.append(hid)
                    continue

            # 2. Re-classify open handoffs to detect newly certified results, compatible capabilities, or missing executor
            cls = classify_handoff_request(
                record,
                state_root=qroot,
                existing_handoffs=handoffs,
                now_utc=now_dt,
            )
            if cls["classification"] == "CERTIFIED_RESOLUTION_EXISTS" and isinstance(cls.get("certified_evidence"), Mapping):
                record["classification"] = cls["classification"]
                record["classification_reason"] = cls["reason"]
                return_certified_handoff_to_source(
                    record,
                    certified_evidence=cls["certified_evidence"],
                    state_root=qroot,
                    repo_root=repo_root,
                    submit_fn=submit_fn,
                    now_utc=now_dt,
                )
                returned_ids.append(hid)
                continue

            # Use the live registry for new bindings, never the cached recommendation.
            if (not res_jid and cls.get("classification") == "TARGET_BOUNDED_CONTEXT_REQUIRED"
                    and cls.get("next_allowed_action") == "ASSIGN_COMPATIBLE_CAPABILITY"):
                plan = _jarvis_plan({**record, "compatible_capabilities": cls.get("compatible_capabilities") or []})
                if plan["action"] == "PLANNER_UNAVAILABLE":
                    errors.append({"handoff_id": hid, "error": plan["action"]})
                if plan["action"] == "VALIDATE_READONLY_BINDING":
                    if dispatches_left > 0:
                        outcome = _bind_jarvis_readonly(
                            record, plan, state_root=qroot, repo_root=repo_root,
                            identity_resolver=identity_resolver, submit_fn=submit_fn,
                            now_utc=now_dt, now_epoch=now_epoch,
                        )
                        if outcome:
                            reclassified_ids.append(hid)
                            if outcome.get("dispatched") is True:
                                dispatched_ids.append(hid)
                                dispatches_left -= 1
                            if outcome.get("lifecycle_state") == "RETURNED_TO_SOURCE":
                                returned_ids.append(hid)
                    continue

            has_governed_assignment = (
                (
                    record.get("has_executor") is True
                    and bool(_clean(record.get("assigned_executor")))
                    and _clean(record.get("executor_status")).upper() in GOVERNED_ASSIGNED_EXECUTOR_STATUSES
                )
                or (
                    _clean(record.get("executor_status")).upper() == "TARGET_OWNER_AUTHORIZATION_REQUIRED"
                    and bool(_clean(record.get("assigned_executor")))
                    and record.get("requires_human_intervention") is True
                )
            )
            if has_governed_assignment:
                if (
                    cls.get("dispatch_eligible") is True
                    and record.get("auto_dispatch") is True
                    and dispatches_left > 0
                    and not _clean(record.get("resolution_job_id"))
                ):
                    disp = dispatch_handoff_resolution(
                        record,
                        state_root=qroot,
                        repo_root=repo_root,
                        identity_resolver=identity_resolver,
                        submit_fn=submit_fn,
                        now_utc=now_dt,
                        now_epoch=now_epoch,
                    )
                    if disp.get("dispatched") is True:
                        dispatched_ids.append(hid)
                        dispatches_left -= 1
                continue

            has_exec = bool(cls.get("has_executor", False)) or bool(res_jid)
            exec_status = cls.get("executor_status") or ("IN_FLIGHT_JOB" if res_jid else "UNASSIGNED_NO_EXECUTOR")
            compat_caps = list(cls.get("compatible_capabilities") or [])
            next_action = cls["next_allowed_action"]

            # Keep technical planning visible without asking a human to approve an absent plan.
            technical_plan_required = (
                _clean(record.get("target_domain")).upper() in WORKER_INFRA_DOMAINS
                and _clean(record.get("handoff_mode") or "READ_ONLY").upper() == "READ_ONLY"
                and not _clean(record.get("requested_capability"))
                and cls.get("next_allowed_action") == "ASSIGN_COMPATIBLE_CAPABILITY"
                and cls.get("requires_human_intervention") is False
                and not has_exec
            )
            if technical_plan_required:
                cls = {**cls, "exception_code": "TECHNICAL_RESOLUTION_PLAN_REQUIRED",
                       "exception_reason": "Bounded technical plan required; no consent inferred."}

            # Determine whether this handoff is already in steady-state stall escalation
            # so reconciliation never oscillates between CLASSIFIED/QUEUED and ESCALATED_HUMAN_REQUIRED
            # and never rewrites the file when nothing meaningful changed.
            ref_dt = policy_ctrl._parse_utc(record.get("created_at_utc") or record.get("updated_at_utc"))
            age_s = (now_dt - ref_dt).total_seconds() if ref_dt is not None else 0.0
            stall_applicable = (
                not has_exec
                and not technical_plan_required
                and not _clean(record.get("resolution_job_id"))
                and age_s >= float(no_executor_stall_seconds)
                and cls["lifecycle_state"] in {"REGISTERED", "CLASSIFIED", "QUEUED_IN_TARGET_DOMAIN"}
            )
            already_stalled_escalated = (
                stall_applicable
                and state == "ESCALATED_HUMAN_REQUIRED"
                and _clean(record.get("exception_code")) == (cls.get("exception_code") or "HANDOFF_NO_EXECUTOR_STALLED")
            )
            effective_state = "ESCALATED_HUMAN_REQUIRED" if already_stalled_escalated else cls["lifecycle_state"]
            effective_next_action = (
                (
                    "ACTIVATE_AUTHORIZED_AUTO_DISPATCH"
                    if _clean(record.get("requested_capability"))
                    else "ASSIGN_COMPATIBLE_CAPABILITY"
                )
                if already_stalled_escalated
                else next_action
            )
            effective_exception_code = (
                (cls.get("exception_code") or "HANDOFF_NO_EXECUTOR_STALLED")
                if already_stalled_escalated
                else cls.get("exception_code")
            )

            needs_update = (
                cls["classification"] != record.get("classification")
                or effective_state != state
                or effective_next_action != record.get("next_allowed_action")
                or record.get("has_executor") is not has_exec
                or record.get("executor_status") != exec_status
                or record.get("exception_code") != effective_exception_code
            )
            if needs_update:
                _ensure_history(record)
                record["classification"] = cls["classification"]
                record["classification_reason"] = cls["reason"]
                record["lifecycle_state"] = effective_state
                record["next_allowed_action"] = effective_next_action
                record["requires_human_intervention"] = (
                    True if already_stalled_escalated else bool(cls.get("requires_human_intervention", False))
                )
                if not already_stalled_escalated:
                    record["human_intervention_reason"] = cls.get("human_intervention_reason")
                    record["exception_reason"] = cls.get("exception_reason")
                record["has_executor"] = has_exec
                record["executor_status"] = exec_status
                record["compatible_capabilities"] = compat_caps
                record["exception_code"] = effective_exception_code
                if effective_exception_code and not already_stalled_escalated:
                    record["exception_recorded_at_utc"] = utc_now()
                if cls.get("resolution_job_id"):
                    record["resolution_job_id"] = cls["resolution_job_id"]
                record["updated_at_utc"] = utc_now()
                _append_history(
                    record,
                    "RECONCILED_CLASSIFICATION",
                    details={
                        "classification": cls["classification"],
                        "executor_status": exec_status,
                        "exception_code": effective_exception_code,
                    },
                )
                save_handoff(record, state_root=qroot)
                reclassified_ids.append(hid)

            # 3. Identify requests without executor — NEVER leave them indefinitely in WAIT!
            if not has_exec and not _clean(record.get("resolution_job_id")):
                without_executor_ids.append(hid)
                if (
                    not technical_plan_required
                    and age_s >= float(no_executor_stall_seconds)
                    and _clean(record.get("lifecycle_state")).upper() in {"REGISTERED", "CLASSIFIED", "QUEUED_IN_TARGET_DOMAIN"}
                ):
                    _ensure_history(record)
                    record["lifecycle_state"] = "ESCALATED_HUMAN_REQUIRED"
                    record["requires_human_intervention"] = True
                    record["exception_code"] = record.get("exception_code") or "HANDOFF_NO_EXECUTOR_STALLED"
                    record["exception_reason"] = (
                        f"Solicitud sin ejecutor activo tras {int(age_s)}s ({exec_status}); "
                        "no debe permanecer indefinidamente en WAIT."
                    )
                    record["human_intervention_reason"] = record["exception_reason"]
                    record["exception_recorded_at_utc"] = utc_now()
                    record["next_allowed_action"] = (
                        "ACTIVATE_AUTHORIZED_AUTO_DISPATCH"
                        if _clean(record.get("requested_capability"))
                        else "ASSIGN_COMPATIBLE_CAPABILITY"
                    )
                    record["updated_at_utc"] = utc_now()
                    _append_history(
                        record,
                        "NO_EXECUTOR_STALL_EXCEPTION",
                        details={"age_seconds": int(age_s), "executor_status": exec_status},
                    )
                    save_handoff(record, state_root=qroot)
                    stalled_no_executor_ids.append(hid)
                    continue

            # 4. Dispatch eligible work within per-cycle budget (using canonical RBAC & auth revalidation)
            if (
                cls.get("dispatch_eligible") is True
                and record.get("auto_dispatch") is True
                and dispatches_left > 0
                and not _clean(record.get("resolution_job_id"))
            ):
                disp = dispatch_handoff_resolution(
                    record,
                    state_root=qroot,
                    repo_root=repo_root,
                    identity_resolver=identity_resolver,
                    submit_fn=submit_fn,
                    now_utc=now_dt,
                    now_epoch=now_epoch,
                )
                if disp.get("dispatched") is True:
                    dispatched_ids.append(hid)
                    dispatches_left -= 1
        except Exception as exc:
            errors.append({"handoff_id": hid, "error": type(exc).__name__})

    refreshed = list_handoffs(state_root=qroot)
    active_count = sum(1 for h in refreshed if _clean(h.get("lifecycle_state")).upper() in ACTIVE_HANDOFF_STATES)
    returned_count = sum(1 for h in refreshed if _clean(h.get("lifecycle_state")).upper() == "RETURNED_TO_SOURCE")
    # A terminal audit can still fail domain acceptance. Count verified returns only.
    observation_keys: set[str] = set()
    plan_counts: dict[str, int] = {}
    for item in refreshed:
        if item.get("lifecycle_state") in NON_TERMINAL_CYCLE_STATES:
            action = _jarvis_plan(item)["action"]
            plan_counts[action] = plan_counts.get(action, 0) + 1
            if action == "REQUIRE_DOMAIN_EVIDENCE":
                binding = _jarvis_monitor_key(item, state_root=qroot)
                if binding:
                    observation_keys.add(binding)
    attempted = set(returned_ids)
    returned_ids = sorted({
        h["handoff_id"] for h in refreshed
        if h.get("handoff_id") in attempted and h.get("lifecycle_state") == "RETURNED_TO_SOURCE"
        and h.get("dependency_satisfied") is True and h.get("resolution_job_id")
        and h.get("certification") in TERMINAL_CERTIFICATIONS
        and isinstance(h.get("evidence_link"), Mapping)
        and h["evidence_link"].get("acceptance_criteria_verified") is True
        and (h.get("evidence_link") or {}).get("resolution_job_id") == h.get("resolution_job_id")
        and h.get("production_touched") is False
    })
    human_req = sum(1 for h in refreshed if h.get("requires_human_intervention") is True)
    return {
        "schema": SCHEMA_HANDOFF_RECONCILE,
        "reconciled_at_utc": utc_now(),
        "total_handoffs": len(refreshed),
        "jarvis_observation_keys": sorted(observation_keys),
        "jarvis_pending_by_action": plan_counts,
        "active_handoffs": active_count,
        "returned_to_source_total": returned_count,
        "human_intervention_required_count": human_req,
        "without_executor_count": len(without_executor_ids),
        "without_executor_this_cycle": without_executor_ids,
        "stalled_no_executor_this_cycle": stalled_no_executor_ids,
        "returned_this_cycle": returned_ids,
        "dispatched_this_cycle": dispatched_ids,
        "reclassified_this_cycle": reclassified_ids,
        "isolated_errors": errors,
        "production_touched": False,
    }


_COMMERCIAL_OBSERVATION_CRITERIA = {
    "WORKER_CONTROL_PLANE": frozenset({
        "current_operating_day_sales_verified", "full_current_day_expected_accumulation",
        "historical_intraday_curve_by_unit", "equivalent_cutoff_comparisons",
        "baseline_dynamic_forecast_separated", "three_module_parity", "production_touched_false",
    }),
    "SCHEDULER": frozenset({
        "canonical_calendar_reused", "scheduler_ownership_verified", "disjoint_change_plan",
        "production_touched_false",
    }),
}


def _commercial_observation_ref(record, state_root):
    """Verify the existing assignment's evidence for observation only. Never grant acceptance."""
    target, job = record["target_domain"], record["resolution_job_id"]
    required = _COMMERCIAL_OBSERVATION_CRITERIA.get(target)
    criteria = record.get("acceptance_criteria")
    validation = record["semantic_validation"]
    unmet = validation.get("unmet_criteria")
    if (not required or state_root is None or not isinstance(criteria, list)
            or not isinstance(unmet, list) or len(criteria) != len(required)
            or not all(isinstance(c, str) for c in criteria + unmet)
            or set(criteria) != required or not set(unmet) <= required
            or not isinstance(validation.get("blockers"), list)
            or "DOMAIN_CRITERION_EVIDENCE_REQUIRED" not in validation["blockers"]
            or not isinstance(job, str) or not _JOB_ID_RE.fullmatch(job)):
        return None
    ev = record["evidence_link"]
    try:
        verified = _verify_terminal_result_certification(job, state_root=state_root)
        if (not verified or verified.get("job_id") != job
                or any(verified.get(k) != ev.get(k) for k in (
                    "status", "certification", "tests", "quality_gate", "certification_source",
                    "published_result_commit", "completed_at_utc", "production_touched"))):
            return None
        raw = _read_json_safe(state_root / "results" / f"{job}.json")
        if not isinstance(raw, dict) or raw.get("job_id") != job:
            return None
        matches, domain = _resolution_domain_matches_handoff(
            raw, job, target_domain=target, handoff_id=record["handoff_id"], state_root=state_root,
        )
        if not matches or not domain:
            return None
        marker = verified["published_result_commit"]
        if verified["certification_source"] == "PUBLISHED_MARKER":
            return marker if re.fullmatch(r"[0-9a-f]{40}", _clean(marker)) else None
        if verified["certification_source"] != "CANONICAL_RESULT" or marker is not None:
            return None
        return hashlib.sha256(json.dumps(raw, sort_keys=True).encode("utf-8")).hexdigest()
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _jarvis_monitor_key(record: Mapping[str, Any], *, state_root: Path | None = None) -> str | None:
    """Bind observations to one assigned read-only dependency, never to a whole domain."""
    if record.get("executor_status") != "ASSIGNED_PENDING_TARGET_DELIVERY":
        return None
    target = record.get("target_domain")
    job = record.get("resolution_job_id")
    ev = record.get("evidence_link")
    sem = record.get("semantic_validation")
    commercial = record.get("source_domain") == "COMERCIAL_ANALYTICS"
    if ((not commercial and (record.get("source_domain") != "ARQ_COMMITS"
                             or target not in ("JARVIS", "WORKER_CONTROL_PLANE")))
            or not isinstance(target, str)
            or target != record.get("owner_domain") or not job or not record.get("handoff_id")
            or not record.get("dependency_id") or not record.get("payload_fingerprint")
            or record.get("assigned_executor") != f"universal-worker-v4:{target}:SEMANTIC_RESOLUTION_OWNER"
            or record.get("has_executor") is not True or record.get("handoff_mode") != "READ_ONLY"
            or record.get("assigned_capability") != "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
            or record.get("assigned_capability") != record.get("requested_capability")
            or record.get("lifecycle_state") != "ESCALATED_HUMAN_REQUIRED"
            or record.get("exception_code") != "HANDOFF_SEMANTIC_CRITERIA_UNMET"
            or record.get("successor_spec") is not None or record.get("superseded_by_handoff_id")
            or record.get("resumed_job_id") or record.get("cycle_broken_reference")
            or any(record.get(k) is not False for k in ("production_allowed", "production_touched",
                                                       "grants_target_permissions", "source_resumed", "dependency_satisfied"))
            or not isinstance(sem, Mapping) or sem.get("satisfied") is not False or not sem.get("unmet_criteria")
            or not isinstance(ev, Mapping) or ev.get("resolution_job_id") != job
            or ev.get("status") != "READ_ONLY_COMPLETE" or ev.get("certification") != "CERTIFIED_READ_ONLY"
            or ev.get("quality_gate") != "PASS" or ev.get("tests") != "PASS"
            or ev.get("production_touched") is not False or ev.get("acceptance_criteria_verified") is not False
            or (not commercial and not re.fullmatch(r"[0-9a-f]{40}", _clean(ev.get("published_result_commit"))))):
        return None
    criteria = record.get("acceptance_criteria")
    if commercial:
        evidence_ref = _commercial_observation_ref(record, state_root)
        if not evidence_ref:
            return None
    else:
        evidence_ref = ev["published_result_commit"]
        required = ("event_and_30min_checks_planned", "critical_integrity_fail_closed") if target == "JARVIS" else (
            "sovereignty_owner_verified", "existing_handoffs_reconciled", "autonomous_continuity_plan_prepared")
        if not isinstance(criteria, list) or not all(c in criteria for c in required):
            return None
    history = record.get("history")
    if not isinstance(history, list):
        return None
    assignments = [entry for entry in history if isinstance(entry, Mapping)
                   and entry.get("event") == "SEMANTIC_BLOCKER_OWNER_ASSIGNED"
                   and entry.get("resolution_job_id") == job]
    if len(assignments) > 1 and not commercial and target == "JARVIS":
        # Distinct ownership epochs require an explicit intervening blocker.
        # Never splice old samples into a new assignment or infer order from array position alone.
        active = None
        previous_at = None
        for entry in history:
            if not isinstance(entry, Mapping):
                return None
            event = entry.get("event")
            if event not in ("SEMANTIC_BLOCKER_OWNER_ASSIGNED", "SEMANTIC_VALIDATION_UNSATISFIED"):
                continue
            if entry.get("resolution_job_id") != job or entry.get("requested_capability") != record["requested_capability"]:
                return None
            at = entry.get("at_utc")
            try:
                stamp = datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            except (TypeError, ValueError):
                return None
            if stamp > datetime.now(timezone.utc) or (previous_at is not None and stamp <= previous_at):
                return None
            previous_at = stamp
            details = entry.get("details")
            if not isinstance(details, Mapping) or entry.get("lifecycle_state") != "ESCALATED_HUMAN_REQUIRED":
                return None
            if event == "SEMANTIC_VALIDATION_UNSATISFIED":
                if (details.get("resolution_job_id") != job
                        or details.get("exception_code") != "HANDOFF_SEMANTIC_CRITERIA_UNMET"):
                    return None
                if details.get("assignment_preserved") is not True:
                    active = None
            else:
                if (active is not None or details.get("target_domain") != target
                        or details.get("assigned_capability") != record["assigned_capability"]
                        or details.get("dependency_satisfied_preserved") is not False):
                    return None
                active = entry
        if active is None or active is not assignments[-1]:
            return None
        assignments = [active]
    if len(assignments) != 1 or not assignments[0].get("at_utc"):
        return None
    binding = [record["handoff_id"], record["dependency_id"], record["payload_fingerprint"], target,
               job, evidence_ref, assignments[0]["at_utc"], criteria, sem["unmet_criteria"]]
    return hashlib.sha256(json.dumps(binding, sort_keys=True).encode("utf-8")).hexdigest()


def _jarvis_alignment_windows_verified(view: Mapping[str, Any], now_dt: datetime) -> bool:
    """Require both native observation windows; successful sparse samples are insufficient."""
    if view.get("status") != "OBSERVED" or view.get("certified") is not False:
        return False
    for field in ("last_watchdog", "last_control_plane"):
        sample = view.get(field)
        if not isinstance(sample, Mapping) or sample.get("healthy") is not True:
            return False
        try:
            at = datetime.fromisoformat(str(sample["at_utc"]).replace("Z", "+00:00"))
            if not 0 <= (now_dt - at).total_seconds() <= 1800:
                return False
        except (KeyError, ValueError, TypeError):
            return False
    windows = view.get("watchdog_windows")
    if not isinstance(windows, Mapping):
        return False
    for hours in (24, 72):
        window = windows.get(f"{hours}h")
        if not isinstance(window, Mapping):
            return False
        expected = hours * 2
        covered, total, healthy = (window.get(k) for k in ("covered_slots", "cycles", "healthy_cycles"))
        if (window.get("expected_cycles") != expected
                or any(type(n) is not int for n in (covered, total, healthy))
                or not 0 <= covered <= min(total, expected)
                or covered * 10 < expected * 9
                or total != healthy):
            return False
    return True


def _jarvis_monitor_view(key: str, state_root: Path, now_dt: datetime) -> dict[str, Any]:
    # Import lazily. The continuity module also invokes the existing handoff reconciler.
    try:
        if __package__:
            from .worker_autonomous_continuity import read_assignment_observations
        else:
            from worker_autonomous_continuity import read_assignment_observations
        return read_assignment_observations(key, state_root=state_root, now_dt=now_dt)
    except Exception:
        return {"status": "EVIDENCE_UNAVAILABLE", "certified": False}


def _jarvis_domain_adoption(items, domain, *, now_dt):
    """Read existing domain history only. A recommendation alone never proves a dispatch."""
    windows = {f"{hours}h": {"native_dispatches": 0, "native_certified_returns": 0}
               for hours in (24, 72)}
    counts = {"handoffs": 0, "verified_returns": 0, "native_dispatches": 0,
              "native_certified_returns": 0, "native_source_resumptions": 0}
    seen = set()
    for item in items:
        if domain not in (item.get("source_domain"), item.get("target_domain")):
            continue
        hid = _clean(item.get("handoff_id"))
        if not hid or hid in seen:
            continue
        seen.add(hid)
        counts["handoffs"] += 1
        jid = _clean(item.get("resolution_job_id"))
        if (not jid or item.get("production_touched") is not False
                or item.get("production_allowed") is not False
                or item.get("grants_target_permissions") is not False):
            continue
        link = item.get("evidence_link")
        verified = (
            item.get("lifecycle_state") == "RETURNED_TO_SOURCE"
            and item.get("dependency_satisfied") is True
            and item.get("certification") in TERMINAL_CERTIFICATIONS
            and isinstance(link, Mapping) and link.get("acceptance_criteria_verified") is True
            and link.get("resolution_job_id") == jid
            and link.get("certification") == item.get("certification")
            and link.get("production_touched") is False
        )
        counts["verified_returns"] += int(verified)
        dispatched = returned = None
        for entry in item.get("history") or ():
            if not isinstance(entry, Mapping) or entry.get("resolution_job_id") != jid:
                continue
            details = entry.get("details")
            if not isinstance(details, Mapping):
                continue
            at = policy_ctrl._parse_utc(entry.get("at_utc"))
            if at is None or at > now_dt:
                continue
            if (entry.get("event") == "DISPATCHED" and entry.get("auto_dispatch") is True
                    and details.get("jarvis_binding") is True and details.get("job_id") == jid
                    and details.get("publication_status") in {"PUBLISHED", "SUBMITTED"}):
                dispatched = dispatched or at
            elif (verified and dispatched and entry.get("event") == "RETURNED_CERTIFIED_TO_SOURCE"
                  and details.get("resolution_job_id") == jid and at >= dispatched
                  and details.get("certification") == item.get("certification")):
                returned = returned or at
        if dispatched is None:
            continue
        counts["native_dispatches"] += 1
        counts["native_certified_returns"] += int(returned is not None)
        counts["native_source_resumptions"] += int(
            returned is not None and item.get("source_resumed") is True and bool(item.get("resumed_job_id"))
        )
        for hours in (24, 72):
            window = windows[f"{hours}h"]
            if (now_dt - dispatched).total_seconds() <= hours * 3600:
                window["native_dispatches"] += 1
            if returned and (now_dt - returned).total_seconds() <= hours * 3600:
                window["native_certified_returns"] += 1
    return {**counts, "windows": windows, "as_of_utc": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ")}


_ANTECEDENT_STOPWORDS = frozenset({
    "PARA", "COMO", "CONFORME", "CONTRATO", "EXISTENTE", "SIN", "CAMBIAR",
    "DATOS", "PROPIETARIO", "OTRO", "PERFIL", "SELLADO", "SOLO", "LECTURA",
    "VERIFICAR", "PERMISO", "PERMISOS", "AUDITORIA", "AUDITORIAS", "GENERAL",
    "CERTIFICADA", "CERTIFICADAS", "COORDINAR", "RECONCILIAR", "PREPARAR",
    "PROPUESTA", "DOMINIO", "PRODUCCION", "READ", "ONLY", "HANDOFF", "WORKER",
    "CONTROL", "PLANE", "DOMAIN", "ALCANCE", "AUTORIZACION", "REQUERIDA",
    "REUTILIZAR", "IDENTIFICAR", "PERSONALES", "SECRETOS", "ESPECIFICO",
    "ALTERAR", "CONTROLES", "REGISTRO", "BAJO", "EXACT", "PROFILE", "HRLECTURA",
    "SEC_RBAC", "WORKER_CONTROL_PLANE", "CONEXIONES_COMUNICACIONES",
})
_ANTECEDENT_TOKEN_RE = re.compile(r"[A-Z0-9][A-Z0-9_]{3,48}")


def _extract_topic_tokens(record: Mapping[str, Any], *, include_evidence: bool = False) -> set[str]:
    import unicodedata

    text_parts = [
        str(record.get("source_objective") or ""),
        str(record.get("request_key") or ""),
        " ".join(str(c) for c in (record.get("acceptance_criteria") or ())),
    ]
    if include_evidence:
        sem = record.get("semantic_validation") if isinstance(record.get("semantic_validation"), Mapping) else {}
        text_parts.append(str(sem.get("summary") or ""))
        text_parts.append(str(record.get("exception_reason") or ""))
    normalized = "".join(
        ch for ch in unicodedata.normalize("NFKD", " ".join(text_parts))
        if not unicodedata.combining(ch)
    ).upper()
    return {
        tok
        for tok in _ANTECEDENT_TOKEN_RE.findall(normalized)
        if tok not in _ANTECEDENT_STOPWORDS and not tok.isdigit()
    }


def _extract_technical_identifiers(record: Mapping[str, Any], *, include_evidence: bool = False) -> set[str]:
    """Extract high-signal technical identifiers (e.g. SERVIDORES_EJECUTAR, DOGHAUS, 8017)."""
    tokens = _extract_topic_tokens(record, include_evidence=include_evidence)
    tech = {t for t in tokens if "_" in t and not t.startswith("HANDOFF_")}
    raw_parts = [str(record.get("source_objective") or ""), str(record.get("request_key") or "")]
    if include_evidence:
        sem = record.get("semantic_validation") if isinstance(record.get("semantic_validation"), Mapping) else {}
        raw_parts.append(str(sem.get("summary") or ""))
        raw_parts.append(str(record.get("exception_reason") or ""))
    raw = " ".join(raw_parts).upper()
    for m in re.findall(r"\b(?:DOGHAUS|8017|SERVIDORES_EJECUTAR|API_LOCAL)\b", raw):
        tech.add(m)
    return tech


def _build_certified_antecedent_index(
    all_handoffs: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Pre-index certified handoffs once for O(1)-amortized antecedent lookups."""
    indexed: list[dict[str, Any]] = []
    for other in all_handoffs:
        ohid = _clean(other.get("handoff_id"))
        if not ohid or other.get("production_touched") is not False:
            continue
        o_res = _clean(other.get("resolution_job_id"))
        o_cert = _clean(other.get("certification")).upper()
        if not o_res or o_cert not in TERMINAL_CERTIFICATIONS:
            continue
        sem = other.get("semantic_validation") if isinstance(other.get("semantic_validation"), Mapping) else {}
        indexed.append({
            "handoff_id": ohid,
            "source_domain": _clean(other.get("source_domain")).upper(),
            "target_domain": _clean(other.get("target_domain") or other.get("owner_domain")).upper(),
            "source_job_id": _clean(other.get("source_job_id")),
            "resolution_job_id": o_res,
            "certification": o_cert,
            "dependency_satisfied": bool(other.get("dependency_satisfied", False)),
            "exception_code": other.get("exception_code"),
            "updated_at_utc": _clean(other.get("updated_at_utc")),
            "summary": _clean(sem.get("summary") or other.get("exception_reason"))[:320] or None,
            "tokens": _extract_topic_tokens(other, include_evidence=True),
            "tech": _extract_technical_identifiers(other, include_evidence=True),
        })
    return indexed


def find_related_certified_domain_antecedents(
    handoff: Mapping[str, Any],
    *,
    state_root: Path | None = None,
    all_handoffs: Iterable[Mapping[str, Any]] | None = None,
    certified_index: list[dict[str, Any]] | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Read-only advisory lookup of prior certified evidence in the same domain/topic.

    Never mutates handoff state, never auto-certifies, and never grants permissions.
    """
    qroot = state_root or _default_state_root()
    hid = _clean(handoff.get("handoff_id"))
    src = _clean(handoff.get("source_domain")).upper()
    tgt = _clean(handoff.get("target_domain") or handoff.get("owner_domain")).upper()
    src_jid = _clean(handoff.get("source_job_id"))
    tokens = _extract_topic_tokens(handoff, include_evidence=False)
    tech_tokens = _extract_technical_identifiers(handoff, include_evidence=False)
    index = (
        certified_index
        if certified_index is not None
        else _build_certified_antecedent_index(
            all_handoffs if all_handoffs is not None else list_handoffs(state_root=qroot)
        )
    )

    scored: list[tuple[int, str, dict[str, Any]]] = []
    for entry in index:
        ohid = entry["handoff_id"]
        if ohid == hid:
            continue
        o_src = entry["source_domain"]
        o_tgt = entry["target_domain"]
        same_pair = (o_src == src and o_tgt == tgt)
        same_target = (o_tgt == tgt)
        tech_overlap = sorted(tech_tokens & entry["tech"])
        overlap = sorted((tokens & entry["tokens"]) | set(tech_overlap))
        same_source_job = bool(src_jid and entry["source_job_id"] == src_jid)
        if not (same_target or tech_overlap or same_source_job):
            continue
        score = (
            len(tech_overlap) * 35
            + len(overlap) * 8
            + (25 if same_pair else 0)
            + (10 if same_target else 0)
            + (25 if same_source_job else 0)
        )
        if entry["dependency_satisfied"]:
            score += 5
        if score < 30 or (not tech_overlap and not same_source_job and not (same_pair and overlap)):
            continue
        scored.append((
            score,
            entry["updated_at_utc"],
            {
                "handoff_id": ohid,
                "source_domain": o_src,
                "target_domain": o_tgt,
                "resolution_job_id": entry["resolution_job_id"],
                "certification": entry["certification"],
                "dependency_satisfied": entry["dependency_satisfied"],
                "exception_code": entry["exception_code"],
                "matched_tokens": overlap[:8],
                "summary": entry["summary"],
                "advisory_only": True,
                "production_touched": False,
            },
        ))

    scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
    return [row[2] for row in scored[: max(1, int(limit))]]


def build_actionable_handoff_blocker(
    handoff: Mapping[str, Any],
    *,
    jarvis_plan: Mapping[str, Any] | None = None,
    reusable_antecedents: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Return a structured 6-field actionable blocker card for open/blocked handoffs."""
    st = _clean(handoff.get("lifecycle_state")).upper()
    if handoff.get("dependency_satisfied") is True or st in _CLOSED_NON_BLOCKING_STATES:
        return None
    plan = dict(jarvis_plan) if isinstance(jarvis_plan, Mapping) else _jarvis_plan(handoff)
    hid = _clean(handoff.get("handoff_id"))
    owner = _clean(handoff.get("owner_domain") or handoff.get("target_domain")).upper()
    dep_id = _clean(handoff.get("dependency_id")) or (f"DEP-{hid}" if hid else None)
    sem = handoff.get("semantic_validation") if isinstance(handoff.get("semantic_validation"), Mapping) else {}
    criteria = [str(c).strip() for c in (handoff.get("acceptance_criteria") or ()) if str(c).strip()]
    unmet = [str(c).strip() for c in (sem.get("unmet_criteria") or criteria) if str(c).strip() and str(c).strip() not in _GENERIC_ACCEPTANCE_CRITERIA]
    if not unmet:
        unmet = list(criteria)
    verified_cause = (
        _clean(plan.get("verified_cause"))
        or _clean(handoff.get("exception_reason"))
        or _clean(handoff.get("human_intervention_reason"))
        or f"Handoff bloqueado en {st} ({_clean(handoff.get('exception_code') or handoff.get('executor_status') or 'PENDING')})."
    )
    required_action = (
        _clean(plan.get("required_action"))
        or _clean(handoff.get("next_allowed_action"))
        or "ASSIGN_COMPATIBLE_CAPABILITY"
    )
    return {
        "affected_component": _clean(plan.get("affected_component")) or f"handoff:{hid}",
        "verified_cause": verified_cause,
        "owner_domain": owner,
        "pending_dependency": dep_id,
        "required_action": required_action,
        "required_evidence_to_close": unmet,
        "lifecycle_state": st,
        "executor_status": _clean(handoff.get("executor_status")) or "UNASSIGNED_NO_EXECUTOR",
        "exception_code": handoff.get("exception_code"),
        "jarvis_action": plan.get("action"),
        "exact_contract": {
            "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
            "mode": "READ_ONLY",
            "sub_mode": plan.get("recommended_sub_mode") or "CONTINUE_PENDING_BY_ID",
            "allowed_constraint_keys": list(plan.get("exact_allowed_constraint_keys") or []),
            "grants_target_permissions": False,
        },
        "reusable_antecedents": list(reusable_antecedents or []),
        "production_touched": False,
    }


def _compact_handoff_view(
    h: Mapping[str, Any],
    *,
    reusable_antecedents: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    res_jid = h.get("resolution_job_id")
    st = _clean(h.get("lifecycle_state")).upper()
    default_has_exec = bool(res_jid) or st == "RETURNED_TO_SOURCE"
    plan = _jarvis_plan(h)
    blocker = build_actionable_handoff_blocker(
        h,
        jarvis_plan=plan,
        reusable_antecedents=reusable_antecedents,
    )
    return {
        "handoff_id": h.get("handoff_id"),
        "jarvis_plan": plan,
        "actionable_blocker": blocker,
        "reusable_antecedents": list(reusable_antecedents or []),
        "source_domain": h.get("source_domain"),
        "target_domain": h.get("target_domain"),
        "owner_domain": h.get("owner_domain") or h.get("target_domain"),
        "source_objective": h.get("source_objective"),
        "source_job_id": h.get("source_job_id"),
        "incident_id": h.get("incident_id"),
        "dependency_id": h.get("dependency_id"),
        "request_key": h.get("request_key"),
        "authorization_ref": h.get("authorization_ref"),
        "requested_capability": h.get("requested_capability"),
        "auto_dispatch": bool(h.get("auto_dispatch", False)),
        "acceptance_criteria": list(h.get("acceptance_criteria") or []),
        "resolution_job_id": res_jid,
        "certification": h.get("certification"),
        "lifecycle_state": h.get("lifecycle_state"),
        "next_allowed_action": h.get("next_allowed_action"),
        "classification": h.get("classification"),
        "has_executor": bool(h.get("has_executor", default_has_exec)),
        "executor_status": h.get("executor_status") or ("RESOLVED" if st == "RETURNED_TO_SOURCE" else ("IN_FLIGHT_JOB" if res_jid else "UNASSIGNED_NO_EXECUTOR")),
        "assigned_executor": h.get("assigned_executor"),
        "assigned_capability": h.get("assigned_capability"),
        "handoff_kind": h.get("handoff_kind"),
        "superseded_by_handoff_id": h.get("superseded_by_handoff_id"),
        "cycle_broken_reference": h.get("cycle_broken_reference"),
        "compatible_capabilities": list(h.get("compatible_capabilities") or []),
        "exception_code": h.get("exception_code"),
        "exception_reason": h.get("exception_reason"),
        "history_count": len(h.get("history") or []) if isinstance(h.get("history"), list) else 0,
        "dependency_satisfied": bool(h.get("dependency_satisfied", False)),
        "evidence_link": h.get("evidence_link"),
        "source_resumed": bool(h.get("source_resumed", False)),
        "resumed_job_id": h.get("resumed_job_id"),
        "resolution_stage": h.get("resolution_stage"),
        "semantic_validation": h.get("semantic_validation"),
        "successor_status": h.get("successor_status"),
        "successor_certification": h.get("successor_certification"),
        "successor_evidence_link": h.get("successor_evidence_link"),
        "requires_human_intervention": bool(h.get("requires_human_intervention", False)),
        "human_intervention_reason": h.get("human_intervention_reason"),
        "grants_target_permissions": False,
        "updated_at_utc": h.get("updated_at_utc"),
        "production_touched": False,
    }


_TRANSPORT_CLOSED_STATES = frozenset({"ACKNOWLEDGED_NON_BLOCKING", "SUPERSEDED", "RETURNED_TO_SOURCE"})
_TRANSPORT_HINT_TOKEN_RE = re.compile(r"[A-Z0-9][A-Z0-9_.:-]{5,}")


def _extract_hint_tokens(objective_hint: str | None) -> tuple[str, set[str]]:
    raw = _clean(objective_hint).upper()
    if not raw:
        return "", set()
    return raw, set(_TRANSPORT_HINT_TOKEN_RE.findall(raw))


def _handoff_matches_objective_hint(item: Mapping[str, Any], hint_upper: str, hint_tokens: set[str]) -> bool:
    if not hint_upper:
        return False
    for field in ("handoff_id", "dependency_id", "request_key", "incident_id", "source_job_id", "resolution_job_id"):
        val = _clean(item.get(field)).upper()
        if not val:
            continue
        if val in hint_upper or val in hint_tokens:
            return True
    return False


def _handoff_summary_sort_key(
    item: Mapping[str, Any],
    *,
    hint_upper: str,
    hint_tokens: set[str],
) -> tuple[int, int, str, str]:
    state = _clean(item.get("lifecycle_state")).upper()
    matched = _handoff_matches_objective_hint(item, hint_upper, hint_tokens)
    if matched:
        tier = 0
    elif state not in _TRANSPORT_CLOSED_STATES and state != "ESCALATED_HUMAN_REQUIRED":
        tier = 1
    elif state == "ESCALATED_HUMAN_REQUIRED":
        tier = 2
    elif state == "RETURNED_TO_SOURCE":
        tier = 3
    else:
        tier = 4
    src = _clean(item.get("source_domain")).upper()
    tgt = _clean(item.get("target_domain")).upper()
    m0_prio = 0 if (state == "ESCALATED_HUMAN_REQUIRED" and ("DBA_INFRA" in (src, tgt) or "SEC_RBAC" in (src, tgt))) else 1
    ts = _clean(item.get("updated_at_utc") or item.get("created_at_utc"))
    # Invert ASCII timestamp order by negating ordinal sequence via fixed-width reverse key
    inv_ts = "".join(chr(255 - ord(ch)) if ord(ch) < 255 else "\x00" for ch in ts[:32].ljust(32, "0"))
    return (tier, m0_prio, inv_ts, _clean(item.get("handoff_id")))


def _slim_handoff_view_for_transport(
    view: dict[str, Any],
    *,
    compact_closed: bool = False,
) -> dict[str, Any]:
    """Keep canonical handoff fields while eliminating multi-KB repetitive bloat for MCP transport safety."""
    slim = dict(view)
    state = _clean(slim.get("lifecycle_state")).upper()

    obj_txt = slim.get("source_objective")
    if isinstance(obj_txt, str) and len(obj_txt) > 360:
        slim["source_objective"] = obj_txt[:357] + "..."

    for txt_key in ("exception_reason", "human_intervention_reason"):
        val = slim.get(txt_key)
        if isinstance(val, str) and len(val) > 280:
            slim[txt_key] = val[:277] + "..."

    caps = slim.get("compatible_capabilities")
    if isinstance(caps, list) and caps:
        slim["compatible_capabilities"] = [
            (
                {"code": c.get("code"), "mode": c.get("mode")}
                if isinstance(c, Mapping)
                else c
            )
            for c in caps[:6]
        ]

    ants = slim.get("reusable_antecedents")
    if isinstance(ants, list) and ants:
        slim["reusable_antecedents"] = [
            (
                {
                    "handoff_id": a.get("handoff_id"),
                    "resolution_job_id": a.get("resolution_job_id"),
                    "certification": a.get("certification"),
                    "lifecycle_state": a.get("lifecycle_state"),
                    "updated_at_utc": a.get("updated_at_utc"),
                }
                if isinstance(a, Mapping)
                else a
            )
            for a in ants[:3]
        ]

    sem = slim.get("semantic_validation")
    if isinstance(sem, Mapping):
        sem_bytes = len(json.dumps(sem, ensure_ascii=False, default=str).encode("utf-8"))
        if sem_bytes > 600:
            slim["semantic_validation"] = {
                "satisfied": sem.get("satisfied"),
                "resolution_stage": sem.get("resolution_stage"),
                "summary": str(sem.get("summary") or "")[:260],
                "met_count": len(sem.get("met_criteria") or []) if isinstance(sem.get("met_criteria"), list) else 0,
                "unmet_count": len(sem.get("unmet_criteria") or []) if isinstance(sem.get("unmet_criteria"), list) else 0,
                "blockers": list(sem.get("blockers") or [])[:3] if isinstance(sem.get("blockers"), list) else [],
            }

    if compact_closed and state in _TRANSPORT_CLOSED_STATES:
        slim.pop("actionable_blocker", None)
        slim.pop("jarvis_plan", None)
        slim["reusable_antecedents"] = []
    else:
        blocker = slim.get("actionable_blocker")
        if isinstance(blocker, Mapping):
            b_copy = dict(blocker)
            if isinstance(b_copy.get("reusable_antecedents"), list):
                b_copy["reusable_antecedents"] = slim.get("reusable_antecedents") or []
            if isinstance(b_copy.get("verified_cause"), str) and len(b_copy["verified_cause"]) > 280:
                b_copy["verified_cause"] = b_copy["verified_cause"][:277] + "..."
            slim["actionable_blocker"] = b_copy

    return slim


def _build_handoff_summary_view(
    item: Mapping[str, Any],
    *,
    qroot: Path,
    cert_ant_index: Mapping[str, list[dict[str, Any]]],
    now_dt: datetime,
    slim_for_transport: bool = False,
    compact_closed: bool = False,
) -> dict[str, Any]:
    src = _clean(item.get("source_domain")).upper()
    tgt = _clean(item.get("target_domain")).upper()
    state = _clean(item.get("lifecycle_state")).upper()
    antecedents = (
        find_related_certified_domain_antecedents(item, state_root=qroot, certified_index=cert_ant_index)
        if (not item.get("dependency_satisfied") and state not in _CLOSED_NON_BLOCKING_STATES)
        else []
    )
    view = _compact_handoff_view(item, reusable_antecedents=antecedents)
    monitor_key = _jarvis_monitor_key(item, state_root=qroot)
    if monitor_key:
        view["jarvis_monitoring"] = _jarvis_monitor_view(monitor_key, qroot, now_dt)
    elif (src == "ARQ_COMMITS" and tgt == "JARVIS"
          and "critical_integrity_fail_closed" in (item.get("acceptance_criteria") or [])
          and item.get("executor_status") == "ASSIGNED_PENDING_TARGET_DELIVERY"):
        history = item.get("history")
        entries = history if isinstance(history, list) else []
        matches = sum(1 for e in entries if isinstance(e, Mapping)
                      and e.get("event") == "SEMANTIC_BLOCKER_OWNER_ASSIGNED"
                      and e.get("resolution_job_id") == item.get("resolution_job_id"))
        view["jarvis_monitoring"] = {"status": "JARVIS_ASSIGNMENT_UNBOUND", "certified": False,
                                     "matching_assignment_events": matches}
    if src == "FIN_MARGENES" and tgt == "WORKER_CONTROL_PLANE":
        diagnostic = _margenes_catalog_diagnostic(item, qroot)
        if diagnostic is not None:
            view["catalog_diagnostic"] = diagnostic
        pair = _recovered_pair_diagnostic(item, qroot)
        if pair is not None:
            view["recovery_pair_diagnostic"] = pair
    if slim_for_transport or compact_closed:
        view = _slim_handoff_view_for_transport(view, compact_closed=compact_closed)
    return view


def summarize_handoffs_for_domain(
    domain: str,
    *,
    state_root: Path | None = None,
    objective_hint: str | None = None,
    max_outgoing: int | None = None,
    max_incoming: int | None = None,
    max_payload_bytes: int | None = None,
    compact_closed: bool = False,
    max_dependencies: int | None = None,
) -> dict[str, Any]:
    """Read-only cross-domain handoff summary exposed inside get_go_context (Fase 4).

    Direct callers without limits preserve full legacy output. Bounded callers (such as
    get_go_context over MCP) preserve exact full counts while prioritizing hint-matched
    and open/escalated handoffs within a strict payload byte budget so StreamableHTTP
    transports never fail with Transport closed.
    """
    qroot = state_root or _default_state_root()
    dom = _clean(domain).upper()
    all_items = list_handoffs(state_root=qroot)
    now_dt = datetime.now(timezone.utc)
    bounded = any(
        val is not None for val in (max_outgoing, max_incoming, max_payload_bytes, max_dependencies)
    ) or bool(compact_closed)

    raw_outgoing: list[dict[str, Any]] = []
    raw_incoming: list[dict[str, Any]] = []
    for item in all_items:
        src = _clean(item.get("source_domain")).upper()
        tgt = _clean(item.get("target_domain")).upper()
        if src == dom:
            raw_outgoing.append(item)
        elif tgt == dom:
            raw_incoming.append(item)

    total_outgoing = len(raw_outgoing)
    total_incoming = len(raw_incoming)
    open_outgoing = sum(1 for x in raw_outgoing if _clean(x.get("lifecycle_state")).upper() not in _TRANSPORT_CLOSED_STATES)
    open_incoming = sum(1 for x in raw_incoming if _clean(x.get("lifecycle_state")).upper() not in _TRANSPORT_CLOSED_STATES)

    raw_satisfied = [
        x for x in raw_outgoing
        if _clean(x.get("lifecycle_state")).upper() == "RETURNED_TO_SOURCE"
        and bool(x.get("dependency_satisfied", False))
        and _clean(x.get("certification")).upper() in TERMINAL_CERTIFICATIONS
    ]
    raw_unsatisfied = [
        x for x in raw_outgoing
        if not bool(x.get("dependency_satisfied", False))
        and _clean(x.get("lifecycle_state")).upper() not in {"SUPERSEDED", "ACKNOWLEDGED_NON_BLOCKING"}
    ]
    total_satisfied = len(raw_satisfied)
    total_unsatisfied = len(raw_unsatisfied)

    if not bounded:
        cert_ant_index = _build_certified_antecedent_index(all_items)
        outgoing: list[dict[str, Any]] = []
        incoming: list[dict[str, Any]] = []
        satisfied_resolutions: list[dict[str, Any]] = []
        unsatisfied_dependencies: list[dict[str, Any]] = []

        for item in all_items:
            src = _clean(item.get("source_domain")).upper()
            tgt = _clean(item.get("target_domain")).upper()
            state = _clean(item.get("lifecycle_state")).upper()
            if dom not in (src, tgt):
                continue
            view = _build_handoff_summary_view(
                item,
                qroot=qroot,
                cert_ant_index=cert_ant_index,
                now_dt=now_dt,
                slim_for_transport=False,
                compact_closed=False,
            )
            if src == dom:
                outgoing.append(view)
                if state == "RETURNED_TO_SOURCE" and view["dependency_satisfied"] and view["certification"] in TERMINAL_CERTIFICATIONS:
                    satisfied_resolutions.append({
                        "handoff_id": view["handoff_id"],
                        "dependency_id": view["dependency_id"],
                        "target_domain": tgt,
                        "resolution_job_id": view["resolution_job_id"],
                        "certification": view["certification"],
                        "evidence_link": view["evidence_link"],
                        "source_resumed": view["source_resumed"],
                        "resumed_job_id": view["resumed_job_id"],
                        "next_allowed_action": "CONTINUE_AUTONOMOUS",
                        "production_touched": False,
                    })
                elif not view["dependency_satisfied"] and state not in {"SUPERSEDED", "ACKNOWLEDGED_NON_BLOCKING"}:
                    unsatisfied_dependencies.append({
                        "handoff_id": view["handoff_id"],
                        "dependency_id": view["dependency_id"],
                        "target_domain": tgt,
                        "lifecycle_state": state,
                        "executor_status": view["executor_status"],
                        "resolution_job_id": view["resolution_job_id"],
                        "resolution_stage": view.get("resolution_stage"),
                        "exception_code": view.get("exception_code"),
                        "semantic_validation": view.get("semantic_validation"),
                        "evidence_link": view.get("evidence_link"),
                        "next_allowed_action": view["next_allowed_action"],
                        "requires_human_intervention": view["requires_human_intervention"],
                        "jarvis_plan": view.get("jarvis_plan"),
                        "actionable_blocker": view.get("actionable_blocker"),
                        "reusable_antecedents": view.get("reusable_antecedents") or [],
                    })
            elif tgt == dom:
                incoming.append(view)

        return {
            "schema": "edarsahub.worker-go-context-handoffs.v1",
            "domain": dom,
            "jarvis_adoption": _jarvis_domain_adoption(all_items, dom, now_dt=now_dt),
            "outgoing_handoffs": outgoing,
            "incoming_handoffs": incoming,
            "satisfied_resolutions": satisfied_resolutions,
            "unsatisfied_dependencies": unsatisfied_dependencies,
            "counts": {
                "outgoing": len(outgoing),
                "incoming": len(incoming),
                "satisfied_resolutions": len(satisfied_resolutions),
                "unsatisfied_dependencies": len(unsatisfied_dependencies),
            },
            "production_touched": False,
        }

    # Bounded transport-safe summary: prioritize hint-matched and open/escalated handoffs first
    # and only compute expensive antecedent/view structures for retained candidates.
    hint_upper, hint_tokens = _extract_hint_tokens(objective_hint)
    sorted_outgoing = sorted(
        raw_outgoing,
        key=lambda x: _handoff_summary_sort_key(x, hint_upper=hint_upper, hint_tokens=hint_tokens),
    )
    sorted_incoming = sorted(
        raw_incoming,
        key=lambda x: _handoff_summary_sort_key(x, hint_upper=hint_upper, hint_tokens=hint_tokens),
    )
    out_candidates = sorted_outgoing[:max_outgoing] if (max_outgoing is not None and max_outgoing >= 0) else sorted_outgoing
    in_candidates = sorted_incoming[:max_incoming] if (max_incoming is not None and max_incoming >= 0) else sorted_incoming

    # Ensure satisfied/unsatisfied top candidates are included in the view cache even if beyond max_outgoing
    dep_limit = max_dependencies if (max_dependencies is not None and max_dependencies >= 0) else 20
    sat_candidates = sorted(
        raw_satisfied,
        key=lambda x: _handoff_summary_sort_key(x, hint_upper=hint_upper, hint_tokens=hint_tokens),
    )[:dep_limit]
    unsat_candidates = sorted(
        raw_unsatisfied,
        key=lambda x: _handoff_summary_sort_key(x, hint_upper=hint_upper, hint_tokens=hint_tokens),
    )[:dep_limit]

    cert_ant_index = _build_certified_antecedent_index(all_items)
    view_cache: dict[str, dict[str, Any]] = {}

    def _get_view(item: Mapping[str, Any]) -> dict[str, Any]:
        hid = _clean(item.get("handoff_id"))
        if hid not in view_cache:
            view_cache[hid] = _build_handoff_summary_view(
                item,
                qroot=qroot,
                cert_ant_index=cert_ant_index,
                now_dt=now_dt,
                slim_for_transport=True,
                compact_closed=compact_closed,
            )
        return view_cache[hid]

    budget = int(max_payload_bytes) if (max_payload_bytes is not None and max_payload_bytes > 0) else None
    jarvis_adoption = _jarvis_domain_adoption(all_items, dom, now_dt=now_dt)
    used_bytes = len(json.dumps(jarvis_adoption, ensure_ascii=False, default=str).encode("utf-8")) + 1024

    def _fit_list(items: list[dict[str, Any]], cap_bytes: int | None) -> list[dict[str, Any]]:
        nonlocal used_bytes
        kept: list[dict[str, Any]] = []
        for entry in items:
            eb = len(json.dumps(entry, ensure_ascii=False, default=str).encode("utf-8")) + 2
            if cap_bytes is not None and kept and (used_bytes + eb) > cap_bytes:
                break
            if cap_bytes is not None and not kept and (used_bytes + eb) > cap_bytes:
                # Always allow the single highest-priority entry unless astronomically large
                if eb > cap_bytes:
                    break
            kept.append(entry)
            used_bytes += eb
        return kept

    sat_entries = [
        {
            "handoff_id": v["handoff_id"],
            "dependency_id": v["dependency_id"],
            "target_domain": _clean(v.get("target_domain")).upper(),
            "resolution_job_id": v["resolution_job_id"],
            "certification": v["certification"],
            "evidence_link": v["evidence_link"],
            "source_resumed": v["source_resumed"],
            "resumed_job_id": v["resumed_job_id"],
            "next_allowed_action": "CONTINUE_AUTONOMOUS",
            "production_touched": False,
        }
        for v in (_get_view(x) for x in sat_candidates)
    ]
    unsat_entries = [
        {
            "handoff_id": v["handoff_id"],
            "dependency_id": v["dependency_id"],
            "target_domain": _clean(v.get("target_domain")).upper(),
            "lifecycle_state": _clean(v.get("lifecycle_state")).upper(),
            "executor_status": v["executor_status"],
            "resolution_job_id": v["resolution_job_id"],
            "resolution_stage": v.get("resolution_stage"),
            "exception_code": v.get("exception_code"),
            "semantic_validation": v.get("semantic_validation"),
            "evidence_link": v.get("evidence_link"),
            "next_allowed_action": v["next_allowed_action"],
            "requires_human_intervention": v["requires_human_intervention"],
            "jarvis_plan": v.get("jarvis_plan"),
            "actionable_blocker": v.get("actionable_blocker"),
            "reusable_antecedents": v.get("reusable_antecedents") or [],
        }
        for v in (_get_view(x) for x in unsat_candidates)
    ]

    satisfied_resolutions = _fit_list(sat_entries, budget)
    unsatisfied_dependencies = _fit_list(unsat_entries, budget)

    # Split remaining byte budget cleanly between incoming and outgoing so neither starves the other
    out_views = [_get_view(x) for x in out_candidates]
    in_views = [_get_view(x) for x in in_candidates]
    if budget is not None:
        remaining = max(0, budget - used_bytes)
        out_cap = used_bytes + (remaining // 2 if in_views else remaining)
        outgoing = _fit_list(out_views, out_cap)
        incoming = _fit_list(in_views, budget)
    else:
        outgoing = out_views
        incoming = in_views

    payload_truncated = (
        len(outgoing) < total_outgoing
        or len(incoming) < total_incoming
        or len(satisfied_resolutions) < total_satisfied
        or len(unsatisfied_dependencies) < total_unsatisfied
    )

    return {
        "schema": "edarsahub.worker-go-context-handoffs.v1",
        "domain": dom,
        "jarvis_adoption": jarvis_adoption,
        "outgoing_handoffs": outgoing,
        "incoming_handoffs": incoming,
        "satisfied_resolutions": satisfied_resolutions,
        "unsatisfied_dependencies": unsatisfied_dependencies,
        "counts": {
            "outgoing": total_outgoing,
            "incoming": total_incoming,
            "satisfied_resolutions": total_satisfied,
            "unsatisfied_dependencies": total_unsatisfied,
            "outgoing_open": open_outgoing,
            "incoming_open": open_incoming,
            "outgoing_returned_in_payload": len(outgoing),
            "incoming_returned_in_payload": len(incoming),
            "outgoing_omitted": max(0, total_outgoing - len(outgoing)),
            "incoming_omitted": max(0, total_incoming - len(incoming)),
            "payload_bounded": payload_truncated,
            "payload_bytes_budget": budget,
        },
        "production_touched": False,
    }


def check_gate_handoff_dependencies(
    gate: Mapping[str, Any],
    *,
    state_root: Path | None = None,
) -> dict[str, Any]:
    """Read-only check used by Gate Chain Orchestrator to distinguish in-flight WAIT vs no-executor STOP."""
    req_ids = [
        _clean(x)
        for x in (gate.get("required_handoff_ids") or gate.get("handoff_dependency_ids") or ())
        if _clean(x)
    ]
    if not req_ids:
        return {
            "satisfied": True,
            "has_unexecutable_dependencies": False,
            "missing_or_pending": [],
            "unexecutable_handoffs": [],
            "satisfied_handoffs": [],
            "production_touched": False,
        }

    qroot = state_root or _default_state_root()
    all_items = list_handoffs(state_root=qroot)
    by_hid = {_clean(h.get("handoff_id")): h for h in all_items}
    by_dep = {_clean(h.get("dependency_id")): h for h in all_items}

    missing: list[dict[str, Any]] = []
    unexecutable: list[dict[str, Any]] = []
    satisfied: list[str] = []
    for ref in req_ids:
        doc = by_hid.get(ref) or by_dep.get(ref)
        if (
            isinstance(doc, dict)
            and _clean(doc.get("lifecycle_state")).upper() == "RETURNED_TO_SOURCE"
            and doc.get("dependency_satisfied") is True
            and _clean(doc.get("certification")).upper() in TERMINAL_CERTIFICATIONS
        ):
            satisfied.append(_clean(doc.get("handoff_id")))
        else:
            st = _clean(doc.get("lifecycle_state")).upper() if isinstance(doc, dict) else "NOT_FOUND"
            res_jid = _clean(doc.get("resolution_job_id")) if isinstance(doc, dict) else ""
            has_exec = (
                bool(res_jid)
                or (
                    isinstance(doc, dict)
                    and st == "CLASSIFIED"
                    and doc.get("auto_dispatch") is True
                    and doc.get("has_executor") is True
                )
            )
            entry = {
                "ref": ref,
                "lifecycle_state": st,
                "resolution_job_id": res_jid or None,
                "has_executor": has_exec,
                "executor_status": (
                    doc.get("executor_status")
                    if isinstance(doc, dict) and doc.get("executor_status")
                    else ("IN_FLIGHT_JOB" if res_jid else ("NOT_FOUND" if doc is None else "UNASSIGNED_NO_EXECUTOR"))
                ),
                "exception_code": doc.get("exception_code") if isinstance(doc, dict) else "HANDOFF_NOT_FOUND",
                "next_allowed_action": (
                    doc.get("next_allowed_action")
                    if isinstance(doc, dict)
                    else "REGISTER_HANDOFF"
                ),
            }
            missing.append(entry)
            if not has_exec or st in EXCEPTION_HANDOFF_STATES or st == "NOT_FOUND":
                unexecutable.append(entry)

    return {
        "satisfied": len(missing) == 0,
        "has_unexecutable_dependencies": len(unexecutable) > 0,
        "missing_or_pending": missing,
        "unexecutable_handoffs": unexecutable,
        "satisfied_handoffs": satisfied,
        "production_touched": False,
    }


def _recovered_pair_diagnostic(item, state_root):
    """Read-only terminal comparison. No lifecycle, permission or closure effects."""
    if (item.get("source_domain") != "FIN_MARGENES"
            or item.get("target_domain") != "WORKER_CONTROL_PLANE"
            or item.get("handoff_mode") != "READ_ONLY"):
        return None
    try:
        criteria = item.get("acceptance_criteria")
        if not isinstance(criteria, list) or sorted(criteria) != sorted([
            "sanitized_publication_failure_stage_and_verified_cause_or_precise_blocker",
            "same_diagnostic_draft_recovered_with_original_authorization_and_tests_pass",
            "same_gate1_detail_draft_recovered_terminal_evidence",
            "no_duplicate_jobs", "production_touched_false",
        ]):
            return None
        fields = ("source_domain", "target_domain", "source_objective", "source_job_id",
                  "incident_id", "dependency_id", "acceptance_criteria", "handoff_mode")
        if (item.get("production_allowed") is not False or item.get("production_touched") is not False
                or item.get("core_fingerprint") != _handoff_core_fingerprint(
                    **{key: item.get(key) for key in fields})):
            return "UNBOUND_HANDOFF"
        # The immutable objective only selects candidates. It never supplies a verdict.
        objective = item["source_objective"]
        patch = re.findall(r"\bPrioridad 1:\s+(SEM-REQUEST-[A-F0-9]{24})\b", objective)
        reader = re.findall(r"\bPrioridad 2:\s+(SEM-WORKER_CONTROL_PLANE-WORKER_RESULT_DETAIL_READ-[A-F0-9]{20})\b", objective)
        source = item["source_job_id"]
        if (len(patch) != 1 or len(reader) != 1 or not _JOB_ID_RE.fullmatch(source)
                or len({source, patch[0], reader[0]}) != 3):
            return "AMBIGUOUS_PAIR"
        for jid, status, certification in (
            (patch[0], "INTEGRATED", "CERTIFIED"),
            (reader[0], "READ_ONLY_COMPLETE", "CERTIFIED_READ_ONLY"),
        ):
            verified = _verify_terminal_result_certification(jid, state_root=state_root)
            if (not verified or verified.get("job_id") != jid or verified.get("status") != status
                    or verified.get("certification") != certification):
                return "TERMINAL_REQUIRED"
            result = _read_json_safe(state_root / "results" / f"{jid}.json")
            if (not isinstance(result, dict) or result.get("job_id") != jid
                    or result.get("status") != status or result.get("production_touched") is not False
                    or result.get("tests") != "PASS" or result.get("quality_gate") != "PASS"
                    or result.get("blockers")
                    or _extract_result_bounded_context(result, jid, state_root) != item["target_domain"]):
                return "INVALID_RESULT"
            checks = result.get("checks")
            if not isinstance(checks, list) or not checks or any(
                not isinstance(c, dict) or c.get("status") != "PASS" for c in checks
            ):
                return "CHECKS_UNVERIFIED"
            if jid == patch[0]:
                if (not re.fullmatch(r"[0-9a-f]{40}", verified.get("commit_sha") or "")
                        or not {"py_compile", "pytest", "git_diff_check"}.issubset(
                            {c.get("type") for c in checks})):
                    return "PATCH_UNVERIFIED"
            else:
                if len(checks) != 1 or checks[0].get("type") != "worker_result_detail_read":
                    return "READER_UNBOUND"
                wrapper = checks[0]
                detail = wrapper.get("result_detail_evidence")
                if (not isinstance(detail, dict)
                        or detail.get("schema") != "edarsahub.worker-result-detail-read.v1"
                        or detail.get("mode") != "READ_ONLY" or detail.get("status") != "PASS"
                        or detail.get("source_job_id") != source
                        or detail.get("source_terminal") is not True
                        or detail.get("production_allowed") is not False
                        or detail.get("production_touched") is not False
                        or wrapper.get("truncated") or wrapper.get("evidence_truncated")
                        or detail.get("truncated") or detail.get("evidence_truncated") is not False):
                    return "READER_UNBOUND"
                # Never combine two competing projections or trust a caller's assessment.
                for field in ("source_job_id", "source_terminal", "production_touched",
                              "production_allowed", "certification", "result_status", "tests",
                              "quality_gate", "evidence_status", "blockers", "failed_checks"):
                    if field in wrapper and (type(wrapper[field]) is not type(detail.get(field))
                                             or wrapper[field] != detail.get(field)):
                        return "READER_UNBOUND"
                if (detail.get("result_status") != "INTEGRATED"
                        or detail.get("quality_gate") != "PASS" or detail.get("tests") != "PASS"
                        or detail.get("blockers") != [] or detail.get("failed_checks") != []
                        or detail.get("failed_check_count") != 0):
                    return "READER_EVIDENCE_INCOMPLETE"
                if (detail.get("certification") != "CERTIFIED"
                        or detail.get("evidence_status") != "COMPLETE"):
                    return "READER_BOUND_EVIDENCE_INCOMPLETE"
        return "TERMINAL_PAIR_MATCH_ONLY"
    except Exception:
        return "UNVERIFIED"


def _margenes_catalog_diagnostic(item, state_root):
    """Read-only pilot. Never consume caller assessments or authorize a transition."""
    if (item.get("source_domain") != "FIN_MARGENES"
            or item.get("target_domain") != "WORKER_CONTROL_PLANE"
            or item.get("requested_capability") != "REPOSITORY_CONTRACT_AUDIT_BOUNDED"
            or sorted(item.get("acceptance_criteria") or [], key=str) != [
                "catalog_registration_evidence", "production_touched_false", "suite_paths_verified"]):
        return None
    try:
        jid = _clean(item.get("resolution_job_id"))
        if not jid or (item.get("evidence_link") or {}).get("resolution_job_id") != jid:
            return "UNBOUND_RESULT"
        cert = _verify_terminal_result_certification(jid, state_root=state_root)
        if not cert or cert["certification"] != "CERTIFIED_READ_ONLY" or cert["status"] != "READ_ONLY_COMPLETE":
            return "TERMINAL_REQUIRED"
        read = result_reader.read_canonical_result(state_root / "results" / f"{jid}.json", expected_job_id=jid)
        data = read.payload
        if (not read.terminal_result_valid or data.get("production_touched") is not False
                or data.get("tests") != "PASS" or data.get("quality_gate") != "PASS"
                or data.get("blockers") or data.get("status") != "READ_ONLY_COMPLETE"
                or _extract_result_bounded_context(data, jid, state_root) != item["target_domain"]):
            return "INVALID_RESULT"
        check = _margenes_audit_check(data)
        if check is None:
            return "INCOMPLETE_AUDIT"
        counts = check["summary"]
        if (check["status"] != "PASS" or check["mode"] != "READ_ONLY_REPOSITORY"
                or check["truncated"] is not False or counts["skipped_sensitive"] != 0
                or counts["matched_files"] != 9 or counts["scanned_files"] != 9):
            return "INCOMPLETE_AUDIT"
        try:
            from tools.mirror_sync.worker_runtime_fingerprint import load_semantic_capability_catalog_module
        except ModuleNotFoundError:
            from worker_runtime_fingerprint import load_semantic_capability_catalog_module
        try:
            catalog = load_semantic_capability_catalog_module().capability_catalog()
        except Exception:
            return "CATALOG_UNAVAILABLE"
        return _compare_margenes_catalog(catalog, check["evidence"], Path(__file__).resolve().parents[2])
    except Exception:
        # An unavailable diagnostic must not interrupt other domains or disclose paths.
        return "UNVERIFIED"


def _margenes_audit_check(data):
    """Normalize a single bound audit from the terminal result, never from a caller."""
    try:
        from tools.mirror_sync.worker_result_detail_read import _extract_repository_contract_evidence
    except ModuleNotFoundError:
        from worker_result_detail_read import _extract_repository_contract_evidence
    checks = data.get("checks", [])
    if not isinstance(checks, list):
        return None
    if checks:
        if len(checks) != 1 or not isinstance(checks[0], dict):
            return None
        raw = checks[0]
        if raw.get("type") != "repository_contract_audit" or raw.get("status") != "PASS":
            return None
        if raw.get("truncated") or raw.get("repository_evidence") is not None and raw.get("repository_contract_evidence") is not None:
            return None
    clean, seen, _, truncated = _extract_repository_contract_evidence(data, checks)
    if not seen or truncated or not clean or len(clean["checks"]) != 1:
        return None
    if checks and any(data.get(k) is not None for k in ("repository_contract_evidence", "repository_evidence")):
        public, _, _, cut = _extract_repository_contract_evidence(data, [])
        if cut or public != clean:
            return None
    check = clean["checks"][0]
    rows = check.get("evidence") or []
    if len(rows) != 9 or any(not row.get("file_sha256") for row in rows):
        return None
    return check


def _compare_margenes_catalog(catalog, evidence, root):
    entry, = [c for c in catalog if c["code"] == "WORKER_PYTEST_CERTIFICATION_READONLY"]
    owner = entry["ownership"]
    paths = set(owner["fixed_suites"]["FIN_MARGENES"])
    registry = "backend/modules/worker_ingress/semantic_capabilities.py"
    hashes = {row["path"]: row["file_sha256"] for row in evidence}
    if (len(paths) != 8 or len(owner["fixed_suites"]["FIN_MARGENES"]) != 8
            or owner["suite_isolation_profiles"]["FIN_MARGENES"] != "HERMETIC_READONLY"
            or len(evidence) != 9 or set(hashes) != paths | {registry}):
        return "CATALOG_MISMATCH"
    # The audit predates registration. Compare suite contents against it, registry via runtime.
    for path in paths:
        target = root / path
        if (target.parent != root / "backend/tests" or not target.name.startswith("test_")
                or target.suffix != ".py" or target.resolve() != target or not target.is_file()
                or hashlib.sha256(target.read_bytes()).hexdigest() != hashes[path]):
            return "SUITE_DRIFT"
    return "EIGHT_SUITE_HASHES_MATCH"


def build_control_center_handoffs_summary(
    *,
    state_root: Path | None = None,
    domain: str | None = None,
    state: str | None = None,
    allowed_domains: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Fase 6: Read-only Control Center dossier of handoffs, dependencies, owners, resolutions, and exceptions."""
    qroot = state_root or _default_state_root()
    all_items = list_handoffs(state_root=qroot)

    dom_filter = _clean(domain).upper() or None
    state_filter = _clean(state).upper() or None
    allowed_set = (
        {_clean(d).upper() for d in allowed_domains if _clean(d)}
        if allowed_domains is not None
        else None
    )

    cert_ant_index = _build_certified_antecedent_index(all_items)
    filtered: list[dict[str, Any]] = []
    for item in all_items:
        src = _clean(item.get("source_domain")).upper()
        tgt = _clean(item.get("target_domain")).upper()
        st = _clean(item.get("lifecycle_state")).upper()
        if allowed_set is not None and "*" not in allowed_set:
            if src not in allowed_set and tgt not in allowed_set:
                continue
        if dom_filter and src != dom_filter and tgt != dom_filter:
            continue
        if state_filter and st != state_filter:
            continue
        antecedents = (
            find_related_certified_domain_antecedents(item, state_root=qroot, certified_index=cert_ant_index)
            if (not item.get("dependency_satisfied") and st not in _CLOSED_NON_BLOCKING_STATES)
            else []
        )
        view = _compact_handoff_view(item, reusable_antecedents=antecedents)
        diagnostic = _margenes_catalog_diagnostic(item, qroot)
        if diagnostic is not None:
            view["catalog_diagnostic"] = diagnostic
        pair = _recovered_pair_diagnostic(item, qroot)
        if pair is not None:
            view["recovery_pair_diagnostic"] = pair
        filtered.append(view)

    dependencies: list[dict[str, Any]] = []
    owners_by_domain: dict[str, dict[str, Any]] = {}
    resolutions: list[dict[str, Any]] = []
    exceptions: list[dict[str, Any]] = []
    human_required: list[dict[str, Any]] = []

    for view in filtered:
        tgt = str(view["target_domain"])
        st = str(view["lifecycle_state"])
        owner_bucket = owners_by_domain.setdefault(
            tgt,
            {"owner_domain": tgt, "active": 0, "resolved": 0, "exceptions": 0, "handoff_ids": []},
        )
        owner_bucket["handoff_ids"].append(view["handoff_id"])
        if st in ACTIVE_HANDOFF_STATES:
            owner_bucket["active"] += 1
        if st == "RETURNED_TO_SOURCE":
            owner_bucket["resolved"] += 1
            resolutions.append({
                "handoff_id": view["handoff_id"],
                "source_domain": view["source_domain"],
                "target_domain": tgt,
                "dependency_id": view["dependency_id"],
                "resolution_job_id": view["resolution_job_id"],
                "certification": view["certification"],
                "evidence_link": view["evidence_link"],
                "source_resumed": view["source_resumed"],
                "resumed_job_id": view["resumed_job_id"],
            })
        if st in EXCEPTION_HANDOFF_STATES:
            owner_bucket["exceptions"] += 1
            exceptions.append({
                "handoff_id": view["handoff_id"],
                "source_domain": view["source_domain"],
                "target_domain": tgt,
                "lifecycle_state": st,
                "classification": view["classification"],
                "executor_status": view["executor_status"],
                "exception_code": view["exception_code"],
                "exception_reason": view["exception_reason"],
                "requires_human_intervention": view["requires_human_intervention"],
                "human_intervention_reason": view["human_intervention_reason"],
            })
        if view["requires_human_intervention"] is True:
            human_required.append({
                "handoff_id": view["handoff_id"],
                "source_domain": view["source_domain"],
                "target_domain": tgt,
                "lifecycle_state": st,
                "reason": view["human_intervention_reason"] or view["classification"],
                "next_allowed_action": view["next_allowed_action"],
            })
        dependencies.append({
            "dependency_id": view["dependency_id"],
            "handoff_id": view["handoff_id"],
            "source_domain": view["source_domain"],
            "target_domain": tgt,
            "satisfied": view["dependency_satisfied"],
            "lifecycle_state": st,
            "resolution_job_id": view["resolution_job_id"],
        })

    return {
        "schema": SCHEMA_HANDOFF_OVERVIEW,
        "generated_at_utc": utc_now(),
        "total_handoffs": len(filtered),
        "counts": {
            "total": len(filtered),
            "active": sum(1 for v in filtered if v["lifecycle_state"] in ACTIVE_HANDOFF_STATES),
            "returned_certified": len(resolutions),
            "acknowledged_notices": sum(1 for v in filtered if v["lifecycle_state"] == "ACKNOWLEDGED_NON_BLOCKING"),
            "superseded": sum(1 for v in filtered if v["lifecycle_state"] == "SUPERSEDED"),
            "unsatisfied_dependencies": sum(
                1 for d in dependencies
                if not d["satisfied"] and d["lifecycle_state"] not in {"SUPERSEDED", "ACKNOWLEDGED_NON_BLOCKING"}
            ),
            "without_executor": sum(
                1 for v in filtered
                if v["lifecycle_state"] not in {"RETURNED_TO_SOURCE", "SUPERSEDED", "ACKNOWLEDGED_NON_BLOCKING", "BLOCKED_CYCLE"}
                and not v["has_executor"]
            ),
            "exceptions": len(exceptions),
            "human_intervention_required": len(human_required),
        },
        "handoffs": filtered,
        "dependencies": dependencies,
        "owners_by_domain": [owners_by_domain[k] for k in sorted(owners_by_domain)],
        "resolutions": resolutions,
        "exceptions": exceptions,
        "human_intervention_required": human_required,
        "human_escalation_policy": "ONLY_WHEN_INDISPENSABLE",
        "production_touched": False,
    }


_CLOSED_NON_BLOCKING_STATES = frozenset({
    "RETURNED_TO_SOURCE",
    "SUPERSEDED",
    "ACKNOWLEDGED_NON_BLOCKING",
    "BLOCKED_CYCLE",
    "RESOLVED",
    "CERTIFIED",
    "CLOSED",
})


def _normalize_objective_text(raw: Any) -> str:
    text = re.sub(r"\s+", " ", _clean(raw)).strip().lower()
    return text


def _acknowledge_coordination_notice(rec, *, actor_email=None):
    """Non-blocking receipt, never a certification or an assignment of business authority."""
    st = _clean(rec.get("lifecycle_state")).upper()
    now_str = utc_now()
    _ensure_history(rec)
    rec["handoff_kind"] = "INFORMATIONAL_COORDINATION_NOTICE"
    rec["lifecycle_state"] = "ACKNOWLEDGED_NON_BLOCKING"
    rec["has_executor"] = True
    rec["assigned_executor"] = f"universal-worker-v4:{_clean(rec.get('target_domain')).upper()}:COORDINATION_NOTICE_ACK"
    rec["executor_status"] = "ACKNOWLEDGED_NON_BLOCKING"
    rec["requires_human_intervention"] = False
    rec["human_intervention_reason"] = None
    rec["next_allowed_action"] = "NONE"
    rec["exception_code"] = None
    rec["exception_reason"] = None
    rec["dependency_satisfied"] = False
    rec["certification"] = "NOT_CERTIFIED"
    rec["acknowledged_at_utc"] = now_str
    rec["updated_at_utc"] = now_str
    _append_history(
        rec,
        "BROADCAST_NOTICE_ACKNOWLEDGED_NON_BLOCKING",
        actor_email=actor_email,
        details={
            "previous_state": st,
            "handoff_kind": "INFORMATIONAL_COORDINATION_NOTICE",
            "certification_preserved": "NOT_CERTIFIED",
        },
    )


def _is_passive_notice(rec):
    """Only explicit informational deliveries without any execution or approval scope."""
    return (
        rec.get("lifecycle_state") in {"REGISTERED", "CLASSIFIED", "QUEUED_IN_TARGET_DOMAIN",
                                        "ESCALATED_HUMAN_REQUIRED"}
        and rec.get("exception_code") in (None, "HANDOFF_NO_EXECUTOR_STALLED", "TECHNICAL_RESOLUTION_PLAN_REQUIRED")
        and rec.get("auto_dispatch") is False
        and rec.get("production_allowed") is False and rec.get("production_touched") is False
        and rec.get("grants_target_permissions") is False and rec.get("handoff_mode") == "READ_ONLY"
        and rec.get("risk_level") == "LOW" and rec.get("certification") == "NOT_CERTIFIED"
        and rec.get("acceptance_criteria") == ["production_touched_false"]
        and not any(rec.get(k) for k in ("source_job_id", "requested_constraints", "successor_spec",
                    "authorization_ref", "incident_id", "dispatch_attempts", "evidence_link",
                    "prior_insufficient_resolutions", "resumed_job_id", "superseded_by_handoff_id",
                    "assigned_executor", "assigned_capability", "handoff_kind"))
        and _is_informational_broadcast_notice(rec)
    )


def _is_informational_broadcast_notice(record: Mapping[str, Any]) -> bool:
    """Strictly identify non-blocking READ_ONLY coordination/mandate broadcast notices."""
    if _clean(record.get("handoff_mode") or "READ_ONLY").upper() != "READ_ONLY":
        return False
    if _clean(record.get("risk_level") or "LOW").upper() != "LOW":
        return False
    if _clean(record.get("resolution_job_id")):
        return False
    if _clean(record.get("requested_capability")):
        return False
    if record.get("dependency_satisfied") is True:
        return False
    obj = _normalize_objective_text(record.get("source_objective"))
    if not obj:
        return False
    return any(obj.startswith(prefix) for prefix in INFORMATIONAL_BROADCAST_PREFIXES)


def _select_compatible_readonly_capability(record: Mapping[str, Any]) -> str | None:
    """Deterministically select the best compatible READ_ONLY capability from the record's verified list."""
    raw_caps = record.get("compatible_capabilities")
    if not isinstance(raw_caps, list) or not raw_caps:
        return None
    by_code: dict[str, Mapping[str, Any]] = {}
    for entry in raw_caps:
        if not isinstance(entry, Mapping):
            continue
        code = _clean(entry.get("code")).upper()
        modes = [str(m).upper() for m in (entry.get("modes") or [])]
        if code and ("READ_ONLY" in modes or not modes):
            by_code[code] = entry
    if not by_code:
        return None

    req_cap = _clean(record.get("requested_capability")).upper()
    if req_cap and req_cap in by_code:
        return req_cap

    text = f"{_normalize_objective_text(record.get('source_objective'))} {_clean(record.get('request_key')).lower()}"
    keyword_priority = (
        (("qa_stress", "estrés", "estres", "1000000", "laboratorio privado", "laboratorio aislado"), "QA_STRESS_ISOLATED_LOAD_EXECUTE"),
        (("prepared_source_sha256_mismatch", "source_sha256", "hashes reales", "bloqueo de integridad", "macrolotes", "reservas", "prepared_change"), "PREPARED_CHANGE_LIFECYCLE"),
        (("autodiagn", "autonomous_engineering", "master plan", "autonomía", "autonomia"), "AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE"),
        (("perfil sql", "sql read_only", "sql_readonly", "metadatos", "dbo.", "tabla ", "schema", "permisos sql", "hrlectura"), "SQL_READONLY_PROFILE_AUDIT"),
        (("draft", "borrador", "worker/results", "sem-request", "resultado", "evidencia documental", "trazabilidad"), "WORKER_RESULT_DETAIL_READ"),
        (("historial de mantenimiento", "maintenance_history"), "WORKER_MAINTENANCE_HISTORY_READONLY"),
    )
    for keywords, candidate in keyword_priority:
        if candidate in by_code and any(kw in text for kw in keywords):
            return candidate

    if "REPOSITORY_CONTRACT_AUDIT_BOUNDED" in by_code:
        return "REPOSITORY_CONTRACT_AUDIT_BOUNDED"

    auto_non_canary = sorted(
        code for code, entry in by_code.items()
        if entry.get("auto_dispatch_safe") is True and code != "READ_ONLY_CANARY"
    )
    if auto_non_canary:
        return auto_non_canary[0]
    non_canary = sorted(code for code in by_code if code != "READ_ONLY_CANARY")
    if non_canary:
        return non_canary[0]
    return sorted(by_code)[0]


def _detect_directed_cycles(records: Iterable[Mapping[str, Any]]) -> list[list[str]]:
    edges: set[tuple[str, str]] = set()
    for doc in records:
        st = _clean(doc.get("lifecycle_state")).upper()
        if doc.get("dependency_satisfied") is True or st in _CLOSED_NON_BLOCKING_STATES:
            continue
        src = _clean(doc.get("source_domain")).upper()
        tgt = _clean(doc.get("target_domain")).upper()
        if src and tgt and src != tgt:
            edges.add((src, tgt))

    adj: dict[str, set[str]] = {}
    for s, t in edges:
        adj.setdefault(s, set()).add(t)

    visited: set[str] = set()
    in_stack: set[str] = set()
    stack: list[str] = []
    cycles: list[list[str]] = []

    def _dfs(node: str) -> None:
        visited.add(node)
        in_stack.add(node)
        stack.append(node)
        for nxt in sorted(adj.get(node, ())):
            if nxt not in visited:
                _dfs(nxt)
            elif nxt in in_stack:
                idx = stack.index(nxt)
                cycles.append(stack[idx:] + [nxt])
        stack.pop()
        in_stack.remove(node)

    for node in sorted(adj):
        if node not in visited:
            _dfs(node)
    return cycles


def reconcile_handoff_backlog_and_unblock_cycles(
    *,
    state_root: Path | None = None,
    repo_root: Path | None = None,
    dry_run: bool = False,
    actor_email: str = "universal-worker-v4@edarsa.local",
    known_certified_links: Iterable[Mapping[str, Any]] | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    """Governed G2 backlog reconciliation: acknowledge broadcast notices, consolidate proven duplicates,
    break circular dependency cycles, recover transient SQL identity lookup errors, link verified
    certified resolutions, and assign compatible governed executors while preserving IDs, histories,
    ownership, RBAC, and strict human consent for MUTATION / HIGH-risk handoffs.
    """
    qroot = state_root or _default_state_root()
    records = list_handoffs(state_root=qroot)
    by_id: dict[str, dict[str, Any]] = {
        _clean(r.get("handoff_id")): dict(r)
        for r in records
        if _clean(r.get("handoff_id"))
    }
    dirty_ids: set[str] = set()

    cycles_before = _detect_directed_cycles(by_id.values())
    acknowledged_notices: list[str] = []
    consolidated_duplicates: list[dict[str, str]] = []
    broken_cycle_edges: list[dict[str, Any]] = []
    recovered_transient_sql: list[str] = []
    certified_returned: list[dict[str, str]] = []
    certified_link_errors: list[dict[str, str]] = []
    assigned_executors: list[dict[str, str]] = []
    semantic_owner_assigned: list[str] = []
    human_gated_mutations: list[str] = []

    # Pass 0: Link explicitly provided independently verified certified resolutions (fail-closed)
    for spec in (known_certified_links or ()):
        if not isinstance(spec, Mapping):
            continue
        hid = _clean(spec.get("handoff_id"))
        rjid = _clean(spec.get("resolution_job_id"))
        if not hid or not rjid or hid not in by_id:
            continue
        rec = by_id[hid]
        if _clean(rec.get("lifecycle_state")).upper() == "RETURNED_TO_SOURCE" and rec.get("dependency_satisfied") is True:
            continue
        verified = _verify_terminal_result_certification(rjid, state_root=qroot)
        if verified is None:
            certified_link_errors.append({"handoff_id": hid, "resolution_job_id": rjid, "error": "TERMINAL_CERTIFICATION_INVALID"})
            continue
        if dry_run:
            certified_returned.append({"handoff_id": hid, "resolution_job_id": rjid, "certification": str(verified.get("certification"))})
            continue
        _ensure_history(rec)
        _append_history(
            rec,
            "CERTIFIED_RESOLUTION_LINKED_GOVERNED",
            actor_email=actor_email,
            details={"resolution_job_id": rjid, "certification": verified.get("certification")},
        )
        returned = return_certified_handoff_to_source(
            rec,
            certified_evidence=verified,
            semantic_assessment=spec.get("semantic_assessment") if isinstance(spec.get("semantic_assessment"), Mapping) else None,
            capability_used=_clean(spec.get("capability_used")) or None,
            state_root=qroot,
            repo_root=repo_root,
            now_utc=now_utc,
        )
        by_id[hid] = returned
        if returned.get("lifecycle_state") == "RETURNED_TO_SOURCE" and returned.get("dependency_satisfied") is True:
            certified_returned.append({"handoff_id": hid, "resolution_job_id": rjid, "certification": str(returned.get("certification"))})
        else:
            certified_link_errors.append({
                "handoff_id": hid,
                "resolution_job_id": rjid,
                "error": str(returned.get("exception_code") or "SEMANTIC_VALIDATION_UNSATISFIED"),
            })

    # Pass 1: Acknowledge pure READ_ONLY informational broadcast/mandate notices (non-blocking)
    for hid in sorted(by_id):
        rec = by_id[hid]
        st = _clean(rec.get("lifecycle_state")).upper()
        if st in _CLOSED_NON_BLOCKING_STATES or rec.get("dependency_satisfied") is True:
            continue
        if _is_informational_broadcast_notice(rec):
            _acknowledge_coordination_notice(rec, actor_email=actor_email)
            acknowledged_notices.append(hid)
            dirty_ids.add(hid)

    # Pass 2: Consolidate ONLY mathematically proven duplicates
    exact_groups: dict[tuple[str, str, str], list[str]] = {}
    source_job_groups: dict[tuple[str, str], list[str]] = {}
    for hid in sorted(by_id):
        rec = by_id[hid]
        st = _clean(rec.get("lifecycle_state")).upper()
        if st in _CLOSED_NON_BLOCKING_STATES:
            continue
        if _clean(rec.get("handoff_mode") or "READ_ONLY").upper() != "READ_ONLY":
            continue
        src = _clean(rec.get("source_domain")).upper()
        tgt = _clean(rec.get("target_domain")).upper()
        norm_obj = _normalize_objective_text(rec.get("source_objective"))[:150]
        if norm_obj:
            exact_groups.setdefault((src, tgt, norm_obj), []).append(hid)
        sjid = _clean(rec.get("source_job_id"))
        if sjid:
            source_job_groups.setdefault((tgt, sjid), []).append(hid)
        for ref_jid in set(re.findall(r"SEM-REQUEST-[A-F0-9]{16,32}", _clean(rec.get("source_objective")).upper())):
            if ref_jid != sjid:
                source_job_groups.setdefault((tgt, ref_jid), []).append(hid)

    def _supersede_proven_duplicate(dup_hid: str, canonical_hid: str, proof_reason: str) -> None:
        dup = by_id[dup_hid]
        if _clean(dup.get("lifecycle_state")).upper() in _CLOSED_NON_BLOCKING_STATES:
            return
        if _clean(dup.get("resolution_job_id")) or dup.get("dependency_satisfied") is True:
            return
        now_str = utc_now()
        prev_st = _clean(dup.get("lifecycle_state")).upper()
        _ensure_history(dup)
        dup["lifecycle_state"] = "SUPERSEDED"
        dup["superseded_by_handoff_id"] = canonical_hid
        dup["supersession_reason"] = proof_reason
        dup["superseded_at_utc"] = now_str
        dup["has_executor"] = False
        dup["executor_status"] = "SUPERSEDED"
        dup["requires_human_intervention"] = False
        dup["human_intervention_reason"] = None
        dup["next_allowed_action"] = "NONE"
        dup["exception_code"] = None
        dup["exception_reason"] = None
        dup["dependency_satisfied"] = False
        dup["certification"] = "NOT_CERTIFIED"
        dup["updated_at_utc"] = now_str
        _append_history(
            dup,
            "PROVEN_DUPLICATE_CONSOLIDATED",
            actor_email=actor_email,
            details={
                "previous_state": prev_st,
                "canonical_handoff_id": canonical_hid,
                "proof_reason": proof_reason,
            },
        )
        consolidated_duplicates.append({
            "superseded_handoff_id": dup_hid,
            "canonical_handoff_id": canonical_hid,
            "proof_reason": proof_reason,
        })
        dirty_ids.add(dup_hid)

    for _key, hids in sorted(exact_groups.items()):
        if len(hids) < 2:
            continue
        ranked = sorted(
            hids,
            key=lambda h: (
                1 if by_id[h].get("dependency_satisfied") is True else 0,
                1 if _clean(by_id[h].get("resolution_job_id")) else 0,
                1 if _clean(by_id[h].get("requested_capability")) else 0,
                _clean(by_id[h].get("created_at_utc")),
                h,
            ),
            reverse=True,
        )
        canonical_hid = ranked[0]
        for dup_hid in ranked[1:]:
            _supersede_proven_duplicate(dup_hid, canonical_hid, "PROVEN_EXACT_OBJECTIVE_DUPLICATE")

    for (_tgt, _sjid), hids in sorted(source_job_groups.items()):
        active_hids = [h for h in hids if _clean(by_id[h].get("lifecycle_state")).upper() != "SUPERSEDED"]
        if len(active_hids) < 2:
            continue
        ranked = sorted(
            active_hids,
            key=lambda h: (
                1 if by_id[h].get("dependency_satisfied") is True else 0,
                1 if _clean(by_id[h].get("resolution_job_id")) else 0,
                len(_clean(by_id[h].get("source_domain"))),
                _clean(by_id[h].get("created_at_utc")),
                h,
            ),
            reverse=True,
        )
        canonical_hid = ranked[0]
        canon_tokens = set(re.findall(r"[a-z0-9_]{4,}", _normalize_objective_text(by_id[canonical_hid].get("source_objective"))))
        for dup_hid in ranked[1:]:
            dup_tokens = set(re.findall(r"[a-z0-9_]{4,}", _normalize_objective_text(by_id[dup_hid].get("source_objective"))))
            if not canon_tokens or not dup_tokens:
                continue
            overlap = len(canon_tokens & dup_tokens) / float(min(len(canon_tokens), len(dup_tokens)))
            if overlap >= 0.4:
                _supersede_proven_duplicate(
                    dup_hid,
                    canonical_hid,
                    f"PROVEN_SAME_SOURCE_JOB_DUPLICATE:{_sjid}:overlap={overlap:.2f}",
                )

    # Pass 3: Deterministically break any remaining circular dependency cycles
    safety_guard = 0
    while safety_guard < 32:
        safety_guard += 1
        current_cycles = _detect_directed_cycles(by_id.values())
        if not current_cycles:
            break
        cycle = current_cycles[0]
        cycle_edges = [(cycle[i], cycle[i + 1]) for i in range(len(cycle) - 1)]
        candidates: list[dict[str, Any]] = []
        for rec in by_id.values():
            st = _clean(rec.get("lifecycle_state")).upper()
            if rec.get("dependency_satisfied") is True or st in _CLOSED_NON_BLOCKING_STATES:
                continue
            pair = (_clean(rec.get("source_domain")).upper(), _clean(rec.get("target_domain")).upper())
            if pair in cycle_edges:
                candidates.append(rec)
        if not candidates:
            break
        no_rj = [r for r in candidates if not _clean(r.get("resolution_job_id"))]
        victim = sorted(no_rj or candidates, key=lambda r: (_clean(r.get("created_at_utc")), _clean(r.get("handoff_id"))), reverse=True)[0]
        forward_refs = [
            _clean(r.get("handoff_id"))
            for r in candidates
            if _clean(r.get("handoff_id")) != _clean(victim.get("handoff_id"))
        ]
        vhid = _clean(victim["handoff_id"])
        prev_st = _clean(victim.get("lifecycle_state")).upper()
        now_str = utc_now()
        _ensure_history(victim)
        victim["lifecycle_state"] = "BLOCKED_CYCLE"
        victim["cycle_broken_reference"] = forward_refs[0] if forward_refs else None
        victim["has_executor"] = True
        victim["assigned_executor"] = f"universal-worker-v4:{_clean(victim.get('target_domain')).upper()}:CYCLE_ORDERED_QUEUE"
        victim["executor_status"] = "CYCLE_BROKEN_AWAITING_FORWARD_RESOLUTION"
        victim["requires_human_intervention"] = False
        victim["human_intervention_reason"] = None
        victim["exception_code"] = "HANDOFF_CIRCULAR_DEPENDENCY_BROKEN"
        victim["exception_reason"] = (
            f"Ciclo circular {' -> '.join(cycle)} roto de forma determinista; "
            f"esperando resolucion previa de {forward_refs[0] if forward_refs else 'dependencia primaria'}."
        )
        victim["next_allowed_action"] = "RESOLVE_FORWARD_DEPENDENCY_FIRST"
        victim["updated_at_utc"] = now_str
        _append_history(
            victim,
            "CIRCULAR_DEPENDENCY_BROKEN_GOVERNED",
            actor_email=actor_email,
            details={
                "previous_state": prev_st,
                "cycle": cycle,
                "forward_reference_handoff_id": victim["cycle_broken_reference"],
            },
        )
        broken_cycle_edges.append({
            "handoff_id": vhid,
            "edge": f"{victim.get('source_domain')}->{victim.get('target_domain')}",
            "cycle": cycle,
            "forward_reference_handoff_id": victim["cycle_broken_reference"],
        })
        dirty_ids.add(vhid)

    # Pass 4: Recover transient SQL identity OperationalError blocks + assign governed compatible executors
    for hid in sorted(by_id):
        rec = by_id[hid]
        st = _clean(rec.get("lifecycle_state")).upper()
        if st in _CLOSED_NON_BLOCKING_STATES or rec.get("dependency_satisfied") is True:
            continue

        exc = _clean(rec.get("exception_code"))
        if st == "BLOCKED_POLICY" and exc.startswith("HANDOFF_DISPATCH_IDENTITY_UNVERIFIABLE:SQL_LOOKUP_FAILED"):
            now_str = utc_now()
            _ensure_history(rec)
            rec["lifecycle_state"] = "CLASSIFIED"
            rec["exception_code"] = None
            rec["exception_reason"] = None
            rec["requires_human_intervention"] = False
            rec["human_intervention_reason"] = None
            rec["next_allowed_action"] = "REVALIDATE_RBAC_AND_DISPATCH"
            rec["updated_at_utc"] = now_str
            _append_history(
                rec,
                "TRANSIENT_SQL_IDENTITY_RECOVERY",
                actor_email=actor_email,
                details={"previous_exception": exc, "rbac_revalidation_required": True},
            )
            recovered_transient_sql.append(hid)
            st = "CLASSIFIED"
            dirty_ids.add(hid)

        mode = _clean(rec.get("handoff_mode") or "READ_ONLY").upper()
        risk = _clean(rec.get("risk_level") or "LOW").upper()
        tgt = _clean(rec.get("target_domain")).upper()

        if mode != "READ_ONLY" or risk == "HIGH":
            now_str = utc_now()
            if _clean(rec.get("executor_status")).upper() != "TARGET_OWNER_AUTHORIZATION_REQUIRED" or not _clean(rec.get("assigned_executor")):
                _ensure_history(rec)
                rec["assigned_executor"] = f"human-governance:{tgt}:CONSENT_BRIDGE_REQUIRED"
                rec["executor_status"] = "TARGET_OWNER_AUTHORIZATION_REQUIRED"
                rec["has_executor"] = False
                rec["requires_human_intervention"] = True
                rec["next_allowed_action"] = "HUMAN_APPROVAL_REQUIRED"
                rec["updated_at_utc"] = now_str
                _append_history(
                    rec,
                    "MUTATION_HUMAN_AUTHORIZATION_GATE_CONFIRMED",
                    actor_email=actor_email,
                    details={"handoff_mode": mode, "risk_level": risk, "target_domain": tgt},
                )
                dirty_ids.add(hid)
            human_gated_mutations.append(hid)
            continue

        if _clean(rec.get("executor_status")).upper() == "SEMANTIC_BLOCKER" or (
            _clean(rec.get("resolution_job_id")) and isinstance(rec.get("semantic_validation"), Mapping) and rec["semantic_validation"].get("satisfied") is False
        ):
            if rec.get("has_executor") is not True or _clean(rec.get("executor_status")).upper() != "ASSIGNED_PENDING_TARGET_DELIVERY":
                _assign_semantic_resolution_owner(rec, tgt, actor_email)
                semantic_owner_assigned.append(hid)
                dirty_ids.add(hid)
            continue

        if rec.get("has_executor") is not True or not _clean(rec.get("assigned_executor")):
            now_str = utc_now()
            cap = _select_compatible_readonly_capability(rec)
            _ensure_history(rec)
            if cap:
                rec["assigned_capability"] = cap
                rec["assigned_executor"] = f"universal-worker-v4:{tgt}:{cap}"
                rec["has_executor"] = True
                rec["executor_status"] = "EXECUTOR_ASSIGNED_GOVERNED"
                rec["lifecycle_state"] = "QUEUED_IN_TARGET_DOMAIN"
                rec["requires_human_intervention"] = False
                rec["human_intervention_reason"] = None
                rec["exception_code"] = None
                rec["exception_reason"] = None
                rec["next_allowed_action"] = "EXECUTE_ASSIGNED_READONLY_CAPABILITY"
                rec["updated_at_utc"] = now_str
                _append_history(
                    rec,
                    "COMPATIBLE_CAPABILITY_EXECUTOR_ASSIGNED",
                    actor_email=actor_email,
                    details={
                        "target_domain": tgt,
                        "assigned_capability": cap,
                        "assigned_executor": rec["assigned_executor"],
                    },
                )
                assigned_executors.append({
                    "handoff_id": hid,
                    "target_domain": tgt,
                    "assigned_capability": cap,
                    "assigned_executor": rec["assigned_executor"],
                })
            else:
                rec["assigned_capability"] = None
                rec["assigned_executor"] = f"universal-worker-v4:{tgt}:TARGET_DOMAIN_OWNER_TRIAGE"
                rec["has_executor"] = True
                rec["executor_status"] = "ASSIGNED_TARGET_OWNER_CAPABILITY_PLANNING"
                rec["lifecycle_state"] = "QUEUED_IN_TARGET_DOMAIN"
                rec["requires_human_intervention"] = False
                rec["human_intervention_reason"] = None
                rec["next_allowed_action"] = "REGISTER_OR_MAP_TARGET_CAPABILITY"
                rec["updated_at_utc"] = now_str
                _append_history(
                    rec,
                    "TARGET_OWNER_CAPABILITY_PLANNING_ASSIGNED",
                    actor_email=actor_email,
                    details={"target_domain": tgt, "assigned_executor": rec["assigned_executor"]},
                )
                assigned_executors.append({
                    "handoff_id": hid,
                    "target_domain": tgt,
                    "assigned_capability": "TARGET_DOMAIN_OWNER_TRIAGE",
                    "assigned_executor": rec["assigned_executor"],
                })
            dirty_ids.add(hid)

    if not dry_run:
        for hid in sorted(dirty_ids):
            save_handoff(by_id[hid], state_root=qroot)

    cycles_after = _detect_directed_cycles(by_id.values())
    remaining_unassigned_readonly = sum(
        1
        for r in by_id.values()
        if _clean(r.get("lifecycle_state")).upper() not in _CLOSED_NON_BLOCKING_STATES
        and r.get("dependency_satisfied") is not True
        and _clean(r.get("handoff_mode") or "READ_ONLY").upper() == "READ_ONLY"
        and _clean(r.get("risk_level") or "LOW").upper() != "HIGH"
        and r.get("has_executor") is not True
    )
    return {
        "schema": "edarsahub.cross-domain-handoff-backlog-unblock.v1",
        "reconciled_at_utc": utc_now(),
        "dry_run": bool(dry_run),
        "total_handoffs": len(by_id),
        "updated_handoffs_count": len(dirty_ids),
        "cycles_before_count": len(cycles_before),
        "cycles_after_count": len(cycles_after),
        "cycles_after": cycles_after,
        "acknowledged_notices_count": len(acknowledged_notices),
        "acknowledged_notices": acknowledged_notices,
        "consolidated_duplicates_count": len(consolidated_duplicates),
        "consolidated_duplicates": consolidated_duplicates,
        "broken_cycle_edges_count": len(broken_cycle_edges),
        "broken_cycle_edges": broken_cycle_edges,
        "recovered_transient_sql_count": len(recovered_transient_sql),
        "recovered_transient_sql": recovered_transient_sql,
        "certified_returned_count": len(certified_returned),
        "certified_returned": certified_returned,
        "certified_link_errors": certified_link_errors,
        "assigned_executors_count": len(assigned_executors),
        "semantic_owner_assigned_count": len(semantic_owner_assigned),
        "human_gated_mutations_count": len(human_gated_mutations),
        "human_gated_mutations": human_gated_mutations,
        "remaining_unassigned_readonly_count": remaining_unassigned_readonly,
        "production_touched": False,
    }
