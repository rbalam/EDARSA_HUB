import json
from typing import Any

from core.sql_first.db import fetch_all_dict, fetch_one_dict, sql_connection


def _insert_one(sql: str, params: list[Any]) -> dict[str, Any]:
    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(sql, params)
        row = cur.fetchone()
        cols = [d[0] for d in cur.description] if cur.description else []
        conn.commit()
        return dict(zip(cols, row)) if row else {}


def _clean_upper(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().upper()
    return text or None


def list_empresas_gobierno() -> list[dict[str, Any]]:
    return fetch_all_dict(
        """
        SELECT
            e.EmpresaID,
            e.CodigoEmpresa,
            e.NombreEmpresa,
            e.NombreComercial,
            e.RFC,
            CAST(ISNULL(e.Activo, 0) AS bit) AS EmpresaActiva,
            CAST(ISNULL(cfg.CatalogoLegalAmpliadoActivo, 0) AS bit) AS CatalogoLegalAmpliadoActivo,
            cfg.DiasAlertaDefault,
            CAST(ISNULL(cfg.Activo, 0) AS bit) AS ConfiguracionActiva,
            cfg.FechaActualizacion,
            (
                SELECT COUNT(DISTINCT pr.PersonaID)
                FROM dbo.Gobierno_PersonaEmpresaRol pr
                JOIN dbo.Gobierno_Persona p ON p.PersonaID = pr.PersonaID AND p.Activo = 1
                WHERE pr.EmpresaID = e.EmpresaID AND pr.Activo = 1
            ) AS TotalPersonas,
            (
                SELECT COUNT(DISTINCT d.DocumentoID)
                FROM dbo.Gobierno_Documento d
                LEFT JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID = d.PersonaEmpresaRolID
                WHERE d.Activo = 1
                  AND (
                      d.EmpresaID = e.EmpresaID
                      OR pr.EmpresaID = e.EmpresaID
                      OR (
                          d.PropietarioTipo = 'PERSONA'
                          AND EXISTS (
                              SELECT 1
                              FROM dbo.Gobierno_PersonaEmpresaRol prp
                              WHERE prp.PersonaID = d.PersonaID
                                AND prp.EmpresaID = e.EmpresaID
                                AND prp.Activo = 1
                          )
                      )
                  )
            ) AS TotalDocumentos,
            (
                SELECT COUNT(*)
                FROM dbo.Gobierno_AlertaRegla ar
                WHERE ar.Activo = 1 AND (ar.EmpresaID = e.EmpresaID OR ar.EmpresaID IS NULL)
            ) AS TotalReglasAlerta
        FROM dbo.Sistema_Empresas e
        LEFT JOIN dbo.Gobierno_EmpresaConfiguracion cfg ON cfg.EmpresaID = e.EmpresaID
        WHERE ISNULL(e.Activo, 1) = 1
        ORDER BY e.EmpresaID
        """
    )


def get_empresa_configuracion(empresa_id: int):
    return fetch_one_dict(
        "SELECT EmpresaID,CatalogoLegalAmpliadoActivo,DiasAlertaDefault,Activo,FechaAlta,FechaActualizacion,UsuarioActualizacionID FROM dbo.Gobierno_EmpresaConfiguracion WHERE EmpresaID=%s",
        [empresa_id],
    )


def empresa_existe(empresa_id: int) -> bool:
    return fetch_one_dict("SELECT EmpresaID FROM dbo.Sistema_Empresas WHERE EmpresaID=%s", [empresa_id]) is not None


def upsert_empresa_configuracion(empresa_id: int, activo: bool, dias: int | None, usuario_id: int):
    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """UPDATE dbo.Gobierno_EmpresaConfiguracion SET CatalogoLegalAmpliadoActivo=%s,DiasAlertaDefault=%s,Activo=1,FechaActualizacion=SYSUTCDATETIME(),UsuarioActualizacionID=%s WHERE EmpresaID=%s; IF @@ROWCOUNT=0 INSERT INTO dbo.Gobierno_EmpresaConfiguracion(EmpresaID,CatalogoLegalAmpliadoActivo,DiasAlertaDefault,UsuarioActualizacionID) VALUES(%s,%s,%s,%s);""",
            [activo, dias, usuario_id, empresa_id, empresa_id, activo, dias, usuario_id],
        )
        conn.commit()
    return get_empresa_configuracion(empresa_id)


def get_persona(persona_id: int):
    return fetch_one_dict("SELECT * FROM dbo.Gobierno_Persona WHERE PersonaID=%s", [persona_id])


def persona_pertenece_a_empresa(persona_id: int, empresa_id: int) -> bool:
    return (
        fetch_one_dict(
            "SELECT TOP 1 PersonaEmpresaRolID FROM dbo.Gobierno_PersonaEmpresaRol WHERE PersonaID=%s AND EmpresaID=%s AND Activo=1",
            [persona_id, empresa_id],
        )
        is not None
    )


def list_personas(empresa_id: int | None = None, q: str | None = None, incluir_inactivos: bool = False):
    search = (q or "").strip()
    like = f"%{search}%"
    if empresa_id is None:
        clauses = []
        params: list[Any] = []
        if not incluir_inactivos:
            clauses.append("p.Activo=1")
        if search:
            clauses.append("(p.Nombre LIKE %s OR ISNULL(p.ApellidoPaterno,'') LIKE %s OR ISNULL(p.ApellidoMaterno,'') LIKE %s OR ISNULL(p.RFC,'') LIKE %s OR ISNULL(p.CURP,'') LIKE %s)")
            params.extend([like, like, like, like, like])
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        return fetch_all_dict(
            f"""
            SELECT p.*,
                (SELECT COUNT(*) FROM dbo.Gobierno_PersonaVinculo pv WHERE pv.PersonaID=p.PersonaID AND pv.Activo=1) AS TotalVinculos,
                (SELECT COUNT(*) FROM dbo.Gobierno_PersonaEmpresaRol pr WHERE pr.PersonaID=p.PersonaID AND pr.Activo=1) AS TotalRoles
            FROM dbo.Gobierno_Persona p
            {where_sql}
            ORDER BY p.Activo DESC,p.Nombre,p.ApellidoPaterno,p.PersonaID
            """,
            params,
        )
    clauses = ["r.EmpresaID=%s", "r.Activo=1"]
    params = [empresa_id]
    if not incluir_inactivos:
        clauses.append("p.Activo=1")
    if search:
        clauses.append("(p.Nombre LIKE %s OR ISNULL(p.ApellidoPaterno,'') LIKE %s OR ISNULL(p.ApellidoMaterno,'') LIKE %s OR ISNULL(p.RFC,'') LIKE %s OR ISNULL(p.CURP,'') LIKE %s)")
        params.extend([like, like, like, like, like])
    return fetch_all_dict(
        f"""
        SELECT DISTINCT p.*,
            (SELECT COUNT(*) FROM dbo.Gobierno_PersonaVinculo pv WHERE pv.PersonaID=p.PersonaID AND pv.Activo=1) AS TotalVinculos,
            (SELECT COUNT(*) FROM dbo.Gobierno_PersonaEmpresaRol pr2 WHERE pr2.PersonaID=p.PersonaID AND pr2.EmpresaID=r.EmpresaID AND pr2.Activo=1) AS TotalRolesEmpresa
        FROM dbo.Gobierno_Persona p
        JOIN dbo.Gobierno_PersonaEmpresaRol r ON r.PersonaID=p.PersonaID
        WHERE {' AND '.join(clauses)}
        ORDER BY p.Activo DESC,p.Nombre,p.ApellidoPaterno,p.PersonaID
        """,
        params,
    )


