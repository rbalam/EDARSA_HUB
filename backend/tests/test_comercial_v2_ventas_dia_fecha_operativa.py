import os

os.environ.setdefault("EDARSAHUB_SQL_HOST", "localhost")
os.environ.setdefault("EDARSAHUB_SQL_DATABASE", "EDARSAHUB")
os.environ.setdefault("EDARSAHUB_SQL_USER", "test")
os.environ.setdefault("EDARSAHUB_SQL_PASSWORD", "test")
os.environ.setdefault(
    "JWT_SECRET",
    "test-only-secret-not-for-production",
)

import asyncio
from datetime import date
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from modules.comercial_v2 import routes


def _comparativos_vacios():
    return {
        "dia_anterior": {
            "ventas": 0,
            "pax": 0,
            "cheques": 0,
        },
        "dia_anio_ant": {
            "ventas": 0,
            "pax": 0,
            "cheques": 0,
        },
    }


def _fila(unidad: str, fecha_operacion: date):
    return {
        "unidad_negocio_pk": unidad,
        "unidad_negocio_codigo": unidad,
        "unidad_negocio_id": unidad,
        "unidad_negocio_nombre": unidad,
        "fecha_operacion": fecha_operacion,
        "server_id": f"SERVER-{unidad}",
        "sistema_origen": "TEST",
        "ventas_abiertas": 100,
        "tickets_abiertos": 1,
        "pax_abiertos": 2,
        "ventas_cerradas_dia": 200,
        "tickets_cerrados_dia": 2,
        "pax_cerrados_dia": 3,
        "total_estimado_dia": 300,
        "snapshot_timestamp": None,
        "fuente_original": "TEST_SQL",
        "sync_run_id": "TEST-RUN",
    }


def test_scope_vacio_falla_cerrado_antes_de_consultar_repositorio():
    with pytest.raises(HTTPException) as exc_info:
        routes._require_unidades_permitidas([])

    assert exc_info.value.status_code == 403


def test_scope_explicito_se_conserva_para_filtrar_repositorio():
    unidades = ["130QRO"]

    assert routes._require_unidades_permitidas(unidades) is unidades


def test_repositorio_no_consulta_cuando_scope_es_vacio():
    assert routes.get_unidades_disponibles([]) == []
    assert routes.get_sync_status([], limit=50) == []
    assert routes.get_last_sync_by_unidad([]) == []


def test_ventas_dia_conserva_fecha_operativa_por_unidad(
    monkeypatch,
):
    async def unidades_permitidas(_current_user):
        return ["U1", "U2", "U3"]

    fechas_motor = {
        "U1": date(2026, 7, 12),
        "U2": date(2026, 7, 11),
    }

    def fecha_operacion_now(unidad):
        if unidad == "U3":
            raise RuntimeError("motor operativo no disponible")

        return fechas_motor[unidad]

    def ultimas_fechas_sql(unidades):
        assert unidades == ["U1", "U2", "U3"]
        return {
            "U3": date(2026, 7, 10),
        }

    llamadas_consulta = []

    def ventas_dia(fecha_operacion, unidades):
        llamadas_consulta.append(
            (fecha_operacion, tuple(unidades))
        )

        return [
            _fila(unidad, fecha_operacion)
            for unidad in unidades
        ]

    llamadas_comparativos = []

    def comparativos(unidad, fecha_operacion):
        llamadas_comparativos.append(
            (unidad, fecha_operacion)
        )
        return _comparativos_vacios()

    monkeypatch.setattr(
        routes,
        "get_unidades_permitidas_v2",
        unidades_permitidas,
    )
    monkeypatch.setattr(
        routes,
        "get_ultimas_fechas_operacion_abiertas",
        ultimas_fechas_sql,
    )
    monkeypatch.setattr(
        routes,
        "get_ventas_dia_abiertas",
        ventas_dia,
    )
    monkeypatch.setattr(
        routes,
        "get_comparativos_diarios",
        comparativos,
    )
    monkeypatch.setattr(
        routes,
        "_resolver_unidad_codigo_runtime",
        lambda unidad: unidad,
    )

    from core.utils import operational_window

    monkeypatch.setattr(
        operational_window,
        "get_operational_window",
        lambda unidad: SimpleNamespace(
            fecha_operacion=fecha_operacion_now(unidad),
            metodo_fecha_operacion="TURNO_ACTIVO",
            alertas=[],
        ),
    )

    response = asyncio.run(
        routes.comercial_v2_ventas_dia(
            fecha=None,
            current_user={"id": "TEST"},
        )
    )

    assert response.fecha == "2026-07-12"
    assert response.data["fecha_operacion"] == "2026-07-12"

    assert response.data["fechas_operacion"] == [
        "2026-07-10",
        "2026-07-11",
        "2026-07-12",
    ]

    assert response.data["fecha_operacion_multiple"] is True

    fechas_por_unidad = {
        fila["unidad_negocio_codigo"]: fila["fecha_operacion"]
        for fila in response.data["por_unidad"]
    }

    assert fechas_por_unidad == {
        "U1": "2026-07-12",
        "U2": "2026-07-11",
        "U3": "2026-07-10",
    }

    assert set(llamadas_comparativos) == {
        ("U1", date(2026, 7, 12)),
        ("U2", date(2026, 7, 11)),
        ("U3", date(2026, 7, 10)),
    }

    assert set(llamadas_consulta) == {
        (date(2026, 7, 12), ("U1",)),
        (date(2026, 7, 11), ("U2",)),
        (date(2026, 7, 10), ("U3",)),
    }


