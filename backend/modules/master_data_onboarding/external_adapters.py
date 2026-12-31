"""Fail-closed SoftRestaurant & ManagementPro adapters for V1.0 Authorized Onboarding R3.

All system IDs and sync status IDs are supplied dynamically from CatalogoDinamicoSnapshot
(zero hardcoded IDs). Reuses homologation_guard and R3 sql_lab_metadata_policy.
Never opens external writes unless lab isolation, R3 physical schema, homologation,
revocable DBA accreditation, and version-bound write authorization are ALL verified.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Mapping, Protocol

from modules.agent_harness.sql_lab_metadata_policy import (
    LabIsolationAttestation,
    LabMetadataPolicyError,
    verify_lab_isolation_attestation,
)
from modules.integrations_center.homologation_guard import (
    HomologationGuardError,
    domain_homologation_status,
    require_certified_domain,
)

from .contracts import (
    CatalogoDinamicoSnapshot,
    ExpedienteAltaCanonico,
    ResultadoIntegracionExterna,
    SHA256_RE,
    SistemaDestinoAlta,
    TipoAltaMaestra,
)


class ExternalAdapterBlockedError(RuntimeError):
    """Fail-closed gate blocking unaccredited physical writes to SoftRestaurant or ManagementPro."""


@dataclass(frozen=True)
class ContextoEscrituraExterna:
    escritura_fisica_habilitada: bool = False
    esquema_fisico_certificado_r3: bool = False
    evidencia_r3_sha256: str | None = None
    homologation_profile: Mapping[str, Any] | None = None
    lab_attestation: LabIsolationAttestation | Mapping[str, Any] | None = None
    autorizacion_escritura_ref: str | None = None
    autorizacion_escritura_hash: str | None = None
    reversibilidad_verificada: bool = True
    state_root: Path | None = None
    now_utc: datetime | None = None


class EjecutorEscrituraDestino(Protocol):
    def ejecutar_alta_atomica(
        self,
        *,
        sistema: SistemaDestinoAlta,
        tabla_destino: str,
        tipo_alta: TipoAltaMaestra,
        payload_mapeado: Mapping[str, Any],
        expediente_id: str,
        payload_version_hash: str,
        idempotency_key: str,
    ) -> Mapping[str, Any]:
        ...


class AdaptadorAltaExterna:
    sistema: SistemaDestinoAlta
    system_family: str
    perfil_r3_sellado: str
    tabla_clientes: str
    tabla_proveedores: str

    def __init__(
        self,
        *,
        contexto: ContextoEscrituraExterna | None = None,
        ejecutor: EjecutorEscrituraDestino | None = None,
    ) -> None:
        self._contexto = contexto or ContextoEscrituraExterna()
        self._ejecutor = ejecutor

    def tabla_para(self, tipo_alta: TipoAltaMaestra) -> str:
        return self.tabla_clientes if tipo_alta == TipoAltaMaestra.CLIENTE else self.tabla_proveedores

    def dominio_homologacion(self, tipo_alta: TipoAltaMaestra) -> str:
        return "clientes" if tipo_alta == TipoAltaMaestra.CLIENTE else "proveedores"

    def diagnosticar_homologacion(self, tipo_alta: TipoAltaMaestra) -> dict[str, Any]:
        dominio = self.dominio_homologacion(tipo_alta)
        st = domain_homologation_status(self._contexto.homologation_profile, dominio)
        return {
            "sistema": self.sistema.value,
            "perfil_r3_sellado": self.perfil_r3_sellado,
            "dominio": dominio,
            "estatus_homologacion": st.value,
            "certificado": st.value == "CERTIFIED",
        }

    def mapear_payload_externo(self, expediente: ExpedienteAltaCanonico) -> dict[str, Any]:
        raise NotImplementedError

    def _verificar_prerrequisitos_escritura(self, expediente: ExpedienteAltaCanonico) -> LabIsolationAttestation:
        ctx = self._contexto
        if ctx.escritura_fisica_habilitada is not True:
            raise ExternalAdapterBlockedError("EXTERNAL_WRITE_DISABLED_FAIL_CLOSED")
        if (
            ctx.esquema_fisico_certificado_r3 is not True
            or not SHA256_RE.fullmatch(str(ctx.evidencia_r3_sha256 or "").strip().lower())
        ):
            raise ExternalAdapterBlockedError("EXTERNAL_SCHEMA_PHYSICAL_CERTIFICATION_PENDING")
        if ctx.reversibilidad_verificada is not True:
            raise ExternalAdapterBlockedError("EXTERNAL_WRITE_REVERSIBILITY_UNVERIFIED")

        try:
            require_certified_domain(ctx.homologation_profile, self.dominio_homologacion(expediente.tipo_alta))
        except HomologationGuardError as exc:
            raise ExternalAdapterBlockedError(str(exc)) from exc

        try:
            verified_att = verify_lab_isolation_attestation(
                ctx.lab_attestation,
                expected_system_family=self.system_family,
                now_utc=ctx.now_utc,
                state_root=ctx.state_root,
                verify_authority=True,
            )
        except LabMetadataPolicyError as exc:
            raise ExternalAdapterBlockedError(f"EXTERNAL_WRITE_LAB_ACCREDITATION_PENDING:{exc}") from exc

        if not str(ctx.autorizacion_escritura_ref or "").strip():
            raise ExternalAdapterBlockedError("EXTERNAL_WRITE_AUTHORIZATION_REQUIRED")
        if str(ctx.autorizacion_escritura_hash or "").strip().lower() != expediente.payload_version_hash:
            raise ExternalAdapterBlockedError("EXTERNAL_WRITE_AUTHORIZATION_HASH_MISMATCH")
        if self._ejecutor is None:
            raise ExternalAdapterBlockedError("EXTERNAL_WRITE_EXECUTOR_NOT_CONFIGURED")
        return verified_att

    def ejecutar_y_verificar(
        self,
        expediente: ExpedienteAltaCanonico,
        *,
        catalogos: CatalogoDinamicoSnapshot,
        idempotency_key: str,
    ) -> ResultadoIntegracionExterna:
        tabla = self.tabla_para(expediente.tipo_alta)
        sys_id = catalogos.require_sistema_id(self.sistema)
        sync_pendiente_id = catalogos.require_estatus_sync_id("PENDIENTE")
        sync_ok_id = catalogos.require_estatus_sync_id("OK")
        sync_error_id = catalogos.require_estatus_sync_id("ERROR")

        try:
            verified_att = self._verificar_prerrequisitos_escritura(expediente)
        except ExternalAdapterBlockedError as exc:
            return ResultadoIntegracionExterna(
                sistema_destino=self.sistema.value,
                sistema_integracion_id=sys_id,
                tabla_destino=tabla,
                estatus="BLOQUEADO_ACREDITACION",
                clave_externa=None,
                verificado_post_escritura=False,
                estatus_sincronizacion_desc="PENDIENTE",
                estatus_sincronizacion_id=sync_pendiente_id,
                codigo_bloqueo=str(exc),
                detalle=f"Escritura fisica bloqueada fail-closed en {self.sistema.value}.{tabla}: {exc}",
            )

        mapped = self.mapear_payload_externo(expediente)
        raw_res = self._ejecutor.ejecutar_alta_atomica(
            sistema=self.sistema,
            tabla_destino=tabla,
            tipo_alta=expediente.tipo_alta,
            payload_mapeado=mapped,
            expediente_id=expediente.expediente_id,
            payload_version_hash=expediente.payload_version_hash,
            idempotency_key=idempotency_key,
        )
        clave = str(raw_res.get("clave_externa") or "").strip()
        verificado = bool(raw_res.get("verificado_post_escritura", False))
        if not clave or not verificado:
            return ResultadoIntegracionExterna(
                sistema_destino=self.sistema.value,
                sistema_integracion_id=sys_id,
                tabla_destino=tabla,
                estatus="ERROR",
                clave_externa=clave or None,
                verificado_post_escritura=False,
                estatus_sincronizacion_desc="ERROR",
                estatus_sincronizacion_id=sync_error_id,
                codigo_bloqueo="EXTERNAL_POST_WRITE_VERIFICATION_FAILED",
                detalle="La verificacion posterior a la escritura externa no confirmo el registro.",
                evidencia_before_after=dict(raw_res.get("evidencia_before_after") or {}),
            )

        return ResultadoIntegracionExterna(
            sistema_destino=self.sistema.value,
            sistema_integracion_id=sys_id,
            tabla_destino=tabla,
            estatus="EJECUTADO_VERIFICADO",
            clave_externa=clave,
            verificado_post_escritura=True,
            estatus_sincronizacion_desc="OK",
            estatus_sincronizacion_id=sync_ok_id,
            codigo_bloqueo=None,
            detalle=f"Alta ejecutada y verificada en laboratorio acreditado {verified_att.expected_database}.{tabla}.",
            evidencia_before_after={
                **dict(raw_res.get("evidencia_before_after") or {}),
                "attestation_id": verified_att.attestation_id,
                "authorization_ref": verified_att.authorization_ref,
                "evidencia_r3_sha256": self._contexto.evidencia_r3_sha256,
                "perfil_r3_sellado": self.perfil_r3_sellado,
            },
        )


class SoftRestaurantAltaAdapter(AdaptadorAltaExterna):
    sistema = SistemaDestinoAlta.SOFTRESTAURANT
    system_family = "SOFTRESTAURANT"
    perfil_r3_sellado = "LAB_SOFTRESTAURANT_SCHEMA_METADATA_V1"
    tabla_clientes = "dbo.clientes"
    tabla_proveedores = "dbo.proveedores"

    def mapear_payload_externo(self, expediente: ExpedienteAltaCanonico) -> dict[str, Any]:
        p = expediente.payload
        if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
            return {
                "tabla": self.tabla_clientes,
                "llave_esperada": "idcliente",
                "rfc": p.get("rfc"),
                "nombre": p.get("razon_social") or p.get("nombre_comercial"),
                "email": p.get("email_facturacion") or p.get("contacto_principal_email"),
                "telefono": p.get("telefono_facturacion") or p.get("contacto_principal_telefono"),
                "codigo_postal": p.get("codigo_postal"),
            }
        return {
            "tabla": self.tabla_proveedores,
            "llave_esperada": "idproveedor",
            "rfc": p.get("rfc"),
            "nombre": p.get("razon_social") or p.get("nombre_comercial"),
            "email": p.get("email_principal"),
            "telefono": p.get("telefono_principal"),
            "dias_credito": p.get("dias_credito", 0),
        }


class ManagementProAltaAdapter(AdaptadorAltaExterna):
    sistema = SistemaDestinoAlta.MPRO
    system_family = "MANAGEMENTPRO"
    perfil_r3_sellado = "LAB_MANAGEMENTPRO_SCHEMA_METADATA_V1"
    tabla_clientes = "dbo.Cliente"
    tabla_proveedores = "dbo.Proveedor"

    def mapear_payload_externo(self, expediente: ExpedienteAltaCanonico) -> dict[str, Any]:
        p = expediente.payload
        if expediente.tipo_alta == TipoAltaMaestra.CLIENTE:
            return {
                "tabla": self.tabla_clientes,
                "llave_esperada": "Cl_Cve_Cliente",
                "Cl_R_F_C": p.get("rfc"),
                "Cl_Razon_Social": p.get("razon_social"),
                "Cl_Descripcion": p.get("nombre_comercial") or p.get("razon_social"),
                "Cl_Contacto_1": p.get("contacto_principal_nombre"),
                "Cl_Calle": p.get("calle"),
                "Cl_Numero_Exterior": p.get("numero_exterior"),
                "Cl_Numero_Interior": p.get("numero_interior"),
                "Cl_Colonia": p.get("colonia"),
                "Cl_Ciudad": p.get("ciudad"),
                "Cl_Municipio": p.get("municipio"),
                "Cl_Estado": p.get("estado"),
                "Cl_Pais": p.get("pais"),
                "Cl_Codigo_Postal": p.get("codigo_postal"),
            }
        return {
            "tabla": self.tabla_proveedores,
            "llave_esperada": "Pv_Cve_Proveedor",
            "Pv_R_F_C": p.get("rfc"),
            "Pv_Razon_Social": p.get("razon_social"),
            "Pv_Nombre_Comercial": p.get("nombre_comercial") or p.get("razon_social"),
            "Pv_Dias_Credito": p.get("dias_credito", 0),
            "Pv_Limite_Credito": p.get("limite_credito", 0.0),
        }


class RegistroAdaptadoresAlta:
    def __init__(self, adaptadores: Mapping[SistemaDestinoAlta, AdaptadorAltaExterna]) -> None:
        self._adaptadores = dict(adaptadores)

    def obtener(self, sistema: SistemaDestinoAlta) -> AdaptadorAltaExterna:
        adapter = self._adaptadores.get(sistema)
        if adapter is None:
            raise ExternalAdapterBlockedError(f"EXTERNAL_ADAPTER_NOT_REGISTERED:{sistema.value}")
        return adapter


def construir_registro_adaptadores_v1(
    *,
    contexto_sr: ContextoEscrituraExterna | None = None,
    contexto_mpro: ContextoEscrituraExterna | None = None,
    ejecutor_sr: EjecutorEscrituraDestino | None = None,
    ejecutor_mpro: EjecutorEscrituraDestino | None = None,
) -> RegistroAdaptadoresAlta:
    return RegistroAdaptadoresAlta({
        SistemaDestinoAlta.SOFTRESTAURANT: SoftRestaurantAltaAdapter(contexto=contexto_sr, ejecutor=ejecutor_sr),
        SistemaDestinoAlta.MPRO: ManagementProAltaAdapter(contexto=contexto_mpro, ejecutor=ejecutor_mpro),
    })
