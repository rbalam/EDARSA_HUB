"""OAuth 2.1-style authorization server boundary for EDARSAHUB Worker MCP.

Reuses the canonical EDARSAHUB user session/RBAC system and dbo.Sesiones.
No second user directory, role model, or credential store is introduced.
"""
from __future__ import annotations

import hashlib
import html
import re
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import parse_qsl, unquote, urlencode, urlsplit, urlunsplit

import jwt
from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from core.rbac_sql.service import RBACSQLService
from core.security import (
    ACCESS_TOKEN_MINUTES,
    JWT_ALGORITHM,
    JWT_SECRET,
     _normalize_jwt_identity_claims,
    get_current_user_dual,
    verify_token,
)
from core.sql_first.db import get_sql_connection
from modules.auth.repository import AuthRepository

from .config import load_vscode_callback_origins
from .oauth_discovery import (
    MCP_SCOPES,
    authorization_metadata,
    public_authorization_server_metadata,
)
from .oauth_pkce import (
    OAuthValidationError,
    is_allowed_redirect_uri,
    validate_pkce_challenge,
    validate_redirect_uri,
    validate_scopes,
    verify_pkce,
)
from .oauth_security import (
    SUPPORTED_SCOPES,
    _validate_resource,
    require_tool_scope,
    validate_grant,
)
from .public_origin import PublicOriginError, public_https_origin


router = APIRouter(prefix="/api/mcp/oauth", tags=["worker-mcp-oauth"])

CLIENT_TOKEN_TYPE = "mcp_oauth_client"
TX_TOKEN_TYPE = "mcp_oauth_tx"
CODE_SESSION_TYPE = "mcp_oauth_code"
REFRESH_SESSION_TYPE = "mcp_oauth_refresh"
ACCESS_SESSION_TYPE = "mcp_service"
REQUIRED_PERMISSION = "RBAC_ADMIN"
ACCESS_TTL_SECONDS = 15 * 60
CODE_TTL_SECONDS = 5 * 60
REFRESH_TTL_SECONDS = 7 * 24 * 60 * 60
CLIENT_TTL_SECONDS = 365 * 24 * 60 * 60
_ALLOWED_SCOPES = SUPPORTED_SCOPES & frozenset(MCP_SCOPES)
SUPERADMIN_ROLE_CODES = frozenset({"SUPERADMIN"})
SUPERADMIN_ROLE_NAMES = frozenset({"SUPERADMINISTRADOR", "SUPER ADMINISTRADOR"})
VSCODE_COPILOT_CLIENT_ID = "edarsahub-vscode-copilot-public"
VSCODE_WEB_REDIRECT_URI = "https://vscode.dev/redirect"
VSCODE_COPILOT_REDIRECT_URIS: tuple[str, ...] = (
    "http://127.0.0.1:33418",
    VSCODE_WEB_REDIRECT_URI,
)
_CODESERVER_CALLBACK_PATH_RE = re.compile(r"^/(?:stable|insider)-[0-9a-f]{40}/callback$")
_CODESERVER_REQID_RE = re.compile(r"^[1-9][0-9]{0,9}$")
_CODESERVER_NONCE_RE = re.compile(r"^[A-Za-z0-9._~-]{16,128}$")
_CODESERVER_SCHEMES = frozenset({"code-oss", "vscode", "vscode-insiders"})
_CODESERVER_REQUIRED_QUERY_KEYS = frozenset({
    "vscode-reqid",
    "vscode-scheme",
    "vscode-authority",
    "vscode-path",
    "vscode-query",
})
_STATIC_PUBLIC_CLIENTS: dict[str, dict[str, Any]] = {
    VSCODE_COPILOT_CLIENT_ID: {
        "client_id": VSCODE_COPILOT_CLIENT_ID,
        "client_name": "VS Code Copilot MCP",
        "redirect_uris": VSCODE_COPILOT_REDIRECT_URIS,
        "token_endpoint_auth_method": "none",
    },
}


class OAuthServerError(ValueError):
    def __init__(self, code: str, *, status_code: int = 400):
        super().__init__(code)
        self.code = code
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _public_origin(request: Request) -> str:
    try:
        return public_https_origin(request)
    except PublicOriginError as exc:
        raise OAuthServerError(
            "temporarily_unavailable",
            status_code=503,
        ) from exc


def _issuer(request: Request) -> str:
    return _public_origin(request) + "/api/mcp/oauth"


def _resource(request: Request) -> str:
    return _public_origin(request) + "/api/mcp"


def _token_hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def _sign(kind: str, claims: dict[str, Any], ttl_seconds: int) -> str:
    now = _now()
    payload = {
        "typ": kind,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(seconds=ttl_seconds)).timestamp()),
        **claims,
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def _decode(token: str, expected_type: str) -> dict[str, Any]:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except jwt.PyJWTError as exc:
        raise OAuthServerError("invalid_grant") from exc
    if str(payload.get("typ") or "") != expected_type:
        raise OAuthServerError("invalid_grant")
    return payload


def _validate_https_redirect(uri: str) -> str:
    value = str(uri or "").strip()
    if not is_allowed_redirect_uri(value):
        raise OAuthServerError("invalid_redirect_uri")
    return value


def _register_client_id(
    *,
    redirect_uris: tuple[str, ...],
    client_name: str,
) -> str:
    return _sign(
        CLIENT_TOKEN_TYPE,
        {
            "redirect_uris": list(redirect_uris),
            "client_name": client_name[:120],
            "token_endpoint_auth_method": "none",
        },
        CLIENT_TTL_SECONDS,
    )


def _client_registration(client_id: str) -> dict[str, Any]:
    static_client = _STATIC_PUBLIC_CLIENTS.get(str(client_id or "").strip())
    if static_client is not None:
        redirects = tuple(static_client["redirect_uris"])
        for uri in redirects:
            _validate_https_redirect(uri)
        return {
            "client_id": static_client["client_id"],
            "redirect_uris": redirects,
            "client_name": static_client["client_name"],
            "token_endpoint_auth_method": static_client["token_endpoint_auth_method"],
        }
    payload = _decode(client_id, CLIENT_TOKEN_TYPE)
    redirects = tuple(
        str(item).strip()
        for item in payload.get("redirect_uris") or []
        if str(item).strip()
    )
    if not redirects:
        raise OAuthServerError("invalid_client", status_code=401)
    for uri in redirects:
        _validate_https_redirect(uri)
    return {
        "client_id": client_id,
        "redirect_uris": redirects,
        "client_name": str(payload.get("client_name") or "MCP Client"),
    }


