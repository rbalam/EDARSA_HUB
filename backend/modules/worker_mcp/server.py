"""Minimal MCP transport for the certified EDARSAHUB semantic ingress."""

from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import os
from pathlib import Path
import re
import time
from typing import Any

try:
    from mcp.server import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
except ImportError:  # mcp 1.x (backend-compatible: starlette 0.37)
    from mcp.server.fastmcp import FastMCP as MCPServer
    try:
        from mcp.server.fastmcp.exceptions import ToolError
    except ImportError:
        class ToolError(ValueError):  # type: ignore[no-redef]
            pass
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.middleware.bearer_auth import (
    AuthenticatedUser,
    RequireAuthMiddleware,
)
from mcp.server.auth.provider import TokenVerifier
from mcp.server.auth.settings import AuthSettings
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import AnyHttpUrl
from starlette.routing import Route

from .auth import EdarsahubTokenVerifier
from .client import (
    WorkerMcpAuthorizationError,
    WorkerMcpBackendError,
    WorkerMcpUpstreamUnavailableError,
    WorkerMcpValidationError,
    classify_mcp_connector_incident_family,
    extract_safe_publication_diagnostic,
    get_go_context as backend_get_go_context,
    get_job_status as backend_get_job_status,
    get_runtime_convergence as backend_get_runtime_convergence,
    list_capabilities as backend_list_capabilities,
    preflight_objective as backend_preflight_objective,
    record_mcp_connector_incident,
    submit_objective as backend_submit_objective,
)
from .config import WorkerMcpConfig
from .oauth_discovery import MCP_SCOPES
from .oauth_pkce import OAuthValidationError
from .oauth_security import SUPPORTED_SCOPES, require_tool_scope


_BACKEND_URL: str | None = None
SUBMIT_OBJECTIVE_SCOPE = "worker:submit"
GET_JOB_STATUS_SCOPE = "worker:status"
TOOL_REQUIRED_SCOPES: dict[str, str] = {
    "submit_objective": SUBMIT_OBJECTIVE_SCOPE,
    "get_job_status": GET_JOB_STATUS_SCOPE,
    "get_go_context": GET_JOB_STATUS_SCOPE,
    "list_capabilities": GET_JOB_STATUS_SCOPE,
    "preflight_objective": GET_JOB_STATUS_SCOPE,
    "get_runtime_convergence": GET_JOB_STATUS_SCOPE,
}
ADVERTISED_MCP_SCOPE_STRING = " ".join(MCP_SCOPES)
_MAX_INSPECT_BODY_BYTES = 262144
_PENDING_HTTP_AUTH_CHALLENGE: ContextVar[dict[str, Any] | None] = ContextVar(
    "edarsahub_mcp_http_auth_challenge",
    default=None,
)


def build_www_authenticate_header(
    *,
    error: str,
    description: str,
    resource_metadata_url: Any | None = None,
    scope: str | None = None,
) -> str:
    parts = [
        f'error="{error}"',
        f'error_description="{description}"',
    ]
    if resource_metadata_url:
        parts.append(f'resource_metadata="{resource_metadata_url}"')
    if scope:
        parts.append(f'scope="{scope}"')
    return "Bearer " + ", ".join(parts)


def _step_up_scope_string(
    granted_scopes: frozenset[str],
    required_scope: str,
) -> str:
    combined = granted_scopes | {required_scope}
    ordered = [scope for scope in MCP_SCOPES if scope in combined]
    return " ".join(ordered) if ordered else ADVERTISED_MCP_SCOPE_STRING


