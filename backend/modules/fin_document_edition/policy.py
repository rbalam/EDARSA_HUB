"""Politicas puras fail-closed para FIN_DOCUMENT_EDITION G3AB-R2.

No ejecuta SQL ni abre conexiones LIVE.
Evalua de forma determinista y fail-closed:
- Elegibilidad desacoplada por RegistroCapacidadesEdicion (V1.0 habilita solo
  SoftRestaurant ENTRADA_COMPRA 5 campos; MPro compatible pero deshabilitado V1.0).
- Aislamiento completo por empresa, unidad de negocio, sucursal y servidor origen.
- Segregacion estricta de funciones (solicitante != autorizador != validador != ejecutor).
- Autorizacion SQL efectiva completa (el sello SHA-256 NO sustituye validacion SQL).
- Politica de validacion contable resuelta exclusivamente en servidor.
- Frontera de ejecucion basada en IdentidadEntornoDestino verificada (nunca string libre).
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional

from .contracts import (
    CampoEditableEntradaCompra,
    ContextoContableDocumento,
    EstadoSolicitudEdicion,
    IdentidadDocumentoCanonico,
    IdentidadEntornoDestino,
    PoliticaCapacidadEdicion,
    RegistroCapacidadesEdicion,
    SnapshotAutorizacionSQL,
    SolicitudCorreccionDocumento,
    TRANSICIONES_VALIDAS,
    construir_registro_capacidades_v1,
)

_ENTORNOS_NO_PRODUCCION_AUTORIZADOS = frozenset({"DESARROLLO", "PRUEBAS_AISLADAS"})
_MARCADORES_PRODUCCION = ("PROD", "PRODUCCION", "PRODUCTION", "LIVE")


class ErrorPoliticaEdicion(PermissionError):
    """Error fail-closed de politica de seguridad, autorizacion o alcance."""

    def __init__(self, codigo: str, detalle: str = ""):
        self.codigo = codigo
        super().__init__(f"{codigo}: {detalle}" if detalle else codigo)


@dataclass(frozen=True)
class DecisionEjecucionOrigen:
    permitido: bool
    codigo: str
    motivo: str


@dataclass(frozen=True)
class ResultadoElegibilidadDocumento:
    campo: str | CampoEditableEntradaCompra
    campo_codigo: str
    politica_capacidad: PoliticaCapacidadEdicion


@dataclass(frozen=True)
class DecisionValidacionContable:
    permitido: bool
    requiere_validacion_contabilidad: bool
    motivos: tuple[str, ...]
    codigo_bloqueo: Optional[str] = None
    detalle_bloqueo: str = ""


def _coercer_campo(campo_codigo: str) -> str | CampoEditableEntradaCompra:
    try:
        return CampoEditableEntradaCompra(campo_codigo)
    except ValueError:
        return campo_codigo


def resolver_elegibilidad_documento(
    identidad: IdentidadDocumentoCanonico,
    campo_raw: str,
    *,
    registro_capacidades: Optional[RegistroCapacidadesEdicion] = None,
) -> ResultadoElegibilidadDocumento:
    """Evalua elegibilidad mediante el RegistroCapacidadesEdicion (fail-closed)."""
    registro = registro_capacidades or construir_registro_capacidades_v1()
    sistema = str(identidad.sistema_origen or "").strip().upper()
    tipo = str(identidad.tipo_documento or "").strip().upper()
    campo_norm = str(campo_raw or "").strip().upper()

    if not sistema:
        raise ErrorPoliticaEdicion("SISTEMA_ORIGEN_NO_AUTORIZADO", "Sistema origen vacio.")

    # Si no existe el sistema en el registro, distinguir variantes MPro por claridad diagnostica
    if not registro.sistema_registrado(sistema):
        if "MPRO" in sistema or "MANAGEMENT" in sistema:
            raise ErrorPoliticaEdicion(
                "DOCUMENTO_MPRO_PROHIBIDO",
                "Capacidad MPro no habilitada operativamente en la politica vigente.",
            )
        raise ErrorPoliticaEdicion(
            "SISTEMA_ORIGEN_NO_AUTORIZADO",
            f"Sistema origen '{sistema}' no registrado en capacidades autorizadas.",
        )

    politica = registro.obtener(sistema, tipo)
    if politica is None:
        raise ErrorPoliticaEdicion(
            "TIPO_DOCUMENTO_NO_AUTORIZADO",
            f"Tipo documental '{tipo}' no autorizado para sistema '{sistema}'.",
        )

    if not politica.escritura_habilitada:
        codigo = str(politica.motivo_deshabilitado or "CAPACIDAD_NO_HABILITADA").strip().upper()
        raise ErrorPoliticaEdicion(
            codigo,
            f"Escritura deshabilitada por politica para {sistema}/{tipo}.",
        )

    if politica.requiere_almacen and not str(identidad.almacen_id or "").strip():
        raise ErrorPoliticaEdicion(
            "IDENTIDAD_DOCUMENTAL_INCOMPLETA",
            f"almacen_id obligatorio para {sistema}/{tipo}.",
        )

    if politica.requiere_proveedor and not str(identidad.proveedor_id or "").strip():
        raise ErrorPoliticaEdicion(
            "IDENTIDAD_DOCUMENTAL_INCOMPLETA",
            f"proveedor_id obligatorio para {sistema}/{tipo}.",
        )

    if campo_norm not in politica.campos_permitidos:
        raise ErrorPoliticaEdicion(
            "CAMPO_NO_AUTORIZADO",
            f"Campo '{campo_norm}' no autorizado para {sistema}/{tipo}.",
        )

    return ResultadoElegibilidadDocumento(
        campo=_coercer_campo(campo_norm),
        campo_codigo=campo_norm,
        politica_capacidad=politica,
    )


def validar_elegibilidad_documento(
    identidad: IdentidadDocumentoCanonico,
    campo_raw: str,
    *,
    registro_capacidades: Optional[RegistroCapacidadesEdicion] = None,
) -> str | CampoEditableEntradaCompra:
    """Fachada compatible que devuelve el campo validado o falla cerrado."""
    return resolver_elegibilidad_documento(
        identidad,
        campo_raw,
        registro_capacidades=registro_capacidades,
    ).campo


def validar_alcance_empresarial(
    *,
    empresa_id: str,
    unidad_negocio_pk: str,
    sucursal_id: str,
    servidor_origen_id: Optional[str] = None,
    empresas_permitidas: Optional[Iterable[str]] = None,
    unidades_permitidas: Optional[Iterable[str]] = None,
    sucursales_permitidas: Optional[Iterable[str]] = None,
    servidores_permitidos: Optional[Iterable[str]] = None,
) -> None:
    """Valida aislamiento estricto por empresa, unidad, sucursal y servidor (fail-closed)."""
    emp = str(empresa_id or "").strip()
    uni = str(unidad_negocio_pk or "").strip()
    suc = str(sucursal_id or "").strip()
    srv = str(servidor_origen_id or "").strip()
    if not emp or not uni or not suc:
        raise ErrorPoliticaEdicion("ALCANCE_EMPRESARIAL_INCOMPLETO")

    if empresas_permitidas is not None:
        allowed_emp = {str(x).strip().casefold() for x in empresas_permitidas if str(x).strip()}
        if emp.casefold() not in allowed_emp:
            raise ErrorPoliticaEdicion("EMPRESA_FUERA_DE_ALCANCE", emp)

    if unidades_permitidas is not None:
        allowed_uni = {str(x).strip().casefold() for x in unidades_permitidas if str(x).strip()}
        if uni.casefold() not in allowed_uni:
            raise ErrorPoliticaEdicion("UNIDAD_NEGOCIO_FUERA_DE_ALCANCE", uni)

    if sucursales_permitidas is not None:
        allowed_suc = {str(x).strip().casefold() for x in sucursales_permitidas if str(x).strip()}
        if suc.casefold() not in allowed_suc:
            raise ErrorPoliticaEdicion("SUCURSAL_FUERA_DE_ALCANCE", suc)

    if servidores_permitidos is not None:
        if not srv:
            raise ErrorPoliticaEdicion("SERVIDOR_ORIGEN_REQUERIDO")
        allowed_srv = {str(x).strip().casefold() for x in servidores_permitidos if str(x).strip()}
        if srv.casefold() not in allowed_srv:
            raise ErrorPoliticaEdicion("SERVIDOR_FUERA_DE_ALCANCE", srv)


def validar_segregacion_funciones(
    *,
    solicitante_usuario_id: int,
    actor_usuario_id: int,
    accion: str,
    autorizadores_usuario_ids: Iterable[int] = (),
    contabilidad_validador_usuario_id: Optional[int] = None,
) -> None:
    """Impide autoautorizacion y violaciones de segregacion solicitante/autorizador/validador/ejecutor."""
    if actor_usuario_id <= 0 or solicitante_usuario_id <= 0:
        raise ErrorPoliticaEdicion("IDENTIDAD_ACTOR_INVALIDA")

    accion_norm = str(accion or "").strip().upper()
    autorizadores = {int(u) for u in autorizadores_usuario_ids if int(u) > 0}

    if accion_norm in {"AUTORIZAR", "RECHAZAR", "VALIDAR_CONTABILIDAD"}:
        if actor_usuario_id == solicitante_usuario_id:
            raise ErrorPoliticaEdicion(
                "AUTOAUTORIZACION_PROHIBIDA",
                "El solicitante no puede autorizar, rechazar ni validar su propia solicitud.",
            )
        if accion_norm == "VALIDAR_CONTABILIDAD" and actor_usuario_id in autorizadores:
            raise ErrorPoliticaEdicion(
                "SEGREGACION_TESORERIA_CONTABILIDAD_VIOLADA",
                "Quien autorizo en Tesoreria no puede emitir la validacion independiente de Contabilidad.",
            )

    elif accion_norm == "EJECUTAR":
        if actor_usuario_id == solicitante_usuario_id:
            raise ErrorPoliticaEdicion(
                "SEGREGACION_SOLICITANTE_EJECUTOR_VIOLADA",
                "El solicitante no puede ejecutar su propia correccion.",
            )
        if actor_usuario_id in autorizadores or (
            contabilidad_validador_usuario_id is not None
            and actor_usuario_id == contabilidad_validador_usuario_id
        ):
            raise ErrorPoliticaEdicion(
                "SEGREGACION_AUTORIZADOR_EJECUTOR_VIOLADA",
                "Un autorizador o validador no puede ejecutar la correccion que aprobo.",
            )


def validar_transicion_estado(
    estado_actual: EstadoSolicitudEdicion,
    estado_destino: EstadoSolicitudEdicion,
) -> None:
    permitidos = TRANSICIONES_VALIDAS.get(estado_actual, frozenset())
    if estado_destino not in permitidos:
        raise ErrorPoliticaEdicion(
            "TRANSICION_ESTADO_INVALIDA",
            f"No se permite pasar de {estado_actual.value} a {estado_destino.value}.",
        )


def calcular_sello_valores_autorizados(solicitud: SolicitudCorreccionDocumento) -> str:
    """Calcula sello SHA-256 determinista sobre identidad completa, campo, valores y politica."""
    ident = solicitud.identidad_documento
    payload = {
        "solicitud_id": solicitud.solicitud_id,
        "empresa_id": ident.empresa_id,
        "unidad_negocio_pk": ident.unidad_negocio_pk,
        "sucursal_id": ident.sucursal_id,
        "servidor_origen_id": ident.servidor_origen_id,
        "almacen_id": ident.almacen_id or "",
        "sistema_origen": ident.sistema_origen,
        "tipo_documento": ident.tipo_documento,
        "documento_id": ident.documento_id,
        "campo": solicitud.campo_codigo,
        "valor_original_verificado": solicitud.valor_original_verificado,
        "nuevo_valor": solicitud.nuevo_valor,
        "tipo_autorizacion_codigo": solicitud.tipo_autorizacion_codigo,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def verificar_integridad_valores_autorizados(solicitud: SolicitudCorreccionDocumento) -> None:
    """Falla cerrado si los valores fueron alterados despues de la autorizacion.

    NOTA: Esta verificacion es complementaria y NUNCA sustituye validar_autorizacion_sql_efectiva.
    """
    if not solicitud.sello_valores_autorizados:
        raise ErrorPoliticaEdicion("SELLO_AUTORIZACION_AUSENTE")
    actual = calcular_sello_valores_autorizados(solicitud)
    if actual != solicitud.sello_valores_autorizados:
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_INVALIDADA_POR_MODIFICACION",
            "Los valores de la solicitud cambiaron tras ser autorizados; se requiere nueva aprobacion.",
        )


def validar_autorizacion_sql_efectiva(
    solicitud: SolicitudCorreccionDocumento,
    snapshot: Optional[SnapshotAutorizacionSQL],
    *,
    actor_ejecutor_usuario_id: Optional[int] = None,
) -> None:
    """Verifica autorizacion SQL canonica vigente en todos sus atributos (Hallazgo B).

    El sello SHA-256 por si solo NO constituye autorizacion.
    Verifica:
    1. AutorizacionID canonico positivo y coincidente (y no en historial de invalidadas).
    2. Estado vigente AUTORIZADA en SQL Server y niveles completos.
    3. Ausencia de revocacion y bandera Activo=True.
    4. Entidad y documento exactos (entidad_nombre + entidad_id compuesta).
    5. Empresa y unidad de negocio exactas.
    6. Campo y valores (original + nuevo) exactos.
    7. Identidad del autorizador(es).
    8. Segregacion de funciones (solicitante != autorizador != ejecutor).
    9. Politica aplicable activa y coincidente.
    10. Version autorizada vigente + sello de integridad consistente.
    """
    if snapshot is None:
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_SQL_AUSENTE",
            "No existe autorizacion canonica vigente en SQL Server para esta solicitud.",
        )

    if isinstance(snapshot.autorizacion_id, bool) or not isinstance(snapshot.autorizacion_id, int) or snapshot.autorizacion_id <= 0:
        raise ErrorPoliticaEdicion("AUTORIZACION_ID_INVALIDA")

    aut_id_str = str(snapshot.autorizacion_id)
    if not solicitud.autorizacion_canonica_id or str(solicitud.autorizacion_canonica_id).strip() != aut_id_str:
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_ID_NO_COINCIDE",
            f"Esperada '{solicitud.autorizacion_canonica_id}', recibida '{aut_id_str}'.",
        )

    if aut_id_str in set(solicitud.autorizaciones_invalidadas_ids):
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_PREVIAMENTE_INVALIDADA",
            f"La autorizacion {aut_id_str} fue invalidada por modificacion posterior.",
        )

    if snapshot.revocada or not snapshot.activo:
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_REVOCADA_O_INACTIVA",
            f"Autorizacion {aut_id_str} revocada o inactiva en SQL Server.",
        )

    if str(snapshot.estatus_canonico or "").strip().upper() != "AUTORIZADA":
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_NO_VIGENTE",
            f"Estatus SQL actual: {snapshot.estatus_canonico!r}.",
        )

    if snapshot.nivel_final_requerido < 1 or snapshot.nivel_actual < snapshot.nivel_final_requerido:
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_NIVELES_INCOMPLETOS",
            f"Nivel {snapshot.nivel_actual}/{snapshot.nivel_final_requerido}.",
        )

    if not snapshot.politica_activa or (
        str(snapshot.tipo_autorizacion_codigo or "").strip().upper()
        != str(solicitud.tipo_autorizacion_codigo or "").strip().upper()
    ):
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_POLITICA_NO_COINCIDE",
            f"Politica SQL '{snapshot.tipo_autorizacion_codigo}' != '{solicitud.tipo_autorizacion_codigo}'.",
        )

    if (
        snapshot.entidad_nombre != solicitud.entidad_nombre_canonica
        or snapshot.entidad_id != solicitud.entidad_id_canonica
    ):
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_AJENA_AL_DOCUMENTO",
            "La autorizacion SQL pertenece a otra entidad o documento.",
        )

    ident = solicitud.identidad_documento
    if (
        str(snapshot.empresa_id).strip().casefold() != ident.empresa_id.casefold()
        or str(snapshot.unidad_negocio_pk).strip().casefold() != ident.unidad_negocio_pk.casefold()
    ):
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_CONTEXTO_EMPRESARIAL_NO_COINCIDE",
            "La empresa o unidad de la autorizacion SQL no coincide con el documento.",
        )

    if (
        str(snapshot.campo or "").strip().upper() != solicitud.campo_codigo
        or str(snapshot.valor_original_autorizado) != solicitud.valor_original_verificado
        or str(snapshot.nuevo_valor_autorizado) != solicitud.nuevo_valor
    ):
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_VALORES_NO_COINCIDEN",
            "El campo o los valores autorizados en SQL no coinciden con la solicitud actual.",
        )

    if (
        solicitud.version_autorizada is None
        or snapshot.version_solicitud_autorizada != solicitud.version_autorizada
    ):
        raise ErrorPoliticaEdicion(
            "AUTORIZACION_VERSION_NO_VIGENTE",
            "La version de la autorizacion SQL no coincide con la version autorizada vigente.",
        )

    autorizadores_sql = tuple(int(u) for u in snapshot.autorizadores_ids if not isinstance(u, bool) and int(u) > 0)
    if not autorizadores_sql:
        raise ErrorPoliticaEdicion(
            "AUTORIZADOR_SQL_NO_VERIFICABLE",
            "No existen autorizadores validos en Usuario_AutorizacionesDetalle.",
        )

    if snapshot.usuario_solicitante_id != solicitud.solicitante_usuario_id:
        raise ErrorPoliticaEdicion("AUTORIZACION_SOLICITANTE_NO_COINCIDE")

    if solicitud.solicitante_usuario_id in autorizadores_sql:
        raise ErrorPoliticaEdicion(
            "AUTOAUTORIZACION_PROHIBIDA",
            "El solicitante figura como autorizador en SQL Server.",
        )

    if actor_ejecutor_usuario_id is not None:
        validar_segregacion_funciones(
            solicitante_usuario_id=solicitud.solicitante_usuario_id,
            actor_usuario_id=actor_ejecutor_usuario_id,
            accion="EJECUTAR",
            autorizadores_usuario_ids=autorizadores_sql,
            contabilidad_validador_usuario_id=solicitud.contabilidad_validador_usuario_id,
        )

    # Sello complementario (nunca suficiente por si mismo)
    verificar_integridad_valores_autorizados(solicitud)


def evaluar_politica_validacion_contable(
    *,
    campo_codigo: str,
    politica_capacidad: PoliticaCapacidadEdicion,
    contexto_contable: Optional[ContextoContableDocumento],
) -> DecisionValidacionContable:
    """Determina en servidor la elegibilidad contable/fiscal y obligatoriedad de Contabilidad (Hallazgo F)."""
    if contexto_contable is None:
        raise ErrorPoliticaEdicion(
            "CONTEXTO_CONTABLE_NO_VERIFICABLE",
            "No fue posible verificar estado contable, fiscal o de periodo del documento.",
        )

    campo_norm = str(campo_codigo or "").strip().upper()
    es_sensible = campo_norm in politica_capacidad.campos_sensibles_financieros

    if not contexto_contable.periodo_contable_abierto and es_sensible:
        return DecisionValidacionContable(
            permitido=False,
            requiere_validacion_contabilidad=True,
            motivos=("PERIODO_CONTABLE_CERRADO",),
            codigo_bloqueo="PERIODO_CONTABLE_CERRADO",
            detalle_bloqueo="No se permiten correcciones financieras/contables sobre un periodo contable cerrado.",
        )

    if contexto_contable.documento_pagado and es_sensible:
        return DecisionValidacionContable(
            permitido=False,
            requiere_validacion_contabilidad=True,
            motivos=("DOCUMENTO_PAGADO_RESTRINGIDO",),
            codigo_bloqueo="DOCUMENTO_PAGADO_RESTRINGIDO",
            detalle_bloqueo="El documento ya tiene pagos aplicados; correccion restringida por politica financiera.",
        )

    if contexto_contable.documento_conciliado and es_sensible:
        return DecisionValidacionContable(
            permitido=False,
            requiere_validacion_contabilidad=True,
            motivos=("DOCUMENTO_CONCILIADO_RESTRINGIDO",),
            codigo_bloqueo="DOCUMENTO_CONCILIADO_RESTRINGIDO",
            detalle_bloqueo="El documento ya esta conciliado contablemente; correccion bloqueada.",
        )

    if contexto_contable.restricciones_financieras and es_sensible:
        return DecisionValidacionContable(
            permitido=False,
            requiere_validacion_contabilidad=True,
            motivos=tuple(contexto_contable.restricciones_financieras),
            codigo_bloqueo="RESTRICCION_FINANCIERA_ACTIVA",
            detalle_bloqueo=", ".join(contexto_contable.restricciones_financieras),
        )

    if campo_norm == CampoEditableEntradaCompra.CUENTA_CONTABLE.value:
        if contexto_contable.cuenta_contable_existe is not True:
            return DecisionValidacionContable(
                permitido=False,
                requiere_validacion_contabilidad=True,
                motivos=("CUENTA_CONTABLE_INEXISTENTE",),
                codigo_bloqueo="CUENTA_CONTABLE_INEXISTENTE",
                detalle_bloqueo="La cuenta contable propuesta no existe en el catalogo canonico.",
            )
        if contexto_contable.cuenta_contable_autorizada is not True:
            return DecisionValidacionContable(
                permitido=False,
                requiere_validacion_contabilidad=True,
                motivos=("CUENTA_CONTABLE_NO_AUTORIZADA",),
                codigo_bloqueo="CUENTA_CONTABLE_NO_AUTORIZADA",
                detalle_bloqueo="La cuenta contable propuesta no esta activa/autorizada para imputacion.",
            )
        if contexto_contable.catalogo_empresa_coincide is not True:
            return DecisionValidacionContable(
                permitido=False,
                requiere_validacion_contabilidad=True,
                motivos=("CUENTA_CONTABLE_CATALOGO_EMPRESA_NO_COINCIDE",),
                codigo_bloqueo="CUENTA_CONTABLE_CATALOGO_EMPRESA_NO_COINCIDE",
                detalle_bloqueo="La cuenta contable no pertenece al catalogo de la empresa del documento.",
            )

    motivos: list[str] = []
    if campo_norm in politica_capacidad.campos_requieren_validacion_contable_siempre:
        motivos.append(f"CAMPO_CONTABLE_OBLIGATORIO:{campo_norm}")
    if contexto_contable.impacto_fiscal and es_sensible:
        motivos.append("IMPACTO_FISCAL_DETECTADO")
    if contexto_contable.tiene_poliza_contable and es_sensible:
        motivos.append("POLIZA_CONTABLE_ASOCIADA")

    return DecisionValidacionContable(
        permitido=True,
        requiere_validacion_contabilidad=bool(motivos),
        motivos=tuple(motivos),
    )


def _contiene_marcador_produccion(valor: str) -> bool:
    upper = str(valor or "").strip().upper()
    if not upper:
        return False
    return any(tok in upper for tok in _MARCADORES_PRODUCCION)


def evaluar_frontera_ejecucion_origen(
    *,
    adaptador_certificado_disponible: bool,
    autorizacion_vigente: bool,
    permiso_ejecutor: bool,
    identidad_entorno: Optional[IdentidadEntornoDestino] = None,
    entorno_destino: Optional[str] = None,
) -> DecisionEjecucionOrigen:
    """Frontera fail-closed de ejecucion en origen (Hallazgo H).

    Nunca confia en una cadena 'DESARROLLO'. Exige IdentidadEntornoDestino
    verificada con evidencia real de servidor/base y separacion demostrada
    respecto a Produccion. Cualquier destino desconocido falla cerrado.
    """
    if entorno_destino is not None and _contiene_marcador_produccion(entorno_destino):
        return DecisionEjecucionOrigen(
            False,
            "PRODUCCION_PROHIBIDA",
            "Prohibido escribir en Produccion.",
        )

    if identidad_entorno is None:
        return DecisionEjecucionOrigen(
            False,
            "ENTORNO_DESTINO_NO_VERIFICADO",
            "Falta evidencia canonica de identidad del servidor y base de datos destino.",
        )

    if (
        identidad_entorno.es_produccion
        or _contiene_marcador_produccion(identidad_entorno.entorno_canonico)
        or _contiene_marcador_produccion(identidad_entorno.servidor_sql)
        or _contiene_marcador_produccion(identidad_entorno.base_datos)
        or _contiene_marcador_produccion(identidad_entorno.perfil_conexion)
    ):
        return DecisionEjecucionOrigen(
            False,
            "PRODUCCION_PROHIBIDA",
            "Prohibido escribir en Produccion o en un destino con identidad productiva.",
        )

    if not identidad_entorno.separacion_produccion_verificada:
        return DecisionEjecucionOrigen(
            False,
            "SEPARACION_PRODUCCION_NO_DEMOSTRADA",
            "La separacion del entorno destino respecto a Produccion no esta demostrada.",
        )

    entorno_norm = str(identidad_entorno.entorno_canonico or "").strip().upper()
    if entorno_norm not in _ENTORNOS_NO_PRODUCCION_AUTORIZADOS:
        return DecisionEjecucionOrigen(
            False,
            "ENTORNO_DESTINO_DESCONOCIDO",
            f"Entorno destino '{entorno_norm}' fuera de allowlist no productiva.",
        )

    if (
        not str(identidad_entorno.servidor_sql or "").strip()
        or not str(identidad_entorno.base_datos or "").strip()
        or not isinstance(identidad_entorno.evidencia_identidad, Mapping)
        or len(identidad_entorno.evidencia_identidad) == 0
    ):
        return DecisionEjecucionOrigen(
            False,
            "ENTORNO_DESTINO_NO_VERIFICADO",
            "Evidencia incompleta de servidor_sql, base_datos o metadatos de identidad.",
        )

    if not permiso_ejecutor:
        return DecisionEjecucionOrigen(False, "PERMISO_EJECUTOR_DENEGADO", "Sin permiso de ejecucion.")

    if not autorizacion_vigente:
        return DecisionEjecucionOrigen(
            False,
            "AUTORIZACION_NO_VIGENTE",
            "Falta autorizacion canonica vigente verificada en SQL Server.",
        )

    if not adaptador_certificado_disponible:
        return DecisionEjecucionOrigen(
            False,
            "BD_SDK_ADAPTER_NOT_CERTIFIED",
            "Ejecucion bloqueada fail-closed: falta contrato certificado de BD SDK (INTEGRACIONES_EXTERNAS).",
        )

    return DecisionEjecucionOrigen(True, "EJECUCION_AUTORIZADA", "Frontera de ejecucion verificada.")
