"""
Motor canónico de costeo y normalización de recetas para Costos y Márgenes.

Fuente única de verdad dentro del dominio `costos_margenes` para:
- normalización de unidades y factores de conversión deterministas (KG/GR, LT/ML);
- valuación de líneas de receta y elaborados desde EDARSAHUB SQL (NO-LIVE)
  reutilizando `Sync_Productos_Insumos` cuando el snapshot del insumo es
  vigente (`SyncedAtMexico >= receta.SyncedAtMexico`) y compatible en unidad;
- protección fail-closed ante unidades incompatibles o catálogos más antiguos
  (conserva el snapshot histórico sin sobrescribirlo y emite alerta de homologación);
- precisión Decimal completa en el cálculo `cantidad * costo_unitario_normalizado`
  sin redondear cantidades antes de calcular.
"""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, Optional, Tuple


METODOS_VALUACION_PERMITIDOS = frozenset({
    "VIGENTE",
    "COSTO_PROMEDIO",
    "ULTIMO_COSTO",
    "SNAPSHOT",
})

_UNIT_CANONICAL_MAP: Dict[str, str] = {
    "KG": "KG",
    "KGS": "KG",
    "KILO": "KG",
    "KILOS": "KG",
    "KILOGRAMO": "KG",
    "KILOGRAMOS": "KG",
    "G": "GR",
    "GR": "GR",
    "GRS": "GR",
    "GR.": "GR",
    "GRAMO": "GR",
    "GRAMOS": "GR",
    "L": "LT",
    "LT": "LT",
    "LTS": "LT",
    "LITRO": "LT",
    "LITROS": "LT",
    "ML": "ML",
    "MLS": "ML",
    "MILILITRO": "ML",
    "MILILITROS": "ML",
    "PZ": "PZ",
    "PZA": "PZ",
    "PZAS": "PZ",
    "PIEZA": "PZ",
    "PIEZAS": "PZ",
    "UN": "UN",
    "UND": "UN",
    "UNIDAD": "UN",
    "UNIDADES": "UN",
}

# Factor que convierte costo unitario desde unidad_insumo hacia unidad_receta:
# costo_en_unidad_receta = costo_en_unidad_insumo * factor
_CONVERSION_FACTORS: Dict[Tuple[str, str], Decimal] = {
    ("KG", "GR"): Decimal("0.001"),
    ("GR", "KG"): Decimal("1000"),
    ("LT", "ML"): Decimal("0.001"),
    ("ML", "LT"): Decimal("1000"),
}


def normalizar_metodo_costo(metodo: Optional[str]) -> str:
    """Valida y normaliza el método de valuación solicitado (fail-closed)."""
    if metodo is None or not str(metodo).strip():
        return "VIGENTE"
    normalized = str(metodo).strip().upper()
    if normalized not in METODOS_VALUACION_PERMITIDOS:
        raise ValueError(
            "Método de costo inválido. Valores permitidos: "
            "VIGENTE, COSTO_PROMEDIO, ULTIMO_COSTO, SNAPSHOT."
        )
    return normalized


def to_decimal(value: Any, default: Optional[Decimal] = None) -> Optional[Decimal]:
    """Convierte a Decimal preservando precisión exacta sin pasar por float."""
    if value is None:
        return default
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return default
    try:
        dec = Decimal(str(value).strip())
        if not dec.is_finite():
            return default
        return dec
    except (InvalidOperation, ValueError, TypeError):
        return default


def round_decimal(value: Optional[Decimal], places: int = 6) -> Optional[float]:
    """Redondea Decimal con HALF_UP únicamente para salida serializable."""
    if value is None:
        return None
    quant = Decimal("1") if places <= 0 else Decimal(f"1e-{places}")
    return float(value.quantize(quant, rounding=ROUND_HALF_UP))


def normalizar_unidad(unidad: Optional[str]) -> str:
    """Normaliza abreviaturas de unidad a su forma canónica."""
    raw = str(unidad or "").strip().upper()
    if not raw:
        return ""
    return _UNIT_CANONICAL_MAP.get(raw, raw)


