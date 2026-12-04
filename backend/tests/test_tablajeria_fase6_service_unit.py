from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SERVICE = ROOT / "backend" / "modules" / "tablajeria" / "fase6_service.py"


def _source() -> str:
    return SERVICE.read_text(encoding="utf-8")


def test_fase6_idempotency_helpers_are_present_without_sql_runtime():
    text = _source()
    assert "def _fetch_existing_inventory_movements" in text
    assert "def _fetch_existing_costeo" in text
    assert "def _fetch_existing_poliza" in text
    assert "MovimientoInventarioGenerado" in text
    assert "idempotente" in text


def test_fase6_uses_canonical_merma_and_keeps_compatibility():
    text = _source()
    assert 'MERMA = "MERMA"' in text
    assert 'SALIDA_MERMA = "MERMA"' in text
    assert "MERMA_CON_COSTO_NO_CERO" in text
    assert "if line['TipoDerivado']=='MERMA':" in text


def test_fase6_poliza_has_balance_guard_and_no_hardcoded_merma_cost():
    text = _source()
    assert "def _validar_balance_asientos" in text
    assert "DEBE_HABER_DESCUADRADO" in text
    assert "costo_merma_dec" in text
    assert "* 10  # Estimado merma" not in text


def _cost_allocator():
    """Probar aritmética pura sin abrir conexión SQL ni usar credenciales."""
    import ast
    from decimal import Decimal
    tree = ast.parse(_source())
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == 'TablajeriaFase6Service')
    method = next(n for n in cls.body if isinstance(n, ast.FunctionDef) and n.name == '_asignar_costos_mixtos')
    method.decorator_list = []
    namespace = {'Decimal': Decimal}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])),str(SERVICE),'exec'),namespace)
    return namespace['_asignar_costos_mixtos']


def test_costeo_mixto_cero_fijo_proporcional_y_merma():
    from decimal import Decimal
    import json
    def d(kg,tipo,meta):
        return {'CantidadReal':Decimal(kg),'TipoDerivado':tipo,
                'ObservacionesPlantilla':json.dumps({'uat_scope_lonja_plantillas':meta})}
    datos = [d('4','PRINCIPAL',{'costo_fijo':True,'costo_fijo_unitario':'50','prorratea_costo':False}),
             d('3','SUBPRODUCTO',{'prorratea_costo':False}),
             d('2','PRINCIPAL',{'prorratea_costo':True}),
             d('1','MERMA',{'prorratea_costo':False})]
    result = _cost_allocator()(datos,Decimal('1000.00'))
    assert [x['modo_costo'] for x in result] == ['FIJO','CERO','PROPORCIONAL','CERO']
    assert [x['costo_asignado'] for x in result] == [Decimal('200.00'),Decimal('0.00'),Decimal('800.00'),Decimal('0.00')]
    assert sum(x['costo_asignado'] for x in result) == Decimal('1000.00')


def test_costeo_bloquea_excedente_fijo_o_costo_sin_receptor():
    from decimal import Decimal
    import pytest
    fixed = {'CantidadReal':Decimal('4'),'TipoDerivado':'PRINCIPAL',
             'ObservacionesPlantilla':'{"uat_scope_lonja_plantillas":{"costo_fijo":true,"costo_fijo_unitario":"50"}}'}
    with pytest.raises(ValueError,match='COSTO_SIN_DESTINO_PROPORCIONAL'):
        _cost_allocator()([fixed],Decimal('1000.00'))
    with pytest.raises(ValueError,match='COSTOS_FIJOS_SUPERAN_ORIGEN'):
        _cost_allocator()([fixed],Decimal('100.00'))


def test_costeo_redondeo_cierra_al_centavo():
    from decimal import Decimal
    rows=[{'CantidadReal':Decimal('1'),'TipoDerivado':'PRINCIPAL'} for _ in range(3)]
    assert [x['costo_asignado'] for x in _cost_allocator()(rows,Decimal('0.01'))] == [Decimal('0.00'),Decimal('0.00'),Decimal('0.01')]


def test_guard_cuadra_kg_y_reutiliza_metadatos_de_plantilla():
    assert 'BALANCE_KG_DESCUADRADO' in _source()
    assert 'BALANCE_COSTO_DESCUADRADO' in _source()
    assert 'LEFT JOIN Operaciones_Tablaje_PlantillasDetalle' in _source()


