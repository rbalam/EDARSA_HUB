from core.unidades_service import UnidadesService
from core.corporate_filters.service import CorporateFilterService
"""
EDARSA HUB - Tablajería Fase 6: Inventarios, Costeo y Contabilidad
===================================================================
Servicio que gestiona la afectación de inventarios, costeo de producción
y generación de pólizas contables para órdenes de tablaje.

Fecha: Mayo 2026
"""

import logging
import pymssql
import uuid
import os
from typing import Dict, List, Any, Optional
from datetime import datetime, date, timezone
from decimal import Decimal
from dataclasses import dataclass
from enum import Enum
from core.config.edarsahub_config import get_edarsahub_sql_config
from core.sql_first.db import get_sql_connection
_edarsa_cfg = get_edarsahub_sql_config()


logger = logging.getLogger(__name__)


class TipoMovimiento(str, Enum):
    SALIDA_INSUMO = "SALIDA_INSUMO"
    ENTRADA_DERIVADO = "ENTRADA_DERIVADO"
    MERMA = "MERMA"
    # Compatibilidad: el contrato operativo canonico es MERMA.
    SALIDA_MERMA = "MERMA"
    AJUSTE_INVENTARIO = "AJUSTE_INVENTARIO"


class TipoPoliza(str, Enum):
    PRODUCCION = "PRODUCCION"
    MERMA = "MERMA"
    AJUSTE = "AJUSTE"


class EstatusPoliza(str, Enum):
    PENDIENTE = "PENDIENTE"
    CONTABILIZADA = "CONTABILIZADA"
    ERROR = "ERROR"


@dataclass
class ConfigContable:
    """Configuración contable por empresa."""
    empresa_id: str
    cuenta_almacen_insumos: str = "1151-001"
    cuenta_almacen_productos: str = "1152-001"
    cuenta_produccion_proceso: str = "1153-001"
    cuenta_costo_ventas: str = "5101-001"
    cuenta_merma_operativa: str = "5102-001"
    cuenta_merma_extraordinaria: str = "5103-001"
    cuenta_variacion_costo: str = "5104-001"
    generar_poliza_automatica: bool = True
    afectar_inventario_automatico: bool = True
    tolerancia_variacion: float = 5.0


