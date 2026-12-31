from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
Repository para el módulo Costos y Márgenes.
FASE 1C-3C - Acceso EXCLUSIVO a EDARSAHUB SQL (NO-LIVE)
"""

from typing import Optional, List, Dict, Any, Tuple
from datetime import datetime
from decimal import Decimal

from core.db import execute_sql_query, execute_sql_query_params
from core.server_registry import EDARSAHUB_CONFIG
from modules.costos_margenes.costeo_receta import (
    evaluate_process_freshness,
    get_freshness_thresholds_hours,
    parse_mexico_datetime,
    round_decimal,
    sql_costo_total_linea_vigente,
    validar_presentacion_y_anomalias_componente,
    valuar_linea_receta,
)


def _get_edarsahub_connection() -> Tuple[str, int, str, str, str]:
    """Retorna parámetros de conexión a EDARSAHUB."""
    return (
        EDARSAHUB_CONFIG['host'],
        EDARSAHUB_CONFIG['port'],
        EDARSAHUB_CONFIG['database'],
        EDARSAHUB_CONFIG['username'],
        EDARSAHUB_CONFIG['password']
    )


def _safe_decimal(value: Any, default: Optional[float] = None) -> Optional[float]:
    """Convierte Decimal a float de forma segura."""
    if value is None:
        return default
    try:
        return float(value)
    except (ValueError, TypeError):
        return default


# ==================== RESUMEN ====================

def get_resumen_costos_margenes(
    unidad_negocio_pk: Optional[str] = None,
    servidor_id: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Obtiene resumen general de costos y márgenes.
    Fuente: EDARSAHUB SQL (NO-LIVE)
    """
    conn = _get_edarsahub_connection()
    params: List[Any] = []
    unidad_where = ""
    if servidor_id:
        unidad_where = "AND CAST(p.ServerID AS NVARCHAR(36)) = %s"
        params.append(str(servidor_id))

    # Resumen canónico:
    # - mismo universo comercial que el listado
    # - solo productos activos
    # - receta = componentes activos reales
    # - costo = suma de componentes activos
    # - margen = PrecioSinImpuestos - costo
    # - PrecioSinImpuestos <= 0 => margen no calculable
    comercial_where = _mpro_comercial_where('p')
    menu_pos_where = _mpro_menu_pos_where('p')
    costo_linea_sql = sql_costo_total_linea_vigente('r', 'i')
    receta_server_where = ""
    receta_params: List[Any] = []
    if servidor_id:
        receta_server_where = "AND CAST(r.ServerID AS NVARCHAR(36)) = %s"
        receta_params.append(str(servidor_id))

    productos_query = f"""
    WITH receta_activa AS (
        SELECT
            r.ServerID,
            r.ProductoCodigoFuente,
            COUNT_BIG(*) AS componentes,
            SUM(
                {costo_linea_sql}
            ) AS costo_receta
        FROM Sync_Productos_Recetas r
        LEFT JOIN Sync_Productos_Insumos i
          ON i.ServerID = r.ServerID
         AND LTRIM(RTRIM(i.CodigoFuente)) = LTRIM(RTRIM(r.ComponenteCodigoFuente))
         AND ISNULL(i.Activo, 1) = 1
        WHERE ISNULL(r.Activo, 1) = 1
          {receta_server_where}
        GROUP BY
            r.ServerID,
            r.ProductoCodigoFuente
    ),
    base AS (
        SELECT
            p.ServerID,
            p.CodigoFuente,
            p.PrecioSinImpuestos,
            p.SyncedAtMexico,
            p.SyncRunID,
            ISNULL(
                ra.componentes,
                0
            ) AS componentes,
            ISNULL(
                ra.costo_receta,
                0
            ) AS costo_receta,
            CASE
                WHEN p.PrecioSinImpuestos > 0
                THEN
                    (
                        p.PrecioSinImpuestos
                        -
                        ISNULL(
                            ra.costo_receta,
                            0
                        )
                    )
                    /
                    NULLIF(
                        p.PrecioSinImpuestos,
                        0
                    )
                    * 100
                ELSE NULL
            END AS margen_porcentaje
        FROM Sync_Productos p
        LEFT JOIN receta_activa ra
          ON ra.ServerID = p.ServerID
         AND ra.ProductoCodigoFuente =
             p.CodigoFuente
        WHERE p.Activo = 1
          AND {comercial_where}
          AND {menu_pos_where}
          {unidad_where}
    )
    SELECT
        COUNT_BIG(*) AS total_productos,

        SUM(
            CASE
                WHEN componentes > 0
                THEN 1 ELSE 0
            END
        ) AS productos_con_receta,

        SUM(
            CASE
                WHEN componentes = 0
                THEN 1 ELSE 0
            END
        ) AS productos_sin_receta,

        AVG(
            CASE
                WHEN componentes > 0
                 AND costo_receta > 0
                THEN costo_receta
                ELSE NULL
            END
        ) AS costo_promedio,

        AVG(
            margen_porcentaje
        ) AS margen_promedio,

        SUM(
            CASE
                WHEN componentes = 0
                  OR costo_receta <= 0
                THEN 1 ELSE 0
            END
        ) AS sin_costo,

        SUM(
            CASE
                WHEN PrecioSinImpuestos IS NULL
                  OR PrecioSinImpuestos <= 0
                THEN 1 ELSE 0
            END
        ) AS sin_precio,

        MAX(
            SyncedAtMexico
        ) AS ultima_sync,

        MAX(
            SyncRunID
        ) AS sync_run_id

    FROM base
    """

    # Contrato canonico: r.CostoTotal permanece como base fail-closed cuando el insumo no es mas reciente o compatible.
    productos_result = execute_sql_query_params(
        *conn,
        productos_query,
        tuple(receta_params + params),
    )

    if servidor_id:
        insumos_query = """
        SELECT COUNT(DISTINCT i.InsumoID) as total
        FROM Sync_Productos_Insumos i
        WHERE i.ServerID = %s
          AND ISNULL(i.Activo, 1) = 1
          AND EXISTS (
              SELECT 1
              FROM Sync_Productos p
              WHERE p.ServerID = i.ServerID
                AND p.Activo = 1
          )
        """
        recetas_query = f"""
        SELECT COUNT(DISTINCT r.RecetaDetalleID) as total
        FROM Sync_Productos_Recetas r
        WHERE r.ServerID = %s
          AND ISNULL(r.Activo, 1) = 1
          AND EXISTS (
              SELECT 1
              FROM Sync_Productos p
              WHERE p.ServerID = r.ServerID
                AND p.CodigoFuente = r.ProductoCodigoFuente
                AND p.Activo = 1
                AND {_mpro_comercial_where('p')}
                AND {_mpro_menu_pos_where('p')}
          )
        """
        elaborados_query = """
        SELECT COUNT(DISTINCT e.ElaboradoDetalleID) as total
        FROM Sync_Productos_Elaborados e
        WHERE e.ServerID = %s
          AND ISNULL(e.Activo, 1) = 1
          AND EXISTS (
              SELECT 1
              FROM Sync_Productos p
              WHERE p.ServerID = e.ServerID
                AND p.Activo = 1
          )
        """
        sid = str(servidor_id)
        insumos_result = execute_sql_query_params(*conn, insumos_query, (sid,))
        recetas_result = execute_sql_query_params(*conn, recetas_query, (sid,))
        elaborados_result = execute_sql_query_params(*conn, elaborados_query, (sid,))
    else:
        insumos_query = """
        SELECT COUNT(DISTINCT i.InsumoID) as total
        FROM Sync_Productos_Insumos i
        WHERE ISNULL(i.Activo, 1) = 1
          AND EXISTS (
              SELECT 1
              FROM Sync_Productos p
              WHERE p.ServerID = i.ServerID
                AND p.Activo = 1
          )
        """
        recetas_query = f"""
        SELECT COUNT(DISTINCT r.RecetaDetalleID) as total
        FROM Sync_Productos_Recetas r
        WHERE ISNULL(r.Activo, 1) = 1
          AND EXISTS (
              SELECT 1
              FROM Sync_Productos p
              WHERE p.ServerID = r.ServerID
                AND p.CodigoFuente = r.ProductoCodigoFuente
                AND p.Activo = 1
                AND {_mpro_comercial_where('p')}
                AND {_mpro_menu_pos_where('p')}
          )
        """
        elaborados_query = """
        SELECT COUNT(DISTINCT e.ElaboradoDetalleID) as total
        FROM Sync_Productos_Elaborados e
        WHERE ISNULL(e.Activo, 1) = 1
          AND EXISTS (
              SELECT 1
              FROM Sync_Productos p
              WHERE p.ServerID = e.ServerID
                AND p.Activo = 1
          )
        """
        insumos_result = execute_sql_query(*conn, insumos_query)
        recetas_result = execute_sql_query(*conn, recetas_query)
        elaborados_result = execute_sql_query(*conn, elaborados_query)

    p = productos_result[0] if productos_result else {}

    return {
        'total_productos': p.get('total_productos', 0) or 0,
        'productos_con_receta': p.get('productos_con_receta', 0) or 0,
        'productos_sin_receta': p.get('productos_sin_receta', 0) or 0,
        'total_insumos': insumos_result[0].get('total', 0) if insumos_result else 0,
        'total_recetas': recetas_result[0].get('total', 0) if recetas_result else 0,
        'total_subrecetas': elaborados_result[0].get('total', 0) if elaborados_result else 0,
        'costo_promedio_general': _safe_decimal(p.get('costo_promedio')),
        'margen_promedio_porcentaje': _safe_decimal(p.get('margen_promedio')),
        'productos_margen_bajo': p.get('margen_bajo', 0) or 0,
        'productos_sin_costo': p.get('sin_costo', 0) or 0,
        'productos_sin_precio': p.get('sin_precio', 0) or 0,
        'ultima_sincronizacion': p.get('ultima_sync'),
        'sync_run_id': p.get('sync_run_id'),
    }