def create_persona(data, usuario_id: int):
    return _insert_one(
        """INSERT INTO dbo.Gobierno_Persona(Nombre,ApellidoPaterno,ApellidoMaterno,RFC,CURP,FechaNacimiento,Nacionalidad,UsuarioActualizacionID) OUTPUT INSERTED.* VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
        [
            data.get('nombre'),
            data.get('apellido_paterno'),
            data.get('apellido_materno'),
            _clean_upper(data.get('rfc')),
            _clean_upper(data.get('curp')),
            data.get('fecha_nacimiento'),
            data.get('nacionalidad'),
            usuario_id,
        ],
    )


def update_persona(persona_id: int, data, usuario_id: int):
    return _insert_one(
        """UPDATE dbo.Gobierno_Persona SET Nombre=%s,ApellidoPaterno=%s,ApellidoMaterno=%s,RFC=%s,CURP=%s,FechaNacimiento=%s,Nacionalidad=%s,Activo=%s,FechaActualizacion=SYSUTCDATETIME(),UsuarioActualizacionID=%s OUTPUT INSERTED.* WHERE PersonaID=%s""",
        [
            data.get('nombre'),
            data.get('apellido_paterno'),
            data.get('apellido_materno'),
            _clean_upper(data.get('rfc')),
            _clean_upper(data.get('curp')),
            data.get('fecha_nacimiento'),
            data.get('nacionalidad'),
            bool(data.get('activo', True)),
            usuario_id,
            persona_id,
        ],
    )


def list_vinculos(persona_id: int):
    return fetch_all_dict(
        """
        SELECT
            pv.VinculoID,
            pv.PersonaID,
            pv.UsuarioID,
            pv.ClienteID,
            pv.ProveedorID,
            pv.ContactoClienteID,
            pv.ContactoProveedorID,
            pv.EsPrincipal,
            pv.Activo,
            pv.FechaAlta,
            pv.UsuarioAltaID,
            CASE
                WHEN pv.UsuarioID IS NOT NULL THEN 'usuario_id'
                WHEN pv.ClienteID IS NOT NULL THEN 'cliente_id'
                WHEN pv.ProveedorID IS NOT NULL THEN 'proveedor_id'
                WHEN pv.ContactoClienteID IS NOT NULL THEN 'contacto_cliente_id'
                ELSE 'contacto_proveedor_id'
            END AS DestinoTipo,
            COALESCE(
                NULLIF(LTRIM(RTRIM(u.NombreCompleto)), ''),
                u.Email,
                NULLIF(LTRIM(RTRIM(c.NombreComercial)), ''),
                c.RazonSocial,
                NULLIF(LTRIM(RTRIM(pr.NombreComercial)), ''),
                pr.RazonSocial,
                LTRIM(RTRIM(ISNULL(cc.Nombre, '') + ' ' + ISNULL(cc.Apellidos, ''))),
                LTRIM(RTRIM(ISNULL(cp.Nombre, '') + ' ' + ISNULL(cp.Apellidos, '')))
            ) AS DestinoEtiqueta,
            COALESCE(u.Email, c.EmailPrincipal, pr.EmailPrincipal, cc.Email, cp.Email) AS DestinoDetalle
        FROM dbo.Gobierno_PersonaVinculo pv
        LEFT JOIN dbo.Usuario_Catalogo u ON u.UsuarioID = pv.UsuarioID
        LEFT JOIN dbo.Cliente_Catalogo c ON c.ClienteID = pv.ClienteID
        LEFT JOIN dbo.Proveedor_Catalogo pr ON pr.ProveedorID = pv.ProveedorID
        LEFT JOIN dbo.Cliente_Contactos cc ON cc.ContactoClienteID = pv.ContactoClienteID
        LEFT JOIN dbo.Proveedor_Contactos cp ON cp.ContactoID = pv.ContactoProveedorID
        WHERE pv.PersonaID = %s AND pv.Activo = 1
        ORDER BY pv.EsPrincipal DESC, pv.VinculoID DESC
        """,
        [persona_id],
    )


def create_vinculo(persona_id: int, data, usuario_id: int):
    return _insert_one(
        """INSERT INTO dbo.Gobierno_PersonaVinculo(PersonaID,UsuarioID,ClienteID,ProveedorID,ContactoClienteID,ContactoProveedorID,EsPrincipal,UsuarioAltaID) OUTPUT INSERTED.* VALUES(%s,%s,%s,%s,%s,%s,%s,%s)""",
        [
            persona_id,
            data.get('usuario_id'),
            data.get('cliente_id'),
            data.get('proveedor_id'),
            data.get('contacto_cliente_id'),
            data.get('contacto_proveedor_id'),
            data.get('es_principal', False),
            usuario_id,
        ],
    )


def deactivate_vinculo(persona_id: int, vinculo_id: int):
    return _insert_one(
        """UPDATE dbo.Gobierno_PersonaVinculo SET Activo=0 OUTPUT INSERTED.* WHERE PersonaID=%s AND VinculoID=%s AND Activo=1""",
        [persona_id, vinculo_id],
    )


def list_vinculo_destinos(tipo: str, q: str | None = None, limit: int = 50):
    limit = max(1, min(int(limit), 100))
    search = (q or "").strip()
    like = f"%{search}%"
    if tipo == 'usuario_id':
        where = "WHERE ISNULL(u.Activo,1)=1"
        params: list[Any] = []
        if search:
            where += " AND (ISNULL(u.NombreCompleto,'') LIKE %s OR ISNULL(u.Email,'') LIKE %s OR ISNULL(u.Username,'') LIKE %s)"
            params.extend([like, like, like])
        return fetch_all_dict(
            f"SELECT TOP {limit} u.UsuarioID AS id, ISNULL(NULLIF(LTRIM(RTRIM(u.NombreCompleto)),''), u.Email) AS label, u.Email AS detail FROM dbo.Usuario_Catalogo u {where} ORDER BY label, u.UsuarioID",
            params,
        )
    if tipo == 'cliente_id':
        where = "WHERE ISNULL(c.Activo,1)=1"
        params = []
        if search:
            where += " AND (ISNULL(c.RazonSocial,'') LIKE %s OR ISNULL(c.NombreComercial,'') LIKE %s OR ISNULL(c.RFC,'') LIKE %s)"
            params.extend([like, like, like])
        return fetch_all_dict(
            f"SELECT TOP {limit} c.ClienteID AS id, ISNULL(NULLIF(LTRIM(RTRIM(c.NombreComercial)),''), c.RazonSocial) AS label, ISNULL(c.RFC, c.EmailPrincipal) AS detail FROM dbo.Cliente_Catalogo c {where} ORDER BY label, c.ClienteID",
            params,
        )
    if tipo == 'proveedor_id':
        where = "WHERE ISNULL(p.Activo,1)=1"
        params = []
        if search:
            where += " AND (ISNULL(p.RazonSocial,'') LIKE %s OR ISNULL(p.NombreComercial,'') LIKE %s OR ISNULL(p.RFC,'') LIKE %s)"
            params.extend([like, like, like])
        return fetch_all_dict(
            f"SELECT TOP {limit} p.ProveedorID AS id, ISNULL(NULLIF(LTRIM(RTRIM(p.NombreComercial)),''), p.RazonSocial) AS label, ISNULL(p.RFC, p.EmailPrincipal) AS detail FROM dbo.Proveedor_Catalogo p {where} ORDER BY label, p.ProveedorID",
            params,
        )
    if tipo == 'contacto_cliente_id':
        where = "WHERE ISNULL(cc.Activo,1)=1"
        params = []
        if search:
            where += " AND (ISNULL(cc.Nombre,'') LIKE %s OR ISNULL(cc.Apellidos,'') LIKE %s OR ISNULL(cc.Email,'') LIKE %s)"
            params.extend([like, like, like])
        return fetch_all_dict(
            f"SELECT TOP {limit} cc.ContactoClienteID AS id, LTRIM(RTRIM(ISNULL(cc.Nombre,'') + ' ' + ISNULL(cc.Apellidos,''))) AS label, ISNULL(cc.Email, cc.Puesto) AS detail FROM dbo.Cliente_Contactos cc {where} ORDER BY label, cc.ContactoClienteID",
            params,
        )
    if tipo == 'contacto_proveedor_id':
        where = "WHERE ISNULL(cp.Activo,1)=1"
        params = []
        if search:
            where += " AND (ISNULL(cp.Nombre,'') LIKE %s OR ISNULL(cp.Apellidos,'') LIKE %s OR ISNULL(cp.Email,'') LIKE %s)"
            params.extend([like, like, like])
        return fetch_all_dict(
            f"SELECT TOP {limit} cp.ContactoID AS id, LTRIM(RTRIM(ISNULL(cp.Nombre,'') + ' ' + ISNULL(cp.Apellidos,''))) AS label, ISNULL(cp.Email, cp.Puesto) AS detail FROM dbo.Proveedor_Contactos cp {where} ORDER BY label, cp.ContactoID",
            params,
        )
    raise ValueError('DESTINO_VINCULO_INVALIDO')


def list_roles_catalogo(incluir_inactivos: bool = False):
    if incluir_inactivos:
        return fetch_all_dict("SELECT * FROM dbo.Gobierno_RolCorporativoCatalogo ORDER BY Activo DESC,Nombre,RolCorporativoID")
    return fetch_all_dict("SELECT * FROM dbo.Gobierno_RolCorporativoCatalogo WHERE Activo=1 ORDER BY Nombre,RolCorporativoID")


def get_rol_catalogo(rol_id: int):
    return fetch_one_dict("SELECT * FROM dbo.Gobierno_RolCorporativoCatalogo WHERE RolCorporativoID=%s", [rol_id])


def create_rol_catalogo(data):
    return _insert_one(
        """INSERT INTO dbo.Gobierno_RolCorporativoCatalogo(Codigo,Nombre,RequiereParticipacion,RequiereFacultades) OUTPUT INSERTED.* VALUES(%s,%s,%s,%s)""",
        [
            _clean_upper(data['codigo']),
            data['nombre'].strip(),
            bool(data.get('requiere_participacion', False)),
            bool(data.get('requiere_facultades', False)),
        ],
    )


def update_rol_catalogo(rol_id: int, data):
    return _insert_one(
        """UPDATE dbo.Gobierno_RolCorporativoCatalogo SET Nombre=%s,RequiereParticipacion=%s,RequiereFacultades=%s,Activo=%s OUTPUT INSERTED.* WHERE RolCorporativoID=%s""",
        [
            data['nombre'].strip(),
            bool(data.get('requiere_participacion', False)),
            bool(data.get('requiere_facultades', False)),
            bool(data.get('activo', True)),
            rol_id,
        ],
    )


def get_empresa_rol(relacion_id: int):
    return fetch_one_dict("SELECT * FROM dbo.Gobierno_PersonaEmpresaRol WHERE PersonaEmpresaRolID=%s", [relacion_id])


def list_empresa_roles(empresa_id: int, rol_corporativo_id: int | None = None, incluir_inactivos: bool = False):
    clauses = ["pr.EmpresaID=%s"]
    params: list[Any] = [empresa_id]
    if not incluir_inactivos:
        clauses.append("pr.Activo=1")
    if rol_corporativo_id is not None:
        clauses.append("pr.RolCorporativoID=%s")
        params.append(rol_corporativo_id)
    return fetch_all_dict(
        f"""
        SELECT
            pr.*,
            p.Nombre AS PersonaNombre,
            p.ApellidoPaterno AS PersonaApellidoPaterno,
            p.ApellidoMaterno AS PersonaApellidoMaterno,
            p.RFC AS PersonaRFC,
            rc.Codigo AS RolCodigo,
            rc.Nombre AS RolNombre,
            rc.RequiereParticipacion,
            rc.RequiereFacultades
        FROM dbo.Gobierno_PersonaEmpresaRol pr
        JOIN dbo.Gobierno_Persona p ON p.PersonaID = pr.PersonaID
        JOIN dbo.Gobierno_RolCorporativoCatalogo rc ON rc.RolCorporativoID = pr.RolCorporativoID
        WHERE {' AND '.join(clauses)}
        ORDER BY pr.Activo DESC, rc.Nombre, p.Nombre, pr.PersonaEmpresaRolID
        """,
        params,
    )


def create_empresa_rol(empresa_id: int, data, usuario_id: int):
    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT TOP 1 PersonaEmpresaRolID
            FROM dbo.Gobierno_PersonaEmpresaRol WITH (UPDLOCK, HOLDLOCK)
            WHERE PersonaID=%s AND EmpresaID=%s AND RolCorporativoID=%s AND Activo=1
            """,
            [data['persona_id'], empresa_id, data['rol_corporativo_id']],
        )
        if cur.fetchone() is not None:
            conn.rollback()
            raise ValueError('RELACION_ACTIVA_DUPLICADA')
        cur.execute(
            """INSERT INTO dbo.Gobierno_PersonaEmpresaRol(PersonaID,EmpresaID,RolCorporativoID,CargoDetalle,ParticipacionPct,Facultades,VigenteDesde,VigenteHasta,UsuarioAltaID) OUTPUT INSERTED.* VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            [
                data['persona_id'],
                empresa_id,
                data['rol_corporativo_id'],
                data.get('cargo_detalle'),
                data.get('participacion_pct'),
                data.get('facultades'),
                data.get('vigente_desde'),
                data.get('vigente_hasta'),
                usuario_id,
            ],
        )
        row = cur.fetchone()
        cols = [d[0] for d in cur.description] if cur.description else []
        conn.commit()
        return dict(zip(cols, row)) if row else {}


def update_empresa_rol(empresa_id: int, relacion_id: int, data):
    activo_nuevo = bool(data.get('activo', True))
    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT PersonaEmpresaRolID, PersonaID, EmpresaID, RolCorporativoID, Activo
            FROM dbo.Gobierno_PersonaEmpresaRol WITH (UPDLOCK, HOLDLOCK)
            WHERE EmpresaID=%s AND PersonaEmpresaRolID=%s
            """,
            [empresa_id, relacion_id],
        )
        existing = cur.fetchone()
        if not existing:
            conn.rollback()
            return {}
        persona_id = int(existing[1])
        if activo_nuevo:
            cur.execute(
                """
                SELECT TOP 1 PersonaEmpresaRolID
                FROM dbo.Gobierno_PersonaEmpresaRol WITH (UPDLOCK, HOLDLOCK)
                WHERE PersonaID=%s AND EmpresaID=%s AND RolCorporativoID=%s AND Activo=1 AND PersonaEmpresaRolID<>%s
                """,
                [persona_id, empresa_id, data['rol_corporativo_id'], relacion_id],
            )
            if cur.fetchone() is not None:
                conn.rollback()
                raise ValueError('RELACION_ACTIVA_DUPLICADA')
        cur.execute(
            """UPDATE dbo.Gobierno_PersonaEmpresaRol SET RolCorporativoID=%s,CargoDetalle=%s,ParticipacionPct=%s,Facultades=%s,VigenteDesde=%s,VigenteHasta=%s,Activo=%s OUTPUT INSERTED.* WHERE EmpresaID=%s AND PersonaEmpresaRolID=%s""",
            [
                data['rol_corporativo_id'],
                data.get('cargo_detalle'),
                data.get('participacion_pct'),
                data.get('facultades'),
                data.get('vigente_desde'),
                data.get('vigente_hasta'),
                activo_nuevo,
                empresa_id,
                relacion_id,
            ],
        )
        row = cur.fetchone()
        cols = [d[0] for d in cur.description] if cur.description else []
        conn.commit()
        return dict(zip(cols, row)) if row else {}