class TablajeriaFase6Service:
    """
    Servicio de Fase 6: Inventarios, Costeo y Contabilidad.
    
    Funcionalidades:
    - Afectación de inventarios al cerrar órdenes
    - Costeo de producción por reglas (proporcional, fijo, residual)
    - Generación de pólizas contables
    """
    
    def __init__(self, db_config: Dict = None):
        """Inicializa el servicio con configuración de BD."""
        self.db_config = db_config or {
            'host': _edarsa_cfg.host,
            'port': _edarsa_cfg.port,
            'database': _edarsa_cfg.database,
            'username': _edarsa_cfg.user,
            'password': _edarsa_cfg.password
        }
        self._config_cache: Dict[str, ConfigContable] = {}
    
    def _get_connection(self):
        """Obtiene conexión a la BD."""
        return get_sql_connection()
    
    def _now_utc(self) -> datetime:
        return datetime.now(timezone.utc)

    def _decimal_money(self, value: Any) -> Decimal:
        """Normaliza importes para comparaciones contables deterministas."""
        return Decimal(str(value or 0)).quantize(Decimal("0.01"))

    def _fetch_existing_inventory_movements(self, cursor, orden_id: str) -> List[Dict[str, Any]]:
        """Devuelve movimientos ya generados para evitar duplicados."""
        cursor.execute("""
            SELECT MovimientoID, TipoMovimiento, ProductoCodigo, ProductoNombre,
                   Cantidad, LoteProducto, Referencia
            FROM Tablajeria_MovimientosInventario
            WHERE OrdenID = %s
            ORDER BY FechaMovimiento, MovimientoID
        """, (orden_id,))
        rows = cursor.fetchall() or []
        return [
            {
                "movimiento_id": row.get('MovimientoID'),
                "tipo": row.get('TipoMovimiento'),
                "producto": row.get('ProductoCodigo'),
                "producto_nombre": row.get('ProductoNombre'),
                "cantidad": float(row.get('Cantidad') or 0),
                "lote": row.get('LoteProducto'),
                "referencia": row.get('Referencia')
            }
            for row in rows
        ]

    def _fetch_existing_costeo(self, cursor, orden_id: str) -> Optional[Dict[str, Any]]:
        """Devuelve el costeo existente de la orden para operacion idempotente."""
        cursor.execute("""
            SELECT TOP 1 CosteoID, OrdenID, CostoTotalProduccion,
                   CostoUnitarioPromedio, ReglaCosteoAplicada, FechaCosteo
            FROM Tablajeria_CosteoProduccion
            WHERE OrdenID = %s
            ORDER BY FechaCosteo DESC, CosteoID DESC
        """, (orden_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

    def _fetch_existing_poliza(self, cursor, orden_id: str, tipo_poliza: str) -> Optional[Dict[str, Any]]:
        """Devuelve la poliza existente para evitar duplicar asientos."""
        cursor.execute("""
            SELECT TOP 1 PolizaID, NumeroPoliza, TipoPoliza, FechaPoliza,
                   Concepto, MontoTotal, EstatusPoliza
            FROM Tablajeria_PolizasContables
            WHERE OrdenID = %s AND TipoPoliza = %s
            ORDER BY FechaCreacion DESC, PolizaID DESC
        """, (orden_id, tipo_poliza))
        row = cursor.fetchone()
        return dict(row) if row else None

    def _fetch_poliza_asientos(self, cursor, poliza_id: str) -> List[Dict[str, Any]]:
        cursor.execute("""
            SELECT NumeroLinea, CuentaContable, Debe, Haber, Referencia
            FROM Tablajeria_PolizasDetalle
            WHERE PolizaID = %s
            ORDER BY NumeroLinea
        """, (poliza_id,))
        rows = cursor.fetchall() or []
        return [
            {
                "linea": row.get('NumeroLinea'),
                "cuenta": row.get('CuentaContable'),
                "debe": float(row.get('Debe') or 0),
                "haber": float(row.get('Haber') or 0),
                "referencia": row.get('Referencia')
            }
            for row in rows
        ]

    def _validar_balance_asientos(self, asientos: List[Dict[str, Any]]) -> None:
        debe = self._decimal_money(sum(Decimal(str(a.get("debe", 0) or 0)) for a in asientos))
        haber = self._decimal_money(sum(Decimal(str(a.get("haber", 0) or 0)) for a in asientos))
        if debe != haber:
            raise ValueError(f"DEBE_HABER_DESCUADRADO: debe={debe} haber={haber}")
    
    # =========================================================================
    # CONFIGURACIÓN CONTABLE
    # =========================================================================
    
    def obtener_config_contable(self, empresa_id: str) -> ConfigContable:
        """Obtiene la configuración contable de una empresa."""
        if empresa_id in self._config_cache:
            return self._config_cache[empresa_id]
        
        conn = self._get_connection()
        try:
            cursor = conn.cursor(as_dict=True)
            cursor.execute("""
                SELECT * FROM Tablajeria_ConfigContable
                WHERE EmpresaID = %s AND Activo = 1
            """, (empresa_id,))
            
            row = cursor.fetchone()
            if row:
                config = ConfigContable(
                    empresa_id=empresa_id,
                    cuenta_almacen_insumos=row.get('CuentaAlmacenInsumos') or "1151-001",
                    cuenta_almacen_productos=row.get('CuentaAlmacenProductos') or "1152-001",
                    cuenta_produccion_proceso=row.get('CuentaProduccionEnProceso') or "1153-001",
                    cuenta_costo_ventas=row.get('CuentaCostoVentas') or "5101-001",
                    cuenta_merma_operativa=row.get('CuentaMermaOperativa') or "5102-001",
                    cuenta_merma_extraordinaria=row.get('CuentaMermaExtraordinaria') or "5103-001",
                    cuenta_variacion_costo=row.get('CuentaVariacionCosto') or "5104-001",
                    generar_poliza_automatica=bool(row.get('GenerarPolizaAutomatica', True)),
                    afectar_inventario_automatico=bool(row.get('AfectarInventarioAutomatico', True)),
                    tolerancia_variacion=float(row.get('ToleranciaVariacionPorcentaje') or 5.0)
                )
            else:
                # Config por defecto
                config = ConfigContable(empresa_id=empresa_id)
            
            self._config_cache[empresa_id] = config
            return config
            
        finally:
            conn.close()
    
    def guardar_config_contable(self, config: ConfigContable, usuario_id: str) -> bool:
        """Guarda la configuración contable de una empresa."""
        conn = self._get_connection()
        try:
            cursor = conn.cursor()
            
            # Verificar si existe
            cursor.execute("""
                SELECT ConfigID FROM Tablajeria_ConfigContable
                WHERE EmpresaID = %s
            """, (config.empresa_id,))
            
            if cursor.fetchone():
                # Update
                cursor.execute("""
                    UPDATE Tablajeria_ConfigContable SET
                        CuentaAlmacenInsumos = %s,
                        CuentaAlmacenProductos = %s,
                        CuentaProduccionEnProceso = %s,
                        CuentaCostoVentas = %s,
                        CuentaMermaOperativa = %s,
                        CuentaMermaExtraordinaria = %s,
                        CuentaVariacionCosto = %s,
                        GenerarPolizaAutomatica = %s,
                        AfectarInventarioAutomatico = %s,
                        ToleranciaVariacionPorcentaje = %s,
                        FechaModificacion = GETUTCDATE()
                    WHERE EmpresaID = %s
                """, (
                    config.cuenta_almacen_insumos,
                    config.cuenta_almacen_productos,
                    config.cuenta_produccion_proceso,
                    config.cuenta_costo_ventas,
                    config.cuenta_merma_operativa,
                    config.cuenta_merma_extraordinaria,
                    config.cuenta_variacion_costo,
                    config.generar_poliza_automatica,
                    config.afectar_inventario_automatico,
                    config.tolerancia_variacion,
                    config.empresa_id
                ))
            else:
                # Insert
                cursor.execute("""
                    INSERT INTO Tablajeria_ConfigContable (
                        EmpresaID, CuentaAlmacenInsumos, CuentaAlmacenProductos,
                        CuentaProduccionEnProceso, CuentaCostoVentas,
                        CuentaMermaOperativa, CuentaMermaExtraordinaria,
                        CuentaVariacionCosto, GenerarPolizaAutomatica,
                        AfectarInventarioAutomatico, ToleranciaVariacionPorcentaje
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    config.empresa_id,
                    config.cuenta_almacen_insumos,
                    config.cuenta_almacen_productos,
                    config.cuenta_produccion_proceso,
                    config.cuenta_costo_ventas,
                    config.cuenta_merma_operativa,
                    config.cuenta_merma_extraordinaria,
                    config.cuenta_variacion_costo,
                    config.generar_poliza_automatica,
                    config.afectar_inventario_automatico,
                    config.tolerancia_variacion
                ))
            
            conn.commit()
            
            # Invalidar cache
            if config.empresa_id in self._config_cache:
                del self._config_cache[config.empresa_id]
            
            logger.info(f"[FASE6] Config contable guardada para empresa {config.empresa_id}")
            return True
            
        except Exception as e:
            conn.rollback()
            logger.error(f"[FASE6] Error guardando config: {e}")
            return False
        finally:
            conn.close()
    
    # =========================================================================
    # AFECTACIÓN DE INVENTARIOS
    # =========================================================================
    
    def afectar_inventario_orden(self, orden_id: str, usuario_id: str, conn=None) -> Dict[str, Any]:
        """Escritor SQL canónico; ninguna escritura al ledger paralelo Tablajeria_*.
        El cierre usa el mismo connection/transaction que el cálculo de costos.
        """
        owns_connection = conn is None
        conn = conn or self._get_connection()
        try:
            cur = conn.cursor(as_dict=True)
            cur.execute("SET XACT_ABORT ON")
            cur.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            cur.execute("""
                SELECT * FROM dbo.Operaciones_Tablaje_Ordenes WITH (UPDLOCK, HOLDLOCK)
                WHERE OrdenID=%s AND Activo=1
            """, (orden_id,))
            orden = cur.fetchone()
            if not orden or orden['EstatusOrden'] != 'CERRADA':
                raise ValueError('ORDEN_NO_CERRADA_O_NO_AUTORIZADA')
            base_kg = Decimal(str(orden.get('CantidadBaseReal') or 0))
            if base_kg <= 0 or not orden.get('UnidadNegocioID'):
                raise ValueError('CANTIDAD_O_UNIDAD_CANONICA_REQUERIDA')
            try:
                sucursal = int(orden['SucursalID'])
                almacen_origen = int(orden['AlmacenOrigenID'])
                almacen_destino = int(orden['AlmacenDestinoID'])
            except (TypeError, ValueError, KeyError):
                raise ValueError('ALMACENES_CANONICOS_REQUERIDOS')
            if min(sucursal, almacen_origen, almacen_destino) <= 0:
                raise ValueError('ALMACENES_CANONICOS_INVALIDOS')
            cur.execute("""
                SELECT u.codigo,u.server_id,u.system_type,u.empresa_id,e.EmpresaID
                FROM dbo.Unidades_Negocio u
                INNER JOIN dbo.Sistema_Empresas e
                    ON UPPER(LTRIM(RTRIM(u.codigo)))=UPPER(LTRIM(RTRIM(e.CodigoEmpresa)))
                WHERE u.id=%s AND ISNULL(u.activo,1)=1 AND e.Activo=1
            """, (str(orden['UnidadNegocioID']),))
            units = cur.fetchall()
            if len(units) != 1:
                raise ValueError('UNIDAD_EMPRESA_NO_RESUELTA')
            unit = units[0]
            if not unit.get('empresa_id') or str(unit['empresa_id']).lower() != str(orden['EmpresaID']).lower():
                raise ValueError('EMPRESA_UNIDAD_INCONSISTENTE')
            empresa = int(unit['EmpresaID'])
            cur.execute("""
                SELECT AlmacenID FROM dbo.Inventario_Almacenes WITH (UPDLOCK, HOLDLOCK)
                WHERE AlmacenID IN (%s,%s) AND EmpresaID=%s AND SucursalID=%s AND Activo=1
            """, (almacen_origen, almacen_destino, empresa, sucursal))
            valid_warehouses = {int(x['AlmacenID']) for x in cur.fetchall()}
            if valid_warehouses != {almacen_origen, almacen_destino}:
                raise ValueError('ALMACEN_EMPRESA_SUCURSAL_INCONSISTENTE')
            def resolve_product(code):
                cur.execute("""
                    SELECT ProductoID FROM dbo.Producto_Catalogo
                    WHERE CodigoProducto=%s AND Activo=1
                    UNION
                    SELECT ProductoID FROM dbo.Producto_MapeoOrigen
                    WHERE ServerID=%s AND UPPER(SystemType)=UPPER(%s)
                      AND CodigoFuente=%s AND Activo=1
                """, (code, str(unit['server_id']), unit['system_type'], code))
                ids = {int(x['ProductoID']) for x in cur.fetchall() if x['ProductoID'] is not None}
                if len(ids) != 1:
                    raise ValueError('PRODUCTO_SIN_MAPEO_UNICO:' + str(code))
                return next(iter(ids))
            def movement_type(code):
                cur.execute("""
                    SELECT TipoMovimientoID FROM dbo.Inventario_TipoMovimiento
                    WHERE Codigo=%s AND Activo=1
                """, (code,))
                ids = {int(x['TipoMovimientoID']) for x in cur.fetchall()}
                if len(ids) != 1:
                    raise ValueError('TIPO_MOVIMIENTO_NO_CONFIGURADO:' + code)
                return next(iter(ids))
            base_product = resolve_product(orden['InsumoBaseCodigo'])
            salida = movement_type('SALIDA_PRODUCCION')
            entrada = movement_type('ENTRADA_PRODUCCION')
            if salida == entrada:
                raise ValueError('TIPOS_MOVIMIENTO_DUPLICADOS')
            cur.execute("""
                SELECT ExistenciaID,ExistenciaActual,CostoPromedio
                FROM dbo.Inventario_Existencias WITH (UPDLOCK, HOLDLOCK)
                WHERE SucursalID=%s AND AlmacenID=%s AND ProductoID=%s
                  AND PresentacionProductoID IS NULL
            """, (sucursal, almacen_origen, base_product))
            stocks = cur.fetchall()
            if len(stocks) != 1:
                raise ValueError('EXISTENCIA_ORIGEN_NO_UNICA_O_NO_EXISTE')
            stock = stocks[0]
            costo_origen = Decimal(str(stock['CostoPromedio'] or 0))
            existencia_origen = Decimal(str(stock['ExistenciaActual'] or 0))
            if existencia_origen < base_kg or costo_origen < 0:
                raise ValueError('EXISTENCIA_INSUFICIENTE_O_COSTO_INVALIDO')
            cur.execute("SELECT * FROM dbo.Tablajeria_CosteoProduccion WHERE OrdenID=%s", (orden_id,))
            costeo = cur.fetchone()
            if not costeo:
                raise ValueError('COSTEO_PREVIO_REQUERIDO')
            if abs(Decimal(str(costeo['CostoUnitarioInsumo']))-costo_origen) > Decimal('0.000001'):
                raise ValueError('COSTO_BASE_NO_CONCILIA_SQL')
            cur.execute("""
                SELECT ProductoCodigo,TipoDerivado,CantidadProducida,CostoAsignado,EsInventariable
                FROM dbo.Tablajeria_CosteoDetalle WHERE CosteoID=%s
            """, (costeo['CosteoID'],))
            lines = cur.fetchall()
            if not lines:
                raise ValueError('COSTOS_DERIVADOS_AUSENTES')
            merma_extra = Decimal('0') if any(x['TipoDerivado']=='MERMA' for x in lines) else Decimal(str(orden.get('MermaRealKg') or 0))
            kilos = sum((Decimal(str(x['CantidadProducida'] or 0)) for x in lines), Decimal('0')) + merma_extra
            if kilos.quantize(Decimal('0.001')) != base_kg.quantize(Decimal('0.001')):
                raise ValueError('BALANCE_KG_DESCUADRADO')
            total = Decimal(str(costeo['CostoTotalProduccion'] or 0))
            suma_costos = sum((Decimal(str(x['CostoAsignado'] or 0)) for x in lines), Decimal('0'))
            if suma_costos.quantize(Decimal('0.01')) != total.quantize(Decimal('0.01')):
                raise ValueError('BALANCE_COSTOS_DESCUADRADO')
            if any(x['TipoDerivado']=='MERMA' and Decimal(str(x['CostoAsignado'] or 0))!=0 for x in lines):
                raise ValueError('MERMA_CON_COSTO_NO_CERO')
            ref = 'TABLAJERIA_PRODUCCION'
            folio = str(orden['FolioOrden'])
            if not folio or len(folio)>30:
                raise ValueError('FOLIO_REFERENCIA_INVALIDO')
            cur.execute("""
                SELECT MovimientoID,TipoMovimientoID
                FROM dbo.Inventario_Movimientos WITH (UPDLOCK, HOLDLOCK)
                WHERE ReferenciaTipo=%s AND FolioReferencia=%s
                  AND EmpresaID=%s AND SucursalID=%s
            """, (ref, folio, empresa, sucursal))
            existing = cur.fetchall()
            if existing:
                if (orden.get('MovimientoInventarioGenerado') and len(existing)==2
                    and {int(x['TipoMovimientoID']) for x in existing}=={salida,entrada}):
                    return {'orden_id':orden_id,'idempotente':True,'movimientos_generados':0}
                raise ValueError('MOVIMIENTOS_CANONICOS_PARCIALES')
            if orden.get('MovimientoInventarioGenerado') or self._fetch_existing_inventory_movements(cur, orden_id):
                raise ValueError('MOVIMIENTOS_LEGACY_SIN_CONCILIAR')
            derivados = []
            for line in lines:
                if line['TipoDerivado']=='MERMA':
                    continue
                if not line['EsInventariable']:
                    raise ValueError('DERIVADO_NO_INVENTARIABLE_SIN_TRATAMIENTO')
                kg = Decimal(str(line['CantidadProducida'] or 0))
                valor = Decimal(str(line['CostoAsignado'] or 0))
                if kg<=0 or valor<0:
                    raise ValueError('DERIVADO_PESO_O_VALOR_INVALIDO')
                prod = resolve_product(line['ProductoCodigo'])
                if prod == base_product and almacen_origen == almacen_destino:
                    raise ValueError('DERIVADO_IDENTICO_AL_BASE')
                cur.execute("""
                    SELECT ExistenciaID,ExistenciaActual,CostoPromedio
                    FROM dbo.Inventario_Existencias WITH (UPDLOCK, HOLDLOCK)
                    WHERE SucursalID=%s AND AlmacenID=%s AND ProductoID=%s
                      AND PresentacionProductoID IS NULL
                """, (sucursal, almacen_destino, prod))
                target = cur.fetchall()
                if len(target)>1:
                    raise ValueError('DERIVADO_EXISTENCIAS_AMBIGUAS')
                derivados.append((prod,kg,valor,target[0] if target else None))
            if not derivados:
                raise ValueError('SIN_ENTRADAS_DERIVADAS')
            fecha = self._now_utc()
            def post_movement(kind,almacen,items):
                cur.execute("""
                    INSERT INTO dbo.Inventario_Movimientos
                      (TipoMovimientoID,EmpresaID,SucursalID,AlmacenID,FechaMovimiento,
                       ReferenciaTipo,FolioReferencia,Activo,CreatedAt)
                    OUTPUT INSERTED.MovimientoID
                    VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s)
                """, (kind,empresa,sucursal,almacen,fecha,ref,folio,fecha))
                created=cur.fetchone()
                mid=created['MovimientoID'] if isinstance(created,dict) else created[0]
                for prod,kg,valor in items:
                    cur.execute("""
                        INSERT INTO dbo.Inventario_MovimientosDetalle
                          (MovimientoID,ProductoID,Cantidad,CostoUnitario,CreatedAt)
                        VALUES (%s,%s,%s,%s,%s)
                    """,(mid,prod,kg,(valor/kg).quantize(Decimal('0.000001')),fecha))
            post_movement(salida,almacen_origen,[(base_product,base_kg,base_kg*costo_origen)])
            post_movement(entrada,almacen_destino,[(d[0],d[1],d[2]) for d in derivados])
            cur.execute("""
                UPDATE dbo.Inventario_Existencias SET ExistenciaActual=%s
                WHERE ExistenciaID=%s AND ExistenciaActual>=%s
            """,(existencia_origen-base_kg,stock['ExistenciaID'],base_kg))
            if cur.rowcount!=1:
                raise ValueError('SALIDA_SIN_EXISTENCIA_O_CONCURRENCIA')
            for prod,kg,valor,target in derivados:
                if target:
                    previo=Decimal(str(target['ExistenciaActual'] or 0))
                    costo_previo=Decimal(str(target['CostoPromedio'] or 0))
                    if previo<0 or costo_previo<0:
                        raise ValueError('EXISTENCIAS_DERIVADO_INVALIDAS')
                    nuevo=previo+kg
                    unit_cost=(previo*costo_previo+valor)/nuevo
                    cur.execute("""
                        UPDATE dbo.Inventario_Existencias
                        SET ExistenciaActual=%s,CostoPromedio=%s WHERE ExistenciaID=%s
                    """,(nuevo,unit_cost.quantize(Decimal('0.000001')),target['ExistenciaID']))
                    if cur.rowcount!=1:
                        raise ValueError('ENTRADA_CONCURRENCIA')
                else:
                    cur.execute("""
                        INSERT INTO dbo.Inventario_Existencias
                          (EmpresaID,SucursalID,AlmacenID,ProductoID,PresentacionProductoID,
                           ExistenciaActual,CostoPromedio)
                        VALUES (%s,%s,%s,%s,NULL,%s,%s)
                    """,(empresa,sucursal,almacen_destino,prod,kg,
                          (valor/kg).quantize(Decimal('0.000001'))))
            cur.execute("""
                UPDATE dbo.Operaciones_Tablaje_Ordenes
                SET MovimientoInventarioGenerado=1,AfectaInventario=1,FechaModificacionUTC=%s
                WHERE OrdenID=%s AND MovimientoInventarioGenerado=0
            """,(fecha,orden_id))
            if cur.rowcount!=1:
                raise ValueError('MOVIMIENTO_YA_REGISTRADO')
            if owns_connection:
                conn.commit()
            return {'orden_id':orden_id,'idempotente':False,'movimientos_generados':2,
                    'kg_salida':float(base_kg),'kg_entradas':float(sum((d[1] for d in derivados),Decimal('0'))),
                    'kg_merma':float(base_kg-sum((d[1] for d in derivados),Decimal('0'))),
                    'costo_total':float(total)}
        except Exception:
            if owns_connection:
                conn.rollback()
            raise
        finally:
            if owns_connection:
                conn.close()

    # =========================================================================
    # COSTEO DE PRODUCCIÓN
    # =========================================================================
    
    @staticmethod
    def _asignar_costos_mixtos(detalles, costo_total, regla='PROPORCIONAL'):
        """Distribuye costo a centavos: CERO, FIJO por kg, PROPORCIONAL restante."""
        import json
        from decimal import ROUND_HALF_UP
        centavo = Decimal('0.01')
        total = Decimal(str(costo_total)).quantize(centavo, rounding=ROUND_HALF_UP)
        if total < 0:
            raise ValueError('COSTO_TOTAL_NEGATIVO')
        salidas = []
        proporcionales = []
        fijo = Decimal('0.00')
        for i, d in enumerate(detalles):
            kg = Decimal(str(d.get('CantidadReal') or 0))
            if kg <= 0:
                raise ValueError('CANTIDAD_DERIVADO_INVALIDA')
            obs = d.get('ObservacionesPlantilla') or ''
            meta = {}
            if isinstance(obs, str) and obs.startswith('{'):
                parsed = json.loads(obs)
                if isinstance(parsed, dict):
                    meta = parsed.get('uat_scope_lonja_plantillas') or {}
            tipo = str(d.get('TipoDerivado') or '').upper()
            is_fixed = meta.get('costo_fijo') is True
            is_zero = tipo in ('MERMA', 'DESPERDICIO') or (meta.get('prorratea_costo') is False and not is_fixed)
            if is_fixed:
                unit = meta.get('costo_fijo_unitario')
                if unit is None or Decimal(str(unit)) < 0:
                    raise ValueError('COSTO_FIJO_UNITARIO_INVALIDO')
                val = (kg * Decimal(str(unit))).quantize(centavo, rounding=ROUND_HALF_UP)
                mode = 'FIJO'
                fijo += val
            elif is_zero:
                val, mode = Decimal('0.00'), 'CERO'
            elif not meta and regla == 'FIJO' and d.get('PorcentajeCostoAsignado'):
                percent = Decimal(str(d['PorcentajeCostoAsignado']))
                if percent < 0 or percent > 100:
                    raise ValueError('PORCENTAJE_FIJO_INVALIDO')
                val = (total * percent / 100).quantize(centavo, rounding=ROUND_HALF_UP)
                mode = 'FIJO'
                fijo += val
            else:
                val, mode = Decimal('0.00'), 'PROPORCIONAL'
                proporcionales.append(i)
            salidas.append({'modo_costo':mode,'costo_asignado':val,'cantidad':kg})
        restante = total - fijo
        if restante < 0:
            raise ValueError('COSTOS_FIJOS_SUPERAN_ORIGEN')
        if not proporcionales and restante != 0:
            raise ValueError('COSTO_SIN_DESTINO_PROPORCIONAL')
        if proporcionales:
            kg_total = sum((salidas[i]['cantidad'] for i in proporcionales), Decimal('0'))
            acumulado = Decimal('0.00')
            for i in proporcionales[:-1]:
                val = (restante * salidas[i]['cantidad'] / kg_total).quantize(centavo, rounding=ROUND_HALF_UP)
                salidas[i]['costo_asignado'] = val
                acumulado += val
            salidas[proporcionales[-1]]['costo_asignado'] = restante - acumulado
        if sum((x['costo_asignado'] for x in salidas), Decimal('0')) != total:
            raise ValueError('BALANCE_COSTO_DESCUADRADO')
        for item in salidas:
            item['porcentaje'] = item['costo_asignado']*100/total if total else Decimal('0')
        return salidas

    def calcular_costeo_orden(
        self,
        orden_id: str,
        costo_unitario_insumo: Decimal,
        costos_adicionales: Dict[str, Decimal] = None,
        usuario_id: str = None,
        conn=None
    ) -> Dict[str, Any]:
        """
        Calcula y registra el costeo de producción de una orden.

        Args:
            orden_id: ID de la orden
            costo_unitario_insumo: Costo por unidad del insumo base
            costos_adicionales: Dict con {mano_obra, indirectos, energia, otros}
            usuario_id: Usuario que realiza el costeo

        Returns:
            Dict con resumen del costeo
        """
        costos = costos_adicionales or {}
        owns_connection = conn is None
        conn = conn or self._get_connection()

        try:
            cursor = conn.cursor(as_dict=True)

            # Obtener orden y plantilla
            cursor.execute("""
                SELECT
                    o.OrdenID, o.EmpresaID, o.FolioOrden,
                    o.InsumoBaseCodigo, o.InsumoBaseNombre,
                    o.CantidadBaseReal, o.MermaRealKg,
                    p.ReglaCosteo
                FROM Operaciones_Tablaje_Ordenes o
                LEFT JOIN Operaciones_Tablaje_Plantillas p ON o.PlantillaID = p.PlantillaID
                WHERE o.OrdenID = %s AND o.Activo = 1
            """, (orden_id,))

            orden = cursor.fetchone()
            if not orden:
                raise ValueError("Orden no encontrada")

            if not orden['CantidadBaseReal']:
                raise ValueError("Orden sin cantidad real registrada")

            costeo_existente = self._fetch_existing_costeo(cursor, orden_id)
            if costeo_existente:
                logger.info(f"[FASE6] Costeo ya existente para orden {orden['FolioOrden']}")
                return {
                    "costeo_id": costeo_existente.get('CosteoID'),
                    "orden_id": orden_id,
                    "folio": orden['FolioOrden'],
                    "idempotente": True,
                    "regla_aplicada": costeo_existente.get('ReglaCosteoAplicada'),
                    "resumen": {
                        "costo_total": float(costeo_existente.get('CostoTotalProduccion') or 0),
                        "costo_unitario_promedio": float(costeo_existente.get('CostoUnitarioPromedio') or 0)
                    },
                    "detalles": []
                }

            # Calcular costo total del insumo
            cantidad_insumo = Decimal(str(orden['CantidadBaseReal']))
            costo_total_insumo = cantidad_insumo * costo_unitario_insumo

            # Costos adicionales
            costo_mano_obra = Decimal(str(costos.get('mano_obra', 0)))
            costo_indirectos = Decimal(str(costos.get('indirectos', 0)))
            costo_energia = Decimal(str(costos.get('energia', 0)))
            otros_costos = Decimal(str(costos.get('otros', 0)))

            costo_total_produccion = (
                costo_total_insumo +
                costo_mano_obra +
                costo_indirectos +
                costo_energia +
                otros_costos
            )

            # Obtener detalles de producción
            # Nota: OrdenesDetalle no tiene EsInventariable, se infiere de TipoDerivado
            cursor.execute("""
                SELECT
                    d.OrdenDetalleID, d.ProductoDerivadoCodigo, d.ProductoDerivadoNombre,
                    d.TipoDerivado, d.CantidadReal, d.PorcentajeCostoAsignado,
                    d.GeneraMovimiento, p.Observaciones AS ObservacionesPlantilla
                FROM Operaciones_Tablaje_OrdenesDetalle d
                LEFT JOIN Operaciones_Tablaje_PlantillasDetalle p ON p.PlantillaDetalleID = d.PlantillaDetalleID
                WHERE d.OrdenID = %s AND d.CantidadReal > 0
            """, (orden_id,))

            detalles = cursor.fetchall()

            if costo_unitario_insumo < 0 or any(Decimal(str(v)) < 0 for v in costos.values()):
                raise ValueError("COSTO_NEGATIVO_NO_PERMITIDO")
            if not detalles:
                raise ValueError("SIN_DERIVADOS_REALES")
            peso_derivados = sum((Decimal(str(d['CantidadReal'])) for d in detalles), Decimal('0'))
            merma_detallada = any(d['TipoDerivado'] == 'MERMA' for d in detalles)
            merma_separada = Decimal('0') if merma_detallada else Decimal(str(orden.get('MermaRealKg') or 0))
            if (peso_derivados + merma_separada).quantize(Decimal('0.001')) != cantidad_insumo.quantize(Decimal('0.001')):
                raise ValueError("BALANCE_KG_DESCUADRADO")
            # Calcular cantidad total producida
            total_producido = sum(
                Decimal(str(d['CantidadReal'] or 0))
                for d in detalles
                if d['TipoDerivado'] != 'MERMA'
            )

            # Costo unitario promedio
            costo_unitario_promedio = (
                costo_total_produccion / total_producido
                if total_producido > 0 else Decimal('0')
            )

            # Regla de costeo
            regla = orden.get('ReglaCosteo') or 'PROPORCIONAL'

            # Guardar costeo principal
            costeo_id = str(uuid.uuid4())
            now = self._now_utc()

            cursor.execute("""
                INSERT INTO Tablajeria_CosteoProduccion (
                    CosteoID, OrdenID, FechaCosteo,
                    InsumoBaseCodigo, InsumoBaseNombre,
                    CantidadInsumoConsumida, CostoUnitarioInsumo, CostoTotalInsumo,
                    CostoManoObra, CostoIndirectos, CostoEnergia, OtrosCostos,
                    CostoTotalProduccion, CostoUnitarioPromedio,
                    ReglaCosteoAplicada, UsuarioID
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
            """, (
                costeo_id, orden_id, now,
                orden['InsumoBaseCodigo'], orden['InsumoBaseNombre'],
                float(cantidad_insumo), float(costo_unitario_insumo), float(costo_total_insumo),
                float(costo_mano_obra), float(costo_indirectos),
                float(costo_energia), float(otros_costos),
                float(costo_total_produccion), float(costo_unitario_promedio),
                regla, usuario_id
            ))

            # Calcular y guardar costeo por producto derivado
            detalles_costeo = []

            distribucion = self._asignar_costos_mixtos(detalles, costo_total_produccion, regla)
            for det, asiento in zip(detalles, distribucion):
                cantidad = Decimal(str(det['CantidadReal'] or 0))
                costo_asignado = asiento['costo_asignado']
                porcentaje = asiento['porcentaje']

                costo_unitario = costo_asignado / cantidad if cantidad > 0 else Decimal('0')

                # Inferir EsInventariable: si no es MERMA y genera movimiento
                es_inventariable = det['TipoDerivado'] != 'MERMA' and det.get('GeneraMovimiento', True)

                detalle_id = str(uuid.uuid4())
                cursor.execute("""
                    INSERT INTO Tablajeria_CosteoDetalle (
                        DetalleID, CosteoID, OrdenDetalleID,
                        ProductoCodigo, ProductoNombre, TipoDerivado,
                        CantidadProducida, PorcentajeCostoAsignado,
                        CostoAsignado, CostoUnitario, EsInventariable
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    detalle_id, costeo_id, det['OrdenDetalleID'],
                    det['ProductoDerivadoCodigo'], det['ProductoDerivadoNombre'],
                    det['TipoDerivado'],
                    float(cantidad), float(porcentaje),
                    float(costo_asignado), float(costo_unitario),
                    es_inventariable
                ))

                detalles_costeo.append({
                    "producto": det['ProductoDerivadoCodigo'],
                    "cantidad": float(cantidad),
                    "porcentaje": float(porcentaje),
                    "costo_asignado": float(costo_asignado),
                    "costo_unitario": float(costo_unitario),
                    "modo_costo": asiento["modo_costo"]
                })

            if owns_connection:
                conn.commit()

            logger.info(f"[FASE6] Costeo calculado para orden {orden['FolioOrden']}: ${float(costo_total_produccion):,.2f}")

            return {
                "costeo_id": costeo_id,
                "orden_id": orden_id,
                "folio": orden['FolioOrden'],
                "regla_aplicada": regla,
                "resumen": {
                    "costo_insumo": float(costo_total_insumo),
                    "costo_mano_obra": float(costo_mano_obra),
                    "costo_indirectos": float(costo_indirectos),
                    "costo_energia": float(costo_energia),
                    "otros_costos": float(otros_costos),
                    "costo_total": float(costo_total_produccion),
                    "costo_unitario_promedio": float(costo_unitario_promedio)
                },
                "detalles": detalles_costeo
            }

        except Exception as e:
            if owns_connection:
                conn.rollback()
            logger.error(f"[FASE6] Error calculando costeo: {e}")
            raise
        finally:
            if owns_connection:
                conn.close()

    # =========================================================================
    # PÓLIZAS CONTABLES
    # =========================================================================

    def generar_poliza_produccion(
        self,
        orden_id: str,
        usuario_id: str
    ) -> Dict[str, Any]:
        """
        Genera la póliza contable para una orden de producción.
        
        Asientos:
        - Cargo: Almacén Productos Terminados
        - Cargo: Merma (si aplica)
        - Abono: Almacén Materia Prima
        - Cargo/Abono: Variación Costo (si hay diferencia)
        """
        conn = self._get_connection()
        try:
            cursor = conn.cursor(as_dict=True)
            
            # Obtener costeo de la orden
            cursor.execute("""
                SELECT 
                    c.*, o.FolioOrden, o.EmpresaID, o.FechaOperacionMexico,
                    o.MermaRealKg
                FROM Tablajeria_CosteoProduccion c
                JOIN Operaciones_Tablaje_Ordenes o ON c.OrdenID = o.OrdenID
                WHERE c.OrdenID = %s
            """, (orden_id,))
            
            costeo = cursor.fetchone()
            if not costeo:
                raise ValueError("No existe costeo para esta orden. Primero calcule el costeo.")
            
            config = self.obtener_config_contable(str(costeo['EmpresaID']))

            poliza_existente = self._fetch_existing_poliza(cursor, orden_id, TipoPoliza.PRODUCCION.value)
            if poliza_existente:
                logger.info(f"[FASE6] Póliza ya existente para orden {costeo['FolioOrden']}")
                return {
                    "poliza_id": poliza_existente.get('PolizaID'),
                    "numero_poliza": poliza_existente.get('NumeroPoliza'),
                    "tipo": poliza_existente.get('TipoPoliza'),
                    "fecha": str(poliza_existente.get('FechaPoliza')),
                    "concepto": poliza_existente.get('Concepto'),
                    "monto_total": float(poliza_existente.get('MontoTotal') or 0),
                    "asientos": self._fetch_poliza_asientos(cursor, poliza_existente.get('PolizaID')),
                    "estatus": poliza_existente.get('EstatusPoliza'),
                    "idempotente": True
                }
            
            if not config.generar_poliza_automatica:
                return {"mensaje": "Generación automática de pólizas deshabilitada"}

            cursor.execute("""
                SELECT
                    SUM(CASE WHEN TipoDerivado = 'MERMA' THEN CostoAsignado ELSE 0 END) AS CostoMerma,
                    SUM(CASE WHEN TipoDerivado <> 'MERMA' THEN CostoAsignado ELSE 0 END) AS CostoProductos
                FROM Tablajeria_CosteoDetalle
                WHERE CosteoID = %s
            """, (costeo['CosteoID'],))
            totales_poliza = cursor.fetchone() or {}
            
            poliza_id = str(uuid.uuid4())
            now = self._now_utc()
            fecha_poliza = costeo['FechaOperacionMexico'] or now.date()
            
            # Crear póliza
            numero_poliza = f"PRD-{costeo['FolioOrden']}"
            concepto = f"Producción tablaje - {costeo['FolioOrden']} - {costeo['InsumoBaseNombre']}"
            monto_total = float(costeo['CostoTotalProduccion'] or 0)
            
            cursor.execute("""
                INSERT INTO Tablajeria_PolizasContables (
                    PolizaID, OrdenID, TipoPoliza, NumeroPoliza,
                    FechaPoliza, Concepto, MontoTotal, UsuarioID
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                poliza_id, orden_id, TipoPoliza.PRODUCCION.value,
                numero_poliza, fecha_poliza, concepto, monto_total, usuario_id
            ))
            
            # Crear asientos
            asientos = []
            linea = 1
            
            # 1. Cargo: Almacén Productos Terminados
            costo_productos_dec = self._decimal_money(totales_poliza.get('CostoProductos'))
            costo_merma_dec = self._decimal_money(totales_poliza.get('CostoMerma'))
            monto_total_dec = self._decimal_money(monto_total)
            if costo_productos_dec == 0 and costo_merma_dec == 0:
                costo_productos_dec = monto_total_dec
            if self._decimal_money(costo_productos_dec + costo_merma_dec) != monto_total_dec:
                costo_productos_dec = monto_total_dec - costo_merma_dec
            costo_productos = float(costo_productos_dec)
            asiento_id = str(uuid.uuid4())
            cursor.execute("""
                INSERT INTO Tablajeria_PolizasDetalle (
                    AsientoID, PolizaID, NumeroLinea,
                    CuentaContable, NombreCuenta, Concepto,
                    Debe, Haber, Referencia
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                asiento_id, poliza_id, linea,
                config.cuenta_almacen_productos, "Almacén Productos Terminados",
                f"Entrada producción {costeo['FolioOrden']}",
                costo_productos, 0, costeo['FolioOrden']
            ))
            asientos.append({
                "linea": linea, "cuenta": config.cuenta_almacen_productos,
                "debe": costo_productos, "haber": 0
            })
            linea += 1
            
            # 2. Cargo: Merma (si hay)
            if costo_merma_dec > 0:
                costo_merma = float(costo_merma_dec)
                asiento_id = str(uuid.uuid4())
                cursor.execute("""
                    INSERT INTO Tablajeria_PolizasDetalle (
                        AsientoID, PolizaID, NumeroLinea,
                        CuentaContable, NombreCuenta, Concepto,
                        Debe, Haber, Referencia
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """, (
                    asiento_id, poliza_id, linea,
                    config.cuenta_merma_operativa, "Merma Operativa",
                    f"Merma tablaje {costeo['FolioOrden']}",
                    costo_merma, 0, costeo['FolioOrden']
                ))
                asientos.append({
                    "linea": linea, "cuenta": config.cuenta_merma_operativa,
                    "debe": costo_merma, "haber": 0
                })
                linea += 1
            
            # 3. Abono: Almacén Materia Prima
            asiento_id = str(uuid.uuid4())
            cursor.execute("""
                INSERT INTO Tablajeria_PolizasDetalle (
                    AsientoID, PolizaID, NumeroLinea,
                    CuentaContable, NombreCuenta, Concepto,
                    Debe, Haber, Referencia
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                asiento_id, poliza_id, linea,
                config.cuenta_almacen_insumos, "Almacén Materia Prima",
                f"Salida insumo {costeo['InsumoBaseNombre']}",
                0, monto_total, costeo['FolioOrden']
            ))
            asientos.append({
                "linea": linea, "cuenta": config.cuenta_almacen_insumos,
                "debe": 0, "haber": monto_total
            })

            self._validar_balance_asientos(asientos)
            
            conn.commit()
            
            logger.info(f"[FASE6] Póliza generada: {numero_poliza}")
            
            return {
                "poliza_id": poliza_id,
                "numero_poliza": numero_poliza,
                "tipo": TipoPoliza.PRODUCCION.value,
                "fecha": str(fecha_poliza),
                "concepto": concepto,
                "monto_total": monto_total,
                "asientos": asientos,
                "estatus": EstatusPoliza.PENDIENTE.value
            }
            
        except Exception as e:
            conn.rollback()
            logger.error(f"[FASE6] Error generando póliza: {e}")
            raise
        finally:
            conn.close()
    
    # =========================================================================
    # PROCESO COMPLETO AL CERRAR ORDEN
    # =========================================================================
    
    def procesar_cierre_completo(
        self,
        orden_id: str,
        costo_unitario_insumo: Decimal = None,
        costos_adicionales: Dict[str, Decimal] = None,
        usuario_id: str = None,
        conn=None,
    ) -> Dict[str, Any]:
        """Cierre atómico: costo de la existencia canónica y después movimiento.
        No genera pólizas locales. Si falla un paso, toda la transacción se revierte.
        """
        owns_connection = conn is None
        conn = conn or self._get_connection()
        try:
            cursor = conn.cursor(as_dict=True)
            cursor.execute("SET XACT_ABORT ON")
            cursor.execute("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE")
            cursor.execute("""
                SELECT OrdenID, UnidadNegocioID, SucursalID, AlmacenOrigenID,
                       InsumoBaseCodigo, CantidadBaseReal, EstatusOrden
                FROM dbo.Operaciones_Tablaje_Ordenes WITH (UPDLOCK, HOLDLOCK)
                WHERE OrdenID=%s AND Activo=1
            """, (orden_id,))
            orden = cursor.fetchone()
            if not orden or orden['EstatusOrden'] != 'CERRADA':
                raise ValueError('ORDEN_CERRADA_AUTORIZADA_REQUERIDA')
            if not orden.get('UnidadNegocioID') or not orden.get('AlmacenOrigenID'):
                raise ValueError('UNIDAD_Y_ALMACEN_CANONICOS_REQUERIDOS')
            cantidad = Decimal(str(orden['CantidadBaseReal'] or 0))
            if cantidad <= 0:
                raise ValueError('CANTIDAD_BASE_INVALIDA')
            cursor.execute("""
                SELECT server_id, system_type FROM dbo.Unidades_Negocio
                WHERE id=%s AND ISNULL(activo,1)=1
            """, (str(orden['UnidadNegocioID']),))
            unidades = cursor.fetchall()
            if len(unidades) != 1:
                raise ValueError('UNIDAD_CANONICA_NO_RESUELTA')
            unidad = unidades[0]
            codigo = orden['InsumoBaseCodigo']
            cursor.execute("""
                SELECT ProductoID FROM dbo.Producto_Catalogo
                WHERE CodigoProducto=%s AND Activo=1
                UNION
                SELECT ProductoID FROM dbo.Producto_MapeoOrigen
                WHERE ServerID=%s AND UPPER(SystemType)=UPPER(%s)
                  AND CodigoFuente=%s AND Activo=1
            """, (codigo, str(unidad['server_id']), unidad['system_type'], codigo))
            productos = {int(r['ProductoID']) for r in cursor.fetchall() if r['ProductoID'] is not None}
            if len(productos) != 1:
                raise ValueError('INSUMO_BASE_NO_RESUELTO')
            cursor.execute("""
                SELECT ExistenciaActual, CostoPromedio
                FROM dbo.Inventario_Existencias WITH (UPDLOCK, HOLDLOCK)
                WHERE SucursalID=%s AND AlmacenID=%s AND ProductoID=%s
                  AND PresentacionProductoID IS NULL
            """, (int(orden['SucursalID']), int(orden['AlmacenOrigenID']), next(iter(productos))))
            existencias = cursor.fetchall()
            if len(existencias) != 1:
                raise ValueError('EXISTENCIA_BASE_NO_UNICA')
            saldo = Decimal(str(existencias[0]['ExistenciaActual'] or 0))
            costo_sql = Decimal(str(existencias[0]['CostoPromedio'] or 0))
            if saldo < cantidad or costo_sql < 0:
                raise ValueError('SALDO_O_COSTO_BASE_INVALIDO')
            if costo_unitario_insumo is not None:
                if abs(Decimal(str(costo_unitario_insumo)) - costo_sql) > Decimal('0.000001'):
                    raise ValueError('COSTO_BASE_NO_CONCILIA_SQL')
            cursor.execute("""
                SELECT CosteoID FROM dbo.Tablajeria_CosteoProduccion WITH (UPDLOCK, HOLDLOCK)
                WHERE OrdenID=%s
            """, (orden_id,))
            if cursor.fetchall():
                raise ValueError('COSTEO_HISTORICO_SIN_CONCILIAR')
            costeo = self.calcular_costeo_orden(
                orden_id, costo_sql, costos_adicionales, usuario_id, conn=conn
            )
            inventario = self.afectar_inventario_orden(orden_id, usuario_id, conn=conn)
            if not inventario or inventario.get('idempotente'):
                raise ValueError('INVENTARIO_CIERRE_NO_NUEVO')
            if owns_connection:
                conn.commit()
            return {
                'exito': True,
                'orden_id': orden_id,
                'costeo': costeo,
                'inventario': inventario,
                'poliza': {'estado': 'PENDIENTE_CANONICA'},
                'errores': [],
                'atomicidad': 'UNA_TRANSACCION_SQL',
            }
        except Exception:
            if owns_connection:
                conn.rollback()
            raise
        finally:
            if owns_connection:
                conn.close()


# Factory function
def get_tablajeria_fase6_service(db_config: Dict = None) -> TablajeriaFase6Service:
    """Obtiene instancia del servicio Fase 6."""
    return TablajeriaFase6Service(db_config)