def _mpro_comercial_where(alias: str = "p") -> str:
    """
    Filtro comercial para MPRO dentro de Costos y Márgenes.

    MPRO mezcla catálogo comercial POS con insumos/elaborados de producción.
    Para esta pantalla comercial se conserva el menú vendible/no inventariable
    y se excluyen elaborados de producción.
    """
    prefix = f"{alias}." if alias else ""
    return f"""(
        UPPER(ISNULL({prefix}SystemType, '')) <> 'MPRO'
        OR (
            ISNULL({prefix}EsVendible, 0) = 1
            AND ISNULL({prefix}EsInventariable, 0) = 0
            AND ISNULL({prefix}FamiliaCodigoFuente, '') <> '0019'
            AND ISNULL({prefix}SubFamiliaNombre, '') <> 'PRODUCCION'
        )
    )"""


def _mpro_menu_pos_where(alias: str = "p") -> str:
    """Conserva productos MPRO que existen en el menú POS sincronizado."""
    prefix = f"{alias}." if alias else ""

    return f"""(
        UPPER(ISNULL({prefix}SystemType, '')) <> 'MPRO'
        OR EXISTS (
            SELECT 1
            FROM dbo.Comercial_MPRO_MenuPOS_Sync mpos
            WHERE mpos.ServerID = {prefix}ServerID
              AND mpos.Activo = 1
              AND mpos.ProductoCodigoFuentePadded = {prefix}CodigoFuente
        )
    )"""


# ==================== PRODUCTOS ====================