def resolver_factor_conversion(
    unidad_insumo: Optional[str],
    unidad_receta: Optional[str],
) -> Tuple[Optional[Decimal], Optional[str]]:
    """
    Resuelve el factor determinista para expresar el costo unitario del insumo
    en la unidad de la receta.

    Retorna:
        (factor, motivo_incompatibilidad)
        - factor = Decimal('1') si las unidades canónicas coinciden.
        - factor = Decimal('0.001') o Decimal('1000') para KG<->GR y LT<->ML.
        - factor = None y motivo descriptivo si no existe conversión determinista.
    """
    u_ins = normalizar_unidad(unidad_insumo)
    u_rec = normalizar_unidad(unidad_receta)

    if not u_ins or not u_rec:
        return None, (
            f"UNIDAD_FALTANTE: receta={unidad_receta or 'SIN_UNIDAD'} "
            f"vs insumo={unidad_insumo or 'SIN_UNIDAD'}"
        )

    if u_ins == u_rec:
        return Decimal("1"), None

    factor = _CONVERSION_FACTORS.get((u_ins, u_rec))
    if factor is not None:
        return factor, None

    return None, (
        f"UNIDAD_INCOMPATIBLE: receta={u_rec} vs insumo={u_ins} "
        "(sin factor de conversión determinista)"
    )


def _es_insumo_vigente(
    fecha_insumo: Optional[datetime],
    fecha_receta: Optional[datetime],
) -> bool:
    """True si el catálogo de insumos es al menos tan reciente como la receta."""
    if fecha_insumo is None:
        return False
    if fecha_receta is None:
        return True
    try:
        return fecha_insumo >= fecha_receta
    except TypeError:
        return str(fecha_insumo) >= str(fecha_receta)


def _seleccionar_costo_insumo(
    *,
    metodo: str,
    costo: Optional[Decimal],
    costo_promedio: Optional[Decimal],
    ultimo_costo: Optional[Decimal],
    costo_estandar: Optional[Decimal],
) -> Tuple[Optional[Decimal], Optional[str]]:
    """Selecciona el costo unitario del insumo según el método de valuación."""
    c_vig = costo if (costo is not None and costo > 0) else None
    c_ult = ultimo_costo if (ultimo_costo is not None and ultimo_costo > 0) else None
    c_prom = costo_promedio if (costo_promedio is not None and costo_promedio > 0) else None
    c_est = costo_estandar if (costo_estandar is not None and costo_estandar > 0) else None

    if metodo == "COSTO_PROMEDIO":
        if c_prom is not None:
            return c_prom, "COSTO_PROMEDIO_INSUMO"
        if c_vig is not None:
            return c_vig, "COSTO_VIGENTE_INSUMO_FALLBACK"
        if c_ult is not None:
            return c_ult, "ULTIMO_COSTO_INSUMO_FALLBACK"
        if c_est is not None:
            return c_est, "COSTO_ESTANDAR_INSUMO_FALLBACK"
        return None, None

    if metodo == "ULTIMO_COSTO":
        if c_ult is not None:
            return c_ult, "ULTIMO_COSTO_INSUMO"
        if c_vig is not None:
            return c_vig, "COSTO_VIGENTE_INSUMO"
        if c_prom is not None:
            return c_prom, "COSTO_PROMEDIO_INSUMO_FALLBACK"
        if c_est is not None:
            return c_est, "COSTO_ESTANDAR_INSUMO_FALLBACK"
        return None, None

    # VIGENTE (default): costo vigente -> último costo -> promedio -> estándar
    if c_vig is not None:
        return c_vig, "COSTO_VIGENTE_INSUMO"
    if c_ult is not None:
        return c_ult, "ULTIMO_COSTO_INSUMO"
    if c_prom is not None:
        return c_prom, "COSTO_PROMEDIO_INSUMO"
    if c_est is not None:
        return c_est, "COSTO_ESTANDAR_INSUMO"
    return None, None


