"""The actual consent screen must disclose every SQL permission before approval."""
from __future__ import annotations

import ast
import asyncio
import copy
import html
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from fastapi.responses import HTMLResponse, JSONResponse
from .test_worker_gate19_sql_authorization import (
    SESSION_ID, create_sql_consent, sql_authorization_env,
)


SOURCE = Path(__file__).resolve().parents[1] / "modules/worker_mcp/oauth_server.py"
SCOPE = {
    "migration_path": "backend/database/migrations/fixture_forward.sql",
    "migration_sha256": "a" * 64,
    "rollback_path": "backend/database/migrations/fixture_rollback.sql",
    "rollback_sha256": "b" * 64,
    "preflight_audit_profile": "EXAMPLE_PRECHECK",
    "post_audit_profile": "EXAMPLE_POSTCHECK",
    "writer_policy": "DEDICATED_ONLY",
    "environment": "Development",
}


def _actual_functions(*names):
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"), filename=str(SOURCE))
    bodies = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in names:
            node.decorator_list = []
            bodies.append(node)
    assert {node.name for node in bodies} == set(names)
    ns = {"html": html, "Request": object, "HTTPException": HTTPException,
          "HTMLResponse": HTMLResponse, "JSONResponse": JSONResponse}
    exec(compile(ast.Module(body=bodies, type_ignores=[]), str(SOURCE), "exec"), ns)
    return ns


@pytest.mark.parametrize("authorization_class", ["SQL_MIGRATION_DEVELOPMENT", " sql_migration_development "])
def test_sql_review_discloses_exact_migration_rollback_audits_and_writer(authorization_class):
    render = _actual_functions("_render_sql_migration_scope_review_html")["_render_sql_migration_scope_review_html"]
    result = render({"authorization_class": authorization_class, "sql_migration_scope": SCOPE})
    for value in SCOPE.values():
        assert f"<code>{html.escape(value, quote=True)}</code>" in result
    assert "permiso autoriza ejecutar solamente" in result
    assert "HRLectura" in result
    assert "Su ejecucion requiere otra autorizacion" in result
    assert "no se ejecuta automaticamente" in result


def test_sql_review_escapes_untrusted_values_and_keeps_other_classes_separate():
    render = _actual_functions("_render_sql_migration_scope_review_html")["_render_sql_migration_scope_review_html"]
    scope = {**SCOPE, "preflight_audit_profile": '<script>alert("scope")</script>'}
    result = render({"authorization_class": "SQL_MIGRATION_DEVELOPMENT", "sql_migration_scope": scope})
    assert "<script>" not in result
    assert "&lt;script&gt;" in result
    for cls in ("DEVELOPMENT_MUTATION", "ADMINISTRATIVE_MUTATION"):
        assert render({"authorization_class": cls, "sql_migration_scope": SCOPE}) == ""


def test_pending_real_sql_consent_page_shows_signed_scope_before_approval(sql_authorization_env):  # noqa: F811
    env = sql_authorization_env
    consent = create_sql_consent(env)
    ns = _actual_functions(
        "_hidden", "_render_sql_migration_scope_review_html", "_render_gate_package_review_html",
        "_render_administrative_scope_review_html", "_wants_json_response", "oauth_gate_consent_review",
    )
    async def current_user(request):
        return env["actor"]
    ns.update({"get_current_user_dual": current_user,
               "_require_interactive_human_consent_actor": lambda request, user: (user, SESSION_ID)})
    response = asyncio.run(ns["oauth_gate_consent_review"](
        consent["consent_request_id"], SimpleNamespace(headers={"accept": "text/html"}),
    ))
    rendered = response.body.decode("utf-8")
    assert response.status_code == 200
    assert consent["scope_digest"] in rendered
    for value in env["scope"].values():
        assert f"<code>{html.escape(value, quote=True)}</code>" in rendered
    assert 'value="approve"' in rendered
    assert not env["auth_path"].exists()


@pytest.mark.parametrize("missing", list(SCOPE))
@pytest.mark.parametrize("authorization_class", ["SQL_MIGRATION_DEVELOPMENT", " sql_migration_development "])
def test_incomplete_sql_scope_never_offers_approval(monkeypatch, missing, authorization_class):
    from tools.mirror_sync import worker_lifecycle_recovery as lifecycle
    ns = _actual_functions("_render_sql_migration_scope_review_html", "_wants_json_response", "oauth_gate_consent_review")
    scope = copy.deepcopy(SCOPE)
    del scope[missing]
    review = {
        "authorization_class": authorization_class, "sql_migration_scope": scope,
        "consent_request_id": "CONSENT-ISOLATED-UI", "gate_id": "ISOLATED-UI",
        "authorization_id": "GO-ISOLATED-UI", "domain": "TEST_DOMAIN",
        "actor_email": "test@example.test", "sql_usuario_id": 8,
        "objective": "Revisar alcance SQL exacto de una prueba aislada.",
        "base_head_sha": "c" * 40, "scope_digest": "d" * 64,
        "authorized_operations": ["SQL_MIGRATION_DEVELOPMENT"],
        "allowed_paths": [], "source_sha256": {}, "verification_tests": [],
        "rollback_plan": "No ejecutar rollback automaticamente.", "ttl_hours": 1,
        "status": "PENDING_HUMAN_CONSENT", "live_scope_valid": True,
        "challenge_token": "isolated-test-challenge-not-a-real-token",
    }
    async def current_user(request):
        return {"email": "test@example.test"}
    ns.update({"get_current_user_dual": current_user,
               "_require_interactive_human_consent_actor": lambda request, user: (user, "isolated-session"),
               "_render_gate_package_review_html": lambda review: "",
               "_render_administrative_scope_review_html": lambda review: ""})
    monkeypatch.setattr(lifecycle, "load_human_consent_request_for_review", lambda *args, **kwargs: review)
    response = asyncio.run(ns["oauth_gate_consent_review"]("CONSENT-ISOLATED-UI", SimpleNamespace(headers={"accept": "text/html"})))
    rendered = response.body.decode("utf-8")
    assert "Alcance SQL incompleto" in rendered
    assert 'value="approve"' not in rendered
