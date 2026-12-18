"""Contrato P0 Audit Relay: reutiliza mecanismo canónico de credenciales GitHub sin crear credenciales paralelas ni exponer secretos."""
from __future__ import annotations

import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
RECOVERY_SCRIPT = REPO_ROOT / "tools/bootstrap/recover_preview_runtime.sh"


def test_recover_preview_runtime_preserves_canonical_audit_relay_credentials():
    src = RECOVERY_SCRIPT.read_text(encoding="utf-8")
    assert "ensure_audit_relay_canonical_credentials()" in src
    assert "store --file=$cred_file" in src
    assert "credential.${evidence_url}.useHttpPath" in src
    assert "EDARSAHUB_AUDIT_EVIDENCE.git" in src
    # Nunca imprimir ni crear credenciales hardcodeadas
    assert "ghp_" not in src
    assert "github_pat_" not in src
    assert "cat \"$cred_file\"" not in src

    # Validar sintaxis bash limpia
    proc = subprocess.run(["bash", "-n", str(RECOVERY_SCRIPT)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"bash -n failed: {proc.stderr}"


def test_ensure_audit_relay_canonical_credentials_aligns_isolated_repo_without_secrets(tmp_path):
    """Ejecuta la función real sobre un repo git temporal aislado (sin tocar /data/db ni /root)."""
    fake_repo = tmp_path / "relay_repo"
    fake_repo.mkdir()
    subprocess.check_call(["git", "-C", str(fake_repo), "init", "-q"])
    # Simular el fallo real: socket cache muerto heredado
    subprocess.check_call([
        "git", "-C", str(fake_repo), "config", "--local",
        "credential.helper", "cache --timeout=604800 --socket=/nonexistent/dead.sock",
    ])
    fake_cred = tmp_path / "canonical-store"
    fake_cred.write_text("# placeholder-not-a-secret\n", encoding="utf-8")

    # Extraer y ejecutar únicamente la función en subshell aislado
    bash_cmd = (
        f"source <(sed -n '/^ensure_audit_relay_canonical_credentials()/,/^}}/p' {str(RECOVERY_SCRIPT)!r}) && "
        f"EDARSAHUB_AUDIT_RELAY_REPO={str(fake_repo)!r} "
        f"EDARSAHUB_GIT_CREDENTIALS_FILE={str(fake_cred)!r} "
        f"ensure_audit_relay_canonical_credentials"
    )
    proc = subprocess.run(["bash", "-c", bash_cmd], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    assert "AUDIT_RELAY_CREDENTIALS=CANONICAL_STORE_ALIGNED" in proc.stdout

    helpers = subprocess.check_output(
        ["git", "-C", str(fake_repo), "config", "--local", "--get-all", "credential.helper"],
        text=True,
    ).splitlines()
    assert f"store --file={fake_cred}" in helpers
    assert not any("dead.sock" in h for h in helpers)

    use_http_path = subprocess.check_output(
        [
            "git", "-C", str(fake_repo), "config", "--local", "--get",
            "credential.https://github.com/rbalam/EDARSAHUB_AUDIT_EVIDENCE.git.useHttpPath",
        ],
        text=True,
    ).strip()
    assert use_http_path == "false"
