"""Servicios documentales de Gobierno Corporativo (revision fail-closed y almacenamiento canonico)."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date
from typing import Any

from core import object_storage
from core.sql_first.db import sql_connection
from . import repository as repo

MAX_DOCUMENT_BYTES = 15 * 1024 * 1024
ALLOWED_MIME_TYPES = frozenset({
    'application/pdf',
    'image/png',
    'image/jpeg',
    'image/webp',
    'application/msword',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    'application/vnd.ms-excel',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'application/xml',
    'text/xml',
    'text/plain',
})
ALLOWED_REVIEW_STATES = frozenset({'VALIDADO', 'RECHAZADO'})
_SAFE_FILENAME_RE = re.compile(r'[^A-Za-z0-9._-]+')


def _sanitize_filename(filename: str) -> str:
    base = (filename or '').replace('\\', '/').split('/')[-1].strip()
    cleaned = _SAFE_FILENAME_RE.sub('_', base).strip('._')
    if not cleaned:
        cleaned = 'documento.bin'
    return cleaned[:180]


def review_documento_version(
    documento_id: int,
    version_id: int,
    estado_revision: str,
    motivo: str | None,
    usuario_id: int,
) -> dict[str, Any]:
    """Actualiza exclusivamente metadatos de revision y registra movimiento inmutable en kardex.

    Nunca modifica contenido binario, SHA256, StorageKey ni NumeroVersion.
    """
    target_state = str(estado_revision or '').strip().upper()
    if target_state not in ALLOWED_REVIEW_STATES:
        raise ValueError('ESTADO_REVISION_INVALIDO')

    motivo_clean = (motivo or '').strip()[:500] or None
    tipo_mov = 'VALIDACION' if target_state == 'VALIDADO' else 'RECHAZO'

    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT DocumentoVersionID, DocumentoID, NumeroVersion, EstadoRevision
            FROM dbo.Gobierno_DocumentoVersion WITH (UPDLOCK, HOLDLOCK)
            WHERE DocumentoID = %s AND DocumentoVersionID = %s
            """,
            [documento_id, version_id],
        )
        existing = cur.fetchone()
        if not existing:
            conn.rollback()
            raise LookupError('VERSION_NO_ENCONTRADA')

        estado_anterior = str(existing[3] or '')
        cur.execute(
            """
            UPDATE dbo.Gobierno_DocumentoVersion
            SET EstadoRevision = %s,
                RevisadoPorUsuarioID = %s,
                FechaRevision = SYSUTCDATETIME()
            OUTPUT INSERTED.*
            WHERE DocumentoID = %s AND DocumentoVersionID = %s
            """,
            [target_state, usuario_id, documento_id, version_id],
        )
        updated = cur.fetchone()
        cols = [d[0] for d in cur.description]
        version = dict(zip(cols, updated))

        detalle = json.dumps(
            {
                'estado_anterior': estado_anterior,
                'estado_nuevo': target_state,
                'motivo': motivo_clean,
            },
            ensure_ascii=False,
        )
        cur.execute(
            """
            INSERT INTO dbo.Gobierno_DocumentoMovimiento(DocumentoID, DocumentoVersionID, TipoMovimiento, DetalleJSON, UsuarioID)
            VALUES(%s, %s, %s, %s, %s)
            """,
            [documento_id, version_id, tipo_mov, detalle, usuario_id],
        )
        conn.commit()
        return version


def upload_documento_version_file(
    *,
    documento_id: int,
    filename: str,
    content_bytes: bytes,
    content_type: str | None,
    fecha_emision: date | None,
    fecha_vencimiento: date | None,
    fecha_vencimiento_fuente: str | None,
    usuario_id: int,
) -> dict[str, Any]:
    """Almacena archivo en object_storage canonico, calcula SHA-256 y crea version append-only."""
    if not content_bytes:
        raise ValueError('ARCHIVO_VACIO')
    if len(content_bytes) > MAX_DOCUMENT_BYTES:
        raise ValueError('ARCHIVO_EXCEDE_TAMANIO_MAXIMO')
    if fecha_emision and fecha_vencimiento and fecha_vencimiento < fecha_emision:
        raise ValueError('FECHA_VENCIMIENTO_INVALIDA')

    doc = repo.get_documento(documento_id)
    if not doc or not doc.get('Activo'):
        raise LookupError('DOCUMENTO_NO_ENCONTRADO')

    tipo_doc_id = doc.get('TipoDocumentoID')
    if tipo_doc_id is not None and hasattr(repo, 'get_tipo_documento'):
        td = repo.get_tipo_documento(int(tipo_doc_id))
        if td and bool(td.get('RequiereVigencia')) and fecha_vencimiento is None:
            raise ValueError('FECHA_VENCIMIENTO_REQUERIDA')

    mime = (content_type or 'application/octet-stream').split(';')[0].strip().lower()
    if mime not in ALLOWED_MIME_TYPES:
        raise ValueError('TIPO_MIME_NO_PERMITIDO')

    fuente = (fecha_vencimiento_fuente or '').strip().upper() or None
    if fuente not in {None, 'CAPTURA', 'OCR', 'SISTEMA'}:
        raise ValueError('FUENTE_VENCIMIENTO_INVALIDA')

    safe_name = _sanitize_filename(filename)
    sha256 = hashlib.sha256(content_bytes).hexdigest().lower()

    if hasattr(repo, 'documento_version_sha_exists') and repo.documento_version_sha_exists(documento_id, sha256):
        raise FileExistsError('VERSION_SHA256_DUPLICADA')

    storage_key = f'catalogo-ampliado/doc-{documento_id}/{sha256[:16]}-{safe_name}'
    object_storage.put_object(storage_key, content_bytes, mime)

    payload = {
        'nombre_archivo': safe_name,
        'storage_key': storage_key,
        'mime_type': mime,
        'tamanio_bytes': len(content_bytes),
        'sha256': sha256,
        'fecha_emision': fecha_emision,
        'fecha_vencimiento': fecha_vencimiento,
        'fecha_vencimiento_fuente': fuente,
        'ocr_texto': None,
        'ocr_metadata_json': None,
        'ocr_confianza': None,
    }
    return repo.create_documento_version(documento_id, payload, usuario_id)


def download_documento_version_file(documento_id: int, version_id: int) -> tuple[bytes, str, str, str]:
    """Recupera binario desde object_storage canonico y verifica integridad SHA-256 fail-closed."""
    version = repo.get_documento_version(documento_id, version_id)
    if not version:
        raise LookupError('VERSION_NO_ENCONTRADA')
    storage_key = str(version.get('StorageKey') or '').strip()
    if not storage_key:
        raise LookupError('ARCHIVO_SIN_STORAGE_KEY')

    expected_sha = str(version.get('SHA256') or '').strip().lower()
    if len(expected_sha) != 64:
        raise ValueError('INTEGRIDAD_SHA256_REGISTRO_INVALIDO')

    data, mime = object_storage.get_object(storage_key)
    actual_sha = hashlib.sha256(data).hexdigest().lower()
    if actual_sha != expected_sha:
        raise ValueError('INTEGRIDAD_SHA256_INVALIDA')

    filename = _sanitize_filename(str(version.get('NombreArchivo') or f'version-{version_id}.bin'))
    return data, str(version.get('MimeType') or mime or 'application/octet-stream'), filename, actual_sha
