"""Observación de detalle comercial para el ciclo nativo de JARVIS."""
from __future__ import annotations

from datetime import date
import json

from .sync_control import consulta_conciliacion


_ULTIMO_CIERRE = """
SELECT TOP (1) RunID AS run_id, DetallesJSON AS trace,
       DATEDIFF(SECOND, FechaAccion, SYSUTCDATETIME()) AS age_seconds
FROM dbo.Scheduler_BitacoraJobs
WHERE JobName = %s AND Accion = 'FINISH'
ORDER BY FechaAccion DESC, RunID DESC
"""
_OK = {"YA_CONCILIADO", "OK_HEADER_CANONICO"}
_ABIERTO = "NO_PROBAR_ABIERTO_REAL"
_SIN_VENTAS = {"SIN_RUNTIME", "DIA_SIN_VENTAS_CERRADAS"}


def _clave(unidad, fecha):
    codigo = str(unidad or "").strip()
    if not codigo or len(codigo) > 256:
        raise ValueError("UNIDAD_INVALIDA")
    return codigo, date.fromisoformat(str(fecha)[:10]).isoformat()


def _pares_de_cierre(log):
    data = json.loads(log["trace"])["metadata"]["result_summary"]
    unidades = data["detalles_unidades"]
    if (not unidades or data.get("solo_unidades")
            or data["unidades_procesadas"] != len(unidades)):
        raise ValueError("CIERRE_INCOMPLETO")
    trazas = {}
    incompleto = False
    for unidad in unidades:
        dias = unidad.get("detalle_producto_dias") or []
        if unidad.get("estatus") != "SUCCESS" or not dias:
            incompleto = True
            continue
        for dia in dias:
            par = _clave(unidad["unidad_negocio_id"], dia["fecha_operacion"])
            if par in trazas or not dia.get("status"):
                raise ValueError("TRAZA_INVALIDA")
            trazas[par] = dia["status"]
            if (
                dia["status"] not in _OK
                and dia["status"] != _ABIERTO
                and dia["status"] not in _SIN_VENTAS
            ):
                incompleto = True
    if not trazas:
        raise ValueError("SIN_TRAZAS")
    return trazas, incompleto


def _evaluar(anteriores, run_id, trazas, filas, incompleto):
    """Cuantifica diferencias agregadas. No presupone identidad entre folios."""
    abiertos = dict(anteriores)
    vistos = set()
    resueltos = []
    escalados = []
    for fila in filas:
        par = _clave(fila["unidad_codigo"], fila["fecha_operacion"])
        if par in vistos or (par not in trazas and par not in anteriores):
            raise ValueError("ALCANCE_AMBIGUO")
        vistos.add(par)
        previo = anteriores.get(par)
        kpi, det = int(fila["tickets_kpi"]), int(fila["tickets_detalle"])
        if min(kpi, det) < 0 or kpi - det != int(fila["delta_tickets"]):
            raise ValueError("CONTEO_INVALIDO")
        estado = fila["estado"]
        if estado == "SINCRONIZADO" and kpi == det:
            if previo:
                if kpi > 0 and int(fila["lineas_detalle"]) > 0:
                    abiertos.pop(par)
                    resueltos.append(list(par))
                else:
                    incompleto = True
            continue
        if estado not in ("PENDIENTE_SIN_DETALLE", "NO_CUADRA_REVISAR"):
            raise ValueError("ESTADO_INVALIDO")
        # Solo una nueva sincronización de este par puede confirmar persistencia.
        # El día abierto omitido y la relectura del mismo FINISH no avanzan.
        confirma = par in trazas and trazas[par] != _ABIERTO
        previo = previo or {}
        primero = previo.get("first_run_id")
        persistente = previo.get("escalado", False)
        if confirma and primero and primero != run_id and not persistente:
            escalados.append(list(par))
            persistente = True
        abiertos[par] = {
            "unidad": par[0], "fecha": par[1], "estado": estado,
            "tickets_kpi": kpi, "tickets_detalle": det, "delta_tickets": kpi - det,
            "first_run_id": primero or (run_id if confirma else None),
            "last_run_id": run_id if confirma else previo.get("last_run_id"),
            "escalado": persistente,
        }
    sin_ventas = {p for p, estado_traza in trazas.items() if estado_traza in _SIN_VENTAS}
    ausentes = (set(trazas) - sin_ventas).union(anteriores) - vistos
    incompleto = incompleto or not vistos or bool(ausentes)
    activos = [abiertos[p] for p in sorted(abiertos)]
    accion = ("ESCALAR" if any(a["escalado"] for a in activos) else
              "SIN_VERIFICAR" if incompleto else
              "OBSERVAR" if activos else "CONCILIADO")
    return {
        "estado": accion, "run_id": run_id, "cobertura_completa": not incompleto,
        "pares_verificados": len(vistos), "pares_sin_evidencia": len(ausentes),
        "pendientes": activos, "escalados_ahora": escalados, "resueltos": resueltos,
    }


