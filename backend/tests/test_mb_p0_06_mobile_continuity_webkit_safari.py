"""
EDARSAHUB BOS — MB-P0-06 Mobile Continuity & WebKit/Safari Real Browser Suite
=============================================================================
Reutiliza MOBILE-CONTINUITY-R2 y certifica Chromium + WebKit/Safari reales.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
from pathlib import Path
from urllib.request import urlopen

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FRONTEND_SRC = REPO_ROOT / "frontend" / "src"
FRONTEND_BASE_URL = os.environ.get("EDARSAHUB_PREVIEW_FRONTEND_URL", "http://127.0.0.1:3000")


def _preview_frontend_ready() -> bool:
    try:
        with urlopen(f"{FRONTEND_BASE_URL}/", timeout=15) as resp:
            return resp.status == 200
    except Exception:
        return False


def _playwright_python() -> str | None:
    candidates = [Path("/opt/plugins-venv/bin/python"), Path(sys.executable)]
    for candidate in candidates:
        if not candidate.exists():
            continue
        probe = subprocess.run(
            [str(candidate), "-c", "import playwright"],
            capture_output=True,
            text=True,
            check=False,
        )
        if probe.returncode == 0:
            return str(candidate)
    return None


def _playwright_env() -> dict[str, str]:
    env = os.environ.copy()
    if Path("/pw-browsers").is_dir():
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", "/pw-browsers")
    return env


def test_mb_p0_06_frontend_hardening_contracts():
    access_svc = (FRONTEND_SRC / "services/accessContextService.js").read_text(encoding="utf-8")
    assert 'import api from "../lib/api"' in access_svc
    assert 'api.get("/auth/access-context"' in access_svc
    assert 'api.post("/auth/access-context/select-unit"' in access_svc
    assert "await fetch(" not in access_svc

    nav_menu = (FRONTEND_SRC / "components/navigation/EnterpriseNavigationMenu.jsx").read_text(encoding="utf-8")
    assert "isTransientError" in nav_menu
    assert "isTransientError(menusError)" in nav_menu

    presupuesto = (FRONTEND_SRC / "components/comercial/PresupuestoVentasPanel.jsx").read_text(encoding="utf-8")
    assert "extractAuthErrorMessage" in presupuesto
    assert "isAuthRevokedError" in presupuesto
    assert "dataRef.current" in presupuesto

    auth_ctx = (FRONTEND_SRC / "contexts/AuthContext.jsx").read_text(encoding="utf-8")
    assert "window.addEventListener('offline', handleOffline)" in auth_ctx
    assert "window.addEventListener('pageshow', handlePageShow)" in auth_ctx

    tablero = (FRONTEND_SRC / "pages/TableroEjecutivo.js").read_text(encoding="utf-8")
    assert "window.addEventListener('pageshow', handlePageShow)" in tablero


def _run_mobile_continuity_browser(engine: str) -> None:
    if not _preview_frontend_ready():
        pytest.skip(f"Frontend Preview no disponible en {FRONTEND_BASE_URL}")
    pw_python = _playwright_python()
    if not pw_python:
        pytest.skip("Playwright Python no disponible en el runtime")

    runner = textwrap.dedent(
        f"""
        import json
        from playwright.sync_api import sync_playwright

        ENGINE = {engine!r}
        BASE_URL = {FRONTEND_BASE_URL!r}

        def fulfill_cors(route, status=200, body=None, content_type="application/json"):
            origin = route.request.headers.get("origin") or BASE_URL
            headers = {{
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Credentials": "true",
                "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,OPTIONS",
                "Access-Control-Allow-Headers": "Authorization,Content-Type,X-Requested-With",
                "Content-Type": content_type,
            }}
            if route.request.method == "OPTIONS":
                route.fulfill(status=204, headers=headers, body="")
                return
            route.fulfill(status=status, headers=headers, body=body or "{{}}")

        def build_mock_dashboard(ventas_val):
            return json.dumps({{
                "success": True,
                "data": {{
                    "resumen": {{
                        "ventas_total": ventas_val,
                        "tickets_total": 120,
                        "pax_total": 240,
                        "cheque_promedio": round(ventas_val / 120.0, 2),
                        "pax_promedio": round(ventas_val / 240.0, 2),
                    }},
                    "unidades": [
                        {{
                            "unidad_negocio_pk": "130MID",
                            "codigo": "130MID",
                            "nombre": "130° Mérida",
                            "ventas_total": ventas_val,
                            "tickets_total": 120,
                            "pax_total": 240,
                        }}
                    ],
                    "periodo": {{
                        "fecha_inicio": "2026-12-01",
                        "fecha_fin": "2026-12-18",
                        "fecha_corte": "2026-12-18",
                        "incluir_dia_actual": True,
                    }},
                }},
            }})

        def build_mock_presupuestos(monto):
            return json.dumps({{
                "success": True,
                "data": {{
                    "fecha_referencia": "2026-12-18",
                    "puede_editar": False,
                    "resumen": {{
                        "venta_real": monto,
                        "presupuesto_periodo": monto,
                        "cumplimiento_pct": 100.0,
                        "variacion_monto": 0.0,
                        "estado": "EN_META",
                    }},
                    "unidades": [],
                }},
            }})

        SEED_JS = (
            "sessionStorage.setItem('edarsa_session_user', JSON.stringify({{"
            "id:'u-mobile-1',email:'mobile@edarsa.test',name:'Mobile Cert',role:'ADMIN',"
            "permisos:['COMERCIAL_VER','DASHBOARD_VER'],unidad_negocio_id:'u1',unidad_negocio_nombre:'130° Mérida'"
            "}}));"
            "sessionStorage.setItem('edarsa_memory_token','fake-jwt-mobile-cert');"
            "window.__edarsaResumedEvents=0;"
            "window.addEventListener('edarsa:session-resumed',()=>{{window.__edarsaResumedEvents+=1;}});"
        )

        RESUME_JS = (
            "(()=>{{const ev=new Event('pageshow');"
            "Object.defineProperty(ev,'persisted',{{value:true}});"
            "window.dispatchEvent(ev);window.dispatchEvent(new Event('online'));}})()"
        )

        with sync_playwright() as p:
            if ENGINE == "chromium":
                browser = p.chromium.launch(headless=True, executable_path="/usr/bin/chromium")
            else:
                browser = p.webkit.launch(headless=True)

            try:
                # Scenario 1 (Mobile 390x844): suspend/resume + reconnect + structured 503/520
                ctx1 = browser.new_context(viewport={{"width": 390, "height": 844}})
                page1 = ctx1.new_page()
                page1_errors = []
                page1.on("pageerror", lambda e: page1_errors.append(str(e)))
                page1.add_init_script(SEED_JS)

                state1 = {{"fail_transient": False, "me_calls": 0}}

                def handle_api_1(route):
                    url = route.request.url
                    if "/api/auth/me" in url:
                        state1["me_calls"] += 1
                        if state1["fail_transient"]:
                            return fulfill_cors(
                                route,
                                status=503,
                                body=json.dumps({{"detail": {{"error_code": "AUTH_BACKEND_UNAVAILABLE", "message": "Servicio temporalmente no disponible"}}}}),
                            )
                        return fulfill_cors(
                            route,
                            status=200,
                            body=json.dumps({{
                                "id": "u-mobile-1",
                                "email": "mobile@edarsa.test",
                                "name": "Mobile Cert",
                                "role": "ADMIN",
                                "permisos": ["COMERCIAL_VER", "DASHBOARD_VER"],
                            }}),
                        )
                    if "/api/auth/access-context" in url:
                        return fulfill_cors(
                            route,
                            status=200,
                            body=json.dumps({{
                                "usuario": {{"id": "u-mobile-1", "email": "mobile@edarsa.test"}},
                                "unidades": [{{"unidad_negocio_id": "u1", "codigo": "130MID", "nombre": "130° Mérida"}}],
                                "unidad_activa": {{"unidad_negocio_id": "u1", "codigo": "130MID", "nombre": "130° Mérida"}},
                                "permisos": ["COMERCIAL_VER", "DASHBOARD_VER"],
                            }}),
                        )
                    if "/api/sistema/menus/usuario" in url:
                        if state1["fail_transient"]:
                            return fulfill_cors(route, status=520, body="Cloudflare 520")
                        return fulfill_cors(
                            route,
                            status=200,
                            body=json.dumps({{
                                "menus": [
                                    {{
                                        "id": "m-comercial",
                                        "codigo": "COMERCIAL",
                                        "nombre": "Comercial",
                                        "ruta": "/tablero-ejecutivo",
                                        "modulo": "COMERCIAL",
                                        "icono": "BarChart3",
                                        "orden": 1,
                                    }}
                                ]
                            }}),
                        )
                    if "/api/sistema/menus/favoritos" in url:
                        return fulfill_cors(route, status=200, body=json.dumps({{"rutas": [], "total": 0}}))
                    if "/api/v2/comercial/presupuestos/resumen" in url:
                        if state1["fail_transient"]:
                            return fulfill_cors(
                                route,
                                status=503,
                                body=json.dumps({{"detail": {{"error_code": "PRESUPUESTO_TEMP_UNAVAILABLE", "message": "Corte temporal SQL"}}}}),
                            )
                        return fulfill_cors(route, status=200, body=build_mock_presupuestos(125000.0))
                    if "/api/v2/comercial/dashboard" in url or "/api/v2/comercial/operacion-en-curso" in url:
                        if state1["fail_transient"]:
                            return fulfill_cors(route, status=520, body="Cloudflare 520")
                        return fulfill_cors(route, status=200, body=build_mock_dashboard(125000.0))
                    if "/api/v2/comercial/periodos/disponibles" in url:
                        return fulfill_cors(route, status=200, body=json.dumps({{"success": True, "periodos": []}}))
                    return fulfill_cors(route, status=200, body=json.dumps({{"success": True, "data": {{}}}}))

                page1.route("**/api/**", handle_api_1)
                page1.goto(f"{{BASE_URL}}/tablero-ejecutivo", wait_until="domcontentloaded", timeout=45000)
                page1.wait_for_timeout(1500)
                assert "/login" not in page1.url, f"[{{ENGINE}}] Unexpected redirect to /login: {{page1.url}}"

                state1["fail_transient"] = True
                page1.evaluate("window.dispatchEvent(new Event('offline'))")
                page1.wait_for_timeout(300)

                state1["fail_transient"] = False
                me_before = state1["me_calls"]
                page1.evaluate(RESUME_JS)
                page1.wait_for_timeout(1200)
                resumed_count = page1.evaluate("window.__edarsaResumedEvents")
                assert "/login" not in page1.url, f"[{{ENGINE}}] False logout after resume!"
                assert state1["me_calls"] > me_before, f"[{{ENGINE}}] Expected /api/auth/me on resume"
                assert resumed_count >= 1, f"[{{ENGINE}}] Expected edarsa:session-resumed, got {{resumed_count}}"
                assert not page1_errors, f"[{{ENGINE}}] Fatal pageerrors: {{page1_errors}}"
                ctx1.close()

                # Scenario 2 (Desktop 1440x900): 503 menu -> connection-error -> retry -> OK
                ctx2 = browser.new_context(viewport={{"width": 1440, "height": 900}})
                page2 = ctx2.new_page()
                page2_errors = []
                page2.on("pageerror", lambda e: page2_errors.append(str(e)))
                page2.add_init_script(SEED_JS)

                state2 = {{"menu_mode": "503"}}

                def handle_api_2(route):
                    url = route.request.url
                    if "/api/auth/me" in url:
                        return fulfill_cors(route, status=200, body=json.dumps({{"id": "u-mobile-1", "email": "mobile@edarsa.test", "name": "Mobile Cert", "role": "ADMIN", "permisos": ["COMERCIAL_VER"]}}))
                    if "/api/auth/access-context" in url:
                        return fulfill_cors(route, status=200, body=json.dumps({{"usuario": {{"id": "u-mobile-1"}}, "unidades": [{{"unidad_negocio_id": "u1", "codigo": "130MID", "nombre": "130° Mérida"}}], "unidad_activa": {{"unidad_negocio_id": "u1", "codigo": "130MID", "nombre": "130° Mérida"}}, "permisos": ["COMERCIAL_VER"]}}))
                    if "/api/sistema/menus/usuario" in url:
                        if state2["menu_mode"] == "503":
                            return fulfill_cors(route, status=503, body=json.dumps({{"detail": "SQL temporalmente no disponible"}}))
                        return fulfill_cors(route, status=200, body=json.dumps({{"menus": [{{"id": "m-comercial", "codigo": "COMERCIAL", "nombre": "Comercial", "ruta": "/tablero-ejecutivo", "modulo": "COMERCIAL", "icono": "BarChart3", "orden": 1}}]}}))
                    if "/api/sistema/menus/favoritos" in url:
                        return fulfill_cors(route, status=200, body=json.dumps({{"rutas": [], "total": 0}}))
                    return fulfill_cors(route, status=200, body=json.dumps({{"success": True, "data": {{}}}}))

                page2.route("**/api/**", handle_api_2)
                page2.goto(f"{{BASE_URL}}/tablero-ejecutivo", wait_until="domcontentloaded", timeout=45000)
                page2.wait_for_selector('[data-testid="enterprise-menu-connection-error"]', timeout=15000)
                assert page2.locator('[data-testid="enterprise-menu-no-authorized"]').count() == 0

                state2["menu_mode"] = "ok"
                page2.click('[data-testid="enterprise-menu-retry"]')
                page2.wait_for_timeout(1000)
                assert page2.locator('[data-testid="enterprise-menu-connection-error"]').count() == 0
                assert not page2_errors, f"[{{ENGINE}}] Pageerrors on menu recovery: {{page2_errors}}"
                ctx2.close()

                # Scenario 3 (Desktop 1440x900): Real 403 on menus must NOT show connection-error
                ctx3 = browser.new_context(viewport={{"width": 1440, "height": 900}})
                page3 = ctx3.new_page()
                page3_errors = []
                page3.on("pageerror", lambda e: page3_errors.append(str(e)))
                page3.add_init_script(SEED_JS)

                def handle_api_3(route):
                    url = route.request.url
                    if "/api/auth/me" in url:
                        return fulfill_cors(route, status=200, body=json.dumps({{"id": "u-mobile-1", "email": "mobile@edarsa.test", "role": "USER", "permisos": []}}))
                    if "/api/auth/access-context" in url:
                        return fulfill_cors(route, status=200, body=json.dumps({{"usuario": {{"id": "u-mobile-1"}}, "unidades": [], "permisos": []}}))
                    if "/api/sistema/menus/usuario" in url:
                        return fulfill_cors(route, status=403, body=json.dumps({{"detail": "Permiso denegado"}}))
                    if "/api/sistema/menus/favoritos" in url:
                        return fulfill_cors(route, status=200, body=json.dumps({{"rutas": [], "total": 0}}))
                    return fulfill_cors(route, status=200, body=json.dumps({{"success": True, "data": {{}}}}))

                page3.route("**/api/**", handle_api_3)
                page3.goto(f"{{BASE_URL}}/tablero-ejecutivo", wait_until="domcontentloaded", timeout=45000)
                page3.wait_for_selector('[data-testid="enterprise-menu-no-authorized"]', timeout=15000)
                assert page3.locator('[data-testid="enterprise-menu-connection-error"]').count() == 0
                assert not page3_errors, f"[{{ENGINE}}] Pageerrors on 403 menu: {{page3_errors}}"
                ctx3.close()

                # Scenario 4 (Mobile 390x844): Real revoked 401 + refresh 401 -> fail-closed /login
                ctx4 = browser.new_context(viewport={{"width": 390, "height": 844}})
                page4 = ctx4.new_page()
                page4_errors = []
                page4.on("pageerror", lambda e: page4_errors.append(str(e)))
                page4.add_init_script(SEED_JS)

                def handle_api_4(route):
                    return fulfill_cors(route, status=401, body=json.dumps({{"detail": "Sesión revocada"}}))

                page4.route("**/api/**", handle_api_4)
                page4.goto(f"{{BASE_URL}}/tablero-ejecutivo", wait_until="domcontentloaded", timeout=45000)
                page4.wait_for_url("**/login**", timeout=15000)
                page4.wait_for_timeout(400)
                assert "/login" in page4.url
                assert page4.evaluate("sessionStorage.getItem('edarsa_session_user')") is None
                assert not page4_errors, f"[{{ENGINE}}] Pageerrors on 401 redirect: {{page4_errors}}"
                ctx4.close()

                print(f"MOBILE_CONTINUITY_MB_P0_06_PASS:{{ENGINE}}")
            finally:
                browser.close()
        """
    )

    proc = subprocess.run(
        [pw_python, "-c", runner],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
        env=_playwright_env(),
    )
    assert proc.returncode == 0, (
        f"Mobile continuity ({engine}) failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    )
    assert f"MOBILE_CONTINUITY_MB_P0_06_PASS:{engine}" in proc.stdout


def test_mb_p0_06_mobile_continuity_chromium_real():
    """Certificación real Chromium (móvil 390x844 + escritorio 1440x900)."""
    _run_mobile_continuity_browser("chromium")


def test_mb_p0_06_mobile_continuity_webkit_safari_real():
    """Certificación real WebKit/Safari (móvil 390x844 + escritorio 1440x900)."""
    _run_mobile_continuity_browser("webkit")
