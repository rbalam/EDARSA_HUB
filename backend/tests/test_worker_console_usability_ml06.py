"""Pruebas unitarias y de contrato ML-06: Usabilidad y Accesibilidad para Worker Console y Centro de Control.

Verifica de forma hermética (sin SQL vivo ni red) y 100% READ_ONLY:
1. Listado sanitizado de autorizaciones humanas pendientes (sin filtrar secretos/firmas/nonces/hashes).
2. Estado de parada operativa y pausa de sincronización (`STOP` / `MIRROR_STOP` / `SYNC_PAUSE` / `automation_state.json`).
3. Explicación en español claro de bloqueos técnicos (`explain_blocker_plain_es` + `interpret_result`).
4. Endpoint READ_ONLY `GET /api/worker/console/operator-overview` con RBAC fail-closed y alcance por dominio.
5. Compatibilidad hacia atrás de `get_worker_self_healing_snapshot` + desglose de lecciones del Knowledge Loop.
6. Contratos estáticos de usabilidad/accesibilidad en `WorkerConsole.jsx`, `CentroControl.jsx` y `useCentroControlData.js`.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

os.environ.setdefault("JWT_SECRET", "test-ml06-usability-jwt-secret-only-unit-tests-1234567890")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test-placeholder")

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
TOOLS = ROOT / "tools" / "mirror_sync"
for p in (str(ROOT), str(BACKEND), str(TOOLS)):
    if p not in sys.path:
        sys.path.insert(0, p)

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from modules.worker_console import contract as C  # noqa: E402
from modules.worker_console import routes as R  # noqa: E402


def _make_client() -> TestClient:
    app = FastAPI()
    app.include_router(R.router, prefix="/api")
    return TestClient(app)


def test_list_pending_human_authorizations_sanitizes_and_filters_expired(tmp_path):
    qroot = tmp_path / ".git" / "universal-worker-queue"
    consent_dir = qroot / "maintenance" / "consent_requests"
    consent_dir.mkdir(parents=True, exist_ok=True)

    now = datetime(2026, 12, 15, 12, 0, 0, tzinfo=timezone.utc)
    future_iso = (now + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%SZ")
    past_iso = (now - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ")

    # 1. Valid non-expired PENDING_HUMAN_CONSENT containing sensitive fields that MUST be redacted
    secret_signature = "SUPER_SECRET_HMAC_SIGNATURE_DO_NOT_LEAK_998877"
    secret_nonce = "NONCE_SECRET_XYZ_112233"
    secret_session_hash = "SESSION_HASH_AABBCCDD_445566"
    secret_challenge = "CHALLENGE_TOKEN_SECRET_778899"
    (consent_dir / "CR-VALID-001.json").write_text(
        json.dumps({
            "schema": "edarsahub.gate-human-consent-request.v1",
            "consent_request_id": "CR-VALID-001",
            "gate_id": "GATE-FIN-01",
            "authorization_id": "AUTH-FIN-01",
            "authorization_class": "DEVELOPMENT_MUTATION",
            "domain": "FINANZAS",
            "objective": "Ajuste controlado en conciliación CxP de Desarrollo",
            "status": "PENDING_HUMAN_CONSENT",
            "created_at_utc": "2026-12-15T11:30:00Z",
            "expires_at_utc": future_iso,
            "production_allowed": False,
            "signature": secret_signature,
            "hmac_signature": secret_signature,
            "nonce": secret_nonce,
            "challenge_token": secret_challenge,
            "approved_session_id_hash": secret_session_hash,
            "session_hash": secret_session_hash,
            "consent_attestation": {"token": secret_signature, "nonce": secret_nonce},
        }),
        encoding="utf-8",
    )

    # 2. Valid non-expired PENDING_HUMAN_APPROVAL
    (consent_dir / "CR-VALID-002.json").write_text(
        json.dumps({
            "consent_request_id": "CR-VALID-002",
            "gate_id": "GATE-COM-02",
            "domain": "COMERCIAL",
            "objective": "Actualizar tablero comercial en Desarrollo",
            "status": "PENDING_HUMAN_APPROVAL",
            "expires_at_utc": (now + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "production_allowed": False,
        }),
        encoding="utf-8",
    )

    # 3. Expired pending request -> excluded
    (consent_dir / "CR-EXPIRED-003.json").write_text(
        json.dumps({
            "consent_request_id": "CR-EXPIRED-003",
            "gate_id": "GATE-OLD-03",
            "domain": "RH",
            "objective": "Solicitud vencida",
            "status": "PENDING_HUMAN_CONSENT",
            "expires_at_utc": past_iso,
            "production_allowed": False,
        }),
        encoding="utf-8",
    )

    # 4. Already APPROVED -> excluded
    (consent_dir / "CR-APPROVED-004.json").write_text(
        json.dumps({
            "consent_request_id": "CR-APPROVED-004",
            "gate_id": "GATE-APP-04",
            "domain": "RH",
            "objective": "Ya aprobada",
            "status": "APPROVED",
            "expires_at_utc": future_iso,
            "production_allowed": False,
        }),
        encoding="utf-8",
    )

    # 5. Production-allowed forbidden -> excluded fail-closed
    (consent_dir / "CR-PROD-005.json").write_text(
        json.dumps({
            "consent_request_id": "CR-PROD-005",
            "gate_id": "GATE-PROD-05",
            "domain": "FINANZAS",
            "objective": "No debe aparecer nunca",
            "status": "PENDING_HUMAN_CONSENT",
            "expires_at_utc": future_iso,
            "production_allowed": True,
        }),
        encoding="utf-8",
    )

    items = C.list_pending_human_authorizations(qroot, now_utc=now)
    assert [it["consent_request_id"] for it in items] == ["CR-VALID-002", "CR-VALID-001"]

    first = items[1]
    assert first["gate_id"] == "GATE-FIN-01"
    assert first["domain"] == "FINANZAS"
    assert first["objective"] == "Ajuste controlado en conciliación CxP de Desarrollo"
    assert first["expires_at_utc"] == future_iso
    assert first["approval_path"] == "/api/mcp/oauth/consent/CR-VALID-001"
    assert first["human_action_required"] is True
    assert first["production_allowed"] is False
    assert first["production_touched"] is False

    # Strict secret-redaction verification
    serialized = json.dumps(items)
    for forbidden_val in (secret_signature, secret_nonce, secret_session_hash, secret_challenge):
        assert forbidden_val not in serialized
    for forbidden_key in (
        "signature",
        "hmac_signature",
        "nonce",
        "challenge_token",
        "approved_session_id_hash",
        "session_hash",
        "consent_attestation",
    ):
        assert forbidden_key not in first


def test_get_operational_stop_status_reports_running_paused_stopped_and_automation(tmp_path):
    qroot = tmp_path / ".git" / "universal-worker-queue"
    (qroot / "maintenance").mkdir(parents=True, exist_ok=True)
    (tmp_path / ".git" / "mirror-sync").mkdir(parents=True, exist_ok=True)

    # 1. Default RUNNING state
    st0 = C.get_operational_stop_status(repo_root=tmp_path, state_root=qroot)
    assert st0["operational_state"] == "RUNNING"
    assert st0["mirror_stop_active"] is False
    assert st0["sync_pause_active"] is False
    assert st0["emergency_stop_available"] is True
    assert st0["read_only_console"] is True
    assert st0["production_touched"] is False
    assert "solo lectura" in st0["human_guidance_es"].lower()

    # 2. SYNC_PAUSE marker active
    pause_file = tmp_path / ".git" / "EDARSAHUB_SYNC_PAUSED"
    pause_file.write_text("paused\n", encoding="utf-8")
    st1 = C.get_operational_stop_status(repo_root=tmp_path, state_root=qroot)
    assert st1["operational_state"] == "PAUSED"
    assert st1["sync_pause_active"] is True
    assert st1["mirror_stop_active"] is False
    assert "SYNC_PAUSE" in st1["active_markers"]
    assert st1["production_touched"] is False

    # 3. MIRROR_STOP marker takes precedence -> STOPPED
    stop_file = tmp_path / ".git" / "mirror-sync" / "STOP"
    stop_file.write_text("emergency-stop\n", encoding="utf-8")
    st2 = C.get_operational_stop_status(repo_root=tmp_path, state_root=qroot)
    assert st2["operational_state"] == "STOPPED"
    assert st2["mirror_stop_active"] is True
    assert "MIRROR_STOP" in st2["active_markers"]
    assert "parada de emergencia" in st2["human_guidance_es"].lower()
    assert st2["production_touched"] is False

    # 4. automation_state.json valid vs invalid production_allowed
    auto_file = qroot / "maintenance" / "automation_state.json"
    auto_file.write_text(
        json.dumps({"enabled": True, "production_allowed": False}),
        encoding="utf-8",
    )
    st3 = C.get_operational_stop_status(repo_root=tmp_path, state_root=qroot)
    assert st3["automation_state_present"] is True
    assert st3["automation_enabled"] is True

    auto_file.write_text(
        json.dumps({"enabled": True, "production_allowed": True}),
        encoding="utf-8",
    )
    st4 = C.get_operational_stop_status(repo_root=tmp_path, state_root=qroot)
    assert st4["automation_enabled"] is False
    assert st4["production_touched"] is False


def test_explain_blocker_plain_es_maps_canonical_tokens_and_unknown():
    known_tokens = [
        "RUNTIME_NOT_CONVERGED",
        "ALIGN_HEAD_FIRST",
        "CONSENT_REQUIRED",
        "FILE_RESERVATION_CONFLICT",
        "GIT_TESTS_FAILED",
        "UNASSIGNED_NO_EXECUTOR",
        "PENDING_AUDIT_EVIDENCE",
    ]
    for token in known_tokens:
        info = C.explain_blocker_plain_es(token)
        assert info["code"] == token
        assert len(info["title_es"]) >= 5
        assert len(info["explanation_es"]) >= 20
        assert len(info["action_es"]) >= 10
        assert info["title_es"] != "Bloqueo técnico registrado"

    assert C.explain_blocker_plain_es("CONSENT_REQUIRED")["human_action_required"] is True
    assert C.explain_blocker_plain_es("RUNTIME_NOT_CONVERGED")["human_action_required"] is False

    unknown = C.explain_blocker_plain_es("SOME_EXOTIC_INTERNAL_TOKEN_99")
    assert unknown["code"] == "SOME_EXOTIC_INTERNAL_TOKEN_99"
    assert unknown["title_es"] == "Bloqueo técnico registrado"

    # interpret_result enriches blockers_explained automatically
    interp = C.interpret_result({
        "job_id": "JOB-BLK-1",
        "status": "BLOCKED",
        "certification": "NOT_CERTIFIED",
        "quality_gate": "FAIL",
        "blockers": ["CONSENT_REQUIRED", "GIT_TESTS_FAILED"],
        "production_touched": False,
    })
    assert interp["verdict"] == "FAIL"
    assert len(interp["blockers_explained"]) == 2
    assert interp["blockers_explained"][0]["human_action_required"] is True


def test_operator_overview_endpoint_rbac_fail_closed_and_readonly(monkeypatch, tmp_path):
    client = _make_client()

    # 1. Unauthenticated -> 401
    r_unauth = client.get("/api/worker/console/operator-overview")
    assert r_unauth.status_code == 401

    # 2. Authenticated non-admin without RBAC_ADMIN -> 403
    monkeypatch.setattr(
        R,
        "get_current_user_dual",
        AsyncMock(return_value={"id": "u-op", "email": "operador@edarsa.com", "role": "USUARIO"}),
    )
    monkeypatch.setattr(
        R,
        "_check_sql_worker_console_authority",
        lambda email: {"authorized": False, "is_superadmin": False, "reason": "NO_RBAC_AUTHORITY"},
    )
    r_denied = client.get("/api/worker/console/operator-overview")
    assert r_denied.status_code == 403

    # 3. Prepare isolated state with 2 pending authorizations in different domains
    qroot = tmp_path / ".git" / "universal-worker-queue"
    cdir = qroot / "maintenance" / "consent_requests"
    cdir.mkdir(parents=True, exist_ok=True)
    future_iso = (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
    for cid, dom in (("CR-FIN-1", "FINANZAS"), ("CR-COM-1", "COMERCIAL")):
        (cdir / f"{cid}.json").write_text(
            json.dumps({
                "consent_request_id": cid,
                "gate_id": f"GATE-{dom}",
                "domain": dom,
                "objective": f"Operación controlada en {dom}",
                "status": "PENDING_HUMAN_CONSENT",
                "expires_at_utc": future_iso,
                "production_allowed": False,
                "nonce": "DO_NOT_EXPOSE_NONCE",
            }),
            encoding="utf-8",
        )

    monkeypatch.setattr(C, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(C, "QUEUE_ROOT", qroot)

    # SUPERADMIN sees full overview
    monkeypatch.setattr(
        R,
        "get_current_user_dual",
        AsyncMock(return_value={"id": "u-sa", "email": "superadmin@edarsa.com", "role": "SUPERADMIN"}),
    )
    monkeypatch.setattr(
        R,
        "_check_sql_worker_console_authority",
        lambda email: {"authorized": True, "is_superadmin": True, "reason": "SQL_SUPERADMIN:SUPERADMIN"},
    )
    r_ok = client.get("/api/worker/console/operator-overview")
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert body["read_only"] is True
    assert body["production_touched"] is False
    assert body["pending_authorizations_count"] == 2
    assert "DO_NOT_EXPOSE_NONCE" not in json.dumps(body)
    assert body["operational_stop_status"]["emergency_stop_available"] is True
    assert body["operational_stop_status"]["production_touched"] is False
    kb = body["knowledge_lessons_breakdown"]
    assert kb["builtin_canonical_lessons_count"] >= 10
    assert kb["verified_dynamic_lessons_count"] == 0
    assert kb["legacy_unverified_lessons_count"] == 0
    guide = body["integration_vs_certification_guide_es"]
    assert [s["code"] for s in guide["stages"]] == ["INTEGRATED", "CERTIFIED", "ACTIVE_IN_PREVIEW"]

    # Domain-scoped non-SUPERADMIN only sees their own domain authorizations
    monkeypatch.setattr(
        R,
        "get_current_user_dual",
        AsyncMock(
            return_value={
                "id": "u-scoped",
                "email": "fin_admin@edarsa.com",
                "role": "ADMIN_FIN",
                "allowed_bounded_contexts": ["FINANZAS"],
            }
        ),
    )
    monkeypatch.setattr(
        R,
        "_check_sql_worker_console_authority",
        lambda email: {"authorized": True, "is_superadmin": False, "reason": "SQL_EXPLICIT_PERMISSION:RBAC_ADMIN"},
    )
    r_scoped = client.get("/api/worker/console/operator-overview")
    assert r_scoped.status_code == 200
    scoped_body = r_scoped.json()
    assert scoped_body["pending_authorizations_count"] == 1
    assert scoped_body["pending_authorizations"][0]["domain"] == "FINANZAS"


def test_self_healing_snapshot_preserves_certified_count_and_adds_verified_dynamic(tmp_path):
    qroot = tmp_path / ".git" / "universal-worker-queue"
    (qroot / "runtime").mkdir(parents=True, exist_ok=True)
    lessons_dir = qroot / "maintenance" / "knowledge_lessons"
    lessons_dir.mkdir(parents=True, exist_ok=True)
    # Add one legacy/unverified lesson JSON without terminal repair provenance
    (lessons_dir / "LESSON-LEGACY-UNVERIFIED-1.json").write_text(
        json.dumps({
            "schema": "edarsahub.worker-knowledge-lesson.v1",
            "lesson_id": "LESSON-LEGACY-UNVERIFIED-1",
            "certification": "CERTIFIED",
            "production_touched": False,
        }),
        encoding="utf-8",
    )

    snap = C.get_worker_self_healing_snapshot(queue_root=qroot)
    kl = snap["knowledge_loop"]
    assert kl["certified_lessons_count"] >= 10
    assert kl["builtin_canonical_lessons_count"] >= 10
    assert kl["verified_dynamic_lessons_count"] == 0
    assert kl["legacy_unverified_lessons_count"] == 1
    assert snap["production_touched"] is False


def test_frontend_usability_and_accessibility_ml06_contracts():
    wc_jsx = (ROOT / "frontend" / "src" / "pages" / "WorkerConsole.jsx").read_text(encoding="utf-8")
    cc_jsx = (ROOT / "frontend" / "src" / "pages" / "CentroControl.jsx").read_text(encoding="utf-8")
    cc_hook = (
        ROOT / "frontend" / "src" / "components" / "centro-control" / "useCentroControlData.js"
    ).read_text(encoding="utf-8")

    # WorkerConsole.jsx usability + accessibility invariants
    for token in (
        'credentials: "include"',
        "/operator-overview",
        "Guía del Operador: Autorizaciones Pendientes y Control de Parada",
        "approval_path",
        "Revisar y autorizar",
        "Integrado en código",
        "Certificado independientemente",
        "Activo en Preview",
        "summary_es",
        "<details",
        "<summary",
        "Ver detalle técnico (JSON)",
        "htmlFor=",
        "aria-label=",
    ):
        assert token in wc_jsx, f"Falta token ML-06 en WorkerConsole.jsx: {token}"

    assert not re.search(r"https?://(localhost|127\.0\.0\.1)", wc_jsx, re.IGNORECASE)

    # useCentroControlData.js graceful Worker telemetry integration
    for token in (
        "/centro-control/worker-salud",
        "/centro-control/worker-handoffs",
        "workerSalud",
        "workerHandoffs",
    ):
        assert token in cc_hook, f"Falta token ML-06 en useCentroControlData.js: {token}"

    # CentroControl.jsx summary card + direct link without adding top-level tabs
    for token in (
        "Universal Worker V4 — Estado, Bloqueos y Autorizaciones",
        "/worker-console",
        "Integrado en código",
        "Certificado independientemente",
        "Activo en Preview",
        "workerSalud",
        "workerHandoffs",
    ):
        assert token in cc_jsx, f"Falta token ML-06 en CentroControl.jsx: {token}"

    assert not re.search(r"https?://(localhost|127\.0\.0\.1)", cc_jsx, re.IGNORECASE)
    # Preserve exact 9 top-level TabsTrigger baseline in CentroControl.jsx
    assert len(re.findall(r"<TabsTrigger\b", cc_jsx)) == 9
