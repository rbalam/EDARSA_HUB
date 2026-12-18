"""Motor canónico de Presupuestos de Ventas vs Ventas Reales (Macrolote A).

Reglas de negocio puras (sin dependencias SQL ni HTTP):
- Fuente de ventas reales: ``ventas_total`` con IVA (sin propinas).
- Fuente de presupuesto mensual: puente canónico con ``dbo.Finanzas_Presupuestos``
  (``Tipo = 'Ingreso'``, prioridad a ``Categoria = 'Ventas'`` por unidad/mes).
- Distribución diaria canónica: respeta días operativos activos de
  ``dbo.Sistema_HorariosServicioUnidad`` (``dia_semana`` 0..6), calendario de
  festivos/descansos ``dbo.RH_Calendario_Laboral`` y pesos históricos por día
  de semana (sin fórmulas lineales ingenuas ``monto / 30``).
- Cero falsos ceros: si el presupuesto del periodo o al corte es 0,
  ``cumplimiento_pct`` y ``desviacion_pct`` retornan ``None`` con estado
  ``SIN_PRESUPUESTO``.
- Proyecciones y comparativos reutilizan las funciones canónicas de
  ``modules.comercial_v2.periodos``.
"""

from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Tuple

from .periodos import (
    calcular_variacion,
    proyectar_mes_por_dia_semana,
)


@dataclass(frozen=True)
class UmbralesAlertaPresupuesto:
    """Umbrales configurables para alertas de cumplimiento presupuestal."""

    critica_bajo_pct: float = 85.0
    atencion_bajo_pct: float = 95.0
    sobre_meta_pct: float = 105.0
    ritmo_requerido_factor_alerta: float = 1.25


def _redondear2(valor: float) -> float:
    return round(float(valor), 2)


def _redondear1(valor: float) -> float:
    return round(float(valor), 1)


def calcular_cumplimiento_pct(
    ventas_reales: float,
    presupuesto: float,
) -> Optional[float]:
    """Retorna % de cumplimiento o ``None`` cuando no existe presupuesto base."""
    if presupuesto is None or presupuesto <= 0:
        return None
    return _redondear1((float(ventas_reales) / float(presupuesto)) * 100.0)


def calcular_desviacion(
    ventas_reales: float,
    presupuesto: float,
) -> Tuple[float, Optional[float]]:
    """Retorna ``(desviacion_monto, desviacion_pct)`` sin falsos ceros."""
    v = float(ventas_reales or 0.0)
    p = float(presupuesto or 0.0)
    monto = _redondear2(v - p)
    if p <= 0:
        return monto, None
    pct = _redondear1(((v - p) / p) * 100.0)
    return monto, pct


def clasificar_estado_cumplimiento(
    cumplimiento_pct: Optional[float],
    umbrales: UmbralesAlertaPresupuesto = UmbralesAlertaPresupuesto(),
) -> str:
    """Clasifica el estado operativo de cumplimiento presupuestal."""
    if cumplimiento_pct is None:
        return "SIN_PRESUPUESTO"
    if cumplimiento_pct < umbrales.critica_bajo_pct:
        return "CRITICA"
    if cumplimiento_pct < umbrales.atencion_bajo_pct:
        return "ATENCION"
    if cumplimiento_pct >= umbrales.sobre_meta_pct:
        return "SOBRE_META"
    return "EN_META"