def get_productos_con_costos(
    empresa_id: Optional[int] = None,
    unidad_negocio_pk: Optional[str] = None,
    servidor_id: Optional[str] = None,
    servidores_ids: Optional[List[str]] = None,  # FASE P2: RBAC por Unidad
    sistema_origen: Optional[str] = None,
    familia: Optional[str] = None,
    familia_exacta: bool = False,
    subfamilia: Optional[str] = None,
    busqueda: Optional[str] = None,
    solo_con_receta: bool = False,
    margen_bajo: bool = False,
    incluir_inactivos: bool = False,  # BUG-COSTOS-001: Por defecto excluir inactivos
    page: int = 1,
    page_size: int = 50,
) -> Tuple[List[Dict], int]:
    """
    Obtiene lista de productos con costos y márgenes.
    Fuente: EDARSAHUB SQL (NO-LIVE)

    FASE P2: Nuevo parámetro servidores_ids para RBAC por Unidad de Negocio.
    Si se proporciona, filtra productos que pertenezcan a cualquiera de esos servidores.

    BUG-COSTOS-001: Por defecto solo muestra productos activos.
    Usar incluir_inactivos=True para ver también productos inactivos/dados de baja.

    BUG-COSTOS-001-R2: El filtro correcto es SOLO Activo = 1.
    NO usar PrecioVenta > 0 como criterio de activo.
    Productos con precio $0 pueden ser activos.
    """
    conn = _get_edarsahub_connection()

    # BUG-COSTOS-001-R2: Solo usar Activo = 1, NO PrecioVenta > 0
    if not incluir_inactivos:
        where_clauses = ["p.Activo = 1"]
    else:
        where_clauses = ["1=1"]
    query_params: List[Any] = []

    if servidor_id:
        where_clauses.append("CAST(p.ServerID AS NVARCHAR(36)) = %s")
        query_params.append(str(servidor_id))

    # FASE P2: RBAC - Filtrar por múltiples servidores permitidos
    if servidores_ids and len(servidores_ids) > 0:
        servers = [str(s) for s in servidores_ids if str(s).strip()]
        if servers:
            placeholders = ",".join(["%s"] * len(servers))
            where_clauses.append(
                f"CAST(p.ServerID AS NVARCHAR(36)) IN ({placeholders})"
            )
            query_params.extend(servers)
        else:
            where_clauses.append("1=0")

    receta_real_sql = """EXISTS (
        SELECT 1
        FROM Sync_Productos_Recetas r_chk
        WHERE r_chk.ProductoCodigoFuente = p.CodigoFuente
          AND r_chk.ServerID = p.ServerID
          AND ISNULL(r_chk.Activo, 1) = 1
    )"""

    receta_comercial_sql = f"""(
        (
            UPPER(ISNULL(p.SystemType, '')) = 'MPRO'
            AND (
                ISNULL(p.EsCompuesto, 0) = 1
                OR ISNULL(p.CantidadComponentesReceta, 0) > 0
                OR {receta_real_sql}
            )
        )
        OR (
            UPPER(ISNULL(p.SystemType, '')) <> 'MPRO'
            AND {receta_real_sql}
        )
    )"""

    where_clauses.append(_mpro_comercial_where("p"))
    where_clauses.append(_mpro_menu_pos_where("p"))

    if sistema_origen:
        where_clauses.append("p.SystemType = %s")
        query_params.append(str(sistema_origen))
    if familia:
        familia_value = familia.strip()
        if familia_value.upper() == 'SIN CLASIFICAR':
            where_clauses.append("(p.FamiliaNombre IS NULL OR LTRIM(RTRIM(p.FamiliaNombre)) = '')")
        elif familia_exacta:
            where_clauses.append("""(
                LTRIM(RTRIM(p.FamiliaNombre)) = %s
                OR p.FamiliaCodigoFuente = %s
            )""")
            query_params.extend([familia_value, familia_value])
        else:
            familia_like = f"%{familia_value}%"
            where_clauses.append("""(
                p.FamiliaNombre = %s
                OR p.FamiliaNombre LIKE %s
                OR p.FamiliaCodigoFuente = %s
            )""")
            query_params.extend([familia_value, familia_like, familia_value])
    if subfamilia:
        where_clauses.append("p.SubFamiliaNombre LIKE %s")
        query_params.append(f"%{subfamilia.strip()}%")
    if busqueda:
        busqueda_like = f"%{busqueda.strip()}%"
        where_clauses.append("(p.Nombre LIKE %s OR p.CodigoFuente LIKE %s)")
        query_params.extend([busqueda_like, busqueda_like])
    if solo_con_receta:
        where_clauses.append(receta_comercial_sql)

    # MARGEN BAJO: Filtrar productos con margen < umbral configurado
    # El costo real viene de Sync_Productos_Recetas (no de p.CostoReceta)
    # Requiere: receta, precio > 0, costo calculado > 0, margen < umbral

    where_sql = " AND ".join(where_clauses)

    # Query de conteo total
    count_query = f"""
    SELECT COUNT(*) as total
    FROM Sync_Productos p
    LEFT JOIN dbo.Comercial_ClasificacionesProducto cp ON cp.ClasificacionProductoID = p.ClasificacionProductoID AND cp.Activo = 1
    WHERE {where_sql}
    """
    count_result = execute_sql_query_params(*conn, count_query, tuple(query_params))
    total = count_result[0].get('total', 0) if count_result else 0

    # Query de datos con paginación y CTE único de recetas (elimina 3 subconsultas correlacionadas por fila)
    offset = (page - 1) * page_size
    costo_linea_sql = sql_costo_total_linea_vigente('r', 'i')
    cte_where_parts = ["ISNULL(r.Activo, 1) = 1"]
    cte_params: List[Any] = []
    if servidor_id:
        cte_where_parts.append("CAST(r.ServerID AS NVARCHAR(36)) = %s")
        cte_params.append(str(servidor_id))
    elif servidores_ids and len(servidores_ids) > 0:
        servers = [str(s) for s in servidores_ids if str(s).strip()]
        if servers:
            cte_placeholders = ",".join(["%s"] * len(servers))
            cte_where_parts.append(f"CAST(r.ServerID AS NVARCHAR(36)) IN ({cte_placeholders})")
            cte_params.extend(servers)
    cte_where_sql = " AND ".join(cte_where_parts)

    # FASE 1C-3G-B: Incluir TasaImpuesto para validación de pricing
    data_query = f"""
    WITH receta_activa AS (
        SELECT
            r.ServerID,
            r.ProductoCodigoFuente,
            COUNT_BIG(*) AS componentes,
            SUM({costo_linea_sql}) AS costo_receta
        FROM Sync_Productos_Recetas r
        LEFT JOIN Sync_Productos_Insumos i
          ON i.ServerID = r.ServerID
         AND LTRIM(RTRIM(i.CodigoFuente)) = LTRIM(RTRIM(r.ComponenteCodigoFuente))
         AND ISNULL(i.Activo, 1) = 1
        WHERE {cte_where_sql}
        GROUP BY r.ServerID, r.ProductoCodigoFuente
    )
    SELECT
        CAST(p.ProductoID AS NVARCHAR(36)) as producto_id,
        pmo.ProductoID as producto_id_canonico,
        p.CodigoFuente as id_producto_origen,
        p.Nombre as nombre,
        p.NombreCorto as nombre_corto,
        p.SystemType as sistema_origen,
        CAST(p.ServerID AS NVARCHAR(36)) as server_id,
        p.EmpresaID as empresa_id,
        p.UnidadNegocioID as unidad_negocio_pk,
        COALESCE(NULLIF(LTRIM(RTRIM(p.FamiliaNombre)), ''), 'Sin clasificar') as familia,
        p.SubFamiliaNombre as subfamilia,
        p.FamiliaCodigoFuente as familia_codigo,
        p.SubFamiliaCodigoFuente as subfamilia_codigo,
        cp.Codigo as grupo_codigo,
        p.PrecioVenta as precio_venta,
        p.PrecioSinImpuestos as precio_sin_impuestos,
        p.TasaImpuesto as tasa_impuesto,
        COALESCE(
            ra.costo_receta,
            p.CostoReceta,
            0
        ) as costo_receta,
        p.CostoPromedio as costo_promedio,
        p.MargenBrutoPesos as margen_pesos,
        p.MargenBrutoPorcentaje as margen_porcentaje,
        p.MargenObjetivo as margen_objetivo,
        CAST(CASE WHEN (
            (
                UPPER(ISNULL(p.SystemType, '')) = 'MPRO'
                AND (
                    ISNULL(p.EsCompuesto, 0) = 1
                    OR ISNULL(p.CantidadComponentesReceta, 0) > 0
                    OR ISNULL(ra.componentes, 0) > 0
                )
            )
            OR (
                UPPER(ISNULL(p.SystemType, '')) <> 'MPRO'
                AND ISNULL(ra.componentes, 0) > 0
            )
        ) THEN 1 ELSE 0 END AS BIT) as tiene_receta,
        CAST(p.TieneSubRecetas AS BIT) as tiene_subrecetas,
        COALESCE(
            NULLIF(ra.componentes, 0),
            NULLIF(p.CantidadComponentesReceta, 0),
            0
        ) as numero_insumos,
        p.SyncedAtMexico as ultima_sincronizacion,
        p.Activo as activo
    FROM Sync_Productos p
    LEFT JOIN receta_activa ra
      ON ra.ServerID = p.ServerID
     AND ra.ProductoCodigoFuente = p.CodigoFuente
    OUTER APPLY (
        SELECT TOP 1 pmo_inner.ProductoID
        FROM dbo.Producto_MapeoOrigen pmo_inner
        WHERE pmo_inner.ServerID = p.ServerID
          AND pmo_inner.CodigoFuente = p.CodigoFuente
          AND pmo_inner.Activo = 1
        ORDER BY pmo_inner.MapeoOrigenID
    ) pmo
    LEFT JOIN dbo.Comercial_ClasificacionesProducto cp ON cp.ClasificacionProductoID = p.ClasificacionProductoID AND cp.Activo = 1
    WHERE {where_sql}
    ORDER BY p.Nombre, p.CodigoFuente
    OFFSET {offset} ROWS FETCH NEXT {page_size} ROWS ONLY
    """

    data_result = execute_sql_query_params(*conn, data_query, tuple(cte_params + query_params)) or []

    # Procesar resultados y calcular márgenes dinámicamente
    productos = []
    for row in data_result:
        precio_venta = _safe_decimal(row.get('precio_venta'), 0) or 0
        precio_base = _safe_decimal(
            row.get('precio_sin_impuestos'),
            0,
        ) or 0
        costo_receta = _safe_decimal(row.get('costo_receta'), 0) or 0

        # Contrato canónico Costos/Márgenes:
        # margen sobre precio sin impuestos.
        # Un precio base <= 0 no produce un porcentaje
        # económicamente interpretable.
        if precio_base > 0:
            margen_pesos = round(
                precio_base - costo_receta,
                2,
            )
            margen_porcentaje = round(
                (margen_pesos / precio_base) * 100,
                2,
            )
        else:
            margen_pesos = None
            margen_porcentaje = None

        # FASE 1C-3G-B: Obtener tasa de impuesto
        tasa_impuesto_raw = _safe_decimal(row.get('tasa_impuesto'))

        # Determinar estado de impuesto:
        # -1 = IMPUESTO_NO_CONFIGURADO (no permite cálculo de precio)
        # 0 = Tasa cero válida (alimentos)
        # >0 = IVA/IEPS normal
        estado_impuesto = 'OK'
        if tasa_impuesto_raw == -1:
            estado_impuesto = 'IMPUESTO_NO_CONFIGURADO'
            tasa_impuesto = None  # No mostrar -1 en UI
        else:
            tasa_impuesto = tasa_impuesto_raw

        productos.append({
            'producto_id': row.get('producto_id', ''),
            'producto_id_canonico': row.get('producto_id_canonico'),
            'id_producto_origen': row.get('id_producto_origen', ''),
            'nombre': row.get('nombre', ''),
            'nombre_corto': row.get('nombre_corto'),
            'sistema_origen': row.get('sistema_origen', ''),
            'system_type': row.get('sistema_origen', ''),  # Alias para compatibilidad
            'server_id': row.get('server_id', ''),
            'empresa_id': row.get('empresa_id'),
            'unidad_negocio_pk': row.get('unidad_negocio_pk'),
            'familia': row.get('familia'),
            'subfamilia': row.get('subfamilia'),
            'familia_codigo': row.get('familia_codigo'),
            'subfamilia_codigo': row.get('subfamilia_codigo'),
            'grupo_codigo': row.get('grupo_codigo'),
            'precio_venta': precio_venta if precio_venta > 0 else _safe_decimal(row.get('precio_venta')),
            'precio_sin_impuestos': _safe_decimal(row.get('precio_sin_impuestos')),
            'tasa_impuesto': tasa_impuesto,
            'estado_impuesto': estado_impuesto,
            'costo_receta': costo_receta if costo_receta > 0 else _safe_decimal(row.get('costo_receta')),
            'costo_promedio': _safe_decimal(row.get('costo_promedio')),
            'margen_pesos': margen_pesos,
            'margen_porcentaje': margen_porcentaje,
            'margen_objetivo': _safe_decimal(row.get('margen_objetivo')),
            'tiene_receta': bool(row.get('tiene_receta')),
            'tiene_subrecetas': bool(row.get('tiene_subrecetas')),
            'numero_insumos': row.get('numero_insumos', 0) or 0,
            'ultima_sincronizacion': row.get('ultima_sincronizacion'),
            # BUG-COSTOS-001-R2: Campo activo para badges en UI
            'activo': bool(row.get('activo', 1)),
        })

    return productos, total