def valuar_linea_receta(
    row: Dict[str, Any],
    *,
    metodo_costo: str = "VIGENTE",
    fuente_snapshot: str = "SYNC_PRODUCTOS_RECETAS",
) -> Dict[str, Any]:
    """
    Valúa una línea de receta o elaborado usando precisión Decimal completa.

    Nunca redondea la cantidad antes de calcular el costo extendido.
    Conserva los costos históricos del snapshot en campos separados y reporta
    trazabilidad completa (método, fuente, fechas, conversión y homologación).
    """
    metodo = normalizar_metodo_costo(metodo_costo)

    cantidad = to_decimal(
        row.get("cantidad") if row.get("cantidad") is not None else row.get("Cantidad"),
        Decimal("0"),
    ) or Decimal("0")

    unidad_receta = str(row.get("unidad_medida") or "PZA").strip()
    unidad_insumo_raw = row.get("insumo_unidad_medida")
    unidad_insumo = str(unidad_insumo_raw).strip() if unidad_insumo_raw else None

    cu_snapshot = to_decimal(row.get("costo_unitario"))
    ct_snapshot_raw = to_decimal(row.get("costo_total"))
    if ct_snapshot_raw is not None:
        ct_snapshot = ct_snapshot_raw
    elif cu_snapshot is not None:
        ct_snapshot = cantidad * cu_snapshot
    else:
        ct_snapshot = Decimal("0")

    fecha_receta = row.get("receta_synced_at")
    fecha_insumo = row.get("insumo_synced_at")
    insumo_encontrado = bool(row.get("insumo_id"))

    ins_costo = to_decimal(row.get("insumo_costo"))
    ins_cp = to_decimal(row.get("insumo_costo_promedio"))
    ins_uc = to_decimal(row.get("insumo_ultimo_costo"))
    ins_ce = to_decimal(row.get("insumo_costo_estandar"))

    prod_homologado_id = row.get("producto_homologado_id")
    prod_homologado_codigo = row.get("producto_homologado_codigo")
    prod_homologado_nombre = row.get("producto_homologado_nombre")

    factor_conversion: Optional[Decimal] = None
    motivos_homologacion = []

    if not insumo_encontrado:
        motivos_homologacion.append(
            "SIN_INSUMO_ACTIVO_EN_SYNC_INSUMOS"
        )
    else:
        factor_conversion, motivo_unidad = resolver_factor_conversion(
            unidad_insumo,
            unidad_receta,
        )
        if motivo_unidad:
            motivos_homologacion.append(motivo_unidad)

    if prod_homologado_id is None:
        motivos_homologacion.append("SIN_HOMOLOGACION_EN_CATALOGO_CORPORATIVO")

    insumo_vigente = insumo_encontrado and _es_insumo_vigente(
        fecha_insumo,
        fecha_receta,
    )

    usar_insumo = (
        metodo != "SNAPSHOT"
        and insumo_vigente
        and factor_conversion is not None
    )

    cu_aplicado: Optional[Decimal] = None
    ct_aplicado: Decimal = Decimal("0")
    metodo_aplicado = "COSTO_RECETA_SNAPSHOT"
    fuente_costo = fuente_snapshot
    fecha_costo = fecha_receta

    if usar_insumo:
        costo_base_insumo, metodo_insumo = _seleccionar_costo_insumo(
            metodo=metodo,
            costo=ins_costo,
            costo_promedio=ins_cp,
            ultimo_costo=ins_uc,
            costo_estandar=ins_ce,
        )
        if costo_base_insumo is not None and metodo_insumo is not None:
            cu_aplicado = costo_base_insumo * factor_conversion
            ct_aplicado = cantidad * cu_aplicado
            metodo_aplicado = metodo_insumo
            fuente_costo = "SYNC_PRODUCTOS_INSUMOS"
            fecha_costo = fecha_insumo
        else:
            # Insumo vigente sin costo positivo registrado -> conservar snapshot si tenía costo
            if cu_snapshot is not None and cu_snapshot > 0:
                cu_aplicado = cu_snapshot
                ct_aplicado = ct_snapshot
                metodo_aplicado = "COSTO_RECETA_SNAPSHOT_FALLBACK_CERO"
                fuente_costo = fuente_snapshot
                fecha_costo = fecha_receta
                motivos_homologacion.append("INSUMO_SIN_COSTO_VIGENTE_CONSERVA_SNAPSHOT")
            else:
                cu_aplicado = Decimal("0")
                ct_aplicado = Decimal("0")
                metodo_aplicado = "SIN_COSTO"
                fuente_costo = "SYNC_PRODUCTOS_INSUMOS"
                fecha_costo = fecha_insumo
    else:
        cu_aplicado = cu_snapshot if cu_snapshot is not None else Decimal("0")
        ct_aplicado = ct_snapshot
        if metodo == "SNAPSHOT":
            metodo_aplicado = "COSTO_RECETA_SNAPSHOT"
        elif insumo_encontrado and not insumo_vigente:
            metodo_aplicado = "COSTO_RECETA_SNAPSHOT_MAS_RECIENTE"
        elif insumo_encontrado and factor_conversion is None:
            metodo_aplicado = "COSTO_RECETA_SNAPSHOT_UNIDAD_INCOMPATIBLE"
        else:
            metodo_aplicado = "COSTO_RECETA_SNAPSHOT"
        fuente_costo = fuente_snapshot
        fecha_costo = fecha_receta

    diff_cu = (
        cu_aplicado - cu_snapshot
        if (cu_aplicado is not None and cu_snapshot is not None)
        else None
    )
    diff_ct = ct_aplicado - ct_snapshot

    diferencia_homologacion = len(motivos_homologacion) > 0
    motivo_homologacion = " | ".join(motivos_homologacion) if motivos_homologacion else None

    return {
        "cantidad_decimal": cantidad,
        "costo_unitario_decimal": cu_aplicado,
        "costo_total_decimal": ct_aplicado,
        "costo_unitario_snapshot_decimal": cu_snapshot,
        "costo_total_snapshot_decimal": ct_snapshot,
        "cantidad": float(cantidad),
        "unidad_medida": unidad_receta,
        "costo_unitario": round_decimal(cu_aplicado, 6),
        "costo_total": round_decimal(ct_aplicado, 6),
        "costo_unitario_snapshot": round_decimal(cu_snapshot, 6),
        "costo_total_snapshot": round_decimal(ct_snapshot, 6),
        "costo_vigente_insumo": round_decimal(ins_costo, 6),
        "costo_promedio_insumo": round_decimal(ins_cp, 6),
        "ultimo_costo_insumo": round_decimal(ins_uc, 6),
        "diferencia_costo_unitario": round_decimal(diff_cu, 6),
        "diferencia_costo_total": round_decimal(diff_ct, 6),
        "metodo_costo": metodo_aplicado,
        "fuente_costo": fuente_costo,
        "fecha_actualizacion_costo": fecha_costo,
        "fecha_actualizacion_receta": fecha_receta,
        "unidad_insumo": unidad_insumo,
        "factor_conversion": float(factor_conversion) if factor_conversion is not None else None,
        "producto_homologado_id": prod_homologado_id,
        "producto_homologado_codigo": prod_homologado_codigo,
        "producto_homologado_nombre": prod_homologado_nombre,
        "diferencia_homologacion": diferencia_homologacion,
        "motivo_homologacion": motivo_homologacion,
    }