def test_ventas_dia_sin_fecha_canonica_ni_sql_devuelve_503(
    monkeypatch,
):
    async def unidades_permitidas(_current_user):
        return ["U404"]

    def fecha_operacion_now(_unidad):
        raise RuntimeError("motor operativo no disponible")

    monkeypatch.setattr(
        routes,
        "get_unidades_permitidas_v2",
        unidades_permitidas,
    )
    monkeypatch.setattr(
        routes,
        "get_ultimas_fechas_operacion_abiertas",
        lambda _unidades: {},
    )
    monkeypatch.setattr(
        routes,
        "_resolver_unidad_codigo_runtime",
        lambda unidad: unidad,
    )

    from core.utils import operational_window

    monkeypatch.setattr(
        operational_window,
        "get_operational_window",
        lambda unidad: SimpleNamespace(
            fecha_operacion=fecha_operacion_now(unidad),
            metodo_fecha_operacion="TURNO_ACTIVO",
            alertas=[],
        ),
    )

    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(
            routes.comercial_v2_ventas_dia(
                fecha=None,
                current_user={"id": "TEST"},
            )
        )

    assert exc_info.value.status_code == 503

    assert (
        exc_info.value.detail["error"]
        == "FECHA_OPERACION_NO_DISPONIBLE"
    )

    assert exc_info.value.detail[
        "unidades_sin_fecha_operativa"
    ] == ["U404"]



def test_resolver_rechaza_ventana_default_y_reutiliza_fecha_sql(monkeypatch):
    from core.utils import operational_window

    monkeypatch.setattr(
        operational_window,
        "get_operational_window",
        lambda _unidad: SimpleNamespace(
            fecha_operacion=date(2026, 7, 12),
            metodo_fecha_operacion="FALLBACK_DIA_ACTUAL",
            alertas=["SIN_CONFIGURACION_TURNOS"],
        ),
    )
    monkeypatch.setattr(routes, "_resolver_unidad_codigo_runtime", lambda u: u)
    monkeypatch.setattr(
        routes,
        "get_ultimas_fechas_operacion_abiertas",
        lambda unidades: {"U1": date(2026, 7, 10)} if unidades == ["U1", "U2"] else {},
    )
    fechas, sin_fecha = routes._resolver_fechas_operativas_comercial(["U1", "U2"])
    assert fechas == {"U1": date(2026, 7, 10)}
    assert sin_fecha == ["U2"]


def test_resolver_no_lee_sql_si_ventanas_configuradas(monkeypatch):
    from core.utils import operational_window

    monkeypatch.setattr(
        operational_window,
        "get_operational_window",
        lambda unidad: SimpleNamespace(
            fecha_operacion={"U1": date(2026, 7, 12), "U2": date(2026, 7, 11)}[unidad],
            metodo_fecha_operacion="TURNO_ACTIVO",
            alertas=[],
        ),
    )

    def no_sql(_unidades):
        pytest.fail("No se debe consultar respaldo si todas las ventanas son validas")

    monkeypatch.setattr(routes, "get_ultimas_fechas_operacion_abiertas", no_sql)
    fechas, sin_fecha = routes._resolver_fechas_operativas_comercial(["U1", "U2"])
    assert fechas == {"U1": date(2026, 7, 12), "U2": date(2026, 7, 11)}
    assert sin_fecha == []