def _extract_tool_scope_checks(raw_body: bytes) -> list[tuple[str, str]]:
    if not raw_body:
        return []
    try:
        decoded = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError, ValueError):
        return []

    items = decoded if isinstance(decoded, list) else [decoded]
    checks: list[tuple[str, str]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        if item.get("method") != "tools/call":
            continue
        params = item.get("params")
        if not isinstance(params, dict):
            continue
        tool_name = params.get("name")
        if isinstance(tool_name, str) and tool_name in TOOL_REQUIRED_SCOPES:
            checks.append((tool_name, TOOL_REQUIRED_SCOPES[tool_name]))
    return checks


class McpOAuthBoundaryEndpoint:
    """ASGI OAuth 2.1 + RFC 6750/9728 boundary for MCP HTTP requests.

    - Emits HTTP 401 with WWW-Authenticate advertising available MCP scopes
      without granting any scope automatically.
    - Emits HTTP 403 insufficient_scope with WWW-Authenticate step-up scope
      challenge when a tool call lacks its required scope, preserving HTTP 200
      for valid operations and keeping get_job_status accessible with
      worker:status.
    """

    def __init__(
        self,
        app: Any,
        *,
        resource_metadata_url: Any | None = None,
    ):
        self.app = app
        self.resource_metadata_url = resource_metadata_url

    async def _send_json(
        self,
        send: Any,
        *,
        status_code: int,
        payload: dict[str, Any],
        www_authenticate: str | None = None,
    ) -> None:
        body_bytes = json.dumps(
            payload,
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body_bytes)).encode("ascii")),
            (b"cache-control", b"no-store"),
        ]
        if www_authenticate:
            headers.append(
                (b"www-authenticate", www_authenticate.encode("utf-8"))
            )
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": headers,
            }
        )
        await send(
            {
                "type": "http.response.body",
                "body": body_bytes,
                "more_body": False,
            }
        )

    async def _send_unauthorized(
        self,
        send: Any,
        description: str = "Authentication required",
    ) -> None:
        challenge = build_www_authenticate_header(
            error="invalid_token",
            description=description,
            resource_metadata_url=self.resource_metadata_url,
            scope=ADVERTISED_MCP_SCOPE_STRING,
        )
        await self._send_json(
            send,
            status_code=401,
            payload={
                "error": "invalid_token",
                "error_description": description,
            },
            www_authenticate=challenge,
        )

    async def _send_insufficient_scope(
        self,
        send: Any,
        *,
        required_scope: str,
        granted_scopes: frozenset[str],
        tool_name: str | None = None,
    ) -> None:
        description = f"Insufficient scope; required scope: {required_scope}"
        challenge = build_www_authenticate_header(
            error="insufficient_scope",
            description=description,
            resource_metadata_url=self.resource_metadata_url,
            scope=_step_up_scope_string(granted_scopes, required_scope),
        )
        payload: dict[str, Any] = {
            "error": "insufficient_scope",
            "error_description": description,
            "required_scope": required_scope,
            "code": "INSUFFICIENT_SCOPE",
        }
        if tool_name:
            payload["tool"] = tool_name
        await self._send_json(
            send,
            status_code=403,
            payload=payload,
            www_authenticate=challenge,
        )

    async def _send_forbidden(self, send: Any, *, code: str) -> None:
        await self._send_json(
            send,
            status_code=403,
            payload={
                "error": "access_denied",
                "error_description": "Authorization forbidden for requested operation",
                "code": code,
            },
        )

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        auth_user = scope.get("user")
        if not isinstance(auth_user, AuthenticatedUser):
            await self._send_unauthorized(send)
            return

        access_token = getattr(auth_user, "access_token", None)
        if access_token is None or not getattr(access_token, "token", None):
            await self._send_unauthorized(send)
            return

        expires_at = getattr(access_token, "expires_at", None)
        if expires_at is not None:
            if (
                isinstance(expires_at, bool)
                or not isinstance(expires_at, (int, float))
                or expires_at <= time.time()
            ):
                await self._send_unauthorized(
                    send,
                    description="Access token expired",
                )
                return

        raw_scopes = getattr(auth_user, "scopes", None)
        if not isinstance(raw_scopes, (list, tuple, set, frozenset)):
            await self._send_unauthorized(send)
            return
        granted_scopes = frozenset(
            str(item) for item in raw_scopes if isinstance(item, str) and item
        )
        if not granted_scopes or not granted_scopes.issubset(SUPPORTED_SCOPES):
            await self._send_unauthorized(send)
            return

        downstream_receive = receive
        if str(scope.get("method") or "").upper() == "POST":
            buffered_messages: list[dict[str, Any]] = []
            body_chunks: list[bytes] = []
            total_bytes = 0
            overflow = False
            while True:
                message = await receive()
                buffered_messages.append(message)
                msg_type = message.get("type")
                if msg_type == "http.request":
                    chunk = message.get("body", b"") or b""
                    total_bytes += len(chunk)
                    if total_bytes > _MAX_INSPECT_BODY_BYTES:
                        overflow = True
                        break
                    body_chunks.append(chunk)
                    if not message.get("more_body", False):
                        break
                else:
                    break

            if not overflow:
                for tool_name, required_scope in _extract_tool_scope_checks(
                    b"".join(body_chunks)
                ):
                    try:
                        require_tool_scope(required_scope, granted_scopes)
                    except OAuthValidationError:
                        await self._send_insufficient_scope(
                            send,
                            required_scope=required_scope,
                            granted_scopes=granted_scopes,
                            tool_name=tool_name,
                        )
                        return

            replay_index = 0

            async def _replay_receive() -> dict[str, Any]:
                nonlocal replay_index
                if replay_index < len(buffered_messages):
                    msg = buffered_messages[replay_index]
                    replay_index += 1
                    return msg
                return await receive()

            downstream_receive = _replay_receive

        ctx_token = _PENDING_HTTP_AUTH_CHALLENGE.set(None)
        suppressed = False
        try:
            async def _intercept_send(event: dict[str, Any]) -> None:
                nonlocal suppressed
                pending = _PENDING_HTTP_AUTH_CHALLENGE.get()
                if pending is not None and event.get("type") == "http.response.start":
                    suppressed = True
                    _PENDING_HTTP_AUTH_CHALLENGE.set(None)
                    kind = pending.get("kind")
                    if pending.get("status") == 401 or kind == "invalid_token":
                        await self._send_unauthorized(send)
                    elif kind == "insufficient_scope":
                        await self._send_insufficient_scope(
                            send,
                            required_scope=str(
                                pending.get("required_scope")
                                or SUBMIT_OBJECTIVE_SCOPE
                            ),
                            granted_scopes=granted_scopes,
                            tool_name=pending.get("tool_name"),
                        )
                    else:
                        await self._send_forbidden(
                            send,
                            code=str(
                                pending.get("code")
                                or "AUTHORIZATION_FORBIDDEN"
                            ),
                        )
                    return
                if suppressed and event.get("type") == "http.response.body":
                    return
                await send(event)

            await self.app(scope, downstream_receive, _intercept_send)
        finally:
            _PENDING_HTTP_AUTH_CHALLENGE.reset(ctx_token)


def _attach_oauth_stepup_boundary(starlette_app: Any) -> Any:
    routes = getattr(starlette_app, "routes", None)
    if not isinstance(routes, list):
        return starlette_app
    for idx, route in enumerate(routes):
        endpoint = getattr(route, "endpoint", None)
        if isinstance(route, Route) and isinstance(
            endpoint,
            RequireAuthMiddleware,
        ):
            routes[idx] = Route(
                route.path,
                endpoint=McpOAuthBoundaryEndpoint(
                    endpoint.app,
                    resource_metadata_url=endpoint.resource_metadata_url,
                ),
            )
    return starlette_app


def _bearer_token() -> str:
    access_token = get_access_token()
    if access_token is None or not access_token.token:
        raise PermissionError("MCP_AUTH_REQUIRED")
    return str(access_token.token)


_DEFAULT_BEARER_TOKEN = _bearer_token


