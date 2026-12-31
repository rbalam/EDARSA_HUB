"""Pruebas aisladas de la conciliación comercial sin red, SQL ni publicaciones."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from modules.inteligencia_comercial.conciliacion_jarvis import (
    consulta_conciliacion, observar_detalle,
)
from tools.mirror_sync import worker_autonomous_continuity as cycle


DAY = "2026-12-19"
SYNC = SimpleNamespace(job_id="sync_comercial_v2", enabled=True, interval_seconds=900, timeout_seconds=600)


def fila(unit, count, detail=0, day=DAY):
    return dict(unidad_codigo=unit, fecha_operacion=day, tickets_kpi=count,
                tickets_detalle=detail, lineas_detalle=detail, delta_tickets=count-detail,
                estado="SINCRONIZADO" if count == detail else
                ("NO_CUADRA_REVISAR" if detail else "PENDIENTE_SIN_DETALLE"))


def lectura(run_id, rows, previous=None, *, status="OK_HEADER_CANONICO", age=5, units=("A", "B")):
    trace = [{"unidad_negocio_id": u, "estatus": "SUCCESS", "detalle_producto_dias": [
        {"fecha_operacion": DAY, "status": status},
    ]} for u in units]
    result = {"detalles_unidades": trace, "unidades_procesadas": len(trace)}
    raw = json.dumps({"metadata": {"result_summary": result}})
    replies = iter([[dict(trace=raw, run_id=run_id, age_seconds=age)], rows])
    return observar_detalle(previous or {}, lambda *_: next(replies), SYNC)


class TestConciliacion(unittest.TestCase):
    def test_dos_unidades_y_relectura(self):
        rows = [fila("A", 15), fila("B", 12)]
        first = lectura("1", rows)
        self.assertEqual(first["estado"], "OBSERVAR")
        self.assertEqual(sum(p["delta_tickets"] for p in first["pendientes"]), 27)
        self.assertEqual(first, lectura("1", rows, first))
        second = lectura("2", rows, first)
        self.assertEqual(second["estado"], "ESCALAR")
        self.assertEqual(second["escalados_ahora"], [["A", DAY], ["B", DAY]])
        self.assertEqual(lectura("3", rows, second)["escalados_ahora"], [])

    def test_resolucion_parcial_reinicio_y_fuera_de_ventana(self):
        first = lectura("1", [fila("A", 15), fila("B", 12)])
        previous = json.loads(json.dumps(first))
        current = lectura("2", [fila("A", 15, 15)], previous, units=("A",))
        self.assertEqual(current["resueltos"], [["A", DAY]])
        self.assertEqual(current["pendientes"], [first["pendientes"][1]])
        self.assertFalse(current["cobertura_completa"])
        self.assertEqual(current["estado"], "SIN_VERIFICAR")
        final = lectura("3", [fila("B", 12, 12)], current, units=("B",))
        self.assertEqual(final["estado"], "CONCILIADO")

    def test_sin_evidencia_o_ceros_no_cierran(self):
        first = lectura("1", [fila("A", 15), fila("B", 12)])
        for rows in ([], [fila("A", 0), fila("B", 0)]):
            partial = lectura("2", rows, first)
            self.assertEqual(partial["pendientes"], first["pendientes"])
            self.assertFalse(partial["cobertura_completa"])

    def test_traza_omitida_no_confirma_persistencia(self):
        rows = [fila("A", 15, 4), fila("B", 12, 14)]
        first = lectura("1", rows)
        self.assertEqual([p["delta_tickets"] for p in first["pendientes"]], [11, -2])
        second = lectura("2", rows, first, status="NO_PROBAR_ABIERTO_REAL")
        self.assertEqual(second["escalados_ahora"], [])
        self.assertEqual(second["estado"], "OBSERVAR")

    def test_fechas_y_duplicados(self):
        with self.assertRaises(ValueError):
            lectura("1", [fila("A", 1), fila("A", 1)])
        with self.assertRaises(ValueError):
            lectura("1", [fila("A", 1, day="2026-12-18")])
        with self.assertRaises(ValueError):
            lectura("1", [], age=1501)

    def test_alcance_por_parametro_y_contrato_web(self):
        sql, params = consulta_conciliacion(DAY, DAY, "A")
        self.assertEqual(params, (DAY, DAY, "A", DAY, DAY, "A"))
        self.assertNotIn("OPENJSON", sql)
        self.assertNotIn("id_transaccion", sql)
        self.assertIn("d.numero_ticket", sql)
        sql, params = consulta_conciliacion(None, None, None, alcance={("X'Y", DAY)})
        self.assertEqual(json.loads(params[0]), [["X'Y", DAY]])
        self.assertNotIn("X'Y", sql)
        self.assertIn("OPENJSON", sql)
        self.assertIn("AJUSTE MPRO: HEADER SIN DETALLE DE PRODUCTO", sql)
        self.assertIn("__ISCAM_AJUSTE_ENCABEZADO__", sql)
        self.assertIn("d.id_transaccion", sql)
        self.assertIn("d.es_kpi_valido = 1", sql)

    def test_concurrencia_no_pisa_resultado_ni_repite_alerta(self):
        rows = [fila("A", 15), fila("B", 12)]
        state = {}
        first = lectura("1", rows)
        second = lectura("2", rows, first)
        sample = (None, dict(second, checked_at_utc="2026-12-20T01:00:00Z"))
        with self.assertLogs(cycle.__name__, level="WARNING") as captured:
            self.assertTrue(cycle._record_commercial_detail(state, sample)["actualizado"])
            stale = cycle._record_commercial_detail(state, (None, first))
        self.assertEqual(len(captured.output), 1)
        self.assertFalse(stale["actualizado"])
        self.assertEqual(stale["escalados_ahora"], [])
        self.assertEqual(state["commercial_detail"]["run_id"], "2")

    def test_ambiente_intervalo_y_falla_sql(self):
        now = datetime(2026, 12, 20, 1, tzinfo=timezone.utc)
        config = SimpleNamespace(jobs={
            SYNC.job_id: SYNC,
            "jarvis_worker_continuity_watchdog": SimpleNamespace(enabled=True, interval_seconds=1800),
        })
        prior = lectura("1", [fila("A", 15), fila("B", 12)])
        state = {"commercial_detail": prior}
        with patch.object(cycle, "load_continuity_state", return_value=state), \
                patch("modules.scheduler_runtime.policy.runtime_environment") as env, \
                patch("modules.scheduler_runtime.policy.runtime_role", return_value="PREVIEW_WEB"), \
                patch("core.scheduler.config.get_scheduler_config", return_value=config), \
                patch("core.sql_first.db.fetch_all_dict_readonly", side_effect=RuntimeError("sensitive")) as fetch:
            for env.return_value in ("PRODUCTION", "UNKNOWN"):
                self.assertIsNone(cycle._observe_commercial_detail(None, now))
            env.return_value = "PREVIEW"
            prior["checked_at_utc"] = "2026-12-20T00:59:00Z"
            self.assertIsNone(cycle._observe_commercial_detail(None, now))
            fetch.assert_not_called()
            prior["checked_at_utc"] = "2026-12-20T00:00:00Z"
            _, result = cycle._observe_commercial_detail(None, now)
            fetch.assert_called_once()
            self.assertNotIn("sensitive", json.dumps(result))
            self.assertEqual(result["estado"], "SIN_VERIFICAR")
            self.assertEqual(result["pendientes"], prior["pendientes"])

    def test_ciclo_conserva_asignaciones_y_detalle_independientes(self):
        from pathlib import Path
        from tempfile import TemporaryDirectory

        key = "a" * 64
        report = {"schema": cycle.handoff_mod.SCHEMA_HANDOFF_RECONCILE,
                  "production_touched": False, "jarvis_observation_keys": [key]}
        recovery = dict(production_touched=False, expired_reservations_reclaimed_count=0,
                        pending_publications_count=0, prepared_packages_drift_ready_count=0)
        successors = dict(production_touched=False, total_successors_activated=0)
        corrections = dict(production_touched=False, recoverable_events_handled_count=0)
        sample = lectura("1", [fila("A", 15), fila("B", 12)])
        sample["checked_at_utc"] = cycle.utc_now()
        with TemporaryDirectory() as tmp, \
                patch.object(cycle, "DEFAULT_STATE_ROOT", Path(tmp)), \
                patch.object(cycle, "_observe_commercial_detail", return_value=(None, sample)), \
                patch.object(cycle, "run_persistent_recovery_stage", return_value=recovery), \
                patch.object(cycle, "run_authorized_successor_activation_stage", return_value=successors), \
                patch.object(cycle, "run_self_correction_bridge_stage", return_value=corrections), \
                patch.object(cycle.handoff_mod, "reconcile_cross_domain_handoffs", return_value=report):
            result = cycle.run_autonomous_continuity_cycle(
                trigger_source=cycle._WATCHDOG_TRIGGER, reconcile_handoffs=True,
            )
            state = cycle.load_continuity_state(Path(tmp))
            assignment = cycle.read_assignment_observations(
                key, state_root=Path(tmp), now_dt=datetime.now(timezone.utc),
            )
        self.assertEqual(assignment["status"], "OBSERVED")
        self.assertFalse(assignment["certified"])
        self.assertEqual(result["commercial_detail"]["estado"], "OBSERVAR")
        self.assertEqual(state["commercial_detail"]["pendientes"], sample["pendientes"])
        self.assertEqual(state["last_cycle"]["commercial_detail"], result["commercial_detail"])
        self.assertFalse(result["production_touched"])


class IntradiaTest(unittest.TestCase):
    def registro(self, state, stamp, rows, run="cierre", intradia=None):
        from modules.inteligencia_comercial.conciliacion_jarvis import validar_intradia
        prior = state.get("commercial_detail", {}).get("checked_at_utc")
        if intradia is None:
            intradia = dict(validar_intradia({(r["unidad"], r["dia"]) for r in rows}, rows),
                            run_id=run)
        detail = lectura(run, [fila("A", 1, 1), fila("B", 1, 1)])
        sample = (prior, dict(detail, checked_at_utc=stamp, intradia=intradia))
        return cycle._record_commercial_detail(state, sample)

    def historico(self):
        # Importes agregados de la comparación SQL del 19 de diciembre.
        return [dict(unidad=u, dia=DAY, edad=600, total=v, suma=v, tickets=t, pax=p,
                     venta_runtime=vr, tickets_runtime=tr, pax_runtime=pr)
                for u, v, t, p, vr, tr, pr in (
                    ("130MID", "180368.81", 45, 124, "198350.00", 42, 121),
                    ("130QRO", "256401.00", 46, 143, "256401.00", 46, 143),
                    ("CIENFUEGOS", "160901.32", 44, 124, "178250.00", 46, 126),
                    ("ESTELAR", "202100.45", 123, 368, "202100.45", 123, 368),
                    ("ORIGEN", "161034.30", 66, 163, "161034.29", 66, 163),
                )]

    def test_escalar_siete_diferencias_sin_repetir(self):
        state, rows = {}, self.historico()
        with self.assertLogs(cycle.__name__, level="WARNING") as logs:
            first = self.registro(state, "1", rows)
            self.assertEqual(first["estado_detalle"], "CONCILIADO")
            self.assertEqual(first["estado"], "ESCALAR")
            self.assertEqual(len(first["escalados_intradia_ahora"]), 7)
            self.assertIn(["ORIGEN", DAY, "venta_runtime"], first["intradia"]["activas"])
            state = json.loads(json.dumps(state))
            stale = cycle._record_commercial_detail(state, (None, {}))
            self.assertFalse(stale["actualizado"])
            self.assertEqual(stale["escalados_intradia_ahora"], [])
            self.assertEqual(self.registro(state, "2", rows)["escalados_intradia_ahora"], [])
        self.assertEqual(len(logs.output), 1)

    def test_resolucion_exige_mismo_par_y_evidencia_vigente(self):
        state, rows = {}, self.historico()
        self.registro(state, "1", rows)
        ok = [dict(r, venta_runtime=r["total"], tickets_runtime=r["tickets"],
                   pax_runtime=r["pax"]) for r in rows]
        other = [dict(r, dia="2026-12-20") for r in ok]
        for i, partial in enumerate(([], other, [dict(r, edad=601) for r in ok],
                                     [dict(r, pax=None) for r in ok]), 2):
            check = self.registro(state, str(i), partial)
            self.assertEqual(check["estado"], "ESCALAR")
            self.assertEqual(check["pendientes_intradia"], 7)
            self.assertFalse(check["cobertura_completa"])
        for i, info in enumerate(({"estado": "SIN_VERIFICAR", "error_type": "ValueError"},
                                  dict(check["intradia"], run_id="distinto",
                                       verificados=[[r["unidad"], DAY] for r in ok])), 6):
            self.assertEqual(self.registro(state, str(i), [], intradia=info)["pendientes_intradia"], 7)
        more = self.registro(state, "8", ok[:1])
        self.assertEqual(len(more["resueltos_intradia_ahora"]), 3)
        self.assertEqual(more["pendientes_intradia"], 4)
        end = self.registro(state, "9", ok)
        self.assertEqual(len(end["resueltos_intradia_ahora"]), 4)
        self.assertEqual(end["estado"], "CONCILIADO")
        self.assertEqual(self.registro(state, "10", ok)["resueltos_intradia_ahora"], [])

    def test_cobertura_parcial_no_certifica_ni_oculta_detalle(self):
        from modules.inteligencia_comercial.conciliacion_jarvis import observar_intradia
        units = [dict(unidad_negocio_id=u, estatus="SUCCESS", detalle_producto_dias=[
            dict(fecha_operacion=DAY, status=s)]) for u, s in (
                ("130QRO", "NO_PROBAR_ABIERTO_REAL"), ("130MID", "YA_CONCILIADO"))]
        raw = json.dumps(dict(metadata=dict(result_summary=dict(
            detalles_unidades=units, unidades_procesadas=len(units)))))
        replies = iter([[dict(trace=raw, run_id="cierre", age_seconds=1)], [self.historico()[1]]])
        sample = observar_intradia(lambda *_: next(replies), SYNC)
        self.assertEqual(sample["unidades_sin_par_abierto"], ["130MID"])
        self.assertEqual(self.registro({}, "1", [], intradia=sample)["estado"], "SIN_VERIFICAR")
        rows = [fila("A", 1), fila("B", 2)]
        detail = lectura("cierre", rows, lectura("otro", rows))
        value = dict(detail, checked_at_utc="2", intradia=sample)
        self.assertEqual(cycle._record_commercial_detail({}, (None, value))["estado"], "ESCALAR")

    def test_observador_del_ciclo_y_cambio_de_cierre(self):
        rows = self.historico()
        units = [dict(unidad_negocio_id=r["unidad"], estatus="SUCCESS", detalle_producto_dias=[
            dict(fecha_operacion=DAY, status="NO_PROBAR_ABIERTO_REAL")]) for r in rows]
        trace = json.dumps(dict(metadata=dict(result_summary=dict(
            detalles_unidades=units, unidades_procesadas=len(units)))))
        log = dict(trace=trace, run_id="uno", age_seconds=1)
        detalle = [fila(r["unidad"], r["tickets"], r["tickets"]) for r in rows]
        state = {}
        config = SimpleNamespace(jobs={
            SYNC.job_id: SYNC,
            "jarvis_worker_continuity_watchdog": SimpleNamespace(enabled=True, interval_seconds=60),
        })
        with patch.object(cycle, "load_continuity_state", return_value=state), \
                patch("modules.scheduler_runtime.policy.runtime_environment", return_value="PREVIEW"), \
                patch("modules.scheduler_runtime.policy.runtime_role", return_value="PREVIEW_WEB"), \
                patch("core.scheduler.config.get_scheduler_config", return_value=config), \
                patch("core.sql_first.db.fetch_all_dict_readonly") as fetch:
            fetch.side_effect = [[log], detalle, [log], rows,
                                 [log], detalle, [dict(log, run_id="dos")], rows]
            for hour in (1, 2):
                now = datetime(2026, 12, 20, hour, tzinfo=timezone.utc)
                sample = cycle._observe_commercial_detail(None, now)
                result = cycle._record_commercial_detail(state, sample)
                self.assertEqual(result["estado"], "ESCALAR")
                self.assertEqual(result["pendientes_intradia"], 7)
                self.assertEqual(result["cobertura_completa"], hour == 1)
            self.assertEqual(result["intradia"]["estado"], "SIN_VERIFICAR")
            self.assertEqual(result["escalados_intradia_ahora"], [])
        blank = [dict(r, total=0, suma=0, tickets=0, pax=0, venta_runtime=0,
                      tickets_runtime=0, pax_runtime=0) for r in rows]
        self.assertEqual(self.registro(state, "3", blank)["pendientes_intradia"], 7)

    def test_cinco_unidades(self):
        from modules.inteligencia_comercial.conciliacion_jarvis import validar_intradia
        rows = [dict(unidad=u, dia=DAY, edad=20, total=100, suma=100, tickets=2, pax=3,
                     venta_runtime=100, tickets_runtime=2, pax_runtime=3)
                for u in ('CIENFUEGOS','ORIGEN','130MID','130QRO','ESTELAR')]
        pares = {(r['unidad'], DAY) for r in rows}
        self.assertEqual(validar_intradia(pares, rows)['estado'], 'CONCILIADO')
        rows[0].update(total=21089.50, suma=21089.50, tickets=9, pax=21,
                       venta_runtime=1670, tickets_runtime=1, pax_runtime=1)
        self.assertEqual(validar_intradia(pares, rows)['diferencias'],
                         [['CIENFUEGOS', DAY, k] for k in ('pax_runtime','tickets_runtime','venta_runtime')])
        rows[0]['edad'] = 601
        self.assertEqual(validar_intradia(pares, rows)['estado'], 'SIN_VERIFICAR')
        with self.assertRaises(ValueError):
            validar_intradia(pares, rows + rows)
