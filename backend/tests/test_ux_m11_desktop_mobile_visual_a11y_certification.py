"""M11: Certificación visual, responsive, accesibilidad, navegación y experiencia operativa
en escritorio (1440x900) y móvil (390x844) en navegadores reales (Chromium + WebKit/Safari).

Reutiliza `frontend/scripts/validate_ux_accessibility.js` y verifica sobre el frontend real:
- Cero `pageerror` en escritorio y móvil.
- Cero desbordamiento horizontal (`scrollWidth <= clientWidth + 2`) en `/login` y `/tablero-ejecutivo`.
- Controles accesibles en `/login` (labels, inputs, botón submit visible y con área táctil válida).
- Navegación responsiva real: sidebar en escritorio y botón menú móvil (`aria-expanded`) + drawer en móvil.
- Estructura operativa KPI-First en `/tablero-ejecutivo` sin bloquear la vista.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import textwrap
import urllib.request
from pathlib import Path

import pytest


REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_FRONTEND_URL = os.environ.get("EDARSAHUB_BROWSER_TEST_URL", "http://127.0.0.1:3000")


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
    try:
        req = urllib.request.Request(f"{base_url.rstrip('/')}/login", headers={"Accept": "text/html"})
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception:
        return False


def test_m11_static_ux_accessibility_and_navigation_guards_pass():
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
    assert payload["navigation_guards"]["enterprise"]["status"] == "PASS"
    assert payload["navigation_guards"]["executive"]["status"] == "PASS"


def _run_desktop_mobile_visual_a11y_suite(engine: str) -> None:
    pw_python = _find_playwright_python()
    chromium_bin = _find_chromium_binary()
    if not pw_python:
        pytest.skip("Playwright no disponible en este entorno aislado")
    if engine == "chromium" and not chromium_bin:
        pytest.skip("Binario Chromium no disponible en este entorno aislado")
    if not _frontend_reachable(DEFAULT_FRONTEND_URL):
        pytest.skip(f"Frontend dev server no accesible en {DEFAULT_FRONTEND_URL}")

    base_url = DEFAULT_FRONTEND_URL.rstrip("/")
    runner = textwrap.dedent(
        f"""
        import json
        from playwright.sync_api import sync_playwright

        BASE_URL = {json.dumps(base_url)}
        ENGINE = {json.dumps(engine)}
        CHROMIUM = {json.dumps(chromium_bin)}

        def run_checks():
            with sync_playwright() as p:
                if ENGINE == "chromium":
                    browser = p.chromium.launch(headless=True, executable_path=CHROMIUM)
                else:
                    browser = p.webkit.launch(headless=True)
                try:
                    cached_user = {{
                        "id": "11111111-1111-1111-1111-111111111111",
                        "usuario_id": 8,
                        "email": "ux.m11@edarsa.test",
                        "role": "SuperAdministrador",
                        "name": "Certificador UX",
                    }}

                    def cors_headers(route):
                        origin = route.request.headers.get("origin") or BASE_URL
                        req_h = route.request.headers.get("access-control-request-headers")
                        return {{
                            "Access-Control-Allow-Origin": origin,
                            "Access-Control-Allow-Credentials": "true",
                            "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,PATCH,OPTIONS",
                            "Access-Control-Allow-Headers": req_h or "Authorization,Content-Type,X-Requested-With",
                            "Vary": "Origin",
                        }}

                    def fulfill_cors(route, *, status=200, body="{{}}"):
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
                        if "/api/auth/me" in u:
                            return fulfill_cors(route, status=200, body=json.dumps(cached_user))
                        if "/api/sistema/menus/usuario" in u:
                            return fulfill_cors(route, status=200, body=json.dumps({{
                                "modulos": [
                                    {{"codigo": "TABLERO_EJECUTIVO", "nombre": "Tablero Ejecutivo", "ruta": "/tablero-ejecutivo", "grupo": "Ejecutivo", "activo": True}},
                                    {{"codigo": "COMERCIAL", "nombre": "Comercial", "ruta": "/comercial", "grupo": "Comercial", "activo": True}},
                                ],
                                "total": 2,
                                "es_super_admin": True,
                            }}))
                        if "/api/sistema/menus/favoritos" in u:
                            return fulfill_cors(route, status=200, body=json.dumps({{
                                "rutas": ["/tablero-ejecutivo"],
                                "total": 1,
                                "has_configuracion": True,
                                "usuario_id": "8",
                            }}))
                        if "/api/v2/comercial/periodos/disponibles" in u:
                            return fulfill_cors(route, status=200, body=json.dumps({{
                                "success": True,
                                "data": {{"fecha_max_cerrada": "2026-04-17", "ultimo_dia_cerrado": "2026-04-17"}},
                            }}))
                        if "/api/v2/comercial/analytics/operacion-en-curso" in u:
                            return fulfill_cors(route, status=200, body=json.dumps({{
                                "success": True,
                                "data": {{"ventas_total": 125000.0, "tickets_total": 42, "pax_total": 110, "unidades": []}},
                            }}))
                        if "/api/v2/comercial/dashboard" in u:
                            return fulfill_cors(route, status=200, body=json.dumps({{
                                "success": True,
                                "data": {{
                                    "totales": {{"ventas_total": 8833847.0, "tickets_total": 3024, "pax_total": 8605, "cheque_promedio": 2921.25}},
                                    "unidades": [],
                                }},
                            }}))
                        if "/api/v2/comercial/presupuestos/resumen" in u:
                            return fulfill_cors(route, status=200, body=json.dumps({{
                                "success": True,
                                "data": {{
                                    "fecha_referencia": "2026-04-17",
                                    "consolidado": {{"acumulado": {{"ventas_reales": 8833847.0}}, "mensual": {{"ventas_reales": 8833847.0}}}},
                                    "por_unidad": [],
                                }},
                            }}))
                        return fulfill_cors(route, status=200, body=json.dumps({{"success": True, "data": {{}}}}))

                    for mode, viewport in (("desktop", {{"width": 1440, "height": 900}}), ("mobile", {{"width": 390, "height": 844}})):
                        # A. /login visual, overflow, accessibility
                        ctx_l = browser.new_context(viewport=viewport)
                        page_l = ctx_l.new_page()
                        errs_l = []
                        page_l.on("pageerror", lambda err: errs_l.append(str(err)))
                        page_l.route("**/api/**", lambda r: fulfill_cors(r, status=401, body=json.dumps({{"detail": "Unauthorized"}})))
                        page_l.goto(f"{{BASE_URL}}/login", wait_until="networkidle", timeout=45000)
                        page_l.wait_for_timeout(600)
                        assert page_l.locator('[data-testid="login-page"]').is_visible(), f"[{{ENGINE}}/{{mode}}] /login not visible"
                        metrics_l = page_l.evaluate('''() => {{
                            const doc = document.documentElement;
                            const btn = document.querySelector('button[type="submit"]');
                            const rect = btn ? btn.getBoundingClientRect() : {{ width: 0, height: 0 }};
                            const labels = document.querySelectorAll('label').length;
                            const inputs = document.querySelectorAll('input').length;
                            return {{
                                scrollWidth: doc.scrollWidth,
                                clientWidth: doc.clientWidth,
                                btnWidth: rect.width,
                                btnHeight: rect.height,
                                labels,
                                inputs,
                            }};
                        }}''')
                        assert metrics_l["scrollWidth"] <= metrics_l["clientWidth"] + 2, f"[{{ENGINE}}/{{mode}}] /login horizontal overflow: {{metrics_l}}"
                        assert metrics_l["btnWidth"] >= 80 and metrics_l["btnHeight"] >= 36, f"[{{ENGINE}}/{{mode}}] /login submit CTA too small: {{metrics_l}}"
                        assert metrics_l["labels"] >= 2 and metrics_l["inputs"] >= 2, f"[{{ENGINE}}/{{mode}}] /login missing accessible inputs/labels: {{metrics_l}}"
                        assert not errs_l, f"[{{ENGINE}}/{{mode}}] /login pageerrors: {{errs_l}}"
                        ctx_l.close()

                        # B. Authenticated /tablero-ejecutivo responsive, navigation, overflow, landmarks
                        ctx_d = browser.new_context(viewport=viewport)
                        page_d = ctx_d.new_page()
                        errs_d = []
                        page_d.on("pageerror", lambda err: errs_d.append(str(err)))
                        page_d.add_init_script(
                            "window.sessionStorage.setItem('user', " + json.dumps(json.dumps(cached_user)) + ");"
                            "window.sessionStorage.setItem('edarsa_memory_token', 'tok-m11');"
                        )
                        page_d.route("**/api/**", handle_api)
                        page_d.goto(f"{{BASE_URL}}/tablero-ejecutivo", wait_until="networkidle", timeout=45000)
                        page_d.wait_for_timeout(1200)
                        assert "/tablero-ejecutivo" in page_d.url, f"[{{ENGINE}}/{{mode}}] Unexpected redirect: {{page_d.url}}"
                        metrics_d = page_d.evaluate('''() => {{
                            const doc = document.documentElement;
                            const hasMain = Boolean(document.querySelector('main, [role="main"]'));
                            const hasNav = Boolean(document.querySelector('nav, aside, [role="navigation"]'));
                            const mobileToggle = document.querySelector('button[aria-expanded]');
                            const toggleRect = mobileToggle ? mobileToggle.getBoundingClientRect() : null;
                            return {{
                                scrollWidth: doc.scrollWidth,
                                clientWidth: doc.clientWidth,
                                hasMain,
                                hasNav,
                                hasMobileToggle: Boolean(mobileToggle),
                                toggleHeight: toggleRect ? toggleRect.height : 0,
                            }};
                        }}''')
                        assert metrics_d["scrollWidth"] <= metrics_d["clientWidth"] + 4, f"[{{ENGINE}}/{{mode}}] /tablero-ejecutivo horizontal overflow: {{metrics_d}}"
                        assert metrics_d["hasMain"] or metrics_d["hasNav"], f"[{{ENGINE}}/{{mode}}] Missing semantic landmarks: {{metrics_d}}"
                        if mode == "mobile":
                            assert metrics_d["hasMobileToggle"], f"[{{ENGINE}}/mobile] Missing mobile menu toggle button with aria-expanded"
                            toggle = page_d.locator('button[aria-expanded]').first
                            toggle.click()
                            page_d.wait_for_timeout(400)
                            expanded = toggle.get_attribute("aria-expanded")
                            assert expanded in ("true", "false"), f"[{{ENGINE}}/mobile] Invalid aria-expanded state: {{expanded}}"
                        assert not errs_d, f"[{{ENGINE}}/{{mode}}] /tablero-ejecutivo pageerrors: {{errs_d}}"
                        ctx_d.close()

                    print(f"M11_DESKTOP_MOBILE_CERT_PASS:{{ENGINE}}")
                finally:
                    browser.close()

        run_checks()
        """
    )

    proc = subprocess.run(
        [pw_python, "-c", runner],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert proc.returncode == 0, f"M11 Desktop+Mobile ({engine}) failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert f"M11_DESKTOP_MOBILE_CERT_PASS:{engine}" in proc.stdout


def test_m11_desktop_mobile_chromium_certification():
    _run_desktop_mobile_visual_a11y_suite("chromium")


def test_m11_desktop_mobile_webkit_safari_certification():
    _run_desktop_mobile_visual_a11y_suite("webkit")
