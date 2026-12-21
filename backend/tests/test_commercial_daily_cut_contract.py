from pathlib import Path
import subprocess


def test_daily_cut_contract():
    module = Path(__file__).resolve().parents[2] / "frontend/src/pages/commercialPeriodContract.js"
    script = """
import assert from 'node:assert/strict';
import fs from 'node:fs';
const source = fs.readFileSync(process.argv[1]);
const { aplicarContratoPeriodo } = await import('data:text/javascript;base64,' + source.toString('base64'));
const fecha = '2026-12-19';
const base = { ventas: 631420, pax: 662, cheques: 230 };
function apply(actual, date = fecha) {
  return aplicarContratoPeriodo({ periodo: { modo_ventas_dia: true, fecha_operacion: fecha }, totales: base },
    { actual, periodos: { fecha_corte_datos: date }, comparativos: { anual: { var_ventas: -9.2 } } }).totales;
}
assert.equal(apply(base).var_vs_año_ant, -9.2);
for (const diff of [{ventas:996135.74}, {pax:921}, {cheques:323}, {ventas:null}]) {
  assert.equal(apply({...base,...diff}).var_vs_año_ant, null);
}
assert.equal(apply(base,'2026-12-18').en_conciliacion, true);
const row = { id: 'A', ventas: 0, pax: 0, cheques: 0, fecha_operacion: fecha,
  arrastre_pendiente: { ventas: 13151, cheques: 5, pax: 68 } };
const applied = aplicarContratoPeriodo({ periodo: { modo_ventas_dia: true, fecha_operacion: fecha },
  totales: base, unidades: [row] }, {actual:base, periodos:{fecha_corte_datos:fecha}},
  { A: {actual:row, periodos:{fecha_corte_datos:fecha}, proyeccion:{proyeccion_total:46875}} });
assert.equal(applied.unidades[0].arrastre_pendiente.ventas,13151);
assert.equal(applied.unidades[0].proyeccion,null);
assert.equal(applied.totales.en_conciliacion,true);
"""
    subprocess.run(["node", "--input-type=module", "-e", script, str(module)], check=True, timeout=20)


def test_separa_anteriores_fuera_de_turno_y_conserva_la_operacion_activa():
    from datetime import date, datetime
    from modules.comercial_analytics.repository_operational import build_current_operation

    prev, today = date(2026, 12, 20), date(2026, 12, 21)
    def context(unit):
        before = unit == "A"
        return dict(fecha_operacion=prev if before else today,
                    timestamp_consulta=datetime(2026, 12, 21, 10, 55),
                    metodo_fecha_operacion="ANTES_PRIMER_TURNO" if before else "TURNO_ACTIVO",
                    turno_operativo_codigo="FUERA_HORARIO" if before else "DIA")

    def read(day, units):
        if day == prev:
            return [dict(unidad_negocio_id="A", fecha_operacion=prev.isoformat(),
                         sistema_origen="SOFTRESTAURANT", ventas_abiertas=13151,
                         propinas_abiertas=100, tickets_abiertos=5, pax_abiertos=68,
                         ventas_cerradas_dia=50811.5, tickets_cerrados_dia=52, pax_cerrados_dia=114)]
        return [dict(unidad_negocio_id="B", fecha_operacion=today.isoformat(),
                     sistema_origen="MPRO", ventas_abiertas=4964, tickets_abiertos=2, pax_abiertos=12)]

    result = build_current_operation(allowed_unit_codes=["A", "B"],
                                     operation_context_resolver=context, sales_reader=read)
    units = {x["unidad_negocio_id"]: x for x in result["items"]}
    assert units["A"]["arrastre_pendiente"] == dict(
        fecha_operacion=prev.isoformat(), ventas=13151, propinas=100, cheques=5, pax=68)
    assert not any(units["A"]["operacion_estimada"].values())
    assert result["totales"]["operacion_estimada"] == dict(ventas=4964, propinas=0, cheques=2, pax=12)
    assert result["fecha_operacion_multiple"]
    assert "arrastre_pendiente" not in units["B"]
    nocturnal = build_current_operation(
        allowed_unit_codes=["A"], sales_reader=read,
        operation_context_resolver=lambda u: dict(
            context(u), turno_operativo_codigo="CENA",
            metodo_fecha_operacion="TURNO_CRUZA_MEDIANOCHE_MADRUGADA",
            timestamp_consulta=datetime(2026, 12, 21, 1, 10)))
    assert nocturnal["totales"]["operacion_estimada"]["ventas"] == 13151
    assert "arrastre_pendiente" not in nocturnal["items"][0]