def _sql_unidad_canonica(expr: str) -> str:
    """Expresión SQL determinista que normaliza unidades de medida."""
    clean = f"UPPER(LTRIM(RTRIM(ISNULL({expr}, ''))))"
    return f"""(
        CASE
            WHEN {clean} IN ('KG', 'KGS', 'KILO', 'KILOS', 'KILOGRAMO', 'KILOGRAMOS') THEN 'KG'
            WHEN {clean} IN ('G', 'GR', 'GRS', 'GR.', 'GRAMO', 'GRAMOS') THEN 'GR'
            WHEN {clean} IN ('L', 'LT', 'LTS', 'LITRO', 'LITROS') THEN 'LT'
            WHEN {clean} IN ('ML', 'MLS', 'MILILITRO', 'MILILITROS') THEN 'ML'
            WHEN {clean} IN ('PZ', 'PZA', 'PZAS', 'PIEZA', 'PIEZAS') THEN 'PZ'
            WHEN {clean} IN ('UN', 'UND', 'UNIDAD', 'UNIDADES') THEN 'UN'
            ELSE {clean}
        END
    )"""


def sql_costo_total_linea_vigente(
    receta_alias: str = "r",
    insumo_alias: str = "i",
) -> str:
    """
    Expresión SQL canónica para el costo total vigente de una línea de receta.

    Espeja exactamente la lógica de `valuar_linea_receta(..., metodo_costo='VIGENTE')`:
    - Usa `Sync_Productos_Insumos` solo si el insumo existe, está activo,
      su `SyncedAtMexico >= r.SyncedAtMexico` (o `r.SyncedAtMexico IS NULL`),
      tiene costo positivo (Costo -> UltimoCosto -> CostoPromedio -> CostoEstandar)
      y las unidades son iguales o tienen conversión métrica exacta (KG<->GR, LT<->ML).
    - En cualquier otro caso (ej. MPRO con receta más reciente o unidad incompatible),
      conserva `ISNULL(r.CostoTotal, 0)` (fail-closed).
    """
    r = receta_alias
    i = insumo_alias
    u_rec = _sql_unidad_canonica(f"{r}.UnidadMedida")
    u_ins = _sql_unidad_canonica(f"{i}.UnidadMedida")
    costo_ins = (
        f"COALESCE("
        f"NULLIF({i}.Costo, 0), "
        f"NULLIF({i}.UltimoCosto, 0), "
        f"NULLIF({i}.CostoPromedio, 0), "
        f"NULLIF({i}.CostoEstandar, 0)"
        f")"
    )
    factor = f"""(
        CASE
            WHEN {u_ins} <> '' AND {u_ins} = {u_rec} THEN CAST(1.0 AS DECIMAL(18, 6))
            WHEN {u_ins} = 'KG' AND {u_rec} = 'GR' THEN CAST(0.001 AS DECIMAL(18, 6))
            WHEN {u_ins} = 'GR' AND {u_rec} = 'KG' THEN CAST(1000.0 AS DECIMAL(18, 6))
            WHEN {u_ins} = 'LT' AND {u_rec} = 'ML' THEN CAST(0.001 AS DECIMAL(18, 6))
            WHEN {u_ins} = 'ML' AND {u_rec} = 'LT' THEN CAST(1000.0 AS DECIMAL(18, 6))
            ELSE NULL
        END
    )"""

    return f"""(
        CASE
            WHEN {i}.InsumoID IS NOT NULL
             AND ({r}.SyncedAtMexico IS NULL OR {i}.SyncedAtMexico >= {r}.SyncedAtMexico)
             AND {costo_ins} IS NOT NULL
             AND {factor} IS NOT NULL
            THEN CAST(ISNULL({r}.Cantidad, 0) AS DECIMAL(28, 10))
                 * CAST({costo_ins} AS DECIMAL(28, 10))
                 * CAST({factor} AS DECIMAL(28, 10))
            ELSE ISNULL({r}.CostoTotal, 0)
        END
    )"""


