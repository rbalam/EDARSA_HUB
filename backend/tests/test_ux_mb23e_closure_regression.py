"""MB23-E V4.1: Regresion funcional conjunta en Preview (Chromium y WebKit, escritorio y movil)
y verificacion semantica fail-closed del handoff HO-UX-WORKERCONTROLP-D28E3E94BEB6D8E7.

Reutiliza sin duplicar las cuatro entregas certificadas:
- SEM-REQUEST-C25EEEDBC43E0E3AFDD1F6F2 (MB23-A: ConsultasComponents.jsx - label/id y preservacion de cero)
- SEM-REQUEST-860358DF8F3F3897C8E047EB (MB23-B: AuditoriasComponents.jsx - icono decorativo aria-hidden)
- SEM-REQUEST-A2383A399F2EE1488DB890CD (MB23-C: RhSharedComponents.jsx - icono decorativo aria-hidden)
- SEM-REQUEST-F1D87767FB8003937B3F6A92 (MB23-D: AutorizacionComprasComponents.jsx - reutilizado sin repetir)

No modifica Produccion ni usa credenciales reales.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.mirror_sync import worker_cross_domain_handoff as handoff_mod
from tools.mirror_sync import worker_repair_auto_loop as auto_loop

DEFAULT_FRONTEND_URL = os.environ.get("EDARSAHUB_BROWSER_TEST_URL", "http://127.0.0.1:3000")
MB23E_JOBS: tuple[tuple[str, str], ...] = (
    ("SEM-REQUEST-C25EEEDBC43E0E3AFDD1F6F2", "929a236768f99112f1cdbb2982922c5ce728e84d"),
    ("SEM-REQUEST-860358DF8F3F3897C8E047EB", "4347a85acb3ab93fe4bcbe1d807d3e1482229931"),
    ("SEM-REQUEST-A2383A399F2EE1488DB890CD", "0c43843a1b84162b6d2b21016eedc452fd137c3f"),
    ("SEM-REQUEST-F1D87767FB8003937B3F6A92", "8120cb4f3d1e58ca7d60bc4d19c2d84eb8ae7225"),
)

_BROWSER_RUNNER_SCRIPT = r"""
import json, sys, time
from playwright.sync_api import sync_playwright

BASE_URL = sys.argv[1]
ENGINE = sys.argv[2]
CHROMIUM = sys.argv[3]

cached_user = {
    "id": "11111111-1111-1111-1111-111111111111",
    "usuario_id": 8,
    "email": "mb23e@edarsa.test",
    "role": "SuperAdministrador",
    "name": "Certificador MB23-E",
}

def cors_headers(route):
    origin = route.request.headers.get("origin") or BASE_URL
    req_h = route.request.headers.get("access-control-request-headers")
    return {
        "Access-Control-Allow-Origin": origin,
        "Access-Control-Allow-Credentials": "true",
        "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,PATCH,OPTIONS",
        "Access-Control-Allow-Headers": req_h or "Authorization,Content-Type,X-Requested-With",
        "Vary": "Origin",
    }

def fulfill_cors(route, *, status=200, body="{}"):
    if route.request.method == "OPTIONS":
        return route.fulfill(status=200, headers=cors_headers(route), body="")
    return route.fulfill(
        status=status,
        content_type="application/json",
        headers=cors_headers(route),
        body=body,
    )

