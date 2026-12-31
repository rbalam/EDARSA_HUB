"""MMB15 contract tests — Customer Commercial Experience (Mi Cuenta EDARSA)."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_mmb15_mi_cuenta_contract_parses_and_enforces_10_sections_and_rbac_fail_closed():
    target = REPO_ROOT / "frontend/src/services/miCuentaCommercialContract.js"
    src = target.read_text(encoding="utf-8")
    parse_js = (
        "const fs = require('fs');"
        "const parser = require('/app/frontend/node_modules/@babel/parser');"
        "const src = fs.readFileSync(process.argv[1], 'utf8');"
        "parser.parse(src, { sourceType: 'module', plugins: ['jsx'] });"
        "const stripped = src.replace(/export\\s+const\\s+/g, 'const ').replace(/export\\s+function\\s+/g, 'function ');"
        "const fn = new Function(stripped + '; return { MI_CUENTA_REQUIRED_SECTIONS, buildMiCuentaPresentationState };');"
        "const mod = fn();"
        "const out = {"
        "  count: mod.MI_CUENTA_REQUIRED_SECTIONS.length,"
        "  ids: mod.MI_CUENTA_REQUIRED_SECTIONS.map(s => s.id),"
        "  pending: mod.buildMiCuentaPresentationState({ rbacPending: true }).status,"
        "  denied: mod.buildMiCuentaPresentationState({ rbacAuthorized: false }).status,"
        "  errKeep: mod.buildMiCuentaPresentationState({ rbacAuthorized: true, connectionError: '503', backendSummary: { ok: 1 } }).canRenderData,"
        "  ready: mod.buildMiCuentaPresentationState({ rbacAuthorized: true, backendSummary: { ok: 1 } }),"
        "};"
        "console.log(JSON.stringify(out));"
    )
    proc = subprocess.run(["node", "-e", parse_js, str(target)], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
    data = json.loads(proc.stdout)
    assert data["count"] == 10
    assert set(data["ids"]) == {
        "consumo", "presupuestos", "costos", "trabajos_delegados",
        "resultados_certificados", "facturas", "creditos_beneficios",
        "autorizaciones", "privacidad_consentimiento", "aclaraciones",
    }
    assert data["pending"] == "RBAC_PENDING"
    assert data["denied"] == "RBAC_DENIED_FAIL_CLOSED"
    assert data["errKeep"] is True
    assert data["ready"]["parallelPortalCreated"] is False
    assert data["ready"]["tariffsApproved"] is False
