"""Cajas V1: misma selección contextual para captura y registro; sin SQL."""
from unittest.mock import Mock

import pytest

from modules.finanzas.incidencias_caja_context import (
    AlcanceCaja, CajasContextError, MotivoCajaCatalogo, resolver_motivos_caja,
)
from modules.finanzas.incidencias_caja_contracts import IncidenciaCajaCreate
from modules.finanzas.incidencias_caja_access import AccesoCajaDenegado
from modules.finanzas.incidencias_caja_orchestration import (
    CatalogoCajaNoVerificable, ResolutoresCajaCanonicos,
    listar_motivos_caja_autenticada_v1, preparar_caja_autenticada_v1,
)

ALCANCE = AlcanceCaja("E1", "U1", "S1", 10, "MPRO", "SERV1")
USUARIO = {"UsuarioID": 10}


def motivo(codigo, origen, empresa=None, unidad=None, sucursal=None, sistema=None, activo=True):
    return MotivoCajaCatalogo(codigo, origen, sistema, empresa, unidad, sucursal, activo)


@pytest.fixture
def canonicos(monkeypatch):
    monkeypatch.setattr(
        "modules.finanzas.incidencias_caja_access.RBACSQLService.get_permission_scope_by_code",
        lambda *_: {"permitido": True},
    )
    return Mock(return_value=[("E1", "U1", "S1")])


def test_seleccion_compartida_filtra_contexto_y_prioriza_homologacion(canonicos):
    generico = motivo("BON", "general")
    especifico = motivo("BON", "001", "E1", "U1", "S1", "MPRO")
    otro = motivo("BON", "002", "E2", "U1", "S1", "MPRO")
    otro_sistema = motivo("BON", "003", "E1", "U1", "S1", "SOFTRESTAURANT")
    inactivo = motivo("BAJA", "004", activo=False)
    resolutores = ResolutoresCajaCanonicos(canonicos, lambda _: [generico, otro, otro_sistema, inactivo, especifico])
    opciones = listar_motivos_caja_autenticada_v1(
        usuario_autenticado=USUARIO, alcance_resuelto=ALCANCE, resolutores=resolutores,
    )
    assert opciones == (especifico,)
    solicitud = IncidenciaCajaCreate(
        tipo="BONIFICACION", motivo_codigo="BON", descripcion="Caso sintético",
        solicitud_idempotencia="test-0001",
    )
    registro = preparar_caja_autenticada_v1(
        usuario_autenticado=USUARIO, alcance_resuelto=ALCANCE,
        solicitud=solicitud, resolutores=resolutores,
    )
    assert registro.motivo_codigo_origen == opciones[0].codigo_origen == "001"


def test_empate_no_se_oculta():
    with pytest.raises(CajasContextError, match="MOTIVO_HOMOLOGACION_AMBIGUA"):
        resolver_motivos_caja(
            alcance=ALCANCE, motivos_vigentes=[
                motivo("BON", "001", "E1"), motivo("BON", "002", "E1"),
            ],
        )


def test_acceso_denegado_no_consulta_catalogo(canonicos):
    proveedor = Mock()
    canonicos.return_value = [("E2", "U1", "S1")]
    resolutores = ResolutoresCajaCanonicos(canonicos, proveedor)
    with pytest.raises(AccesoCajaDenegado):
        listar_motivos_caja_autenticada_v1(
            usuario_autenticado=USUARIO, alcance_resuelto=ALCANCE, resolutores=resolutores,
        )
    proveedor.assert_not_called()


@pytest.mark.parametrize("proveedor", [lambda _: [], lambda _: [motivo("BON", "001", "E2")]])
def test_catalogo_vacio_o_fuera_de_alcance_no_habilita_captura(canonicos, proveedor):
    with pytest.raises(CatalogoCajaNoVerificable, match="CATALOGO_CANONICO_NO_DISPONIBLE"):
        listar_motivos_caja_autenticada_v1(
            usuario_autenticado=USUARIO, alcance_resuelto=ALCANCE,
            resolutores=ResolutoresCajaCanonicos(canonicos, proveedor),
        )


def test_catalogos_maestros_cancelacion_y_descuento_misma_clave_origen(canonicos):
    from modules.finanzas.incidencias_caja_contracts import TipoIncidenciaCaja

    # Datos sintéticos ya homologados, sin consulta LIVE a Enterprise ni POS.
    alcance = AlcanceCaja("E1", "U1", "S1", 10, "SOFTRESTAURANT", "SERV1")
    cancelacion = MotivoCajaCatalogo(
        "CAN", "001", "SOFTRESTAURANT", "E1", "U1", "S1", True,
        frozenset({TipoIncidenciaCaja.CANCELACION}),
    )
    descuento = MotivoCajaCatalogo(
        "DESC", "001", "SOFTRESTAURANT", "E1", "U1", "S1", True,
        frozenset({TipoIncidenciaCaja.DESCUENTO}),
    )
    resolutores = ResolutoresCajaCanonicos(canonicos, lambda _: [cancelacion, descuento])
    assert listar_motivos_caja_autenticada_v1(
        usuario_autenticado=USUARIO, alcance_resuelto=alcance, resolutores=resolutores,
        tipo_incidencia=TipoIncidenciaCaja.CANCELACION,
    ) == (cancelacion,)
    assert listar_motivos_caja_autenticada_v1(
        usuario_autenticado=USUARIO, alcance_resuelto=alcance, resolutores=resolutores,
        tipo_incidencia=TipoIncidenciaCaja.DESCUENTO,
    ) == (descuento,)
    solicitud = IncidenciaCajaCreate(
        tipo="DESCUENTO", motivo_codigo="CAN", descripcion="Caso sintético",
        solicitud_idempotencia="test-0002",
    )
    with pytest.raises(CajasContextError, match="MOTIVO_NO_DISPONIBLE_EN_CONTEXTO"):
        preparar_caja_autenticada_v1(
            usuario_autenticado=USUARIO, alcance_resuelto=alcance,
            solicitud=solicitud, resolutores=resolutores,
        )
    solicitud = IncidenciaCajaCreate(
        tipo="DESCUENTO", motivo_codigo="DESC", descripcion="Caso sintético",
        solicitud_idempotencia="test-0003",
    )
    registro = preparar_caja_autenticada_v1(
        usuario_autenticado=USUARIO, alcance_resuelto=alcance,
        solicitud=solicitud, resolutores=resolutores,
    )
    assert registro.motivo_codigo_canonico == "DESC"
    assert registro.motivo_codigo_origen == "001"


def test_no_inferir_bonificacion_desde_descuento(canonicos):
    from modules.finanzas.incidencias_caja_contracts import TipoIncidenciaCaja

    alcance = AlcanceCaja("E1", "U1", "S1", 10, "SOFTRESTAURANT", "SERV1")
    solo_descuento = MotivoCajaCatalogo(
        "DESC", "001", "SOFTRESTAURANT", "E1", "U1", "S1", True,
        frozenset({TipoIncidenciaCaja.DESCUENTO}),
    )
    resolutores = ResolutoresCajaCanonicos(canonicos, lambda _: [solo_descuento])
    with pytest.raises(CatalogoCajaNoVerificable, match="CATALOGO_CANONICO_NO_DISPONIBLE"):
        listar_motivos_caja_autenticada_v1(
            usuario_autenticado=USUARIO, alcance_resuelto=alcance, resolutores=resolutores,
            tipo_incidencia=TipoIncidenciaCaja.BONIFICACION,
        )
