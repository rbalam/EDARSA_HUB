import pytest
from fastapi import HTTPException
from pathlib import Path


def test_catalogos_uses_canonical_sistema_empresas_without_global_cat_empresas_duplication():
    from modules.catalogos.schemas import DOMINIOS_CATALOGOS, ESTRUCTURA_TABLAS
    from modules.catalogos.repository import DDL_TABLAS_NUEVAS

    generales_tablas = [c["tabla"] for c in DOMINIOS_CATALOGOS["generales"]["catalogos"]]
    assert "Sistema_Empresas" in generales_tablas
    assert "Sistema_Sucursales" in generales_tablas
    assert "Global_Cat_Empresas" not in generales_tablas

    inventarios_tablas = [c["tabla"] for c in DOMINIOS_CATALOGOS["inventarios"]["catalogos"]]
    assert "Inventario_Almacenes" in inventarios_tablas

    finanzas_tablas = [c["tabla"] for c in DOMINIOS_CATALOGOS["finanzas"]["catalogos"]]
    for sat_tbl in ("Global_Cat_FormaPagoSAT", "Global_Cat_MetodoPagoSAT", "Global_Cat_UsoCFDI", "Global_Cat_RegimenFiscal"):
        assert sat_tbl in finanzas_tablas

    assert "Sistema_Empresas" in ESTRUCTURA_TABLAS
    assert "Sistema_Sucursales" in ESTRUCTURA_TABLAS
    assert "Inventario_Almacenes" in ESTRUCTURA_TABLAS
    assert "CREATE TABLE Global_Cat_Empresas" not in DDL_TABLAS_NUEVAS


@pytest.mark.asyncio
async def test_catalogos_verificar_tablas_requires_admin():
    from modules.catalogos import routes as cat_routes

    with pytest.raises(HTTPException) as exc:
        await cat_routes.verificar_tablas_nuevas(
            current_user={"email": "visor@edarsa.com", "role": "VISOR"}
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_catalogos_listar_redirects_legacy_global_cat_empresas_and_handles_missing_table(monkeypatch):
    from modules.catalogos import repository as cat_repo

    executed = []

    async def fake_conn(_db):
        return {"host": "x", "port": 1433, "database": "EDARSAHUB", "username": "u", "password": "p"}

    def fake_exec(_srv, q):
        executed.append(q)
        if "Global_Cat_UsoCFDI" in q:
            raise RuntimeError("Invalid object name 'Global_Cat_UsoCFDI'")
        return [{"EmpresaID": 1, "CodigoEmpresa": "ORIGEN", "NombreEmpresa": "ORIGEN"}]

    monkeypatch.setattr(cat_repo, "get_edarsa_hub_connection", fake_conn)
    monkeypatch.setattr(cat_repo, "execute_edarsa_query", fake_exec)

    rows = await cat_repo.listar_registros_catalogo(None, "Global_Cat_Empresas")
    assert len(rows) == 1
    assert "FROM Sistema_Empresas" in executed[0]

    missing_rows = await cat_repo.listar_registros_catalogo(None, "Global_Cat_UsoCFDI")
    assert missing_rows == []


@pytest.mark.asyncio
async def test_estructura_service_isolates_unidades_per_empresa(monkeypatch):
    from modules.sistema.estructura_service import EstructuraService

    svc = EstructuraService(None)

    def fake_sql_rows(sql, params=()):
        if "FROM dbo.Sistema_Empresas" in sql:
            return [
                {"EmpresaID": 1, "CodigoEmpresa": "E1", "NombreEmpresa": "Empresa 1", "NombreComercial": "Emp 1"},
                {"EmpresaID": 2, "CodigoEmpresa": "E2", "NombreEmpresa": "Empresa 2", "NombreComercial": "Emp 2"},
            ]
        if "FROM dbo.Unidades_Negocio" in sql:
            return [
                {"id": "u-1", "codigo": "U1", "nombre": "Unidad 1", "server_id": "s-1", "sucursal_origen_id": "001", "system_type": "MPRO", "activo": 1, "orden": 1},
                {"id": "u-2", "codigo": "U2", "nombre": "Unidad 2", "server_id": "s-2", "sucursal_origen_id": None, "system_type": "SoftRestaurant", "activo": 1, "orden": 2},
            ]
        return [
            {"SucursalID": 10, "CodigoSucursal": "S1", "NombreSucursal": "Suc 1", "EmpresaID": 1, "MongoUUID": None, "UnidadNegocioPK": "u-1"},
            {"SucursalID": 20, "CodigoSucursal": "S2", "NombreSucursal": "Suc 2", "EmpresaID": 2, "MongoUUID": None, "UnidadNegocioPK": "u-2"},
        ]

    monkeypatch.setattr(svc, "_sql_rows", fake_sql_rows)
    res = await svc.get_estructura_organizacional()
    by_emp = {e["id"]: [u["id"] for u in e["unidades_negocio"]] for e in res["empresas"]}
    assert by_emp[1] == ["u-1"]
    assert by_emp[2] == ["u-2"]


def test_almacenes_listing_and_sync_use_canonical_sql_without_mongo():
    repo_src = (
        Path(__file__).resolve().parents[1]
        / "modules" / "configuracion" / "repositories" / "config_asignaciones_repository.py"
    ).read_text(encoding="utf-8")
    assert "Sistema_SucursalServidorMapeo" in repo_src
    assert "Compras_Inventarios_Fisicos_Sync" not in repo_src

    sync_src = (
        Path(__file__).resolve().parents[1]
        / "modules" / "configuracion" / "services" / "almacenes_sync_service.py"
    ).read_text(encoding="utf-8")
    assert "db.almacenes_catalogo" not in sync_src
    assert "dbo.Inventario_Almacenes" in sync_src

    routes_src = (
        Path(__file__).resolve().parents[1]
        / "modules" / "configuracion" / "routes" / "config_asignaciones_routes.py"
    ).read_text(encoding="utf-8")
    assert "unidad_negocio_id=unidad_negocio_pk" in routes_src
