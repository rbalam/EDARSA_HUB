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