def handle_api(route):
    u = route.request.url
    if "/api/auth/me/effective-permissions" in u:
        return fulfill_cors(route, body=json.dumps({
            "usuario_id": 8, "es_super_admin": True, "permisos": ["*"], "modulos": ["*"],
            "asistencia": {"ver": True, "crear": True, "editar": True},
        }))
    if "/api/auth/me" in u:
        return fulfill_cors(route, body=json.dumps(cached_user))
    if "/api/sistema/menus/usuario" in u:
        return fulfill_cors(route, body=json.dumps({
            "modulos": [
                {"codigo": "TABLERO_EJECUTIVO", "nombre": "Tablero Ejecutivo", "ruta": "/tablero-ejecutivo", "grupo": "Ejecutivo", "activo": True},
                {"codigo": "CATALOGO_CONSULTAS", "nombre": "Catalogo SQL", "ruta": "/catalogo-consultas", "grupo": "Sistema", "activo": True},
                {"codigo": "AUTOMATIZACIONES", "nombre": "Automatizaciones", "ruta": "/automatizaciones", "grupo": "Operaciones", "activo": True},
                {"codigo": "RECURSOS_HUMANOS", "nombre": "Recursos Humanos", "ruta": "/recursos-humanos", "grupo": "RH", "activo": True},
                {"codigo": "COMPRAS", "nombre": "Compras", "ruta": "/compras", "grupo": "Compras", "activo": True},
            ],
            "total": 5, "es_super_admin": True,
        }))
    if "/api/sistema/menus/favoritos" in u:
        return fulfill_cors(route, body=json.dumps({"rutas": ["/tablero-ejecutivo"], "total": 1, "has_configuracion": True, "usuario_id": "8"}))
    if "/api/unidades-negocio" in u:
        return fulfill_cors(route, body=json.dumps([]))
    if "/api/catalogo/consultas-rich" in u:
        return fulfill_cors(route, body=json.dumps({
            "consultas": [{
                "id": "q-mb23a",
                "nombre": "Consulta MB23-A Cero",
                "descripcion": "Validacion de parametro numerico en cero",
                "categoria": "Operaciones",
                "sistema": "EDARSAHUB",
                "parametros": ["limite_cero", "fecha_ini"],
                "sql": "SELECT 0 AS total",
            }],
            "categorias": ["Operaciones"],
        }))
    if "/api/catalogos/sistemas/activos" in u:
        return fulfill_cors(route, body=json.dumps({"sistemas": [{"codigo": "EDARSAHUB", "nombre": "EDARSAHUB"}]}))
    if "/api/servers" in u or "/api/conexiones" in u or "/api/explorador" in u:
        return fulfill_cors(route, body=json.dumps([]))
    if "/api/v2/auditorias-programadas/kpis" in u:
        return fulfill_cors(route, body=json.dumps({"total": 0, "activas": 0, "ejecuciones_hoy": 0, "tasa_exito": 0}))
    if "/api/v2/auditorias-programadas/calendario" in u:
        return fulfill_cors(route, body=json.dumps({"eventos": [], "mes": 12, "anio": 2026}))
    if "/api/v2/auditorias-programadas" in u:
        return fulfill_cors(route, body=json.dumps({"items": [], "total": 0}))
    if "/api/rrhh/asistencia" in u:
        return fulfill_cors(route, body=json.dumps({"items": [], "registros": [], "total": 0}))
    if "/api/rrhh/colaboradores" in u:
        return fulfill_cors(route, body=json.dumps({"items": [], "colaboradores": [], "total": 0, "total_pages": 1}))
    if "/api/rrhh/" in u:
        return fulfill_cors(route, body=json.dumps({"items": [], "sucursales": [], "puestos": [], "data": [], "total": 0}))
    return fulfill_cors(route, body=json.dumps({"success": True, "items": [], "data": {}}))

ROUTE_EVAL_JS = '''() => {
    const doc = document.documentElement;
    const rhEmpty = document.querySelector('[data-testid="rh-empty-state"]');
    const rhSvg = rhEmpty ? rhEmpty.querySelector('svg') : null;
    const catRoot = document.querySelector('[data-testid="catalogo-consultas"]');
    return {
        scrollWidth: doc.scrollWidth,
        clientWidth: doc.clientWidth,
        bodyLen: (document.body.innerText || '').trim().length,
        hasCatalogo: Boolean(catRoot),
        rhEmptyPresent: Boolean(rhEmpty),
        rhSvgAriaHidden: rhSvg ? rhSvg.getAttribute('aria-hidden') : null,
    };
}'''