def list_tipos_documento(incluir_inactivos: bool = False):
    if incluir_inactivos:
        return fetch_all_dict("SELECT * FROM dbo.Gobierno_TipoDocumento ORDER BY Activo DESC,Nombre,TipoDocumentoID")
    return fetch_all_dict("SELECT * FROM dbo.Gobierno_TipoDocumento WHERE Activo=1 ORDER BY Nombre,TipoDocumentoID")


def get_tipo_documento(tipo_id: int):
    return fetch_one_dict("SELECT * FROM dbo.Gobierno_TipoDocumento WHERE TipoDocumentoID=%s", [tipo_id])


def create_tipo_documento(data):
    return _insert_one(
        """INSERT INTO dbo.Gobierno_TipoDocumento(Codigo,Nombre,PropietarioPermitido,RequiereVigencia,Sensibilidad) OUTPUT INSERTED.* VALUES(%s,%s,%s,%s,%s)""",
        [
            _clean_upper(data['codigo']),
            data['nombre'].strip(),
            data['propietario_permitido'],
            bool(data.get('requiere_vigencia', False)),
            data['sensibilidad'],
        ],
    )


def update_tipo_documento(tipo_id: int, data):
    return _insert_one(
        """UPDATE dbo.Gobierno_TipoDocumento SET Nombre=%s,PropietarioPermitido=%s,RequiereVigencia=%s,Sensibilidad=%s,Activo=%s OUTPUT INSERTED.* WHERE TipoDocumentoID=%s""",
        [
            data['nombre'].strip(),
            data['propietario_permitido'],
            bool(data.get('requiere_vigencia', False)),
            data['sensibilidad'],
            bool(data.get('activo', True)),
            tipo_id,
        ],
    )