# =============================================================================
# P0 STALE SYNC: FRESCURA CONFIGURABLE POR PROCESO Y REGLAS DE PRESENTACIÓN
# =============================================================================

import os
import re
from zoneinfo import ZoneInfo

MEXICO_TZ = ZoneInfo("America/Mexico_City")

DEFAULT_FRESHNESS_THRESHOLDS_HOURS: Dict[str, int] = {
    "PRODUCTOS": 24,
    "INSUMOS_COSTOS": 24,
    "RECETAS": 48,
    "ELABORADOS": 48,
    "PRESENTACIONES": 168,
}

# Regla operativa auditada: presentación real de brotes microgreens (40 GR = 0.040 KG)
BROTES_MICROGREENS_PRESENTACION_GR = Decimal("40")
BROTES_MICROGREENS_FACTOR_KG = Decimal("0.040")


def get_freshness_thresholds_hours() -> Dict[str, int]:
    """Obtiene umbrales de frescura configurables por proceso desde variables de entorno."""
    result: Dict[str, int] = {}
    for proceso, default_h in DEFAULT_FRESHNESS_THRESHOLDS_HOURS.items():
        env_key = f"COSTOS_STALE_HOURS_{proceso}"
        raw = os.environ.get(env_key)
        try:
            parsed = int(str(raw).strip()) if raw is not None and str(raw).strip() else default_h
            result[proceso] = max(1, parsed)
        except (ValueError, TypeError):
            result[proceso] = default_h
    return result


