"""Repositorio canónico de Presupuestos de Ventas (Macrolote A).

Reutiliza exclusivamente fuentes SQL Server EDARSAHUB existentes:
- ``dbo.Finanzas_Presupuestos`` (puente canónico Comercial <-> Finanzas, ``Tipo='Ingreso'``)
- ``dbo.Comercial_KPIs_Diarios_v2`` (``ventas_total`` con IVA cerradas, ``activo=1, es_demo=0``)
- ``modules.comercial_analytics.repository_operational.build_current_operation`` (operación vigente del día)
- ``dbo.Sistema_HorariosServicioUnidad`` (días operativos por unidad y día de semana)
- ``dbo.RH_Calendario_Laboral`` (días festivos y descansos oficiales)
- ``core.unidades_service.UnidadesService`` (catálogo canónico ``dbo.Unidades_Negocio``)

Nunca consulta MongoDB ni abre conexiones LIVE a POS.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)


def _execute_readonly_query(query: str, params: Any = None) -> List[Dict[str, Any]]:
    """Ejecuta consulta SQL parametrizada de SOLO LECTURA en EDARSAHUB (HRLectura).

    Reutiliza ``core.db.execute_sql_query_params`` con el pool web centralizado
    (``core.pool``) para eliminar handshakes TCP redundantes por solicitud.
    """
    from core.db import execute_sql_query_params
    from core.server_registry import EDARSAHUB_CONFIG

    rows = execute_sql_query_params(
        host=EDARSAHUB_CONFIG["host"],
        port=int(EDARSAHUB_CONFIG["port"]),
        database=EDARSAHUB_CONFIG["database"],
        username=EDARSAHUB_CONFIG["username"],
        password=EDARSAHUB_CONFIG["password"],
        query=query,
        params=tuple(params) if params else None,
        timeout_seconds=30,
        context="web",
        raise_on_error=True,
    )
    return [dict(r) for r in (rows or [])]


def _to_date(val: Any) -> Optional[date]:
    if val is None:
        return None
    if isinstance(val, date):
        return val if type(val) is date else val.date()
    text = str(val).strip()[:10]
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def resolver_unidades_catalogo(codigos_permitidos: Sequence[str]) -> List[Dict[str, Any]]:
    """Resuelve metadatos canónicos desde ``UnidadesService`` solo para códigos permitidos."""
    from core.unidades_service import UnidadesService

    allowed = {str(c).strip().upper() for c in codigos_permitidos if str(c).strip()}
    if not allowed:
        return []
    resultado: List[Dict[str, Any]] = []
    for u in UnidadesService.get_all():
        cod = str(u.get("codigo") or "").strip().upper()
        if cod in allowed:
            pk = str(u.get("unidad_negocio_pk") or u.get("id") or "").strip().lower()
            resultado.append({
                "codigo": cod,
                "nombre": str(u.get("nombre") or cod),
                "unidad_negocio_pk": pk,
                "sistema_origen": str(u.get("sistema_origen") or "").strip().upper(),
            })
    resultado.sort(key=lambda x: x["codigo"])
    return resultado


def get_presupuestos_mensuales_finanzas(
    *,
    unidades: Sequence[Dict[str, Any]],
    anios: Iterable[int],
) -> Dict[Tuple[str, int, int], float]:
    """Lee presupuestos mensuales desde ``dbo.Finanzas_Presupuestos`` (``Tipo='Ingreso'``).

    Regla de precedencia sin duplicación:
    - Para cada ``(unidad, anio, mes)``, si existen registros con ``Categoria = 'Ventas'``
      (insensible a mayúsculas), se suman esos montos.
    - En caso contrario se suman los registros activos con ``Tipo = 'Ingreso'`` de la unidad.
    """
    anios_list = sorted({int(a) for a in anios if int(a) > 2000})
    pk_to_codigo = {
        str(u.get("unidad_negocio_pk") or "").strip().lower(): str(u["codigo"]).strip().upper()
        for u in unidades
        if str(u.get("unidad_negocio_pk") or "").strip()
    }
    if not pk_to_codigo or not anios_list:
        return {}

    pks = list(pk_to_codigo.keys())
    pk_ph = ", ".join(["%s"] * len(pks))
    anio_ph = ", ".join(["%s"] * len(anios_list))
    query = f"""
        SELECT
            LOWER(CONVERT(VARCHAR(36), UnidadNegocioID)) AS unidad_pk,
            Anio,
            Mes,
            UPPER(LTRIM(RTRIM(ISNULL(Categoria, '')))) AS categoria,
            SUM(CAST(ISNULL(Monto_Presupuestado, 0) AS DECIMAL(18, 2))) AS monto
        FROM dbo.Finanzas_Presupuestos WITH (NOLOCK)
        WHERE Activo = 1
          AND UPPER(LTRIM(RTRIM(ISNULL(Tipo, '')))) = 'INGRESO'
          AND LOWER(CONVERT(VARCHAR(36), UnidadNegocioID)) IN ({pk_ph})
          AND Anio IN ({anio_ph})
          AND Mes BETWEEN 1 AND 12
        GROUP BY LOWER(CONVERT(VARCHAR(36), UnidadNegocioID)), Anio, Mes,
                 UPPER(LTRIM(RTRIM(ISNULL(Categoria, ''))))
    """
    rows = _execute_readonly_query(query, tuple(pks) + tuple(anios_list))

    por_clave_ventas: Dict[Tuple[str, int, int], float] = {}
    por_clave_ingreso: Dict[Tuple[str, int, int], float] = {}
    for row in rows:
        cod = pk_to_codigo.get(str(row.get("unidad_pk") or "").strip().lower())
        if not cod:
            continue
        key = (cod, int(row["Anio"]), int(row["Mes"]))
        monto = float(row.get("monto") or 0.0)
        cat = str(row.get("categoria") or "").strip().upper()
        por_clave_ingreso[key] = por_clave_ingreso.get(key, 0.0) + monto
        if cat in {"VENTAS", "VENTA", "INGRESOS VENTAS", "VENTAS RESTAURANTE"}:
            por_clave_ventas[key] = por_clave_ventas.get(key, 0.0) + monto

    final: Dict[Tuple[str, int, int], float] = {}
    for key, monto_ing in por_clave_ingreso.items():
        final[key] = round(por_clave_ventas.get(key, monto_ing), 2)
    return final


def get_horarios_operativos_unidades(
    codigos: Sequence[str],
) -> Dict[str, List[int]]:
    """Lee días operativos activos (0..6) por unidad desde ``dbo.Sistema_HorariosServicioUnidad``."""
    clean = sorted({str(c).strip().upper() for c in codigos if str(c).strip()})
    if not clean:
        return {}
    ph = ", ".join(["%s"] * len(clean))
    query = f"""
        SELECT UPPER(LTRIM(RTRIM(unidad_negocio_id))) AS codigo, dia_semana
        FROM dbo.Sistema_HorariosServicioUnidad WITH (NOLOCK)
        WHERE activo = 1
          AND UPPER(LTRIM(RTRIM(unidad_negocio_id))) IN ({ph})
    """
    rows = _execute_readonly_query(query, tuple(clean))
    mapa: Dict[str, List[int]] = {}
    for row in rows:
        cod = str(row.get("codigo") or "").strip().upper()
        dow = row.get("dia_semana")
        if cod and dow is not None and 0 <= int(dow) <= 6:
            mapa.setdefault(cod, [])
            if int(dow) not in mapa[cod]:
                mapa[cod].append(int(dow))
    for cod in mapa:
        mapa[cod].sort()
    return mapa


def get_calendario_laboral(
    fecha_inicio: date,
    fecha_fin: date,
) -> Tuple[List[date], List[date]]:
    """Lee días de descanso y festivos desde ``dbo.RH_Calendario_Laboral``."""
    query = """
        SELECT Fecha, MAX(CAST(ISNULL(EsDiaDescanso, 0) AS INT)) AS es_descanso,
               MAX(CAST(ISNULL(EsFestivo, 0) AS INT)) AS es_festivo
        FROM dbo.RH_Calendario_Laboral WITH (NOLOCK)
        WHERE Fecha >= %s AND Fecha <= %s
        GROUP BY Fecha
    """
    rows = _execute_readonly_query(query, (fecha_inicio.isoformat(), fecha_fin.isoformat()))
    descansos: List[date] = []
    festivos: List[date] = []
    for row in rows:
        f = _to_date(row.get("Fecha"))
        if f is None:
            continue
        if int(row.get("es_descanso") or 0) == 1:
            descansos.append(f)
        if int(row.get("es_festivo") or 0) == 1:
            festivos.append(f)
    return descansos, festivos


def get_ventas_diarias_y_pesos(
    *,
    codigos: Sequence[str],
    fecha_inicio: date,
    fecha_fin: date,
    fecha_referencia: date,
) -> Tuple[
    Dict[Tuple[str, date], float],
    Dict[str, Dict[int, float]],
    Dict[str, List[Tuple[date, float]]],
]:
    """Lee ventas cerradas diarias (``ventas_total`` con IVA) y pesos históricos por día de semana."""
    clean = sorted({str(c).strip().upper() for c in codigos if str(c).strip()})
    if not clean:
        return {}, {}, {}

    # Ventana extendida para año anterior y 120 días de respaldo para proyección/pesos
    fecha_min_consulta = min(
        date(fecha_inicio.year - 1, 1, 1),
        fecha_referencia - timedelta(days=120),
    )
    ph = ", ".join(["%s"] * len(clean))
    query = f"""
        SELECT
            UPPER(LTRIM(RTRIM(unidad_negocio_id))) AS codigo,
            CAST(fecha_operacion AS DATE) AS fecha_operacion,
            SUM(CAST(ISNULL(ventas_total, 0) AS DECIMAL(18, 2))) AS ventas_total
        FROM dbo.Comercial_KPIs_Diarios_v2 WITH (NOLOCK)
        WHERE ISNULL(activo, 1) = 1
          AND ISNULL(es_demo, 0) = 0
          AND UPPER(LTRIM(RTRIM(unidad_negocio_id))) IN ({ph})
          AND fecha_operacion >= %s
          AND fecha_operacion <= %s
        GROUP BY UPPER(LTRIM(RTRIM(unidad_negocio_id))), CAST(fecha_operacion AS DATE)
    """
    rows = _execute_readonly_query(
        query,
        tuple(clean) + (fecha_min_consulta.isoformat(), fecha_fin.isoformat()),
    )

    ventas_map: Dict[Tuple[str, date], float] = {}
    respaldo_map: Dict[str, List[Tuple[date, float]]] = {}
    sumas_dow: Dict[str, Dict[int, List[float]]] = {}
    inicio_ventana_pesos = fecha_referencia - timedelta(days=90)

    for row in rows:
        cod = str(row.get("codigo") or "").strip().upper()
        f = _to_date(row.get("fecha_operacion"))
        if not cod or f is None:
            continue
        val = float(row.get("ventas_total") or 0.0)
        ventas_map[(cod, f)] = val
        if inicio_ventana_pesos <= f < fecha_referencia and val > 0:
            sumas_dow.setdefault(cod, {}).setdefault(f.weekday(), []).append(val)
        if fecha_referencia - timedelta(days=120) <= f < date(fecha_referencia.year, fecha_referencia.month, 1):
            respaldo_map.setdefault(cod, []).append((f, val))

    pesos_dow: Dict[str, Dict[int, float]] = {}
    for cod, dow_dict in sumas_dow.items():
        pesos_dow[cod] = {
            dow: round(sum(vals) / len(vals), 2)
            for dow, vals in dow_dict.items()
            if vals
        }
    for cod in respaldo_map:
        respaldo_map[cod].sort(key=lambda x: x[0])

    return ventas_map, pesos_dow, respaldo_map


def get_ventas_dia_abiertas_mapa(
    codigos: Sequence[str],
) -> Dict[str, Tuple[date, float]]:
    """Lee la operación vigente canónica por unidad vía ``build_current_operation``.

    Reutiliza el mismo contrato de fecha operativa por unidad, overlay intradía de
    SoftRestaurant y política de corte/display que las tarjetas KPI de Ventas del Día.
    """
    from modules.comercial_analytics.repository_operational import build_current_operation

    clean = sorted({str(c).strip().upper() for c in codigos if str(c).strip()})
    if not clean:
        return {}
    op = build_current_operation(allowed_unit_codes=clean)
    mapa: Dict[str, Tuple[date, float]] = {}
    for item in op.get("items") or []:
        cod = str(item.get("unidad_negocio_id") or "").strip().upper()
        f = _to_date(item.get("fecha_operacion"))
        est = item.get("operacion_estimada") or {}
        if cod and f is not None:
            mapa[cod] = (f, round(float(est.get("ventas") or 0.0), 2))
    return mapa


def get_fechas_operativas_actuales(
    codigos: Sequence[str],
) -> Dict[str, date]:
    """Resuelve la fecha operativa vigente por unidad usando el motor canónico."""
    from modules.comercial_analytics.repository_operational import resolve_current_operational_date

    clean = sorted({str(c).strip().upper() for c in codigos if str(c).strip()})
    fechas: Dict[str, date] = {}
    for cod in clean:
        try:
            f = resolve_current_operational_date(cod)
            if isinstance(f, date):
                fechas[cod] = f
        except Exception as exc:
            logger.debug("[PRESUPUESTOS] Fecha operativa no resuelta para %s: %s", cod, exc)
    return fechas


def upsert_presupuesto_mensual_finanzas(
    *,
    unidad_negocio_pk: str,
    anio: int,
    mes: int,
    monto_presupuestado: float,
    usuario_email: str,
    categoria: str = "Ventas",
    subcategoria: Optional[str] = "Presupuesto Comercial",
    notas: Optional[str] = None,
) -> Dict[str, Any]:
    """Crea o actualiza el presupuesto mensual de ventas en ``dbo.Finanzas_Presupuestos``.

    Mantiene una sola fuente de verdad compartida entre Finanzas y Comercial.
    """
    import pymssql
    from core.config.edarsahub_config import get_edarsahub_sql_config

    cfg = get_edarsahub_sql_config(profile="writer")
    if cfg.profile != "writer":
        raise RuntimeError("Perfil de escritura de presupuestos no disponible")
    pk_clean = str(unidad_negocio_pk or "").strip()
    cat_clean = str(categoria or "Ventas").strip() or "Ventas"
    sub_clean = str(subcategoria or "").strip() or None
    notas_clean = str(notas or "").strip() or None
    actor = str(usuario_email or "sistema").strip()[:120]
    monto = round(float(monto_presupuestado), 2)

    conn = pymssql.connect(
        server=cfg.host,
        port=int(cfg.port),
        database=cfg.database,
        user=cfg.user,
        password=cfg.password,
        autocommit=False,
        timeout=30,
        login_timeout=15,
        as_dict=True,
    )
    try:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT TOP 2 PresupuestoID
            FROM dbo.Finanzas_Presupuestos WITH (UPDLOCK, HOLDLOCK)
            WHERE Activo = 1
              AND UPPER(LTRIM(RTRIM(ISNULL(Tipo, '')))) = 'INGRESO'
              AND LOWER(CONVERT(VARCHAR(36), UnidadNegocioID)) = LOWER(%s)
              AND Anio = %s
              AND Mes = %s
              AND UPPER(LTRIM(RTRIM(ISNULL(Categoria, '')))) = UPPER(%s)
            ORDER BY PresupuestoID DESC
            """,
            (pk_clean, int(anio), int(mes), cat_clean),
        )
        matches = cur.fetchall()
        if len(matches) > 1:
            raise ValueError("Existen varios presupuestos activos para la misma unidad, categoría y mes")
        existing = matches[0] if matches else None
        if existing:
            pid = int(existing["PresupuestoID"])
            cur.execute(
                """
                UPDATE dbo.Finanzas_Presupuestos
                SET Monto_Presupuestado = %s,
                    SubCategoria = COALESCE(%s, SubCategoria),
                    Notas = COALESCE(%s, Notas),
                    Fecha_Modificacion = SYSDATETIME(),
                    Modificado_Por = %s
                WHERE PresupuestoID = %s
                """,
                (monto, sub_clean, notas_clean, actor, pid),
            )
            action = "UPDATED"
        else:
            cur.execute(
                """
                INSERT INTO dbo.Finanzas_Presupuestos (
                    UnidadNegocioID, Categoria, SubCategoria, Tipo,
                    Monto_Presupuestado, Monto_Ejecutado, Anio, Mes, Notas,
                    Activo, Fecha_Creacion, Fecha_Modificacion, Creado_Por, Modificado_Por
                )
                OUTPUT INSERTED.PresupuestoID
                VALUES (
                    CAST(%s AS UNIQUEIDENTIFIER), %s, %s, 'Ingreso',
                    %s, 0, %s, %s, %s,
                    1, SYSDATETIME(), SYSDATETIME(), %s, %s
                )
                """,
                (pk_clean, cat_clean, sub_clean, monto, int(anio), int(mes), notas_clean, actor, actor),
            )
            inserted = cur.fetchone()
            pid = int(inserted["PresupuestoID"])
            action = "CREATED"
        cur.execute(
            """
            SELECT PresupuestoID, Monto_Presupuestado
            FROM dbo.Finanzas_Presupuestos
            WHERE PresupuestoID = %s AND Activo = 1
              AND UnidadNegocioID = CAST(%s AS UNIQUEIDENTIFIER)
              AND Anio = %s AND Mes = %s
            """,
            (pid, pk_clean, int(anio), int(mes)),
        )
        persisted = cur.fetchone()
        if not persisted or float(persisted["Monto_Presupuestado"]) != monto:
            raise RuntimeError("No se pudo verificar el presupuesto mensual")
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()

    return {
        "presupuesto_id": pid,
        "action": action,
        "unidad_negocio_pk": pk_clean,
        "anio": int(anio),
        "mes": int(mes),
        "categoria": cat_clean,
        "tipo": "Ingreso",
        "monto_presupuestado": monto,
        "modificado_por": actor,
    }
