from pathlib import Path
import subprocess


def test_company_options_and_permission_message():
    pages = Path(__file__).resolve().parents[2] / "frontend/src/pages"
    source = (pages / "servidoresUtils.js").read_text(encoding="utf-8")
    view = (pages / "Servidores.js").read_text(encoding="utf-8")
    assert "disabled={option.isAssigned}" in view
    assert "apiCompanyOptions(apiOperationalUnits, apiAssignments)" in view
    checks = """
import assert from "node:assert/strict";
const rows = apiCompanyOptions([{id:6,nombre:"DOGHAUS"},{id:7,nombre:"Otra",unidades_negocio:[{nombre:"Local"}]}],[{empresa_id:"6"}]);
assert.equal(rows.length,2);
assert.equal(rows[0].isAssigned,true);
assert.match(rows[0].label,/DOGHAUS · Ya asignada · Sin unidad/);
assert.equal(rows[1].isAssigned,false);
assert.match(rows[1].label,/Local/);
assert.equal(apiCompanyOptions([{id:6}],[])[0].isAssigned,false);
const denial = permission => formatSafeConnectionError({response:{status:403,data:{detail:{error:"PERMISO_DENEGADO",permiso_requerido:permission,mensaje:"private"}}}});
assert.match(denial("SERVIDORES_EJECUTAR"),/SERVIDORES_EJECUTAR/);
assert.doesNotMatch(denial("other"),/private|other/);
"""
    subprocess.run(["node", "--input-type=module"], input=source + checks,
                   text=True, check=True, timeout=20)
