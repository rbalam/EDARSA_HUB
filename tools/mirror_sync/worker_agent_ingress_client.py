#!/usr/bin/env python3
"""Canonical authenticated ingress client for Antigravity (AGY), GitHub Copilot, and EDARSA Copilot Supervisor.

Reuses ONLY the existing Universal Worker V4 HTTP boundary (/api/internal/worker/*),
canonical SQL RBAC (AuthRepository + RBACSQLService RBAC_ADMIN), and OAuth/MCP scoped
internal token exchange (service_credential.py / oauth_server.py).

Security invariants (fail-closed):
- NEVER creates a parallel service, queue, or authentication store.
- NEVER prints, logs, or writes tokens, passwords, or secrets to stdout/disk.
- NEVER allows arbitrary filesystem reads via HTTP (local package loading accepts ONLY
  validated edarsahub.worker-v4-gate-package.v1 JSON inside explicit allowed roots).
- NEVER auto-approves human consent (REQUEST_CONSENT stays PENDING_HUMAN_CONSENT).
- NEVER allows production_allowed=True or Production branch mutations.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Mapping

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = REPO_ROOT / "backend"
for _p in (str(REPO_ROOT), str(BACKEND_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

ALLOWED_AGENT_CLIENTS = frozenset({
    "ANTIGRAVITY",
    "GITHUB_COPILOT",
    "EDARSA_COPILOT_SUPERVISOR",
    "CHATGPT_MCP",
})
ALLOWED_PACKAGE_ROOTS = (
    (REPO_ROOT / "tmp" / "agent_handoffs").resolve(),
    Path("/tmp").resolve(),
)
_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_DEFAULT_BACKEND_URL = "http://127.0.0.1:8001"
_MCP_RESOURCE = "https://edarsahub.internal/api/mcp"


class AgentIngressError(RuntimeError):
    """Fail-closed authenticated agent ingress error (never includes secret values)."""


def _load_env_idempotent() -> None:
    try:
        from dotenv import load_dotenv
        env_file = BACKEND_ROOT / ".env"
        if env_file.is_file():
            load_dotenv(env_file, override=False)
    except Exception:
        pass


def validate_agent_client(agent_client: str) -> str:
    clean = str(agent_client or "").strip().upper()
    if clean not in ALLOWED_AGENT_CLIENTS:
        raise AgentIngressError(f"AGENT_CLIENT_FORBIDDEN:{clean or 'EMPTY'}")
    return clean


def validate_package_file_path(raw_path: str | Path) -> Path:
    """Restrict local package loading to validated JSON files inside explicit allowed roots (no arbitrary FS access)."""
    text = str(raw_path or "").strip()
    if not text or ".." in Path(text).parts:
        raise AgentIngressError("PACKAGE_PATH_FORBIDDEN")
    resolved = Path(text).resolve()
    if not any(resolved == root or root in resolved.parents for root in ALLOWED_PACKAGE_ROOTS):
        raise AgentIngressError("PACKAGE_PATH_OUTSIDE_ALLOWED_ROOTS")
    if not resolved.is_file() or resolved.suffix.lower() != ".json":
        raise AgentIngressError("PACKAGE_FILE_NOT_FOUND")
    return resolved


def load_validated_gate_package(raw_path: str | Path) -> dict[str, Any]:
    path = validate_package_file_path(raw_path)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise AgentIngressError("PACKAGE_JSON_INVALID") from exc
    if not isinstance(data, dict):
        raise AgentIngressError("PACKAGE_JSON_INVALID")
    meta = data.get("meta")
    if not isinstance(meta, dict) or meta.get("schema") != "edarsahub.worker-v4-gate-package.v1":
        raise AgentIngressError("PACKAGE_SCHEMA_UNSUPPORTED")
    if meta.get("production_allowed") is not False:
        raise AgentIngressError("PRODUCTION_FORBIDDEN")
    return data


def _resolve_backend_url(backend_url: str | None = None) -> str:
    raw = str(backend_url or os.environ.get("EDARSAHUB_MCP_BACKEND_URL") or _DEFAULT_BACKEND_URL).strip().rstrip("/")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AgentIngressError("BACKEND_URL_INVALID")
    return raw


def _mint_authenticated_session(
    *,
    agent_client: str,
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Obtain a short-lived scoped internal Bearer token in memory ONLY via canonical OAuth/RBAC.

    Priority:
    1) Canonical service credential exchange via POST /api/internal/worker/auth/exchange
       when EDARSAHUB_MCP_SERVICE_CREDENTIAL is present in process env.
    2) Canonical SQL RBAC verification (AuthRepository + RBACSQLService RBAC_ADMIN +
       resolve_identity_scopes + mint_scoped_internal_access_token) for an active canonical user.
    """
    client_code = validate_agent_client(agent_client)
    base_url = _resolve_backend_url(backend_url)
    _load_env_idempotent()

    service_cred = str(os.environ.get("EDARSAHUB_MCP_SERVICE_CREDENTIAL") or "").strip()
    if service_cred:
        req = urllib.request.Request(
            f"{base_url}/api/internal/worker/auth/exchange",
            method="POST",
            headers={"Authorization": f"Bearer {service_cred}", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise AgentIngressError(f"SERVICE_CREDENTIAL_EXCHANGE_DENIED:{exc.code}") from exc
        except Exception as exc:
            raise AgentIngressError("SERVICE_CREDENTIAL_EXCHANGE_UNAVAILABLE") from exc
        token = str(body.get("access_token") or "").strip()
        if not token:
            raise AgentIngressError("SERVICE_CREDENTIAL_EXCHANGE_EMPTY")
        return token, {
            "agent_client": client_code,
            "auth_channel": "OAUTH_SERVICE_CREDENTIAL_EXCHANGE",
            "scopes": list(body.get("scopes") or []),
            "verified": True,
        }

    email = str(actor_email or os.environ.get("EDARSAHUB_AGENT_ACTOR_EMAIL") or "").strip().lower()
    if not email or not _EMAIL_RE.fullmatch(email):
        raise AgentIngressError("AUTHENTICATED_ACTOR_EMAIL_REQUIRED")

    from core.rbac_sql.service import RBACSQLService
    from modules.auth.repository import AuthRepository
    from modules.worker_mcp.oauth_server import (
        mint_scoped_internal_access_token,
        resolve_identity_scopes,
    )

    user = AuthRepository.get_user_by_email(email)
    if not isinstance(user, dict) or not bool(user.get("active")):
        raise AgentIngressError("ACTOR_IDENTITY_NOT_FOUND_OR_INACTIVE")

    sql_uid = user.get("_sql_usuario_id") or user.get("UsuarioID")
    if not sql_uid:
        raise AgentIngressError("ACTOR_SQL_IDENTITY_MISSING")
    sql_uid_int = int(sql_uid)
    if not RBACSQLService.can_access_permission(sql_uid_int, "RBAC_ADMIN"):
        raise AgentIngressError("ACTOR_RBAC_ADMIN_REQUIRED")

    scopes = resolve_identity_scopes(user)
    if not scopes:
        raise AgentIngressError("ACTOR_SCOPES_EMPTY")

    token = mint_scoped_internal_access_token(
        user_id=str(user.get("id") or sql_uid_int),
        email=str(user.get("email") or email).strip().lower(),
        role=str(user.get("role") or "Usuario"),
        scopes=scopes,
        resource=_MCP_RESOURCE,
        usuario_id=sql_uid_int,
        public_uuid=str(user.get("id") or ""),
    )
    return token, {
        "agent_client": client_code,
        "auth_channel": "CANONICAL_SQL_RBAC_SCOPED_JWT",
        "email": str(user.get("email") or email).strip().lower(),
        "usuario_id": sql_uid_int,
        "role": str(user.get("role") or ""),
        "scopes": sorted(scopes),
        "verified": True,
    }


def _http_json(
    *,
    method: str,
    url: str,
    token: str,
    payload: Mapping[str, Any] | None = None,
    timeout: float = 30.0,
) -> dict[str, Any]:
    data = json.dumps(dict(payload), ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method.upper(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")[:1000]
        raise AgentIngressError(f"WORKER_INGRESS_HTTP_{exc.code}:{raw}") from exc
    except Exception as exc:
        raise AgentIngressError(f"WORKER_INGRESS_UNAVAILABLE:{type(exc).__name__}") from exc


def verify_agent_identity(
    *,
    agent_client: str = "ANTIGRAVITY",
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> dict[str, Any]:
    """Verify authenticated identity end-to-end against live /api/internal/worker/capabilities (zero secrets returned)."""
    base_url = _resolve_backend_url(backend_url)
    token, identity = _mint_authenticated_session(
        agent_client=agent_client,
        actor_email=actor_email,
        backend_url=base_url,
    )
    caps = _http_json(method="GET", url=f"{base_url}/api/internal/worker/capabilities", token=token)
    return {
        "ok": True,
        "identity": identity,
        "ingress_reachable": True,
        "capabilities_count": len(caps.get("capabilities") or []),
        "production_allowed": False,
        "production_touched": False,
    }


def preflight_objective_authenticated(
    objective_payload: Mapping[str, Any],
    *,
    agent_client: str = "ANTIGRAVITY",
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> dict[str, Any]:
    if objective_payload.get("production_allowed") is True:
        raise AgentIngressError("PRODUCTION_FORBIDDEN")
    base_url = _resolve_backend_url(backend_url)
    token, _identity = _mint_authenticated_session(
        agent_client=agent_client,
        actor_email=actor_email,
        backend_url=base_url,
    )
    return _http_json(
        method="POST",
        url=f"{base_url}/api/internal/worker/objectives/preflight",
        token=token,
        payload=objective_payload,
    )


def submit_objective_authenticated(
    objective_payload: Mapping[str, Any],
    *,
    agent_client: str = "ANTIGRAVITY",
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> dict[str, Any]:
    if objective_payload.get("production_allowed") is True:
        raise AgentIngressError("PRODUCTION_FORBIDDEN")
    base_url = _resolve_backend_url(backend_url)
    token, _identity = _mint_authenticated_session(
        agent_client=agent_client,
        actor_email=actor_email,
        backend_url=base_url,
    )
    return _http_json(
        method="POST",
        url=f"{base_url}/api/internal/worker/objectives",
        token=token,
        payload=objective_payload,
    )


def get_go_context_authenticated(
    domain: str,
    *,
    agent_client: str = "ANTIGRAVITY",
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> dict[str, Any]:
    base_url = _resolve_backend_url(backend_url)
    token, _identity = _mint_authenticated_session(
        agent_client=agent_client,
        actor_email=actor_email,
        backend_url=base_url,
    )
    qs = urllib.parse.urlencode({"domain": str(domain).strip().upper(), "project": "EDARSAHUB"})
    return _http_json(method="GET", url=f"{base_url}/api/internal/worker/context?{qs}", token=token)


def get_prepared_package_authenticated(
    *,
    domain: str,
    prepared_id: str | None = None,
    handoff_id: str | None = None,
    request_key: str | None = None,
    agent_client: str = "ANTIGRAVITY",
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> dict[str, Any]:
    constraints: dict[str, Any] = {"action": "GET"}
    if prepared_id:
        constraints["prepared_id"] = str(prepared_id).strip()
    if handoff_id:
        constraints["handoff_id"] = str(handoff_id).strip()
    if request_key:
        constraints["request_key"] = str(request_key).strip()
    payload = {
        "objective": f"Recuperar paquete preparado autorizado para dominio {str(domain).strip().upper()} sin acceso arbitrario al filesystem.",
        "bounded_context": str(domain).strip().upper(),
        "mode": "READ_ONLY",
        "capability": "PREPARED_CHANGE_LIFECYCLE",
        "constraints": constraints,
    }
    return submit_objective_authenticated(
        payload,
        agent_client=agent_client,
        actor_email=actor_email,
        backend_url=backend_url,
    )


def prepare_from_gate_package(
    package_path: str | Path,
    *,
    handoff_id: str | None = None,
    refresh_base_head: bool = False,
    agent_client: str = "ANTIGRAVITY",
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> dict[str, Any]:
    pkg = load_validated_gate_package(package_path)
    step1 = dict(pkg.get("step_1_prepare_change_request") or {})
    if step1.get("capability") != "PREPARED_CHANGE_LIFECYCLE":
        raise AgentIngressError("PACKAGE_STEP1_CAPABILITY_INVALID")
    constraints = dict(step1.get("constraints") or {})
    constraints["action"] = "PREPARE"
    if handoff_id:
        constraints["handoff_id"] = str(handoff_id).strip()
    if refresh_base_head:
        live_head = subprocess.check_output(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True).strip()
        constraints["base_head_sha"] = live_head
    step1["constraints"] = constraints
    step1["mode"] = "MUTATION"
    return submit_objective_authenticated(
        step1,
        agent_client=agent_client,
        actor_email=actor_email,
        backend_url=backend_url,
    )


def request_consent_from_gate_package(
    package_path: str | Path,
    *,
    handoff_id: str | None = None,
    refresh_base_head: bool = False,
    agent_client: str = "ANTIGRAVITY",
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> dict[str, Any]:
    """Prepare a PENDING_HUMAN_CONSENT request (NEVER auto-approves human consent)."""
    pkg = load_validated_gate_package(package_path)
    step2 = dict(pkg.get("step_2_request_consent") or {})
    if step2.get("capability") != "GATE_AUTHORIZATION_LIFECYCLE":
        raise AgentIngressError("PACKAGE_STEP2_CAPABILITY_INVALID")
    constraints = dict(step2.get("constraints") or {})
    constraints["action"] = "REQUEST_CONSENT"
    if handoff_id:
        constraints["handoff_id"] = str(handoff_id).strip()
    if refresh_base_head:
        live_head = subprocess.check_output(["git", "-C", str(REPO_ROOT), "rev-parse", "HEAD"], text=True).strip()
        constraints["base_head_sha"] = live_head
    step2["constraints"] = constraints
    step2["mode"] = "READ_ONLY"
    return submit_objective_authenticated(
        step2,
        agent_client=agent_client,
        actor_email=actor_email,
        backend_url=backend_url,
    )


def build_prepared_submit_payload(
    *,
    domain: str,
    prepared_id: str,
    package_sha256: str,
    authorization_ref: str,
    objective: str | None = None,
) -> dict[str, Any]:
    dom = str(domain or "").strip().upper()
    if not dom:
        raise AgentIngressError("BOUNDED_CONTEXT_REQUIRED")
    prep = str(prepared_id or "").strip()
    digest = str(package_sha256 or "").strip().lower()
    auth_ref = str(authorization_ref or "").strip()
    if not prep or not re.fullmatch(r"[0-9a-f]{64}", digest) or not auth_ref:
        raise AgentIngressError("PREPARED_SUBMIT_CONSTRAINTS_INVALID")
    return {
        "objective": str(objective or f"Ejecutar paquete preparado {prep} para dominio {dom} mediante Universal Worker V4.").strip(),
        "bounded_context": dom,
        "mode": "MUTATION",
        "capability": "PREPARED_CHANGE_LIFECYCLE",
        "constraints": {
            "action": "SUBMIT",
            "prepared_id": prep,
            "package_sha256": digest,
            "authorization_ref": auth_ref,
        },
    }


def preflight_prepared_package_authenticated(
    *,
    domain: str,
    prepared_id: str,
    package_sha256: str,
    authorization_ref: str,
    objective: str | None = None,
    agent_client: str = "ANTIGRAVITY",
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> dict[str, Any]:
    payload = build_prepared_submit_payload(
        domain=domain,
        prepared_id=prepared_id,
        package_sha256=package_sha256,
        authorization_ref=authorization_ref,
        objective=objective,
    )
    return preflight_objective_authenticated(
        payload,
        agent_client=agent_client,
        actor_email=actor_email,
        backend_url=backend_url,
    )


def submit_prepared_package_authenticated(
    *,
    domain: str,
    prepared_id: str,
    package_sha256: str,
    authorization_ref: str,
    objective: str | None = None,
    agent_client: str = "ANTIGRAVITY",
    actor_email: str | None = None,
    backend_url: str | None = None,
) -> dict[str, Any]:
    payload = build_prepared_submit_payload(
        domain=domain,
        prepared_id=prepared_id,
        package_sha256=package_sha256,
        authorization_ref=authorization_ref,
        objective=objective,
    )
    return submit_objective_authenticated(
        payload,
        agent_client=agent_client,
        actor_email=actor_email,
        backend_url=backend_url,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Canonical authenticated Universal Worker V4 agent ingress client")
    parser.add_argument("--agent-client", default="ANTIGRAVITY", choices=sorted(ALLOWED_AGENT_CLIENTS))
    parser.add_argument("--actor-email", default=None)
    parser.add_argument("--backend-url", default=None)
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("verify-identity")

    p_ctx = sub.add_parser("get-context")
    p_ctx.add_argument("--domain", required=True)

    p_prep = sub.add_parser("prepare")
    p_prep.add_argument("--package-path", required=True)
    p_prep.add_argument("--handoff-id", default=None)
    p_prep.add_argument("--refresh-base-head", action="store_true")

    p_get = sub.add_parser("get-prepared")
    p_get.add_argument("--domain", required=True)
    p_get.add_argument("--prepared-id", default=None)
    p_get.add_argument("--handoff-id", default=None)
    p_get.add_argument("--request-key", default=None)

    p_cons = sub.add_parser("request-consent")
    p_cons.add_argument("--package-path", required=True)
    p_cons.add_argument("--handoff-id", default=None)
    p_cons.add_argument("--refresh-base-head", action="store_true")

    p_pf_sub = sub.add_parser("preflight-prepared")
    p_pf_sub.add_argument("--domain", required=True)
    p_pf_sub.add_argument("--prepared-id", required=True)
    p_pf_sub.add_argument("--package-sha256", required=True)
    p_pf_sub.add_argument("--authorization-ref", required=True)
    p_pf_sub.add_argument("--objective", default=None)

    p_sub = sub.add_parser("submit-prepared")
    p_sub.add_argument("--domain", required=True)
    p_sub.add_argument("--prepared-id", required=True)
    p_sub.add_argument("--package-sha256", required=True)
    p_sub.add_argument("--authorization-ref", required=True)
    p_sub.add_argument("--objective", default=None)

    args = parser.parse_args(argv)
    if args.cmd == "verify-identity":
        res = verify_agent_identity(agent_client=args.agent_client, actor_email=args.actor_email, backend_url=args.backend_url)
    elif args.cmd == "get-context":
        res = get_go_context_authenticated(args.domain, agent_client=args.agent_client, actor_email=args.actor_email, backend_url=args.backend_url)
    elif args.cmd == "prepare":
        res = prepare_from_gate_package(
            args.package_path,
            handoff_id=args.handoff_id,
            refresh_base_head=args.refresh_base_head,
            agent_client=args.agent_client,
            actor_email=args.actor_email,
            backend_url=args.backend_url,
        )
    elif args.cmd == "get-prepared":
        res = get_prepared_package_authenticated(
            domain=args.domain,
            prepared_id=args.prepared_id,
            handoff_id=args.handoff_id,
            request_key=args.request_key,
            agent_client=args.agent_client,
            actor_email=args.actor_email,
            backend_url=args.backend_url,
        )
    elif args.cmd == "request-consent":
        res = request_consent_from_gate_package(
            args.package_path,
            handoff_id=args.handoff_id,
            refresh_base_head=args.refresh_base_head,
            agent_client=args.agent_client,
            actor_email=args.actor_email,
            backend_url=args.backend_url,
        )
    elif args.cmd == "preflight-prepared":
        res = preflight_prepared_package_authenticated(
            domain=args.domain,
            prepared_id=args.prepared_id,
            package_sha256=args.package_sha256,
            authorization_ref=args.authorization_ref,
            objective=args.objective,
            agent_client=args.agent_client,
            actor_email=args.actor_email,
            backend_url=args.backend_url,
        )
    elif args.cmd == "submit-prepared":
        res = submit_prepared_package_authenticated(
            domain=args.domain,
            prepared_id=args.prepared_id,
            package_sha256=args.package_sha256,
            authorization_ref=args.authorization_ref,
            objective=args.objective,
            agent_client=args.agent_client,
            actor_email=args.actor_email,
            backend_url=args.backend_url,
        )
    else:
        raise AgentIngressError(f"UNSUPPORTED_CMD:{args.cmd}")
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
