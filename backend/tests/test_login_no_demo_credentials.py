from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "frontend"
LOGIN = FRONTEND / "src" / "pages" / "Login.js"


def test_login_page_has_no_demo_credentials():
    text = LOGIN.read_text(encoding="utf-8")
    for token in ("Credenciales de prueba", "admin@inventario.com", "CONFIGURAR_PASSWORD_SEGURA"):
        assert token not in text


def test_demo_credentials_guard_runs_in_prebuild():
    pkg = (FRONTEND / "package.json").read_text(encoding="utf-8")
    assert "node scripts/validate_no_demo_credentials.js" in pkg


def test_demo_credentials_guard_passes():
    result = subprocess.run(
        ["node", "scripts/validate_no_demo_credentials.js"],
        cwd=FRONTEND, capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "DEMO_CREDENTIALS_GUARD=PASS" in result.stdout