def get_documento_empresas_estado(documento_id: int) -> list[dict[str, Any]]:
    return fetch_all_dict(
        """
        WITH DocEmpresas AS (
            SELECT d.EmpresaID AS EmpresaID
            FROM dbo.Gobierno_Documento d
            WHERE d.DocumentoID = %s AND d.PropietarioTipo = 'EMPRESA' AND d.EmpresaID IS NOT NULL
            UNION
            SELECT pr.EmpresaID AS EmpresaID
            FROM dbo.Gobierno_Documento d
            JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID = d.PersonaEmpresaRolID
            WHERE d.DocumentoID = %s AND d.PropietarioTipo = 'RELACION'
            UNION
            SELECT DISTINCT prp.EmpresaID AS EmpresaID
            FROM dbo.Gobierno_Documento d
            JOIN dbo.Gobierno_PersonaEmpresaRol prp ON prp.PersonaID = d.PersonaID AND prp.Activo = 1
            WHERE d.DocumentoID = %s AND d.PropietarioTipo = 'PERSONA'
        )
        SELECT
            de.EmpresaID,
            CAST(ISNULL(cfg.CatalogoLegalAmpliadoActivo, 0) AS bit) AS CatalogoLegalAmpliadoActivo,
            CAST(ISNULL(cfg.Activo, 0) AS bit) AS ConfiguracionActiva
        FROM DocEmpresas de
        LEFT JOIN dbo.Gobierno_EmpresaConfiguracion cfg ON cfg.EmpresaID = de.EmpresaID
        ORDER BY de.EmpresaID
        """,
        [documento_id, documento_id, documento_id],
    )


def list_documentos(
    empresa_id: int,
    propietario_tipo: str | None = None,
    tipo_documento_id: int | None = None,
    estado_revision: str | None = None,
    incluir_inactivos: bool = False,
):
    clauses = [
        """(
            d.EmpresaID=%s
            OR pr.EmpresaID=%s
            OR (
                d.PropietarioTipo='PERSONA'
                AND EXISTS (
                    SELECT 1 FROM dbo.Gobierno_PersonaEmpresaRol prp
                    WHERE prp.PersonaID=d.PersonaID AND prp.EmpresaID=%s AND prp.Activo=1
                )
            )
        )""",
    ]
    params: list[Any] = [empresa_id, empresa_id, empresa_id]
    if not incluir_inactivos:
        clauses.append("d.Activo=1")
    if propietario_tipo:
        clauses.append("d.PropietarioTipo=%s")
        params.append(propietario_tipo)
    if tipo_documento_id is not None:
        clauses.append("d.TipoDocumentoID=%s")
        params.append(tipo_documento_id)
    if estado_revision:
        clauses.append("v.EstadoRevision=%s")
        params.append(estado_revision)
    return fetch_all_dict(
        f"""
        SELECT
            d.*,
            td.Codigo TipoDocumentoCodigo,
            td.Nombre TipoDocumentoNombre,
            td.PropietarioPermitido,
            td.RequiereVigencia,
            td.Sensibilidad,
            LTRIM(RTRIM(ISNULL(p_own.Nombre,'') + ' ' + ISNULL(p_own.ApellidoPaterno,''))) AS PropietarioPersonaNombre,
            rc.Nombre AS PropietarioRolNombre,
            v.DocumentoVersionID,
            v.NumeroVersion,
            v.NombreArchivo,
            v.StorageKey,
            v.MimeType,
            v.TamanioBytes,
            v.SHA256,
            v.FechaEmision,
            v.FechaVencimiento,
            v.FechaVencimientoFuente,
            v.EstadoRevision,
            v.RevisadoPorUsuarioID,
            v.FechaRevision,
            v.OCRConfianza
        FROM dbo.Gobierno_Documento d
        JOIN dbo.Gobierno_TipoDocumento td ON td.TipoDocumentoID=d.TipoDocumentoID
        OUTER APPLY (
            SELECT TOP 1 dv.*
            FROM dbo.Gobierno_DocumentoVersion dv
            WHERE dv.DocumentoID=d.DocumentoID
            ORDER BY dv.NumeroVersion DESC
        ) v
        LEFT JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID=d.PersonaEmpresaRolID
        LEFT JOIN dbo.Gobierno_RolCorporativoCatalogo rc ON rc.RolCorporativoID=pr.RolCorporativoID
        LEFT JOIN dbo.Gobierno_Persona p_own ON p_own.PersonaID=COALESCE(d.PersonaID, pr.PersonaID)
        WHERE {' AND '.join(clauses)}
        ORDER BY d.Activo DESC, d.Titulo, d.DocumentoID
        """,
        params,
    )