# ==================== RECETA EXPANDIDA ====================

def get_producto_by_id(producto_id: str, server_id: Optional[str] = None) -> Optional[Dict]:
    """Obtiene un producto por ID o código fuente dentro del alcance resuelto."""
    conn = _get_edarsahub_connection()

    where_clauses = [
        """(
            (
                TRY_CONVERT(UNIQUEIDENTIFIER, %s) IS NOT NULL
                AND ProductoID = TRY_CONVERT(UNIQUEIDENTIFIER, %s)
            )
            OR CodigoFuente = %s
        )"""
    ]
    params = [str(producto_id), str(producto_id), str(producto_id)]

    if server_id:
        where_clauses.append("CAST(ServerID AS NVARCHAR(36)) = %s")
        params.append(str(server_id))

    query = f"""
    SELECT
        CAST(ProductoID AS NVARCHAR(36)) as ProductoID,
        CodigoFuente,
        Nombre,
        SystemType,
        CAST(ServerID AS NVARCHAR(36)) as ServerID,
        CostoReceta,
        SyncRunID,
        SyncedAtMexico
    FROM Sync_Productos
    WHERE {' AND '.join(where_clauses)}
    """
    result = execute_sql_query_params(*conn, query, tuple(params))
    return result[0] if result else None


def get_receta_producto(producto_id: str, server_id: Optional[str] = None) -> Tuple[Dict, List[Dict]]:
    """
    Obtiene la receta completa de un producto.
    Fuente: EDARSAHUB SQL (NO-LIVE)
    """
    conn = _get_edarsahub_connection()

    producto = get_producto_by_id(producto_id, server_id)
    if not producto:
        return None, []

    srv_id = producto.get('ServerID') or producto.get('server_id') or server_id
    codigo_fuente = producto.get('CodigoFuente')
    if not srv_id or not codigo_fuente:
        return producto, []

    receta_query = """
    SELECT
        CAST(r.RecetaDetalleID AS NVARCHAR(36)) as componente_id,
        r.ComponenteCodigoFuente as codigo_fuente,
        r.ComponenteNombre as nombre,
        COALESCE(r.TipoComponente, 'INSUMO_DIRECTO') as tipo_componente,
        r.Cantidad as cantidad,
        COALESCE(r.UnidadMedida, 'PZA') as unidad_medida,
        r.CostoUnitario as costo_unitario,
        r.CostoTotal as costo_total,
        r.PorcentajeCostoTotal as porcentaje_costo_total,
        COALESCE(r.NivelExplosion, 1) as nivel_jerarquico,
        CAST(r.EsElaborado AS BIT) as es_elaborado,
        r.RendimientoElaborado as rendimiento_elaborado,
        r.SyncedAtMexico as receta_synced_at,
        CAST(i.InsumoID AS NVARCHAR(36)) as insumo_id,
        i.UnidadMedida as insumo_unidad_medida,
        i.Costo as insumo_costo,
        i.CostoPromedio as insumo_costo_promedio,
        i.UltimoCosto as insumo_ultimo_costo,
        i.CostoEstandar as insumo_costo_estandar,
        i.SyncedAtMexico as insumo_synced_at
    FROM Sync_Productos_Recetas r
    LEFT JOIN Sync_Productos_Insumos i
      ON i.ServerID = r.ServerID
     AND LTRIM(RTRIM(i.CodigoFuente)) = LTRIM(RTRIM(r.ComponenteCodigoFuente))
     AND ISNULL(i.Activo, 1) = 1
    WHERE r.ProductoCodigoFuente = %s
    AND CAST(r.ServerID AS NVARCHAR(36)) = %s
    AND ISNULL(r.Activo, 1) = 1
    ORDER BY r.OrdenVisual, r.ComponenteNombre
    """

    receta_result = execute_sql_query_params(
        *conn, receta_query, (str(codigo_fuente), str(srv_id))
    ) or []

    valuaciones = []
    costo_total_decimal = Decimal('0')
    for row in receta_result:
        val = valuar_linea_receta(row, metodo_costo='VIGENTE', fuente_snapshot='SYNC_PRODUCTOS_RECETAS')
        anom = validar_presentacion_y_anomalias_componente(
            codigo_fuente=row.get('codigo_fuente'),
            nombre=row.get('nombre'),
            cantidad=val['cantidad_decimal'],
            unidad_receta=val['unidad_medida'],
            unidad_insumo=val['unidad_insumo'],
            namespace_origen='INSUMO',
        )
        costo_total_decimal += val['costo_total_decimal']
        valuaciones.append((row, val, anom))

    componentes = []
    for row, val, anom in valuaciones:
        ct_dec = val['costo_total_decimal']
        porcentaje = (
            round_decimal((ct_dec / costo_total_decimal) * Decimal('100'), 2)
            if costo_total_decimal > 0
            else 0.0
        )
        componentes.append({
            'componente_id': row.get('componente_id', ''),
            'codigo_fuente': row.get('codigo_fuente', ''),
            'nombre': row.get('nombre', ''),
            'tipo_componente': row.get('tipo_componente', 'INSUMO_DIRECTO'),
            'cantidad': val['cantidad'],
            'unidad_medida': val['unidad_medida'],
            'costo_unitario': val['costo_unitario'],
            'costo_total': val['costo_total'],
            'costo_unitario_snapshot': val['costo_unitario_snapshot'],
            'costo_total_snapshot': val['costo_total_snapshot'],
            'porcentaje_costo_total': porcentaje,
            'nivel_jerarquico': row.get('nivel_jerarquico', 1),
            'es_elaborado': bool(row.get('es_elaborado')),
            'rendimiento_elaborado': _safe_decimal(row.get('rendimiento_elaborado')),
            'metodo_costo': val['metodo_costo'],
            'fuente_costo': val['fuente_costo'],
            'fecha_actualizacion_costo': val['fecha_actualizacion_costo'],
            'fecha_actualizacion_receta': val['fecha_actualizacion_receta'],
            'unidad_insumo': val['unidad_insumo'],
            'factor_conversion': val['factor_conversion'],
            'diferencia_homologacion': val['diferencia_homologacion'],
            'motivo_homologacion': val['motivo_homologacion'],
            'alertas_componente': anom['alertas'],
        })

    return producto, componentes


