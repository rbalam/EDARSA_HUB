"""Orquestacion de preparacion de incidencias con alcance SQL canónico.

Los resolutores provienen de servicios existentes, nunca del body HTTP.
No conecta a POS externo ni crea fuentes de datos. El registro requiere el
repositorio transaccional canónico explícitamente inyectado por el consumidor.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping

from modules.finanzas.incidencias_caja_access import validar_acceso_creacion_caja
from modules.finanzas.incidencias_caja_application import (
    DependenciasCrearCaja, RepositorioExpedientesCaja,
    preparar_expediente_v1, registrar_expediente_v1,
)
from modules.finanzas.incidencias_caja_context import (
    AlcanceCaja, MotivoCajaCatalogo, RegistroCajaValidado, resolver_motivos_caja,
)
from modules.finanzas.incidencias_caja_contracts import IncidenciaCajaCreate, TipoIncidenciaCaja


class CatalogoCajaNoVerificable(RuntimeError):
    pass


@dataclass(frozen=True)
class ResolutoresCajaCanonicos:
    """Adaptadores de lectura hacia RBAC/Unidades/Catálogos ya existentes."""
    relaciones_usuario: Callable[[int], Iterable[tuple[str, str, str]]]
    motivos_contextuales: Callable[[AlcanceCaja], Iterable[MotivoCajaCatalogo]]


def _leer_motivos_canonicos(
    alcance: AlcanceCaja, resolutores: ResolutoresCajaCanonicos,
) -> tuple[MotivoCajaCatalogo, ...]:
    try:
        motivos = tuple(resolutores.motivos_contextuales(alcance))
    except Exception:
        raise CatalogoCajaNoVerificable("CATALOGO_CANONICO_NO_VERIFICABLE") from None
    if not motivos:
        raise CatalogoCajaNoVerificable("CATALOGO_CANONICO_NO_DISPONIBLE")
    return motivos


def listar_motivos_caja_autenticada_v1(
    *,
    usuario_autenticado: Mapping[str, Any],
    alcance_resuelto: AlcanceCaja,
    resolutores: ResolutoresCajaCanonicos,
    tipo_incidencia: TipoIncidenciaCaja | None = None,
) -> tuple[MotivoCajaCatalogo, ...]:
    """Lee opciones autorizadas, con la misma homologación que el registro.

    No activa el bootstrap ni habilita persistencia. La composición HTTP debe
    inyectar el proveedor canónico de catálogo sincronizado una vez certificado.
    """
    acceso = validar_acceso_creacion_caja(
        usuario_autenticado=usuario_autenticado,
        alcance_resuelto=alcance_resuelto,
        obtener_relaciones_canonicas=resolutores.relaciones_usuario,
    )
    alcance = acceso.alcance
    if not (alcance.empresa_id and alcance.unidad_id and alcance.sucursal_id
            and alcance.sistema_origen and alcance.server_id):
        raise CatalogoCajaNoVerificable("CONTEXTO_CANONICO_INCOMPLETO")
    motivos = resolver_motivos_caja(
        alcance=alcance, motivos_vigentes=_leer_motivos_canonicos(alcance, resolutores),
        tipo_incidencia=tipo_incidencia,
    )
    if not motivos:
        raise CatalogoCajaNoVerificable("CATALOGO_CANONICO_NO_DISPONIBLE")
    return motivos


def preparar_caja_autenticada_v1(
    *,
    usuario_autenticado: Mapping[str, Any],
    alcance_resuelto: AlcanceCaja,
    solicitud: IncidenciaCajaCreate,
    resolutores: ResolutoresCajaCanonicos,
) -> RegistroCajaValidado:
    """Primero autoriza, después lee catálogo y prepara.

    La integración HTTP futura debe obtener alcance_resuelto a partir de la
    sesión y selectores corporativos validados en servidor, no del formulario.
    """
    acceso = validar_acceso_creacion_caja(
        usuario_autenticado=usuario_autenticado,
        alcance_resuelto=alcance_resuelto,
        obtener_relaciones_canonicas=resolutores.relaciones_usuario,
    )
    motivos = _leer_motivos_canonicos(acceso.alcance, resolutores)
    return preparar_expediente_v1(
        solicitud,
        acceso.alcance,
        DependenciasCrearCaja(
            contextos_permitidos=acceso.relaciones_permitidas,
            motivos_vigentes=motivos,
            repositorio=None,
        ),
    )


def registrar_caja_autenticada_v1(
    *,
    usuario_autenticado: Mapping[str, Any],
    alcance_resuelto: AlcanceCaja,
    solicitud: IncidenciaCajaCreate,
    resolutores: ResolutoresCajaCanonicos,
    repositorio: RepositorioExpedientesCaja | None = None,
) -> str:
    """Compone el registro existente sin activar HTTP, SQL ni POS.

    El consumidor futuro debe inyectar exclusivamente el repositorio SQL
    acreditado. Sin esa dependencia, falla cerrado y nunca genera folios.
    """
    acceso = validar_acceso_creacion_caja(
        usuario_autenticado=usuario_autenticado,
        alcance_resuelto=alcance_resuelto,
        obtener_relaciones_canonicas=resolutores.relaciones_usuario,
    )
    motivos = _leer_motivos_canonicos(acceso.alcance, resolutores)
    return registrar_expediente_v1(
        solicitud,
        acceso.alcance,
        DependenciasCrearCaja(
            contextos_permitidos=acceso.relaciones_permitidas,
            motivos_vigentes=motivos,
            repositorio=repositorio,
        ),
    )