def _authorized_bearer_token(required_scope: str) -> str:
    access_token = get_access_token()
    if access_token is None:
        if _bearer_token is not _DEFAULT_BEARER_TOKEN:
            token = _bearer_token()
            if not token:
                _PENDING_HTTP_AUTH_CHALLENGE.set(
                    {"status": 401, "kind": "invalid_token"}
                )
                raise PermissionError("MCP_AUTH_REQUIRED")
            return str(token)
        _PENDING_HTTP_AUTH_CHALLENGE.set(
            {"status": 401, "kind": "invalid_token"}
        )
        raise PermissionError("MCP_AUTH_REQUIRED")

    if not access_token.token:
        _PENDING_HTTP_AUTH_CHALLENGE.set(
            {"status": 401, "kind": "invalid_token"}
        )
        raise PermissionError("MCP_AUTH_REQUIRED")

    expires_at = getattr(access_token, "expires_at", None)
    if expires_at is not None:
        if (
            isinstance(expires_at, bool)
            or not isinstance(expires_at, (int, float))
            or expires_at <= time.time()
        ):
            _PENDING_HTTP_AUTH_CHALLENGE.set(
                {"status": 401, "kind": "invalid_token"}
            )
            raise PermissionError("MCP_TOKEN_EXPIRED")

    raw_scopes = getattr(access_token, "scopes", None)
    if not isinstance(raw_scopes, (list, tuple, set, frozenset)):
        _PENDING_HTTP_AUTH_CHALLENGE.set(
            {
                "status": 403,
                "kind": "insufficient_scope",
                "required_scope": required_scope,
            }
        )
        raise PermissionError("MCP_SCOPE_FORBIDDEN:INSUFFICIENT_SCOPE")

    granted_scopes = frozenset(
        str(item) for item in raw_scopes if isinstance(item, str) and item
    )
    try:
        require_tool_scope(required_scope, granted_scopes)
    except OAuthValidationError as exc:
        _PENDING_HTTP_AUTH_CHALLENGE.set(
            {
                "status": 403,
                "kind": "insufficient_scope",
                "required_scope": required_scope,
            }
        )
        raise PermissionError(f"MCP_SCOPE_FORBIDDEN:{exc}") from exc

    return str(access_token.token)


def _backend_url() -> str:
    if not _BACKEND_URL:
        raise RuntimeError("MCP_BACKEND_NOT_CONFIGURED")
    return _BACKEND_URL


logger = logging.getLogger("edarsahub.worker_mcp")
_SAFE_MCP_CORR_RE = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")
_SAFE_MCP_CAP_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,119}$")
_MCP_SENSITIVE_TOKENS = ("secret", "token", "password", "credential", "jwt", "bearer", "api_key", "apikey")


def _safe_correlation_id(raw: str | None) -> str | None:
    text = str(raw or "").strip()
    if not text or not _SAFE_MCP_CORR_RE.fullmatch(text):
        return None
    low = text.lower()
    if any(tok in low for tok in _MCP_SENSITIVE_TOKENS):
        return None
    return text


def _safe_capability_name(raw: str | None) -> str | None:
    text = str(raw or "").strip().upper()
    if not text or not _SAFE_MCP_CAP_RE.fullmatch(text):
        return None
    return text


def _log_mcp_tool_error(
    *,
    tool_name: str,
    http_status: int,
    error_code: str,
    rejected_field: str | None,
    capability: str | None,
    correlation_id: str | None,
    retryable: bool | None = None,
) -> None:
    """Structured secret-free diagnostic logging for MCP tool rejections and upstream failures."""
    logger.warning(
        "worker_mcp_tool_error timestamp_utc=%s tool=%s http_status=%s error_code=%s "
        "rejected_field=%s capability=%s correlation_id=%s retryable=%s",
        datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        tool_name,
        int(http_status),
        error_code,
        rejected_field or "none",
        _safe_capability_name(capability) or "none",
        _safe_correlation_id(correlation_id) or "none",
        "none" if retryable is None else ("true" if retryable else "false"),
    )
    record_mcp_connector_incident(
        tool_name=tool_name,
        http_status=http_status,
        error_code=error_code,
        capability=capability,
        correlation_id=correlation_id,
        retryable=retryable,
    )