# ==================== RECETA DE ELABORADO (SUB-RECETA) ====================

def get_receta_elaborado(codigo_elaborado: str, server_id: Optional[str] = None) -> Tuple[Optional[Dict], List[Dict]]:
    """
    Obtiene la receta de un insumo elaborado desde Sync_Productos_Elaborados.

    Los elaborados NO existen en Sync_Productos, sus recetas están en
    Sync_Productos_Elaborados donde InsumoElaboradoCodigoFuente es el código del elaborado.

    Args:
        codigo_elaborado: Código fuente del insumo elaborado
        server_id: ServerID para filtrar

    Returns:
        Tuple[producto_info, componentes]
    """
    conn = _get_edarsahub_connection()

    server_filter = ""
    insumo_params = [str(codigo_elaborado)]
    if server_id:
        server_filter = "AND CAST(ServerID AS NVARCHAR(36)) = %s"
        insumo_params.append(str(server_id))

    insumo_query = f"""
    SELECT TOP 1
        CAST(InsumoID AS NVARCHAR(36)) as insumo_id,
        CodigoFuente,
        Nombre,
        SystemType,
        CAST(ServerID AS NVARCHAR(36)) as ServerID,
        Costo,
        EsElaborado,
        RendimientoElaborado,
        SyncRunID,
        SyncedAtMexico
    FROM Sync_Productos_Insumos
    WHERE LTRIM(RTRIM(CodigoFuente)) = LTRIM(RTRIM(%s))
    {server_filter}
    """
    insumo_result = execute_sql_query_params(*conn, insumo_query, tuple(insumo_params))

    if not insumo_result:
        producto_query = f"""
        SELECT TOP 1
            CAST(ProductoID AS NVARCHAR(36)) as ProductoID,
            CodigoFuente,
            Nombre,
            SystemType,
            CAST(ServerID AS NVARCHAR(36)) as ServerID,
            CostoReceta as Costo,
            1 as EsElaborado,
            SyncRunID,
            SyncedAtMexico
        FROM Sync_Productos
        WHERE LTRIM(RTRIM(CodigoFuente)) = LTRIM(RTRIM(%s))
        {server_filter}
        """
        insumo_result = execute_sql_query_params(*conn, producto_query, tuple(insumo_params))

        if insumo_result:
            # Si lo encontramos como producto, usar get_receta_producto
            return get_receta_producto(codigo_elaborado, server_id)

    if not insumo_result:
        return None, []

    insumo_info = insumo_result[0]
    srv_id = insumo_info.get('ServerID') or insumo_info.get('server_id') or server_id
    if not srv_id:
        return None, []

    elaborado_query = """
    SELECT
        CAST(e.ElaboradoDetalleID AS NVARCHAR(36)) as componente_id,
        LTRIM(RTRIM(e.ComponenteCodigoFuente)) as codigo_fuente,
        e.ComponenteNombre as nombre,
        'INSUMO' as tipo_componente,
        e.Cantidad as cantidad,
        COALESCE(e.UnidadMedida, 'PZA') as unidad_medida,
        e.CostoUnitario as costo_unitario,
        e.CostoTotal as costo_total,
        1 as nivel_jerarquico,
        COALESCE(i.EsElaborado, 0) as es_elaborado,
        i.RendimientoElaborado as rendimiento_elaborado
    FROM Sync_Productos_Elaborados e
    LEFT JOIN Sync_Productos_Insumos i
        ON LTRIM(RTRIM(i.CodigoFuente)) = LTRIM(RTRIM(e.ComponenteCodigoFuente))
        AND i.ServerID = e.ServerID
    WHERE LTRIM(RTRIM(e.InsumoElaboradoCodigoFuente)) = LTRIM(RTRIM(%s))
    AND CAST(e.ServerID AS NVARCHAR(36)) = %s
    ORDER BY e.ComponenteNombre
    """

    elaborado_result = execute_sql_query_params(
        *conn, elaborado_query, (str(codigo_elaborado), str(srv_id))
    ) or []

    # Calcular costo total y porcentajes
    costo_total = sum(_safe_decimal(row.get('costo_total'), 0) for row in elaborado_result)

    componentes = []
    for row in elaborado_result:
        costo_comp = _safe_decimal(row.get('costo_total'), 0)
        porcentaje = round((costo_comp / costo_total * 100), 2) if costo_total > 0 else 0

        componentes.append({
            'componente_id': row.get('componente_id', ''),
            'codigo_fuente': row.get('codigo_fuente', ''),
            'nombre': row.get('nombre', ''),
            'tipo_componente': row.get('tipo_componente', 'INSUMO'),
            'cantidad': _safe_decimal(row.get('cantidad'), 0),
            'unidad_medida': row.get('unidad_medida', 'PZA'),
            'costo_unitario': _safe_decimal(row.get('costo_unitario')),
            'costo_total': costo_comp,
            'porcentaje_costo_total': porcentaje,
            'nivel_jerarquico': 1,
            'es_elaborado': bool(row.get('es_elaborado')),
            'rendimiento_elaborado': _safe_decimal(row.get('rendimiento_elaborado')),
        })

    # Construir info del "producto" (elaborado)
    elaborado_info = {
        'producto_id': insumo_info.get('insumo_id', ''),
        'CodigoFuente': insumo_info.get('CodigoFuente', ''),
        'Nombre': insumo_info.get('Nombre', ''),
        'SystemType': insumo_info.get('SystemType', ''),
        'server_id': srv_id,
        'CostoReceta': costo_total,
        'SyncRunID': insumo_info.get('SyncRunID'),
        'SyncedAtMexico': insumo_info.get('SyncedAtMexico'),
    }

    return elaborado_info, componentes