def distribuir_presupuesto_mensual_diario(
    *,
    anio: int,
    mes: int,
    presupuesto_mensual: float,
    dias_operativos_semana: Optional[Iterable[int]] = None,
    pesos_dia_semana: Optional[Mapping[int, float]] = None,
    dias_descanso: Optional[Iterable[date]] = None,
    dias_festivos: Optional[Iterable[date]] = None,
    factor_festivo: float = 1.0,
) -> Dict[date, Dict[str, Any]]:
    """Distribuye un presupuesto mensual por día respetando calendario operativo.

    Garantiza:
    - Los días no operativos (fuera de ``dias_operativos_semana`` o en
      ``dias_descanso``) reciben presupuesto ``0.0``.
    - Si existen pesos históricos por día de semana (> 0), pondera cada día
      operativo según su día de semana; en caso contrario distribuye de forma
      uniforme entre los días operativos reales del mes.
    - La suma exacta de todos los días del mes iguala ``presupuesto_mensual``
      al centavo (ajuste residual en el último día operativo).
    """
    _, total_dias = calendar.monthrange(anio, mes)
    presupuesto = _redondear2(max(0.0, float(presupuesto_mensual or 0.0)))

    activos = (
        {int(d) for d in dias_operativos_semana if 0 <= int(d) <= 6}
        if dias_operativos_semana is not None
        else {0, 1, 2, 3, 4, 5, 6}
    )
    descanso_set = set(dias_descanso or ())
    festivos_set = set(dias_festivos or ())
    pesos_raw = {
        int(k): float(v)
        for k, v in (pesos_dia_semana or {}).items()
        if 0 <= int(k) <= 6 and float(v or 0.0) > 0
    }
    usa_pesos_historicos = bool(pesos_raw)
    promedio_pesos = (
        sum(pesos_raw.values()) / len(pesos_raw) if pesos_raw else 1.0
    )

    pesos_por_fecha: Dict[date, float] = {}
    meta_por_fecha: Dict[date, Dict[str, Any]] = {}
    ultimo_dia_operativo: Optional[date] = None

    for dia in range(1, total_dias + 1):
        fecha = date(anio, mes, dia)
        dow = fecha.weekday()
        es_descanso = fecha in descanso_set
        es_festivo = fecha in festivos_set
        es_operativo = (dow in activos) and not es_descanso

        if es_operativo:
            peso_base = pesos_raw.get(dow, promedio_pesos) if usa_pesos_historicos else 1.0
            peso_efectivo = max(0.0, peso_base * (factor_festivo if es_festivo else 1.0))
            if peso_efectivo <= 0:
                peso_efectivo = 1.0
            pesos_por_fecha[fecha] = peso_efectivo
            ultimo_dia_operativo = fecha
        else:
            pesos_por_fecha[fecha] = 0.0

        meta_por_fecha[fecha] = {
            "fecha": fecha.isoformat(),
            "dia_semana": dow,
            "es_operativo": es_operativo,
            "es_festivo": es_festivo,
            "es_descanso": es_descanso,
            "metodo_distribucion": (
                "PESOS_DIA_SEMANA_CALENDARIO"
                if usa_pesos_historicos
                else "UNIFORME_DIAS_OPERATIVOS"
            ),
            "presupuesto_diario": 0.0,
        }

    suma_pesos = sum(pesos_por_fecha.values())
    if presupuesto <= 0 or suma_pesos <= 0 or ultimo_dia_operativo is None:
        return meta_por_fecha

    acumulado = 0.0
    for dia in range(1, total_dias + 1):
        fecha = date(anio, mes, dia)
        peso = pesos_por_fecha[fecha]
        if peso <= 0:
            meta_por_fecha[fecha]["presupuesto_diario"] = 0.0
            continue
        if fecha == ultimo_dia_operativo:
            asignado = _redondear2(presupuesto - acumulado)
        else:
            asignado = _redondear2(presupuesto * (peso / suma_pesos))
            acumulado = _redondear2(acumulado + asignado)
        meta_por_fecha[fecha]["presupuesto_diario"] = asignado

    return meta_por_fecha


def construir_bloque_periodo(
    *,
    etiqueta: str,
    fecha_inicio: date,
    fecha_fin: date,
    fecha_corte: date,
    ventas_reales: float,
    presupuesto_periodo: float,
    presupuesto_al_corte: float,
    dias_operativos_totales: int,
    dias_operativos_transcurridos: int,
    dias_operativos_restantes: int,
    ventas_periodo_anterior: Optional[float] = None,
    ventas_anio_anterior: Optional[float] = None,
    proyeccion_cierre: Optional[float] = None,
    proyeccion_metodo: Optional[str] = None,
    proyeccion_confianza: Optional[str] = None,
    umbrales: UmbralesAlertaPresupuesto = UmbralesAlertaPresupuesto(),
) -> Dict[str, Any]:
    """Construye un bloque estandarizado de KPIs de ventas reales vs presupuesto."""
    v_reales = _redondear2(ventas_reales)
    p_periodo = _redondear2(presupuesto_periodo)
    p_corte = _redondear2(presupuesto_al_corte)

    cumplimiento_corte = calcular_cumplimiento_pct(v_reales, p_corte)
    desv_corte_monto, desv_corte_pct = calcular_desviacion(v_reales, p_corte)

    cumplimiento_total = calcular_cumplimiento_pct(v_reales, p_periodo)
    meta_restante = _redondear2(max(0.0, p_periodo - v_reales)) if p_periodo > 0 else 0.0
    meta_diaria_requerida = (
        _redondear2(meta_restante / dias_operativos_restantes)
        if p_periodo > 0 and dias_operativos_restantes > 0
        else (meta_restante if p_periodo > 0 and meta_restante > 0 else 0.0)
    )
    promedio_diario_actual = (
        _redondear2(v_reales / dias_operativos_transcurridos)
        if dias_operativos_transcurridos > 0
        else 0.0
    )

    proy_val = _redondear2(proyeccion_cierre) if proyeccion_cierre is not None else None
    cumplimiento_proy = (
        calcular_cumplimiento_pct(proy_val, p_periodo)
        if proy_val is not None
        else None
    )
    desv_proy_monto, desv_proy_pct = (
        calcular_desviacion(proy_val, p_periodo)
        if proy_val is not None
        else (None, None)
    )

    estado = clasificar_estado_cumplimiento(cumplimiento_corte, umbrales)

    return {
        "etiqueta": etiqueta,
        "fecha_inicio": fecha_inicio.isoformat(),
        "fecha_fin": fecha_fin.isoformat(),
        "fecha_corte": fecha_corte.isoformat(),
        "periodo_cerrado": fecha_corte >= fecha_fin,
        "ventas_reales": v_reales,
        "presupuesto_periodo": p_periodo,
        "presupuesto_al_corte": p_corte,
        "cumplimiento_pct": cumplimiento_corte,
        "cumplimiento_sobre_total_pct": cumplimiento_total,
        "desviacion_monto": desv_corte_monto,
        "desviacion_pct": desv_corte_pct,
        "meta_restante": meta_restante,
        "dias_operativos_totales": int(dias_operativos_totales),
        "dias_operativos_transcurridos": int(dias_operativos_transcurridos),
        "dias_operativos_restantes": int(dias_operativos_restantes),
        "promedio_diario_actual": promedio_diario_actual,
        "meta_diaria_requerida": meta_diaria_requerida,
        "proyeccion": {
            "ventas_proyectadas": proy_val,
            "cumplimiento_proyectado_pct": cumplimiento_proy,
            "desviacion_proyectada_monto": desv_proy_monto,
            "desviacion_proyectada_pct": desv_proy_pct,
            "metodo": proyeccion_metodo,
            "nivel_confianza": proyeccion_confianza,
        },
        "comparativos": {
            "periodo_anterior": {
                "ventas_total": _redondear2(ventas_periodo_anterior)
                if ventas_periodo_anterior is not None
                else None,
                "var_pct": calcular_variacion(v_reales, ventas_periodo_anterior),
            },
            "anio_anterior": {
                "ventas_total": _redondear2(ventas_anio_anterior)
                if ventas_anio_anterior is not None
                else None,
                "var_pct": calcular_variacion(v_reales, ventas_anio_anterior),
            },
        },
        "estado": estado,
    }


