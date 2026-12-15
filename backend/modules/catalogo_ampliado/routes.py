from datetime import date
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel

from core.rbac_helper_sql import has_full_access
from core.security import get_current_user
from . import document_service as doc_svc
from . import repository as repo
from .canary_delivery import run_notification_canary
from .schemas import (
    AlertaReglaCreate,
    AlertaReglaUpdate,
    DocumentoCreate,
    DocumentoUpdate,
    DocumentoVersionCreate,
    DocumentoVersionRevisionUpdate,
    EmpresaConfiguracionUpdate,
    PersonaCreate,
    PersonaEmpresaRolCreate,
    PersonaEmpresaRolUpdate,
    PersonaUpdate,
    PersonaVinculoCreate,
    RolCorporativoCreate,
    RolCorporativoUpdate,
    TipoDocumentoCreate,
    TipoDocumentoUpdate,
)

router = APIRouter(prefix='/catalogo-ampliado', tags=['Catalogo Ampliado'])

_VALID_VINCULO_TIPOS = frozenset({
    'usuario_id',
    'cliente_id',
    'proveedor_id',
    'contacto_cliente_id',
    'contacto_proveedor_id',
})


def _usuario_id(user: dict) -> int:
    value = user.get('_sql_usuario_id') or user.get('UsuarioID')
    if value is None:
        raise HTTPException(status_code=403, detail='Usuario SQL canonico no resuelto')
    return int(value)


def _gobierno_admin(current_user: dict = Depends(get_current_user)) -> dict:
    if not has_full_access(current_user):
        raise HTTPException(status_code=403, detail='Sin permisos de gobierno corporativo')
    _usuario_id(current_user)
    return current_user


def _assert_empresa(empresa_id: int, require_active: bool = True) -> None:
    if not repo.empresa_existe(empresa_id):
        raise HTTPException(status_code=404, detail='Empresa no encontrada')
    if require_active:
        cfg = repo.get_empresa_configuracion(empresa_id)
        if not cfg or not cfg.get('CatalogoLegalAmpliadoActivo') or not cfg.get('Activo'):
            raise HTTPException(status_code=409, detail='Catalogo legal ampliado no activo para esta empresa')


def _assert_documento_accesible(
    documento_id: int,
    *,
    empresa_id: int | None = None,
    require_active_doc: bool = False,
) -> dict:
    doc = repo.get_documento(documento_id)
    if not doc:
        raise HTTPException(status_code=404, detail='Documento no encontrado')
    if require_active_doc and not doc.get('Activo'):
        raise HTTPException(status_code=404, detail='Documento inactivo o no encontrado')

    estados = repo.get_documento_empresas_estado(documento_id) if hasattr(repo, 'get_documento_empresas_estado') else []
    if not estados:
        raise HTTPException(status_code=409, detail='El documento no tiene una empresa activa vinculada')

    if empresa_id is not None:
        matched = [e for e in estados if int(e['EmpresaID']) == int(empresa_id)]
        if not matched:
            raise HTTPException(status_code=403, detail='El documento no pertenece a la empresa seleccionada')
        if not (matched[0].get('CatalogoLegalAmpliadoActivo') and matched[0].get('ConfiguracionActiva')):
            raise HTTPException(status_code=409, detail='Catalogo legal ampliado no activo para esta empresa')
        return doc

    if not any(e.get('CatalogoLegalAmpliadoActivo') and e.get('ConfiguracionActiva') for e in estados):
        raise HTTPException(status_code=409, detail='Catalogo legal ampliado no activo para la empresa propietaria del documento')
    return doc


def _handle_sql_error(exc: Exception, conflict_msg: str = 'Registro duplicado o referencia invalida') -> None:
    text = str(exc).lower()
    if any(tok in text for tok in ('2627', '2601', 'unique', 'duplicate', 'relacion_activa_duplicada')):
        raise HTTPException(status_code=409, detail=conflict_msg) from exc
    if any(tok in text for tok in ('547', 'foreign key', 'check constraint')):
        raise HTTPException(status_code=422, detail='Referencia canonica o regla de integridad invalida') from exc
    raise HTTPException(status_code=500, detail='Error interno en Gobierno Corporativo') from exc


@router.get('/empresas')
def listar_empresas(current_user: dict = Depends(_gobierno_admin)):
    return {'success': True, 'data': repo.list_empresas_gobierno()}