# ==================== INSUMOS CONSOLIDADOS ====================

def get_insumos_producto(producto_id: str, server_id: Optional[str] = None) -> Tuple[Dict, List[Dict]]:
    """
    Obtiene lista consolidada de insumos de un producto.
    Fuente: EDARSAHUB SQL (NO-LIVE)
    """
    producto, componentes = get_receta_producto(producto_id, server_id)

    if not producto:
        return None, []

    # Consolidar insumos por código fuente
    insumos_consolidados = {}

    for comp in componentes:
        codigo = comp['codigo_fuente']
        if codigo not in insumos_consolidados:
            insumos_consolidados[codigo] = {
                'insumo_id': comp['componente_id'],
                'codigo_fuente': codigo,
                'nombre': comp['nombre'],
                'cantidad_total': 0,
                'unidad_medida': comp['unidad_medida'],
                'costo_unitario': comp['costo_unitario'],
                'costo_total': 0,
                'porcentaje_costo_total': 0,
                'origen': comp['tipo_componente'],
                'nivel_origen': comp['nivel_jerarquico'],
                'es_elaborado': comp['es_elaborado'],
            }

        insumos_consolidados[codigo]['cantidad_total'] += comp['cantidad'] or 0
        insumos_consolidados[codigo]['costo_total'] += comp['costo_total'] or 0

    # Calcular porcentajes
    costo_total_general = sum(i['costo_total'] for i in insumos_consolidados.values())
    for ins in insumos_consolidados.values():
        if costo_total_general > 0:
            ins['porcentaje_costo_total'] = round((ins['costo_total'] / costo_total_general) * 100, 2)

    return producto, list(insumos_consolidados.values())


# ==================== SYNC STATUS ====================