def evaluar_alertas_presupuesto(
    *,
    bloque: Mapping[str, Any],
    alcance: str,
    unidad_codigo: Optional[str] = None,
    unidad_nombre: Optional[str] = None,
    umbrales: UmbralesAlertaPresupuesto = UmbralesAlertaPresupuesto(),
) -> List[Dict[str, Any]]:
    """Genera alertas accionables en español claro para usuarios directivos."""
    alertas: List[Dict[str, Any]] = []
    etiqueta_unidad = unidad_nombre or unidad_codigo or "Consolidado"
    cumplimiento = bloque.get("cumplimiento_pct")
    presupuesto_periodo = float(bloque.get("presupuesto_periodo") or 0.0)
    desv_monto = float(bloque.get("desviacion_monto") or 0.0)
    meta_diaria = float(bloque.get("meta_diaria_requerida") or 0.0)
    promedio_diario = float(bloque.get("promedio_diario_actual") or 0.0)
    dias_rest = int(bloque.get("dias_operativos_restantes") or 0)

    if presupuesto_periodo <= 0:
        alertas.append({
            "codigo": "SIN_PRESUPUESTO_CARGADO",
            "severidad": "INFO",
            "alcance": alcance,
            "unidad_codigo": unidad_codigo,
            "unidad_nombre": etiqueta_unidad,
            "titulo": f"{etiqueta_unidad}: sin presupuesto de ventas cargado",
            "mensaje": (
                f"No hay presupuesto activo en Finanzas_Presupuestos para {etiqueta_unidad} "
                f"en el periodo {bloque.get('etiqueta')}. Captura el monto mensual para activar el seguimiento."
            ),
            "cumplimiento_pct": None,
            "desviacion_monto": None,
        })
        return alertas

    if cumplimiento is not None and cumplimiento < umbrales.critica_bajo_pct:
        alertas.append({
            "codigo": "CUMPLIMIENTO_CRITICO",
            "severidad": "CRITICA",
            "alcance": alcance,
            "unidad_codigo": unidad_codigo,
            "unidad_nombre": etiqueta_unidad,
            "titulo": f"{etiqueta_unidad} por debajo del {umbrales.critica_bajo_pct:.0f}% de su meta",
            "mensaje": (
                f"Cumplimiento actual al corte: {cumplimiento:.1f}% "
                f"(desviación de ${desv_monto:,.2f} MXN)."
            ),
            "cumplimiento_pct": cumplimiento,
            "desviacion_monto": desv_monto,
        })
    elif cumplimiento is not None and cumplimiento < umbrales.atencion_bajo_pct:
        alertas.append({
            "codigo": "CUMPLIMIENTO_EN_ATENCION",
            "severidad": "ATENCION",
            "alcance": alcance,
            "unidad_codigo": unidad_codigo,
            "unidad_nombre": etiqueta_unidad,
            "titulo": f"{etiqueta_unidad} requiere ajuste para cerrar en meta",
            "mensaje": (
                f"Cumplimiento al corte: {cumplimiento:.1f}% "
                f"(faltan ${abs(desv_monto):,.2f} MXN contra el presupuesto al corte)."
            ),
            "cumplimiento_pct": cumplimiento,
            "desviacion_monto": desv_monto,
        })
    elif cumplimiento is not None and cumplimiento >= umbrales.sobre_meta_pct:
        alertas.append({
            "codigo": "SOBRE_META",
            "severidad": "POSITIVA",
            "alcance": alcance,
            "unidad_codigo": unidad_codigo,
            "unidad_nombre": etiqueta_unidad,
            "titulo": f"{etiqueta_unidad} supera la meta presupuestada",
            "mensaje": (
                f"Cumplimiento al corte: {cumplimiento:.1f}% "
                f"(+${desv_monto:,.2f} MXN sobre presupuesto)."
            ),
            "cumplimiento_pct": cumplimiento,
            "desviacion_monto": desv_monto,
        })

    if (
        dias_rest > 0
        and promedio_diario > 0
        and meta_diaria > promedio_diario * umbrales.ritmo_requerido_factor_alerta
    ):
        alertas.append({
            "codigo": "RITMO_REQUERIDO_ALTO",
            "severidad": "ATENCION",
            "alcance": alcance,
            "unidad_codigo": unidad_codigo,
            "unidad_nombre": etiqueta_unidad,
            "titulo": f"{etiqueta_unidad}: meta diaria restante exigente",
            "mensaje": (
                f"Se requieren ${meta_diaria:,.2f}/día en los próximos {dias_rest} días operativos "
                f"frente al ritmo actual de ${promedio_diario:,.2f}/día."
            ),
            "cumplimiento_pct": cumplimiento,
            "desviacion_monto": desv_monto,
        })

    return alertas


