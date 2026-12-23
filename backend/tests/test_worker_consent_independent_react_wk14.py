"""WK14 Stream 2: React-independent backend HTML human consent login & review tests (HO-WORKERCONTROLP-WORKERMCP-FB220BB9F70A90E5)."""
from __future__ import annotations

import hashlib
import os
import subprocess
import sys
from pathlib import Path

for _k, _v in {
    "EDARSAHUB_SQL_HOST": "127.0.0.1",
    "EDARSAHUB_SQL_PORT": "1433",
    "EDARSAHUB_SQL_DATABASE": "EDARSAHUB_HERMETIC_TEST",
    "EDARSAHUB_SQL_USER": "hermetic_ro",
    "EDARSAHUB_SQL_PASSWORD": "hermetic_not_used_in_unit_tests",
    "JWT_SECRET": "hermetic_unit_test_jwt_signing_material_only",
    "SERVER_SECRET_KEY": "hermetic_unit_test_server_key_only",
}.items():
    os.environ.setdefault(_k, _v)

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "tools" / "mirror_sync"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from modules.worker_mcp import oauth_server
from tools.mirror_sync import worker_lifecycle_recovery as lr


def _init_repo_and_consent(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-b", "Edarsahub_Desarrollo"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@edarsa.com.mx"], check=True)
    target = repo / "backend/modules/demo_consent.py"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("X = 1\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-m", "init"], check=True, capture_output=True)
    head = subprocess.check_output(["git", "-C", str(repo), "rev-parse", "HEAD"], text=True).strip()
    sha = hashlib.sha256(target.read_bytes()).hexdigest()

    qroot = repo / ".git" / "universal-worker-queue"
    for sub in ("maintenance/consent_requests", "maintenance/approvals", "maintenance/authorizations"):
        (qroot / sub).mkdir(parents=True, exist_ok=True)

    actor = {
        "id": "uuid-user-8",
        "usuario_id": 8,
        "_sql_usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role": "SuperAdministrador",
        "role_code": "SUPERADMIN",
        "active": True,
        "permissions": ["RBAC_ADMIN", "worker:status", "worker:submit"],
        "scopes": ["worker:status", "worker:submit"],
        "auth_source": "SQL_CANONICAL_RBAC",
        "identity_verified": True,
        "_session_id": "sess-wk14-react-free-1",
    }
    req = {
        "bounded_context": "WORKER_MCP",
        "objective": "WK14 prueba consentimiento independiente sin React",
        "production_allowed": False,
        "constraints": {
            "gate_id": "WK14-CONSENT-INDEPENDENT-TEST-1",
            "authorization_id": "GO-WK14-CONSENT-INDEPENDENT-TEST-1",
            "allowed_paths": ["backend/modules/demo_consent.py"],
            "source_sha256": {"backend/modules/demo_consent.py": sha},
            "base_head_sha": head,
            "authorized_operations": ["replace_text"],
            "verification_tests": ["backend/tests/test_worker_consent_independent_react_wk14.py"],
            "rollback_plan": "Revertir commit de prueba en Edarsahub_Desarrollo",
            "ttl_hours": 4,
            "consent_ttl_minutes": 30,
        },
    }
    created = lr.create_human_consent_request(
        req,
        current_user=actor,
        state_root=qroot,
        repo_root=repo,
        identity_resolver=lambda email: actor,
        public_origin="https://preview.edarsahub.test",
    )
    return repo, qroot, actor, created


def _make_app() -> TestClient:
    app = FastAPI()
    app.include_router(oauth_server.router)
    return TestClient(app, base_url="https://testserver")


def test_unauthenticated_consent_get_renders_react_independent_html_login_form(monkeypatch: pytest.MonkeyPatch):
    async def _deny_unauth(request):
        raise HTTPException(status_code=401, detail="Not authenticated")

    monkeypatch.setattr(oauth_server, "get_current_user_dual", _deny_unauth)
    client = _make_app()
    resp = client.get("/api/mcp/oauth/consent/CONSENT-DEMO-123", headers={"accept": "text/html"})
    assert resp.status_code == 200
    assert '<form method="post" action="/api/mcp/oauth/consent/CONSENT-DEMO-123/login"' in resp.text
    assert 'name="email"' in resp.text
    assert 'name="password"' in resp.text
    assert "no aprueba" in resp.text.lower()
    assert resp.headers.get("cache-control") == "no-store"