def observar_detalle(previo, fetch, sync):
    """Una lectura del cierre y otra consolidada, sin consultar el POS ni reparar."""
    log, = fetch(_ULTIMO_CIERRE, (sync.job_id,))
    run_id = str(log["run_id"] or "").strip()
    if not run_id or not 0 <= int(log["age_seconds"]) <= sync.interval_seconds + sync.timeout_seconds:
        raise ValueError("CIERRE_NO_VIGENTE")
    trazas, incompleto = _pares_de_cierre(log)
    abiertos = {_clave(p["unidad"], p["fecha"]): p for p in previo.get("pendientes", [])}
    sql, params = consulta_conciliacion(None, None, None, alcance=set(trazas).union(abiertos))
    return _evaluar(abiertos, run_id, trazas, fetch(sql, params), incompleto)

_INTRADIA = """
WITH scope AS (
 SELECT unidad, dia FROM OPENJSON(%s)
 WITH (unidad nvarchar(256) '$[0]', dia date '$[1]')
)
SELECT s.unidad, s.dia, a.snapshot_timestamp,
 DATEDIFF(second,a.snapshot_timestamp,SYSUTCDATETIME()) AS edad,
 a.total_estimado_dia AS total, a.ventas_abiertas + a.ventas_cerradas_dia AS suma,
 a.tickets_abiertos + a.tickets_cerrados_dia AS tickets,
 a.pax_abiertos + a.pax_cerrados_dia AS pax,
 r.ventas_total AS venta_runtime, r.tickets_total AS tickets_runtime, r.pax_total AS pax_runtime
FROM scope s
LEFT JOIN dbo.Comercial_Ventas_Dia_Abiertas_v2 a
 ON a.unidad_negocio_id=s.unidad AND a.fecha_operacion=s.dia
LEFT JOIN dbo.vw_Comercial_KPIs_Diarios_v2_Runtime r
 ON r.unidad_negocio_id=s.unidad AND r.fecha_operacion=s.dia
"""


def validar_intradia(pares, filas):
    from decimal import Decimal
    vistos = set()
    diferencias = []
    pendientes = []
    for row in filas:
        par = _clave(row['unidad'], row['dia'])
        if par not in pares or par in vistos:
            raise ValueError('INTRADIA_AMBIGUO')
        vistos.add(par)
        if row['edad'] is None or not 0 <= row['edad'] <= 600:
            pendientes.append([*par, 'STALE_O_AUSENTE'])
            continue
        campos = ('total','suma','tickets','pax','venta_runtime','tickets_runtime','pax_runtime')
        if any(row[k] is None for k in campos):
            pendientes.append([*par, 'INCOMPLETO'])
            continue
        distintas = [otro for base, otro in (
            ('total', 'suma'), ('total', 'venta_runtime'),
            ('tickets', 'tickets_runtime'), ('pax', 'pax_runtime'),
        ) if Decimal(str(row[base])) != Decimal(str(row[otro]))]
        diferencias.extend([*par, otro] for otro in distintas)
        if not distintas and all(Decimal(str(row[k])) == 0 for k in campos):
            pendientes.append([*par, 'SIN_ACTIVIDAD_VERIFICABLE'])
    pendientes.extend([*p, 'AUSENTE'] for p in sorted(pares - vistos))
    estado = ('DIFERENCIA' if diferencias else 'SIN_VERIFICAR' if pendientes or not pares
              else 'CONCILIADO')
    verificados = pares - {tuple(p[:2]) for p in pendientes}
    return dict(estado=estado, diferencias=sorted(diferencias), pendientes=sorted(pendientes),
                pares=len(pares), verificados=[list(p) for p in sorted(verificados)],
                cobertura_completa=bool(pares) and not pendientes)


