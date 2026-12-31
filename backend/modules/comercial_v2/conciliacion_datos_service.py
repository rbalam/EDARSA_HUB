"""Motor canónico de Datos y Conciliación Comercial (Frente A — Worker 14.0).

Lógica pura determinista (sin dependencias SQL ni HTTP):
- Concilia ventas reales canónicas (``ventas_total`` con IVA, nunca subtotal ni
  ``ventas_sin_propina``) contra:
  1. Presupuesto comercial vigente (puente con ``presupuestos_service``).
  2. Anticipos de eventos/clientes (pasivo financiero / depósito, excluidos de
     venta efectiva hasta su consumo real para evitar doble conteo).
  3. Cavas corporativas / Cava de Socios (distinción estricta entre cargo o
     abono financiero de cava vs venta efectiva consumida en POS).
  4. Aplicaciones de delivery y canales de terceros (venta bruta POS, comisión,
     retención y neto liquidable homologado por canal).
  5. Homologación multicanal POS (SoftRestaurant, MPRO y Toast POS) bajo una
     única matriz de paridad con clasificación explícita ``MEDICION_DIRECTA``,
     ``PROXY_HOMOLOGADO`` y ``DATO_AUSENTE``.

Reglas EDARSAHUB:
- Una sola fuente de verdad por concepto.
- Sin hardcodes de unidades de negocio ni políticas de comisión fijas.
- Fail-closed ante entradas inválidas o fuera de alcance.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

MOTOR_SOFT = "SOFTRESTAURANT"
MOTOR_MPRO = "MPRO"
MOTOR_TOAST = "TOAST_POS"
MOTORES_CANONICOS = (MOTOR_SOFT, MOTOR_MPRO, MOTOR_TOAST)

CLASIFICACION_VENTA_EFECTIVA = "VENTA_EFECTIVA"
CLASIFICACION_ANTICIPO_FINANCIERO = "ANTICIPO_FINANCIERO"
CLASIFICACION_CAVA_FINANCIERA = "CAVA_FINANCIERA"
CLASIFICACION_APP_DELIVERY = "APLICACION_DELIVERY"
CLASIFICACION_CANCELADO_EXCLUIDO = "CANCELADO_EXCLUIDO"

CANAL_SALON = "SALON"
CANAL_UBER_EATS = "UBER_EATS"
CANAL_RAPPI = "RAPPI"
CANAL_DIDI_FOOD = "DIDI_FOOD"
CANAL_OTRA_APP = "OTRA_APP_DELIVERY"

ESTADO_CONCILIADO = "CONCILIADO"
ESTADO_VARIACION_MENOR = "VARIACION_MENOR"
ESTADO_BRECHA_CRITICA = "BRECHA_CRITICA"
ESTADO_SIN_BASE = "SIN_BASE"

_TOKENS_ANTICIPO = (
    "anticipo",
    "deposito evento",
    "depósito evento",
    "apartado evento",
    "abono evento",
    "reserva prepagada",
    "prepago evento",
    "certificado regalo",
    "gift card",
)
_TOKENS_CAVA_FINANCIERA = (
    "cava socio",
    "cava corporativa",
    "membresia cava",
    "membresía cava",
    "abono cava",
    "recarga cava",
    "resguardo cava",
    "anticipo cava",
)
_MAPA_APPS_DELIVERY = (
    (CANAL_UBER_EATS, ("uber eats", "ubereats", "uber_eats")),
    (CANAL_RAPPI, ("rappi",)),
    (CANAL_DIDI_FOOD, ("didi food", "didifood", "didi_food", "didi")),
    (CANAL_OTRA_APP, ("delivery", "app externa", "pick up app", "plataforma externa", "sin delantal", "cornershop")),
)

TOLERANCIA_CONCILIACION_MXN_DEFAULT = 1.00
TOLERANCIA_VARIACION_PCT_DEFAULT = 0.50


def _to_float(value: Any, default: float = 0.0) -> float:
    if value is None or value == "":
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _norm_text(value: Any) -> str:
    return " ".join(str(value or "").strip().lower().split())


def _round2(value: float) -> float:
    return round(float(value), 2)


def normalizar_motor_pos(raw: Any) -> str:
    """Normaliza alias de origen POS a los tres motores canónicos de EDARSAHUB."""
    txt = _norm_text(raw).replace("-", "_").replace(" ", "_")
    if not txt:
        return "DESCONOCIDO"
    if "toast" in txt:
        return MOTOR_TOAST
    if "mpro" in txt or "micros" in txt:
        return MOTOR_MPRO
    if "soft" in txt or txt in {"sr", "sr10", "sr11"}:
        return MOTOR_SOFT
    return txt.upper()


def detectar_canal_aplicacion(
    *,
    canal_raw: Any = None,
    forma_pago_raw: Any = None,
    tipo_servicio_raw: Any = None,
    etiqueta_raw: Any = None,
) -> Optional[str]:
    """Identifica si una operación corresponde a una aplicación de delivery."""
    blob = " ".join(
        _norm_text(v)
        for v in (canal_raw, forma_pago_raw, tipo_servicio_raw, etiqueta_raw)
        if v not in (None, "")
    )
    if not blob:
        return None
    for canal_canonico, tokens in _MAPA_APPS_DELIVERY:
        if any(tok in blob for tok in tokens):
            return canal_canonico
    return None


def clasificar_movimiento_comercial(row: Mapping[str, Any]) -> Dict[str, Any]:
    """Clasifica un registro de detalle/orden POS separando venta efectiva de partidas financieras.

    Garantiza que:
    - Registros con ``cancelado_origen=1`` se excluyen de venta efectiva.
    - Anticipos y cargas/membresías financieras de Cava nunca inflan ``ventas_total``
      efectiva (se reportan como pasivo financiero / conciliación aparte).
    - Aplicaciones de delivery se contabilizan con su venta bruta con IVA y su
      canal identificado para conciliar comisiones y liquidación.
    """
    cancelado = bool(_to_int(row.get("cancelado_origen"), 0) == 1 or row.get("cancelado") is True)
    importe_con_iva = _to_float(
        row.get("importe_con_iva")
        if row.get("importe_con_iva") is not None
        else row.get("ventas_total", row.get("total", row.get("importe", 0.0)))
    )
    propina = _to_float(row.get("propina", row.get("propinas", 0.0)))
    descuento = _to_float(row.get("descuento", row.get("descuentos", 0.0)))

    if cancelado:
        return {
            "clasificacion": CLASIFICACION_CANCELADO_EXCLUIDO,
            "es_venta_efectiva": False,
            "canal": CANAL_SALON,
            "importe_con_iva": _round2(importe_con_iva),
            "propina": _round2(propina),
            "descuento": _round2(descuento),
            "motivo": "Registro marcado cancelado en POS origen",
        }

    if bool(row.get("es_cava_financiera")):
        return {
            "clasificacion": CLASIFICACION_CAVA_FINANCIERA,
            "es_venta_efectiva": False,
            "canal": "CAVA_FINANCIERA",
            "importe_con_iva": _round2(importe_con_iva),
            "propina": 0.0,
            "descuento": 0.0,
            "motivo": "Movimiento financiero de Cava (cargo/membresía/resguardo, no venta de consumo)",
        }

    if bool(row.get("es_anticipo")):
        return {
            "clasificacion": CLASIFICACION_ANTICIPO_FINANCIERO,
            "es_venta_efectiva": False,
            "canal": "ANTICIPOS",
            "importe_con_iva": _round2(importe_con_iva),
            "propina": 0.0,
            "descuento": 0.0,
            "motivo": "Anticipo/depósito financiero diferido (excluido de venta efectiva hasta consumo)",
        }

    texto_descriptivo = " ".join(
        _norm_text(row.get(k))
        for k in (
            "categoria",
            "familia",
            "subfamilia",
            "grupo",
            "nombre_producto",
            "descripcion",
            "concepto",
            "tipo_movimiento",
        )
        if row.get(k) not in (None, "")
    )

    if any(tok in texto_descriptivo for tok in _TOKENS_CAVA_FINANCIERA):
        return {
            "clasificacion": CLASIFICACION_CAVA_FINANCIERA,
            "es_venta_efectiva": False,
            "canal": "CAVA_FINANCIERA",
            "importe_con_iva": _round2(importe_con_iva),
            "propina": 0.0,
            "descuento": 0.0,
            "motivo": "Clasificado como partida financiera de Cava por concepto canónico",
        }

    if any(tok in texto_descriptivo for tok in _TOKENS_ANTICIPO):
        return {
            "clasificacion": CLASIFICACION_ANTICIPO_FINANCIERO,
            "es_venta_efectiva": False,
            "canal": "ANTICIPOS",
            "importe_con_iva": _round2(importe_con_iva),
            "propina": 0.0,
            "descuento": 0.0,
            "motivo": "Clasificado como anticipo financiero por concepto canónico",
        }

    canal_app = detectar_canal_aplicacion(
        canal_raw=row.get("canal"),
        forma_pago_raw=row.get("forma_pago") or row.get("metodo_pago"),
        tipo_servicio_raw=row.get("tipo_servicio") or row.get("dining_option"),
        etiqueta_raw=texto_descriptivo,
    )
    if canal_app:
        return {
            "clasificacion": CLASIFICACION_APP_DELIVERY,
            "es_venta_efectiva": True,
            "canal": canal_app,
            "importe_con_iva": _round2(importe_con_iva),
            "propina": _round2(propina),
            "descuento": _round2(descuento),
            "motivo": f"Venta efectiva vía aplicación externa ({canal_app})",
        }

    return {
        "clasificacion": CLASIFICACION_VENTA_EFECTIVA,
        "es_venta_efectiva": True,
        "canal": CANAL_SALON,
        "importe_con_iva": _round2(importe_con_iva),
        "propina": _round2(propina),
        "descuento": _round2(descuento),
        "motivo": "Venta efectiva directa en unidad",
    }


def evaluar_estado_conciliacion(
    *,
    venta_canonica: float,
    venta_detalle: float,
    tolerancia_mxn: float = TOLERANCIA_CONCILIACION_MXN_DEFAULT,
    tolerancia_pct: float = TOLERANCIA_VARIACION_PCT_DEFAULT,
) -> Dict[str, Any]:
    """Evalúa la paridad entre ``vw_Comercial_KPIs_Diarios_v2_Runtime`` y detalle homologado."""
    canon = _round2(venta_canonica)
    det = _round2(venta_detalle)
    diferencia = _round2(det - canon)
    abs_dif = abs(diferencia)
    if canon == 0.0 and det == 0.0:
        return {
            "estado": ESTADO_SIN_BASE,
            "diferencia_mxn": 0.0,
            "diferencia_pct": None,
        }
    base = canon if canon > 0 else det
    dif_pct = _round2((abs_dif / base) * 100.0) if base > 0 else None
    if abs_dif <= max(0.0, float(tolerancia_mxn)):
        estado = ESTADO_CONCILIADO
    elif dif_pct is not None and dif_pct <= max(0.0, float(tolerancia_pct)):
        estado = ESTADO_VARIACION_MENOR
    else:
        estado = ESTADO_BRECHA_CRITICA
    return {
        "estado": estado,
        "diferencia_mxn": diferencia,
        "diferencia_pct": dif_pct,
    }


def construir_matriz_homologacion_pos_frente_a(
    unidades_catalogo: Sequence[Mapping[str, Any]],
) -> Dict[str, Any]:
    """Retorna matriz declarativa de homologación POS (SoftRestaurant, MPRO, Toast)."""
    conteo_motores: Dict[str, int] = defaultdict(int)
    unidades_por_motor: Dict[str, List[str]] = defaultdict(list)
    for u in unidades_catalogo:
        motor = normalizar_motor_pos(u.get("system_type") or u.get("motor_pos"))
        codigo = str(u.get("codigo") or u.get("unidad_negocio_pk") or "").strip().upper()
        if not codigo:
            continue
        conteo_motores[motor] += 1
        unidades_por_motor[motor].append(codigo)

    campos_canonicos = [
        {
            "campo_canonico": "ventas_total_con_iva",
            "softrestaurant": {"fuente": "vw_Comercial_KPIs_Diarios_v2_Runtime.ventas_total", "calidad": "MEDICION_DIRECTA"},
            "mpro": {"fuente": "vw_Comercial_KPIs_Diarios_v2_Runtime.ventas_total", "calidad": "MEDICION_DIRECTA"},
            "toast_pos": {"fuente": "Sync_Sales.TotalConIVA / vw_Comercial_KPIs_Diarios_v2_Runtime", "calidad": "MEDICION_DIRECTA"},
        },
        {
            "campo_canonico": "anticipos_financieros",
            "softrestaurant": {"fuente": "Comercial_Inteligencia_VentasDetalleProducto (filtro concepto/tipo)", "calidad": "PROXY_HOMOLOGADO"},
            "mpro": {"fuente": "Comercial_Inteligencia_VentasDetalleProducto (filtro concepto/tipo)", "calidad": "PROXY_HOMOLOGADO"},
            "toast_pos": {"fuente": "Sync_Sales (payment/check deferred flag)", "calidad": "PROXY_HOMOLOGADO"},
        },
        {
            "campo_canonico": "cavas_financieras_vs_consumo",
            "softrestaurant": {"fuente": "CavaSocios_Cargos + VentasDetalleProducto", "calidad": "MEDICION_DIRECTA"},
            "mpro": {"fuente": "CavaSocios_Cargos + VentasDetalleProducto", "calidad": "MEDICION_DIRECTA"},
            "toast_pos": {"fuente": "CavaSocios_Cargos (si aplica unidad)", "calidad": "PROXY_HOMOLOGADO"},
        },
        {
            "campo_canonico": "aplicaciones_delivery",
            "softrestaurant": {"fuente": "VentasDetalleProducto (canal/forma_pago/tipo_servicio)", "calidad": "PROXY_HOMOLOGADO"},
            "mpro": {"fuente": "VentasDetalleProducto (canal/forma_pago)", "calidad": "PROXY_HOMOLOGADO"},
            "toast_pos": {"fuente": "Sync_Sales.DiningOption / ExternalDelivery", "calidad": "MEDICION_DIRECTA"},
        },
        {
            "campo_canonico": "presupuesto_ventas",
            "softrestaurant": {"fuente": "dbo.Finanzas_Presupuestos (Tipo='Ingreso')", "calidad": "MEDICION_DIRECTA"},
            "mpro": {"fuente": "dbo.Finanzas_Presupuestos (Tipo='Ingreso')", "calidad": "MEDICION_DIRECTA"},
            "toast_pos": {"fuente": "dbo.Finanzas_Presupuestos (Tipo='Ingreso')", "calidad": "MEDICION_DIRECTA"},
        },
    ]

    return {
        "motores_soportados": list(MOTORES_CANONICOS),
        "unidades_por_motor": {k: sorted(v) for k, v in sorted(unidades_por_motor.items())},
        "conteo_por_motor": dict(sorted(conteo_motores.items())),
        "campos_homologados": campos_canonicos,
    }


def conciliar_datos_comerciales(
    *,
    fecha_inicio: date,
    fecha_fin: date,
    unidades_catalogo: Sequence[Mapping[str, Any]],
    kpis_diarios_rows: Iterable[Mapping[str, Any]],
    movimientos_detalle_rows: Iterable[Mapping[str, Any]],
    cava_cargos_rows: Iterable[Mapping[str, Any]] = (),
    presupuestos_por_unidad: Optional[Mapping[str, float]] = None,
    comisiones_app_pct: Optional[Mapping[str, float]] = None,
    tolerancia_mxn: float = TOLERANCIA_CONCILIACION_MXN_DEFAULT,
    tolerancia_pct: float = TOLERANCIA_VARIACION_PCT_DEFAULT,
) -> Dict[str, Any]:
    """Construye la conciliación integral de Frente A para el rango y unidades autorizadas.

    Separa estrictamente:
    - ``ventas_reales_canonicas`` (``ventas_total`` con IVA desde ``vw_Comercial_KPIs_Diarios_v2_Runtime``)
    - ``presupuesto_periodo`` (desde ``dbo.Finanzas_Presupuestos``, si existe)
    - ``anticipos_financieros`` (excluidos de venta efectiva)
    - ``cavas_financieras`` (cargos/membresías de cava vs consumo efectivo, sin doble conteo)
    - ``aplicaciones_delivery`` (venta bruta, comisión parametrizada por configuración y neto estimado)
    - ``homologacion_pos`` (paridad por motor SoftRestaurant, MPRO y Toast POS)
    """
    if fecha_fin < fecha_inicio:
        raise ValueError("fecha_fin no puede ser menor a fecha_inicio")

    comisiones = {
        str(k).strip().upper(): max(0.0, min(100.0, _to_float(v, 0.0)))
        for k, v in (comisiones_app_pct or {}).items()
    }
    presupuestos_map = {
        str(k).strip().upper(): _round2(max(0.0, _to_float(v, 0.0)))
        for k, v in (presupuestos_por_unidad or {}).items()
    }

    unidades_idx: Dict[str, Dict[str, Any]] = {}
    pk_to_code: Dict[str, str] = {}
    for u in unidades_catalogo:
        code = str(u.get("codigo") or "").strip().upper()
        pk = str(u.get("unidad_negocio_pk") or u.get("id") or code).strip()
        if not code:
            continue
        motor = normalizar_motor_pos(u.get("system_type") or u.get("motor_pos"))
        unidades_idx[code] = {
            "unidad_negocio_pk": pk,
            "unidad_codigo": code,
            "unidad_nombre": str(u.get("nombre") or code).strip(),
            "motor_pos": motor,
            "ventas_reales_canonicas": 0.0,
            "tickets_total": 0,
            "pax_total": 0,
            "propinas_total": 0.0,
            "descuentos_total": 0.0,
            "venta_efectiva_detalle": 0.0,
            "venta_salon_detalle": 0.0,
            "venta_apps_delivery": 0.0,
            "anticipos_financieros": 0.0,
            "cavas_financieras_pos": 0.0,
            "cavas_cargos_sql": 0.0,
            "cancelado_excluido": 0.0,
            "presupuesto_periodo": presupuestos_map.get(pk.upper(), presupuestos_map.get(code, 0.0)),
            "apps_desglose": defaultdict(lambda: {"venta_bruta": 0.0, "registros": 0}),
        }
        pk_to_code[pk.upper()] = code
        pk_to_code[code] = code

    def _resolve_code(row: Mapping[str, Any]) -> Optional[str]:
        for key in ("unidad_codigo", "sucursal_codigo", "unidad_negocio_pk", "unidad_id", "codigo"):
            val = str(row.get(key) or "").strip().upper()
            if val in pk_to_code:
                return pk_to_code[val]
        return None

    for row in kpis_diarios_rows:
        code = _resolve_code(row)
        if not code:
            continue
        acc = unidades_idx[code]
        acc["ventas_reales_canonicas"] += _to_float(row.get("ventas_total"), 0.0)
        acc["tickets_total"] += _to_int(row.get("tickets_total", row.get("cheques_total")), 0)
        acc["pax_total"] += _to_int(row.get("pax_total", row.get("comensales")), 0)
        acc["propinas_total"] += _to_float(row.get("propinas_total", row.get("propinas")), 0.0)
        acc["descuentos_total"] += _to_float(row.get("descuentos_total", row.get("descuentos")), 0.0)

    apps_globales: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {"canal": "", "venta_bruta": 0.0, "registros": 0, "comision_pct": None, "comision_estimada": None, "neto_estimado": None}
    )

    for row in movimientos_detalle_rows:
        code = _resolve_code(row)
        if not code:
            continue
        acc = unidades_idx[code]
        clas = clasificar_movimiento_comercial(row)
        monto = clas["importe_con_iva"]
        c_tipo = clas["clasificacion"]
        if c_tipo == CLASIFICACION_CANCELADO_EXCLUIDO:
            acc["cancelado_excluido"] += monto
        elif c_tipo == CLASIFICACION_ANTICIPO_FINANCIERO:
            acc["anticipos_financieros"] += monto
        elif c_tipo == CLASIFICACION_CAVA_FINANCIERA:
            acc["cavas_financieras_pos"] += monto
        elif c_tipo == CLASIFICACION_APP_DELIVERY:
            acc["venta_efectiva_detalle"] += monto
            acc["venta_apps_delivery"] += monto
            canal = clas["canal"]
            acc["apps_desglose"][canal]["venta_bruta"] += monto
            acc["apps_desglose"][canal]["registros"] += 1
            apps_globales[canal]["canal"] = canal
            apps_globales[canal]["venta_bruta"] += monto
            apps_globales[canal]["registros"] += 1
        else:
            acc["venta_efectiva_detalle"] += monto
            acc["venta_salon_detalle"] += monto

    for crow in cava_cargos_rows:
        code = _resolve_code(crow)
        if not code:
            continue
        unidades_idx[code]["cavas_cargos_sql"] += _to_float(crow.get("monto", crow.get("importe")), 0.0)

    por_unidad: List[Dict[str, Any]] = []
    por_motor: Dict[str, Dict[str, Any]] = defaultdict(
        lambda: {
            "motor_pos": "",
            "unidades": 0,
            "ventas_reales_canonicas": 0.0,
            "venta_efectiva_detalle": 0.0,
            "anticipos_financieros": 0.0,
            "cavas_financieras_total": 0.0,
            "venta_apps_delivery": 0.0,
        }
    )

    tot_canon = 0.0
    tot_detalle = 0.0
    tot_presupuesto = 0.0
    tot_anticipos = 0.0
    tot_cavas_pos = 0.0
    tot_cavas_sql = 0.0
    tot_apps = 0.0
    tot_cancelado = 0.0
    tot_tickets = 0
    tot_pax = 0
    alertas: List[Dict[str, Any]] = []

    for code in sorted(unidades_idx):
        u = unidades_idx[code]
        v_canon = _round2(u["ventas_reales_canonicas"])
        v_det = _round2(u["venta_efectiva_detalle"])
        v_pres = _round2(u["presupuesto_periodo"])
        v_ant = _round2(u["anticipos_financieros"])
        v_cava_pos = _round2(u["cavas_financieras_pos"])
        v_cava_sql = _round2(u["cavas_cargos_sql"])
        v_apps = _round2(u["venta_apps_delivery"])
        v_canc = _round2(u["cancelado_excluido"])

        eval_conc = evaluar_estado_conciliacion(
            venta_canonica=v_canon,
            venta_detalle=v_det,
            tolerancia_mxn=tolerancia_mxn,
            tolerancia_pct=tolerancia_pct,
        )
        cumplimiento_pct = _round2((v_canon / v_pres) * 100.0) if v_pres > 0 else None
        cheque_prom = _round2(v_canon / u["tickets_total"]) if u["tickets_total"] > 0 else 0.0
        consumo_pax = _round2(v_canon / u["pax_total"]) if u["pax_total"] > 0 else 0.0

        # Detección de posible doble conteo Cava (cargo financiero en SQL + cargo financiero en POS)
        doble_conteo_cava_riesgo = bool(v_cava_pos > 0 and v_cava_sql > 0)
        if eval_conc["estado"] == ESTADO_BRECHA_CRITICA:
            alertas.append({
                "tipo": "BRECHA_CONCILIACION_VENTAS",
                "severidad": "ALTA",
                "unidad_codigo": code,
                "motor_pos": u["motor_pos"],
                "diferencia_mxn": eval_conc["diferencia_mxn"],
                "diferencia_pct": eval_conc["diferencia_pct"],
                "mensaje": (
                    f"Brecha de conciliación en {code} ({u['motor_pos']}): "
                    f"detalle efectivo vs KPI canónico difiere en {eval_conc['diferencia_mxn']:+.2f} MXN"
                ),
            })
        if doble_conteo_cava_riesgo:
            alertas.append({
                "tipo": "REVISION_DOBLE_CONTEO_CAVA",
                "severidad": "MEDIA",
                "unidad_codigo": code,
                "motor_pos": u["motor_pos"],
                "cavas_pos_mxn": v_cava_pos,
                "cavas_sql_mxn": v_cava_sql,
                "mensaje": (
                    f"Se detectaron partidas financieras de Cava en POS ({v_cava_pos:.2f}) y "
                    f"en CavaSocios_Cargos ({v_cava_sql:.2f}); excluidas de venta efectiva para evitar doble conteo."
                ),
            })

        por_unidad.append({
            "unidad_negocio_pk": u["unidad_negocio_pk"],
            "unidad_codigo": code,
            "unidad_nombre": u["unidad_nombre"],
            "motor_pos": u["motor_pos"],
            "ventas_reales_canonicas": v_canon,
            "venta_efectiva_detalle": v_det,
            "venta_salon_detalle": _round2(u["venta_salon_detalle"]),
            "venta_apps_delivery": v_apps,
            "presupuesto_periodo": v_pres,
            "cumplimiento_presupuesto_pct": cumplimiento_pct,
            "anticipos_financieros": v_ant,
            "cavas_financieras_pos": v_cava_pos,
            "cavas_cargos_sql": v_cava_sql,
            "cancelado_excluido": v_canc,
            "tickets_total": u["tickets_total"],
            "pax_total": u["pax_total"],
            "cheque_promedio": cheque_prom,
            "consumo_por_persona": consumo_pax,
            "conciliacion": eval_conc,
            "apps_desglose": {
                k: {"venta_bruta": _round2(v["venta_bruta"]), "registros": v["registros"]}
                for k, v in sorted(u["apps_desglose"].items())
            },
        })

        m = por_motor[u["motor_pos"]]
        m["motor_pos"] = u["motor_pos"]
        m["unidades"] += 1
        m["ventas_reales_canonicas"] += v_canon
        m["venta_efectiva_detalle"] += v_det
        m["anticipos_financieros"] += v_ant
        m["cavas_financieras_total"] += v_cava_pos + v_cava_sql
        m["venta_apps_delivery"] += v_apps

        tot_canon += v_canon
        tot_detalle += v_det
        tot_presupuesto += v_pres
        tot_anticipos += v_ant
        tot_cavas_pos += v_cava_pos
        tot_cavas_sql += v_cava_sql
        tot_apps += v_apps
        tot_cancelado += v_canc
        tot_tickets += u["tickets_total"]
        tot_pax += u["pax_total"]

    apps_resumen: List[Dict[str, Any]] = []
    for canal in sorted(apps_globales):
        item = apps_globales[canal]
        bruta = _round2(item["venta_bruta"])
        pct = comisiones.get(canal)
        if pct is not None:
            com_est = _round2(bruta * (pct / 100.0))
            neto_est = _round2(bruta - com_est)
            fuente_com = "CONFIGURADA"
        else:
            com_est = None
            neto_est = None
            fuente_com = "NO_CONFIGURADA"
        apps_resumen.append({
            "canal": canal,
            "venta_bruta_con_iva": bruta,
            "registros": item["registros"],
            "comision_pct": pct,
            "comision_estimada": com_est,
            "neto_liquidable_estimado": neto_est,
            "estado_comision": fuente_com,
        })

    resumen_motores = []
    for motor_key in sorted(por_motor):
        m = por_motor[motor_key]
        eval_m = evaluar_estado_conciliacion(
            venta_canonica=m["ventas_reales_canonicas"],
            venta_detalle=m["venta_efectiva_detalle"],
            tolerancia_mxn=tolerancia_mxn,
            tolerancia_pct=tolerancia_pct,
        )
        resumen_motores.append({
            "motor_pos": m["motor_pos"],
            "unidades": m["unidades"],
            "ventas_reales_canonicas": _round2(m["ventas_reales_canonicas"]),
            "venta_efectiva_detalle": _round2(m["venta_efectiva_detalle"]),
            "anticipos_financieros": _round2(m["anticipos_financieros"]),
            "cavas_financieras_total": _round2(m["cavas_financieras_total"]),
            "venta_apps_delivery": _round2(m["venta_apps_delivery"]),
            "conciliacion": eval_m,
        })

    conc_global = evaluar_estado_conciliacion(
        venta_canonica=tot_canon,
        venta_detalle=tot_detalle,
        tolerancia_mxn=tolerancia_mxn,
        tolerancia_pct=tolerancia_pct,
    )

    return {
        "schema": "edarsahub.comercial.datos-conciliacion.frente-a.v1",
        "periodo": {
            "fecha_inicio": fecha_inicio.isoformat(),
            "fecha_fin": fecha_fin.isoformat(),
        },
        "reglas_canonicas": {
            "kpi_venta_principal": "ventas_total_con_iva",
            "anticipos_excluidos_de_venta_efectiva": True,
            "cavas_financieras_excluidas_de_venta_efectiva": True,
            "cancelado_origen_excluido": True,
            "tolerancia_mxn": tolerancia_mxn,
            "tolerancia_pct": tolerancia_pct,
        },
        "resumen_global": {
            "unidades_evaluadas": len(por_unidad),
            "ventas_reales_canonicas": _round2(tot_canon),
            "venta_efectiva_detalle": _round2(tot_detalle),
            "presupuesto_periodo": _round2(tot_presupuesto),
            "cumplimiento_presupuesto_pct": _round2((tot_canon / tot_presupuesto) * 100.0) if tot_presupuesto > 0 else None,
            "anticipos_financieros_excluidos": _round2(tot_anticipos),
            "cavas_financieras_pos_excluidas": _round2(tot_cavas_pos),
            "cavas_cargos_sql_referencia": _round2(tot_cavas_sql),
            "venta_aplicaciones_delivery": _round2(tot_apps),
            "cancelado_excluido": _round2(tot_cancelado),
            "tickets_total": tot_tickets,
            "pax_total": tot_pax,
            "cheque_promedio": _round2(tot_canon / tot_tickets) if tot_tickets > 0 else 0.0,
            "consumo_por_persona": _round2(tot_canon / tot_pax) if tot_pax > 0 else 0.0,
            "conciliacion": conc_global,
        },
        "aplicaciones_delivery": apps_resumen,
        "homologacion_por_motor": resumen_motores,
        "matriz_homologacion": construir_matriz_homologacion_pos_frente_a(unidades_catalogo),
        "por_unidad": por_unidad,
        "alertas": alertas,
    }