@router.get('/empresas/{empresa_id}/configuracion')
def empresa_configuracion(empresa_id: int, current_user: dict = Depends(_gobierno_admin)):
    _assert_empresa(empresa_id, False)
    return {'success': True, 'data': repo.get_empresa_configuracion(empresa_id)}


@router.put('/empresas/{empresa_id}/configuracion')
def actualizar_configuracion(empresa_id: int, body: EmpresaConfiguracionUpdate, current_user: dict = Depends(_gobierno_admin)):
    _assert_empresa(empresa_id, False)
    return {
        'success': True,
        'data': repo.upsert_empresa_configuracion(
            empresa_id,
            body.catalogo_legal_ampliado_activo,
            body.dias_alerta_default,
            _usuario_id(current_user),
        ),
    }


@router.get('/personas')
def personas(
    empresa_id: int | None = Query(default=None),
    q: str | None = Query(default=None, max_length=120),
    incluir_inactivos: bool = Query(default=False),
    current_user: dict = Depends(_gobierno_admin),
):
    if empresa_id is not None:
        _assert_empresa(empresa_id)
    if q is None and not incluir_inactivos:
        return {'success': True, 'data': repo.list_personas(empresa_id)}
    return {'success': True, 'data': repo.list_personas(empresa_id, q=q, incluir_inactivos=incluir_inactivos)}


@router.post('/personas', status_code=201)
def crear_persona(body: PersonaCreate, current_user: dict = Depends(_gobierno_admin)):
    try:
        return {'success': True, 'data': repo.create_persona(body.model_dump(), _usuario_id(current_user))}
    except HTTPException:
        raise
    except Exception as exc:
        _handle_sql_error(exc, 'Ya existe una persona registrada con ese RFC o CURP')


@router.put('/personas/{persona_id}')
def actualizar_persona(persona_id: int, body: PersonaUpdate, current_user: dict = Depends(_gobierno_admin)):
    try:
        updated = repo.update_persona(persona_id, body.model_dump(), _usuario_id(current_user))
    except HTTPException:
        raise
    except Exception as exc:
        _handle_sql_error(exc, 'Ya existe otra persona con ese RFC o CURP')
    if not updated:
        raise HTTPException(status_code=404, detail='Persona no encontrada')
    return {'success': True, 'data': updated}


@router.get('/personas/{persona_id}/vinculos')
def listar_vinculos(persona_id: int, current_user: dict = Depends(_gobierno_admin)):
    return {'success': True, 'data': repo.list_vinculos(persona_id)}


@router.post('/personas/{persona_id}/vinculos', status_code=201)
def crear_vinculo(persona_id: int, body: PersonaVinculoCreate, current_user: dict = Depends(_gobierno_admin)):
    data = body.model_dump()
    targets = [data.get(k) for k in ('usuario_id', 'cliente_id', 'proveedor_id', 'contacto_cliente_id', 'contacto_proveedor_id')]
    if sum(v is not None for v in targets)!=1:
        raise HTTPException(status_code=422, detail='Debe indicarse exactamente un destino canonico')
    try:
        return {'success': True, 'data': repo.create_vinculo(persona_id, data, _usuario_id(current_user))}
    except HTTPException:
        raise
    except Exception as exc:
        _handle_sql_error(exc, 'El registro canonico ya se encuentra vinculado a una persona')


@router.delete('/personas/{persona_id}/vinculos/{vinculo_id}')
def desactivar_vinculo(persona_id: int, vinculo_id: int, current_user: dict = Depends(_gobierno_admin)):
    row = repo.deactivate_vinculo(persona_id, vinculo_id)
    if not row:
        raise HTTPException(status_code=404, detail='Vinculo no encontrado')
    return {'success': True, 'data': row}


@router.get('/catalogos/vinculos-destino')
def listar_vinculos_destino(
    tipo: str = Query(...),
    q: str | None = Query(default=None, max_length=120),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: dict = Depends(_gobierno_admin),
):
    if tipo not in _VALID_VINCULO_TIPOS:
        raise HTTPException(status_code=422, detail='Tipo de destino canonico invalido')
    return {'success': True, 'data': repo.list_vinculo_destinos(tipo, q=q, limit=limit)}