def test_independent_login_sets_httponly_cookie_without_autoapproval_and_allows_explicit_approve_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    repo, qroot, actor, created = _init_repo_and_consent(tmp_path)
    cid = created["consent_request_id"]

    # Patch AuthService.login_user, create_session, and _require_worker_permission hermetically
    from modules.auth import service as auth_service_mod
    from core import refresh_tokens as rt_mod

    async def _fake_login(email: str, password: str):
        if email.lower() == "ricardo@edarsa.com.mx" and password == "CorrectPass!1":
            return {"user": dict(actor)}
        raise HTTPException(status_code=401, detail="Credenciales invalidas")

    async def _fake_create_session(**kwargs):
        return {"session_id": "sess-wk14-react-free-1"}

    monkeypatch.setattr(auth_service_mod, "login_user", _fake_login)
    monkeypatch.setattr(rt_mod, "create_session", _fake_create_session)
    monkeypatch.setattr(oauth_server, "_require_worker_permission", lambda uid: None)

    # Also route consent state to tmp_path qroot/repo
    orig_load = lr.load_human_consent_request_for_review
    orig_record = lr.record_human_consent_decision
    monkeypatch.setattr(
        lr,
        "load_human_consent_request_for_review",
        lambda req_id, **kw: orig_load(req_id, state_root=qroot, repo_root=repo, **kw),
    )
    monkeypatch.setattr(
        lr,
        "record_human_consent_decision",
        lambda req_id, **kw: orig_record(req_id, state_root=qroot, repo_root=repo, **kw),
    )

    # Authenticate strictly from the issued edarsa_access_token cookie
    async def _cookie_auth(request):
        tok = request.cookies.get("edarsa_access_token")
        if not tok:
            raise HTTPException(status_code=401, detail="missing cookie")
        claims = oauth_server.verify_token(tok)
        if not claims:
            raise HTTPException(status_code=401, detail="invalid cookie")
        return {**actor, "_session_id": claims.get("sid")}

    monkeypatch.setattr(oauth_server, "get_current_user_dual", _cookie_auth)

    client = _make_app()

    # 1) Wrong password fails closed (401, no cookie)
    bad = client.post(
        f"/api/mcp/oauth/consent/{cid}/login",
        data={"email": "ricardo@edarsa.com.mx", "password": "wrong"},
        follow_redirects=False,
    )
    assert bad.status_code == 401
    assert "edarsa_access_token" not in bad.cookies

    # 2) Valid login sets HttpOnly cookie and redirects 303 to review page WITHOUT approving!
    ok_login = client.post(
        f"/api/mcp/oauth/consent/{cid}/login",
        data={"email": "ricardo@edarsa.com.mx", "password": "CorrectPass!1"},
        follow_redirects=False,
    )
    assert ok_login.status_code == 303
    assert ok_login.headers["location"] == f"/api/mcp/oauth/consent/{cid}"
    assert "edarsa_access_token" in ok_login.cookies
    # Confirm status is STILL PENDING_HUMAN_CONSENT (zero auto-approval)
    status_before = lr.inspect_human_consent_request(cid, current_user=actor, state_root=qroot)
    assert status_before["status"] == "PENDING_HUMAN_CONSENT"

    # 3) Review page renders full scope with cookie (no React needed)
    review = client.get(f"/api/mcp/oauth/consent/{cid}", headers={"accept": "application/json"})
    assert review.status_code == 200
    rdata = review.json()
    assert rdata["status"] == "PENDING_HUMAN_CONSENT"
    assert rdata["challenge_token"]

    # 4) Explicit human approve works once; idempotent replay returns same approval_id without issuing a new one,
    #    conflicting decision (deny after approve) is rejected 409, and production_allowed=true is rejected 403!
    approve = client.post(
        f"/api/mcp/oauth/consent/{cid}",
        data={
            "decision": "approve",
            "confirm_scope_digest": rdata["scope_digest"],
            "challenge_token": rdata["challenge_token"],
        },
        headers={"accept": "application/json"},
    )
    assert approve.status_code == 200
    assert approve.json()["status"] == "APPROVED"
    first_approval_id = approve.json()["approval_id"]

    replay_same = client.post(
        f"/api/mcp/oauth/consent/{cid}",
        data={
            "decision": "approve",
            "confirm_scope_digest": rdata["scope_digest"],
            "challenge_token": rdata["challenge_token"],
        },
        headers={"accept": "application/json"},
    )
    assert replay_same.status_code in {200, 409}
    if replay_same.status_code == 200:
        assert replay_same.json()["approval_id"] == first_approval_id

    conflict_deny = client.post(
        f"/api/mcp/oauth/consent/{cid}",
        data={
            "decision": "deny",
            "confirm_scope_digest": rdata["scope_digest"],
            "challenge_token": rdata["challenge_token"],
        },
        headers={"accept": "application/json"},
    )
    assert conflict_deny.status_code == 409

    prod_attempt = client.post(
        f"/api/mcp/oauth/consent/{cid}",
        data={
            "decision": "approve",
            "confirm_scope_digest": rdata["scope_digest"],
            "challenge_token": rdata["challenge_token"],
            "production_allowed": "true",
        },
        headers={"accept": "application/json"},
    )
    assert prod_attempt.status_code == 403
    assert prod_attempt.json()["error"] == "PRODUCTION_AUTHORIZATION_FORBIDDEN"


def test_independent_login_rejects_non_superadmin_and_cross_origin(monkeypatch: pytest.MonkeyPatch):
    from modules.auth import service as auth_service_mod

    low_user = {
        "id": "uuid-user-99",
        "usuario_id": 99,
        "email": "operador@edarsa.com.mx",
        "role": "Operador",
        "role_code": "OPERADOR",
        "active": True,
    }

    async def _fake_login(email: str, password: str):
        return {"user": dict(low_user)}

    monkeypatch.setattr(auth_service_mod, "login_user", _fake_login)
    monkeypatch.setattr(
        oauth_server,
        "_require_worker_permission",
        lambda uid: (_ for _ in ()).throw(oauth_server.OAuthServerError("RBAC_DENIED", status_code=403)),
    )

    client = _make_app()
    # Cross-origin POST rejected 403 fail-closed
    xo = client.post(
        "/api/mcp/oauth/consent/CONSENT-DEMO-1/login",
        data={"email": "operador@edarsa.com.mx", "password": "x"},
        headers={"origin": "https://evil.example.com", "accept": "application/json"},
    )
    assert xo.status_code == 403
    assert xo.json()["error"] == "CONSENT_LOGIN_ORIGIN_MISMATCH"

    # Non-RBAC_ADMIN rejected 403 fail-closed and gets no cookie
    denied = client.post(
        "/api/mcp/oauth/consent/CONSENT-DEMO-1/login",
        data={"email": "operador@edarsa.com.mx", "password": "x"},
        headers={"accept": "application/json"},
    )
    assert denied.status_code == 403
    assert "edarsa_access_token" not in denied.cookies
