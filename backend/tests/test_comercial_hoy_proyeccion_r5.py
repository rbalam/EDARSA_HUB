from pathlib import Path
import subprocess


def test_proyeccion_comercial_hoy():
    module = Path(__file__).resolve().parents[2] / "frontend/src/pages/commercialPeriodContract.js"
    script = """
import assert from 'node:assert/strict';
import fs from 'node:fs';
const source = fs.readFileSync(process.argv[1]);
const {proyeccionComercialHoy: leer} = await import('data:text/javascript;base64,' + source.toString('base64'));
const fecha = '2026-12-21';
const actual = { ventas:80644.99, pax:88, cheques:28 };
const base = { ventas_periodo:80644.99, pax_total:88, cheques_total:28 };
const unidad = {actual, proyeccion_total:121628.85};
const c = {periodos:{fecha_corte_datos:fecha}, actual, proyeccion:{por_unidad:{A:unidad}, corte_local:fecha+'T16:30:00'}};
assert.equal(leer(c,'A',fecha,base).importe,121628.85);
for (const cambio of [{ventas_periodo:80645},{pax_total:0},{cheques_total:null}])
  assert.equal(leer(c,'A',fecha,{...base,...cambio}).estado,'EN_CONCILIACION');
assert.equal(leer(c,'B',fecha,base).estado,'EN_CONCILIACION');
assert.equal(leer(c,'A','2026-12-20',base).estado,'EN_CONCILIACION');
unidad.proyeccion_total=null;
assert.equal(leer(c,'A',fecha,base).estado,'SIN_BASE');
"""
    subprocess.run(["node", "--input-type=module", "-e", script, str(module)], check=True)