@router.get('/roles-corporativos')
def roles(incluir_inactivos: bool = Query(default=False), current_user: dict = Depends(_gobierno_admin)):
    if not incluir_inactivos:
        return {'success': True, 'data': repo.list_roles_catalogo()}
    return {'success': True, 'data': repo.list_roles_catalogo(incluir_inactivos=True)}


@router.post('/roles-corporativos', status_code=201)
def crear_rol_corporativo(body: RolCorporativoCreate, current_user: dict = Depends(_gobierno_admin)):
    try:
        return {'success': True, 'data': repo.create_rol_catalogo(body.model_dump())}
    except HTTPException:
        raise
    except Exception as exc:
        _handle_sql_error(exc, 'Ya existe un rol corporativo con ese codigo')


@router.put('/roles-corporativos/{rol_id}')
def actualizar_rol_corporativo(rol_id: int, body: RolCorporativoUpdate, current_user: dict = Depends(_gobierno_admin)):
    updated = repo.update_rol_catalogo(rol_id, body.model_dump())
    if not updated:
        raise HTTPException(status_code=404, detail='Rol corporativo no encontrado')
    return {'success': True, 'data': updated}


@router.get('/empresas/{empresa_id}/roles')
def listar_empresa_roles(
    empresa_id: int,
    rol_corporativo_id: int | None = Query(default=None),
    incluir_inactivos: bool = Query(default=False),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_empresa(empresa_id)
    return {
        'success': True,
        'data': repo.list_empresa_roles(
            empresa_id,
            rol_corporativo_id=rol_corporativo_id,
            incluir_inactivos=incluir_inactivos,
        ),
    }


@router.post('/empresas/{empresa_id}/roles', status_code=201)
def asignar_rol(empresa_id: int, body: PersonaEmpresaRolCreate, current_user: dict = Depends(_gobierno_admin)):
    _assert_empresa(empresa_id)
    if body.vigente_desde and body.vigente_hasta and body.vigente_hasta < body.vigente_desde:
        raise HTTPException(status_code=422, detail='vigente_hasta no puede ser anterior a vigente_desde')
    if hasattr(repo, 'get_persona'):
        persona = repo.get_persona(body.persona_id)
        if not persona or not persona.get('Activo'):
            raise HTTPException(status_code=404, detail='Persona no encontrada o inactiva')
    if hasattr(repo, 'get_rol_catalogo'):
        rol_cat = repo.get_rol_catalogo(body.rol_corporativo_id)
        if not rol_cat or not rol_cat.get('Activo'):
            raise HTTPException(status_code=422, detail='Rol corporativo no encontrado o inactivo')
    try:
        return {'success': True, 'data': repo.create_empresa_rol(empresa_id, body.model_dump(), _usuario_id(current_user))}
    except HTTPException:
        raise
    except ValueError as exc:
        if str(exc) == 'RELACION_ACTIVA_DUPLICADA':
            raise HTTPException(status_code=409, detail='La persona ya tiene asignado ese rol corporativo activo en esta empresa') from exc
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        _handle_sql_error(exc, 'La persona ya tiene asignado ese rol corporativo activo en esta empresa')


@router.put('/empresas/{empresa_id}/roles/{relacion_id}')
def actualizar_empresa_rol(
    empresa_id: int,
    relacion_id: int,
    body: PersonaEmpresaRolUpdate,
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_empresa(empresa_id)
    if body.vigente_desde and body.vigente_hasta and body.vigente_hasta < body.vigente_desde:
        raise HTTPException(status_code=422, detail='vigente_hasta no puede ser anterior a vigente_desde')
    if body.activo and hasattr(repo, 'get_rol_catalogo'):
        rol_cat = repo.get_rol_catalogo(body.rol_corporativo_id)
        if not rol_cat or not rol_cat.get('Activo'):
            raise HTTPException(status_code=422, detail='Rol corporativo no encontrado o inactivo')
    try:
        updated = repo.update_empresa_rol(empresa_id, relacion_id, body.model_dump())
    except HTTPException:
        raise
    except ValueError as exc:
        if str(exc) == 'RELACION_ACTIVA_DUPLICADA':
            raise HTTPException(status_code=409, detail='Ya existe otra relacion activa para la misma persona y rol en esta empresa') from exc
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:
        _handle_sql_error(exc, 'No se pudo actualizar la relacion corporativa')
    if not updated:
        raise HTTPException(status_code=404, detail='Relacion persona-empresa no encontrada')
    return {'success': True, 'data': updated}


@router.get('/tipos-documento')
def tipos_documento(incluir_inactivos: bool = Query(default=False), current_user: dict = Depends(_gobierno_admin)):
    if not incluir_inactivos:
        return {'success': True, 'data': repo.list_tipos_documento()}
    return {'success': True, 'data': repo.list_tipos_documento(incluir_inactivos=True)}


@router.post('/tipos-documento', status_code=201)
def crear_tipo_documento(body: TipoDocumentoCreate, current_user: dict = Depends(_gobierno_admin)):
    try:
        return {'success': True, 'data': repo.create_tipo_documento(body.model_dump())}
    except HTTPException:
        raise
    except Exception as exc:
        _handle_sql_error(exc, 'Ya existe un tipo de documento con ese codigo')


@router.put('/tipos-documento/{tipo_id}')
def actualizar_tipo_documento(tipo_id: int, body: TipoDocumentoUpdate, current_user: dict = Depends(_gobierno_admin)):
    updated = repo.update_tipo_documento(tipo_id, body.model_dump())
    if not updated:
        raise HTTPException(status_code=404, detail='Tipo de documento no encontrado')
    return {'success': True, 'data': updated}


@router.get('/empresas/{empresa_id}/documentos')
def documentos(
    empresa_id: int,
    propietario_tipo: str | None = Query(default=None),
    tipo_documento_id: int | None = Query(default=None),
    estado_revision: str | None = Query(default=None),
    incluir_inactivos: bool = Query(default=False),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_empresa(empresa_id)
    if propietario_tipo is None and tipo_documento_id is None and estado_revision is None and not incluir_inactivos:
        return {'success': True, 'data': repo.list_documentos(empresa_id)}
    return {
        'success': True,
        'data': repo.list_documentos(
            empresa_id,
            propietario_tipo=propietario_tipo,
            tipo_documento_id=tipo_documento_id,
            estado_revision=estado_revision,
            incluir_inactivos=incluir_inactivos,
        ),
    }


@router.post('/empresas/{empresa_id}/documentos', status_code=201)
def crear_documento(empresa_id: int, body: DocumentoCreate, current_user: dict = Depends(_gobierno_admin)):
    _assert_empresa(empresa_id)
    data = body.model_dump()
    tipo = data['propietario_tipo']

    td = repo.get_tipo_documento(data['tipo_documento_id'])
    if not td or not td.get('Activo'):
        raise HTTPException(status_code=422, detail='Tipo de documento no encontrado o inactivo')
    allowed_owner = str(td.get('PropietarioPermitido') or '').strip().upper()
    if allowed_owner != 'CUALQUIERA' and allowed_owner != tipo:
        raise HTTPException(
            status_code=422,
            detail=f'El tipo de documento solo permite propietario {allowed_owner}',
        )

    if tipo == 'EMPRESA':
        data.update(empresa_id=empresa_id, persona_id=None, persona_empresa_rol_id=None)
    elif tipo == 'PERSONA':
        if not data.get('persona_id'):
            raise HTTPException(status_code=422, detail='persona_id requerido')
        persona = repo.get_persona(int(data['persona_id']))
        if not persona or not persona.get('Activo'):
            raise HTTPException(status_code=404, detail='Persona no encontrada o inactiva')
        if not repo.persona_pertenece_a_empresa(int(data['persona_id']), empresa_id):
            raise HTTPException(status_code=403, detail='La persona no tiene una relacion activa en la empresa seleccionada')
        data.update(empresa_id=None, persona_empresa_rol_id=None)
    else:
        if not data.get('persona_empresa_rol_id'):
            raise HTTPException(status_code=422, detail='persona_empresa_rol_id requerido')
        rel = repo.get_empresa_rol(int(data['persona_empresa_rol_id']))
        if not rel:
            raise HTTPException(status_code=404, detail='Relacion corporativa no encontrada')
        if int(rel['EmpresaID']) != int(empresa_id):
            raise HTTPException(status_code=403, detail='La relacion corporativa no pertenece a la empresa seleccionada')
        if not rel.get('Activo'):
            raise HTTPException(status_code=409, detail='La relacion corporativa se encuentra inactiva')
        data.update(empresa_id=None, persona_id=None)
    try:
        return {'success': True, 'data': repo.create_documento(data, _usuario_id(current_user))}
    except HTTPException:
        raise
    except Exception as exc:
        _handle_sql_error(exc, 'No se pudo registrar el documento')


@router.put('/documentos/{documento_id}')
def actualizar_documento(
    documento_id: int,
    body: DocumentoUpdate,
    empresa_id: int | None = Query(default=None),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_documento_accesible(documento_id, empresa_id=empresa_id, require_active_doc=False)
    updated = repo.update_documento(documento_id, body.model_dump(), _usuario_id(current_user))
    if not updated:
        raise HTTPException(status_code=404, detail='Documento no encontrado')
    return {'success': True, 'data': updated}


@router.get('/documentos/{documento_id}/versiones')
def listar_versiones(
    documento_id: int,
    empresa_id: int | None = Query(default=None),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_documento_accesible(documento_id, empresa_id=empresa_id, require_active_doc=False)
    return {'success': True, 'data': repo.list_documento_versiones(documento_id)}


@router.post('/documentos/{documento_id}/versiones', status_code=201)
def crear_version(
    documento_id: int,
    body: DocumentoVersionCreate,
    empresa_id: int | None = Query(default=None),
    current_user: dict = Depends(_gobierno_admin),
):
    doc = _assert_documento_accesible(documento_id, empresa_id=empresa_id, require_active_doc=True)
    if body.fecha_emision and body.fecha_vencimiento and body.fecha_vencimiento < body.fecha_emision:
        raise HTTPException(status_code=422, detail='fecha_vencimiento invalida')
    tipo_doc_id = doc.get('TipoDocumentoID')
    if tipo_doc_id is not None and hasattr(repo, 'get_tipo_documento'):
        td = repo.get_tipo_documento(int(tipo_doc_id))
        if td and bool(td.get('RequiereVigencia')) and body.fecha_vencimiento is None:
            raise HTTPException(status_code=422, detail='Este tipo documental requiere fecha de vencimiento')
    try:
        return {'success': True, 'data': repo.create_documento_version(documento_id, body.model_dump(), _usuario_id(current_user))}
    except HTTPException:
        raise
    except Exception as exc:
        _handle_sql_error(exc, 'Ya existe una version con el mismo SHA256 para este documento')


@router.post('/documentos/{documento_id}/versiones/upload', status_code=201)
async def subir_version_archivo(
    documento_id: int,
    archivo: UploadFile = File(...),
    fecha_emision: Optional[date] = Form(default=None),
    fecha_vencimiento: Optional[date] = Form(default=None),
    fecha_vencimiento_fuente: Optional[str] = Form(default='CAPTURA'),
    empresa_id: int | None = Query(default=None),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_documento_accesible(documento_id, empresa_id=empresa_id, require_active_doc=True)
    content = await archivo.read()
    try:
        version = doc_svc.upload_documento_version_file(
            documento_id=documento_id,
            filename=archivo.filename or 'documento.pdf',
            content_bytes=content,
            content_type=archivo.content_type,
            fecha_emision=fecha_emision,
            fecha_vencimiento=fecha_vencimiento,
            fecha_vencimiento_fuente=fecha_vencimiento_fuente,
            usuario_id=_usuario_id(current_user),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileExistsError as exc:
        raise HTTPException(status_code=409, detail='Ya existe una version con el mismo SHA256 para este documento') from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        _handle_sql_error(exc, 'Ya existe una version con el mismo archivo para este documento')
    return {'success': True, 'data': version}


@router.get('/documentos/{documento_id}/versiones/{version_id}/archivo')
def descargar_version_archivo(
    documento_id: int,
    version_id: int,
    empresa_id: int | None = Query(default=None),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_documento_accesible(documento_id, empresa_id=empresa_id, require_active_doc=False)
    try:
        data, mime, filename, verified_sha = doc_svc.download_documento_version_file(documento_id, version_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail='Integridad SHA256 invalida: el archivo almacenado no coincide con el registro canonico') from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    return Response(
        content=data,
        media_type=mime,
        headers={
            'Content-Disposition': f'attachment; filename="{filename}"',
            'X-Content-SHA256': verified_sha,
        },
    )


@router.post('/documentos/{documento_id}/versiones/{version_id}/revision')
def revisar_version(
    documento_id: int,
    version_id: int,
    body: DocumentoVersionRevisionUpdate,
    empresa_id: int | None = Query(default=None),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_documento_accesible(documento_id, empresa_id=empresa_id, require_active_doc=True)
    try:
        version = doc_svc.review_documento_version(
            documento_id=documento_id,
            version_id=version_id,
            estado_revision=body.estado_revision,
            motivo=body.motivo,
            usuario_id=_usuario_id(current_user),
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {'success': True, 'data': version}


@router.get('/documentos/{documento_id}/kardex')
def kardex(
    documento_id: int,
    empresa_id: int | None = Query(default=None),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_documento_accesible(documento_id, empresa_id=empresa_id, require_active_doc=False)
    return {'success': True, 'data': repo.get_kardex(documento_id)}


@router.get('/empresas/{empresa_id}/vencimientos')
def vencimientos(
    empresa_id: int,
    dias: int = Query(default=30, ge=0, le=3650),
    incluir_vencidos: bool = Query(default=False),
    incluir_vigentes: bool = Query(default=False),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_empresa(empresa_id)
    if not incluir_vencidos and not incluir_vigentes:
        return {'success': True, 'en_dias': dias, 'data': repo.list_vencimientos(empresa_id, dias)}
    return {
        'success': True,
        'en_dias': dias,
        'data': repo.list_vencimientos(
            empresa_id,
            dias,
            incluir_vencidos=incluir_vencidos,
            incluir_vigentes=incluir_vigentes,
        ),
    }


@router.get('/empresas/{empresa_id}/cumplimiento/resumen')
def cumplimiento_resumen(
    empresa_id: int,
    dias: int = Query(default=30, ge=0, le=3650),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_empresa(empresa_id)
    return {'success': True, 'data': repo.get_cumplimiento_resumen(empresa_id, dias)}


@router.get('/empresas/{empresa_id}/alertas/reglas')
def reglas_alerta(
    empresa_id: int,
    incluir_inactivos: bool = Query(default=False),
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_empresa(empresa_id)
    if not incluir_inactivos:
        return {'success': True, 'data': repo.list_alerta_reglas(empresa_id)}
    return {'success': True, 'data': repo.list_alerta_reglas(empresa_id, incluir_inactivos=True)}


@router.post('/empresas/{empresa_id}/alertas/reglas', status_code=201)
def crear_regla_alerta(empresa_id: int, body: AlertaReglaCreate, current_user: dict = Depends(_gobierno_admin)):
    _assert_empresa(empresa_id)
    try:
        return {'success': True, 'data': repo.create_alerta_regla(empresa_id, body.model_dump(), _usuario_id(current_user))}
    except HTTPException:
        raise
    except Exception as exc:
        _handle_sql_error(exc, 'No se pudo registrar la regla de alerta')


@router.put('/empresas/{empresa_id}/alertas/reglas/{regla_id}')
def actualizar_regla_alerta(
    empresa_id: int,
    regla_id: int,
    body: AlertaReglaUpdate,
    current_user: dict = Depends(_gobierno_admin),
):
    _assert_empresa(empresa_id)
    updated = repo.update_alerta_regla(empresa_id, regla_id, body.model_dump())
    if not updated:
        raise HTTPException(status_code=404, detail='Regla de alerta no encontrada')
    return {'success': True, 'data': updated}


@router.get('/empresas/{empresa_id}/alertas/eventos')
def eventos_alerta(empresa_id: int, limit: int = Query(default=200, ge=1, le=500), current_user: dict = Depends(_gobierno_admin)):
    _assert_empresa(empresa_id)
    return {'success': True, 'data': repo.list_alerta_eventos(empresa_id, limit)}


# Gate 8H-B - canario E2E de notificaciones, solo Development/Preview.
class NotificationCanaryRequest(BaseModel):
    email: str
    whatsapp: str
    canary_key: str
    confirm_real_send: bool = False


@router.post('/notifications/canary')
async def notifications_canary(
    body: NotificationCanaryRequest,
    current_user: dict = Depends(_gobierno_admin),
):
    if not body.confirm_real_send:
        raise HTTPException(status_code=409, detail='Confirmacion explicita requerida para envio real')
    try:
        data = await run_notification_canary(
            email=body.email,
            whatsapp=body.whatsapp,
            canary_key=body.canary_key,
        )
    except RuntimeError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {'success': True, 'data': data}
