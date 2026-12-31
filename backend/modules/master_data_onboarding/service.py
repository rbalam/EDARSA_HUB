"""SQL-First atomic, restart-recoverable orchestrator for V1.0 Authorized Onboarding (R3).

Resolves all R3 requirements while preserving every R2 guarantee:
- Reuses CRMComercialService / CRM_ClientesSolicitudesAlta / Cliente_Catalogo & Proveedor_* canonically.
- Eliminates COUNT(*) + 1 and MAX(ProveedorID) + 1 with transactional sp_getapplock & IDENTITY assignment.
- Full ACID atomicity per workflow operation (expediente + documents + bank accounts + history +
  transitions + official authorization + Mis Tareas closure/creation commit or rollback together).
- Full restart recovery via recuperar_expediente() directly from canonical SQL tables.
- Persistent per-destination idempotency by (solicitud, version_hash, destino) surviving restarts.
- Material modifications invalidate prior Auditor validation & Definitive Authorization in SQL.
- Fiscal & banking document security: vault path/extension/SHA-256 guards, Banxico CLABE checksum,
  bank catalog validation, duplicate RFC/CLABE checks, masked projections & RBAC access control.
- Director General mandatory for Proveedores via Gobierno_PersonaVinculo + Gobierno_PersonaEmpresaRol
  + Usuario_MatrizAutorizacion + RBAC SQL (never equates DIRECCION or SUPERADMIN).
"""
from __future__ import annotations

import hashlib
import uuid
from dataclasses import replace
from datetime import datetime
from typing import Any, Mapping, Sequence

from .authority_policy import (
    ActorAutenticadoSQL,
    AuthorityPolicyError,
    ProveedorAutoridadSQL,
    revalidar_vigencia_autorizacion_pre_ejecucion,
    verificar_acceso_documentacion_sensible,
    verificar_auditor,
    verificar_autoridad_definitiva,
    verificar_ejecutor,
    verificar_solicitante,
)
from .contracts import (
    CatalogoDinamicoSnapshot,
    EstadoIntegracionDestino,
    EstadoSolicitudAlta,
    ExpedienteAltaCanonico,
    IntencionNotificacionAlta,
    ObservacionAuditoria,
    PayloadAltaCliente,
    PayloadAltaProveedor,
    RFC_RE,
    ResultadoIntegracionExterna,
    SHA256_RE,
    SistemaDestinoAlta,
    TRANSICIONES_ALTA_VALIDAS,
    TipoAltaMaestra,
    V1_ALLOWED_ONBOARDING_TYPES,
    compute_payload_version_hash,
    proyectar_expediente_seguro,
    utc_now_iso,
    validar_clabe_banxico,
    validar_ruta_documento_segura,
)
from .external_adapters import RegistroAdaptadoresAlta, construir_registro_adaptadores_v1
from .sql_repositories import RepositorioAltasSQLCanonico


class OnboardingWorkflowError(ValueError):
    """Fail-closed domain/workflow error for V1.0 master data onboarding."""


def _validate_onboarding_payload(
    *,
    tipo_alta: TipoAltaMaestra,
    payload: PayloadAltaCliente | PayloadAltaProveedor,
    catalogos: CatalogoDinamicoSnapshot,
) -> tuple[dict[str, Any], tuple[SistemaDestinoAlta, ...]]:
    if tipo_alta.value not in V1_ALLOWED_ONBOARDING_TYPES:
        raise OnboardingWorkflowError(f"OUT_OF_V1_SCOPE_BACKLOG:{tipo_alta}")
    if tipo_alta == TipoAltaMaestra.CLIENTE and not isinstance(payload, PayloadAltaCliente):
        raise OnboardingWorkflowError("PAYLOAD_TIPO_MISMATCH:CLIENTE")
    if tipo_alta == TipoAltaMaestra.PROVEEDOR and not isinstance(payload, PayloadAltaProveedor):
        raise OnboardingWorkflowError("PAYLOAD_TIPO_MISMATCH:PROVEEDOR")

    pdict = payload.to_canonical_dict()
    rfc = str(pdict.get("rfc") or "").strip().upper()
    if not RFC_RE.fullmatch(rfc):
        raise OnboardingWorkflowError(f"RFC_INVALIDO:{rfc}")
    if not str(pdict.get("razon_social") or "").strip():
        raise OnboardingWorkflowError("RAZON_SOCIAL_REQUERIDA")
    if not payload.sistemas_destino:
        raise OnboardingWorkflowError("SISTEMAS_DESTINO_REQUERIDOS")
    for sis in payload.sistemas_destino:
        catalogos.require_sistema_id(sis)

    # Validate currency dynamically for BOTH Clientes (Cliente_Catalogo.MonedaID NOT NULL) & Proveedores
    catalogos.require_moneda_id(str(pdict.get("clave_moneda") or ""))

    if not payload.documentos:
        raise OnboardingWorkflowError("DOCUMENTOS_SOPORTE_REQUERIDOS")
    for doc in payload.documentos:
        try:
            validar_ruta_documento_segura(doc.ruta_archivo, doc.nombre_archivo)
        except ValueError as exc:
            raise OnboardingWorkflowError(str(exc)) from exc
        if not SHA256_RE.fullmatch(str(doc.hash_archivo or "").strip().lower()):
            raise OnboardingWorkflowError("DOCUMENTO_HASH_SHA256_INVALIDO")
        catalogos.require_tipo_documento_id(doc.tipo_documento_descripcion)

    if tipo_alta == TipoAltaMaestra.PROVEEDOR:
        assert isinstance(payload, PayloadAltaProveedor)
        catalogos.require_regimen_fiscal_id(payload.clave_regimen_fiscal_sat)
        catalogos.require_tipo_proveedor_id(payload.tipo_proveedor_descripcion)

        if not catalogos.documentos_obligatorios_proveedor:
            raise OnboardingWorkflowError("CATALOGO_DOCUMENTOS_OBLIGATORIOS_VACIO")
        attached_descs = {str(d.tipo_documento_descripcion).strip().upper() for d in payload.documentos}
        missing = sorted(catalogos.documentos_obligatorios_proveedor - attached_descs)
        if missing:
            raise OnboardingWorkflowError(f"DOCUMENTOS_OBLIGATORIOS_FALTANTES:{missing}")

        if not payload.cuentas_bancarias:
            raise OnboardingWorkflowError("CUENTA_BANCARIA_PROVEEDOR_REQUERIDA")
        seen_clabes: set[str] = set()
        for cta in payload.cuentas_bancarias:
            clean_clabe = str(cta.clabe or "").strip()
            if not validar_clabe_banxico(clean_clabe):
                raise OnboardingWorkflowError("CLABE_BANCARIA_INVALIDA")
            if clean_clabe in seen_clabes:
                raise OnboardingWorkflowError("CLABE_DUPLICADA_EN_EXPEDIENTE")
            seen_clabes.add(clean_clabe)
            catalogos.require_moneda_id(cta.clave_moneda)
            _, clave_banco_cat = catalogos.resolve_banco_id(
                clave_banco=cta.clave_banco,
                banco_id=cta.banco_id,
            )
            if clave_banco_cat and clave_banco_cat.isdigit() and len(clave_banco_cat) == 3:
                if clean_clabe[:3] != clave_banco_cat:
                    raise OnboardingWorkflowError("CLABE_BANCO_MISMATCH")
            if not str(cta.titular_cuenta or "").strip():
                raise OnboardingWorkflowError("TITULAR_CUENTA_BANCARIA_REQUERIDO")
            if not RFC_RE.fullmatch(str(cta.rfc_titular or "").strip().upper()):
                raise OnboardingWorkflowError("RFC_TITULAR_CUENTA_INVALIDO")

    return pdict, tuple(sorted(set(payload.sistemas_destino), key=lambda s: s.value))