def test_fase6_writer_uses_single_canonical_inventory_ledger():
    src = _source()
    writer = src.split('    def afectar_inventario_orden(',1)[1].split('    # =========================================================================',1)[0]
    assert 'INSERT INTO dbo.Inventario_Movimientos' in writer
    assert 'INSERT INTO dbo.Inventario_MovimientosDetalle' in writer
    assert 'UPDATE dbo.Inventario_Existencias' in writer
    assert 'INSERT INTO Tablajeria_MovimientosInventario' not in writer
    assert 'BALANCE_KG_DESCUADRADO' in writer
    assert 'BALANCE_COSTOS_DESCUADRADO' in writer
    assert 'MOVIMIENTOS_LEGACY_SIN_CONCILIAR' in writer
    assert 'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE' in writer
    assert 'if owns_connection:' in writer
    assert 'conn.rollback()' in writer


def test_g2b_single_transaction_orchestrator_contract():
    src = _source()
    cost = src.split('    def calcular_costeo_orden(', 1)[1].split('    # =========================================================================', 1)[0]
    close = src.split('    def procesar_cierre_completo(', 1)[1].split('# Factory function', 1)[0]
    assert 'conn=None' in cost and 'owns_connection = conn is None' in cost
    assert 'if owns_connection:' in cost and 'conn.commit()' in cost
    assert 'SET TRANSACTION ISOLATION LEVEL SERIALIZABLE' in close
    assert 'COSTEO_HISTORICO_SIN_CONCILIAR' in close
    assert 'COSTO_BASE_NO_CONCILIA_SQL' in close
    assert close.index('self.calcular_costeo_orden(') < close.index('self.afectar_inventario_orden(')
    assert 'conn=conn' in close
    assert 'self.generar_poliza_produccion(' not in close
    assert 'PENDIENTE_CANONICA' in close


def test_g2b_rollback_blocks_partial_close_with_invalid_canonical_context():
    import ast
    from decimal import Decimal
    import pytest
    cls = next(x for x in ast.parse(_source()).body if isinstance(x, ast.ClassDef) and x.name == 'TablajeriaFase6Service')
    method = next(x for x in cls.body if isinstance(x, ast.FunctionDef) and x.name == 'procesar_cierre_completo')
    namespace = {'Decimal': Decimal, 'Dict': dict, 'Any': object}
    exec(compile(ast.fix_missing_locations(ast.Module(body=[method], type_ignores=[])), str(SERVICE), 'exec'), namespace)
    class FakeCursor:
        def execute(self, sql, params=None):
            pass
        def fetchone(self):
            return {'EstatusOrden':'CERRADA','UnidadNegocioID':None,'AlmacenOrigenID':None,'CantidadBaseReal':10}
    class FakeConnection:
        def __init__(self): self.commits=0; self.rollbacks=0; self.closes=0
        def cursor(self, as_dict=False): return FakeCursor()
        def commit(self): self.commits+=1
        def rollback(self): self.rollbacks+=1
        def close(self): self.closes+=1
    fake=FakeConnection()
    class FakeService:
        def _get_connection(self): return fake
    with pytest.raises(ValueError, match='UNIDAD_Y_ALMACEN_CANONICOS_REQUERIDOS'):
        namespace['procesar_cierre_completo'](FakeService(), 'order-id')
    assert fake.rollbacks == 1 and fake.commits == 0 and fake.closes == 1


def test_g2b_route_and_warehouse_controls():
    routes = (ROOT / 'backend/modules/tablajeria/routes.py').read_text(encoding='utf-8')
    orders = (ROOT / 'backend/modules/tablajeria/ordenes_service.py').read_text(encoding='utf-8')
    frontend = (ROOT / 'frontend/src/pages/tablajeria/OrdenesPage.jsx').read_text(encoding='utf-8')
    assert "require_permission('TABLAJERIA_CERRAR_ORDEN')" in routes
    assert "await validar_alcance_usuario(current_user" in routes
    assert 'CIERRE_ATOMICO_REVERTIDO' in routes and 'UTILICE_CIERRE_CANONICO_ATOMICO' in routes
    assert 'AUTORIZACION_Y_CIERRE_ATOMICO_PENDIENTE_DE_INTEGRACION' in routes
    assert 'AlmacenOrigenID, AlmacenDestinoID' in orders
    assert 'owns_connection = conn is None' in orders
    assert 'config-asignaciones/almacenes/' in frontend
    assert 'fecha_operacion_mexico: formCrear.fecha_operacion_mexico' in frontend
