"""Pruebas de aislamiento multiempresa fail-closed — MASTER_DATA G3B (corporate_filters/router.py)."""
from __future__ import annotations

import pytest


def _sample_catalogs():
    return {
        "empresas": [
            {"id": "1", "nombre": "ORIGEN", "codigo": "ORIGEN", "id_empresa": "1", "metadata": {}},
            {"id": "5", "nombre": "130 MID", "codigo": "130MID", "id_empresa": "5", "metadata": {}},
        ],
        "unidades_negocio": [
            {
                "id": "u-mpro-1",
                "nombre": "ORIGEN",
                "codigo": "ORIGEN",
                "id_empresa": "1",
                "id_sucursal": "1",
                "tipo": "MPRO",
                "metadata": {"server_id": "srv-mpro-1", "tipo": "MPRO"},
            },
            {
                "id": "u-sr-5",
                "nombre": "130° MERIDA",
                "codigo": "130MID",
                "id_empresa": "5",
                "id_sucursal": "5",
                "tipo": "SoftRestaurant",
                "metadata": {"server_id": "srv-sr-5", "tipo": "SoftRestaurant"},
            },
            # Registro huérfano (sin EmpresaID) -> PENDIENTE_HOMOLOGACION
            {
                "id": "u-orphan",
                "nombre": "UNIDAD HUERFANA",
                "codigo": "ORPHAN",
                "id_empresa": None,
                "id_sucursal": None,
                "tipo": "MPRO",
                "metadata": {"server_id": "srv-orphan"},
            },
        ],
        "sucursales": [
            {"id": "1", "nombre": "ORIGEN", "codigo": "ORIGEN", "id_empresa": "1", "metadata": {}},
            {"id": "5", "nombre": "130 MERIDA", "codigo": "130_MERIDA", "id_empresa": "5", "metadata": {}},
            # Sucursal huérfana (id_empresa=None) -> PENDIENTE_HOMOLOGACION
            {"id": "99", "nombre": "SUC HUERFANA", "codigo": "SUC_99", "id_empresa": None, "metadata": {}},
        ],
        "almacenes": [
            {"id": "10", "nombre": "ALM ORIGEN", "id_empresa": "1", "id_sucursal": "1", "metadata": {}},
            {"id": "50", "nombre": "ALM MERIDA", "id_empresa": "5", "id_sucursal": "5", "metadata": {}},
            # Almacén sin sucursal pero con empresa 1 -> excluido al filtrar por sucursal específica
            {"id": "11", "nombre": "ALM SIN SUC", "id_empresa": "1", "id_sucursal": None, "metadata": {}},
            # Almacén huérfano sin empresa -> PENDIENTE_HOMOLOGACION
            {"id": "999", "nombre": "ALM HUERFANO", "id_empresa": None, "id_sucursal": "1", "metadata": {}},
        ],
        "centros_costo": [
            {"id": "cc-1", "nombre": "CC Origen", "id_empresa": "1", "metadata": {}},
            {"id": "cc-5", "nombre": "CC Merida", "id_empresa": "5", "metadata": {}},
            # Catálogo global explícitamente autorizado
            {"id": "cc-corp", "nombre": "Corporativo Global", "id_empresa": None, "es_global": True, "metadata": {"alcance_catalogo": "GLOBAL_AUTORIZADO"}},
            # Centro de costo huérfano sin marca global -> PENDIENTE_HOMOLOGACION
            {"id": "cc-orphan", "nombre": "CC Sin Empresa", "id_empresa": None, "metadata": {}},
        ],
        "proyectos": [
            {"id": "pr-1", "nombre": "Proy Origen", "id_empresa": "1", "metadata": {}},
            {"id": "pr-5", "nombre": "Proy Merida", "id_empresa": "5", "metadata": {}},
            {"id": "pr-orphan", "nombre": "Proy Sin Empresa", "id_empresa": None, "metadata": {}},
        ],
        "servidores": [
            {"id": "srv-mpro-1", "nombre": "MPRO CENTRAL", "tipo": "MPRO", "id_empresa": None, "metadata": {"tipo": "MPRO"}},
            {"id": "srv-sr-5", "nombre": "SR MERIDA", "tipo": "SoftRestaurant", "id_empresa": None, "metadata": {"tipo": "SoftRestaurant"}},
            {"id": "srv-other", "nombre": "SR OTRO", "tipo": "SoftRestaurant", "id_empresa": "9", "metadata": {"tipo": "SoftRestaurant"}},
        ],
        "periodos": [
            {"id": "hoy", "nombre": "Hoy", "codigo": "HOY", "id_empresa": None, "metadata": {}},
            {"id": "mes_actual", "nombre": "Mes actual", "codigo": "MES", "id_empresa": None, "metadata": {}},
        ],
        "versiones_sistemas": [
            {"id": "v-mpro", "nombre": "MPRO v10", "codigo": "MPRO", "id_empresa": None, "metadata": {}},
            {"id": "v-sr", "nombre": "SR 11", "codigo": "SOFTRESTAURANT_PRO", "id_empresa": None, "metadata": {}},
        ],
    }