class ServicioAltasAutorizadasV1:
    """Atomic SQL-First coordinator reusing CRM, Proveedores, Official Authorizations & Mis Tareas."""

    def __init__(
        self,
        *,
        sql_repo: RepositorioAltasSQLCanonico,
        authority_provider: ProveedorAutoridadSQL,
        registro_adaptadores: RegistroAdaptadoresAlta | None = None,
    ) -> None:
        self._sql = sql_repo
        self._authority = authority_provider
        self._adaptadores = registro_adaptadores or construir_registro_adaptadores_v1()

    @staticmethod
    def _assert_transition(exp: ExpedienteAltaCanonico, target: EstadoSolicitudAlta) -> None:
        if target not in TRANSICIONES_ALTA_VALIDAS.get(exp.estado, frozenset()):
            raise OnboardingWorkflowError(f"TRANSICION_INVALIDA:{exp.estado.value}->{target.value}")

    @staticmethod
    def _destination_idempotency_key(exp: ExpedienteAltaCanonico, sistema: SistemaDestinoAlta) -> str:
        raw = f"{exp.tipo_alta.value}:{exp.expediente_id}:{exp.payload_version_hash}:{sistema.value}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    # 0. Full SQL restart recovery & RBAC-protected read projection
    def recuperar_expediente(
        self,
        *,
        expediente_id: str,
        tipo_alta: TipoAltaMaestra,
    ) -> ExpedienteAltaCanonico:
        """Rehydrate exact expediente state, version, auth & destination idempotency from SQL after restart."""
        if tipo_alta == TipoAltaMaestra.CLIENTE:
            exp = self._sql.crm.recuperar_expediente_cliente(solicitud_id=str(expediente_id).strip())
        else:
            catalogos = self._sql.catalogos.cargar_snapshot()
            chk = self._sql.tareas.leer_checkpoint_estado_proveedor(proveedor_id=str(expediente_id).strip())
            exp = self._sql.proveedores.recuperar_expediente_proveedor(
                proveedor_id=int(expediente_id),
                checkpoint=chk,
                catalogos=catalogos,
            )
        if exp is None:
            raise OnboardingWorkflowError(f"EXPEDIENTE_NO_ENCONTRADO:{tipo_alta.value}:{expediente_id}")
        return exp

    def obtener_expediente_protegido(
        self,
        *,
        expediente_id: str,
        tipo_alta: TipoAltaMaestra,
        actor: ActorAutenticadoSQL,
        incluir_datos_sensibles: bool = False,
    ) -> dict[str, Any]:
        """RBAC-protected read view masking fiscal vault paths & CLABE/accounts unless explicitly authorized."""
        exp = self.recuperar_expediente(expediente_id=expediente_id, tipo_alta=tipo_alta)
        if str(exp.empresa_id) not in actor.empresas_set:
            raise AuthorityPolicyError(f"EMPRESA_SCOPE_FORBIDDEN:{exp.empresa_id}")
        if incluir_datos_sensibles:
            verificar_acceso_documentacion_sensible(actor, expediente=exp)
        return proyectar_expediente_seguro(exp, incluir_datos_sensibles=incluir_datos_sensibles)

    def diagnosticar_homologaciones(self, *, tipo_alta: TipoAltaMaestra) -> list[dict[str, Any]]:
        """Non-mutating homologation readiness check across SoftRestaurant and ManagementPro."""
        return [
            self._adaptadores.obtener(sis).diagnosticar_homologacion(tipo_alta)
            for sis in (SistemaDestinoAlta.SOFTRESTAURANT, SistemaDestinoAlta.MPRO)
        ]

    # 1A. Solicitante preloads data & documents atomically into canonical SQL tables
    def precargar_expediente(
        self,
        *,
        actor: ActorAutenticadoSQL,
        tipo_alta: TipoAltaMaestra,
        empresa_id: str,
        unidad_negocio_pk: str | None,
        payload: PayloadAltaCliente | PayloadAltaProveedor,
    ) -> ExpedienteAltaCanonico:
        verificar_solicitante(actor, empresa_id=empresa_id, tipo_alta=tipo_alta)
        now = utc_now_iso()
        with self._sql.transaction() as tx:
            catalogos = self._sql.catalogos.cargar_snapshot(tx=tx)
            pdict, destinos = _validate_onboarding_payload(tipo_alta=tipo_alta, payload=payload, catalogos=catalogos)
            version_hash = compute_payload_version_hash(
                tipo_alta=tipo_alta,
                empresa_id=empresa_id,
                unidad_negocio_pk=unidad_negocio_pk,
                version_numero=1,
                payload_dict=pdict,
            )
            if tipo_alta == TipoAltaMaestra.CLIENTE:
                provisional = ExpedienteAltaCanonico(
                    expediente_id=str(uuid.uuid4()),
                    folio="PENDING",
                    tipo_alta=tipo_alta,
                    empresa_id=str(empresa_id).strip(),
                    unidad_negocio_pk=str(unidad_negocio_pk).strip() if unidad_negocio_pk else None,
                    solicitante_id=actor.usuario_id,
                    solicitante_email=actor.normalized_email,
                    estado=EstadoSolicitudAlta.BORRADOR,
                    version_numero=1,
                    payload=pdict,
                    payload_version_hash=version_hash,
                    sistemas_destino=destinos,
                    creado_en_utc=now,
                    actualizado_en_utc=now,
                    entidad_canonica_id=None,
                )
                exp_id, folio = self._sql.crm.crear_solicitud_borrador(
                    tx=tx,
                    empresa_id=str(empresa_id).strip(),
                    unidad_negocio_pk=str(unidad_negocio_pk).strip() if unidad_negocio_pk else None,
                    actor=actor,
                    payload=pdict,
                    expediente_inicial=provisional,
                )
                result = replace(provisional, expediente_id=exp_id, folio=folio)
            else:
                prov_id, folio = self._sql.proveedores.crear_proveedor_en_revision(
                    tx=tx,
                    catalogos=catalogos,
                    actor=actor,
                    payload=pdict,
                )
                result = ExpedienteAltaCanonico(
                    expediente_id=str(prov_id),
                    folio=folio,
                    tipo_alta=tipo_alta,
                    empresa_id=str(empresa_id).strip(),
                    unidad_negocio_pk=str(unidad_negocio_pk).strip() if unidad_negocio_pk else None,
                    solicitante_id=actor.usuario_id,
                    solicitante_email=actor.normalized_email,
                    estado=EstadoSolicitudAlta.BORRADOR,
                    version_numero=1,
                    payload=pdict,
                    payload_version_hash=version_hash,
                    sistemas_destino=destinos,
                    creado_en_utc=now,
                    actualizado_en_utc=now,
                    entidad_canonica_id=prov_id,
                )
                self._sql.tareas.registrar_checkpoint_estado_proveedor(
                    expediente=result,
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )
        return result

    # 1B. Solicitante sends to Auditor atomically (updates state, closes old task, creates Mis Tareas task)
    def enviar_a_auditoria(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        actor: ActorAutenticadoSQL,
    ) -> tuple[ExpedienteAltaCanonico, list[IntencionNotificacionAlta]]:
        verificar_solicitante(actor, empresa_id=expediente.empresa_id, tipo_alta=expediente.tipo_alta)
        if actor.usuario_id != expediente.solicitante_id:
            raise AuthorityPolicyError("SOLO_SOLICITANTE_PROPIETARIO_PUEDE_ENVIAR")
        self._assert_transition(expediente, EstadoSolicitudAlta.ENVIADA)

        now = utc_now_iso()
        with self._sql.transaction() as tx:
            if expediente.tarea_activa_ref:
                self._sql.tareas.cerrar_tarea_obsoleta(
                    codigo_tarea=expediente.tarea_activa_ref,
                    motivo="Reenviada a auditoria",
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )
            tarea = self._sql.tareas.crear_tarea(
                expediente=expediente,
                etapa="AUDITORIA_ALTA",
                rol_destino="AUDITOR",
                titulo=f"[AUDITORIA] {expediente.tipo_alta.value} {expediente.folio} (v{expediente.version_numero})",
                descripcion=f"Revisar expediente {expediente.folio} hash={expediente.payload_version_hash[:12]}",
                creado_por_usuario_id=actor.usuario_id,
                tx=tx,
            )
            updated = replace(
                expediente,
                estado=EstadoSolicitudAlta.ENVIADA,
                tarea_activa_ref=tarea.idempotency_key,
                actualizado_en_utc=now,
            )
            if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
                self._sql.crm.actualizar_estado_con_concurrencia(
                    tx=tx,
                    solicitud_id=expediente.expediente_id,
                    estado_esperado=expediente.estado,
                    expediente_nuevo=updated,
                    actor=actor,
                    comentario=f"Solicitud enviada a revision de Auditor (v{expediente.version_numero}).",
                )
            else:
                self._sql.tareas.registrar_checkpoint_estado_proveedor(
                    expediente=updated,
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )

        notifs = self._sql.notificaciones.emitir(
            expediente=updated,
            evento="ALTA_ENVIADA_A_AUDITORIA",
            resumen=f"Expediente {updated.folio} (v{updated.version_numero}) enviado a Auditor.",
        )
        return updated, notifs

    # 2A. Auditor claims review of existing expediente (never re-captures from scratch)
    def iniciar_revision_auditor(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        actor: ActorAutenticadoSQL,
    ) -> ExpedienteAltaCanonico:
        verificar_auditor(actor, empresa_id=expediente.empresa_id, expediente=expediente)
        self._assert_transition(expediente, EstadoSolicitudAlta.EN_REVISION_AUDITOR)

        updated = replace(
            expediente,
            estado=EstadoSolicitudAlta.EN_REVISION_AUDITOR,
            auditor_id=actor.usuario_id,
            auditor_email=actor.normalized_email,
            actualizado_en_utc=utc_now_iso(),
        )
        with self._sql.transaction() as tx:
            if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
                self._sql.crm.actualizar_estado_con_concurrencia(
                    tx=tx,
                    solicitud_id=expediente.expediente_id,
                    estado_esperado=expediente.estado,
                    expediente_nuevo=updated,
                    actor=actor,
                    comentario="Auditor inicio revision de datos y documentos.",
                )
            else:
                self._sql.tareas.registrar_checkpoint_estado_proveedor(
                    expediente=updated,
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )
        return updated

    # 2B. Auditor returns with specific observations (atomically closes old task, invalidates prior auth)
    def devolver_para_correcciones(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        actor: ActorAutenticadoSQL,
        observaciones: Sequence[ObservacionAuditoria],
    ) -> tuple[ExpedienteAltaCanonico, list[IntencionNotificacionAlta]]:
        verificar_auditor(actor, empresa_id=expediente.empresa_id, expediente=expediente)
        self._assert_transition(expediente, EstadoSolicitudAlta.DEVUELTA_CORRECCION)
        clean_obs = tuple(
            o for o in observaciones
            if isinstance(o, ObservacionAuditoria)
            and len(str(o.campo_o_documento or "").strip()) >= 2
            and len(str(o.observacion or "").strip()) >= 5
        )
        if not clean_obs:
            raise OnboardingWorkflowError("OBSERVACIONES_AUDITORIA_REQUERIDAS")

        obs_txt = "; ".join(f"{o.campo_o_documento}: {o.observacion}" for o in clean_obs)
        with self._sql.transaction() as tx:
            if expediente.autorizacion_sql_id is not None:
                self._sql.autorizaciones.invalidar_autorizaciones_previas(
                    expediente=expediente,
                    motivo=f"Devuelta para correccion por Auditor: {obs_txt}",
                    tx=tx,
                )
            if expediente.tarea_activa_ref:
                self._sql.tareas.cerrar_tarea_obsoleta(
                    codigo_tarea=expediente.tarea_activa_ref,
                    motivo="Devuelta para correcciones",
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )
            tarea = self._sql.tareas.crear_tarea(
                expediente=expediente,
                etapa="CORRECCION_SOLICITANTE",
                rol_destino="SOLICITANTE",
                titulo=f"[CORREGIR] {expediente.tipo_alta.value} {expediente.folio}",
                descripcion=obs_txt,
                creado_por_usuario_id=actor.usuario_id,
                tx=tx,
            )
            updated = replace(
                expediente,
                estado=EstadoSolicitudAlta.DEVUELTA_CORRECCION,
                auditor_id=actor.usuario_id,
                auditor_email=actor.normalized_email,
                validacion_auditor_version_hash=None,
                autorizacion_sql_id=None,
                autorizacion_sql_folio=None,
                autorizacion_version_hash=None,
                autorizacion_evidencia=None,
                observaciones_auditoria=clean_obs,
                tarea_activa_ref=tarea.idempotency_key,
                actualizado_en_utc=utc_now_iso(),
            )
            if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
                self._sql.crm.actualizar_estado_con_concurrencia(
                    tx=tx,
                    solicitud_id=expediente.expediente_id,
                    estado_esperado=expediente.estado,
                    expediente_nuevo=updated,
                    actor=actor,
                    comentario=f"Devuelta por Auditor: {obs_txt}",
                )
            else:
                self._sql.tareas.registrar_checkpoint_estado_proveedor(
                    expediente=updated,
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )

        notifs = self._sql.notificaciones.emitir(
            expediente=updated,
            evento="ALTA_DEVUELTA_CORRECCION",
            resumen=f"Expediente {updated.folio} devuelto por Auditor ({len(clean_obs)} observaciones).",
        )
        return updated, notifs

    # 3. Solicitante corrects or applies a material modification & resubmits
    #    Atomically increments version, invalidates ANY prior Auditor validation & Definitive Authorization,
    #    updates canonical master/docs/accounts, closes obsolete task, and opens re-audit task!
    def corregir_y_reenviar(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        actor: ActorAutenticadoSQL,
        nuevo_payload: PayloadAltaCliente | PayloadAltaProveedor,
        nota_correccion: str,
    ) -> tuple[ExpedienteAltaCanonico, list[IntencionNotificacionAlta]]:
        verificar_solicitante(actor, empresa_id=expediente.empresa_id, tipo_alta=expediente.tipo_alta)
        if actor.usuario_id != expediente.solicitante_id:
            raise AuthorityPolicyError("SOLO_SOLICITANTE_PROPIETARIO_PUEDE_CORREGIR")
        if len(str(nota_correccion or "").strip()) < 5:
            raise OnboardingWorkflowError("NOTA_CORRECCION_REQUERIDA")
        self._assert_transition(expediente, EstadoSolicitudAlta.ENVIADA)

        with self._sql.transaction() as tx:
            catalogos = self._sql.catalogos.cargar_snapshot(tx=tx)
            pdict, destinos = _validate_onboarding_payload(
                tipo_alta=expediente.tipo_alta,
                payload=nuevo_payload,
                catalogos=catalogos,
            )
            new_ver = expediente.version_numero + 1
            new_hash = compute_payload_version_hash(
                tipo_alta=expediente.tipo_alta,
                empresa_id=expediente.empresa_id,
                unidad_negocio_pk=expediente.unidad_negocio_pk,
                version_numero=new_ver,
                payload_dict=pdict,
            )

            # Invalidate ANY prior official SQL authorization upon material change
            if expediente.autorizacion_sql_id is not None:
                self._sql.autorizaciones.invalidar_autorizaciones_previas(
                    expediente=expediente,
                    motivo=f"Modificacion material v{new_ver} invalida autorizacion previa.",
                    tx=tx,
                )
            if expediente.tarea_activa_ref:
                self._sql.tareas.cerrar_tarea_obsoleta(
                    codigo_tarea=expediente.tarea_activa_ref,
                    motivo=f"Corregida y reenviada v{new_ver}",
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )

            draft_next = replace(
                expediente,
                version_numero=new_ver,
                payload=pdict,
                payload_version_hash=new_hash,
                sistemas_destino=destinos,
            )
            tarea = self._sql.tareas.crear_tarea(
                expediente=draft_next,
                etapa="AUDITORIA_ALTA",
                rol_destino="AUDITOR",
                titulo=f"[RE-AUDITORIA] {draft_next.tipo_alta.value} {draft_next.folio} (v{new_ver})",
                descripcion=f"Correccion enviada: {nota_correccion.strip()}",
                creado_por_usuario_id=actor.usuario_id,
                tx=tx,
            )
            updated = replace(
                draft_next,
                estado=EstadoSolicitudAlta.ENVIADA,
                validacion_auditor_version_hash=None,
                autorizacion_sql_id=None,
                autorizacion_sql_folio=None,
                autorizador_id=None,
                autorizador_email=None,
                autorizacion_version_hash=None,
                autorizacion_evidencia=None,
                observaciones_auditoria=(),
                tarea_activa_ref=tarea.idempotency_key,
                actualizado_en_utc=utc_now_iso(),
            )
            if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
                self._sql.crm.verificar_duplicados_cliente(
                    tx=tx,
                    empresa_id=expediente.empresa_id,
                    rfc=str(pdict.get("rfc") or ""),
                    excluir_solicitud_id=expediente.expediente_id,
                )
                self._sql.crm.actualizar_estado_con_concurrencia(
                    tx=tx,
                    solicitud_id=expediente.expediente_id,
                    estado_esperado=expediente.estado,
                    expediente_nuevo=updated,
                    actor=actor,
                    comentario=f"Correccion v{new_ver} hash={new_hash[:12]}: {nota_correccion.strip()}",
                    actualizar_campos_maestros=True,
                )
            else:
                assert expediente.entidad_canonica_id is not None
                self._sql.proveedores.actualizar_datos_proveedor_en_revision(
                    tx=tx,
                    proveedor_id=expediente.entidad_canonica_id,
                    catalogos=catalogos,
                    actor=actor,
                    payload=pdict,
                )
                self._sql.tareas.registrar_checkpoint_estado_proveedor(
                    expediente=updated,
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )

        notifs = self._sql.notificaciones.emitir(
            expediente=updated,
            evento="ALTA_CORREGIDA_REENVIADA",
            resumen=f"Expediente {updated.folio} actualizado (v{new_ver}) y reenviado a Auditor; aprobaciones previas invalidadas.",
        )
        return updated, notifs

    # 2C. Auditor validates exact version and atomically creates official SQL authorization + task
    def validar_por_auditor(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        actor: ActorAutenticadoSQL,
        expected_version_hash: str,
        comentario: str = "Expediente y documentos validados por Auditor.",
    ) -> tuple[ExpedienteAltaCanonico, list[IntencionNotificacionAlta]]:
        verificar_auditor(actor, empresa_id=expediente.empresa_id, expediente=expediente)
        self._assert_transition(expediente, EstadoSolicitudAlta.VALIDADA_AUDITOR)
        if str(expected_version_hash or "").strip().lower() != expediente.payload_version_hash:
            raise OnboardingWorkflowError("VERSION_HASH_MISMATCH_AUDITORIA")

        with self._sql.transaction() as tx:
            auth_row = self._sql.autorizaciones.crear_o_reemplazar_autorizacion(
                expediente=expediente,
                usuario_solicitante_id=expediente.solicitante_id,
                tx=tx,
            )
            if expediente.tarea_activa_ref:
                self._sql.tareas.cerrar_tarea_obsoleta(
                    codigo_tarea=expediente.tarea_activa_ref,
                    motivo="Validada por Auditor",
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )
            rol_dest = "DIRECTOR_GENERAL" if expediente.tipo_alta == TipoAltaMaestra.PROVEEDOR else "AUTORIDAD_COMPETENTE"
            tarea = self._sql.tareas.crear_tarea(
                expediente=expediente,
                etapa="AUTORIZACION_DEFINITIVA",
                rol_destino=rol_dest,
                titulo=f"[AUTORIZAR] {expediente.tipo_alta.value} {expediente.folio} (v{expediente.version_numero})",
                descripcion=f"Autorizacion SQL #{auth_row['AutorizacionID']} lista para resolucion definitiva.",
                creado_por_usuario_id=actor.usuario_id,
                tx=tx,
            )
            updated = replace(
                expediente,
                estado=EstadoSolicitudAlta.VALIDADA_AUDITOR,
                auditor_id=actor.usuario_id,
                auditor_email=actor.normalized_email,
                validacion_auditor_version_hash=expediente.payload_version_hash,
                autorizacion_sql_id=int(auth_row["AutorizacionID"]),
                autorizacion_sql_folio=str(auth_row.get("FolioAutorizacion") or ""),
                observaciones_auditoria=(),
                tarea_activa_ref=tarea.idempotency_key,
                actualizado_en_utc=utc_now_iso(),
            )
            if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
                self._sql.crm.actualizar_estado_con_concurrencia(
                    tx=tx,
                    solicitud_id=expediente.expediente_id,
                    estado_esperado=expediente.estado,
                    expediente_nuevo=updated,
                    actor=actor,
                    comentario=f"{comentario} (v{expediente.version_numero}, hash={expediente.payload_version_hash[:12]})",
                )
            else:
                self._sql.tareas.registrar_checkpoint_estado_proveedor(
                    expediente=updated,
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )

        notifs = self._sql.notificaciones.emitir(
            expediente=updated,
            evento="ALTA_VALIDADA_PENDIENTE_AUTORIZACION",
            resumen=f"Expediente {updated.folio} (v{updated.version_numero}) validado por Auditor; requiere autorizacion oficial.",
        )
        return updated, notifs

    # Rejection by Auditor or Authority (atomic)
    def rechazar_expediente(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        actor: ActorAutenticadoSQL,
        motivo: str,
        como_auditor: bool = True,
    ) -> tuple[ExpedienteAltaCanonico, list[IntencionNotificacionAlta]]:
        if len(str(motivo or "").strip()) < 5:
            raise OnboardingWorkflowError("MOTIVO_RECHAZO_REQUERIDO")
        if como_auditor:
            verificar_auditor(actor, empresa_id=expediente.empresa_id, expediente=expediente)
        else:
            verificar_autoridad_definitiva(
                actor,
                empresa_id=expediente.empresa_id,
                expediente=expediente,
                authority_provider=self._authority,
            )
        self._assert_transition(expediente, EstadoSolicitudAlta.RECHAZADA)

        updated = replace(
            expediente,
            estado=EstadoSolicitudAlta.RECHAZADA,
            autorizacion_version_hash=None,
            autorizacion_evidencia=None,
            tarea_activa_ref=None,
            actualizado_en_utc=utc_now_iso(),
        )
        with self._sql.transaction() as tx:
            if expediente.autorizacion_sql_id is not None:
                self._sql.autorizaciones.resolver_autorizacion(
                    autorizacion_id=expediente.autorizacion_sql_id,
                    usuario_autorizador_id=actor.usuario_id,
                    aprobar=False,
                    comentario=motivo.strip(),
                    tx=tx,
                )
            if expediente.tarea_activa_ref:
                self._sql.tareas.cerrar_tarea_obsoleta(
                    codigo_tarea=expediente.tarea_activa_ref,
                    motivo=f"Rechazada: {motivo.strip()}",
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )
            if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
                self._sql.crm.actualizar_estado_con_concurrencia(
                    tx=tx,
                    solicitud_id=expediente.expediente_id,
                    estado_esperado=expediente.estado,
                    expediente_nuevo=updated,
                    actor=actor,
                    comentario=f"Rechazada: {motivo.strip()}",
                    motivo_rechazo=motivo.strip(),
                )
            else:
                self._sql.tareas.registrar_checkpoint_estado_proveedor(
                    expediente=updated,
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )

        notifs = self._sql.notificaciones.emitir(
            expediente=updated,
            evento="ALTA_RECHAZADA",
            resumen=f"Expediente {updated.folio} rechazado: {motivo.strip()}",
        )
        return updated, notifs

    # 4. Competent Authority (MANDATORILY Director General for Proveedores) authorizes definitive version
    #    EDARSAHUB becomes authoritative atomically upon definitive SQL approval!
    def autorizar_version_definitiva(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        actor: ActorAutenticadoSQL,
        expected_version_hash: str,
        now_utc: datetime | None = None,
    ) -> tuple[ExpedienteAltaCanonico, list[IntencionNotificacionAlta]]:
        if str(expected_version_hash or "").strip().lower() != expediente.payload_version_hash:
            raise OnboardingWorkflowError("VERSION_HASH_INVALIDADA:AUTORIZACION_VERSION_MISMATCH")
        if expediente.autorizacion_sql_id is None:
            raise OnboardingWorkflowError("AUTORIZACION_SQL_PREVIA_NO_REGISTRADA")
        self._assert_transition(expediente, EstadoSolicitudAlta.APROBADA)

        evidencia = verificar_autoridad_definitiva(
            actor,
            empresa_id=expediente.empresa_id,
            expediente=expediente,
            authority_provider=self._authority,
            now_utc=now_utc,
        )

        with self._sql.transaction() as tx:
            catalogos = self._sql.catalogos.cargar_snapshot(tx=tx)
            self._sql.autorizaciones.resolver_autorizacion(
                autorizacion_id=expediente.autorizacion_sql_id,
                usuario_autorizador_id=actor.usuario_id,
                aprobar=True,
                comentario=(
                    "Autorizacion definitiva por Director General acreditado."
                    if evidencia.director_general_verificado
                    else "Autorizacion definitiva por autoridad competente."
                ),
                evidencia=evidencia,
                tx=tx,
            )

            if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
                entidad_id = self._sql.crm.materializar_en_cliente_catalogo(
                    tx=tx,
                    expediente=expediente,
                    catalogos=catalogos,
                    actor=actor,
                )
            else:
                assert expediente.entidad_canonica_id is not None
                entidad_id = expediente.entidad_canonica_id
                self._sql.proveedores.activar_proveedor_en_edarsahub(
                    tx=tx,
                    proveedor_id=entidad_id,
                    catalogos=catalogos,
                )

            if expediente.tarea_activa_ref:
                self._sql.tareas.cerrar_tarea_obsoleta(
                    codigo_tarea=expediente.tarea_activa_ref,
                    motivo="Autorizada definitivamente",
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )

            updated = replace(
                expediente,
                estado=EstadoSolicitudAlta.APROBADA,
                autorizador_id=actor.usuario_id,
                autorizador_email=actor.normalized_email,
                autorizacion_version_hash=expediente.payload_version_hash,
                autorizacion_evidencia=evidencia.to_dict(),
                entidad_canonica_id=entidad_id,
                tarea_activa_ref=None,
                actualizado_en_utc=utc_now_iso(),
            )
            if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
                self._sql.crm.actualizar_estado_con_concurrencia(
                    tx=tx,
                    solicitud_id=expediente.expediente_id,
                    estado_esperado=expediente.estado,
                    expediente_nuevo=updated,
                    actor=actor,
                    comentario=f"Aprobada v{expediente.version_numero}; ClienteID={entidad_id} en EDARSAHUB.",
                    cliente_id_generado=entidad_id,
                )
            else:
                self._sql.tareas.registrar_checkpoint_estado_proveedor(
                    expediente=updated,
                    actor_usuario_id=actor.usuario_id,
                    tx=tx,
                )

        notifs = self._sql.notificaciones.emitir(
            expediente=updated,
            evento="ALTA_AUTORIZADA_EDARSAHUB_AUTORITATIVO",
            resumen=(
                f"Expediente {updated.folio} (v{updated.version_numero}) autorizado definitivamente; "
                f"registro canonico ID={entidad_id} activo en EDARSAHUB."
            ),
        )
        return updated, notifs

    # 5. Independent per-destination external execution, verification, persistent idempotency & partial recovery
    def ejecutar_y_conciliar_destinos(
        self,
        *,
        expediente: ExpedienteAltaCanonico,
        actor_ejecutor: ActorAutenticadoSQL,
        destinos_objetivo: Sequence[SistemaDestinoAlta] | None = None,
        now_utc: datetime | None = None,
    ) -> tuple[ExpedienteAltaCanonico, list[ResultadoIntegracionExterna], list[IntencionNotificacionAlta]]:
        # Always reload latest persisted destination states from SQL so restart recovery is 100% authoritative!
        persisted = self.recuperar_expediente(
            expediente_id=expediente.expediente_id,
            tipo_alta=expediente.tipo_alta,
        )
        # Keep caller's exact version check if caller passed an older stale object!
        if persisted.payload_version_hash != expediente.payload_version_hash:
            raise AuthorityPolicyError("EXPEDIENTE_VERSION_DESACTUALIZADA_EN_EJECUCION")
        expediente = persisted
        verificar_ejecutor(actor_ejecutor, empresa_id=expediente.empresa_id)

        if expediente.estado not in {
            EstadoSolicitudAlta.APROBADA,
            EstadoSolicitudAlta.RECONCILIACION_PARCIAL,
            EstadoSolicitudAlta.BLOQUEADA_ACREDITACION_EXTERNA,
            EstadoSolicitudAlta.ERROR_EJECUCION,
        }:
            raise OnboardingWorkflowError(f"EXPEDIENTE_NO_EJECUTABLE:{expediente.estado.value}")
        if expediente.entidad_canonica_id is None:
            raise OnboardingWorkflowError("REGISTRO_AUTORITATIVO_EDARSAHUB_FALTANTE")

        snapshot_auth = self._sql.autorizaciones.obtener_autorizacion_vigente(expediente=expediente)
        revalidar_vigencia_autorizacion_pre_ejecucion(
            expediente=expediente,
            snapshot_autorizacion_sql=snapshot_auth,
            authority_provider=self._authority,
            now_utc=now_utc,
        )

        catalogos = self._sql.catalogos.cargar_snapshot()
        target_systems = tuple(destinos_objetivo) if destinos_objetivo else expediente.sistemas_destino
        nuevos_estados: dict[str, EstadoIntegracionDestino] = dict(expediente.estados_destinos)
        resultados: list[ResultadoIntegracionExterna] = []

        for destino in target_systems:
            if destino not in expediente.sistemas_destino:
                raise OnboardingWorkflowError(f"DESTINO_NO_AUTORIZADO_EN_EXPEDIENTE:{destino.value}")
            idem_key = self._destination_idempotency_key(expediente, destino)
            prev_dest = nuevos_estados.get(destino.value)

            # Persistent idempotency by (solicitud, payload_version_hash, destino): survives restarts!
            if (
                prev_dest is not None
                and prev_dest.idempotency_key == idem_key
                and prev_dest.estatus_sincronizacion_desc == "OK"
                and prev_dest.verificado_post_escritura is True
                and prev_dest.clave_externa
            ):
                resultados.append(
                    ResultadoIntegracionExterna(
                        sistema_destino=destino.value,
                        sistema_integracion_id=prev_dest.sistema_integracion_id,
                        tabla_destino=prev_dest.tabla_destino,
                        estatus="OMITIDO_IDEMPOTENTE",
                        clave_externa=prev_dest.clave_externa,
                        verificado_post_escritura=True,
                        estatus_sincronizacion_desc="OK",
                        estatus_sincronizacion_id=prev_dest.estatus_sincronizacion_id,
                        detalle=f"Destino {destino.value} ya reconciliado previamente (clave={prev_dest.clave_externa}).",
                    )
                )
                continue

            adapter = self._adaptadores.obtener(destino)
            res = adapter.ejecutar_y_verificar(expediente, catalogos=catalogos, idempotency_key=idem_key)
            resultados.append(res)

            nuevos_estados[destino.value] = EstadoIntegracionDestino(
                sistema_destino=destino.value,
                sistema_integracion_id=res.sistema_integracion_id,
                tabla_destino=res.tabla_destino,
                estatus_sincronizacion_desc=res.estatus_sincronizacion_desc,
                estatus_sincronizacion_id=res.estatus_sincronizacion_id,
                idempotency_key=idem_key,
                clave_externa=res.clave_externa,
                verificado_post_escritura=res.verificado_post_escritura,
                codigo_bloqueo=res.codigo_bloqueo,
                mensaje_error=res.detalle if res.codigo_bloqueo else None,
                actualizado_en_utc=utc_now_iso(),
            )

            # Persist EACH destination immediately & atomically so even a mid-loop crash preserves progress
            # for BOTH Clientes and Proveedores!
            parcial_en_curso = replace(
                expediente,
                estados_destinos=dict(nuevos_estados),
                actualizado_en_utc=utc_now_iso(),
            )
            with self._sql.transaction() as tx:
                if expediente.tipo_alta == TipoAltaMaestra.PROVEEDOR:
                    self._sql.proveedores.upsert_integracion_destino(
                        tx=tx,
                        proveedor_id=expediente.entidad_canonica_id,
                        sistema_id=res.sistema_integracion_id,
                        clave_externa=res.clave_externa,
                        estatus_sync_id=res.estatus_sincronizacion_id,
                        idempotency_key=idem_key,
                        payload_version_hash=expediente.payload_version_hash,
                        verificado_post_escritura=res.verificado_post_escritura,
                        codigo_bloqueo=res.codigo_bloqueo,
                    )
                    self._sql.tareas.registrar_checkpoint_estado_proveedor(
                        expediente=parcial_en_curso,
                        actor_usuario_id=actor_ejecutor.usuario_id,
                        tx=tx,
                    )
                else:
                    self._sql.crm.guardar_checkpoint_destinos_en_curso(
                        tx=tx,
                        solicitud_id=expediente.expediente_id,
                        estado_esperado=expediente.estado,
                        expediente_parcial=parcial_en_curso,
                        actor=actor_ejecutor,
                    )

        all_ok = all(
            (st := nuevos_estados.get(s.value)) is not None
            and st.estatus_sincronizacion_desc == "OK"
            and st.verificado_post_escritura is True
            for s in expediente.sistemas_destino
        )
        some_ok = any(
            (st := nuevos_estados.get(s.value)) is not None
            and st.estatus_sincronizacion_desc == "OK"
            and st.verificado_post_escritura is True
            for s in expediente.sistemas_destino
        )
        any_error = any(
            (st := nuevos_estados.get(s.value)) is not None
            and st.estatus_sincronizacion_desc == "ERROR"
            for s in expediente.sistemas_destino
        )

        if all_ok:
            nuevo_estado = EstadoSolicitudAlta.CONCILIADA
            evento = "ALTA_CONCILIADA_TODOS_DESTINOS"
        elif some_ok:
            nuevo_estado = EstadoSolicitudAlta.RECONCILIACION_PARCIAL
            evento = "ALTA_RECONCILIACION_PARCIAL"
        elif any_error:
            nuevo_estado = EstadoSolicitudAlta.ERROR_EJECUCION
            evento = "ALTA_ERROR_EJECUCION"
        else:
            nuevo_estado = EstadoSolicitudAlta.BLOQUEADA_ACREDITACION_EXTERNA
            evento = "ALTA_BLOQUEADA_ACREDITACION_EXTERNA"

        updated = replace(
            expediente,
            estado=nuevo_estado,
            estados_destinos=nuevos_estados,
            actualizado_en_utc=utc_now_iso(),
        )
        with self._sql.transaction() as tx:
            if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
                self._sql.crm.actualizar_estado_con_concurrencia(
                    tx=tx,
                    solicitud_id=expediente.expediente_id,
                    estado_esperado=expediente.estado,
                    expediente_nuevo=updated,
                    actor=actor_ejecutor,
                    comentario=f"Estado reconciliacion externa: {nuevo_estado.value}",
                )
            else:
                self._sql.tareas.registrar_checkpoint_estado_proveedor(
                    expediente=updated,
                    actor_usuario_id=actor_ejecutor.usuario_id,
                    tx=tx,
                )

        notifs = self._sql.notificaciones.emitir(
            expediente=updated,
            evento=evento,
            resumen=f"Expediente {updated.folio} ({updated.estado.value}) reconciliado por destino.",
        )
        return updated, resultados, notifs