def ordenar_alertas_por_severidad(alertas: Sequence[Mapping[str, Any]]) -> List[Dict[str, Any]]:
    prioridad = {"CRITICA": 0, "ATENCION": 1, "INFO": 2, "POSITIVA": 3}
    return sorted(
        [dict(a) for a in alertas],
        key=lambda x: (
            prioridad.get(str(x.get("severidad") or "INFO").upper(), 9),
            str(x.get("unidad_codigo") or ""),
            str(x.get("codigo") or ""),
        ),
    )


def calcular_resumen_presupuestos_ventas(
    *,
    unidades: Sequence[Mapping[str, Any]],
    fecha_referencia: date,
    fecha_inicio_acumulado: date,
    fecha_fin_acumulado: date,
    presupuestos_mensuales: Mapping[Tuple[str, int, int], float],
    ventas_diarias_cerradas: Mapping[Tuple[str, date], float],
    ventas_dia_abiertas: Mapping[str, Tuple[date, float]],
    horarios_operativos: Mapping[str, Iterable[int]],
    pesos_historicos_dow: Mapping[str, Mapping[int, float]],
    dias_descanso: Optional[Iterable[date]] = None,
    dias_festivos: Optional[Iterable[date]] = None,
    ventas_historicas_respaldo: Optional[Mapping[str, List[Tuple[date, float]]]] = None,
    incluir_dia_actual: bool = True,
    meses_acumulado: Optional[Iterable[Tuple[int, int]]] = None,
    umbrales: UmbralesAlertaPresupuesto = UmbralesAlertaPresupuesto(),
) -> Dict[str, Any]:
    """Calcula el contrato integral de Presupuestos de Ventas (diario, mensual, acumulado y anual)."""
    anio_ref = fecha_referencia.year
    mes_ref = fecha_referencia.month
    _, dias_mes_ref = calendar.monthrange(anio_ref, mes_ref)
    inicio_mes_ref = date(anio_ref, mes_ref, 1)
    fin_mes_ref = date(anio_ref, mes_ref, dias_mes_ref)
    inicio_anio_ref = date(anio_ref, 1, 1)
    fin_anio_ref = date(anio_ref, 12, 31)

    descanso_set = set(dias_descanso or ())
    festivos_set = set(dias_festivos or ())
    respaldo_map = ventas_historicas_respaldo or {}
    meses_acumulado_set = (
        {(int(a), int(m)) for a, m in meses_acumulado}
        if meses_acumulado
        else None
    )

    # Determinar todos los meses requeridos para distribución diaria canónica
    meses_necesarios = {(anio_ref, m) for m in range(1, 13)}
    if meses_acumulado_set:
        meses_necesarios.update(meses_acumulado_set)
    cur_m = date(fecha_inicio_acumulado.year, fecha_inicio_acumulado.month, 1)
    end_m = date(fecha_fin_acumulado.year, fecha_fin_acumulado.month, 1)
    while cur_m <= end_m:
        meses_necesarios.add((cur_m.year, cur_m.month))
        if cur_m.month == 12:
            cur_m = date(cur_m.year + 1, 1, 1)
        else:
            cur_m = date(cur_m.year, cur_m.month + 1, 1)

    def _venta_unidad_en_fecha(codigo: str, f: date) -> float:
        base = float(ventas_diarias_cerradas.get((codigo, f), 0.0) or 0.0)
        if incluir_dia_actual and codigo in ventas_dia_abiertas:
            f_ab, v_ab = ventas_dia_abiertas[codigo]
            if f_ab == f and v_ab > base:
                return float(v_ab)
        return base

    def _venta_unidad_dia_operativo(codigo: str, f: date) -> float:
        if incluir_dia_actual and codigo in ventas_dia_abiertas:
            f_ab, v_ab = ventas_dia_abiertas[codigo]
            if f_ab == f:
                return float(v_ab)
        return float(ventas_diarias_cerradas.get((codigo, f), 0.0) or 0.0)

    # Distribución diaria por unidad
    dist_unidad: Dict[str, Dict[date, Dict[str, Any]]] = {}
    for u in unidades:
        cod = str(u["codigo"]).strip().upper()
        dist_unidad[cod] = {}
        d_ops = horarios_operativos.get(cod)
        pesos = pesos_historicos_dow.get(cod)
        for (a, m) in sorted(meses_necesarios):
            pm = float(presupuestos_mensuales.get((cod, a, m), 0.0) or 0.0)
            dist_unidad[cod].update(
                distribuir_presupuesto_mensual_diario(
                    anio=a,
                    mes=m,
                    presupuesto_mensual=pm,
                    dias_operativos_semana=d_ops,
                    pesos_dia_semana=pesos,
                    dias_descanso=descanso_set,
                    dias_festivos=festivos_set,
                )
            )

    def _sumar_rango_unidad(
        cod: str,
        f_ini: date,
        f_fin: date,
        f_corte: date,
        *,
        meses_permitidos: Optional[set[Tuple[int, int]]] = None,
        usar_dia_operativo: bool = False,
    ) -> Tuple[float, float, float, int, int, int]:
        v_sum = 0.0
        p_tot = 0.0
        p_corte = 0.0
        d_tot = 0
        d_trans = 0
        d_rest = 0
        corte_efectivo = min(f_fin, f_corte)
        cur = f_ini
        while cur <= f_fin:
            if meses_permitidos is not None and (cur.year, cur.month) not in meses_permitidos:
                cur += timedelta(days=1)
                continue
            meta = dist_unidad[cod].get(cur)
            es_op = bool(meta["es_operativo"]) if meta else True
            p_dia = float(meta["presupuesto_diario"]) if meta else 0.0
            p_tot += p_dia
            if es_op:
                d_tot += 1
            if cur <= corte_efectivo:
                v_sum += (
                    _venta_unidad_dia_operativo(cod, cur)
                    if usar_dia_operativo
                    else _venta_unidad_en_fecha(cod, cur)
                )
                p_corte += p_dia
                if es_op:
                    d_trans += 1
            else:
                if es_op:
                    d_rest += 1
            cur += timedelta(days=1)
        return v_sum, p_tot, p_corte, d_tot, d_trans, d_rest

    def _sumar_ventas_historicas_rango(cod: str, f_ini: date, f_fin: date) -> Optional[float]:
        total = 0.0
        encontrados = 0
        cur = f_ini
        while cur <= f_fin:
            if (cod, cur) in ventas_diarias_cerradas:
                total += float(ventas_diarias_cerradas[(cod, cur)] or 0.0)
                encontrados += 1
            cur += timedelta(days=1)
        return _redondear2(total) if encontrados > 0 else None

    def _shift_year(d: date, delta_years: int) -> date:
        target_y = d.year + delta_years
        max_d = calendar.monthrange(target_y, d.month)[1]
        return date(target_y, d.month, min(d.day, max_d))

    def _prev_month_range(f_ini: date, f_corte: date) -> Tuple[date, date]:
        if f_ini.month == 1:
            py, pm = f_ini.year - 1, 12
        else:
            py, pm = f_ini.year, f_ini.month - 1
        max_d = calendar.monthrange(py, pm)[1]
        return date(py, pm, 1), date(py, pm, min(f_corte.day, max_d))

    por_unidad: List[Dict[str, Any]] = []
    alertas_totales: List[Dict[str, Any]] = []

    # Acumuladores consolidados
    consolidado_ventas_mes_diario: Dict[date, float] = {}
    consolidado_respaldo_diario: Dict[date, float] = {}

    for u in unidades:
        cod = str(u["codigo"]).strip().upper()
        nombre = str(u.get("nombre") or cod)
        pk = str(u.get("unidad_negocio_pk") or u.get("id") or "")

        # 1. Diario (fecha_referencia — autoritativo con operación vigente cuando aplica)
        v_d, p_d_tot, p_d_corte, d_d_tot, d_d_tr, d_d_re = _sumar_rango_unidad(
            cod,
            fecha_referencia,
            fecha_referencia,
            fecha_referencia,
            usar_dia_operativo=True,
        )
        v_d_ant = _sumar_ventas_historicas_rango(
            cod, fecha_referencia - timedelta(days=1), fecha_referencia - timedelta(days=1)
        )
        f_d_aa = _shift_year(fecha_referencia, -1)
        v_d_aa = _sumar_ventas_historicas_rango(cod, f_d_aa, f_d_aa)
        bloque_diario = construir_bloque_periodo(
            etiqueta=f"Día {fecha_referencia.isoformat()}",
            fecha_inicio=fecha_referencia,
            fecha_fin=fecha_referencia,
            fecha_corte=fecha_referencia,
            ventas_reales=v_d,
            presupuesto_periodo=p_d_tot,
            presupuesto_al_corte=p_d_corte,
            dias_operativos_totales=d_d_tot,
            dias_operativos_transcurridos=d_d_tr,
            dias_operativos_restantes=d_d_re,
            ventas_periodo_anterior=v_d_ant,
            ventas_anio_anterior=v_d_aa,
            umbrales=umbrales,
        )

        # 2. Mensual (mes de fecha_referencia)
        v_m, p_m_tot, p_m_corte, d_m_tot, d_m_tr, d_m_re = _sumar_rango_unidad(
            cod, inicio_mes_ref, fin_mes_ref, fecha_referencia
        )
        # Proyección canónica por día de semana reutilizando periodos.py
        ventas_mes_cerradas_u: List[Tuple[date, float]] = []
        cur = inicio_mes_ref
        while cur <= min(fin_mes_ref, fecha_referencia):
            val = _venta_unidad_en_fecha(cod, cur)
            if val > 0 or (cod, cur) in ventas_diarias_cerradas:
                ventas_mes_cerradas_u.append((cur, val))
                consolidado_ventas_mes_diario[cur] = consolidado_ventas_mes_diario.get(cur, 0.0) + val
            cur += timedelta(days=1)

        respaldo_u = list(respaldo_map.get(cod) or [])
        for (rf, rv) in respaldo_u:
            consolidado_respaldo_diario[rf] = consolidado_respaldo_diario.get(rf, 0.0) + float(rv or 0.0)

        fechas_pend_u = [
            f for f in (inicio_mes_ref + timedelta(days=i) for i in range((fin_mes_ref - inicio_mes_ref).days + 1))
            if f > fecha_referencia and bool((dist_unidad[cod].get(f) or {}).get("es_operativo", True))
        ]
        proy_m = proyectar_mes_por_dia_semana(
            ventas_reales_acumuladas=v_m,
            fechas_pendientes=fechas_pend_u,
            historico_mes=[{"fecha_operacion": f, "ventas_total": val} for f, val in ventas_mes_cerradas_u],
            historico_respaldo=[{"fecha_operacion": f, "ventas_total": val} for f, val in respaldo_u],
        )
        pm_ini, pm_fin = _prev_month_range(inicio_mes_ref, min(fin_mes_ref, fecha_referencia))
        v_m_ant = _sumar_ventas_historicas_rango(cod, pm_ini, pm_fin)
        v_m_aa = _sumar_ventas_historicas_rango(
            cod, _shift_year(inicio_mes_ref, -1), _shift_year(min(fin_mes_ref, fecha_referencia), -1)
        )
        bloque_mensual = construir_bloque_periodo(
            etiqueta=f"{anio_ref}-{mes_ref:02d}",
            fecha_inicio=inicio_mes_ref,
            fecha_fin=fin_mes_ref,
            fecha_corte=min(fin_mes_ref, fecha_referencia),
            ventas_reales=v_m,
            presupuesto_periodo=p_m_tot,
            presupuesto_al_corte=p_m_corte,
            dias_operativos_totales=d_m_tot,
            dias_operativos_transcurridos=d_m_tr,
            dias_operativos_restantes=d_m_re,
            ventas_periodo_anterior=v_m_ant,
            ventas_anio_anterior=v_m_aa,
            proyeccion_cierre=proy_m.proyeccion_total,
            proyeccion_metodo=proy_m.metodo,
            proyeccion_confianza=proy_m.nivel_confianza.value,
            umbrales=umbrales,
        )

        # 3. Acumulado (rango seleccionado o meses explícitos)
        corte_ac = min(fecha_fin_acumulado, fecha_referencia)
        v_ac, p_ac_tot, p_ac_corte, d_ac_tot, d_ac_tr, d_ac_re = _sumar_rango_unidad(
            cod,
            fecha_inicio_acumulado,
            fecha_fin_acumulado,
            corte_ac,
            meses_permitidos=meses_acumulado_set,
        )
        span_days = (corte_ac - fecha_inicio_acumulado).days
        v_ac_ant = (
            _sumar_ventas_historicas_rango(
                cod,
                fecha_inicio_acumulado - timedelta(days=span_days + 1),
                fecha_inicio_acumulado - timedelta(days=1),
            )
            if span_days >= 0
            else None
        )
        v_ac_aa = (
            _sumar_ventas_historicas_rango(
                cod,
                _shift_year(fecha_inicio_acumulado, -1),
                _shift_year(corte_ac, -1),
            )
            if span_days >= 0
            else None
        )
        bloque_acumulado = construir_bloque_periodo(
            etiqueta=f"{fecha_inicio_acumulado.isoformat()} a {fecha_fin_acumulado.isoformat()}",
            fecha_inicio=fecha_inicio_acumulado,
            fecha_fin=fecha_fin_acumulado,
            fecha_corte=corte_ac,
            ventas_reales=v_ac,
            presupuesto_periodo=p_ac_tot,
            presupuesto_al_corte=p_ac_corte,
            dias_operativos_totales=d_ac_tot,
            dias_operativos_transcurridos=d_ac_tr,
            dias_operativos_restantes=d_ac_re,
            ventas_periodo_anterior=v_ac_ant,
            ventas_anio_anterior=v_ac_aa,
            umbrales=umbrales,
        )

        # 4. Anual (ejercicio completo anio_ref)
        v_an, p_an_tot, p_an_corte, d_an_tot, d_an_tr, d_an_re = _sumar_rango_unidad(
            cod, inicio_anio_ref, fin_anio_ref, fecha_referencia
        )
        v_an_aa = _sumar_ventas_historicas_rango(
            cod, _shift_year(inicio_anio_ref, -1), _shift_year(fecha_referencia, -1)
        )
        proy_anual = (
            _redondear2(v_an + (v_an / d_an_tr) * d_an_re)
            if d_an_tr > 0 and d_an_re > 0
            else _redondear2(v_an)
        )
        bloque_anual = construir_bloque_periodo(
            etiqueta=f"Año {anio_ref}",
            fecha_inicio=inicio_anio_ref,
            fecha_fin=fin_anio_ref,
            fecha_corte=min(fin_anio_ref, fecha_referencia),
            ventas_reales=v_an,
            presupuesto_periodo=p_an_tot,
            presupuesto_al_corte=p_an_corte,
            dias_operativos_totales=d_an_tot,
            dias_operativos_transcurridos=d_an_tr,
            dias_operativos_restantes=d_an_re,
            ventas_periodo_anterior=None,
            ventas_anio_anterior=v_an_aa,
            proyeccion_cierre=proy_anual,
            proyeccion_metodo="RITMO_DIAS_OPERATIVOS_YTD" if d_an_re > 0 else "ANIO_CERRADO",
            proyeccion_confianza="ALTA" if d_an_tr >= 60 else ("MEDIA" if d_an_tr >= 15 else "BAJA"),
            umbrales=umbrales,
        )

        alertas_u = evaluar_alertas_presupuesto(
            bloque=bloque_mensual,
            alcance="UNIDAD",
            unidad_codigo=cod,
            unidad_nombre=nombre,
            umbrales=umbrales,
        )
        alertas_totales.extend(alertas_u)

        por_unidad.append({
            "unidad_negocio_pk": pk,
            "unidad_codigo": cod,
            "unidad_nombre": nombre,
            "diario": bloque_diario,
            "mensual": bloque_mensual,
            "acumulado": bloque_acumulado,
            "anual": bloque_anual,
            "alertas": alertas_u,
        })

    # Consolidar los 4 horizontes
    def _consolidar(
        clave: str,
        etiqueta: str,
        f_ini: date,
        f_fin: date,
        f_corte: date,
        proy_cierre: Optional[float] = None,
        proy_metodo: Optional[str] = None,
        proy_confianza: Optional[str] = None,
    ) -> Dict[str, Any]:
        bloques = [u[clave] for u in por_unidad]
        v_reales = sum(b["ventas_reales"] for b in bloques)
        p_periodo = sum(b["presupuesto_periodo"] for b in bloques)
        p_corte = sum(b["presupuesto_al_corte"] for b in bloques)
        d_tot = max((b["dias_operativos_totales"] for b in bloques), default=0)
        d_tr = max((b["dias_operativos_transcurridos"] for b in bloques), default=0)
        d_re = max((b["dias_operativos_restantes"] for b in bloques), default=0)

        ant_vals = [
            b["comparativos"]["periodo_anterior"]["ventas_total"]
            for b in bloques
            if b["comparativos"]["periodo_anterior"]["ventas_total"] is not None
        ]
        aa_vals = [
            b["comparativos"]["anio_anterior"]["ventas_total"]
            for b in bloques
            if b["comparativos"]["anio_anterior"]["ventas_total"] is not None
        ]
        return construir_bloque_periodo(
            etiqueta=etiqueta,
            fecha_inicio=f_ini,
            fecha_fin=f_fin,
            fecha_corte=f_corte,
            ventas_reales=v_reales,
            presupuesto_periodo=p_periodo,
            presupuesto_al_corte=p_corte,
            dias_operativos_totales=d_tot,
            dias_operativos_transcurridos=d_tr,
            dias_operativos_restantes=d_re,
            ventas_periodo_anterior=sum(ant_vals) if ant_vals else None,
            ventas_anio_anterior=sum(aa_vals) if aa_vals else None,
            proyeccion_cierre=proy_cierre,
            proyeccion_metodo=proy_metodo,
            proyeccion_confianza=proy_confianza,
            umbrales=umbrales,
        )

    fechas_pend_cons = [
        f for f in (inicio_mes_ref + timedelta(days=i) for i in range((fin_mes_ref - inicio_mes_ref).days + 1))
        if f > fecha_referencia
    ]
    v_m_cons_total = sum(u["mensual"]["ventas_reales"] for u in por_unidad)
    proy_cons_m = proyectar_mes_por_dia_semana(
        ventas_reales_acumuladas=v_m_cons_total,
        fechas_pendientes=fechas_pend_cons,
        historico_mes=[{"fecha_operacion": f, "ventas_total": val} for f, val in sorted(consolidado_ventas_mes_diario.items())],
        historico_respaldo=[{"fecha_operacion": f, "ventas_total": val} for f, val in sorted(consolidado_respaldo_diario.items())],
    )

    consolidado_diario = _consolidar(
        "diario", f"Día {fecha_referencia.isoformat()}", fecha_referencia, fecha_referencia, fecha_referencia
    )
    consolidado_mensual = _consolidar(
        "mensual",
        f"{anio_ref}-{mes_ref:02d}",
        inicio_mes_ref,
        fin_mes_ref,
        min(fin_mes_ref, fecha_referencia),
        proy_cierre=proy_cons_m.proyeccion_total,
        proy_metodo=proy_cons_m.metodo,
        proy_confianza=proy_cons_m.nivel_confianza.value,
    )
    consolidado_acumulado = _consolidar(
        "acumulado",
        f"{fecha_inicio_acumulado.isoformat()} a {fecha_fin_acumulado.isoformat()}",
        fecha_inicio_acumulado,
        fecha_fin_acumulado,
        min(fecha_fin_acumulado, fecha_referencia),
    )
    proy_cons_anual = sum(
        float(u["anual"]["proyeccion"]["ventas_proyectadas"] or 0.0) for u in por_unidad
    )
    consolidado_anual = _consolidar(
        "anual",
        f"Año {anio_ref}",
        inicio_anio_ref,
        fin_anio_ref,
        min(fin_anio_ref, fecha_referencia),
        proy_cierre=proy_cons_anual,
        proy_metodo="SUMA_PROYECCIONES_UNIDADES",
        proy_confianza=consolidado_mensual["proyeccion"]["nivel_confianza"],
    )

    alertas_consolidado = evaluar_alertas_presupuesto(
        bloque=consolidado_mensual,
        alcance="CONSOLIDADO",
        unidad_codigo=None,
        unidad_nombre="Consolidado",
        umbrales=umbrales,
    )

    # Serie diaria consolidada sobre el rango acumulado
    serie_diaria: List[Dict[str, Any]] = []
    acum_ventas = 0.0
    acum_presup = 0.0
    cur = fecha_inicio_acumulado
    while cur <= fecha_fin_acumulado:
        if meses_acumulado_set is not None and (cur.year, cur.month) not in meses_acumulado_set:
            cur += timedelta(days=1)
            continue
        v_dia = 0.0
        p_dia = 0.0
        es_op_any = False
        es_festivo = cur in festivos_set
        for u in unidades:
            cod = str(u["codigo"]).strip().upper()
            meta = dist_unidad[cod].get(cur)
            if meta:
                p_dia += float(meta["presupuesto_diario"] or 0.0)
                es_op_any = es_op_any or bool(meta["es_operativo"])
            if cur <= fecha_referencia:
                v_dia += _venta_unidad_en_fecha(cod, cur)
        v_dia = _redondear2(v_dia)
        p_dia = _redondear2(p_dia)
        if cur <= fecha_referencia:
            acum_ventas = _redondear2(acum_ventas + v_dia)
        acum_presup = _redondear2(acum_presup + p_dia)
        desv_dia, desv_dia_pct = calcular_desviacion(v_dia, p_dia)
        serie_diaria.append({
            "fecha": cur.isoformat(),
            "dia_semana": cur.weekday(),
            "es_operativo": es_op_any,
            "es_festivo": es_festivo,
            "es_futuro": cur > fecha_referencia,
            "ventas_reales": v_dia if cur <= fecha_referencia else None,
            "presupuesto_diario": p_dia,
            "cumplimiento_pct": calcular_cumplimiento_pct(v_dia, p_dia) if cur <= fecha_referencia else None,
            "desviacion_monto": desv_dia if cur <= fecha_referencia else None,
            "desviacion_pct": desv_dia_pct if cur <= fecha_referencia else None,
            "acumulado_ventas": acum_ventas if cur <= fecha_referencia else None,
            "acumulado_presupuesto": acum_presup,
        })
        cur += timedelta(days=1)

    return {
        "fecha_referencia": fecha_referencia.isoformat(),
        "rango_acumulado": {
            "fecha_inicio": fecha_inicio_acumulado.isoformat(),
            "fecha_fin": fecha_fin_acumulado.isoformat(),
        },
        "fuentes_canonicas": {
            "presupuestos": "dbo.Finanzas_Presupuestos (Tipo='Ingreso', Activo=1)",
            "ventas_cerradas": "dbo.Comercial_KPIs_Diarios_v2 (ventas_total con IVA, activo=1, es_demo=0)",
            "ventas_dia_actual": "modules.comercial_analytics.repository_operational.build_current_operation (Comercial_Ventas_Dia_Abiertas_v2)",
            "horarios_operativos": "dbo.Sistema_HorariosServicioUnidad",
            "calendario_laboral": "dbo.RH_Calendario_Laboral",
        },
        "contrato_ventas": {
            "incluir_dia_actual": bool(incluir_dia_actual),
            "fecha_corte_aplicada": fecha_referencia.isoformat(),
            "periodos_filtrados": [
                f"{a:04d}-{m:02d}" for a, m in sorted(meses_acumulado_set)
            ] if meses_acumulado_set else None,
        },
        "consolidado": {
            "diario": consolidado_diario,
            "mensual": consolidado_mensual,
            "acumulado": consolidado_acumulado,
            "anual": consolidado_anual,
        },
        "por_unidad": por_unidad,
        "alertas": ordenar_alertas_por_severidad(alertas_consolidado + alertas_totales),
        "serie_diaria": serie_diaria,
    }