# ---------------------------------------------------------------------------
# 1. Empresa A no visualiza registros de Empresa B
# ---------------------------------------------------------------------------

def test_g3b_empresa_a_no_visualiza_registros_de_empresa_b():
    from modules.corporate_filters import router as cf_router

    filtered = cf_router._apply_dependent_filters(_sample_catalogs(), {"empresas": "1"})

    assert [u["id"] for u in filtered["unidades_negocio"]] == ["u-mpro-1"]
    assert [s["id"] for s in filtered["sucursales"]] == ["1"]
    assert [a["id"] for a in filtered["almacenes"]] == ["10", "11"]
    assert [c["id"] for c in filtered["centros_costo"]] == ["cc-1", "cc-corp"]
    assert [p["id"] for p in filtered["proyectos"]] == ["pr-1"]
    assert "u-sr-5" not in [u["id"] for u in filtered["unidades_negocio"]]
    assert "5" not in [s["id"] for s in filtered["sucursales"]]
    assert "50" not in [a["id"] for a in filtered["almacenes"]]


# ---------------------------------------------------------------------------
# 2. Registros huérfanos NO aparecen operativamente (fail-closed)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_g3b_registros_huerfanos_no_aparecen_operativamente(monkeypatch):
    from modules.corporate_filters import router as cf_router

    sample = _sample_catalogs()
    monkeypatch.setattr(cf_router, "get_empresas", lambda: sample["empresas"])
    monkeypatch.setattr(cf_router, "get_unidades_negocio", lambda: sample["unidades_negocio"])
    monkeypatch.setattr(cf_router, "get_servidores", lambda: sample["servidores"])
    monkeypatch.setattr(cf_router, "get_sucursales", lambda: sample["sucursales"])
    monkeypatch.setattr(cf_router, "get_almacenes", lambda: sample["almacenes"])
    monkeypatch.setattr(cf_router, "get_vendedores", lambda: [])
    monkeypatch.setattr(cf_router, "get_productos", lambda: [])
    monkeypatch.setattr(cf_router, "get_proveedores", lambda: [])
    monkeypatch.setattr(cf_router, "get_centros_costo", lambda: sample["centros_costo"])
    monkeypatch.setattr(cf_router, "get_proyectos", lambda: sample["proyectos"])
    monkeypatch.setattr(cf_router, "get_periodos", lambda: sample["periodos"])
    monkeypatch.setattr(cf_router, "get_versiones_sistemas", lambda: sample["versiones_sistemas"])

    boot = await cf_router.bootstrap("global")
    assert boot["success"] is True
    # Huérfanos excluidos operativamente en bootstrap y contabilizados en status.homologacion_pendiente
    assert "u-orphan" not in [u["id"] for u in boot["filters"]["unidades_negocio"]]
    assert "99" not in [s["id"] for s in boot["filters"]["sucursales"]]
    assert "999" not in [a["id"] for a in boot["filters"]["almacenes"]]
    assert "cc-orphan" not in [c["id"] for c in boot["filters"]["centros_costo"]]
    assert "pr-orphan" not in [p["id"] for p in boot["filters"]["proyectos"]]
    pend = boot["status"]["homologacion_pendiente"]
    assert pend["unidades_negocio"] == 1
    assert pend["sucursales"] == 1
    assert pend["almacenes"] == 1
    assert pend["centros_costo"] == 1
    assert pend["proyectos"] == 1

    # Al filtrar por sucursal, almacén sin sucursal (id_sucursal=None) tampoco pasa (fail-closed)
    res_suc = await cf_router.resolve({"selected": {"empresas": "1", "sucursales": "1"}, "requested_filters": ["almacenes"]})
    assert [a["id"] for a in res_suc["filters"]["almacenes"]] == ["10"]

    # Al filtrar por unidad inexistente/sin sucursal, sucursales y almacenes fallan cerrado ([])
    res_bad_uni = await cf_router.resolve(
        {"selected": {"empresas": "1", "unidades_negocio": "u-inexistente"}, "requested_filters": ["sucursales", "almacenes"]}
    )
    assert res_bad_uni["filters"]["sucursales"] == []
    assert res_bad_uni["filters"]["almacenes"] == []


# ---------------------------------------------------------------------------
# 3. Catálogos globales autorizados continúan funcionando
# ---------------------------------------------------------------------------