def test_dashboard_sin_fecha_para_una_unidad_no_devuelve_totales_parciales(monkeypatch):
    async def unidades_permitidas(_current_user):
        return ["U1", "U2"]

    monkeypatch.setattr(routes, "get_unidades_permitidas_v2", unidades_permitidas)
    from core.utils import operational_window

    def ventana(unidad):
        if unidad == "U2":
            raise RuntimeError("motor no disponible")
        return SimpleNamespace(
            fecha_operacion=date(2026, 7, 12),
            metodo_fecha_operacion="TURNO_ACTIVO",
            alertas=[],
        )

    monkeypatch.setattr(operational_window, "get_operational_window", ventana)
    monkeypatch.setattr(routes, "_resolver_unidad_codigo_runtime", lambda u: u)
    monkeypatch.setattr(routes, "get_ultimas_fechas_operacion_abiertas", lambda _u: {})

    def no_agregado(*args, **kwargs):
        pytest.fail("No se debe consultar agregados con una fecha operativa sin resolver")

    monkeypatch.setattr(routes, "get_kpis_diarios_agregados", no_agregado)
    monkeypatch.setattr(routes, "get_kpis_por_unidad", no_agregado)
    monkeypatch.setattr(routes, "get_ventas_dia_abiertas", no_agregado)
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(routes.comercial_v2_dashboard(
            fecha_inicio=date(2026, 7, 1),
            fecha_fin=date(2026, 7, 12),
            unidad_negocio_pk=None,
            meses=None,
            current_user={"id": "TEST"},
        ))
    assert exc_info.value.status_code == 503
    assert exc_info.value.detail["error"] == "FECHA_OPERACION_NO_DISPONIBLE"
    assert exc_info.value.detail["unidades_sin_fecha_operativa"] == ["U2"]


@pytest.mark.parametrize("meses,esperado", [
    ("1,3", [1, 3]),
    ("3,1,3", [1, 3]),
    (None, None),
])
def test_dashboard_overlay_respeta_meses_exactos(monkeypatch, meses, esperado):
    async def scope(_user):
        return ["U1", "U2", "U3"]

    fechas = {"U1": date(2026, 1, 31), "U2": date(2026, 2, 28), "U3": date(2026, 3, 1)}
    consultas = []
    cerradas = []

    monkeypatch.setattr(routes, "get_unidades_permitidas_v2", scope)
    monkeypatch.setattr(routes, "_resolver_fechas_operativas_comercial", lambda _u: (fechas, []))

    def agregado(*args, **kwargs):
        cerradas.append((args[3], kwargs["excluir_dia_operativo_actual"]))
        return {}

    def tarjetas(*args, **kwargs):
        cerradas.append((args[3], kwargs["excluir_dia_operativo_actual"]))
        return []

    class FinCaptura(Exception):
        pass

    def abiertas(fecha, unidades):
        consultas.append((fecha, unidades))
        return []

    def fin_captura(*args, **kwargs):
        raise FinCaptura()

    monkeypatch.setattr(routes, "get_kpis_diarios_agregados", agregado)
    monkeypatch.setattr(routes, "get_kpis_por_unidad", tarjetas)
    monkeypatch.setattr(routes, "get_ventas_dia_abiertas", abiertas)
    monkeypatch.setattr(routes, "_get_variaciones_comparativas", fin_captura)
    # El endpoint captura errores internos; detener antes de comparativos
    # para comprobar el alcance real de las lecturas, sin abrir conexiones.
    with pytest.raises((HTTPException, FinCaptura)):
        asyncio.run(routes.comercial_v2_dashboard(
            fecha_inicio=date(2026, 1, 1), fecha_fin=date(2026, 3, 31),
            unidad_negocio_pk=None, meses=meses, current_user={"id": "TEST"},
        ))
    assert cerradas == [(esperado, True), (esperado, True)]
    assert consultas == [
        (fecha, [unidad]) for unidad, fecha in fechas.items()
        if esperado is None or fecha.month in esperado
    ]


@pytest.mark.parametrize("meses", ["", "0", "13", "1,x", "1,,3"])
def test_dashboard_meses_invalidos_falla_cerrado(monkeypatch, meses):
    async def scope(_user):
        return ["U1"]

    monkeypatch.setattr(routes, "get_unidades_permitidas_v2", scope)
    def no_consulta(*args, **kwargs):
        pytest.fail("No consultar fechas ni ventas con meses invalidos")

    monkeypatch.setattr(routes, "_resolver_fechas_operativas_comercial", no_consulta)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(routes.comercial_v2_dashboard(
            fecha_inicio=date(2026, 1, 1), fecha_fin=date(2026, 3, 31),
            unidad_negocio_pk=None, meses=meses, current_user={"id": "TEST"},
        ))
    assert exc.value.status_code == 422