def get_documento(documento_id: int):
    return fetch_one_dict("SELECT * FROM dbo.Gobierno_Documento WHERE DocumentoID=%s", [documento_id])


def create_documento(data, usuario_id: int):
    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """INSERT INTO dbo.Gobierno_Documento(TipoDocumentoID,PropietarioTipo,PersonaID,EmpresaID,PersonaEmpresaRolID,Titulo,UsuarioAltaID) OUTPUT INSERTED.* VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            [
                data['tipo_documento_id'],
                data['propietario_tipo'],
                data.get('persona_id'),
                data.get('empresa_id'),
                data.get('persona_empresa_rol_id'),
                data['titulo'],
                usuario_id,
            ],
        )
        row = cur.fetchone()
        cols = [d[0] for d in cur.description]
        doc = dict(zip(cols, row))
        cur.execute(
            "INSERT INTO dbo.Gobierno_DocumentoMovimiento(DocumentoID,TipoMovimiento,UsuarioID) VALUES(%s,%s,%s)",
            [doc['DocumentoID'], 'CREACION', usuario_id],
        )
        conn.commit()
        return doc


def update_documento(documento_id: int, data, usuario_id: int):
    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """UPDATE dbo.Gobierno_Documento SET Titulo=%s,Estado=%s,Activo=%s OUTPUT INSERTED.* WHERE DocumentoID=%s""",
            [data['titulo'].strip(), data['estado'], bool(data.get('activo', True)), documento_id],
        )
        row = cur.fetchone()
        if not row:
            conn.rollback()
            return {}
        cols = [d[0] for d in cur.description]
        doc = dict(zip(cols, row))
        detalle = json.dumps({'titulo': doc['Titulo'], 'estado': doc['Estado'], 'activo': bool(doc['Activo'])}, ensure_ascii=False)
        cur.execute(
            "INSERT INTO dbo.Gobierno_DocumentoMovimiento(DocumentoID,TipoMovimiento,DetalleJSON,UsuarioID) VALUES(%s,%s,%s,%s)",
            [documento_id, 'ACTUALIZACION', detalle, usuario_id],
        )
        conn.commit()
        return doc


def list_documento_versiones(documento_id: int):
    return fetch_all_dict(
        """
        SELECT
            dv.*,
            ISNULL(NULLIF(LTRIM(RTRIM(ua.NombreCompleto)), ''), ua.Email) AS UsuarioAltaNombre,
            ISNULL(NULLIF(LTRIM(RTRIM(ur.NombreCompleto)), ''), ur.Email) AS RevisadoPorNombre
        FROM dbo.Gobierno_DocumentoVersion dv
        LEFT JOIN dbo.Usuario_Catalogo ua ON ua.UsuarioID = dv.UsuarioAltaID
        LEFT JOIN dbo.Usuario_Catalogo ur ON ur.UsuarioID = dv.RevisadoPorUsuarioID
        WHERE dv.DocumentoID = %s
        ORDER BY dv.NumeroVersion DESC, dv.DocumentoVersionID DESC
        """,
        [documento_id],
    )


def get_documento_version(documento_id: int, version_id: int):
    return fetch_one_dict(
        "SELECT * FROM dbo.Gobierno_DocumentoVersion WHERE DocumentoID=%s AND DocumentoVersionID=%s",
        [documento_id, version_id],
    )


def documento_version_sha_exists(documento_id: int, sha256: str) -> bool:
    return (
        fetch_one_dict(
            "SELECT TOP 1 DocumentoVersionID FROM dbo.Gobierno_DocumentoVersion WHERE DocumentoID=%s AND SHA256=%s",
            [documento_id, str(sha256 or '').strip().lower()],
        )
        is not None
    )


def create_documento_version(documento_id: int, data, usuario_id: int):
    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            "SELECT ISNULL(MAX(NumeroVersion),0)+1 FROM dbo.Gobierno_DocumentoVersion WITH (UPDLOCK,HOLDLOCK) WHERE DocumentoID=%s",
            [documento_id],
        )
        numero = int(cur.fetchone()[0])
        cur.execute(
            """INSERT INTO dbo.Gobierno_DocumentoVersion(DocumentoID,NumeroVersion,NombreArchivo,StorageKey,MimeType,TamanioBytes,SHA256,FechaEmision,FechaVencimiento,FechaVencimientoFuente,OCRTexto,OCRMetadataJSON,OCRConfianza,UsuarioAltaID) OUTPUT INSERTED.* VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            [
                documento_id,
                numero,
                data['nombre_archivo'],
                data['storage_key'],
                data.get('mime_type'),
                data.get('tamanio_bytes'),
                data['sha256'].lower(),
                data.get('fecha_emision'),
                data.get('fecha_vencimiento'),
                data.get('fecha_vencimiento_fuente'),
                data.get('ocr_texto'),
                data.get('ocr_metadata_json'),
                data.get('ocr_confianza'),
                usuario_id,
            ],
        )
        row = cur.fetchone()
        cols = [d[0] for d in cur.description]
        version = dict(zip(cols, row))
        cur.execute(
            "INSERT INTO dbo.Gobierno_DocumentoMovimiento(DocumentoID,DocumentoVersionID,TipoMovimiento,UsuarioID) VALUES(%s,%s,%s,%s)",
            [documento_id, version['DocumentoVersionID'], 'NUEVA_VERSION', usuario_id],
        )
        conn.commit()
        return version


def get_kardex(documento_id: int):
    return fetch_all_dict(
        """
        SELECT
            m.*,
            dv.NumeroVersion,
            ISNULL(NULLIF(LTRIM(RTRIM(u.NombreCompleto)), ''), u.Email) AS UsuarioNombre
        FROM dbo.Gobierno_DocumentoMovimiento m
        LEFT JOIN dbo.Gobierno_DocumentoVersion dv ON dv.DocumentoVersionID = m.DocumentoVersionID
        LEFT JOIN dbo.Usuario_Catalogo u ON u.UsuarioID = m.UsuarioID
        WHERE m.DocumentoID=%s
        ORDER BY m.FechaUTC DESC,m.MovimientoID DESC
        """,
        [documento_id],
    )