def test_g3b_catalogos_globales_autorizados_funcionan():
    from modules.corporate_filters import router as cf_router

    filtered = cf_router._apply_dependent_filters(_sample_catalogs(), {"empresas": "5"})
    assert [p["id"] for p in filtered["periodos"]] == ["hoy", "mes_actual"]
    assert [v["id"] for v in filtered["versiones_sistemas"]] == ["v-mpro", "v-sr"]
    assert all(p["metadata"]["alcance_catalogo"] == cf_router.SCOPE_GLOBAL_AUTORIZADO for p in filtered["periodos"])
    assert "cc-corp" in [c["id"] for c in filtered["centros_costo"]]
    assert "cc-orphan" not in [c["id"] for c in filtered["centros_costo"]]


# ---------------------------------------------------------------------------
# 4. Errores SQL nunca amplían el acceso (fail-closed)
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_g3b_errores_sql_no_amplian_acceso(monkeypatch):
    from modules.corporate_filters import router as cf_router

    # Error SQL dentro de get_unidades_negocio NO hace fallback permisivo sin EmpresaID
    monkeypatch.setattr(cf_router, "table_exists", lambda t: t == "Unidades_Negocio")
    monkeypatch.setattr(cf_router, "sql_query", lambda sql: (_ for _ in ()).throw(RuntimeError("SQL timeout simulado")))

    with pytest.raises(RuntimeError, match="SQL timeout simulado"):
        cf_router.get_unidades_negocio()

    # En bootstrap y resolve, un error SQL devuelve success=False y listas vacías (cero fuga de acceso)
    monkeypatch.setattr(cf_router, "get_empresas", lambda: _sample_catalogs()["empresas"])
    res = await cf_router.resolve({"selected": {"empresas": "1"}, "requested_filters": ["unidades_negocio", "sucursales", "almacenes"]})
    assert res["success"] is False
    assert res["status"]["status"] == "SYNC_ERROR"
    assert res["filters"]["unidades_negocio"] == []
    assert res["filters"]["sucursales"] == []
    assert res["filters"]["almacenes"] == []


# ---------------------------------------------------------------------------
# 5. Selectores de empresas continúan funcionando
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_g3b_selectores_de_empresas_continuan_funcionando(monkeypatch):
    from modules.corporate_filters import router as cf_router

    sample = _sample_catalogs()
    monkeypatch.setattr(cf_router, "get_empresas", lambda: sample["empresas"])
    monkeypatch.setattr(cf_router, "get_unidades_negocio", lambda: sample["unidades_negocio"])
    monkeypatch.setattr(cf_router, "get_servidores", lambda: sample["servidores"])
    monkeypatch.setattr(cf_router, "get_sucursales", lambda: sample["sucursales"])
    monkeypatch.setattr(cf_router, "get_almacenes", lambda: sample["almacenes"])
    monkeypatch.setattr(cf_router, "get_vendedores", lambda: [])
    monkeypatch.setattr(cf_router, "get_productos", lambda: [])
    monkeypatch.setattr(cf_router, "get_proveedores", lambda: [])
    monkeypatch.setattr(cf_router, "get_centros_costo", lambda: sample["centros_costo"])
    monkeypatch.setattr(cf_router, "get_proyectos", lambda: sample["proyectos"])
    monkeypatch.setattr(cf_router, "get_periodos", lambda: sample["periodos"])
    monkeypatch.setattr(cf_router, "get_versiones_sistemas", lambda: sample["versiones_sistemas"])

    res = await cf_router.resolve({"selected": {"empresas": "5"}, "requested_filters": ["empresas", "unidades_negocio"]})
    assert res["success"] is True
    assert [e["id"] for e in res["filters"]["empresas"]] == ["1", "5"]
    assert [u["id"] for u in res["filters"]["unidades_negocio"]] == ["u-sr-5"]


# ---------------------------------------------------------------------------
# 6. No regresión en servidores MPro y SoftRestaurant
# ---------------------------------------------------------------------------

def test_g3b_no_regresion_servidores_mpro_y_softrestaurant():
    from modules.corporate_filters import router as cf_router

    # Empresa 1 (MPRO) ve su servidor MPRO y no el de SoftRestaurant ni de otra empresa
    f_mpro = cf_router._apply_dependent_filters(_sample_catalogs(), {"empresas": "1"})
    assert [s["id"] for s in f_mpro["servidores"]] == ["srv-mpro-1"]
    assert f_mpro["servidores"][0]["tipo"] == "MPRO"

    # Empresa 5 (SoftRestaurant) ve su servidor SoftRestaurant y no el MPRO ni el de otra empresa
    f_sr = cf_router._apply_dependent_filters(_sample_catalogs(), {"empresas": "5"})
    assert [s["id"] for s in f_sr["servidores"]] == ["srv-sr-5"]
    assert f_sr["servidores"][0]["tipo"] == "SoftRestaurant"

    # Sin selección de empresa, ambos servidores activos MPro y SoftRestaurant siguen disponibles
    f_all = cf_router._apply_dependent_filters(_sample_catalogs(), {})
    assert {"srv-mpro-1", "srv-sr-5"}.issubset({s["id"] for s in f_all["servidores"]})