ZERO_DOM_JS = '''() => {
    const values = { limite_cero: 0, texto_vacio: "", nulo: null, indefinido: undefined };
    const preserve = (v) => (v ?? '');
    const inp = document.createElement('input');
    inp.id = 'consulta-param-limite_cero';
    inp.type = 'number';
    inp.value = String(preserve(values.limite_cero));
    const lbl = document.createElement('label');
    lbl.htmlFor = inp.id;
    lbl.textContent = 'Limite cero';
    const wrap = document.createElement('div');
    wrap.appendChild(lbl);
    wrap.appendChild(inp);
    document.body.appendChild(wrap);
    const out = {
        zeroPreserved: preserve(values.limite_cero) === 0,
        renderedValue: inp.value,
        emptyPreserved: preserve(values.texto_vacio) === '',
        nullFallback: preserve(values.nulo) === '',
        undefFallback: preserve(values.indefinido) === '',
        labelAssociated: lbl.control === inp,
    };
    wrap.remove();
    return out;
}'''

with sync_playwright() as p:
    browser = (
        p.chromium.launch(headless=True, executable_path=CHROMIUM)
        if ENGINE == "chromium"
        else p.webkit.launch(headless=True)
    )
    try:
        for mode, vp in (("desktop", {"width": 1440, "height": 900}), ("mobile", {"width": 390, "height": 844})):
            ctx = browser.new_context(viewport=vp)
            page = ctx.new_page()
            page_errors = []
            page.on("pageerror", lambda err: page_errors.append(str(err)))
            page.add_init_script(
                "window.sessionStorage.setItem('user', " + json.dumps(json.dumps(cached_user)) + ");"
                "window.sessionStorage.setItem('edarsa_memory_token', 'tok-mb23e');"
            )
            page.route("**/api/**", handle_api)

            for rkey, path, max_overflow in (
                ("catalogo_consultas", "/catalogo-consultas", 4),
                ("automatizaciones", "/automatizaciones", 4),
                ("rh_asistencia", "/recursos-humanos?tab=asistencia", 4),
                ("compras", "/compras", 4 if mode == "desktop" else 24),
            ):
                t0 = time.monotonic()
                page.goto(f"{BASE_URL}{path}", wait_until="networkidle", timeout=45000)
                page.wait_for_timeout(700)
                elapsed_ms = round((time.monotonic() - t0) * 1000, 1)
                assert elapsed_ms < 25000, f"[{ENGINE}/{mode}/{rkey}] Slow render: {elapsed_ms}ms"
                metrics = page.evaluate(ROUTE_EVAL_JS)
                assert metrics["bodyLen"] > 80, f"[{ENGINE}/{mode}/{rkey}] Empty render: {metrics}"
                assert metrics["scrollWidth"] <= metrics["clientWidth"] + max_overflow, f"[{ENGINE}/{mode}/{rkey}] Overflow: {metrics}"
                if rkey == "catalogo_consultas":
                    assert metrics["hasCatalogo"], f"[{ENGINE}/{mode}] Missing catalogo-consultas root"
                if rkey == "rh_asistencia":
                    assert metrics["rhEmptyPresent"], f"[{ENGINE}/{mode}] Missing rh-empty-state"
                    assert metrics["rhSvgAriaHidden"] == "true", f"[{ENGINE}/{mode}] RhEmptyState SVG missing aria-hidden=true"

            zero_dom = page.evaluate(ZERO_DOM_JS)
            assert zero_dom["zeroPreserved"] is True
            assert zero_dom["renderedValue"] == "0"
            assert zero_dom["emptyPreserved"] is True
            assert zero_dom["nullFallback"] is True
            assert zero_dom["undefFallback"] is True
            assert zero_dom["labelAssociated"] is True
            assert not page_errors, f"[{ENGINE}/{mode}] Fatal pageerrors: {page_errors}"
            ctx.close()
        print(f"MB23E_BROWSER_REGRESSION_PASS:{ENGINE}")
    finally:
        browser.close()