def observar_intradia(fetch, sync):
    log, = fetch(_ULTIMO_CIERRE, (sync.job_id,))
    if not log.get('run_id') or not 0 <= int(log['age_seconds']) <= sync.interval_seconds + sync.timeout_seconds:
        raise ValueError('CIERRE_NO_VIGENTE')
    trazas, parcial = _pares_de_cierre(log)
    pares = {p for p, estado in trazas.items() if estado == _ABIERTO}
    filas = fetch(_INTRADIA, (json.dumps(sorted(pares)),)) if pares else []
    resultado = validar_intradia(pares, filas)
    resultado['run_id'] = str(log['run_id']).strip()
    sin_par = sorted({p[0] for p in trazas} - {p[0] for p in pares})
    resultado['unidades_sin_par_abierto'] = sin_par
    if parcial or sin_par:
        resultado['cobertura_completa'] = False
        if resultado['estado'] == 'CONCILIADO':
            resultado['estado'] = 'SIN_VERIFICAR'
    return resultado


SCHEMA_COMMERCIAL_SURVEILLANCE = "edarsahub.jarvis-commercial-surveillance.v1"

_SURVEILLANCE_LOCKS_SQL = """
SELECT JobName, OwnerID, AcquiredAt, HeartbeatAt, LockUntil,
       DATEDIFF(SECOND, HeartbeatAt, SYSUTCDATETIME()) AS hb_age_sec,
       DATEDIFF(SECOND, SYSUTCDATETIME(), LockUntil) AS ttl_sec
FROM dbo.Scheduler_DistributedLocks WITH (NOLOCK)
WHERE JobName LIKE 'sync_comercial%' OR JobName LIKE '%comercial%wake_owner%'
"""

_SURVEILLANCE_RUNS_SQL = """
SELECT TOP (20) JobName, RunID, FechaAccion, Exito, DetallesJSON
FROM dbo.Scheduler_BitacoraJobs WITH (NOLOCK)
WHERE JobName IN ('sync_comercial_v2', 'sync_comercial_abiertas_v2')
  AND Accion = 'FINISH'
ORDER BY FechaAccion DESC, ID DESC
"""

_SURVEILLANCE_OPEN_SQL = """
WITH latest_day AS (
    SELECT MAX(fecha_operacion) AS max_fecha
    FROM dbo.Comercial_Ventas_Dia_Abiertas_v2 WITH (NOLOCK)
)
SELECT a.unidad_negocio_id, a.fecha_operacion,
       COUNT(*) AS row_count,
       MAX(DATEDIFF(MINUTE, a.snapshot_timestamp, SYSUTCDATETIME())) AS age_minutes,
       SUM(CAST(ISNULL(a.ventas_abiertas, 0) AS decimal(19,2))) AS ventas_abiertas,
       SUM(CAST(ISNULL(a.ventas_cerradas_dia, 0) AS decimal(19,2))) AS ventas_cerradas_dia,
       SUM(CAST(ISNULL(a.total_estimado_dia, 0) AS decimal(19,2))) AS total_estimado_dia,
       SUM(ISNULL(a.tickets_abiertos, 0) + ISNULL(a.tickets_cerrados_dia, 0)) AS tickets_total,
       SUM(ISNULL(a.pax_abiertos, 0) + ISNULL(a.pax_cerrados_dia, 0)) AS pax_total
FROM dbo.Comercial_Ventas_Dia_Abiertas_v2 a WITH (NOLOCK)
CROSS JOIN latest_day l
WHERE a.fecha_operacion = l.max_fecha
GROUP BY a.unidad_negocio_id, a.fecha_operacion
"""

_SURVEILLANCE_KPIS_SQL = """
SELECT unidad_negocio_id, fecha_operacion,
       COUNT(*) AS row_count,
       MIN(CAST(ISNULL(ventas_total, 0) AS decimal(19,2))) AS min_ventas,
       MIN(ISNULL(tickets_total, 0)) AS min_tickets,
       MIN(ISNULL(pax_total, 0)) AS min_pax,
       MIN(CAST(ISNULL(propinas_total, 0) AS decimal(19,2))) AS min_propinas,
       SUM(CASE WHEN ISNULL(es_corte_cerrado, 0) = 1
                 AND ISNULL(ventas_total, 0) = 0
                 AND ISNULL(tickets_total, 0) = 0
                 AND ISNULL(pax_total, 0) = 0
                THEN 1 ELSE 0 END) AS zero_closed_rows
FROM dbo.Comercial_KPIs_Diarios_v2 WITH (NOLOCK)
WHERE ISNULL(activo, 1) = 1
  AND fecha_operacion >= DATEADD(DAY, -7, CAST(SYSUTCDATETIME() AS date))
GROUP BY unidad_negocio_id, fecha_operacion
"""