def list_vencimientos(empresa_id: int, dias: int, incluir_vencidos: bool = False, incluir_vigentes: bool = False):
    lower_clause = "" if incluir_vencidos else "AND v.FechaVencimiento>=CAST(GETDATE() AS date)"
    upper_clause = "" if incluir_vigentes else "AND v.FechaVencimiento<=DATEADD(DAY,%s,CAST(GETDATE() AS date))"
    params: list[Any] = [empresa_id, empresa_id, empresa_id]
    if not incluir_vigentes:
        params.append(dias)
    return fetch_all_dict(
        f"""
        SELECT
            d.DocumentoID,
            d.Titulo,
            d.PropietarioTipo,
            td.Nombre TipoDocumento,
            LTRIM(RTRIM(ISNULL(p_own.Nombre,'') + ' ' + ISNULL(p_own.ApellidoPaterno,''))) AS PropietarioPersonaNombre,
            v.DocumentoVersionID,
            v.NumeroVersion,
            v.FechaVencimiento,
            DATEDIFF(DAY,CAST(GETDATE() AS date),v.FechaVencimiento) DiasRestantes,
            CASE
                WHEN v.FechaVencimiento < CAST(GETDATE() AS date) THEN 'VENCIDO'
                WHEN DATEDIFF(DAY,CAST(GETDATE() AS date),v.FechaVencimiento) <= 7 THEN 'CRITICO'
                WHEN DATEDIFF(DAY,CAST(GETDATE() AS date),v.FechaVencimiento) <= 30 THEN 'PROXIMO'
                ELSE 'VIGENTE'
            END AS Semaforo
        FROM dbo.Gobierno_Documento d
        JOIN dbo.Gobierno_TipoDocumento td ON td.TipoDocumentoID=d.TipoDocumentoID
        JOIN dbo.Gobierno_DocumentoVersion v ON v.DocumentoID=d.DocumentoID
        LEFT JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID=d.PersonaEmpresaRolID
        LEFT JOIN dbo.Gobierno_Persona p_own ON p_own.PersonaID=COALESCE(d.PersonaID, pr.PersonaID)
        WHERE d.Activo=1
          AND v.EstadoRevision='VALIDADO'
          AND v.FechaVencimiento IS NOT NULL
          AND v.NumeroVersion=(SELECT MAX(v2.NumeroVersion) FROM dbo.Gobierno_DocumentoVersion v2 WHERE v2.DocumentoID=d.DocumentoID)
          AND (
              d.EmpresaID=%s
              OR pr.EmpresaID=%s
              OR (
                  d.PropietarioTipo='PERSONA'
                  AND EXISTS (
                      SELECT 1 FROM dbo.Gobierno_PersonaEmpresaRol prp
                      WHERE prp.PersonaID=d.PersonaID AND prp.EmpresaID=%s AND prp.Activo=1
                  )
              )
          )
          {lower_clause}
          {upper_clause}
        ORDER BY v.FechaVencimiento,d.DocumentoID
        """,
        params,
    )


def get_cumplimiento_resumen(empresa_id: int, dias: int = 30) -> dict[str, Any]:
    doc_stats = fetch_one_dict(
        """
        WITH Ultimas AS (
            SELECT
                d.DocumentoID,
                v.EstadoRevision,
                v.FechaVencimiento
            FROM dbo.Gobierno_Documento d
            LEFT JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID=d.PersonaEmpresaRolID
            OUTER APPLY (
                SELECT TOP 1 dv.EstadoRevision, dv.FechaVencimiento
                FROM dbo.Gobierno_DocumentoVersion dv
                WHERE dv.DocumentoID=d.DocumentoID
                ORDER BY dv.NumeroVersion DESC
            ) v
            WHERE d.Activo=1
              AND (
                  d.EmpresaID=%s
                  OR pr.EmpresaID=%s
                  OR (
                      d.PropietarioTipo='PERSONA'
                      AND EXISTS (
                          SELECT 1 FROM dbo.Gobierno_PersonaEmpresaRol prp
                          WHERE prp.PersonaID=d.PersonaID AND prp.EmpresaID=%s AND prp.Activo=1
                      )
                  )
              )
        )
        SELECT
            COUNT(*) AS TotalDocumentos,
            SUM(CASE WHEN EstadoRevision='VALIDADO' THEN 1 ELSE 0 END) AS Validados,
            SUM(CASE WHEN EstadoRevision='VALIDADO' AND (FechaVencimiento IS NULL OR FechaVencimiento > DATEADD(DAY,%s,CAST(GETDATE() AS date))) THEN 1 ELSE 0 END) AS Vigentes,
            SUM(CASE WHEN EstadoRevision='PENDIENTE' THEN 1 ELSE 0 END) AS PendientesRevision,
            SUM(CASE WHEN EstadoRevision='RECHAZADO' THEN 1 ELSE 0 END) AS Rechazados,
            SUM(CASE WHEN EstadoRevision IS NULL THEN 1 ELSE 0 END) AS SinVersion,
            SUM(CASE WHEN EstadoRevision='VALIDADO' AND FechaVencimiento IS NOT NULL AND FechaVencimiento < CAST(GETDATE() AS date) THEN 1 ELSE 0 END) AS Vencidos,
            SUM(CASE WHEN EstadoRevision='VALIDADO' AND FechaVencimiento IS NOT NULL AND FechaVencimiento >= CAST(GETDATE() AS date) AND FechaVencimiento <= DATEADD(DAY,%s,CAST(GETDATE() AS date)) THEN 1 ELSE 0 END) AS ProximosVencer
        FROM Ultimas
        """,
        [empresa_id, empresa_id, empresa_id, dias, dias],
    ) or {}
    alert_stats = fetch_one_dict(
        """
        WITH EventosEmpresa AS (
            SELECT DISTINCT e.AlertaEventoID, e.Estado
            FROM dbo.Gobierno_AlertaEvento e
            JOIN dbo.Gobierno_AlertaRegla r ON r.AlertaReglaID=e.AlertaReglaID
            JOIN dbo.Gobierno_DocumentoVersion v ON v.DocumentoVersionID=e.DocumentoVersionID
            JOIN dbo.Gobierno_Documento d ON d.DocumentoID=v.DocumentoID
            LEFT JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID=d.PersonaEmpresaRolID
            WHERE (r.EmpresaID IS NULL OR r.EmpresaID=%s)
              AND (
                  d.EmpresaID=%s
                  OR pr.EmpresaID=%s
                  OR (
                      d.PropietarioTipo='PERSONA'
                      AND EXISTS (
                          SELECT 1 FROM dbo.Gobierno_PersonaEmpresaRol prp
                          WHERE prp.PersonaID=d.PersonaID AND prp.EmpresaID=%s AND prp.Activo=1
                      )
                  )
              )
        )
        SELECT
            (SELECT COUNT(*) FROM dbo.Gobierno_AlertaRegla ar WHERE ar.Activo=1 AND (ar.EmpresaID=%s OR ar.EmpresaID IS NULL)) AS ReglasActivas,
            (SELECT COUNT(*) FROM EventosEmpresa WHERE Estado='PENDIENTE') AS AlertasPendientes,
            (SELECT COUNT(*) FROM EventosEmpresa WHERE Estado IN('GENERADA','ENVIADA')) AS AlertasGeneradas,
            (SELECT COUNT(*) FROM EventosEmpresa WHERE Estado='ERROR') AS AlertasError
        """,
        [empresa_id, empresa_id, empresa_id, empresa_id, empresa_id],
    ) or {}
    return {
        'EmpresaID': empresa_id,
        'HorizonteDias': dias,
        'TotalDocumentos': int(doc_stats.get('TotalDocumentos') or 0),
        'Validados': int(doc_stats.get('Validados') or 0),
        'Vigentes': int(doc_stats.get('Vigentes') or 0),
        'PendientesRevision': int(doc_stats.get('PendientesRevision') or 0),
        'Rechazados': int(doc_stats.get('Rechazados') or 0),
        'SinVersion': int(doc_stats.get('SinVersion') or 0),
        'Vencidos': int(doc_stats.get('Vencidos') or 0),
        'ProximosVencer': int(doc_stats.get('ProximosVencer') or 0),
        'ReglasActivas': int(alert_stats.get('ReglasActivas') or 0),
        'AlertasPendientes': int(alert_stats.get('AlertasPendientes') or 0),
        'AlertasGeneradas': int(alert_stats.get('AlertasGeneradas') or 0),
        'AlertasError': int(alert_stats.get('AlertasError') or 0),
    }