def parse_mexico_datetime(value: Any) -> Optional[datetime]:
    """
    Parsea datetime o string ISO SQL/Python a datetime naive en hora de México.
    Evita el fallo silencioso donde strings ISO no se comparaban contra datetime.now().
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            return value.astimezone(MEXICO_TZ).replace(tzinfo=None)
        return value
    raw = str(value).strip()
    if not raw:
        return None
    cleaned = raw.replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(cleaned)
        if dt.tzinfo is not None:
            return dt.astimezone(MEXICO_TZ).replace(tzinfo=None)
        return dt
    except ValueError:
        pass
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw[:26], fmt)
        except ValueError:
            continue
    return None


def evaluate_process_freshness(
    *,
    proceso: str,
    ultima_sincronizacion: Any,
    total_registros: int,
    fecha_origen_dato: Any = None,
    sync_run_id: Optional[str] = None,
    threshold_hours: Optional[int] = None,
    now_mexico: Optional[datetime] = None,
) -> Dict[str, Any]:
    """
    Evalúa la frescura independiente de un tipo de dato.
    Nunca presenta datos vencidos o vacíos como sincronizados al día.
    Nunca inventa fecha_origen_dato cuando falta evidencia.
    """
    thresholds = get_freshness_thresholds_hours()
    key = str(proceso or "").strip().upper()
    umbral_h = int(threshold_hours if threshold_hours is not None else thresholds.get(key, 24))
    now_dt = parse_mexico_datetime(now_mexico) if now_mexico is not None else datetime.now(MEXICO_TZ).replace(tzinfo=None)
    sync_dt = parse_mexico_datetime(ultima_sincronizacion)
    origen_dt = parse_mexico_datetime(fecha_origen_dato)

    if int(total_registros or 0) <= 0 or sync_dt is None:
        return {
            "proceso": key,
            "estado": "SIN_DATOS_EDARSAHUB",
            "desactualizado": True,
            "ultima_sincronizacion": sync_dt,
            "fecha_origen_dato": origen_dt,
            "sync_run_id": sync_run_id,
            "total_registros": int(total_registros or 0),
            "umbral_horas": umbral_h,
            "antiguedad_horas": None,
            "antiguedad_dias": None,
            "advertencia": f"{key}: sin sincronización registrada en EDARSAHUB.",
        }

    age_seconds = max(0.0, (now_dt - sync_dt).total_seconds())
    age_hours = round(age_seconds / 3600.0, 2)
    age_days = round(age_hours / 24.0, 2)
    stale = age_hours > float(umbral_h)
    estado = "STALE_EDARSAHUB_SQL" if stale else "EDARSAHUB_SQL"
    advertencia = (
        f"{key}: sincronización vencida ({age_hours:.1f}h > umbral {umbral_h}h)."
        if stale
        else None
    )
    return {
        "proceso": key,
        "estado": estado,
        "desactualizado": stale,
        "ultima_sincronizacion": sync_dt,
        "fecha_origen_dato": origen_dt,
        "sync_run_id": sync_run_id,
        "total_registros": int(total_registros or 0),
        "umbral_horas": umbral_h,
        "antiguedad_horas": age_hours,
        "antiguedad_dias": age_days,
        "advertencia": advertencia,
    }


def validar_presentacion_y_anomalias_componente(
    *,
    codigo_fuente: Optional[str],
    nombre: Optional[str],
    cantidad: Optional[Decimal],
    unidad_receta: Optional[str],
    unidad_insumo: Optional[str],
    presentacion_gramos: Optional[Decimal] = None,
    namespace_origen: str = "INSUMO",
) -> Dict[str, Any]:
    """
    Reglas de negocio auditadas (no destructivas, fail-closed):
    - Brotes microgreens (A400018): valida presentación real de 40 GR (0.040 KG)
      sin asumir 1 KG por pieza.
    - A100276: NO modifica cantidad (0.035 GR) ni costo; emite alerta para revisión
      operativa por discrepancia entre cantidad 0.035 GR y etiqueta '(35)' en nombre.
    - A700023 / A700021: protege separación de namespace INSUMO vs PRESENTACION
      sin reasignar códigos arbitrariamente.
    """
    cod = str(codigo_fuente or "").strip().upper()
    nom = str(nombre or "").strip().upper()
    u_rec = normalizar_unidad(unidad_receta)
    u_ins = normalizar_unidad(unidad_insumo)
    alertas = []
    presentacion_resuelta_gr: Optional[Decimal] = presentacion_gramos
    factor_presentacion_kg: Optional[Decimal] = None

    # Regla Brotes Microgreens (A400018 y presentaciones 40 GR)
    if cod == "A400018" or "BROTES" in nom or "MICROGREEN" in nom:
        if presentacion_resuelta_gr is None:
            m_gr = re.search(r"(\d+(?:\.\d+)?)\s*GR\b", nom)
            if m_gr:
                presentacion_resuelta_gr = to_decimal(m_gr.group(1))
            elif cod == "A400018":
                presentacion_resuelta_gr = BROTES_MICROGREENS_PRESENTACION_GR
        if presentacion_resuelta_gr is not None and presentacion_resuelta_gr > 0:
            factor_presentacion_kg = (presentacion_resuelta_gr / Decimal("1000")).quantize(
                Decimal("0.000001"), rounding=ROUND_HALF_UP
            )
            if u_rec == "PZ" and u_ins == "KG":
                alertas.append(
                    f"PRESENTACION_BROTES_{presentacion_resuelta_gr}GR_VALIDADA_FACTOR_{factor_presentacion_kg}KG"
                )

    # Regla A100276: NO modificar dato, solo alertar discrepancia 0.035 GR vs (35)
    if cod == "A100276" and cantidad is not None and u_rec == "GR":
        if cantidad < Decimal("1") and "(35)" in nom:
            alertas.append(
                "ALERTA_OPERATIVA_A100276_NO_MODIFICADO: cantidad 0.035 GR vs referencia '(35)' en descripcion; "
                "requiere validacion operativa antes de ajustar receta"
            )

    # Regla colision A700023 / A700021: conservar codigo y exigir namespace explicito
    if cod in {"A700023", "A700021"}:
        ns = str(namespace_origen or "INSUMO").strip().upper()
        if ns not in {"INSUMO", "PRESENTACION"}:
            alertas.append(f"NAMESPACE_NO_DEFINIDO_PARA_{cod}")

    return {
        "codigo_fuente": cod,
        "namespace_origen": str(namespace_origen or "INSUMO").strip().upper(),
        "presentacion_gramos": float(presentacion_resuelta_gr) if presentacion_resuelta_gr is not None else None,
        "factor_presentacion_kg": float(factor_presentacion_kg) if factor_presentacion_kg is not None else None,
        "alertas": alertas,
        "bloqueado_modificacion_automatica": cod == "A100276",
    }