def _parse_run_summary(raw_json):
    if not raw_json:
        return {}
    if isinstance(raw_json, dict):
        data = raw_json
    else:
        try:
            data = json.loads(raw_json)
        except Exception:
            return {}
    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    rs = meta.get("result_summary") if isinstance(meta.get("result_summary"), dict) else {}
    return {
        "status": str(data.get("status") or rs.get("estatus_general") or "").strip().lower(),
        "unidades_exitosas": rs.get("unidades_exitosas"),
        "unidades_fallidas": rs.get("unidades_fallidas"),
        "detalle_producto_fallidos": rs.get("detalle_producto_fallidos"),
        "pagos_iscam_fallidos": rs.get("pagos_iscam_fallidos"),
    }


def evaluar_salud_scheduler_comercial(
    *,
    locks,
    recent_runs,
    open_rows,
    kpi_rows,
    detalle=None,
    intradia=None,
    expected_units=5,
    stale_open_minutes=20,
    orphan_lock_seconds=180,
    recurrent_window_runs=6,
    recurrent_failure_threshold=3,
):
    """Evaluacion pura y determinista de los 7 detectores permanentes de JARVIS (MMB5).

    No ejecuta SQL, no consulta POS, no modifica Produccion ni DOGHAUS 8018.
    """
    from decimal import Decimal

    anomalies = []

    def _add(code, severity, error_code, summary, metrics):
        anomalies.append({
            "code": code,
            "severity": severity,
            "error_code": error_code,
            "summary": summary,
            "metrics": metrics,
            "production_touched": False,
        })

    # 1. Doble propietario + 5. Locks huerfanos
    active_open_lock_owners = {}
    orphan_locks = []
    for row in locks or ():
        job = str(row.get("JobName") or "").strip()
        owner = str(row.get("OwnerID") or "").strip()
        hb_age = row.get("hb_age_sec")
        ttl = row.get("ttl_sec")
        is_orphan = (
            (hb_age is not None and int(hb_age) > orphan_lock_seconds)
            or (ttl is not None and int(ttl) < 0)
        )
        if is_orphan:
            orphan_locks.append({
                "job_name": job,
                "owner_prefix": owner[:48],
                "hb_age_sec": int(hb_age) if hb_age is not None else None,
                "ttl_sec": int(ttl) if ttl is not None else None,
            })
        elif "abiertas" in job.lower():
            active_open_lock_owners[job] = owner[:48]

    runs_by_job = {"sync_comercial_v2": [], "sync_comercial_abiertas_v2": []}
    for row in recent_runs or ():
        jn = str(row.get("JobName") or "").strip()
        if jn in runs_by_job:
            summary = _parse_run_summary(row.get("DetallesJSON"))
            exito_raw = row.get("Exito")
            exito = bool(exito_raw) if exito_raw is not None else False
            is_partial = (
                summary.get("status") == "partial"
                or int(summary.get("unidades_fallidas") or 0) > 0
                or int(summary.get("detalle_producto_fallidos") or 0) > 0
                or int(summary.get("pagos_iscam_fallidos") or 0) > 0
                or (
                    summary.get("unidades_exitosas") is not None
                    and int(summary["unidades_exitosas"]) < expected_units
                )
            )
            runs_by_job[jn].append({
                "run_id": str(row.get("RunID") or "")[:32],
                "exito": exito,
                "partial": is_partial,
                "status": summary.get("status") or ("success" if exito else "failed"),
                "unidades_exitosas": summary.get("unidades_exitosas"),
                "unidades_fallidas": summary.get("unidades_fallidas"),
                "detalle_producto_fallidos": summary.get("detalle_producto_fallidos"),
                "pagos_iscam_fallidos": summary.get("pagos_iscam_fallidos"),
            })

    open_recent = runs_by_job["sync_comercial_abiertas_v2"][:recurrent_window_runs]
    closed_recent = runs_by_job["sync_comercial_v2"][:recurrent_window_runs]

    has_prod_lock = "sync_comercial_abiertas_v2_wake_owner" in active_open_lock_owners
    has_preview_lock = "preview_sync_comercial_abiertas_v2_wake_owner" in active_open_lock_owners
    interleaved_open = (
        any(r["exito"] and not r["partial"] for r in open_recent)
        and any((not r["exito"]) or r["partial"] for r in open_recent)
    )
    dual_owner_detected = (
        len(active_open_lock_owners) > 1
        or (has_prod_lock and has_preview_lock)
        or (has_prod_lock and interleaved_open)
    )
    if dual_owner_detected:
        _add(
            "DUAL_OWNER_DETECTED",
            "P0",
            "COMMERCIAL_SCHEDULER_DUAL_OWNER_DETECTED",
            "Se detecto doble propietario en sync_comercial_abiertas_v2 (requiere autorizacion aislada en Produccion).",
            {
                "active_lock_jobs": sorted(active_open_lock_owners.keys()),
                "interleaved_open_runs": interleaved_open,
            },
        )

    if orphan_locks:
        _add(
            "ORPHAN_SCHEDULER_LOCK_DETECTED",
            "P1",
            "COMMERCIAL_ORPHAN_SCHEDULER_LOCK_DETECTED",
            f"Se detectaron {len(orphan_locks)} locks comerciales con heartbeat vencido o TTL expirado.",
            {"orphan_locks": orphan_locks},
        )

    # 2. Sincronizaciones parciales
    partial_jobs = {}
    for jn, window in (("sync_comercial_v2", closed_recent[:3]), ("sync_comercial_abiertas_v2", open_recent[:3])):
        partials = [r["run_id"] for r in window if r["partial"] or not r["exito"]]
        if partials:
            partial_jobs[jn] = partials
    partial_sync_detected = bool(partial_jobs)
    if partial_sync_detected:
        _add(
            "PARTIAL_SYNC_DETECTED",
            "P1",
            "COMMERCIAL_PARTIAL_SYNC_DETECTED",
            "Se detectaron corridas parciales o fallidas en el Scheduler Comercial reciente.",
            {"jobs": partial_jobs},
        )

    # 3. Datos desactualizados
    stale_units = []
    seen_open_units = set()
    open_integrity_issues = []
    for row in open_rows or ():
        u = str(row.get("unidad_negocio_id") or "").strip()
        if not u:
            continue
        seen_open_units.add(u)
        age = row.get("age_minutes")
        if age is None or int(age) > stale_open_minutes or int(age) < 0:
            stale_units.append({"unidad": u, "age_minutes": age})
        if int(row.get("row_count") or 0) > 1:
            open_integrity_issues.append({"unidad": u, "issue": "DUPLICATE_OPEN_ROW"})
        va = Decimal(str(row.get("ventas_abiertas") or 0))
        vc = Decimal(str(row.get("ventas_cerradas_dia") or 0))
        tot = Decimal(str(row.get("total_estimado_dia") or 0))
        if va < 0 or vc < 0 or tot < 0 or int(row.get("tickets_total") or 0) < 0 or int(row.get("pax_total") or 0) < 0:
            open_integrity_issues.append({"unidad": u, "issue": "NEGATIVE_OPEN_KPI"})
        elif abs(tot - (va + vc)) > Decimal("0.05"):
            open_integrity_issues.append({"unidad": u, "issue": "OPEN_TOTAL_MISMATCH"})

    missing_open_units_count = max(0, expected_units - len(seen_open_units))
    stale_data_detected = bool(stale_units) or missing_open_units_count > 0
    if stale_data_detected:
        _add(
            "STALE_COMMERCIAL_DATA_DETECTED",
            "P1",
            "COMMERCIAL_STALE_DATA_DETECTED",
            "Snapshots de ventas abiertas desactualizados o con cobertura menor a las unidades esperadas.",
            {
                "stale_units": stale_units,
                "active_units_count": len(seen_open_units),
                "expected_units": expected_units,
            },
        )

    # 4. Diferencias de conciliacion
    det = detalle if isinstance(detalle, dict) else {}
    intr = intradia if isinstance(intradia, dict) else {}
    det_pend = det.get("pendientes") if isinstance(det.get("pendientes"), list) else []
    intr_diff = intr.get("activas") if isinstance(intr.get("activas"), list) else (
        intr.get("diferencias") if isinstance(intr.get("diferencias"), list) else []
    )
    reconciliation_diff_detected = bool(
        det_pend
        or int(det.get("pares_sin_evidencia") or 0) > 0
        or det.get("estado") in {"OBSERVAR", "ESCALAR"}
        or intr_diff
        or intr.get("estado") == "DIFERENCIA"
    )
    if reconciliation_diff_detected:
        _add(
            "RECONCILIATION_DRIFT_DETECTED",
            "P1",
            "COMMERCIAL_RECONCILIATION_DRIFT_DETECTED",
            "Diferencias de conciliacion activas entre KPIs Runtime, detalle de producto o intradia.",
            {
                "detalle_estado": det.get("estado"),
                "detalle_pendientes": len(det_pend),
                "pares_sin_evidencia": int(det.get("pares_sin_evidencia") or 0),
                "intradia_diferencias": len(intr_diff),
            },
        )

    # 6. Regresiones de KPIs
    kpi_issues = list(open_integrity_issues)
    for row in kpi_rows or ():
        u = str(row.get("unidad_negocio_id") or "").strip()
        dia = str(row.get("fecha_operacion") or "")[:10]
        if int(row.get("row_count") or 0) > 1:
            kpi_issues.append({"unidad": u, "fecha": dia, "issue": "DUPLICATE_KPI_ROW"})
        if (
            Decimal(str(row.get("min_ventas") or 0)) < 0
            or int(row.get("min_tickets") or 0) < 0
            or int(row.get("min_pax") or 0) < 0
            or Decimal(str(row.get("min_propinas") or 0)) < 0
        ):
            kpi_issues.append({"unidad": u, "fecha": dia, "issue": "NEGATIVE_KPI_VALUE"})
        if int(row.get("zero_closed_rows") or 0) > 0:
            kpi_issues.append({"unidad": u, "fecha": dia, "issue": "FALSE_ZERO_CLOSED_ROW"})

    kpi_regression_detected = bool(kpi_issues)
    if kpi_regression_detected:
        _add(
            "KPI_REGRESSION_DETECTED",
            "P1",
            "COMMERCIAL_KPI_REGRESSION_DETECTED",
            f"Se detectaron {len(kpi_issues)} anomalias de integridad o regresion en KPIs comerciales.",
            {"issues_count": len(kpi_issues), "sample": kpi_issues[:10]},
        )

    # 7. Fallos recurrentes
    recurrent_jobs = {}
    for jn, window in (("sync_comercial_v2", closed_recent), ("sync_comercial_abiertas_v2", open_recent)):
        fail_count = sum(1 for r in window if (not r["exito"]) or r["partial"])
        if fail_count >= recurrent_failure_threshold:
            recurrent_jobs[jn] = {"failures": fail_count, "window": len(window)}
    recurrent_failures_detected = bool(recurrent_jobs)
    if recurrent_failures_detected:
        _add(
            "RECURRENT_SYNC_FAILURE_DETECTED",
            "P0",
            "COMMERCIAL_RECURRENT_SYNC_FAILURE_DETECTED",
            "Fallos recurrentes detectados en ventana reciente del Scheduler Comercial.",
            {"jobs": recurrent_jobs, "threshold": recurrent_failure_threshold},
        )

    detectors = {
        "dual_owner": dual_owner_detected,
        "partial_sync": partial_sync_detected,
        "stale_data": stale_data_detected,
        "reconciliation_diff": reconciliation_diff_detected,
        "orphan_locks": bool(orphan_locks),
        "kpi_regression": kpi_regression_detected,
        "recurrent_failures": recurrent_failures_detected,
    }
    any_p0 = any(a["severity"] == "P0" for a in anomalies)
    estado = "ESCALAR" if any_p0 else ("DEGRADED" if anomalies else "HEALTHY")
    return {
        "schema": SCHEMA_COMMERCIAL_SURVEILLANCE,
        "estado": estado,
        "detectors": detectors,
        "detectors_total": 7,
        "anomalies_count": len(anomalies),
        "anomalies": anomalies,
        "production_touched": False,
    }


def observar_salud_scheduler_comercial(
    fetch,
    *,
    detalle=None,
    intradia=None,
    expected_units=5,
    stale_open_minutes=20,
    orphan_lock_seconds=180,
    recurrent_window_runs=6,
    recurrent_failure_threshold=3,
):
    """Ejecuta vigilancia permanente de solo lectura (HRLectura) para los 7 detectores MMB5."""
    locks = fetch(_SURVEILLANCE_LOCKS_SQL)
    runs = fetch(_SURVEILLANCE_RUNS_SQL)
    open_rows = fetch(_SURVEILLANCE_OPEN_SQL)
    kpi_rows = fetch(_SURVEILLANCE_KPIS_SQL)
    return evaluar_salud_scheduler_comercial(
        locks=locks,
        recent_runs=runs,
        open_rows=open_rows,
        kpi_rows=kpi_rows,
        detalle=detalle,
        intradia=intradia,
        expected_units=expected_units,
        stale_open_minutes=stale_open_minutes,
        orphan_lock_seconds=orphan_lock_seconds,
        recurrent_window_runs=recurrent_window_runs,
        recurrent_failure_threshold=recurrent_failure_threshold,
    )