def list_alerta_reglas(empresa_id: int, incluir_inactivos: bool = False):
    active_clause = "" if incluir_inactivos else "AND r.Activo=1"
    return fetch_all_dict(
        f"""
        SELECT
            r.*,
            td.Nombre AS TipoDocumentoNombre,
            ISNULL(NULLIF(LTRIM(RTRIM(u.NombreCompleto)), ''), u.Email) AS UsuarioObjetivoNombre
        FROM dbo.Gobierno_AlertaRegla r
        LEFT JOIN dbo.Gobierno_TipoDocumento td ON td.TipoDocumentoID = r.TipoDocumentoID
        LEFT JOIN dbo.Usuario_Catalogo u ON u.UsuarioID = r.UsuarioObjetivoID
        WHERE (r.EmpresaID=%s OR r.EmpresaID IS NULL) {active_clause}
        ORDER BY r.Activo DESC, r.DiasAntes DESC, r.AlertaReglaID
        """,
        [empresa_id],
    )


def create_alerta_regla(empresa_id: int, data, usuario_id: int):
    return _insert_one(
        """INSERT INTO dbo.Gobierno_AlertaRegla(EmpresaID,TipoDocumentoID,UsuarioObjetivoID,DiasAntes,Canal,UsuarioAltaID) OUTPUT INSERTED.* VALUES(%s,%s,%s,%s,%s,%s)""",
        [
            empresa_id,
            data.get('tipo_documento_id'),
            data.get('usuario_objetivo_id'),
            data['dias_antes'],
            data['canal'],
            usuario_id,
        ],
    )


def update_alerta_regla(empresa_id: int, regla_id: int, data):
    return _insert_one(
        """UPDATE dbo.Gobierno_AlertaRegla SET TipoDocumentoID=%s,UsuarioObjetivoID=%s,DiasAntes=%s,Canal=%s,Activo=%s OUTPUT INSERTED.* WHERE AlertaReglaID=%s AND EmpresaID=%s""",
        [
            data.get('tipo_documento_id'),
            data.get('usuario_objetivo_id'),
            data['dias_antes'],
            data['canal'],
            bool(data.get('activo', True)),
            regla_id,
            empresa_id,
        ],
    )


def list_alerta_eventos(empresa_id: int, limit: int = 200):
    limit = max(1, min(int(limit), 500))
    return fetch_all_dict(
        f"""
        SELECT DISTINCT TOP {limit}
            e.*,
            r.Canal,
            r.DiasAntes,
            r.UsuarioObjetivoID,
            ISNULL(NULLIF(LTRIM(RTRIM(u.NombreCompleto)),''),u.Email) AS UsuarioObjetivoNombre,
            d.DocumentoID,
            d.Titulo,
            d.PropietarioTipo,
            v.FechaVencimiento,
            COALESCE(d.EmpresaID, pr.EmpresaID, r.EmpresaID, %s) AS EmpresaID
        FROM dbo.Gobierno_AlertaEvento e
        JOIN dbo.Gobierno_AlertaRegla r ON r.AlertaReglaID=e.AlertaReglaID
        LEFT JOIN dbo.Usuario_Catalogo u ON u.UsuarioID=r.UsuarioObjetivoID
        JOIN dbo.Gobierno_DocumentoVersion v ON v.DocumentoVersionID=e.DocumentoVersionID
        JOIN dbo.Gobierno_Documento d ON d.DocumentoID=v.DocumentoID
        LEFT JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID=d.PersonaEmpresaRolID
        WHERE (r.EmpresaID IS NULL OR r.EmpresaID=%s)
          AND (
              d.EmpresaID=%s
              OR pr.EmpresaID=%s
              OR (
                  d.PropietarioTipo='PERSONA'
                  AND EXISTS (
                      SELECT 1 FROM dbo.Gobierno_PersonaEmpresaRol prp
                      WHERE prp.PersonaID=d.PersonaID AND prp.EmpresaID=%s AND prp.Activo=1
                  )
              )
          )
        ORDER BY e.FechaProgramada DESC, e.AlertaEventoID DESC
        """,
        [empresa_id, empresa_id, empresa_id, empresa_id, empresa_id],
    )