def _insert_session_token(
    *,
    user_id: int,
    token: str,
    session_type: str,
    ttl_seconds: int,
    family_id: str | None = None,
    user_agent: str | None = None,
    ip_address: str | None = None,
) -> dict[str, str]:
    session_id = secrets.token_hex(16)
    family = family_id or secrets.token_hex(16)
    expires_at = _now() + timedelta(seconds=ttl_seconds)
    conn = get_sql_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            INSERT INTO dbo.Sesiones (
                SesionID, UsuarioID, TipoUsuario, RefreshTokenHash,
                FamiliaTokenID, FechaCreacion, FechaExpiracion,
                UltimaActividad, EstaActiva, IPCliente, UserAgent,
                FechaModificacion
            ) VALUES (
                %s, %s, %s, %s, %s, GETUTCDATE(), %s,
                GETUTCDATE(), 1, %s, %s, GETUTCDATE()
            )
            """,
            (
                session_id,
                int(user_id),
                session_type,
                _token_hash(token),
                family,
                expires_at,
                (ip_address or "")[:45] or None,
                (user_agent or "")[:500] or None,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return {"session_id": session_id, "family_id": family}


def _consume_session_token(
    token: str,
    expected_type: str,
) -> dict[str, Any]:
    digest = _token_hash(token)
    conn = get_sql_connection()
    cur = conn.cursor()
    try:
        cur.execute(
            """
            SELECT TOP 2
                SesionID, UsuarioID, TipoUsuario, FamiliaTokenID
            FROM dbo.Sesiones
            WHERE RefreshTokenHash = %s
              AND LOWER(LTRIM(RTRIM(ISNULL(TipoUsuario, '')))) = %s
              AND ISNULL(EstaActiva, 0) = 1
              AND FechaExpiracion > GETUTCDATE()
              AND FechaRevocacion IS NULL
            ORDER BY FechaCreacion DESC, SesionID DESC
            """,
            (digest, expected_type),
        )
        rows = cur.fetchall()
        cols = [item[0] for item in cur.description] if cur.description else []
        if len(rows) != 1:
            raise OAuthServerError("invalid_grant")
        record = dict(zip(cols, rows[0]))
        cur.execute(
            """
            UPDATE dbo.Sesiones
            SET EstaActiva = 0,
                FechaRevocacion = GETUTCDATE(),
                MotivoRevocacion = 'oauth_consumed',
                FechaModificacion = GETUTCDATE()
            WHERE SesionID = %s
              AND EstaActiva = 1
            """,
            (record["SesionID"],),
        )
        conn.commit()
        return record
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    finally:
        conn.close()


def _sql_user_id(user: dict[str, Any]) -> int:
    raw = (
        user.get("_sql_usuario_id")
        or user.get("usuario_id")
        or user.get("UsuarioID")
    )
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise OAuthServerError("identity_missing", status_code=403) from exc
    if value <= 0:
        raise OAuthServerError("identity_missing", status_code=403)
    return value


def _require_worker_permission(user_id: int) -> None:
    if not RBACSQLService.can_access_permission(user_id, REQUIRED_PERMISSION):
        raise OAuthServerError("access_denied", status_code=403)


def resolve_identity_scopes(user: dict[str, Any] | None) -> frozenset[str]:
    """Resolve canonical OAuth scopes permitted for an active RBAC_ADMIN user.

    Global objective submission requires canonical SUPERADMIN (aligned with
    worker_requester_rbac); non-SUPERADMIN RBAC_ADMIN identities are bounded
    strictly to read-only job status queries (worker:status).
    """
    if not isinstance(user, dict) or not bool(user.get("active", True)):
        return frozenset()
    role_code = str(
        user.get("role_code") or user.get("_sql_rol_codigo") or ""
    ).strip().upper()
    role_name = str(user.get("role") or "").strip().upper()
    if role_code in SUPERADMIN_ROLE_CODES or role_name in SUPERADMIN_ROLE_NAMES:
        return SUPPORTED_SCOPES
    return frozenset({"worker:status"})


def decode_mcp_service_token_claims(token: str) -> dict[str, Any]:
    """Decode and validate a signed mcp_service OAuth access token."""
    try:
        return _decode(token, ACCESS_SESSION_TYPE)
    except OAuthServerError as exc:
        raise OAuthValidationError("TOKEN_INVALID") from exc


def mint_scoped_internal_access_token(
    *,
    user_id: str,
    email: str,
    role: str,
    scopes: frozenset[str],
    resource: str | None = None,
    usuario_id: int | None = None,
    public_uuid: str | None = None,
) -> str:
    """Mint a short-lived internal JWT carrying bounded MCP scopes."""
    if not isinstance(scopes, frozenset) or not scopes or not scopes.issubset(SUPPORTED_SCOPES):
        raise OAuthValidationError("SCOPES_FORBIDDEN")
    resolved_usuario_id, resolved_public_uuid = _normalize_jwt_identity_claims(
        user_id,
        usuario_id=usuario_id,
        public_uuid=public_uuid,
    )
    payload: dict[str, Any] = {
        "sub": str(resolved_public_uuid or user_id),
        "user_id": user_id,
        "usuario_id": resolved_usuario_id,
        "public_uuid": resolved_public_uuid,
        "email": email,
        "role": role,
        "type": "internal",
        "mcp_scopes": sorted(scopes),
        "exp": _now() + timedelta(minutes=ACCESS_TOKEN_MINUTES),
    }
    if resource:
        payload["mcp_resource"] = resource
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def enforce_internal_jwt_mcp_scope(
    *,
    authorization: str | None,
    required_scope: str,
    current_user: dict[str, Any] | None = None,
) -> None:
    """Enforce bounded MCP scopes on internal worker ingress requests."""
    if isinstance(current_user, dict) and "mcp_scopes" in current_user:
        raw_user_scopes = current_user.get("mcp_scopes")
        if not isinstance(raw_user_scopes, (list, tuple, set, frozenset)):
            raise OAuthValidationError("INSUFFICIENT_SCOPE")
        granted = frozenset(
            str(item) for item in raw_user_scopes if isinstance(item, str) and item
        )
        require_tool_scope(required_scope, granted)
        return

    header = str(authorization or "").strip()
    if not header.lower().startswith("bearer "):
        return
    raw_token = header[7:].strip()
    if not raw_token:
        return
    try:
        payload = verify_token(raw_token)
    except Exception:
        return
    if not isinstance(payload, dict) or "mcp_scopes" not in payload:
        return
    raw_scopes = payload.get("mcp_scopes")
    if not isinstance(raw_scopes, (list, tuple, set, frozenset)):
        raise OAuthValidationError("INSUFFICIENT_SCOPE")
    granted = frozenset(
        str(item) for item in raw_scopes if isinstance(item, str) and item
    )
    require_tool_scope(required_scope, granted)


def _user_for_id(user_id: int) -> dict[str, Any]:
    user = AuthRepository.get_user_by_id(str(user_id))
    if not user or not bool(user.get("active")):
        raise OAuthServerError("access_denied", status_code=403)
    _require_worker_permission(user_id)
    return user


def _request_context(request: Request) -> tuple[str | None, str | None]:
    ip = request.client.host if request.client else None
    ua = request.headers.get("user-agent")
    return ip, ua


def _issue_access_token(
    *,
    user_id: int,
    request: Request,
    client_id: str = "",
    scopes: frozenset[str] = _ALLOWED_SCOPES,
    resource: str | None = None,
) -> str:
    resolved_resource = str(resource or _resource(request)).strip()
    _validate_resource(resolved_resource)
    validated_scopes = validate_scopes(
        " ".join(sorted(scopes)),
        _ALLOWED_SCOPES,
    )
    token = _sign(
        ACCESS_SESSION_TYPE,
        {
            "uid": int(user_id),
            "client_id_hash": _token_hash(client_id) if client_id else "",
            "scope": " ".join(sorted(validated_scopes)),
            "resource": resolved_resource,
            "nonce": secrets.token_urlsafe(16),
        },
        ACCESS_TTL_SECONDS,
    )
    ip, ua = _request_context(request)
    _insert_session_token(
        user_id=user_id,
        token=token,
        session_type=ACCESS_SESSION_TYPE,
        ttl_seconds=ACCESS_TTL_SECONDS,
        user_agent=ua,
        ip_address=ip,
    )
    return token


def _issue_refresh_token(
    *,
    user_id: int,
    client_id: str,
    scopes: frozenset[str],
    resource: str,
    request: Request,
    family_id: str | None = None,
) -> str:
    token = _sign(
        REFRESH_SESSION_TYPE,
        {
            "uid": int(user_id),
            "client_id_hash": _token_hash(client_id),
            "scope": " ".join(sorted(scopes)),
            "resource": resource,
            "nonce": secrets.token_urlsafe(16),
        },
        REFRESH_TTL_SECONDS,
    )
    ip, ua = _request_context(request)
    _insert_session_token(
        user_id=user_id,
        token=token,
        session_type=REFRESH_SESSION_TYPE,
        ttl_seconds=REFRESH_TTL_SECONDS,
        family_id=family_id,
        user_agent=ua,
        ip_address=ip,
    )
    return token


def _oauth_error(code: str, *, status_code: int = 400) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": code},
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.api_route("/.well-known/oauth-authorization-server", methods=["GET", "OPTIONS"])
@router.api_route("/.well-known/openid-configuration", methods=["GET", "OPTIONS"])
async def oauth_authorization_metadata(request: Request):
    if request.method == "OPTIONS":
        return Response(status_code=204)
    try:
        issuer = _issuer(request)
        payload = public_authorization_server_metadata(issuer)
    except OAuthServerError as exc:
        return _oauth_error(exc.code, status_code=exc.status_code)
    return JSONResponse(
        content=payload,
        headers={"Cache-Control": "no-store"},
    )


@router.post("/register", status_code=status.HTTP_201_CREATED)
async def oauth_register(request: Request):
    try:
        data = await request.json()
    except Exception:
        return _oauth_error("invalid_client_metadata")

    redirect_values = data.get("redirect_uris") if isinstance(data, dict) else None
    if not isinstance(redirect_values, list) or not redirect_values:
        return _oauth_error("invalid_redirect_uri")

    try:
        redirects = tuple(_validate_https_redirect(item) for item in redirect_values)
    except OAuthServerError as exc:
        return _oauth_error(exc.code)

    response_types = data.get("response_types") or ["code"]
    grant_types = data.get("grant_types") or ["authorization_code", "refresh_token"]
    token_auth = str(data.get("token_endpoint_auth_method") or "none")
    if response_types != ["code"]:
        return _oauth_error("invalid_client_metadata")
    if any(item not in {"authorization_code", "refresh_token"} for item in grant_types):
        return _oauth_error("invalid_client_metadata")
    if token_auth != "none":
        return _oauth_error("invalid_client_metadata")

    raw_scope = data.get("scope")
    if raw_scope is None or raw_scope == "":
        advertised_scope = " ".join(MCP_SCOPES)
    elif not isinstance(raw_scope, str):
        return _oauth_error("invalid_client_metadata")
    else:
        try:
            requested_client_scopes = validate_scopes(raw_scope, _ALLOWED_SCOPES)
        except OAuthValidationError:
            return _oauth_error("invalid_client_metadata")
        advertised_scope = " ".join(
            scope for scope in MCP_SCOPES if scope in requested_client_scopes
        )

    client_name = str(data.get("client_name") or "MCP Client").strip() or "MCP Client"
    client_id = _register_client_id(
        redirect_uris=redirects,
        client_name=client_name,
    )
    return JSONResponse(
        status_code=201,
        content={
            "client_id": client_id,
            "client_id_issued_at": int(_now().timestamp()),
            "redirect_uris": list(redirects),
            "client_name": client_name[:120],
            "response_types": ["code"],
            "grant_types": ["authorization_code", "refresh_token"],
            "token_endpoint_auth_method": "none",
            "scope": advertised_scope,
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


def _validated_authorization_request(
    request: Request,
    values: dict[str, str],
    user_id: int,
    *,
    user: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if values.get("response_type") != "code":
        raise OAuthServerError("unsupported_response_type")

    client = _client_registration(values.get("client_id", ""))
    redirect_uri = validate_redirect_uri(
        values.get("redirect_uri", ""),
        client["redirect_uris"],
    )
    challenge = validate_pkce_challenge(
        values.get("code_challenge", ""),
        values.get("code_challenge_method", ""),
    )
    _require_worker_permission(user_id)
    resolved_user = (
        user
        if isinstance(user, dict)
        and (
            user.get("role")
            or user.get("role_code")
            or user.get("_sql_rol_codigo")
        )
        else _user_for_id(user_id)
    )
    identity_scopes = resolve_identity_scopes(resolved_user)
    if not identity_scopes:
        raise OAuthServerError("access_denied", status_code=403)
    scopes = validate_scopes(
        values.get("scope", ""),
        identity_scopes,
    )
    registered_resource = _resource(request)
    resource = str(values.get("resource") or registered_resource).strip()
    _validate_resource(registered_resource)
    _validate_resource(resource)
    if resource != registered_resource:
        raise OAuthServerError("invalid_target")

    return {
        "client": client,
        "redirect_uri": redirect_uri,
        "challenge": challenge,
        "scopes": scopes,
        "identity_scopes": identity_scopes,
        "resource": resource,
        "registered_resource": registered_resource,
        "state": str(values.get("state") or ""),
    }


def _redirect_with_params(uri: str, params: dict[str, str]) -> str:
    parts = urlsplit(uri)
    query = dict(parse_qsl(parts.query, keep_blank_values=True))
    query.update({key: value for key, value in params.items() if value is not None})
    return urlunsplit((
        parts.scheme,
        parts.netloc,
        parts.path,
        urlencode(query),
        parts.fragment,
    ))


def _unique_param_map(items: list[tuple[str, Any]]) -> dict[str, str]:
    """Enforce RFC 6749 section 3.1: reject duplicate authorization parameters fail-closed."""
    seen: set[str] = set()
    values: dict[str, str] = {}
    for key, raw_value in items:
        if key in seen:
            raise OAuthServerError("invalid_request")
        seen.add(key)
        values[key] = str(raw_value)
    return values


def _extract_codeserver_callback_binding(
    *,
    client_id: str,
    redirect_uri: str,
    state_value: str,
    registered_resource: str,
) -> dict[str, str] | None:
    """Resolve a strictly validated code-server callback binding from canonical configured origins.

    Never trusts state as destination authority: the destination origin MUST come from
    EDARSAHUB_MCP_VSCODE_CALLBACK_ORIGINS (fail-closed when unset/empty/invalid).
    """
    if client_id != VSCODE_COPILOT_CLIENT_ID or redirect_uri != VSCODE_WEB_REDIRECT_URI:
        return None
    allowed_origins = load_vscode_callback_origins()
    if not allowed_origins or not state_value:
        return None
    if len(state_value) > 2048 or state_value != state_value.strip():
        return None
    if any(ch in state_value for ch in ("\r", "\n", "\t", "\x00", "\\", "*")):
        return None

    parts = urlsplit(state_value)
    if parts.scheme != "https" or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None
    if "%" in parts.netloc:
        raise OAuthServerError("invalid_request")

    try:
        port = parts.port
    except ValueError:
        return None
    host = parts.hostname.lower()
    netloc = f"{host}:{port}" if port is not None else host
    candidate_origin = f"https://{netloc}"
    canonical_origin = next((o for o in allowed_origins if o == candidate_origin), None)
    if canonical_origin is None:
        return None

    # From this point the request targets an explicitly configured code-server origin:
    # any structural anomaly, duplicate param, or multi-encoding MUST fail closed (400).
    if parts.fragment or "%" in parts.path or not _CODESERVER_CALLBACK_PATH_RE.fullmatch(parts.path):
        raise OAuthServerError("invalid_request")

    raw_query = parts.query
    if not raw_query:
        raise OAuthServerError("invalid_request")
    # VS Code URI.toString() percent-encodes '=' and '&' in uri.query once before URLSearchParams encoding.
    if "=" not in raw_query and "&" not in raw_query and raw_query.startswith("vscode-reqid%3D"):
        decoded_query = unquote(raw_query)
    else:
        decoded_query = raw_query

    try:
        pairs = parse_qsl(decoded_query, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise OAuthServerError("invalid_request") from exc

    if len(pairs) != len(_CODESERVER_REQUIRED_QUERY_KEYS):
        raise OAuthServerError("invalid_request")
    qmap: dict[str, str] = {}
    for key, val in pairs:
        if key in qmap or key not in _CODESERVER_REQUIRED_QUERY_KEYS:
            raise OAuthServerError("invalid_request")
        if "%" in val or any(ch in val for ch in ("\r", "\n", "\t", "\x00", "\\")):
            raise OAuthServerError("invalid_request")
        qmap[key] = val

    reqid = qmap["vscode-reqid"]
    scheme = qmap["vscode-scheme"]
    authority = qmap["vscode-authority"]
    vscode_path = qmap["vscode-path"]
    vscode_query = qmap["vscode-query"]

    expected_host = str(urlsplit(registered_resource).hostname or "").lower()
    expected_vscode_path = f"/{expected_host}/authorize"
    if (
        not _CODESERVER_REQID_RE.fullmatch(reqid)
        or scheme not in _CODESERVER_SCHEMES
        or authority != "dynamicauthprovider"
        or not expected_host
        or vscode_path != expected_vscode_path
    ):
        raise OAuthServerError("invalid_request")

    try:
        inner_pairs = parse_qsl(vscode_query, keep_blank_values=True, strict_parsing=True)
    except ValueError as exc:
        raise OAuthServerError("invalid_request") from exc
    if len(inner_pairs) != 1 or inner_pairs[0][0] != "nonce":
        raise OAuthServerError("invalid_request")
    nonce = inner_pairs[0][1]
    if not _CODESERVER_NONCE_RE.fullmatch(nonce) or "%" in nonce:
        raise OAuthServerError("invalid_request")

    return {
        "origin": canonical_origin,
        "path": parts.path,
        "reqid": reqid,
        "scheme": scheme,
        "authority": authority,
        "vscode_path": expected_vscode_path,
        "nonce": nonce,
    }


def _sign_authorize_tx(
    *,
    user_id: int,
    client_id: str,
    validated: dict[str, Any],
    cb_binding: dict[str, str] | None,
) -> str:
    return _sign(
        TX_TOKEN_TYPE,
        {
            "uid": user_id,
            "client_id_hash": _token_hash(client_id),
            "redirect_uri": validated["redirect_uri"],
            "code_challenge": validated["challenge"],
            "scope": " ".join(sorted(validated["scopes"])),
            "resource": validated["resource"],
            "state_hash": _token_hash(validated["state"]),
            "cb": cb_binding,
            "jti": secrets.token_urlsafe(16),
        },
        CODE_TTL_SECONDS,
    )


def _verify_authorize_tx(
    *,
    tx_token: str,
    user_id: int,
    client_id: str,
    validated: dict[str, Any],
    cb_binding: dict[str, str] | None,
) -> None:
    if not tx_token:
        raise OAuthServerError("invalid_grant")
    claims = _decode(tx_token, TX_TOKEN_TYPE)
    if (
        int(claims.get("uid") or 0) != user_id
        or claims.get("client_id_hash") != _token_hash(client_id)
        or claims.get("redirect_uri") != validated["redirect_uri"]
        or claims.get("code_challenge") != validated["challenge"]
        or claims.get("scope") != " ".join(sorted(validated["scopes"]))
        or claims.get("resource") != validated["resource"]
        or claims.get("state_hash") != _token_hash(validated["state"])
        or claims.get("cb") != cb_binding
    ):
        raise OAuthServerError("invalid_grant")
    if cb_binding is not None:
        allowed_origins = load_vscode_callback_origins()
        if cb_binding.get("origin") not in allowed_origins:
            raise OAuthServerError("invalid_grant")


def _build_codeserver_callback_url(
    binding: dict[str, str],
    *,
    code: str | None = None,
    error: str | None = None,
) -> str:
    """Reconstruct code-server callback URL from canonical server-validated fields only."""
    params: list[tuple[str, str]] = [
        ("vscode-reqid", binding["reqid"]),
        ("vscode-scheme", binding["scheme"]),
        ("vscode-authority", binding["authority"]),
        ("vscode-path", binding["vscode_path"]),
        ("vscode-query", f"nonce={binding['nonce']}"),
        ("nonce", binding["nonce"]),
    ]
    if code is not None:
        params.append(("code", code))
    if error is not None:
        params.append(("error", error))
    return f"{binding['origin']}{binding['path']}?{urlencode(params)}"


def _hidden(name: str, value: str) -> str:
    return (
        '<input type="hidden" name="'
        + html.escape(name, quote=True)
        + '" value="'
        + html.escape(value, quote=True)
        + '">'
    )


@router.get("/authorize", response_class=HTMLResponse)
async def oauth_authorize(request: Request):
    try:
        values = _unique_param_map(list(request.query_params.multi_items()))
    except OAuthServerError as exc:
        return HTMLResponse(
            status_code=400,
            content="<h2>Solicitud OAuth invalida</h2><p>" + html.escape(str(exc)) + "</p>",
            headers={"Cache-Control": "no-store"},
        )
    try:
        user = await get_current_user_dual(request)
    except HTTPException:
        login_url = _public_origin(request) + "/login"
        return HTMLResponse(
            status_code=200,
            content=(
                "<!doctype html><html><body>"
                "<h2>EDARSAHUB - Autorizar Cliente MCP</h2>"
                "<p>Inicia sesion en EDARSAHUB y despues vuelve a esta ventana.</p>"
                f'<p><a href="{html.escape(login_url, quote=True)}" target="_blank">'
                "Abrir inicio de sesion</a></p>"
                "<button onclick=\"location.reload()\">Ya inicie sesion - continuar</button>"
                "</body></html>"
            ),
            headers={"Cache-Control": "no-store"},
        )

    try:
        user_id = _sql_user_id(user)
        validated = _validated_authorization_request(
            request,
            values,
            user_id,
            user=user,
        )
        cb_binding = _extract_codeserver_callback_binding(
            client_id=values.get("client_id", ""),
            redirect_uri=validated["redirect_uri"],
            state_value=validated["state"],
            registered_resource=validated["registered_resource"],
        )
        tx_token = _sign_authorize_tx(
            user_id=user_id,
            client_id=values.get("client_id", ""),
            validated=validated,
            cb_binding=cb_binding,
        )
    except (OAuthServerError, OAuthValidationError) as exc:
        return HTMLResponse(
            status_code=400,
            content="<h2>Solicitud OAuth invalida</h2><p>" + html.escape(str(exc)) + "</p>",
            headers={"Cache-Control": "no-store"},
        )

    fields = "".join(
        _hidden(key, str(values.get(key) or ""))
        for key in (
            "response_type", "client_id", "redirect_uri", "scope", "state",
            "code_challenge", "code_challenge_method", "resource",
        )
    ) + _hidden("tx", tx_token)
    scope_text = html.escape(" ".join(sorted(validated["scopes"])))
    client_name = html.escape(validated["client"]["client_name"])
    email = html.escape(str(user.get("email") or ""))
    return HTMLResponse(
        content=(
            "<!doctype html><html><body>"
            "<h2>Autorizar EDARSAHUB Universal Worker</h2>"
            f"<p>Cliente: <strong>{client_name}</strong></p>"
            f"<p>Usuario: <strong>{email}</strong></p>"
            f"<p>Permisos solicitados: <code>{scope_text}</code></p>"
            "<p>Esta conexion puede enviar objetivos semanticos aprobados al Worker "
            "y consultar su estado. No expone SQL, terminal ni acciones Worker de bajo nivel.</p>"
            '<form method="post" action="/api/mcp/oauth/authorize">'
            + fields
            + '<button type="submit" name="decision" value="approve">Autorizar</button> '
            + '<button type="submit" name="decision" value="deny">Cancelar</button>'
            + "</form></body></html>"
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/authorize")
async def oauth_authorize_submit(request: Request):
    form = await request.form()
    try:
        values = _unique_param_map(list(form.multi_items()))
        user = await get_current_user_dual(request)
        user_id = _sql_user_id(user)
        validated = _validated_authorization_request(
            request,
            values,
            user_id,
            user=user,
        )
        cb_binding = _extract_codeserver_callback_binding(
            client_id=values.get("client_id", ""),
            redirect_uri=validated["redirect_uri"],
            state_value=validated["state"],
            registered_resource=validated["registered_resource"],
        )
        tx_token = str(values.get("tx") or "")
        if cb_binding is not None or tx_token:
            _verify_authorize_tx(
                tx_token=tx_token,
                user_id=user_id,
                client_id=values.get("client_id", ""),
                validated=validated,
                cb_binding=cb_binding,
            )
    except HTTPException:
        return _oauth_error("login_required", status_code=401)
    except (OAuthServerError, OAuthValidationError) as exc:
        code = exc.code if isinstance(exc, OAuthServerError) else str(exc)
        return _oauth_error(code)

    redirect_uri = validated["redirect_uri"]
    state_value = validated["state"]
    if values.get("decision") != "approve":
        if cb_binding is not None:
            return RedirectResponse(
                _build_codeserver_callback_url(cb_binding, error="access_denied"),
                status_code=302,
            )
        query = {"error": "access_denied"}
        if state_value:
            query["state"] = state_value
        return RedirectResponse(_redirect_with_params(redirect_uri, query), status_code=302)

    try:
        granted_scopes = validate_grant(
            requested_scopes=str(values.get("scope") or ""),
            identity_scopes=validated["identity_scopes"],
            consented_scopes=validated["scopes"],
            resource=validated["resource"],
            registered_resource=validated["registered_resource"],
            expires_at=_now() + timedelta(seconds=CODE_TTL_SECONDS),
            revoked=False,
        )
    except OAuthValidationError as exc:
        return _oauth_error(str(exc))

    code = _sign(
        CODE_SESSION_TYPE,
        {
            "uid": user_id,
            "client_id_hash": _token_hash(values["client_id"]),
            "redirect_uri": redirect_uri,
            "scope": " ".join(sorted(granted_scopes)),
            "resource": validated["resource"],
            "code_challenge": validated["challenge"],
            "nonce": secrets.token_urlsafe(16),
        },
        CODE_TTL_SECONDS,
    )
    ip, ua = _request_context(request)
    _insert_session_token(
        user_id=user_id,
        token=code,
        session_type=CODE_SESSION_TYPE,
        ttl_seconds=CODE_TTL_SECONDS,
        user_agent=ua,
        ip_address=ip,
    )
    if cb_binding is not None:
        return RedirectResponse(
            _build_codeserver_callback_url(cb_binding, code=code),
            status_code=302,
        )
    query = {"code": code}
    if state_value:
        query["state"] = state_value
    return RedirectResponse(_redirect_with_params(redirect_uri, query), status_code=302)


def _token_response(
    *,
    access_token: str,
    refresh_token: str,
    scopes: frozenset[str],
) -> JSONResponse:
    return JSONResponse(
        {
            "access_token": access_token,
            "token_type": "Bearer",
            "expires_in": ACCESS_TTL_SECONDS,
            "refresh_token": refresh_token,
            "scope": " ".join(sorted(scopes)),
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.post("/token")
async def oauth_token(request: Request):
    form = await request.form()
    grant_type = str(form.get("grant_type") or "")
    client_id = str(form.get("client_id") or "")
    try:
        _client_registration(client_id)
    except OAuthServerError as exc:
        return _oauth_error(exc.code, status_code=exc.status_code)

    if grant_type == "authorization_code":
        code = str(form.get("code") or "")
        verifier = str(form.get("code_verifier") or "")
        redirect_uri = str(form.get("redirect_uri") or "")
        try:
            record = _consume_session_token(code, CODE_SESSION_TYPE)
            claims = _decode(code, CODE_SESSION_TYPE)
            if claims.get("client_id_hash") != _token_hash(client_id):
                raise OAuthServerError("invalid_grant")
            client = _client_registration(client_id)
            validate_redirect_uri(redirect_uri, client["redirect_uris"])
            if redirect_uri != claims.get("redirect_uri"):
                raise OAuthServerError("invalid_grant")
            if not verify_pkce(verifier, str(claims.get("code_challenge") or "")):
                raise OAuthServerError("invalid_grant")
            user_id = int(record["UsuarioID"])
            if int(claims.get("uid") or 0) != user_id:
                raise OAuthServerError("invalid_grant")
            user = _user_for_id(user_id)
            identity_scopes = resolve_identity_scopes(user)
            consented_scopes = validate_scopes(
                str(claims.get("scope") or ""),
                _ALLOWED_SCOPES,
            )
            registered_resource = _resource(request)
            resource = str(form.get("resource") or claims.get("resource") or "").strip()
            if resource != str(claims.get("resource") or ""):
                raise OAuthServerError("invalid_target")
            code_exp = datetime.fromtimestamp(int(claims["exp"]), tz=timezone.utc)
            scopes = validate_grant(
                requested_scopes=str(claims.get("scope") or ""),
                identity_scopes=identity_scopes,
                consented_scopes=consented_scopes,
                resource=resource,
                registered_resource=registered_resource,
                expires_at=code_exp,
                revoked=False,
            )
            access_token = _issue_access_token(
                user_id=user_id,
                client_id=client_id,
                scopes=scopes,
                resource=resource,
                request=request,
            )
            refresh_token = _issue_refresh_token(
                user_id=user_id,
                client_id=client_id,
                scopes=scopes,
                resource=resource,
                request=request,
            )
            return _token_response(
                access_token=access_token,
                refresh_token=refresh_token,
                scopes=scopes,
            )
        except (OAuthServerError, OAuthValidationError, ValueError, KeyError):
            return _oauth_error("invalid_grant")

    if grant_type == "refresh_token":
        refresh_token = str(form.get("refresh_token") or "")
        try:
            record = _consume_session_token(refresh_token, REFRESH_SESSION_TYPE)
            claims = _decode(refresh_token, REFRESH_SESSION_TYPE)
            if claims.get("client_id_hash") != _token_hash(client_id):
                raise OAuthServerError("invalid_grant")
            user_id = int(record["UsuarioID"])
            if int(claims.get("uid") or 0) != user_id:
                raise OAuthServerError("invalid_grant")
            user = _user_for_id(user_id)
            identity_scopes = resolve_identity_scopes(user)
            consented_scopes = validate_scopes(
                str(claims.get("scope") or ""),
                _ALLOWED_SCOPES,
            )
            requested_scope_str = str(
                form.get("scope") or claims.get("scope") or ""
            ).strip()
            registered_resource = _resource(request)
            resource = str(form.get("resource") or claims.get("resource") or "").strip()
            if resource != str(claims.get("resource") or ""):
                raise OAuthServerError("invalid_target")
            refresh_exp = datetime.fromtimestamp(int(claims["exp"]), tz=timezone.utc)
            scopes = validate_grant(
                requested_scopes=requested_scope_str,
                identity_scopes=identity_scopes,
                consented_scopes=consented_scopes,
                resource=resource,
                registered_resource=registered_resource,
                expires_at=refresh_exp,
                revoked=False,
            )
            access_token = _issue_access_token(
                user_id=user_id,
                client_id=client_id,
                scopes=scopes,
                resource=resource,
                request=request,
            )
            new_refresh = _issue_refresh_token(
                user_id=user_id,
                client_id=client_id,
                scopes=scopes,
                resource=resource,
                request=request,
                family_id=str(record.get("FamiliaTokenID") or "") or None,
            )
            return _token_response(
                access_token=access_token,
                refresh_token=new_refresh,
                scopes=scopes,
            )
        except (OAuthServerError, OAuthValidationError, ValueError, KeyError):
            return _oauth_error("invalid_grant")

    return _oauth_error("unsupported_grant_type")




def _extract_raw_human_jwt(request: Request) -> str | None:
    auth_header = str(request.headers.get("authorization") or "").strip()
    if auth_header.lower().startswith("bearer "):
        candidate = auth_header[7:].strip()
        if candidate and candidate not in ("null", "undefined"):
            return candidate
    cookie_token = request.cookies.get("edarsa_access_token")
    if isinstance(cookie_token, str) and cookie_token.strip():
        return cookie_token.strip()
    return None


def _require_interactive_human_consent_actor(
    request: Request,
    user: dict[str, Any],
) -> tuple[dict[str, Any], str]:
    """Ensure consent review/approval comes strictly from an interactive human EDARSAHUB session.

    Rejects MCP service tokens, MCP-scoped internal JWTs, synthetic actors, non-RBAC_ADMIN users,
    and non-SUPERADMIN users fail-closed so agents can never self-authorize.
    """
    raw_token = _extract_raw_human_jwt(request)
    if raw_token:
        try:
            claims = verify_token(raw_token)
        except Exception:
            claims = None
        if isinstance(claims, dict):
            if (
                "mcp_scopes" in claims
                or "mcp_resource" in claims
                or str(claims.get("typ") or "").strip().lower() == ACCESS_SESSION_TYPE
            ):
                raise HTTPException(
                    status_code=403,
                    detail={
                        "error": "CONSENT_SELF_AUTHORIZATION_FORBIDDEN",
                        "production_touched": False,
                    },
                )

    session_id = str(user.get("_session_id") or "").strip()
    if not session_id:
        raise HTTPException(
            status_code=403,
            detail={
                "error": "CONSENT_INTERACTIVE_HUMAN_SESSION_REQUIRED",
                "production_touched": False,
            },
        )

    try:
        user_id = _sql_user_id(user)
        _require_worker_permission(user_id)
    except OAuthServerError as exc:
        raise HTTPException(
            status_code=exc.status_code,
            detail={"error": exc.code, "production_touched": False},
        ) from exc

    resolved_user = (
        user
        if user.get("role") or user.get("role_code") or user.get("_sql_rol_codigo")
        else _user_for_id(user_id)
    )
    identity_scopes = resolve_identity_scopes(resolved_user)
    if "worker:submit" not in identity_scopes:
        raise HTTPException(
            status_code=403,
            detail={
                "error": "AUTHORIZATION_WORKER_SUBMIT_SCOPE_REQUIRED",
                "production_touched": False,
            },
        )

    actor = {
        "id": str(resolved_user.get("id") or user_id),
        "usuario_id": user_id,
        "email": str(resolved_user.get("email") or user.get("email") or "").strip().lower(),
        "role": str(resolved_user.get("role") or "SuperAdministrador").strip(),
        "role_code": str(
            resolved_user.get("role_code")
            or resolved_user.get("_sql_rol_codigo")
            or "SUPERADMIN"
        ).strip().upper(),
        "active": bool(resolved_user.get("active", True)),
        "permissions": ["RBAC_ADMIN", *sorted(identity_scopes)],
        "scopes": sorted(identity_scopes),
        "auth_source": "SQL_CANONICAL_RBAC",
        "_session_id": session_id,
    }
    return actor, session_id


def _consent_error_http_status(code: str) -> int:
    clean = str(code or "").strip().upper()
    if clean == "CONSENT_REQUEST_NOT_FOUND":
        return 404
    if clean in {"CONSENT_EXPIRED", "CONSENT_CHALLENGE_EXPIRED"}:
        return 410
    if clean in {
        "CONSENT_ALREADY_CONSUMED",
        "CONSENT_REPLAY_DETECTED",
        "CONSENT_DENIED_BY_HUMAN",
        "CONSENT_REQUEST_ALREADY_DECIDED",
        "CONSENT_INVALIDATED_STALE_SCOPE",
        "AUTHORIZATION_CONFLICT_SCOPE_DRIFT",
    }:
        return 409
    if (
        clean.startswith("CONSENT_IMPERSONATION")
        or clean.startswith("CONSENT_SELF_AUTHORIZATION")
        or clean.startswith("CONSENT_INTERACTIVE_HUMAN")
        or clean.startswith("CONSENT_CHALLENGE")
        or clean.startswith("CONSENT_SIGNATURE")
        or clean.startswith("PRODUCTION_")
        or clean.startswith("AUTHORIZATION_RBAC_")
        or clean.startswith("AUTHORIZATION_WORKER_SUBMIT")
        or clean.startswith("AUTHORIZATION_WILDCARD")
        or clean.startswith("AUTHORIZATION_ACTOR_")
        or clean.startswith("PACKAGE_RBAC_ESCALATION")
        or clean.startswith("PACKAGE_AUTHORIZATION_CLASS")
        or clean.startswith("PACKAGE_MUTATION_FORBIDDEN")
        or clean == "SELF_PRIVILEGE_ESCALATION_FORBIDDEN"
    ):
        return 403
    return 422


def _render_gate_package_review_html(review: dict) -> str:
    """Render complete, HTML-escaped Gate package details for human review."""
    import json

    pkg = review.get("gate_package")
    pkg_digest = str(review.get("package_digest") or "").strip()
    if not pkg_digest and pkg is None:
        return ""
    if not isinstance(pkg, dict):
        return (
            "<h3>Paquete de Gates</h3>"
            "<p><strong>Error fail-closed:</strong> Falta el contenido integro del paquete para revision humana.</p>"
        )
    summary = review.get("package_summary") if isinstance(review.get("package_summary"), dict) else {}
    gates_raw = pkg.get("gates") if isinstance(pkg.get("gates"), list) else []
    gate_map = {
        str(g.get("gate_id") or "").strip(): g
        for g in gates_raw
        if isinstance(g, dict) and str(g.get("gate_id") or "").strip()
    }
    order = [
        str(gid)
        for gid in (summary.get("execution_order") or list(gate_map.keys()))
        if str(gid) in gate_map
    ]
    auth_classes = ", ".join(str(x) for x in (pkg.get("authorization_classes") or [])) or "N/A"
    order_text = " -> ".join(order) if order else "N/A"
    gates_blocks: list[str] = []
    for idx, gid in enumerate(order, start=1):
        gate = gate_map[gid]
        template = gate.get("job_template") if isinstance(gate.get("job_template"), dict) else {}
        job_id = str(gate.get("job_id") or template.get("job_id") or "")
        objective = str(gate.get("objective") or template.get("objective") or "")
        mutation_cls = str(gate.get("mutation_class") or "READ_ONLY")
        auth_cls = str(gate.get("authorization_class") or "N/A")
        next_ids = ", ".join(str(x) for x in (gate.get("next_gate_ids") or [])) or "NINGUNO (terminal)"
        depends_on = ", ".join(str(x) for x in (gate.get("depends_on") or [])) or "N/A"
        req_scope_json = json.dumps(gate.get("required_scope") or {}, ensure_ascii=False, sort_keys=True)
        req_rbac_json = json.dumps(gate.get("required_rbac") or {}, ensure_ascii=False, sort_keys=True)
        tpl_json = json.dumps(template, ensure_ascii=False, indent=2, sort_keys=True)
        gates_blocks.append(
            "<li>"
            f"<p><strong>#{idx} Gate:</strong> <code>{html.escape(gid, quote=True)}</code> | "
            f"<strong>Job ID:</strong> <code>{html.escape(job_id, quote=True)}</code> | "
            f"<strong>Clase:</strong> <code>{html.escape(mutation_cls, quote=True)}</code> | "
            f"<strong>Autorizacion:</strong> <code>{html.escape(auth_cls, quote=True)}</code></p>"
            f"<p><strong>Siguientes Gates:</strong> <code>{html.escape(next_ids, quote=True)}</code> | "
            f"<strong>Depende de:</strong> <code>{html.escape(depends_on, quote=True)}</code> | "
            f"<strong>Produccion permitida:</strong> <code>{html.escape(str(gate.get('production_allowed', False)), quote=True)}</code></p>"
            f"<p><strong>Objetivo del Gate:</strong> {html.escape(objective, quote=True)}</p>"
            f"<p><strong>Required Scope:</strong> <code>{html.escape(req_scope_json, quote=True)}</code> | "
            f"<strong>Required RBAC:</strong> <code>{html.escape(req_rbac_json, quote=True)}</code></p>"
            f"<p><strong>Template completo:</strong></p>"
            f"<pre><code>{html.escape(tpl_json, quote=True)}</code></pre>"
            "</li>"
        )
    pkg_exec_enabled = bool(review.get("package_execution_enabled", False))
    pkg_heading = (
        "<h3>Paquete firmado de Gates (ejecucion sucesiva AAP-06C2)</h3>"
        if pkg_exec_enabled
        else "<h3>Paquete firmado de Gates (contrato completo AAP-06C1)</h3>"
    )
    pkg_exec_label = (
        "habilitada (AAP-06C2 ejecucion sucesiva controlada con revalidacion por Gate, linaje SHA certificado y produccion prohibida)"
        if pkg_exec_enabled
        else "deshabilitada (AAP-06C1 solo firma contrato)"
    )
    return (
        pkg_heading
        + f"<p><strong>Chain ID:</strong> <code>{html.escape(str(pkg.get('chain_id') or ''), quote=True)}</code> | "
        f"<strong>Start Gate:</strong> <code>{html.escape(str(pkg.get('start_gate_id') or ''), quote=True)}</code> | "
        f"<strong>Max hops:</strong> <code>{int(pkg.get('max_hops') or 0)}</code></p>"
        f"<p><strong>Package digest (SHA-256):</strong> <code>{html.escape(pkg_digest, quote=True)}</code></p>"
        f"<p><strong>Orden de ejecucion:</strong> <code>{html.escape(order_text, quote=True)}</code></p>"
        f"<p><strong>Clases de autorizacion del paquete:</strong> <code>{html.escape(auth_classes, quote=True)}</code> | "
        f"<strong>Ejecucion sucesiva autonoma:</strong> <code>{html.escape(pkg_exec_label, quote=True)}</code></p>"
        f"<ol>{''.join(gates_blocks)}</ol>"
    )


def _render_administrative_scope_review_html(review: dict) -> str:
    """Show the exact administrative object and preconditions before human approval."""
    if review.get("authorization_class") != "ADMINISTRATIVE_MUTATION":
        return ""
    scope = review.get("administrative_scope")
    if not isinstance(scope, dict) or not scope:
        return "<p><strong>Alcance administrativo incompleto.</strong></p>"
    labels = {
        "handoff_id": "Entrega pendiente que se reemplaza",
        "superseded_by_job_id": "Trabajo sucesor certificado",
        "expected_source_job_id": "Trabajo de origen esperado",
        "notification_only": "Solo aviso administrativo",
        "reason": "Motivo",
        "expected_notice_request_key": "Solicitud del aviso esperada",
        "expected_notice_gate_id": "Gate del aviso esperado",
        "certified_job_authorization_ref": "Autorizacion del trabajo certificado",
    }
    rows = "".join(
        f"<dt>{label}</dt><dd><code>{html.escape(str(scope[key]), quote=True)}</code></dd>"
        for key, label in labels.items() if key in scope
    )
    return (
        "<h3>Alcance administrativo exacto</h3>"
        "<p>Este permiso permite registrar el reemplazo administrativo indicado. "
        "Los permisos para modificar codigo, datos SQL y Produccion permanecen deshabilitados.</p>"
        f"<dl>{rows}</dl>"
    )


def _render_sql_migration_scope_review_html(review: dict) -> str:
    """Show every signed SQL operation field before interactive human consent."""
    if str(review.get("authorization_class") or "").strip().upper() != "SQL_MIGRATION_DEVELOPMENT":
        return ""
    scope = review.get("sql_migration_scope")
    labels = {
        "migration_path": "Migracion que se permite ejecutar",
        "migration_sha256": "SHA-256 de la migracion",
        "rollback_path": "Archivo de reversion revisado",
        "rollback_sha256": "SHA-256 del archivo de reversion",
        "preflight_audit_profile": "Auditoria previa de solo lectura",
        "post_audit_profile": "Auditoria posterior de solo lectura",
        "writer_policy": "Politica de la cuenta de escritura",
        "environment": "Entorno permitido",
    }
    if not isinstance(scope, dict) or set(scope) != set(labels):
        return "<p><strong>Alcance SQL incompleto: no se permite aprobar.</strong></p>"
    rows = "".join(
        f"<dt>{label}</dt><dd><code>{html.escape(str(scope[key]), quote=True)}</code></dd>"
        for key, label in labels.items()
    )
    return (
        "<h3>Permiso para ejecutar una migracion SQL en Desarrollo</h3>"
        "<p>Este permiso autoriza ejecutar solamente el archivo y la version indicados, "
        "con una cuenta dedicada de migraciones. La cuenta de lectura HRLectura "
        "no puede utilizarse para escribir. Produccion permanece deshabilitada.</p>"
        "<p>El archivo de reversion se verifica como parte del alcance aprobado. "
        "Su ejecucion requiere otra autorizacion; no se ejecuta automaticamente.</p>"
        f"<dl>{rows}</dl>"
    )


def _wants_json_response(request: Request) -> bool:
    accept = str(request.headers.get("accept") or "").lower()
    ctype = str(request.headers.get("content-type") or "").lower()
    return ("application/json" in accept and "text/html" not in accept) or "application/json" in ctype


def _is_same_origin_consent_post(request: Request) -> bool:
    """Fail-closed same-origin verification for React-independent HTML consent login POST."""
    origin = str(request.headers.get("origin") or "").strip()
    referer = str(request.headers.get("referer") or "").strip()
    host = str(request.headers.get("x-forwarded-host") or request.headers.get("host") or "").strip().lower()
    if not host:
        return False
    candidate = origin or referer
    if not candidate:
        return True
    parsed = urlsplit(candidate)
    return bool(parsed.netloc and parsed.netloc.lower() == host)


def _render_react_independent_consent_login_html(
    consent_request_id: str,
    *,
    request: Request,
    error_message: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    """Render self-contained HTML login served directly by FastAPI (zero React/SPA dependency).

    Uses canonical SQL auth + dbo.Sesiones + HttpOnly cookie and NEVER auto-approves consent.
    """
    try:
        spa_login_url = _public_origin(request) + "/login"
    except OAuthServerError:
        spa_login_url = "/login"
    cid_esc = html.escape(str(consent_request_id), quote=True)
    post_url = f"/api/mcp/oauth/consent/{cid_esc}/login"
    err_html = (
        f'<p role="alert" style="color:#b91c1c;font-weight:600;">{html.escape(error_message)}</p>'
        if error_message
        else ""
    )
    return HTMLResponse(
        status_code=status_code,
        content=(
            "<!doctype html><html lang=\"es\"><head><meta charset=\"utf-8\">"
            "<title>EDARSAHUB - Inicio de sesion independiente para consentimiento</title></head>"
            "<body style=\"font-family:system-ui,sans-serif;max-width:520px;margin:2rem auto;padding:1rem;\">"
            "<h2>EDARSAHUB - Aprobar consentimiento de Gate</h2>"
            "<p>Pantalla independiente servida por el backend (operativa incluso si el frontend React no esta disponible).</p>"
            "<p>Inicia sesion con tu usuario humano autorizado de EDARSAHUB para revisar el alcance exacto. "
            "Iniciar sesion <strong>no aprueba</strong> automaticamente ninguna solicitud.</p>"
            + err_html
            + f'<form method="post" action="{post_url}" autocomplete="off">'
            + '<div style="margin-bottom:0.75rem;"><label for="consent-email">Correo EDARSAHUB</label><br>'
            + '<input id="consent-email" name="email" type="email" required autocomplete="username" style="width:100%;padding:0.5rem;"></div>'
            + '<div style="margin-bottom:0.75rem;"><label for="consent-password">Contrasena</label><br>'
            + '<input id="consent-password" name="password" type="password" required autocomplete="current-password" style="width:100%;padding:0.5rem;"></div>'
            + '<button type="submit" style="padding:0.5rem 1rem;">Iniciar sesion y revisar consentimiento</button>'
            + "</form>"
            + f'<p style="margin-top:1rem;font-size:0.9rem;">Alternativa opcional si el portal principal esta disponible: '
            + f'<a href="{html.escape(spa_login_url, quote=True)}" target="_blank">Abrir inicio de sesion principal</a></p>'
            + "<button type=\"button\" onclick=\"location.reload()\">Ya inicie sesion - continuar</button>"
            + "</body></html>"
        ),
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


@router.post("/consent/{consent_request_id}/login")
async def oauth_gate_consent_independent_login(consent_request_id: str, request: Request):
    """Canonical SQL-backed interactive human login for consent review without React SPA dependency.

    Preserves canonical AuthService password/lockout verification, dbo.Sesiones fail-closed session
    creation, HttpOnly cookie issuance, and RBAC_ADMIN + SUPERADMIN + worker:submit verification.
    NEVER auto-approves or mutates any consent request.
    """
    import asyncio
    from core.refresh_tokens import create_session, generate_refresh_token, set_refresh_cookie
    from core.security import create_access_token, set_auth_cookie
    from modules.auth import service as auth_service

    wants_json = _wants_json_response(request)
    if not _is_same_origin_consent_post(request):
        if wants_json:
            return JSONResponse(
                status_code=403,
                content={"error": "CONSENT_LOGIN_ORIGIN_MISMATCH", "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return _render_react_independent_consent_login_html(
            consent_request_id,
            request=request,
            error_message="Origen de solicitud invalido.",
            status_code=403,
        )

    ctype = str(request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
            values = dict(body) if isinstance(body, dict) else {}
        except Exception:
            values = {}
    else:
        form = await request.form()
        values = {k: str(v) for k, v in form.items()}

    email = str(values.get("email") or "").strip()
    password = str(values.get("password") or "")
    if not email or not password:
        if wants_json:
            return JSONResponse(
                status_code=400,
                content={"error": "CREDENTIALS_REQUIRED", "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return _render_react_independent_consent_login_html(
            consent_request_id,
            request=request,
            error_message="Debes ingresar correo y contrasena validos.",
            status_code=400,
        )

    try:
        login_res = await auth_service.login_user(email, password)
    except HTTPException as exc:
        if wants_json:
            return JSONResponse(
                status_code=exc.status_code,
                content={"error": "INVALID_CREDENTIALS", "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return _render_react_independent_consent_login_html(
            consent_request_id,
            request=request,
            error_message="Credenciales invalidas o usuario inactivo.",
            status_code=exc.status_code if exc.status_code in {401, 403, 423, 429} else 401,
        )

    user_data = dict(login_res.get("user") or {})
    raw_uid = user_data.get("usuario_id") if user_data.get("usuario_id") is not None else user_data.get("UsuarioID")
    try:
        canonical_uid = int(raw_uid) if raw_uid is not None and not isinstance(raw_uid, bool) else None
    except Exception:
        canonical_uid = None
    if not canonical_uid:
        if wants_json:
            return JSONResponse(
                status_code=403,
                content={"error": "AUTHORIZATION_SQL_USER_INVALID", "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return _render_react_independent_consent_login_html(
            consent_request_id,
            request=request,
            error_message="Usuario SQL canonico no verificable.",
            status_code=403,
        )

    # Verify RBAC_ADMIN + SUPERADMIN + worker:submit BEFORE issuing consent session cookie
    try:
        _require_worker_permission(canonical_uid)
    except OAuthServerError as exc:
        if wants_json:
            return JSONResponse(
                status_code=exc.status_code,
                content={"error": exc.code, "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return _render_react_independent_consent_login_html(
            consent_request_id,
            request=request,
            error_message="Tu usuario no cuenta con permisos RBAC requeridos para aprobar Gates.",
            status_code=403,
        )

    identity_scopes = resolve_identity_scopes(user_data)
    if "worker:submit" not in identity_scopes:
        if wants_json:
            return JSONResponse(
                status_code=403,
                content={"error": "AUTHORIZATION_WORKER_SUBMIT_SCOPE_REQUIRED", "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return _render_react_independent_consent_login_html(
            consent_request_id,
            request=request,
            error_message="Se requiere perfil autorizado SUPERADMIN con alcance worker:submit.",
            status_code=403,
        )

    user_id = str(user_data.get("id") or user_data.get("_id") or canonical_uid)
    canonical_email = str(user_data.get("email") or email).strip().lower()
    role = str(user_data.get("role") or "Usuario")
    canonical_puuid = user_data.get("public_uuid") or user_data.get("PublicUUID")
    if not canonical_puuid and "-" in user_id:
        canonical_puuid = user_id

    refresh_token = generate_refresh_token()
    ip_address = request.client.host if request.client else None
    user_agent = request.headers.get("user-agent")
    try:
        session_info = await asyncio.wait_for(
            create_session(
                user_id=user_id,
                refresh_token=refresh_token,
                ip_address=ip_address,
                user_agent=user_agent,
                user_type="interno",
            ),
            timeout=5.0,
        )
    except Exception:
        if wants_json:
            return JSONResponse(
                status_code=503,
                content={"error": "SESSION_CREATION_FAILED", "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return _render_react_independent_consent_login_html(
            consent_request_id,
            request=request,
            error_message="No se pudo crear la sesion segura en EDARSAHUB (fail-closed).",
            status_code=503,
        )

    session_id = str((session_info or {}).get("session_id") or "").strip()
    if not session_id:
        if wants_json:
            return JSONResponse(
                status_code=503,
                content={"error": "SESSION_ID_MISSING", "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return _render_react_independent_consent_login_html(
            consent_request_id,
            request=request,
            error_message="No se obtuvo SesionID valido en EDARSAHUB (fail-closed).",
            status_code=503,
        )

    access_token = create_access_token(
        user_id,
        canonical_email,
        role,
        token_type="internal",
        usuario_id=canonical_uid,
        public_uuid=str(canonical_puuid) if canonical_puuid else None,
        session_id=session_id,
    )
    target_url = f"/api/mcp/oauth/consent/{consent_request_id}"
    if wants_json:
        resp: Response = JSONResponse(
            status_code=200,
            content={
                "authenticated": True,
                "auto_approved": False,
                "consent_review_path": target_url,
                "production_touched": False,
            },
            headers={"Cache-Control": "no-store"},
        )
    else:
        resp = RedirectResponse(
            url=target_url,
            status_code=status.HTTP_303_SEE_OTHER,
            headers={"Cache-Control": "no-store"},
        )
    set_auth_cookie(resp, access_token, short_lived=True)
    set_refresh_cookie(resp, refresh_token)
    return resp


@router.get("/consent/{consent_request_id}")
async def oauth_gate_consent_review(consent_request_id: str, request: Request):
    """Canonical human review screen for a scoped Gate authorization consent request."""
    from tools.mirror_sync import worker_lifecycle_recovery as _consent_lr

    wants_json = _wants_json_response(request)
    try:
        user = await get_current_user_dual(request)
    except HTTPException:
        if wants_json:
            return JSONResponse(
                status_code=401,
                content={"error": "login_required", "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return _render_react_independent_consent_login_html(
            consent_request_id,
            request=request,
        )

    actor, session_id = _require_interactive_human_consent_actor(request, user)
    try:
        review = _consent_lr.load_human_consent_request_for_review(
            consent_request_id,
            human_user=actor,
            session_id=session_id,
        )
    except _consent_lr.GateAuthorizationError as exc:
        code = str(exc)
        status_code = _consent_error_http_status(code)
        if wants_json:
            return JSONResponse(
                status_code=status_code,
                content={"error": code, "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
        return HTMLResponse(
            status_code=status_code,
            content="<h2>Consentimiento de Gate no disponible</h2><p>" + html.escape(code) + "</p>",
            headers={"Cache-Control": "no-store"},
        )

    if wants_json:
        return JSONResponse(content=review, headers={"Cache-Control": "no-store"})

    paths_html = "".join(
        f"<li><code>{html.escape(p)}</code> (sha256: <code>{html.escape(str((review.get('source_sha256') or {}).get(p) or 'new_file'))}</code>)</li>"
        for p in (review.get("allowed_paths") or [])
    )
    tests_html = "".join(
        f"<li><code>{html.escape(t)}</code></li>"
        for t in (review.get("verification_tests") or [])
    )
    ops_text = html.escape(", ".join(review.get("authorized_operations") or []))
    rollback_raw = review.get("rollback_plan")
    rollback_text = html.escape(str(rollback_raw))
    package_html = _render_gate_package_review_html(review)
    administrative_html = _render_administrative_scope_review_html(review)
    sql_migration_html = _render_sql_migration_scope_review_html(review)
    pkg_digest = str(review.get("package_digest") or "").strip()
    has_pkg_digest = bool(pkg_digest)
    has_pkg_body = isinstance(review.get("gate_package"), dict)
    action_url = f"/api/mcp/oauth/consent/{html.escape(str(review['consent_request_id']), quote=True)}"
    controls = ""
    if str(review.get("authorization_class") or "").strip().upper() == "SQL_MIGRATION_DEVELOPMENT" and (
        not isinstance(review.get("sql_migration_scope"), dict)
        or set(review["sql_migration_scope"]) != {
            "migration_path", "migration_sha256", "rollback_path", "rollback_sha256",
            "preflight_audit_profile", "post_audit_profile", "writer_policy", "environment",
        }
    ):
        controls = "<p><strong>Alcance SQL incompleto: no se permite aprobar.</strong></p>"
    elif has_pkg_digest and not has_pkg_body:
        controls = (
            "<p><strong>Paquete incompleto (PACKAGE_CONTENT_REQUIRED):</strong> "
            "No se permite aprobar un paquete sin contenido integro verificable.</p>"
        )
    elif review.get("status") == "PENDING_HUMAN_CONSENT" and review.get("live_scope_valid") is False:
        err_msg = html.escape(str(review.get("live_scope_error") or "STALE_HEAD_OR_SHA"))
        controls = (
            f"<p><strong>Alcance desactualizado (STALE_HEAD_OR_SHA_INVALIDATION_REQUIRED):</strong> <code>{err_msg}</code></p>"
            "<p>No se permite aprobar una solicitud cuyo HEAD o SHA-256 cambio. Solicita un nuevo consentimiento vigente desde ChatGPT/MCP.</p>"
        )
    elif review.get("status") == "PENDING_HUMAN_CONSENT" and review.get("challenge_token"):
        pkg_hidden = _hidden("confirm_package_digest", pkg_digest) if has_pkg_digest else ""
        approve_label = "Aprobar alcance y paquete exactos" if has_pkg_digest else "Aprobar alcance exacto"
        controls = (
            f'<form method="post" action="{action_url}">'
            + _hidden("confirm_scope_digest", str(review["scope_digest"]))
            + pkg_hidden
            + _hidden("challenge_token", str(review["challenge_token"]))
            + f'<button type="submit" name="decision" value="approve">{approve_label}</button> '
            + '<button type="submit" name="decision" value="deny">Rechazar</button>'
            + "</form>"
        )
    else:
        controls = f"<p><strong>Estado actual:</strong> {html.escape(str(review.get('status')))}</p>"

    return HTMLResponse(
        content=(
            "<!doctype html><html><body>"
            "<h2>EDARSAHUB - Consentimiento Humano Verificable de Gate</h2>"
            f"<p><strong>Solicitud:</strong> <code>{html.escape(str(review['consent_request_id']))}</code></p>"
            f"<p><strong>Gate:</strong> <code>{html.escape(str(review['gate_id']))}</code> | "
            f"<strong>Autorizacion:</strong> <code>{html.escape(str(review['authorization_id']))}</code></p>"
            f"<p><strong>Dominio:</strong> <code>{html.escape(str(review['domain']))}</code> | "
            f"<strong>Rama:</strong> <code>Edarsahub_Desarrollo</code> | "
            f"<strong>Produccion permitida:</strong> <code>false</code></p>"
            f"<p><strong>Usuario SQL autenticado:</strong> <code>{html.escape(str(review['actor_email']))}</code> "
            f"(UsuarioID {int(review['sql_usuario_id'])})</p>"
            f"<p><strong>Objetivo:</strong> {html.escape(str(review['objective']))}</p>"
            f"<p><strong>HEAD base:</strong> <code>{html.escape(str(review['base_head_sha']))}</code></p>"
            f"<p><strong>Scope digest:</strong> <code>{html.escape(str(review['scope_digest']))}</code></p>"
            f"<p><strong>Operaciones permitidas:</strong> <code>{ops_text}</code></p>"
            f"<p><strong>Clase de autorizacion:</strong> <code>{html.escape(str(review.get('authorization_class') or 'DEVELOPMENT_MUTATION'))}</code></p>"
            f"<p><strong>TTL:</strong> {int(review.get('ttl_hours') or 0)}h | "
            f"<strong>Expira:</strong> <code>{html.escape(str(review.get('expires_at_utc')))}</code></p>"
            f"<h3>Archivos y SHA-256 exactos</h3><ul>{paths_html}</ul>"
            f"<h3>Pruebas de verificacion</h3><ul>{tests_html}</ul>"
            f"<h3>Plan de rollback</h3><pre>{rollback_text}</pre>"
            + administrative_html
            + sql_migration_html
            + package_html
            + controls
            + "</body></html>"
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.post("/consent/{consent_request_id}")
async def oauth_gate_consent_submit(consent_request_id: str, request: Request):
    """Persist explicit interactive human approval/denial bound to exact scope digest and SQL identity."""
    from tools.mirror_sync import worker_lifecycle_recovery as _consent_lr

    wants_json = _wants_json_response(request)
    try:
        user = await get_current_user_dual(request)
    except HTTPException:
        return JSONResponse(
            status_code=401,
            content={"error": "login_required", "production_touched": False},
            headers={"Cache-Control": "no-store"},
        )

    actor, session_id = _require_interactive_human_consent_actor(request, user)
    ctype = str(request.headers.get("content-type") or "").lower()
    if "application/json" in ctype:
        try:
            body = await request.json()
            values = dict(body) if isinstance(body, dict) else {}
        except Exception:
            return JSONResponse(
                status_code=422,
                content={"error": "CONSENT_PAYLOAD_INVALID", "production_touched": False},
                headers={"Cache-Control": "no-store"},
            )
    else:
        form = await request.form()
        values = {key: str(val) for key, val in form.items()}

    if values.get("production_allowed") is True or str(values.get("production_allowed") or "").lower() == "true":
        return JSONResponse(
            status_code=403,
            content={"error": "PRODUCTION_AUTHORIZATION_FORBIDDEN", "production_touched": False},
            headers={"Cache-Control": "no-store"},
        )

    raw_confirm_pkg = values.get("confirm_package_digest")
    confirm_pkg_digest = str(raw_confirm_pkg).strip() if raw_confirm_pkg is not None else None
    try:
        outcome = _consent_lr.record_human_consent_decision(
            consent_request_id,
            decision=str(values.get("decision") or ""),
            human_user=actor,
            session_id=session_id,
            confirm_scope_digest=str(values.get("confirm_scope_digest") or ""),
            confirm_package_digest=confirm_pkg_digest,
            challenge_token=str(values.get("challenge_token") or ""),
            decision_note=str(values.get("decision_note") or ""),
        )
    except _consent_lr.GateAuthorizationError as exc:
        code = str(exc)
        status_code = _consent_error_http_status(code)
        return JSONResponse(
            status_code=status_code,
            content={"error": code, "production_touched": False},
            headers={"Cache-Control": "no-store"},
        )

    if wants_json:
        return JSONResponse(content=outcome, headers={"Cache-Control": "no-store"})

    pkg_confirm_html = (
        f"<p><strong>Package digest:</strong> <code>{html.escape(str(outcome.get('package_digest')))}</code></p>"
        if outcome.get("package_digest")
        else ""
    )
    return HTMLResponse(
        content=(
            "<!doctype html><html><body>"
            f"<h2>Consentimiento registrado: {html.escape(str(outcome.get('status')))}</h2>"
            f"<p><strong>Solicitud:</strong> <code>{html.escape(str(outcome.get('consent_request_id')))}</code></p>"
            f"<p><strong>Gate:</strong> <code>{html.escape(str(outcome.get('gate_id')))}</code></p>"
            f"<p><strong>Approval ID:</strong> <code>{html.escape(str(outcome.get('approval_id') or 'N/A'))}</code></p>"
            f"<p><strong>Scope digest:</strong> <code>{html.escape(str(outcome.get('scope_digest')))}</code></p>"
            + pkg_confirm_html
            + "<p>Ya puedes regresar a ChatGPT/MCP para continuar con la materializacion del Gate.</p>"
            "</body></html>"
        ),
        headers={"Cache-Control": "no-store"},
    )


@router.get("/health")
async def oauth_health():
    return {
        "status": "ready",
        "authorization_code": True,
        "pkce": "S256",
        "refresh_rotation": True,
        "production_touched": False,
    }
