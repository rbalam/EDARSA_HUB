"""Pruebas P0 — Resiliencia MCP Backend + Continuidad Operativa Móvil + Verificadores Domain 7.

Valida de forma determinista y hermética (sin tocar Producción):
1. Concurrencia segura en `_register_preferred_job()` (`worker_runtime_wake/routes.py`):
   cero `FileNotFoundError` bajo escrituras concurrentes a `preferred_job.json`.
2. Manejo fail-closed de timeout transitorio SQL (`20009`) en `POST /api/internal/worker/auth/exchange`:
   devuelve HTTP 503 clasificado (`AUTH_EXCHANGE_SQL_UNAVAILABLE`, `retryable=True`) sin filtrar secretos,
   preservando 401 para credenciales inválidas y 403 para identidad/permisos denegados.
3. Sintaxis JS/JSX válida (`@babel/parser` en Node.js) en todos los archivos frontend modificados.
4. Contratos de continuidad operativa móvil:
   - `AuthContext.jsx`: reanudación en `visibilitychange`, `pageshow` (bfcache) y `online` con cooldown
     anti-tormentas y emisión de `edarsa:session-resumed`, preservando fail-closed en 401/403.
   - `useAccessContext.js` y `useMenusByContext.js`: preservan datos previos ante fallas transitorias
     para el mismo contexto, limpian fail-closed en 401/403 y se recuperan automáticamente al reconectar.
   - `Layout.js` y `EnterpriseNavigationMenu.jsx`: distinguen estado RBAC pendiente
     (`enterprise-menu-rbac-pending`), error temporal de conexión (`enterprise-menu-connection-error`)
     y ausencia real confirmada (`enterprise-menu-no-authorized`), sin ampliar permisos.
   - `PresupuestoVentasPanel.jsx`: conserva datos visibles al recargar o ante falla transitoria
     preservando el contrato de propiedad de requests (`AbortController`).
   - `TableroEjecutivo.js`: exige `isAuthRevokedError(error)` antes de cerrar sesión y recupera
     automáticamente ante `online` / `edarsa:session-resumed`.
5. Verificadores fail-closed Domain 7 (`HO-UX-MOBILE-1D078213251519FD`) y Knowledge Loop.
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
for _p in (REPO_ROOT, REPO_ROOT / "backend", REPO_ROOT / "tools" / "mirror_sync"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

os.environ.setdefault("JWT_SECRET", "unit-test-only-signing-material-p0-mobile-mcp-0001")
os.environ.setdefault("EDARSAHUB_SQL_HOST", "127.0.0.1")
os.environ.setdefault("EDARSAHUB_SQL_PORT", "1433")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "HRLectura")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "unit-test-only-placeholder")

from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_preferred_job_registration_is_concurrent_safe(monkeypatch, tmp_path):
    from modules.worker_runtime_wake import routes as wake_routes

    runtime_dir = tmp_path / "runtime"
    pref_path = runtime_dir / "preferred_job.json"
    monkeypatch.setattr(wake_routes, "RUNTIME_DIR", runtime_dir)
    monkeypatch.setattr(wake_routes, "PREFERRED_JOB_PATH", pref_path)

    queue_sha = "a" * 40
    errors: list[Exception] = []

    def _worker(idx: int) -> str | None:
        try:
            return wake_routes._register_preferred_job(f"JOB-CONCURRENT-{idx:03d}", queue_sha)
        except Exception as exc:  # pragma: no cover - assertion catches any failure
            errors.append(exc)
            raise

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(_worker, range(36)))

    assert not errors
    assert len(results) == 36
    assert pref_path.is_file()
    payload = json.loads(pref_path.read_text(encoding="utf-8"))
    assert payload["queue_sha"] == queue_sha
    assert payload["job_id"].startswith("JOB-CONCURRENT-")
    # No orphaned temporary files remain
    assert list(runtime_dir.glob("*.tmp")) == []


def test_auth_exchange_maps_transient_sql_timeout_to_classified_503_fail_closed(monkeypatch):
    from modules.worker_ingress import routes as ingress_routes
    from modules.worker_ingress.service_credential import WorkerServiceCredentialError

    app = FastAPI()
    app.include_router(ingress_routes.router, prefix="/api")
    client = TestClient(app)

    # 1. Transient SQL timeout (pymssql 20009 style) -> 503 classified, fail-closed, no secrets
    def _boom_sql(_cred: str):
        raise RuntimeError(
            "(20009, b'DB-Lib error message 20009, severity 9: Unable to connect: Connection timed out (110)')"
        )

    monkeypatch.setattr(ingress_routes, "exchange_service_credential", _boom_sql)
    r_503 = client.post(
        "/api/internal/worker/auth/exchange",
        headers={"Authorization": "Bearer dummy-service-token-not-printed"},
    )
    assert r_503.status_code == 503
    detail = r_503.json()["detail"]
    assert detail["error"] == "AUTH_EXCHANGE_SQL_UNAVAILABLE"
    assert detail["retryable"] is True
    assert "dummy-service-token-not-printed" not in r_503.text
    assert "54.39" not in r_503.text

    # 2. Invalid credential remains 401 fail-closed
    def _invalid_cred(_cred: str):
        raise WorkerServiceCredentialError("SERVICE_CREDENTIAL_INVALID")

    monkeypatch.setattr(ingress_routes, "exchange_service_credential", _invalid_cred)
    r_401 = client.post(
        "/api/internal/worker/auth/exchange",
        headers={"Authorization": "Bearer bad-cred"},
    )
    assert r_401.status_code == 401

    # 3. Denied RBAC permission remains 403 fail-closed
    def _denied_perm(_cred: str):
        raise WorkerServiceCredentialError("SERVICE_PERMISSION_DENIED")

    monkeypatch.setattr(ingress_routes, "exchange_service_credential", _denied_perm)
    r_403 = client.post(
        "/api/internal/worker/auth/exchange",
        headers={"Authorization": "Bearer denied-cred"},
    )
    assert r_403.status_code == 403


def test_modified_frontend_files_parse_cleanly_with_babel():
    frontend_files = [
        "frontend/src/contexts/AuthContext.jsx",
        "frontend/src/hooks/useAccessContext.js",
        "frontend/src/hooks/useMenusByContext.js",
        "frontend/src/pages/Layout.js",
        "frontend/src/components/navigation/EnterpriseNavigationMenu.jsx",
        "frontend/src/components/comercial/PresupuestoVentasPanel.jsx",
        "frontend/src/pages/TableroEjecutivo.js",
    ]
    script = (
        "const fs = require('fs');"
        "const parser = require('/app/frontend/node_modules/@babel/parser');"
        "const files = JSON.parse(process.argv[1]);"
        "for (const f of files) {"
        "  const src = fs.readFileSync(f, 'utf8');"
        "  parser.parse(src, { sourceType: 'module', plugins: ['jsx', 'classProperties', 'optionalChaining', 'nullishCoalescingOperator'] });"
        "}"
        "console.log('BABEL_ALL_OK:' + files.length);"
    )
    abs_files = [str(REPO_ROOT / rel) for rel in frontend_files]
    proc = subprocess.run(
        ["node", "-e", script, json.dumps(abs_files)],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"Babel parse failed:\n{proc.stdout}\n{proc.stderr}"
    assert f"BABEL_ALL_OK:{len(frontend_files)}" in proc.stdout


def test_mobile_continuity_resume_data_retention_and_rbac_pending_contracts():
    auth_ctx = (REPO_ROOT / "frontend/src/contexts/AuthContext.jsx").read_text(encoding="utf-8")
    access_hook = (REPO_ROOT / "frontend/src/hooks/useAccessContext.js").read_text(encoding="utf-8")
    menus_hook = (REPO_ROOT / "frontend/src/hooks/useMenusByContext.js").read_text(encoding="utf-8")
    layout_js = (REPO_ROOT / "frontend/src/pages/Layout.js").read_text(encoding="utf-8")
    nav_menu = (REPO_ROOT / "frontend/src/components/navigation/EnterpriseNavigationMenu.jsx").read_text(encoding="utf-8")
    budget_panel = (REPO_ROOT / "frontend/src/components/comercial/PresupuestoVentasPanel.jsx").read_text(encoding="utf-8")
    tablero_js = (REPO_ROOT / "frontend/src/pages/TableroEjecutivo.js").read_text(encoding="utf-8")

    # 1. AuthContext: mobile visibilitychange + pageshow + online + edarsa:session-resumed
    assert "document.addEventListener('visibilitychange'" in auth_ctx
    assert "window.addEventListener('pageshow'" in auth_ctx
    assert "window.addEventListener('online'" in auth_ctx
    assert "edarsa:session-resumed" in auth_ctx
    assert "verifyInFlightRef" in auth_ctx

    # 2. useAccessContext & useMenusByContext: preserve on transient, fail-closed on auth error, recover on reconnect
    assert "isTransientError" in access_hook
    assert "edarsa:session-resumed" in access_hook
    assert "isTransientError" in menus_hook
    assert "edarsa:session-resumed" in menus_hook
    assert "lastLoadedScopeRef" in menus_hook

    # 3. Layout & EnterpriseNavigationMenu: distinguish pending vs transient connection error vs confirmed denial
    assert "menusLoading=" in layout_js
    assert "menusLoaded=" in layout_js
    assert "menusError=" in layout_js
    assert "onRetryMenus=" in layout_js
    assert "enterprise-menu-rbac-pending" in nav_menu
    assert "enterprise-menu-connection-error" in nav_menu
    assert "enterprise-menu-no-authorized" in nav_menu

    # 4. PresupuestoVentasPanel: no destructive setData(null) wipe before refresh + auto-retry on reconnect
    assert "setData(null);" not in budget_panel
    assert "edarsa:session-resumed" in budget_panel

    # 5. TableroEjecutivo: uses isAuthRevokedError (never raw 401 force-logout on preserved transient errors) + reconnect
    assert "isAuthRevokedError" in tablero_js
    assert "isTransientError" in tablero_js
    assert "edarsa:session-resumed" in tablero_js


def test_domain7_mobile_handoff_verifier_and_knowledge_loop_fail_closed(tmp_path):
    from tools.mirror_sync import worker_cross_domain_handoff as hmod
    from tools.mirror_sync import worker_repair_auto_loop as rloop

    # Verify Knowledge Loop contains the new P0 lesson
    lessons = rloop.list_knowledge_lessons()
    lesson_ids = {item["lesson_id"] for item in lessons}
    assert "LESSON-P0-V43-MCP-WAKE-AUTH-EXCHANGE-AND-MOBILE-CONTINUITY" in lesson_ids

    # Build hermetic state_root to verify Domain 7 fail-closed behavior
    state_root = tmp_path / "queue"
    (state_root / "results").mkdir(parents=True)
    (state_root / "published").mkdir(parents=True)
    (state_root / "maintenance" / "handoffs").mkdir(parents=True)

    sem_job = "SEM-REQUEST-826040B31F4628667820C9FA"
    (state_root / "results" / f"{sem_job}.json").write_text(
        json.dumps({
            "job_id": sem_job,
            "status": "READ_ONLY_COMPLETE",
            "tests": "PASS",
            "quality_gate": "PASS",
            "certification": "CERTIFIED_READ_ONLY",
            "production_touched": False,
        }),
        encoding="utf-8",
    )
    (state_root / "published" / f"{sem_job}.json").write_text(
        "published=2026-12-19T04:00:05Z\ncommit=3607f7c1f0574a92a398b484be2b9888d5fd2cd0\ncertification=CERTIFIED_READ_ONLY\n",
        encoding="utf-8",
    )
    for hid in ("HO-UX-WORKERCONTROLP-344A139DE94D477B", "HO-UX-MOBILE-E6AB1C0C55824DCD"):
        (state_root / "maintenance" / "handoffs" / f"{hid}.json").write_text(
            json.dumps({"handoff_id": hid, "production_touched": False}),
            encoding="utf-8",
        )

    handoff = {
        "handoff_id": "HO-UX-MOBILE-1D078213251519FD",
        "source_domain": "UX",
        "target_domain": "MOBILE",
        "acceptance_criteria": [
            "existing_incident_evidence_reused",
            "deployed_version_reconciled",
            "resume_and_reconnect_regression_plan",
            "rbac_pending_distinguished_from_denial",
            "production_touched_false",
        ],
    }
    certified_evidence = {
        "job_id": sem_job,
        "resolution_job_id": sem_job,
        "commit_sha": None,
        "published_result_commit": "3607f7c1f0574a92a398b484be2b9888d5fd2cd0",
        "production_touched": False,
        "tests": "PASS",
        "quality_gate": "PASS",
        "status": "READ_ONLY_COMPLETE",
        "certification": "CERTIFIED_READ_ONLY",
    }

    # Without mobile_continuity_reconciliation_p0.json -> MUST fail closed (satisfied=False)
    eval_missing = hmod.verify_domain_acceptance_criteria_from_evidence(
        handoff,
        certified_evidence,
        repo_root=REPO_ROOT,
        state_root=state_root,
    )
    assert eval_missing is not None
    assert eval_missing["satisfied"] is False

    # With valid reconciliation artifact -> MUST pass all 5/5 criteria
    reconcile_payload = {
        "schema": "edarsahub.mobile-continuity-reconciliation.v1",
        "recovered_job_id": sem_job,
        "reused_handoffs": [
            "HO-UX-WORKERCONTROLP-344A139DE94D477B",
            "HO-UX-MOBILE-E6AB1C0C55824DCD",
            "HO-UX-MOBILE-1D078213251519FD",
        ],
        "production_branch": "origin/Edarsahub_Produccion",
        "production_sha": "e1daa7fdc075b6404c071d9ec160da477cc85c02",
        "preview_branch": "Edarsahub_Desarrollo",
        "preview_head_sha": "1999f603c453fb71f7d64dd8c842a96268a9a5f8",
        "commits_ahead_of_production": 2023,
        "reconciliation_doc": "docs/operacion/RECONCILIACION_MOVIL_PREVIEW_VS_PRODUCCION_P0.md",
        "closing_job_id": "EDARSAHUB-P0-V43-MCP-RESILIENCE-MOBILE-CONTINUITY-R2-20261219",
        "production_touched": False,
        "evidence_sha256": hashlib.sha256(b"mobile-p0-reconciliation").hexdigest(),
    }
    (state_root / "maintenance" / "mobile_continuity_reconciliation_p0.json").write_text(
        json.dumps(reconcile_payload, indent=2),
        encoding="utf-8",
    )
    eval_ok = hmod.verify_domain_acceptance_criteria_from_evidence(
        handoff,
        certified_evidence,
        repo_root=REPO_ROOT,
        state_root=state_root,
    )
    assert eval_ok is not None
    assert eval_ok["satisfied"] is True, eval_ok
    assert eval_ok["unmet_criteria"] == []
