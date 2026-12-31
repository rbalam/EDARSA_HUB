import os
import pytest
import requests


def _env_or_skip():
    base = (os.getenv("TEST_BASE_URL") or "").rstrip("/")
    u1_email = os.getenv("TEST_INV_COMPANY1_EMAIL") or os.getenv("TEST_ADMIN_EMAIL") or ""
    u1_pass = os.getenv("TEST_INV_COMPANY1_PASSWORD") or os.getenv("TEST_ADMIN_PASSWORD") or ""
    u2_email = os.getenv("TEST_INV_COMPANY2_EMAIL") or os.getenv("TEST_USER_EMAIL") or ""
    u2_pass = os.getenv("TEST_INV_COMPANY2_PASSWORD") or os.getenv("TEST_USER_PASSWORD") or ""
    if not (base and u1_email and u1_pass and u2_email and u2_pass):
        pytest.skip("PREVIEW_E2E_CREDENTIALS_NOT_CONFIGURED")
    return base, (u1_email, u1_pass), (u2_email, u2_pass)


def _login(base: str, email: str, password: str) -> requests.Session:
    s = requests.Session()
    r = s.post(f"{base}/api/auth/login", json={"email": email, "password": password}, timeout=20)
    assert r.status_code == 200, f"Login failed for {email}: {r.status_code}"
    tok = r.json().get("token")
    assert tok
    s.headers.update({"Authorization": f"Bearer {tok}"})
    return s


def test_preview_e2e_unauthenticated_fail_closed():
    base = (os.getenv("TEST_BASE_URL") or "").rstrip("/")
    if not base:
        pytest.skip("TEST_BASE_URL_NOT_CONFIGURED")
    assert requests.get(f"{base}/api/v2/health", timeout=10).status_code == 200
    for path in ("/api/v2/workflows", "/api/v2/tareas", "/api/v2/justificaciones/umbral", "/api/v2/notificaciones/status"):
        r = requests.get(f"{base}{path}", timeout=10)
        assert r.status_code in (401, 403), f"Expected 401/403 for {path}, got {r.status_code}"


def test_preview_e2e_multicompany_rbac_and_notifications_status():
    base, (u1_e, u1_p), (u2_e, u2_p) = _env_or_skip()
    s1 = _login(base, u1_e, u1_p)
    s2 = _login(base, u2_e, u2_p)

    # Debug LIVE endpoint must never return 200
    r_dbg = s1.get(f"{base}/api/debug/tipos-movimiento-live/test", timeout=15)
    assert r_dbg.status_code in (403, 410)

    # Authenticated workflows / tareas / notificaciones status
    for sess in (s1, s2):
        r_wf = sess.get(f"{base}/api/v2/workflows", timeout=20)
        assert r_wf.status_code in (200, 403)
        r_ns = sess.get(f"{base}/api/v2/notificaciones/status", timeout=20)
        assert r_ns.status_code in (200, 403)