def get_sync_status(servidor_id: Optional[str] = None) -> Dict[str, Any]:
    """
    Obtiene estado de sincronización con frescura independiente por tipo de dato
    (productos, insumos/costos, recetas, elaborados, presentaciones) y alcance por
    servidor/unidad. Fail-closed: nunca muestra datos vencidos como sincronizados.
    Fuente: EDARSAHUB SQL (NO-LIVE)
    """
    conn = _get_edarsahub_connection()
    srv_filter = str(servidor_id).strip() if servidor_id else None

    def _run_scoped(query_all: str, query_srv: str):
        if srv_filter:
            return execute_sql_query_params(*conn, query_srv, (srv_filter,)) or []
        return execute_sql_query(*conn, query_all) or []

    # Frescura independiente por tabla/entidad
    entidades_spec = [
        ("PRODUCTOS", "Sync_Productos", True),
        ("INSUMOS_COSTOS", "Sync_Productos_Insumos", True),
        ("RECETAS", "Sync_Productos_Recetas", True),
        ("ELABORADOS", "Sync_Productos_Elaborados", True),
    ]
    thresholds = get_freshness_thresholds_hours()
    procesos_frescura: List[Dict[str, Any]] = []
    conteos_tabla: List[Dict[str, Any]] = []
    total_registros = 0
    warnings: List[str] = []
    errores: List[str] = []

    sync_info: Dict[str, Any] = {}
    for proceso_key, tabla, _critica in entidades_spec:
        q_all = f"""
        SELECT
            COUNT(*) AS cnt,
            MAX(SyncedAtMexico) AS ultima_sync,
            (SELECT TOP 1 SyncRunID FROM {tabla} ORDER BY SyncedAtMexico DESC) AS sync_run_id
        FROM {tabla}
        """
        q_srv = f"""
        SELECT
            COUNT(*) AS cnt,
            MAX(SyncedAtMexico) AS ultima_sync,
            (SELECT TOP 1 SyncRunID FROM {tabla} WHERE CAST(ServerID AS NVARCHAR(36)) = %s ORDER BY SyncedAtMexico DESC) AS sync_run_id
        FROM {tabla}
        WHERE CAST(ServerID AS NVARCHAR(36)) = %s
        """
        if srv_filter:
            rows = execute_sql_query_params(*conn, q_srv, (srv_filter, srv_filter)) or []
        else:
            rows = execute_sql_query(*conn, q_all) or []
        row = rows[0] if rows else {}
        cnt = int(row.get("cnt", 0) or 0)
        total_registros += cnt
        conteos_tabla.append({"tabla": tabla, "registros": cnt})

        ev = evaluate_process_freshness(
            proceso=proceso_key,
            ultima_sincronizacion=row.get("ultima_sync"),
            total_registros=cnt,
            fecha_origen_dato=None,  # Nunca inventar fecha de origen si POS no la expone
            sync_run_id=row.get("sync_run_id"),
            threshold_hours=thresholds.get(proceso_key),
        )
        procesos_frescura.append(ev)
        if ev.get("advertencia"):
            warnings.append(ev["advertencia"])
        if proceso_key == "PRODUCTOS":
            sync_info = {
                "SyncRunID": row.get("sync_run_id"),
                "SyncedAtMexico": ev.get("ultima_sincronizacion"),
            }

    # Familias y SubFamilias para conteo completo retrocompatible
    for extra_tabla in ("Sync_Productos_Familias", "Sync_Productos_SubFamilias"):
        rows = _run_scoped(
            f"SELECT COUNT(*) as cnt FROM {extra_tabla}",
            f"SELECT COUNT(*) as cnt FROM {extra_tabla} WHERE CAST(ServerID AS NVARCHAR(36)) = %s",
        )
        cnt = int((rows[0].get("cnt", 0) if rows else 0) or 0)
        total_registros += cnt
        conteos_tabla.append({"tabla": extra_tabla, "registros": cnt})

    # Presentaciones (tabla corporativa dbo.Producto_Presentaciones)
    try:
        pres_rows = execute_sql_query(
            *conn,
            "SELECT COUNT(*) AS cnt, MAX(FechaAlta) AS ultima_sync FROM dbo.Producto_Presentaciones",
        ) or []
        pres_row = pres_rows[0] if pres_rows else {}
        pres_ev = evaluate_process_freshness(
            proceso="PRESENTACIONES",
            ultima_sincronizacion=pres_row.get("ultima_sync"),
            total_registros=int(pres_row.get("cnt", 0) or 0),
            fecha_origen_dato=None,
            sync_run_id=None,
            threshold_hours=thresholds.get("PRESENTACIONES"),
        )
        procesos_frescura.append(pres_ev)
        if pres_ev.get("advertencia"):
            warnings.append(pres_ev["advertencia"])
    except Exception as exc:
        warnings.append(f"PRESENTACIONES: no verificable ({str(exc)[:80]})")

    # Errores recientes en Sync_Control_Ejecuciones
    try:
        err_rows = _run_scoped(
            """
            SELECT TOP 5 SyncType, Status, ErrorMessage, FinishedAtMexico
            FROM Sync_Control_Ejecuciones
            WHERE Status IN ('FAILED', 'ERROR', 'PARTIAL')
            ORDER BY FinishedAtMexico DESC
            """,
            """
            SELECT TOP 5 SyncType, Status, ErrorMessage, FinishedAtMexico
            FROM Sync_Control_Ejecuciones
            WHERE Status IN ('FAILED', 'ERROR', 'PARTIAL')
              AND (ServerID IS NULL OR CAST(ServerID AS NVARCHAR(36)) = %s)
            ORDER BY FinishedAtMexico DESC
            """,
        )
        for er in err_rows:
            msg = er.get("ErrorMessage") or f"{er.get('SyncType')} -> {er.get('Status')}"
            errores.append(f"[{er.get('SyncType') or 'SYNC'}] {msg}")
    except Exception:
        pass

    # Conteos por sistema y servidor
    sistema_result = _run_scoped(
        "SELECT SystemType as sistema, COUNT(*) as cnt FROM Sync_Productos GROUP BY SystemType",
        "SELECT SystemType as sistema, COUNT(*) as cnt FROM Sync_Productos WHERE CAST(ServerID AS NVARCHAR(36)) = %s GROUP BY SystemType",
    )
    conteos_sistema = [{'sistema': r['sistema'], 'registros': r['cnt']} for r in sistema_result]

    servidor_result = _run_scoped(
        """
        SELECT CAST(p.ServerID AS NVARCHAR(36)) as servidor_id, p.SystemType as sistema, COUNT(*) as cnt
        FROM Sync_Productos p GROUP BY p.ServerID, p.SystemType
        """,
        """
        SELECT CAST(p.ServerID AS NVARCHAR(36)) as servidor_id, p.SystemType as sistema, COUNT(*) as cnt
        FROM Sync_Productos p WHERE CAST(p.ServerID AS NVARCHAR(36)) = %s GROUP BY p.ServerID, p.SystemType
        """,
    )
    conteos_servidor = [
        {
            'servidor_id': r['servidor_id'],
            'servidor_nombre': None,
            'sistema': r['sistema'],
            'registros': r['cnt'],
        }
        for r in servidor_result
    ]

    # Estado global fail-closed: si cualquier proceso core está STALE o SIN_DATOS, reflejarlo explícitamente
    core_procesos = [p for p in procesos_frescura if p["proceso"] in {"PRODUCTOS", "INSUMOS_COSTOS", "RECETAS", "ELABORADOS"}]
    any_core_stale = any(p["desactualizado"] for p in core_procesos)
    if total_registros == 0:
        estado = 'SIN_DATOS_EDARSAHUB'
    elif any_core_stale:
        estado = 'STALE_EDARSAHUB_SQL'
    else:
        estado = 'EDARSAHUB_SQL'

    ages = [p["antiguedad_horas"] for p in core_procesos if p.get("antiguedad_horas") is not None]
    max_age_hours = max(ages) if ages else None
    max_age_days = round(max_age_hours / 24.0, 2) if max_age_hours is not None else None
    stale_names = [p["proceso"] for p in core_procesos if p["desactualizado"]]
    advertencia_frescura = (
        f"Datos desactualizados en: {', '.join(stale_names)} (antigüedad máx. {max_age_days:.1f} días)."
        if stale_names and max_age_days is not None
        else (f"Datos desactualizados o faltantes en: {', '.join(stale_names)}." if stale_names else None)
    )

    return {
        'ultimo_sync_run_id': sync_info.get('SyncRunID'),
        'fecha_ultima_sincronizacion': sync_info.get('SyncedAtMexico'),
        'fecha_origen_dato': None,
        'antiguedad_horas': max_age_hours,
        'antiguedad_dias': max_age_days,
        'costo_desactualizado': any_core_stale or total_registros == 0,
        'advertencia_frescura': advertencia_frescura,
        'servidor_id_filtro': srv_filter,
        'procesos_frescura': procesos_frescura,
        'registros_por_tabla': conteos_tabla,
        'registros_por_sistema': conteos_sistema,
        'registros_por_servidor': conteos_servidor,
        'total_registros': total_registros,
        'errores': errores,
        'warnings': warnings,
        'estado': estado,
    }



# ==================== UNIDADES DE NEGOCIO ====================