def _raise_mapped_upstream_error(
    exc: (
        WorkerMcpAuthorizationError
        | WorkerMcpValidationError
        | WorkerMcpUpstreamUnavailableError
        | WorkerMcpBackendError
    ),
    *,
    default_required_scope: str,
    tool_name: str,
    capability: str | None = None,
    correlation_id: str | None = None,
) -> None:
    if isinstance(exc, WorkerMcpValidationError):
        from .client import extract_safe_validation_diagnostic

        status_num = int(exc.status_code or 422)
        diag = extract_safe_validation_diagnostic(exc.payload)
        cap_val = diag.get("capability") or _safe_capability_name(capability)
        field_val = diag.get("rejected_field")
        _log_mcp_tool_error(
            tool_name=tool_name,
            http_status=status_num,
            error_code=exc.reason_code,
            rejected_field=field_val,
            capability=cap_val,
            correlation_id=correlation_id,
            retryable=False,
        )
        parts = [f"VALIDATION_ERROR_{status_num}:{exc.reason_code}"]
        if field_val:
            parts.append(f"field={field_val}")
        if cap_val:
            parts.append(f"capability={cap_val}")
        if diag.get("allowed_correction"):
            parts.append(f"hint={diag['allowed_correction']}")
        raise ToolError(" | ".join(parts)) from exc

    if isinstance(exc, WorkerMcpUpstreamUnavailableError):
        status_num = int(exc.status_code or 503)
        cap_val = _safe_capability_name(capability)
        reason_code = str(exc.reason_code or "UPSTREAM_UNAVAILABLE").strip().upper()
        pub_diag = extract_safe_publication_diagnostic(exc.payload)
        retryable = (
            bool(pub_diag["retryable"])
            if isinstance(pub_diag.get("retryable"), bool)
            else bool(exc.retryable)
        )
        category = pub_diag.get("category")
        pub_error_code = pub_diag.get("error_code")
        pub_job_id = pub_diag.get("job_id")
        recovery_required = pub_diag.get("recovery_required")
        _log_mcp_tool_error(
            tool_name=tool_name,
            http_status=status_num,
            error_code=pub_error_code or reason_code,
            rejected_field="upstream_runtime",
            capability=cap_val,
            correlation_id=correlation_id,
            retryable=retryable,
        )
        prefix = (
            f"UPSTREAM_TIMEOUT_{status_num}:{reason_code}"
            if reason_code == "UPSTREAM_TIMEOUT"
            else f"UPSTREAM_UNAVAILABLE_{status_num}:{reason_code}"
        )
        if pub_diag.get("recommended_action"):
            hint = str(pub_diag["recommended_action"])
        elif reason_code == "UPSTREAM_TIMEOUT":
            hint = (
                "Upstream timed out; do not auto-retry blindly. Verify status with "
                "get_job_status or preflight_objective before re-submitting to avoid duplicates."
            )
        elif reason_code == "BACKEND_UNREACHABLE":
            hint = (
                "Backend ingress temporarily unreachable; verify runtime health and "
                "existing job status before retrying (no automatic duplicate retry performed)."
            )
        elif category == "GIT_AUTH_FAILURE":
            hint = (
                "Upstream Git remote authentication failed (e.g. credential.useHttpPath mismatch); "
                "do not duplicate job or modify credentials; recover existing draft canonically."
            )
        elif category == "CONVERGENCE_FAILURE" or reason_code == "BLOCKED_CONVERGENCE":
            hint = (
                "Worker runtime requires convergence/recovery; inspect get_runtime_convergence "
                "or GET /api/internal/worker/runtime-convergence."
            )
        elif category == "CONFLICT_OR_CONTENTION" and not retryable:
            hint = (
                "Existing draft or publisher residual conflict detected; inspect existing job_id "
                "and recover canonically without creating a duplicate job."
            )
        elif reason_code == "RECOVERY_REQUIRED":
            hint = (
                "Worker runtime requires convergence/recovery before accepting mutations; "
                "inspect get_runtime_convergence or GET /api/internal/worker/runtime-convergence."
            )
        else:
            hint = (
                "Transient Worker writer/claim contention; retry manually after checking "
                "existing job status (no automatic duplicate retry performed)."
            )
        parts = [prefix, f"retryable={'true' if retryable else 'false'}"]
        if category:
            parts.append(f"category={category}")
        if pub_error_code and pub_error_code != reason_code:
            parts.append(f"cause={pub_error_code}")
        if pub_job_id:
            parts.append(f"job_id={pub_job_id}")
        if isinstance(recovery_required, bool):
            parts.append(f"recovery_required={'true' if recovery_required else 'false'}")
        if cap_val:
            parts.append(f"capability={cap_val}")
        parts.append(f"hint={hint}")
        raise ToolError(" | ".join(parts)) from exc

    if not isinstance(exc, WorkerMcpAuthorizationError):
        status_num = int(exc.status_code or 502)
        cap_val = _safe_capability_name(capability)
        reason_code = str(exc.code or "SEMANTIC_SUBMIT_FAILED").strip().upper()
        _log_mcp_tool_error(
            tool_name=tool_name,
            http_status=status_num,
            error_code=reason_code,
            rejected_field="upstream_backend",
            capability=cap_val,
            correlation_id=correlation_id,
            retryable=False,
        )
        parts = [f"UPSTREAM_ERROR_{status_num}:{reason_code}", "retryable=false"]
        if cap_val:
            parts.append(f"capability={cap_val}")
        parts.append(
            "hint=Verify GET /api/internal/worker/runtime-convergence and existing job status "
            "before retrying (no automatic duplicate retry performed)."
        )
        raise ToolError(" | ".join(parts)) from exc

    if exc.status_code == 401 or exc.code == "AUTHENTICATION_REQUIRED":
        _log_mcp_tool_error(
            tool_name=tool_name,
            http_status=401,
            error_code="AUTHENTICATION_REQUIRED",
            rejected_field="authorization",
            capability=capability,
            correlation_id=correlation_id,
            retryable=False,
        )
        _PENDING_HTTP_AUTH_CHALLENGE.set(
            {"status": 401, "kind": "invalid_token"}
        )
        raise PermissionError("MCP_AUTH_REQUIRED") from exc

    if exc.code == "INSUFFICIENT_SCOPE":
        req_scope = exc.required_scope or default_required_scope
        _log_mcp_tool_error(
            tool_name=tool_name,
            http_status=403,
            error_code="INSUFFICIENT_SCOPE",
            rejected_field="scope",
            capability=capability,
            correlation_id=correlation_id,
            retryable=False,
        )
        _PENDING_HTTP_AUTH_CHALLENGE.set(
            {
                "status": 403,
                "kind": "insufficient_scope",
                "required_scope": req_scope,
                "tool_name": tool_name,
            }
        )
        raise PermissionError(
            "MCP_SCOPE_FORBIDDEN:INSUFFICIENT_SCOPE"
        ) from exc

    _log_mcp_tool_error(
        tool_name=tool_name,
        http_status=int(exc.status_code or 403),
        error_code=str(exc.code or "AUTHORIZATION_FORBIDDEN"),
        rejected_field="rbac",
        capability=capability,
        correlation_id=correlation_id,
        retryable=False,
    )
    _PENDING_HTTP_AUTH_CHALLENGE.set(
        {
            "status": 403,
            "kind": "access_denied",
            "code": exc.code,
            "tool_name": tool_name,
        }
    )
    raise PermissionError(f"MCP_AUTHORIZATION_FORBIDDEN:{exc.code}") from exc