def plan_alerta_eventos() -> int:
    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
        WITH DocEmpresas AS (
            SELECT d.DocumentoID, d.EmpresaID AS EmpresaID
            FROM dbo.Gobierno_Documento d
            WHERE d.Activo=1 AND d.Estado='VIGENTE' AND d.PropietarioTipo='EMPRESA' AND d.EmpresaID IS NOT NULL
            UNION
            SELECT d.DocumentoID, pr.EmpresaID AS EmpresaID
            FROM dbo.Gobierno_Documento d
            JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID=d.PersonaEmpresaRolID AND pr.Activo=1
            WHERE d.Activo=1 AND d.Estado='VIGENTE' AND d.PropietarioTipo='RELACION'
            UNION
            SELECT DISTINCT d.DocumentoID, prp.EmpresaID AS EmpresaID
            FROM dbo.Gobierno_Documento d
            JOIN dbo.Gobierno_PersonaEmpresaRol prp ON prp.PersonaID=d.PersonaID AND prp.Activo=1
            WHERE d.Activo=1 AND d.Estado='VIGENTE' AND d.PropietarioTipo='PERSONA'
        )
        INSERT INTO dbo.Gobierno_AlertaEvento(DocumentoVersionID,AlertaReglaID,FechaObjetivo,FechaProgramada)
        SELECT DISTINCT v.DocumentoVersionID,r.AlertaReglaID,v.FechaVencimiento,DATEADD(DAY,-r.DiasAntes,v.FechaVencimiento)
        FROM dbo.Gobierno_Documento d
        JOIN DocEmpresas de ON de.DocumentoID=d.DocumentoID
        JOIN dbo.Gobierno_DocumentoVersion v ON v.DocumentoID=d.DocumentoID
        JOIN dbo.Gobierno_EmpresaConfiguracion cfg ON cfg.EmpresaID=de.EmpresaID AND cfg.Activo=1 AND cfg.CatalogoLegalAmpliadoActivo=1
        JOIN dbo.Gobierno_AlertaRegla r ON r.Activo=1 AND (r.EmpresaID=de.EmpresaID OR r.EmpresaID IS NULL) AND (r.TipoDocumentoID=d.TipoDocumentoID OR r.TipoDocumentoID IS NULL)
        WHERE d.Activo=1 AND d.Estado='VIGENTE' AND v.EstadoRevision='VALIDADO' AND v.FechaVencimiento IS NOT NULL
          AND v.NumeroVersion=(SELECT MAX(v2.NumeroVersion) FROM dbo.Gobierno_DocumentoVersion v2 WHERE v2.DocumentoID=d.DocumentoID)
          AND NOT EXISTS(SELECT 1 FROM dbo.Gobierno_AlertaEvento e WITH (UPDLOCK,HOLDLOCK) WHERE e.DocumentoVersionID=v.DocumentoVersionID AND e.AlertaReglaID=r.AlertaReglaID AND e.FechaObjetivo=v.FechaVencimiento);
        SELECT @@ROWCOUNT;
        """
        )
        row = cur.fetchone()
        conn.commit()
        return int(row[0] if row else 0)


def list_due_alert_events(limit: int = 50):
    limit = max(1, min(int(limit), 200))
    return fetch_all_dict(
        f"""
        SELECT TOP {limit}
            e.AlertaEventoID,
            e.Estado,
            e.TareaReferencia,
            e.NotificacionReferencia,
            e.FechaObjetivo,
            e.FechaProgramada,
            r.Canal,
            r.UsuarioObjetivoID,
            d.DocumentoID,
            d.Titulo,
            COALESCE(
                d.EmpresaID,
                pr.EmpresaID,
                r.EmpresaID,
                (SELECT MIN(prp.EmpresaID) FROM dbo.Gobierno_PersonaEmpresaRol prp WHERE prp.PersonaID=d.PersonaID AND prp.Activo=1)
            ) AS EmpresaID
        FROM dbo.Gobierno_AlertaEvento e
        JOIN dbo.Gobierno_AlertaRegla r ON r.AlertaReglaID=e.AlertaReglaID
        JOIN dbo.Gobierno_DocumentoVersion v ON v.DocumentoVersionID=e.DocumentoVersionID
        JOIN dbo.Gobierno_Documento d ON d.DocumentoID=v.DocumentoID
        LEFT JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID=d.PersonaEmpresaRolID
        WHERE e.Estado='PENDIENTE'
          AND e.FechaProgramada<=CAST(GETDATE() AS date)
          AND r.Activo=1
          AND d.Activo=1
          AND d.Estado='VIGENTE'
          AND v.EstadoRevision='VALIDADO'
        ORDER BY e.FechaProgramada,e.AlertaEventoID
        """
    )


def ensure_canonical_task_for_alert(alerta_evento_id: int):
    with sql_connection() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            SELECT
                e.AlertaEventoID,
                e.Estado,
                e.TareaReferencia,
                r.Canal,
                r.UsuarioObjetivoID,
                d.Titulo,
                COALESCE(
                    d.EmpresaID,
                    pr.EmpresaID,
                    r.EmpresaID,
                    (SELECT MIN(prp.EmpresaID) FROM dbo.Gobierno_PersonaEmpresaRol prp WHERE prp.PersonaID=d.PersonaID AND prp.Activo=1)
                ) AS EmpresaID,
                e.FechaObjetivo
            FROM dbo.Gobierno_AlertaEvento e WITH (UPDLOCK,HOLDLOCK)
            JOIN dbo.Gobierno_AlertaRegla r ON r.AlertaReglaID=e.AlertaReglaID
            JOIN dbo.Gobierno_DocumentoVersion v ON v.DocumentoVersionID=e.DocumentoVersionID
            JOIN dbo.Gobierno_Documento d ON d.DocumentoID=v.DocumentoID
            LEFT JOIN dbo.Gobierno_PersonaEmpresaRol pr ON pr.PersonaEmpresaRolID=d.PersonaEmpresaRolID
            WHERE e.AlertaEventoID=%s
            """,
            [alerta_evento_id],
        )
        ev = cur.fetchone()
        if not ev:
            raise ValueError('ALERTA_EVENTO_NO_ENCONTRADO')
        if ev[2]:
            conn.commit()
            return {'AlertaEventoID': alerta_evento_id, 'TareaSistemaID': int(ev[2]), 'Estado': ev[1], 'idempotent': True}
        cur.execute("SELECT TOP 1 TareaSistemaID FROM dbo.Sistema_Tareas WITH (UPDLOCK,HOLDLOCK) WHERE Modulo='CATALOGO_AMPLIADO' AND EntidadTipo='GOBIERNO_ALERTA_EVENTO' AND EntidadID=%s", [alerta_evento_id])
        existing = cur.fetchone()
        if existing:
            tarea_id = int(existing[0])
        else:
            cur.execute(
                """INSERT INTO dbo.Sistema_Tareas(TipoTarea,Modulo,Titulo,Descripcion,EntidadTipo,EntidadID,AsignadoAUsuarioID,Estado,Prioridad,FechaVencimiento,MetadataJSON) OUTPUT INSERTED.TareaSistemaID VALUES('CUMPLIMIENTO_DOCUMENTAL','CATALOGO_AMPLIADO',%s,%s,'GOBIERNO_ALERTA_EVENTO',%s,%s,'PENDIENTE','ALTA',%s,%s)""",
                [
                    f"Vencimiento documental: {ev[5]}",
                    f"Documento corporativo proximo a vencer el {ev[7]} (EmpresaID={ev[6]})",
                    alerta_evento_id,
                    ev[4],
                    ev[7],
                    f'{{"alerta_evento_id":{alerta_evento_id},"empresa_id":{ev[6] or "null"}}}',
                ],
            )
            tarea_id = int(cur.fetchone()[0])
        cur.execute("UPDATE dbo.Gobierno_AlertaEvento SET TareaReferencia=%s,Estado='GENERADA',FechaEjecucion=SYSUTCDATETIME(),ErrorMensaje=NULL WHERE AlertaEventoID=%s", [str(tarea_id), alerta_evento_id])
        conn.commit()
        return {'AlertaEventoID': alerta_evento_id, 'TareaSistemaID': tarea_id, 'Estado': 'GENERADA', 'idempotent': existing is not None}