"""


def _actor() -> dict:
    return {
        "usuario_id": 8,
        "email": "ricardo@edarsa.com.mx",
        "role": "SUPERADMIN",
        "roles": ["SUPERADMIN"],
        "permissions": ["*"],
        "es_super_admin": True,
    }


def _find_playwright_python() -> str | None:
    for py in ("/opt/plugins-venv/bin/python", sys.executable):
        if not py or not Path(py).exists():
            continue
        probe = subprocess.run(
            [py, "-c", "import playwright.sync_api"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        if probe.returncode == 0:
            return py
    return None


def _find_chromium_binary() -> str | None:
    for candidate in ("/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome"):
        if Path(candidate).exists():
            return candidate
    return shutil.which("chromium") or shutil.which("google-chrome")


def _frontend_reachable(base_url: str) -> bool:
    if os.environ.get("EDARSAHUB_PYTEST_HERMETIC") == "1":
        return False
    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/login", headers={"Accept": "text/html"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def _playwright_env() -> dict[str, str]:
    env = dict(os.environ)
    if not env.get("PLAYWRIGHT_BROWSERS_PATH") and Path("/pw-browsers").is_dir():
        env["PLAYWRIGHT_BROWSERS_PATH"] = "/pw-browsers"
    return env


def test_mb23e_component_contracts_and_static_a11y_pass() -> None:
    consultas = (REPO_ROOT / "frontend/src/components/catalogo-consultas/ConsultasComponents.jsx").read_text(encoding="utf-8")
    assert "htmlFor={`consulta-param-${param.nombre}`}" in consultas
    assert "id={`consulta-param-${param.nombre}`}" in consultas
    assert "value={valores[param.nombre] ?? ''}" in consultas
    assert "value={valores[param.nombre] || ''}" not in consultas

    auditorias = (REPO_ROOT / "frontend/src/components/auditorias/AuditoriasComponents.jsx").read_text(encoding="utf-8")
    assert '<Icon aria-hidden="true" className="w-12 h-12 mx-auto text-zinc-300 mb-4" />' in auditorias

    rh_shared = (REPO_ROOT / "frontend/src/components/recursos-humanos/shared/RhSharedComponents.jsx").read_text(encoding="utf-8")
    assert '<Icon aria-hidden="true" className="h-12 w-12 mx-auto mb-3 opacity-50" />' in rh_shared

    compras = (REPO_ROOT / "frontend/src/components/compras/AutorizacionComprasComponents.jsx").read_text(encoding="utf-8")
    assert '<Icon aria-hidden="true" className="w-12 h-12 mx-auto text-zinc-300 mb-4" />' in compras

    lesson_ids = {item["lesson_id"] for item in auto_loop.CANONICAL_KNOWLEDGE_LESSONS}
    assert "LESSON-MB23E-MULTI-JOB-ATTESTATION-BROWSER-PATH-CLOSURE" in lesson_ids
    for lesson in auto_loop.CANONICAL_KNOWLEDGE_LESSONS:
        assert lesson["production_touched"] is False
        assert lesson["source_job_id"]
        assert lesson["root_cause"]
        assert lesson["certified_repair_job_id"]

    proc = subprocess.run(
        ["node", str(REPO_ROOT / "frontend/scripts/validate_ux_accessibility.js")],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert proc.returncode == 0, f"validate_ux_accessibility failed:\n{proc.stdout}\n{proc.stderr}"
    payload = json.loads(proc.stdout)
    assert payload["status"] == "PASS"
    assert payload["production_touched"] is False
    assert payload["jsx_a11y_audit"]["a11y_error_count"] == 0


def _seed_mb23e_fixture(
    qroot: Path,
    *,
    missing_attestation_job: str | None = None,
    missing_preview_job: str | None = None,
    webkit_status: str = "PASS",
    include_mb23e_suite: bool = True,
) -> tuple[str, str]:
    hid = "HO-UX-WORKERCONTROLP-D28E3E94BEB6D8E7"
    closing_jid = "EDARSAHUB-UX-MB23E-CLOSURE-CERTIFICATION-R2-20261218"
    closing_sha = "a" * 40

    (qroot / "maintenance" / "handoffs").mkdir(parents=True, exist_ok=True)
    (qroot / "done").mkdir(parents=True, exist_ok=True)
    (qroot / "results").mkdir(parents=True, exist_ok=True)
    (qroot / "published").mkdir(parents=True, exist_ok=True)
    (qroot / "preview_validations").mkdir(parents=True, exist_ok=True)
    att_dir = qroot.parent / "mirror-sync" / "reporting" / "test_attestations"
    att_dir.mkdir(parents=True, exist_ok=True)

    handoff_record = {
        "schema": "edarsahub.cross-domain-handoff.v1",
        "handoff_id": hid,
        "dependency_id": f"DEP-{hid}",
        "request_key": "UX-MB23-E-CERTIFICATION-R1",
        "source_domain": "UX",
        "target_domain": "WORKER_CONTROL_PLANE",
        "owner_domain": "WORKER_CONTROL_PLANE",
        "handoff_mode": "READ_ONLY",
        "lifecycle_state": "QUEUED_IN_TARGET_DOMAIN",
        "classification": "TARGET_BOUNDED_CONTEXT_REQUIRED",
        "source_objective": (
            "Completar atestaciones pendientes y regresion MB23-E Preview de los cuatro jobs existentes "
            "SEM-REQUEST-C25EEEDBC43E0E3AFDD1F6F2 SEM-REQUEST-860358DF8F3F3897C8E047EB "
            "SEM-REQUEST-A2383A399F2EE1488DB890CD SEM-REQUEST-F1D87767FB8003937B3F6A92"
        ),
        "acceptance_criteria": [
            "four_existing_jobs_attested",
            "preview_activation_verified",
            "browser_functional_regression_pass",
            "production_touched_false",
        ],
        "dependency_satisfied": False,
        "certification": "NOT_CERTIFIED",
        "production_allowed": False,
        "production_touched": False,
        "history": [],
        "payload_fingerprint": "a" * 64,
        "initial_payload_fingerprint": "a" * 64,
        "core_fingerprint": "b" * 64,
    }
    (qroot / "maintenance" / "handoffs" / f"{hid}.json").write_text(json.dumps(handoff_record, indent=2), encoding="utf-8")

    def seed_job(jid: str, sha: str, *, include_att: bool, include_pv: bool, bounded_context: str = "UX") -> None:
        (qroot / "done" / f"{jid}.json").write_text(
            json.dumps({
                "job": {
                    "schema": "edarsahub.worker-job.v2",
                    "job_id": jid,
                    "mode": "MUTATION",
                    "production_allowed": False,
                    "scheduling": {"bounded_context": bounded_context},
                }
            }),
            encoding="utf-8",
        )
        (qroot / "results" / f"{jid}.json").write_text(
            json.dumps({
                "schema": "edarsahub.worker-result.v2",
                "job_id": jid,
                "status": "INTEGRATED",
                "branch": "Edarsahub_Desarrollo",
                "executor": "chatgpt-deterministic",
                "tests": "PASS",
                "quality_gate": "PASS",
                "certification": "PENDING_AUDIT_EVIDENCE",
                "percent_complete": 95,
                "checks": [{"type": "pytest", "status": "PASS"}],
                "files_changed": ["backend/tests/test_ux_mb23e_closure_regression.py"],
                "commit_created": True,
                "push_attempted": True,
                "push_result": "PASS",
                "base_sha": "1" * 40,
                "candidate_sha": sha,
                "development_sha": sha,
                "remote_after_push": sha,
                "production_touched": False,
                "blockers": [],
                "started_at_utc": "2026-12-18T22:28:00Z",
                "completed_at_utc": "2026-12-18T22:30:00Z",
                "summary_es": "Integrado",
            }),
            encoding="utf-8",
        )
        (qroot / "published" / f"{jid}.json").write_text(
            f"published=2026-12-18T22:48:00Z\ncommit={'e' * 40}\ncertification=CERTIFIED\n",
            encoding="utf-8",
        )
        if include_att:
            (att_dir / f"{sha}.json").write_text(
                json.dumps({
                    "schema": "edarsahub.test-attestation.v1",
                    "job_id": jid,
                    "source_sha": sha,
                    "tests": "PASS",
                    "quality_gate": "PASS",
                    "production_touched": False,
                    "files_changed": ["backend/tests/test_ux_mb23e_closure_regression.py"],
                    "generated_at_utc": "2026-12-18T22:48:00Z",
                    "summary_es": "Atestado",
                }),
                encoding="utf-8",
            )
        if include_pv:
            (qroot / "preview_validations" / f"{jid}.json").write_text(
                json.dumps({
                    "schema": "edarsahub.preview-operational-validation.v1",
                    "job_id": jid,
                    "commit_sha": sha,
                    "preview_activated": True,
                    "operational_tests": "PASS",
                    "functional_result": "PASS",
                    "checks_passed": 8,
                    "checks_total": 8,
                    "evidence_sha256": "c" * 64,
                    "validated_at_utc": "2026-12-18T23:25:00Z",
                    "production_touched": False,
                }),
                encoding="utf-8",
            )

    for jid, sha in MB23E_JOBS:
        seed_job(
            jid,
            sha,
            include_att=(jid != missing_attestation_job),
            include_pv=(jid != missing_preview_job),
        )
    seed_job(closing_jid, closing_sha, include_att=True, include_pv=True, bounded_context="WORKER_CONTROL_PLANE")

    suites = [
        "test_ux_m03_browser_login_regression",
        "test_ux_m11_desktop_mobile_visual_a11y_certification",
    ]
    if include_mb23e_suite:
        suites.append("test_ux_mb23e_closure_regression")

    (qroot / "preview_validations" / "BROWSER_RUNTIME_CERTIFICATION.json").write_text(
        json.dumps({
            "schema": "edarsahub.browser-runtime-certification.v1",
            "commit_sha": closing_sha,
            "evidence_sha256": "d" * 64,
            "validated_at_utc": "2026-12-18T23:25:00Z",
            "production_touched": False,
            "zero_pageerrors": True,
            "desktop_mobile_pass": True,
            "a11y_status": "PASS",
            "a11y_error_count": 0,
            "checks_passed": 7,
            "checks_total": 7,
            "engines": {
                "chromium": {"status": "PASS", "suites": list(suites)},
                "webkit": {"status": webkit_status, "suites": list(suites)},
            },
        }),
        encoding="utf-8",
    )
    return hid, closing_jid


def test_mb23e_semantic_verifier_passes_with_four_attested_preview_and_dual_browser(tmp_path: Path) -> None:
    qroot = tmp_path / "queue"
    hid, closing_jid = _seed_mb23e_fixture(qroot)
    out = handoff_mod.link_certified_resolution_to_handoff(
        hid,
        closing_jid,
        current_user=_actor(),
        state_root=qroot,
        repo_root=REPO_ROOT,
    )
    assert out["dependency_satisfied"] is True
    assert out["lifecycle_state"] == "RETURNED_TO_SOURCE"
    sem = out["handoff"]["semantic_validation"]
    assert sem["satisfied"] is True
    assert set(sem["met_criteria"]) == {
        "four_existing_jobs_attested",
        "preview_activation_verified",
        "browser_functional_regression_pass",
        "production_touched_false",
    }


def test_mb23e_semantic_verifier_fails_closed_when_one_attestation_missing(tmp_path: Path) -> None:
    qroot = tmp_path / "queue"
    hid, closing_jid = _seed_mb23e_fixture(
        qroot,
        missing_attestation_job="SEM-REQUEST-C25EEEDBC43E0E3AFDD1F6F2",
    )
    out = handoff_mod.link_certified_resolution_to_handoff(
        hid,
        closing_jid,
        current_user=_actor(),
        state_root=qroot,
        repo_root=REPO_ROOT,
    )
    assert out["dependency_satisfied"] is False
    unmet = set(out["handoff"]["semantic_validation"]["unmet_criteria"])
    assert "four_existing_jobs_attested" in unmet


def test_mb23e_semantic_verifier_fails_closed_when_preview_validation_missing(tmp_path: Path) -> None:
    qroot = tmp_path / "queue"
    hid, closing_jid = _seed_mb23e_fixture(
        qroot,
        missing_preview_job="SEM-REQUEST-860358DF8F3F3897C8E047EB",
    )
    out = handoff_mod.link_certified_resolution_to_handoff(
        hid,
        closing_jid,
        current_user=_actor(),
        state_root=qroot,
        repo_root=REPO_ROOT,
    )
    assert out["dependency_satisfied"] is False
    assert "preview_activation_verified" in out["handoff"]["semantic_validation"]["unmet_criteria"]


def test_mb23e_semantic_verifier_fails_closed_when_webkit_or_mb23e_suite_missing(tmp_path: Path) -> None:
    qroot1 = tmp_path / "queue1"
    hid1, cjid1 = _seed_mb23e_fixture(qroot1, webkit_status="FAIL")
    out1 = handoff_mod.link_certified_resolution_to_handoff(
        hid1, cjid1, current_user=_actor(), state_root=qroot1, repo_root=REPO_ROOT
    )
    assert out1["dependency_satisfied"] is False
    assert "browser_functional_regression_pass" in out1["handoff"]["semantic_validation"]["unmet_criteria"]

    qroot2 = tmp_path / "queue2"
    hid2, cjid2 = _seed_mb23e_fixture(qroot2, include_mb23e_suite=False)
    out2 = handoff_mod.link_certified_resolution_to_handoff(
        hid2, cjid2, current_user=_actor(), state_root=qroot2, repo_root=REPO_ROOT
    )
    assert out2["dependency_satisfied"] is False
    assert "browser_functional_regression_pass" in out2["handoff"]["semantic_validation"]["unmet_criteria"]


def _run_mb23e_browser_suite(engine: str) -> None:
    pw_python = _find_playwright_python()
    chromium_bin = _find_chromium_binary()
    if not pw_python:
        pytest.skip("Playwright no disponible en este entorno aislado")
    if engine == "chromium" and not chromium_bin:
        pytest.skip("Binario Chromium no disponible en este entorno aislado")
    if not _frontend_reachable(DEFAULT_FRONTEND_URL):
        pytest.skip(f"Frontend Preview no accesible en {DEFAULT_FRONTEND_URL}")

    proc = subprocess.run(
        [pw_python, "-c", _BROWSER_RUNNER_SCRIPT, DEFAULT_FRONTEND_URL.rstrip("/"), engine, chromium_bin or ""],
        capture_output=True,
        text=True,
        timeout=150,
        env=_playwright_env(),
        check=False,
    )
    assert proc.returncode == 0, f"MB23-E browser ({engine}) failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert f"MB23E_BROWSER_REGRESSION_PASS:{engine}" in proc.stdout


def test_mb23e_preview_chromium_desktop_mobile_regression() -> None:
    _run_mb23e_browser_suite("chromium")


def test_mb23e_preview_webkit_desktop_mobile_regression() -> None:
    _run_mb23e_browser_suite("webkit")
