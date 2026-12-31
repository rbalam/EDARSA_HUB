"""Prueba obligatoria de regresión ejecutable en navegadores reales (Chromium + WebKit/Safari) para M3.

Detecta en navegadores reales:
- `TypeError: isTransientError is not a function` o cualquier `pageerror` fatal durante /login.
- Incoherencias de exportación/importación Webpack entre `authRecovery.js`, `api.js` y `AuthContext.jsx`.
- Preservación de sesión ante fallas transitorias (`503` y Cloudflare `520`) sin expulsión al login.
- Comportamiento fail-closed ante sesión revocada (`401` + refresh `401`) limpiando sesión y redirigiendo a `/login`.
- Manejo limpio de errores estructurados (`503` / `520` / `401`) y login exitoso con navegación a `/tablero-ejecutivo`.
- Compatibilidad real en Chromium y WebKit (motor Safari).

No toca Producción ni credenciales reales (usa rutas interceptadas de Playwright sobre el frontend real).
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


def _run_browser_suite(engine: str) -> None:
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
                elif ENGINE == "webkit":
                    browser = p.webkit.launch(headless=True)
                else:
                    raise RuntimeError(f"Unsupported engine: {{ENGINE}}")
                try:
                    cached_user = {{
                        "id": "11111111-1111-1111-1111-111111111111",
                        "usuario_id": 8,
                        "email": "m3@edarsa.test",
                        "role": "Usuario",
                        "name": "Usuario M3",
                    }}

                    def cors_headers(route):
                        origin = route.request.headers.get("origin") or BASE_URL
                        req_headers = route.request.headers.get("access-control-request-headers")
                        allow_headers = req_headers or "Authorization,Content-Type,X-Requested-With,Cache-Control,Pragma,Accept"
                        return {{
                            "Access-Control-Allow-Origin": origin,
                            "Access-Control-Allow-Credentials": "true",
                            "Access-Control-Allow-Methods": "GET,POST,PUT,DELETE,PATCH,OPTIONS",
                            "Access-Control-Allow-Headers": allow_headers,
                            "Vary": "Origin",
                        }}

                    def fulfill_cors(route, *, status=200, content_type="application/json", body="{{}}"):
                        if route.request.method == "OPTIONS":
                            return route.fulfill(status=200, headers=cors_headers(route), body="")
                        return route.fulfill(
                            status=status,
                            content_type=content_type,
                            headers=cors_headers(route),
                            body=body,
                        )

                    # Escenario 1: /login anonimo (401 en /auth/me y /auth/refresh) + submit con 503 estructurado
                    ctx1 = browser.new_context()
                    page1 = ctx1.new_page()
                    page1_errors = []
                    page1.on("pageerror", lambda err: page1_errors.append(str(err)))

                    def handle_anon_api(route):
                        url = route.request.url
                        if "/api/auth/me" in url:
                            return fulfill_cors(route, status=401, body=json.dumps({{"detail": "Not authenticated"}}))
                        if "/api/auth/refresh" in url:
                            return fulfill_cors(route, status=401, body=json.dumps({{"detail": "No refresh token"}}))
                        if "/api/auth/login" in url:
                            return fulfill_cors(
                                route,
                                status=503,
                                body=json.dumps({{"detail": {{"error_code": "AUTH_BACKEND_UNAVAILABLE", "message": "Servicio temporalmente no disponible"}}}}),
                            )
                        return fulfill_cors(route, status=200, body="{{}}")

                    page1.route("**/api/**", handle_anon_api)
                    page1.goto(f"{{BASE_URL}}/login", wait_until="networkidle", timeout=45000)
                    page1.wait_for_timeout(800)
                    assert page1.locator('[data-testid="login-page"]').is_visible(), f"[{{ENGINE}}] Login page did not render"

                    page1.fill('input[type="email"], input[name="email"]', 'probe.m3@edarsa.test')
                    page1.fill('input[type="password"], input[name="password"]', 'TestPass123!')
                    page1.click('button[type="submit"]')
                    page1.wait_for_timeout(1000)
                    assert not page1_errors, f"[{{ENGINE}}] Fatal pageerrors on /login: {{page1_errors}}"
                    ctx1.close()

                    # Escenario 2: Sesion cacheada + Cloudflare 520 en /auth/me -> preserva sesion, cero pageerror
                    ctx2 = browser.new_context()
                    page2 = ctx2.new_page()
                    page2_errors = []
                    page2.on("pageerror", lambda err: page2_errors.append(str(err)))
                    page2.add_init_script(
                        "window.sessionStorage.setItem('user', " + json.dumps(json.dumps(cached_user)) + ");"
                        "window.sessionStorage.setItem('edarsa_memory_token', 'tok-cached');"
                    )

                    def handle_transient_520(route):
                        url = route.request.url
                        if "/api/auth/me" in url:
                            return fulfill_cors(route, status=520, content_type="text/html", body="<html>Cloudflare 520 Invalid Response</html>")
                        return fulfill_cors(route, status=503, body=json.dumps({{"detail": "Service Unavailable"}}))

                    page2.route("**/api/**", handle_transient_520)
                    page2.goto(f"{{BASE_URL}}/login", wait_until="networkidle", timeout=45000)
                    page2.wait_for_timeout(1200)
                    stored_after_520 = page2.evaluate("() => window.sessionStorage.getItem('user')")
                    assert stored_after_520 is not None, f"[{{ENGINE}}] Cloudflare 520 wiped cached session unexpectedly"
                    assert not page2_errors, f"[{{ENGINE}}] Fatal pageerrors on Cloudflare 520: {{page2_errors}}"
                    ctx2.close()

                    # Escenario 3: Sesion cacheada + 401 revocado (auth/me 401 + refresh 401) -> fail-closed limpia sesion y redirige a /login
                    ctx3 = browser.new_context()
                    page3 = ctx3.new_page()
                    page3_errors = []
                    page3.on("pageerror", lambda err: page3_errors.append(str(err)))
                    seed_once_js = (
                        "if (!window.name.includes('m3_revoked_seeded')) {{"
                        "window.name = 'm3_revoked_seeded';"
                        "window.sessionStorage.setItem('user', " + json.dumps(json.dumps(cached_user)) + ");"
                        "window.sessionStorage.setItem('edarsa_memory_token', 'tok-revoked');"
                        "}}"
                    )
                    page3.add_init_script(seed_once_js)

                    def handle_revoked_401(route):
                        url = route.request.url
                        if "/api/auth/me" in url:
                            return fulfill_cors(route, status=401, body=json.dumps({{"detail": "Sesión revocada"}}))
                        if "/api/auth/refresh" in url:
                            return fulfill_cors(route, status=401, body=json.dumps({{"detail": "Sesión expirada"}}))
                        return fulfill_cors(route, status=401, body=json.dumps({{"detail": "Unauthorized"}}))

                    page3.route("**/api/**", handle_revoked_401)
                    page3.goto(f"{{BASE_URL}}/tablero-ejecutivo", wait_until="domcontentloaded", timeout=45000)
                    page3.wait_for_url("**/login**", timeout=15000)
                    page3.wait_for_load_state("domcontentloaded", timeout=15000)
                    page3.wait_for_timeout(800)
                    stored_after_401 = page3.evaluate("() => window.sessionStorage.getItem('user')")
                    assert stored_after_401 is None, f"[{{ENGINE}}] Revoked 401 failed to clear session fail-closed: {{stored_after_401}}"
                    assert "/login" in page3.url, f"[{{ENGINE}}] Revoked 401 did not redirect to /login: {{page3.url}}"
                    assert not page3_errors, f"[{{ENGINE}}] Fatal pageerrors on revoked 401: {{page3_errors}}"
                    ctx3.close()

                    # Escenario 4: Login exitoso (POST /api/auth/login 200) -> navega a /tablero-ejecutivo sin pageerror
                    ctx4 = browser.new_context()
                    page4 = ctx4.new_page()
                    page4_errors = []
                    page4.on("pageerror", lambda err: page4_errors.append(str(err)))
                    auth_state = {{"logged_in": False}}

                    def handle_login_success(route):
                        url = route.request.url
                        if "/api/auth/login" in url:
                            auth_state["logged_in"] = True
                            return fulfill_cors(
                                route,
                                status=200,
                                body=json.dumps({{"token": "tok-valid-m3", "user": cached_user, "expires_in": 900}}),
                            )
                        if "/api/auth/me" in url:
                            if auth_state["logged_in"]:
                                return fulfill_cors(route, status=200, body=json.dumps(cached_user))
                            return fulfill_cors(route, status=401, body=json.dumps({{"detail": "Not authenticated"}}))
                        if "/api/auth/refresh" in url:
                            return fulfill_cors(route, status=401, body=json.dumps({{"detail": "No refresh token"}}))
                        if "/api/sistema/menus/usuario" in url:
                            return fulfill_cors(route, status=200, body=json.dumps({{"modulos": [], "total": 0, "es_super_admin": False}}))
                        if "/api/sistema/menus/favoritos" in url:
                            return fulfill_cors(route, status=200, body=json.dumps({{"rutas": [], "total": 0, "has_configuracion": False, "usuario_id": "8"}}))
                        return fulfill_cors(route, status=200, body=json.dumps({{"success": True, "data": {{}}}}))

                    page4.route("**/api/**", handle_login_success)
                    page4.goto(f"{{BASE_URL}}/login", wait_until="networkidle", timeout=45000)
                    page4.fill('input[type="email"], input[name="email"]', 'm3@edarsa.test')
                    page4.fill('input[type="password"], input[name="password"]', 'ValidPass123!')
                    page4.click('button[type="submit"]')
                    page4.wait_for_url("**/tablero-ejecutivo**", timeout=15000)
                    page4.wait_for_timeout(800)
                    assert "/tablero-ejecutivo" in page4.url, f"[{{ENGINE}}] Expected navigation to /tablero-ejecutivo, got {{page4.url}}"
                    assert not page4_errors, f"[{{ENGINE}}] Fatal pageerrors after login: {{page4_errors}}"
                    ctx4.close()

                    print(f"BROWSER_M3_REGRESSION_PASS:{{ENGINE}}")
                finally:
                    browser.close()

        run_checks()
        """
    )

    env = os.environ.copy()
    if Path("/pw-browsers").is_dir():
        env.setdefault("PLAYWRIGHT_BROWSERS_PATH", "/pw-browsers")
    proc = subprocess.run(
        [pw_python, "-c", runner],
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
        env=env,
    )
    assert proc.returncode == 0, f"Browser ({engine}) M3 regression test failed:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
    assert f"BROWSER_M3_REGRESSION_PASS:{engine}" in proc.stdout


def test_browser_chromium_login_and_m3_recovery():
    """Valida flujo real de /login y recuperación M3 en Chromium real."""
    _run_browser_suite("chromium")


def test_browser_webkit_safari_login_and_m3_recovery():
    """Valida flujo real de /login y recuperación M3 en WebKit (motor Safari)."""
    _run_browser_suite("webkit")