def get_unidades_negocio() -> List[Dict[str, Any]]:
    """
    Obtiene lista de unidades de negocio activas desde EDARSAHUB.

    Fuente: Tabla Unidades_Negocio en EDARSAHUB SQL
    NO-LIVE: No consulta sistemas externos.
    """
    conn = _get_edarsahub_connection()

    query = """
    SELECT
        id,
        codigo,
        nombre,
        CAST(server_id AS NVARCHAR(36)) as server_id,
        sucursal_origen_id,
        system_type,
        activo,
        orden
    FROM Unidades_Negocio
    WHERE activo = 1
    ORDER BY orden, nombre
    """

    result = execute_sql_query(*conn, query)

    unidades = []
    for row in result or []:
        unidades.append({
            'id': row.get('id'),
            'codigo': row.get('codigo', ''),
            'nombre': row.get('nombre', ''),
            'server_id': row.get('server_id', ''),
            'sucursal_origen_id': row.get('sucursal_origen_id'),
            'system_type': row.get('system_type', ''),
            'orden': row.get('orden', 0)
        })

    return unidades


# ==================== FAMILIAS Y SUBFAMILIAS ====================

def get_familias_productos(
    servidor_id: Optional[str] = None,
    servidores_ids: Optional[List[str]] = None,
    unidad_negocio_pk: Optional[str] = None,
    solo_con_receta: bool = False,
    busqueda: Optional[str] = None,
    incluir_inactivos: bool = False,
) -> List[Dict[str, Any]]:
    """
    Obtiene lista de familias únicas de productos desde EDARSAHUB.
    Soporta filtros opcionales (solo_con_receta, busqueda, incluir_inactivos)
    para permitir agrupación eficiente sin paginación exhaustiva en cliente.

    Fuente: Tabla Sync_Productos en EDARSAHUB SQL (NO-LIVE)
    """
    conn = _get_edarsahub_connection()

    activo_cond = "AND p.Activo = 1" if not incluir_inactivos else ""
    where_clause = (
        "WHERE 1=1 "
        f"{activo_cond} "
        f"AND {_mpro_comercial_where('p')} "
        f"AND {_mpro_menu_pos_where('p')}"
    )
    params: List[Any] = []
    if servidor_id:
        where_clause += " AND CAST(p.ServerID AS NVARCHAR(36)) = %s"
        params.append(str(servidor_id))
    elif servidores_ids and len(servidores_ids) > 0:
        servers = [str(s) for s in servidores_ids if str(s).strip()]
        if servers:
            placeholders = ",".join(["%s"] * len(servers))
            where_clause += f" AND CAST(p.ServerID AS NVARCHAR(36)) IN ({placeholders})"
            params.extend(servers)
        else:
            where_clause += " AND 1=0"

    if busqueda and busqueda.strip():
        like_val = f"%{busqueda.strip()}%"
        where_clause += " AND (p.Nombre LIKE %s OR p.CodigoFuente LIKE %s)"
        params.extend([like_val, like_val])

    if solo_con_receta:
        where_clause += """ AND (
            (
                UPPER(ISNULL(p.SystemType, '')) = 'MPRO'
                AND (
                    ISNULL(p.EsCompuesto, 0) = 1
                    OR ISNULL(p.CantidadComponentesReceta, 0) > 0
                    OR EXISTS (
                        SELECT 1
                        FROM Sync_Productos_Recetas r_chk
                        WHERE r_chk.ProductoCodigoFuente = p.CodigoFuente
                          AND r_chk.ServerID = p.ServerID
                          AND ISNULL(r_chk.Activo, 1) = 1
                    )
                )
            )
            OR (
                UPPER(ISNULL(p.SystemType, '')) <> 'MPRO'
                AND EXISTS (
                    SELECT 1
                    FROM Sync_Productos_Recetas r_chk
                    WHERE r_chk.ProductoCodigoFuente = p.CodigoFuente
                      AND r_chk.ServerID = p.ServerID
                      AND ISNULL(r_chk.Activo, 1) = 1
                )
            )
        )"""

    query = f"""
    SELECT
        COALESCE(NULLIF(LTRIM(RTRIM(p.FamiliaNombre)), ''), 'Sin clasificar') as familia,
        MAX(ISNULL(p.FamiliaCodigoFuente, '')) as codigo,
        COUNT(*) as total_productos
    FROM Sync_Productos p
    {where_clause}
    GROUP BY COALESCE(NULLIF(LTRIM(RTRIM(p.FamiliaNombre)), ''), 'Sin clasificar')
    ORDER BY COALESCE(NULLIF(LTRIM(RTRIM(p.FamiliaNombre)), ''), 'Sin clasificar')
    """

    result = execute_sql_query_params(*conn, query, tuple(params))

    familias = []
    for row in result or []:
        familias.append({
            'familia': row.get('familia', ''),
            'codigo': row.get('codigo', '') or '',
            'total_productos': row.get('total_productos', 0)
        })

    return familias


def get_subfamilias_productos(
    familia: Optional[str] = None,
    servidor_id: Optional[str] = None,
    unidad_negocio_pk: Optional[str] = None,
    servidores_ids: Optional[List[str]] = None,
) -> List[Dict[str, Any]]:
    """
    Obtiene lista de subfamilias de productos desde EDARSAHUB.

    Args:
        familia: Filtrar por familia
        servidor_id: Filtrar por unidad de negocio (ServerID)

    Fuente: Tabla Sync_Productos en EDARSAHUB SQL
    NO-LIVE: No consulta sistemas externos.
    """
    conn = _get_edarsahub_connection()

    where_clause = (
        "WHERE p.SubFamiliaNombre IS NOT NULL "
        "AND p.SubFamiliaNombre != '' "
        "AND p.Activo = 1 "
        f"AND {_mpro_comercial_where('p')} "
        f"AND {_mpro_menu_pos_where('p')}"
    )
    params: List[Any] = []
    if familia:
        where_clause += " AND (p.FamiliaNombre = %s OR p.FamiliaCodigoFuente = %s)"
        params.extend([str(familia), str(familia)])
    if servidor_id:
        where_clause += " AND CAST(p.ServerID AS NVARCHAR(36)) = %s"
        params.append(str(servidor_id))
    elif servidores_ids and len(servidores_ids) > 0:
        servers = [str(s) for s in servidores_ids if str(s).strip()]
        if servers:
            placeholders = ",".join(["%s"] * len(servers))
            where_clause += f" AND CAST(p.ServerID AS NVARCHAR(36)) IN ({placeholders})"
            params.extend(servers)
        else:
            where_clause += " AND 1=0"

    query = f"""
    SELECT
        FamiliaNombre as familia,
        SubFamiliaNombre as subfamilia,
        MAX(ISNULL(SubFamiliaCodigoFuente, '')) as codigo,
        COUNT(*) as total_productos
    FROM Sync_Productos p
    {where_clause}
    GROUP BY FamiliaNombre, SubFamiliaNombre
    ORDER BY FamiliaNombre, SubFamiliaNombre
    """

    result = execute_sql_query_params(*conn, query, tuple(params))

    subfamilias = []
    for row in result or []:
        subfamilias.append({
            'familia': row.get('familia', ''),
            'subfamilia': row.get('subfamilia', ''),
            'codigo': row.get('codigo', '') or '',
            'total_productos': row.get('total_productos', 0)
        })

    return subfamilias