def submit_objective_tool(
    objective: str,
    bounded_context: str,
    mode: str,
    capability: str,
    request_key: str | None = None,
    constraints: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Submit one approved semantic objective to the EDARSAHUB Universal Worker.

    Raw edarsahub.worker-job.v2 fields (actions, checks, production_allowed,
    requester, target_repo, target_branch) are backend-owned and MUST NEVER be
    passed inside constraints (doing so returns
    VALIDATION_ERROR_422:SEMANTIC_CONSTRAINTS_UNSUPPORTED).

    Registered capabilities and exact allowed constraint keys:
    - READ_ONLY_CANARY (mode=READ_ONLY): constraints={}
    - REPOSITORY_CONTRACT_AUDIT_BOUNDED (mode=READ_ONLY, any valid bounded_context):
      constraints={"paths": [...], "search_terms": [...], "max_results": 1..100};
      paths must start with backend/modules/, backend/tests/, frontend/src/, tools/mirror_sync/, or backend/core/.
    - REPOSITORY_CONTRACT_AUDIT (mode=READ_ONLY, bounded_context="RH" only): constraints={}
    - SQL_CONNECTIONS_BOOTSTRAP_READONLY (mode=READ_ONLY, bounded_context="SQL_CONNECTIONS_8OF10"): constraints={}
    - SEC_RBAC_SQL_PERMISSION_MATRIX_READONLY (mode=READ_ONLY_SQL, bounded_context="SEC_RBAC"): constraints={}
      Fixed Gate 1B matrix covering ONLY CARGOS_*, RESPONSABILIDAD_*, NOTIFICACIONES_*, RBAC_ADMIN (does NOT verify SERVIDORES_EJECUTAR or other module permissions).
    - SQL_READONLY_PROFILE_AUDIT (mode=READ_ONLY_SQL, any authorized domain for profile):
      constraints={"profile_code": "..."} selecting an audited HRLectura READ_ONLY SQL profile from list_capabilities.
    - SQL_LAB_METADATA_PROFILE_AUDIT (mode=READ_ONLY_SQL, authorized domain for accredited non-production lab profile):
      constraints={"profile_code": "..."} selecting a sealed metadata-only HRLectura lab profile bound to canonical revocable DBA accreditation and runtime identity (fail-closed until accredited).
    - WORKER_RESULT_SEMANTIC_EXTRACT (mode=READ_ONLY): constraints={"source_job_id": "..."}
    - WORKER_RESULT_DETAIL_READ (mode=READ_ONLY): constraints={"source_job_id": "..."}
    - AUTONOMOUS_ENGINEERING_SELF_DIAGNOSE (mode=READ_ONLY): optional constraint include_handoff_triage.
    - PREPARED_CHANGE_LIFECYCLE (mode=READ_ONLY|MUTATION): use the exact action-specific constraints returned by list_capabilities; preparation is non-executable and submission requires canonical authorization.
    - QA_STRESS_ISOLATED_LOAD_EXECUTE (mode=READ_ONLY, authorized QA domain or WORKER_CONTROL_PLANE): use the registered action-specific isolated synthetic QA contract; no Production target.
    - SQL_MIGRATION_DEVELOPMENT (mode=MUTATION): requires separately approved migration_path, migration_sha256, preflight_audit_profile, post_audit_profile and authorization_ref; no inline SQL or Production writes.
    - WORKER_INCIDENT_PROVENANCE_READONLY (mode=READ_ONLY_SQL, bounded_context="WORKER_CONSOLE"): requires source_job_id, repair_job_id, capability_code and problem_signature.
    - WORKER_MAINTENANCE_HISTORY_READONLY (mode=READ_ONLY, bounded_context="WORKER_REPAIR_KNOWLEDGE_LOOP"):
      constraints={} or constraints={"source_job_id": "..."} for pseudonymized focused linkage
    - WORKER_PYTEST_CERTIFICATION_READONLY (mode=READ_ONLY, bounded_context="BOS_EXECUTIVE|CAVA_SOCIOS|CAVAS_CORPORATIVAS|IA_ASSISTANT|WORKER_REPAIR_KNOWLEDGE_LOOP"; see list_capabilities): constraints={}
    - WORKER_REPAIR_BOUNDED (mode=MUTATION, bounded_context="WORKER_RUNTIME_CONVERGENCE"):
      constraints={"incident_id": "...", "capability_code": "..."}
    - COA_FISCAL_STATUS_SEED_DEVELOPMENT (mode=MUTATION, bounded_context="COA"):
      constraints={"authorization_ref": "..."}
    - DEVELOPMENT_MUTATION_BOUNDED (mode=MUTATION, any valid domain bounded_context):
      constraints={"change_spec": [...], "verification_tests": [...], "authorization_ref": "...", "job_id_override": "..."}
      Allowed operations: replace_text, insert_before, insert_after, append_once, write_file (no delete_file, shell or SQL).
      Requires live source_sha256 for existing files and authorized admin/worker:submit RBAC.
    - CROSS_DOMAIN_HANDOFF_REGISTER (mode=READ_ONLY|MUTATION, any valid source bounded_context, requires request_key):
      Supports 5 mutually-exclusive sub-modes (see list_capabilities sub_modes):
      (1) REGISTER_NEW: constraints={"target_domain": "...", "requested_capability": "...", "requested_constraints": {...}, "source_job_id": "...", "incident_id": "...", "dependency_id": "...", "authorization_ref": "...", "acceptance_criteria": [...], "delegation_chain": [...], "priority_class": "...", "auto_dispatch": true|false, "resolution_job_id": "..."}
      (2) CONTINUE_PENDING_BY_ID (mode=READ_ONLY): constraints={"existing_handoff_id": "...", "target_domain": "...", "dependency_id": "...", "source_job_id": "...", plus >=1 of requested_capability|requested_constraints|auto_dispatch|resolution_job_id|authorization_ref} (do NOT pass acceptance_criteria/priority_class).
      (3) CLAIM_SEMANTIC_OWNER (mode=READ_ONLY, target_domain only, ESCALATED_HUMAN_REQUIRED + HANDOFF_SEMANTIC_CRITERIA_UNMET): EXACT 5 keys {"existing_handoff_id", "dependency_id", "target_domain", "resolution_job_id", "assign_semantic_owner": true}.
      (4) RECORD_SEMANTIC_ASSESSMENT_BY_ID (mode=READ_ONLY): {"existing_handoff_id", "semantic_assessment", "resolution_job_id", optional "target_domain"/"dependency_id"}.
      (5) REGISTER_SUCCESSOR_BY_ID (mode=READ_ONLY, after RETURNED_TO_SOURCE): {"existing_handoff_id", "successor_spec", optional "target_domain"/"dependency_id"}.
      Registers or advances a structured cross-domain need without granting permissions to target_domain; classifies, deduplicates, and returns certified evidence in get_go_context.
    - CROSS_DOMAIN_HANDOFF_SUPERSEDE (mode=MUTATION, any valid domain bounded_context):
      constraints={"handoff_id": "...", "superseded_by_job_id": "...", "expected_source_job_id": "...", "authorization_ref": "...", "reason": "...", "notification_only": true|false, "expected_notice_request_key": "...", "expected_notice_gate_id": "...", "certified_job_authorization_ref": "..."}
      Applies governed handoff supersession; does not certify repair or grant permissions.
    - GATE_AUTHORIZATION_LIFECYCLE (mode=READ_ONLY|MUTATION, any valid domain bounded_context):
      constraints={"action": "REQUEST_CONSENT|CONSENT_STATUS|PREFLIGHT|MATERIALIZE|INSPECT|REVOKE", "gate_id": "...", "authorization_id": "...", "authorized_operations": [...], "allowed_paths": [...], "source_sha256": {...}, "base_head_sha": "...", "ttl_hours": 1..168, "verification_tests": [...], "rollback_plan": ..., "consent_request_id": "...", "consent_ttl_minutes": 5..120, "consent_evidence": {...}, "handoff_id": "...", "revocation_reason": "..."}
      Canonical verifiable human consent bridge and Gate authorization lifecycle without agent self-authorization or Production access.
    """
    safe_corr = _safe_correlation_id(request_key)
    if constraints is not None and not isinstance(constraints, dict):
        _log_mcp_tool_error(
            tool_name="submit_objective",
            http_status=422,
            error_code="SEMANTIC_CONSTRAINTS_INVALID",
            rejected_field="constraints",
            capability=capability,
            correlation_id=safe_corr,
            retryable=False,
        )
        raise ToolError(
            "VALIDATION_ERROR_422:SEMANTIC_CONSTRAINTS_INVALID | field=constraints | "
            "hint=Pass constraints as a JSON object matching GET /api/internal/worker/capabilities."
        )
    payload: dict[str, Any] = {
        "objective": objective,
        "bounded_context": bounded_context,
        "mode": mode,
        "capability": capability,
        "constraints": constraints or {},
    }
    if request_key:
        payload["request_key"] = request_key

    token = _authorized_bearer_token(SUBMIT_OBJECTIVE_SCOPE)
    try:
        result = backend_submit_objective(
            backend_url=_backend_url(),
            token=token,
            payload=payload,
        )
    except (
        WorkerMcpAuthorizationError,
        WorkerMcpValidationError,
        WorkerMcpUpstreamUnavailableError,
        WorkerMcpBackendError,
    ) as exc:
        _raise_mapped_upstream_error(
            exc,
            default_required_scope=SUBMIT_OBJECTIVE_SCOPE,
            tool_name="submit_objective",
            capability=capability,
            correlation_id=safe_corr,
        )

    response: dict[str, Any] = {
        "status": result.get("status"),
        "job_id": result.get("job_id"),
        "capability": result.get("capability"),
        "bounded_context": result.get("bounded_context"),
        "production_touched": bool(
            result.get("production_touched", False)
        ),
    }
    if (
        result.get("handoff_id")
        or result.get("authorization_id")
        or result.get("gate_id")
        or result.get("consent_request_id")
        or result.get("recovery_kind")
        or result.get("prepared_id")
        or result.get("reservation_id")
        or result.get("prepared_only")
        or "active_reservations" in result
        or "existing_lifecycle" in result
        or "duplicate_prevented" in result
        or result.get("capability") in {
            "PREPARED_CHANGE_LIFECYCLE",
            "GATE_AUTHORIZATION_LIFECYCLE",
            "CROSS_DOMAIN_HANDOFF_REGISTER",
            "CROSS_DOMAIN_HANDOFF_SUPERSEDE",
        }
    ):
        for extra_key in (
            # Prepared change & preventive reservation lifecycle (AAP-07)
            "prepared_id",
            "reservation_id",
            "executable",
            "prepared_only",
            "production_allowed",
            "package_sha256",
            "target_paths",
            "paths",
            "authorized_operations",
            "source_sha256",
            "after_sha256",
            "base_head_sha",
            "change_spec",
            "verification_tests",
            "rollback_plan",
            "live_sha_intact",
            "live_drift_paths",
            "active_count",
            "active_reservations",
            "conflicts",
            "has_conflicts",
            "reservation",
            "reservation_release",
            "request_key",
            "resolved_by",
            # Cross-domain handoff lifecycle
            "handoff_id",
            "dependency_id",
            "source_domain",
            "target_domain",
            "classification",
            "lifecycle_state",
            "certification",
            "next_allowed_action",
            "handoff_updated",
            "executor_status",
            "exception_code",
            "resolution_stage",
            "successor_status",
            "resumed_job_id",
            "source_resumed",
            "reused_certified_resolution",
            "has_executor",
            "compatible_capabilities",
            "superseded_by_job_id",
            "dependency_satisfied",
            # Gate authorization & human consent lifecycle (P2A / AAP-08)
            "gate_id",
            "authorization_id",
            "active",
            "revoked",
            "expired",
            "expires_at_utc",
            "scope_digest",
            "allowed_paths",
            "authorization_class",
            "authorization_classes",
            "administrative_scope",
            "sql_migration_scope",
            "sql_migration_authorized",
            "mutation_authorized",
            "administrative_mutation_authorized",
            "objective",
            "ttl_hours",
            "consent_request_id",
            "approval_id",
            "approval_path",
            "approval_url",
            "human_portal_origin",
            "mcp_public_origin",
            "target_environment",
            "human_action_required",
            "auto_approved",
            "ready_to_materialize",
            "consent_channel",
            "invalidated",
            "invalidated_reason",
            "live_head_sha",
            "package_digest",
            "package_execution_enabled",
            "action",
            "next_gate_id",
            "published",
            "all_gates_certified",
            "verified_commit_order",
            "publish_result",
            # Runtime convergence recovery & idempotent EXISTS metadata
            "recovery_kind",
            "incident_id",
            "overall_converged",
            "preserved_branch",
            "before",
            "after",
            "reason",
            "duplicate_prevented",
            "existing_lifecycle",
        ):
            if extra_key in result:
                response[extra_key] = result.get(extra_key)
    return response


def get_job_status_tool(
    job_id: str,
) -> dict[str, Any]:
    """Read the canonical status of one Universal Worker job."""
    token = _authorized_bearer_token(GET_JOB_STATUS_SCOPE)
    try:
        result = backend_get_job_status(
            backend_url=_backend_url(),
            token=token,
            job_id=job_id,
        )
    except (
        WorkerMcpAuthorizationError,
        WorkerMcpValidationError,
        WorkerMcpUpstreamUnavailableError,
        WorkerMcpBackendError,
    ) as exc:
        _raise_mapped_upstream_error(
            exc,
            default_required_scope=GET_JOB_STATUS_SCOPE,
            tool_name="get_job_status",
            correlation_id=_safe_correlation_id(job_id),
        )
    return {
        "job_id": result.get("job_id"),
        "lifecycle": result.get("lifecycle"),
        "status": result.get("status"),
        "certification": result.get("certification"),
        "work_completion": result.get("work_completion"),
        "certification_basis": result.get("certification_basis"),
        "certified_source_sha": result.get("certified_source_sha"),
        "converged_head": result.get("converged_head"),
        "quality_gate": result.get("quality_gate"),
        "tests": result.get("tests"),
        "percent_complete": result.get("percent_complete"),
        "blockers": result.get("blockers"),
        "files_changed": result.get("files_changed"),
        "commit_sha": result.get("commit_sha"),
        "git_sync_status": result.get("git_sync_status"),
        "terminal_result_valid": result.get("terminal_result_valid"),
        "result_state": result.get("result_state"),
        "production_touched": result.get(
            "production_touched",
            False,
        ),
        "summary_es": result.get("summary_es"),
        "result_detail_evidence": result.get(
            "result_detail_evidence"
        ),
        "repository_contract_evidence": result.get(
            "repository_contract_evidence"
        ),
        "maintenance_history_evidence": result.get(
            "maintenance_history_evidence"
        ),
        "sql_readonly_evidence": result.get(
            "sql_readonly_evidence"
        ),
        "worker_result_semantic_evidence": result.get(
            "worker_result_semantic_evidence"
        ),
        "evidence_availability": result.get("evidence_availability"),
        "evidence_status": result.get("evidence_status"),
        "evidence_truncated": result.get("evidence_truncated"),
        "lifecycle_stage": result.get("lifecycle_stage"),
        "certification_stage": result.get("certification_stage"),
        "functional_certification_verified": result.get("functional_certification_verified"),
        "code_certified": result.get("code_certified"),
        "operational_validated": result.get("operational_validated"),
        "operational_validation_status": result.get("operational_validation_status"),
        "operational_validation": result.get("operational_validation"),
        "evidence_breakdown": result.get("evidence_breakdown"),
        "reconciliation_status": result.get("reconciliation_status"),
        "completed_at_utc": result.get("completed_at_utc"),
        "qa_stress_evidence": result.get("qa_stress_evidence"),
        "autonomous_engineering_evidence": result.get("autonomous_engineering_evidence"),
    }


_MCP_GO_CONTEXT_MAX_BYTES = 220_000


def _enforce_mcp_context_transport_budget(
    payload: Any,
    *,
    max_bytes: int = _MCP_GO_CONTEXT_MAX_BYTES,
) -> Any:
    """Defense-in-depth MCP StreamableHTTP payload guard preventing Transport closed on oversized contexts."""
    if not isinstance(payload, dict):
        return payload
    encoded = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
    if len(encoded) <= max_bytes:
        return payload

    trimmed = dict(payload)
    cdh = trimmed.get("cross_domain_handoffs")
    if isinstance(cdh, dict):
        cdh_copy = dict(cdh)
        counts = dict(cdh_copy.get("counts") or {})
        for list_key in ("incoming_handoffs", "outgoing_handoffs", "unsatisfied_dependencies", "satisfied_resolutions"):
            items = cdh_copy.get(list_key)
            if not isinstance(items, list) or not items:
                continue
            while items and len(json.dumps(trimmed, ensure_ascii=False, default=str).encode("utf-8")) > max_bytes:
                items = items[:-1]
                cdh_copy[list_key] = items
                trimmed["cross_domain_handoffs"] = cdh_copy
        counts["payload_bounded"] = True
        counts["incoming_returned_in_payload"] = len(cdh_copy.get("incoming_handoffs") or [])
        counts["outgoing_returned_in_payload"] = len(cdh_copy.get("outgoing_handoffs") or [])
        cdh_copy["counts"] = counts
        trimmed["cross_domain_handoffs"] = cdh_copy

    for aux_key in ("actionable_blockers", "prepared_changes"):
        aux = trimmed.get(aux_key)
        if isinstance(aux, list) and aux:
            while aux and len(json.dumps(trimmed, ensure_ascii=False, default=str).encode("utf-8")) > max_bytes:
                aux = aux[:-1]
                trimmed[aux_key] = aux

    trimmed["mcp_transport_budget_applied"] = True
    trimmed["mcp_transport_budget_bytes"] = max_bytes
    return trimmed


def get_go_context_tool(
    domain: str,
    project: str = "EDARSAHUB",
    chain_id: str | None = None,
    objective_hint: str | None = None,
) -> dict[str, Any]:
    """Read canonical GO context for cross-chat continuity (READ_ONLY, worker:status)."""
    token = _authorized_bearer_token(GET_JOB_STATUS_SCOPE)
    try:
        return _enforce_mcp_context_transport_budget(
            backend_get_go_context(
                backend_url=_backend_url(),
                token=token,
                domain=domain,
                project=project,
                chain_id=chain_id,
                objective_hint=objective_hint,
            )
        )
    except (
        WorkerMcpAuthorizationError,
        WorkerMcpValidationError,
        WorkerMcpUpstreamUnavailableError,
        WorkerMcpBackendError,
    ) as exc:
        _raise_mapped_upstream_error(
            exc,
            default_required_scope=GET_JOB_STATUS_SCOPE,
            tool_name="get_go_context",
            correlation_id=_safe_correlation_id(domain),
        )
    raise RuntimeError("UNREACHABLE")


def list_capabilities_tool() -> dict[str, Any]:
    """Read the dynamic canonical semantic capability catalog (READ_ONLY, worker:status)."""
    token = _authorized_bearer_token(GET_JOB_STATUS_SCOPE)
    try:
        return backend_list_capabilities(
            backend_url=_backend_url(),
            token=token,
        )
    except (
        WorkerMcpAuthorizationError,
        WorkerMcpValidationError,
        WorkerMcpUpstreamUnavailableError,
        WorkerMcpBackendError,
    ) as exc:
        _raise_mapped_upstream_error(
            exc,
            default_required_scope=GET_JOB_STATUS_SCOPE,
            tool_name="list_capabilities",
        )
    raise RuntimeError("UNREACHABLE")


def preflight_objective_tool(
    objective: str,
    bounded_context: str,
    mode: str,
    capability: str,
    request_key: str | None = None,
    constraints: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate an objective against contract, RBAC, ownership, SHA-256, and duplicates without publishing (READ_ONLY, worker:status)."""
    safe_corr = _safe_correlation_id(request_key)
    if constraints is not None and not isinstance(constraints, dict):
        _log_mcp_tool_error(
            tool_name="preflight_objective",
            http_status=422,
            error_code="SEMANTIC_CONSTRAINTS_INVALID",
            rejected_field="constraints",
            capability=capability,
            correlation_id=safe_corr,
            retryable=False,
        )
        raise ToolError(
            "VALIDATION_ERROR_422:SEMANTIC_CONSTRAINTS_INVALID | field=constraints | "
            "hint=Pass constraints as a JSON object matching list_capabilities."
        )
    payload: dict[str, Any] = {
        "objective": objective,
        "bounded_context": bounded_context,
        "mode": mode,
        "capability": capability,
        "constraints": constraints or {},
    }
    if request_key:
        payload["request_key"] = request_key

    token = _authorized_bearer_token(GET_JOB_STATUS_SCOPE)
    try:
        return backend_preflight_objective(
            backend_url=_backend_url(),
            token=token,
            payload=payload,
        )
    except (
        WorkerMcpAuthorizationError,
        WorkerMcpValidationError,
        WorkerMcpUpstreamUnavailableError,
        WorkerMcpBackendError,
    ) as exc:
        _raise_mapped_upstream_error(
            exc,
            default_required_scope=GET_JOB_STATUS_SCOPE,
            tool_name="preflight_objective",
            capability=capability,
            correlation_id=safe_corr,
        )
    raise RuntimeError("UNREACHABLE")


def get_runtime_convergence_tool() -> dict[str, Any]:
    """Read canonical Git/Worker/MCP runtime convergence report (READ_ONLY, worker:status)."""
    token = _authorized_bearer_token(GET_JOB_STATUS_SCOPE)
    try:
        return backend_get_runtime_convergence(
            backend_url=_backend_url(),
            token=token,
        )
    except (
        WorkerMcpAuthorizationError,
        WorkerMcpValidationError,
        WorkerMcpUpstreamUnavailableError,
        WorkerMcpBackendError,
    ) as exc:
        _raise_mapped_upstream_error(
            exc,
            default_required_scope=GET_JOB_STATUS_SCOPE,
            tool_name="get_runtime_convergence",
        )
    raise RuntimeError("UNREACHABLE")


def build_mcp_server(
    config: WorkerMcpConfig,
    *,
    token_verifier: TokenVerifier | None = None,
    **settings: Any,
) -> MCPServer:
    global _BACKEND_URL
    _BACKEND_URL = config.backend_url.rstrip("/")

    verifier = token_verifier or EdarsahubTokenVerifier(
        backend_url=config.backend_url,
        resource_url=config.resource_url,
    )

    mcp = MCPServer(
        "EDARSAHUB Universal Worker",
        instructions=(
            "Use get_go_context, list_capabilities, get_runtime_convergence, and "
            "preflight_objective (READ_ONLY, worker:status) before invoking "
            "submit_objective (worker:submit). Use get_job_status to read canonical status. "
            "No low-level worker actions are exposed."
        ),
        token_verifier=verifier,
        auth=AuthSettings(
            issuer_url=AnyHttpUrl(config.issuer_url),
            resource_server_url=AnyHttpUrl(
                config.resource_url
            ),
            required_scopes=[],
            validate_token_resource=False,
        ),
        **settings,
    )

    mcp.tool(
        name="submit_objective",
        title="Submit EDARSAHUB objective",
        annotations=ToolAnnotations(
            readOnlyHint=False,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )(submit_objective_tool)

    mcp.tool(
        name="get_job_status",
        title="Get EDARSAHUB Worker job status",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )(get_job_status_tool)

    mcp.tool(
        name="get_go_context",
        title="Get EDARSAHUB GO context",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )(get_go_context_tool)

    mcp.tool(
        name="list_capabilities",
        title="List EDARSAHUB semantic capabilities",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )(list_capabilities_tool)

    mcp.tool(
        name="preflight_objective",
        title="Preflight EDARSAHUB semantic objective",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )(preflight_objective_tool)

    mcp.tool(
        name="get_runtime_convergence",
        title="Get EDARSAHUB Worker runtime convergence",
        annotations=ToolAnnotations(
            readOnlyHint=True,
            destructiveHint=False,
            idempotentHint=True,
            openWorldHint=False,
        ),
    )(get_runtime_convergence_tool)

    orig_streamable_http_app = mcp.streamable_http_app

    def _wrapped_streamable_http_app(*app_args: Any, **app_kwargs: Any) -> Any:
        starlette_app = orig_streamable_http_app(*app_args, **app_kwargs)
        return _attach_oauth_stepup_boundary(starlette_app)

    mcp.streamable_http_app = _wrapped_streamable_http_app  # type: ignore[method-assign]
    return mcp


def build_transport_security(
    config: WorkerMcpConfig,
) -> TransportSecuritySettings:
    return TransportSecuritySettings(
        allowed_hosts=list(config.allowed_hosts),
        allowed_origins=list(config.allowed_origins),
    )
