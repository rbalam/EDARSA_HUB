from typing import Any, Dict, Optional
from core.sql_first.db import get_sql_connection  # CORREGIDO: era core.database


def _identity_row_matches_claims(
    row: Any,
    direct_id: Optional[int],
    uuid_value: Optional[str],
    email: Optional[str],
) -> bool:
    """
    Valida coherencia cruzada entre los claims recibidos y la fila SQL canónica.
    Cualquier contradicción entre UsuarioID, PublicUUID o Email falla cerrado.
    """
    if not row or len(row) < 4:
        return False
    if not bool(row[3]):
        return False
    try:
        row_uid = int(row[0])
    except Exception:
        return False
    if row_uid <= 0:
        return False

    if direct_id is not None and row_uid != direct_id:
        return False

    row_uuid = str(row[1]).strip().lower() if row[1] else ""
    claim_uuid = str(uuid_value).strip().lower() if uuid_value else ""
    if claim_uuid and row_uuid and row_uuid != claim_uuid:
        return False

    row_email = str(row[2]).strip().lower() if row[2] else ""
    claim_email = str(email).strip().lower() if email else ""
    if claim_email and row_email and row_email != claim_email:
        return False

    return True


def resolve_sql_user_identity(current_user: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """
    Resuelve la identidad canónica desde dbo.Usuario_Catalogo (estrictamente fail-closed).
    Retorna {'usuario_id': int, 'public_uuid': Optional[str], 'email': Optional[str], 'activo': bool}
    únicamente cuando el usuario existe, está activo (Activo = 1) y no hay contradicciones
    entre UsuarioID, PublicUUID y Email. Ante error SQL o ausencia de fila retorna None.
    """
    if not current_user or not isinstance(current_user, dict):
        return None

    if current_user.get("active") is False or current_user.get("Activo") is False:
        return None

    direct_ids = set()
    for key in ("usuario_id", "UsuarioID", "_sql_usuario_id"):
        value = current_user.get(key)
        if value is not None and not isinstance(value, bool) and str(value).strip() != "":
            try:
                candidate = int(value)
                if candidate <= 0:
                    return None
                direct_ids.add(candidate)
            except Exception:
                return None

    if len(direct_ids) > 1:
        return None
    direct_id: Optional[int] = next(iter(direct_ids), None)

    uuid_candidates = set()
    for key in ("public_uuid", "PublicUUID", "uuid", "public_id", "user_uuid"):
        raw = current_user.get(key)
        if raw and str(raw).strip():
            uuid_candidates.add(str(raw).strip().lower())
    if len(uuid_candidates) > 1:
        return None

    uuid_value: Optional[str] = next(iter(uuid_candidates), None)
    if not uuid_value:
        raw_id = current_user.get("id") or current_user.get("user_id")
        if isinstance(raw_id, str) and "-" in raw_id and len(raw_id.strip()) >= 32:
            uuid_value = raw_id.strip()

    email_raw = current_user.get("email") or current_user.get("Email")
    email = str(email_raw).strip() if email_raw and str(email_raw).strip() else None

    if direct_id is None and not uuid_value and not email:
        return None

    try:
        with get_sql_connection() as conn:
            cur = conn.cursor()

            if direct_id is not None:
                cur.execute(
                    """
                    SELECT TOP 1 UsuarioID, PublicUUID, Email, ISNULL(Activo, 0)
                    FROM dbo.Usuario_Catalogo
                    WHERE UsuarioID = %s
                    """,
                    (direct_id,),
                )
                row = cur.fetchone()
                if not row or not _identity_row_matches_claims(row, direct_id, uuid_value, email):
                    return None
                return {
                    "usuario_id": int(row[0]),
                    "public_uuid": str(row[1]).strip() if row[1] else None,
                    "email": str(row[2]).strip() if row[2] else email,
                    "activo": True,
                }

            if uuid_value:
                cur.execute(
                    """
                    SELECT TOP 1 UsuarioID, PublicUUID, Email, ISNULL(Activo, 0)
                    FROM dbo.Usuario_Catalogo
                    WHERE LOWER(CAST(PublicUUID AS NVARCHAR(64))) = LOWER(%s)
                    """,
                    (str(uuid_value),),
                )
                row = cur.fetchone()
                if row:
                    if not _identity_row_matches_claims(row, direct_id, uuid_value, email):
                        return None
                    return {
                        "usuario_id": int(row[0]),
                        "public_uuid": str(row[1]).strip() if row[1] else str(uuid_value),
                        "email": str(row[2]).strip() if row[2] else email,
                        "activo": True,
                    }

            if email:
                cur.execute(
                    """
                    SELECT TOP 1 UsuarioID, PublicUUID, Email, ISNULL(Activo, 0)
                    FROM dbo.Usuario_Catalogo
                    WHERE LOWER(Email) = LOWER(%s)
                    """,
                    (str(email),),
                )
                row = cur.fetchone()
                if row:
                    if not _identity_row_matches_claims(row, direct_id, uuid_value, email):
                        return None
                    return {
                        "usuario_id": int(row[0]),
                        "public_uuid": str(row[1]).strip() if row[1] else None,
                        "email": str(row[2]).strip() if row[2] else str(email),
                        "activo": True,
                    }
    except Exception:
        return None

    return None


def resolve_sql_usuario_id(current_user: Dict) -> Optional[int]:
    """
    Resuelve UsuarioID canónico validado contra dbo.Usuario_Catalogo (fail-closed).
    Si recibe dict, delega exclusivamente a resolve_sql_user_identity para evitar
    confiar en claims no validados o contradictorios.
    """
    if not current_user:
        return None

    if isinstance(current_user, int) and not isinstance(current_user, bool):
        return int(current_user) if current_user > 0 else None

    if not isinstance(current_user, dict):
        return None

    identity = resolve_sql_user_identity(current_user)
    if not identity:
        return None
    return int(identity["usuario_id"])


def enrich_current_user_with_sql_id(current_user: Dict) -> Dict:
    """
    Enriquecer current_user únicamente desde la identidad SQL verificada (fail-closed).
    Si SQL no resuelve un usuario activo y coherente, elimina cualquier ID no verificado
    para impedir bypass aguas abajo.
    """
    if not current_user or not isinstance(current_user, dict):
        return current_user

    identity = resolve_sql_user_identity(current_user)
    if not identity:
        for key in ("usuario_id", "UsuarioID", "_sql_usuario_id"):
            current_user.pop(key, None)
        return current_user

    sql_id = int(identity["usuario_id"])
    pub_uuid = identity.get("public_uuid")

    current_user["usuario_id"] = sql_id
    current_user["UsuarioID"] = sql_id
    current_user["_sql_usuario_id"] = sql_id
    if pub_uuid:
        current_user["public_uuid"] = str(pub_uuid)
        current_user["PublicUUID"] = str(pub_uuid)
    return current_user

# Identificador técnico canónico creado por la migración RBAC de Alertas.
# Es una constante técnica de infraestructura; nunca un UsuarioID fijo.
ALERTAS_SCHEDULER_PRINCIPAL_CODE = "SYS-SCHED-ALERTAS"


class SystemPrincipalResolutionError(RuntimeError):
    """No fue posible resolver de forma inequívoca un principal técnico."""


def resolve_system_principal_current_user(
    codigo_usuario: str,
) -> Dict:
    """
    Resuelve un principal técnico SQL de forma fail-closed.

    Requisitos:
    - CodigoUsuario exacto.
    - Activo.
    - No interactivo (EsUsuarioPortal=0).
    - Bloqueado para login humano.
    - Exactamente una fila.

    Devuelve únicamente la identidad mínima que consume el RBAC.
    """
    code = str(codigo_usuario or "").strip()

    if not code:
        raise SystemPrincipalResolutionError(
            "CodigoUsuario técnico requerido"
        )

    with get_sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT UsuarioID
            FROM dbo.Usuario_Catalogo
            WHERE CodigoUsuario = %s
              AND ISNULL(Activo, 0) = 1
              AND ISNULL(EsUsuarioPortal, 1) = 0
              AND ISNULL(Bloqueado, 0) = 1
            """,
            (code,),
        )
        rows = cur.fetchall()

    if len(rows) != 1:
        raise SystemPrincipalResolutionError(
            "Principal técnico no resoluble de forma única: "
            f"codigo={code!r}, coincidencias={len(rows)}"
        )

    try:
        usuario_id = int(rows[0][0])
    except Exception as exc:
        raise SystemPrincipalResolutionError(
            "UsuarioID inválido para principal técnico"
        ) from exc

    return {
        "UsuarioID": usuario_id,
        "CodigoUsuario": code,
    }


def resolve_alertas_scheduler_current_user() -> Dict:
    """Identidad técnica canónica para los jobs de Alertas Estratégicas."""
    return resolve_system_principal_current_user(
        ALERTAS_SCHEDULER_PRINCIPAL_CODE
    )
