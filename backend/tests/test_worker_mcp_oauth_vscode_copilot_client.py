"""Contract tests for dedicated VS Code Copilot public PKCE OAuth 2.1 client."""
from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
import hashlib
from typing import Any
import re
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit

from modules.worker_mcp.config import load_vscode_callback_origins, parse_strict_https_origins

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from modules.worker_mcp import oauth_server
from modules.worker_mcp.oauth_pkce import (
    OAuthValidationError,
    is_allowed_redirect_uri,
    validate_redirect_uri,
)

EMERGENT_ORIGIN = "https://erp-crm-enterprise-1.preview.emergentagent.com"
EMERGENT_RESOURCE = EMERGENT_ORIGIN + "/api/mcp"
VSCODE_CLIENT_ID = "edarsahub-vscode-copilot-public"
VSCODE_LOOPBACK_URI = "http://127.0.0.1:33418"
VSCODE_EPHEMERAL_URI = "http://127.0.0.1:54321"
VSCODE_WEB_URI = "https://vscode.dev/redirect"


def _pkce_pair(seed: str = "vscode-copilot-pkce-verifier-0123456789abcdef0123456789") -> tuple[str, str]:
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(seed.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    return seed, challenge


def _superadmin_user() -> dict[str, Any]:
    return {
        "id": "11111111-1111-1111-1111-111111111111",
        "public_uuid": "11111111-1111-1111-1111-111111111111",
        "UsuarioID": 8,
        "_sql_usuario_id": 8,
        "usuario_id": 8,
        "email": "superadmin@edarsa.test",
        "role": "SuperAdministrador",
        "role_code": "SUPERADMIN",
        "_sql_rol_codigo": "SUPERADMIN",
        "active": True,
    }


def _rbac_admin_user() -> dict[str, Any]:
    return {
        "id": "22222222-2222-2222-2222-222222222222",
        "public_uuid": "22222222-2222-2222-2222-222222222222",
        "UsuarioID": 19,
        "_sql_usuario_id": 19,
        "usuario_id": 19,
        "email": "rbacadmin@edarsa.test",
        "role": "Administrador",
        "role_code": "ADMIN",
        "_sql_rol_codigo": "ADMIN",
        "active": True,
    }


class _InMemorySesiones:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    def insert(
        self,
        *,
        user_id: int,
        token: str,
        session_type: str,
        ttl_seconds: int,
        family_id: str | None = None,
        user_agent: str | None = None,
        ip_address: str | None = None,
    ) -> dict[str, str]:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        session_id = f"ses-{len(self.rows) + 1}"
        family = family_id or f"fam-{len(self.rows) + 1}"
        self.rows[digest] = {
            "SesionID": session_id,
            "UsuarioID": int(user_id),
            "TipoUsuario": session_type,
            "FamiliaTokenID": family,
            "FechaExpiracion": datetime.now(timezone.utc) + timedelta(seconds=ttl_seconds),
            "EstaActiva": 1,
            "FechaRevocacion": None,
        }
        return {"session_id": session_id, "family_id": family}

    def consume(self, token: str, expected_type: str) -> dict[str, Any]:
        digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
        row = self.rows.get(digest)
        now = datetime.now(timezone.utc)
        if (
            not row
            or row["TipoUsuario"].strip().lower() != expected_type
            or row["EstaActiva"] != 1
            or row["FechaRevocacion"] is not None
            or row["FechaExpiracion"] <= now
        ):
            raise oauth_server.OAuthServerError("invalid_grant")
        row["EstaActiva"] = 0
        row["FechaRevocacion"] = now
        return dict(row)


def _build_client(monkeypatch: pytest.MonkeyPatch, *, user: dict[str, Any], has_rbac_admin: bool = True) -> TestClient:
    store = _InMemorySesiones()
    users_by_id = {int(user["UsuarioID"]): user}

    async def _fake_current_user(_request):
        return user

    monkeypatch.setattr(oauth_server, "get_current_user_dual", _fake_current_user)
    monkeypatch.setattr(oauth_server, "_user_for_id", lambda uid: users_by_id[int(uid)])
    monkeypatch.setattr(
        oauth_server.RBACSQLService,
        "can_access_permission",
        staticmethod(lambda _uid, perm: bool(has_rbac_admin and perm == "RBAC_ADMIN")),
    )
    monkeypatch.setattr(oauth_server, "_insert_session_token", store.insert)
    monkeypatch.setattr(oauth_server, "_consume_session_token", store.consume)

    app = FastAPI()
    app.include_router(oauth_server.router)
    return TestClient(app)


def _headers() -> dict[str, str]:
    return {
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "erp-crm-enterprise-1.preview.emergentagent.com",
    }


def test_vscode_copilot_static_client_is_public_dedicated_and_separate_from_chatgpt():
    reg = oauth_server._client_registration(VSCODE_CLIENT_ID)
    assert reg["client_id"] == VSCODE_CLIENT_ID
    assert reg["token_endpoint_auth_method"] == "none"
    assert "client_secret" not in reg
    assert reg["redirect_uris"] == (VSCODE_LOOPBACK_URI, VSCODE_WEB_URI)

    chatgpt_id = oauth_server._register_client_id(
        redirect_uris=("https://chatgpt.com/connector_platform_oauth_redirect",),
        client_name="ChatGPT",
    )
    assert chatgpt_id != VSCODE_CLIENT_ID
    chatgpt_reg = oauth_server._client_registration(chatgpt_id)
    assert chatgpt_reg["redirect_uris"] == ("https://chatgpt.com/connector_platform_oauth_redirect",)
    with pytest.raises(OAuthValidationError, match="REDIRECT_URI_NOT_REGISTERED"):
        validate_redirect_uri(VSCODE_LOOPBACK_URI, chatgpt_reg["redirect_uris"])


def test_redirect_uri_exact_and_rfc8252_loopback_ports_without_wildcards():
    registered = (VSCODE_LOOPBACK_URI, VSCODE_WEB_URI)
    assert validate_redirect_uri(VSCODE_LOOPBACK_URI, registered) == VSCODE_LOOPBACK_URI
    assert validate_redirect_uri(VSCODE_WEB_URI, registered) == VSCODE_WEB_URI
    assert validate_redirect_uri(VSCODE_EPHEMERAL_URI, registered) == VSCODE_EPHEMERAL_URI

    invalid_candidates = [
        "http://127.0.0.1:*",
        "https://vscode.dev/*",
        "http://127.0.0.1",
        "http://127.0.0.1:0",
        "http://127.0.0.1:70000",
        "http://127.0.0.1:33418/extra",
        "http://127.0.0.1:54321/extra",
        "http://127.0.0.1:33418?next=https://evil.test",
        "http://127.0.0.1:33418#frag",
        "http://localhost:33418",
        "http://0.0.0.0:33418",
        "http://chatgpt.com/cb",
        "https://vscode.dev/redirect/extra",
        "https://vscode.dev:8443/redirect",
        "https://evil.example/redirect",
    ]
    for bad in invalid_candidates:
        with pytest.raises(OAuthValidationError):
            validate_redirect_uri(bad, registered)

    assert is_allowed_redirect_uri(VSCODE_LOOPBACK_URI)
    assert is_allowed_redirect_uri(VSCODE_WEB_URI)
    assert not is_allowed_redirect_uri("http://127.0.0.1:*")
    assert not is_allowed_redirect_uri("http://localhost:33418")
    assert not is_allowed_redirect_uri("http://chatgpt.com/cb")


@pytest.mark.parametrize("redirect_uri", [VSCODE_LOOPBACK_URI, VSCODE_EPHEMERAL_URI, VSCODE_WEB_URI])
def test_vscode_copilot_pkce_authorization_code_and_refresh_flow(monkeypatch: pytest.MonkeyPatch, redirect_uri: str):
    client = _build_client(monkeypatch, user=_superadmin_user())
    verifier, challenge = _pkce_pair()

    auth_get = client.get(
        "/api/mcp/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "scope": "worker:status worker:submit",
            "state": "st-vscode-1",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert auth_get.status_code == 200
    assert "VS Code Copilot MCP" in auth_get.text

    auth_post = client.post(
        "/api/mcp/oauth/authorize",
        data={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": redirect_uri,
            "scope": "worker:status worker:submit",
            "state": "st-vscode-1",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
            "decision": "approve",
        },
        headers=_headers(),
        follow_redirects=False,
    )
    assert auth_post.status_code == 302
    loc = urlsplit(auth_post.headers["location"])
    assert f"{loc.scheme}://{loc.netloc}{loc.path}" == redirect_uri
    code = parse_qs(loc.query)["code"][0]
    assert parse_qs(loc.query)["state"][0] == "st-vscode-1"

    token_resp = client.post(
        "/api/mcp/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": VSCODE_CLIENT_ID,
            "code": code,
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert token_resp.status_code == 200
    token_data = token_resp.json()
    assert token_data["token_type"] == "Bearer"
    assert set(token_data["scope"].split()) == {"worker:status", "worker:submit"}
    assert token_data["access_token"]
    assert token_data["refresh_token"]

    refresh_resp = client.post(
        "/api/mcp/oauth/token",
        data={
            "grant_type": "refresh_token",
            "client_id": VSCODE_CLIENT_ID,
            "refresh_token": token_data["refresh_token"],
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert refresh_resp.status_code == 200
    assert refresh_resp.json()["refresh_token"] != token_data["refresh_token"]


def test_token_exchange_rejects_loopback_port_switch_and_bad_pkce(monkeypatch: pytest.MonkeyPatch):
    client = _build_client(monkeypatch, user=_superadmin_user())
    verifier, challenge = _pkce_pair()

    auth_post = client.post(
        "/api/mcp/oauth/authorize",
        data={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_EPHEMERAL_URI,
            "scope": "worker:status",
            "state": "st-port-bind",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
            "decision": "approve",
        },
        headers=_headers(),
        follow_redirects=False,
    )
    assert auth_post.status_code == 302
    code = parse_qs(urlsplit(auth_post.headers["location"]).query)["code"][0]

    wrong_port = client.post(
        "/api/mcp/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": VSCODE_CLIENT_ID,
            "code": code,
            "redirect_uri": VSCODE_LOOPBACK_URI,
            "code_verifier": verifier,
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert wrong_port.status_code == 400
    assert wrong_port.json()["error"] == "invalid_grant"

    plain_pkce = client.get(
        "/api/mcp/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_LOOPBACK_URI,
            "scope": "worker:status",
            "code_challenge": verifier,
            "code_challenge_method": "plain",
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert plain_pkce.status_code == 400


def test_rbac_scope_enforcement_for_vscode_copilot_client(monkeypatch: pytest.MonkeyPatch):
    _verifier, challenge = _pkce_pair()

    non_superadmin = _build_client(monkeypatch, user=_rbac_admin_user(), has_rbac_admin=True)
    ok_status = non_superadmin.get(
        "/api/mcp/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_LOOPBACK_URI,
            "scope": "worker:status",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert ok_status.status_code == 200

    denied_submit = non_superadmin.get(
        "/api/mcp/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_LOOPBACK_URI,
            "scope": "worker:status worker:submit",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert denied_submit.status_code == 400
    assert "SCOPES_FORBIDDEN" in denied_submit.text

    no_rbac = _build_client(monkeypatch, user=_superadmin_user(), has_rbac_admin=False)
    denied_rbac = no_rbac.get(
        "/api/mcp/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_LOOPBACK_URI,
            "scope": "worker:status",
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert denied_rbac.status_code == 400
    assert "access_denied" in denied_rbac.text


def test_dynamic_client_registration_accepts_vscode_exact_redirects_and_rejects_unsafe(monkeypatch: pytest.MonkeyPatch):
    client = _build_client(monkeypatch, user=_superadmin_user())
    ok = client.post(
        "/api/mcp/oauth/register",
        json={
            "client_name": "Visual Studio Code",
            "redirect_uris": [VSCODE_LOOPBACK_URI, VSCODE_WEB_URI],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
        },
        headers=_headers(),
    )
    assert ok.status_code == 201
    body = ok.json()
    assert body["redirect_uris"] == [VSCODE_LOOPBACK_URI, VSCODE_WEB_URI]
    assert body["token_endpoint_auth_method"] == "none"

    for bad_uri in ["http://127.0.0.1:*", "http://localhost:33418", "http://chatgpt.com/cb"]:
        bad = client.post(
            "/api/mcp/oauth/register",
            json={
                "client_name": "Unsafe Client",
                "redirect_uris": [bad_uri],
                "token_endpoint_auth_method": "none",
            },
            headers=_headers(),
        )
        assert bad.status_code == 400
        assert bad.json()["error"] == "invalid_redirect_uri"


CODESERVER_ORIGIN = "https://vscode-example-preview.emergentagent.test"
CODESERVER_COMMIT = "9cc1033c190703416bbd5ec95d8f7db9f3edb63d"
CODESERVER_NONCE = "6b06129742a759ff8d99704f9bde5aa7"


def _codeserver_state(*, origin: str = CODESERVER_ORIGIN, uri_encoded_query: bool = True) -> str:
    base_query = (
        f"vscode-reqid=1&vscode-scheme=code-oss&vscode-authority=dynamicauthprovider"
        f"&vscode-path=%2Ferp-crm-enterprise-1.preview.emergentagent.com%2Fauthorize"
        f"&vscode-query=nonce%3D{CODESERVER_NONCE}"
    )
    if uri_encoded_query:
        encoded = (
            f"vscode-reqid%3D1%26vscode-scheme%3Dcode-oss%26vscode-authority%3Ddynamicauthprovider"
            f"%26vscode-path%3D%252Ferp-crm-enterprise-1.preview.emergentagent.com%252Fauthorize"
            f"%26vscode-query%3Dnonce%253D{CODESERVER_NONCE}"
        )
        return f"{origin}/stable-{CODESERVER_COMMIT}/callback?{encoded}"
    return f"{origin}/stable-{CODESERVER_COMMIT}/callback?{base_query}"


def _extract_tx(html_body: str) -> str:
    match = re.search(r'<input type="hidden" name="tx" value="([^"]+)">', html_body)
    assert match is not None, "Expected signed tx hidden input in consent form"
    return match.group(1)


def _simulate_codeserver_callback_html(location: str) -> str:
    """Mirror code-server callback.html + waitForAuthorizationCode regex /[?&]code=([^&]+)/."""
    parts = urlsplit(location)
    params = list(parse_qsl(parts.query, keep_blank_values=True))
    param_map = dict(params)
    vscode_query = param_map["vscode-query"]
    kept = [
        (k, v)
        for k, v in params
        if k not in {"vscode-reqid", "vscode-scheme", "vscode-authority", "vscode-path", "vscode-query", "vscode-fragment"}
    ]
    # JS URLSearchParams.set updates existing key in place (preserving order).
    for ok_key, ok_val in parse_qsl(vscode_query, keep_blank_values=True):
        replaced = False
        for idx, (k, _v) in enumerate(kept):
            if k == ok_key:
                kept[idx] = (ok_key, ok_val)
                replaced = True
                break
        if not replaced:
            kept.append((ok_key, ok_val))
    result_query = urlencode(kept)
    match = re.search(r"[?&]code=([^&]+)", result_query)
    assert match is not None, f"code-server regex failed on query: {result_query}"
    return unquote(match.group(1))


def test_codeserver_callback_origins_config_is_strict_and_fails_closed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("EDARSAHUB_MCP_VSCODE_CALLBACK_ORIGINS", raising=False)
    assert load_vscode_callback_origins() == ()

    for bad_raw in [
        "",
        "   ",
        "http://vscode-example.test",
        "https://*.preview.emergentagent.com",
        "https://vscode-example.test/callback",
        "https://vscode-example.test?x=1",
        "https://vscode-example.test#frag",
        "https://user:pass@vscode-example.test",
        "https://vscode-example.test/",
        "https://vscode-example.test,https://*.evil.test",
        "https://vscode-example.test,,https://other.test",
        "https://vscode%2eexample.test",
    ]:
        monkeypatch.setenv("EDARSAHUB_MCP_VSCODE_CALLBACK_ORIGINS", bad_raw)
        assert load_vscode_callback_origins() == (), f"Expected fail-closed for {bad_raw!r}"

    monkeypatch.setenv("EDARSAHUB_MCP_VSCODE_CALLBACK_ORIGINS", CODESERVER_ORIGIN)
    assert load_vscode_callback_origins() == (CODESERVER_ORIGIN,)
    assert parse_strict_https_origins([CODESERVER_ORIGIN]) == (CODESERVER_ORIGIN,)


@pytest.mark.parametrize("uri_encoded_query", [True, False])
def test_codeserver_callback_e2e_tx_bound_pkce_nonce_and_code_replay_rejected(
    monkeypatch: pytest.MonkeyPatch,
    uri_encoded_query: bool,
):
    monkeypatch.setenv("EDARSAHUB_MCP_VSCODE_CALLBACK_ORIGINS", CODESERVER_ORIGIN)
    client = _build_client(monkeypatch, user=_superadmin_user())
    verifier, challenge = _pkce_pair()
    state = _codeserver_state(uri_encoded_query=uri_encoded_query)

    auth_get = client.get(
        "/api/mcp/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_WEB_URI,
            "scope": "worker:status worker:submit",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert auth_get.status_code == 200
    tx_token = _extract_tx(auth_get.text)

    auth_post = client.post(
        "/api/mcp/oauth/authorize",
        data={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_WEB_URI,
            "scope": "worker:status worker:submit",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
            "tx": tx_token,
            "decision": "approve",
        },
        headers=_headers(),
        follow_redirects=False,
    )
    assert auth_post.status_code == 302
    location = auth_post.headers["location"]
    loc_parts = urlsplit(location)
    assert f"{loc_parts.scheme}://{loc_parts.netloc}" == CODESERVER_ORIGIN
    assert loc_parts.path == f"/stable-{CODESERVER_COMMIT}/callback"
    code = _simulate_codeserver_callback_html(location)

    # Token exchange keeps exact registered redirect_uri contract (https://vscode.dev/redirect) + PKCE S256
    token_resp = client.post(
        "/api/mcp/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": VSCODE_CLIENT_ID,
            "code": code,
            "redirect_uri": VSCODE_WEB_URI,
            "code_verifier": verifier,
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert token_resp.status_code == 200
    assert set(token_resp.json()["scope"].split()) == {"worker:status", "worker:submit"}

    # Code replay / reuse MUST fail closed (single-use consumption in dbo.Sesiones)
    replay_resp = client.post(
        "/api/mcp/oauth/token",
        data={
            "grant_type": "authorization_code",
            "client_id": VSCODE_CLIENT_ID,
            "code": code,
            "redirect_uri": VSCODE_WEB_URI,
            "code_verifier": verifier,
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert replay_resp.status_code == 400
    assert replay_resp.json()["error"] == "invalid_grant"


def test_codeserver_callback_fails_closed_without_config_or_valid_tx(monkeypatch: pytest.MonkeyPatch):
    verifier, challenge = _pkce_pair()
    state = _codeserver_state()

    # 1) Unconfigured origin -> fail closed (never redirects to code-server origin)
    monkeypatch.delenv("EDARSAHUB_MCP_VSCODE_CALLBACK_ORIGINS", raising=False)
    client = _build_client(monkeypatch, user=_superadmin_user())
    auth_get = client.get(
        "/api/mcp/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_WEB_URI,
            "scope": "worker:status",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    assert auth_get.status_code == 200
    tx_unconfigured = _extract_tx(auth_get.text)
    auth_post = client.post(
        "/api/mcp/oauth/authorize",
        data={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_WEB_URI,
            "scope": "worker:status",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
            "tx": tx_unconfigured,
            "decision": "approve",
        },
        headers=_headers(),
        follow_redirects=False,
    )
    assert auth_post.status_code == 302
    assert auth_post.headers["location"].startswith(VSCODE_WEB_URI + "?")

    # 2) Configured origin but missing/tampered/mismatched tx -> 400 invalid_grant
    monkeypatch.setenv("EDARSAHUB_MCP_VSCODE_CALLBACK_ORIGINS", CODESERVER_ORIGIN)
    missing_tx = client.post(
        "/api/mcp/oauth/authorize",
        data={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_WEB_URI,
            "scope": "worker:status",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
            "decision": "approve",
        },
        headers=_headers(),
        follow_redirects=False,
    )
    assert missing_tx.status_code == 400
    assert missing_tx.json()["error"] == "invalid_grant"

    # Tampered state between GET and POST MUST fail closed
    good_get = client.get(
        "/api/mcp/oauth/authorize",
        params={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_WEB_URI,
            "scope": "worker:status",
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
        },
        headers=_headers(),
    )
    good_tx = _extract_tx(good_get.text)
    other_state = state.replace(CODESERVER_NONCE, "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    tampered_state = client.post(
        "/api/mcp/oauth/authorize",
        data={
            "response_type": "code",
            "client_id": VSCODE_CLIENT_ID,
            "redirect_uri": VSCODE_WEB_URI,
            "scope": "worker:status",
            "state": other_state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": EMERGENT_RESOURCE,
            "tx": good_tx,
            "decision": "approve",
        },
        headers=_headers(),
        follow_redirects=False,
    )
    assert tampered_state.status_code == 400
    assert tampered_state.json()["error"] == "invalid_grant"

    # Verify unused verifier isn't flagged
    assert len(verifier) >= 43


def test_codeserver_callback_blocks_malicious_redirects_duplicates_and_multi_encoding(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("EDARSAHUB_MCP_VSCODE_CALLBACK_ORIGINS", CODESERVER_ORIGIN)
    client = _build_client(monkeypatch, user=_superadmin_user())
    _verifier, challenge = _pkce_pair()

    # 1) Malicious/spoofed domains NEVER receive a direct redirect
    for evil_origin in [
        "https://evil.example",
        CODESERVER_ORIGIN + ".evil.example",
        "http://vscode-example-preview.emergentagent.test",
    ]:
        evil_state = _codeserver_state(origin=evil_origin)
        resp_get = client.get(
            "/api/mcp/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": VSCODE_CLIENT_ID,
                "redirect_uri": VSCODE_WEB_URI,
                "scope": "worker:status",
                "state": evil_state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": EMERGENT_RESOURCE,
            },
            headers=_headers(),
        )
        assert resp_get.status_code == 200
        tx = _extract_tx(resp_get.text)
        resp_post = client.post(
            "/api/mcp/oauth/authorize",
            data={
                "response_type": "code",
                "client_id": VSCODE_CLIENT_ID,
                "redirect_uri": VSCODE_WEB_URI,
                "scope": "worker:status",
                "state": evil_state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": EMERGENT_RESOURCE,
                "tx": tx,
                "decision": "approve",
            },
            headers=_headers(),
            follow_redirects=False,
        )
        assert resp_post.status_code == 302
        assert resp_post.headers["location"].startswith(VSCODE_WEB_URI + "?")
        assert not resp_post.headers["location"].startswith(evil_origin)

    # 2) Tampered states targeting the configured origin MUST fail closed with 400
    bad_states = [
        # Wrong/traversal path
        f"{CODESERVER_ORIGIN}/stable-{CODESERVER_COMMIT}/../callback?vscode-reqid=1",
        f"{CODESERVER_ORIGIN}/evil/callback?vscode-reqid=1",
        # Duplicate parameter inside state query
        _codeserver_state(uri_encoded_query=False) + "&vscode-reqid=2",
        # Extra injected code parameter
        _codeserver_state(uri_encoded_query=False) + "&code=injected",
        # Duplicate nonce inside vscode-query
        (
            f"{CODESERVER_ORIGIN}/stable-{CODESERVER_COMMIT}/callback"
            f"?vscode-reqid=1&vscode-scheme=code-oss&vscode-authority=dynamicauthprovider"
            f"&vscode-path=%2Ferp-crm-enterprise-1.preview.emergentagent.com%2Fauthorize"
            f"&vscode-query=nonce%3D{CODESERVER_NONCE}%26nonce%3Dbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        ),
        # Double/multiple encoding in vscode-path
        (
            f"{CODESERVER_ORIGIN}/stable-{CODESERVER_COMMIT}/callback"
            f"?vscode-reqid=1&vscode-scheme=code-oss&vscode-authority=dynamicauthprovider"
            f"&vscode-path=%252Ferp-crm-enterprise-1.preview.emergentagent.com%252Fauthorize"
            f"&vscode-query=nonce%3D{CODESERVER_NONCE}"
        ),
        # Triple encoding on URI.toString() form
        (
            f"{CODESERVER_ORIGIN}/stable-{CODESERVER_COMMIT}/callback"
            f"?vscode-reqid%3D1%26vscode-scheme%3Dcode-oss%26vscode-authority%3Ddynamicauthprovider"
            f"%26vscode-path%3D%25252Ferp-crm-enterprise-1.preview.emergentagent.com%25252Fauthorize"
            f"%26vscode-query%3Dnonce%253D{CODESERVER_NONCE}"
        ),
        # Wrong authority / wrong server host in vscode-path
        (
            f"{CODESERVER_ORIGIN}/stable-{CODESERVER_COMMIT}/callback"
            f"?vscode-reqid=1&vscode-scheme=code-oss&vscode-authority=evilprovider"
            f"&vscode-path=%2Ferp-crm-enterprise-1.preview.emergentagent.com%2Fauthorize"
            f"&vscode-query=nonce%3D{CODESERVER_NONCE}"
        ),
        (
            f"{CODESERVER_ORIGIN}/stable-{CODESERVER_COMMIT}/callback"
            f"?vscode-reqid=1&vscode-scheme=code-oss&vscode-authority=dynamicauthprovider"
            f"&vscode-path=%2Fother-host.example%2Fauthorize"
            f"&vscode-query=nonce%3D{CODESERVER_NONCE}"
        ),
        # Fragment present
        _codeserver_state(uri_encoded_query=False) + "#frag",
    ]
    for bad_state in bad_states:
        bad_get = client.get(
            "/api/mcp/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": VSCODE_CLIENT_ID,
                "redirect_uri": VSCODE_WEB_URI,
                "scope": "worker:status",
                "state": bad_state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": EMERGENT_RESOURCE,
            },
            headers=_headers(),
        )
        assert bad_get.status_code == 400, f"Expected 400 for tampered state: {bad_state}"

    # 3) Duplicate top-level HTTP query parameters MUST fail closed with 400
    dup_qs = (
        f"response_type=code&client_id={VSCODE_CLIENT_ID}"
        f"&redirect_uri={VSCODE_WEB_URI}&scope=worker:status"
        f"&state=one&state=two"
        f"&code_challenge={challenge}&code_challenge_method=S256"
        f"&resource={EMERGENT_RESOURCE}"
    )
    dup_resp = client.get(f"/api/mcp/oauth/authorize?{dup_qs}", headers=_headers())
    assert dup_resp.status_code == 400
