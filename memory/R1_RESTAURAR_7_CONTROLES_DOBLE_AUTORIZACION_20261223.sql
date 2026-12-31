-- R1 — RESTAURACIÓN DE 7 CONTROLES DE DOBLE AUTORIZACIÓN (SUPERADMIN) — BORRADOR PARA REVISIÓN
-- Incidente: INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223 · Revisores: SEC_RBAC + propietarios Tablajería y Cava Socios
-- NO EJECUTAR sin autorización específica. Base: EDARSAHUB (compartida con Producción) → procedimiento de cambio controlado.
-- Regla de negocio verificada: en ADMIN y GERENCIA los mismos permisos AUTORIZAR están Activo=0, Permitido=0,
-- RequiereAutorizacion=1, NivelAutorizacionRequerido=2 (admin-sql, 2026-07-29 / 2026-10-07). context_service rechaza
-- permisos con RequiereAutorizacion=1 (TRANSACTIONAL_PERMISSION_CONDITION_UNVERIFIED). Ningún endpoint exige estos 7 códigos.
-- Valores destino = preimagen exacta (/root/reconcile/BACKUP_SUPERADMIN_PERMISOS_BEFORE_20261223.json).
-- Ejecutor ≠ aprobador. Identidad de ejecución: login de cambio controlado definido por DBA (no la identidad de la app).

SET XACT_ABORT ON;
BEGIN TRANSACTION;

-- Precondición: exactamente 7 filas en el estado actual esperado (si no, abortar)
IF (SELECT COUNT(*) FROM dbo.Usuario_PermisosRolModulo
    WHERE PermisoRolModuloID IN (101,112,123,130,138,300,325) AND RolID = 6
      AND Activo = 1 AND Permitido = 1 AND RequiereAutorizacion = 0
      AND ModifiedBy = 'P0-SUPERADMIN-FULL-ACCESS-20261223') <> 7
BEGIN ROLLBACK TRANSACTION; THROW 50001, 'R1_PRECONDICION_NO_CUMPLIDA', 1; END;

UPDATE dbo.Usuario_PermisosRolModulo
SET Activo = 0, Permitido = 0, RequiereAutorizacion = 1, NivelAutorizacionRequerido = 2,
    RestriccionPropietario = 0, RestriccionSucursal = 0,
    ModifiedBy = 'P0-R1-RESTORE-DUAL-AUTH-20261223', FechaModificacion = SYSDATETIME()
WHERE PermisoRolModuloID IN (101,112,123,130,138,300,325) AND RolID = 6;

IF @@ROWCOUNT <> 7 BEGIN ROLLBACK TRANSACTION; THROW 50002, 'R1_CONTEO_INESPERADO', 1; END;

INSERT INTO dbo.Usuario_RBAC_Bitacora (EventoUUID, FechaEvento, Tipo, Accion, Resultado, Descripcion, Detalles, AdministradorEmail)
VALUES (CONVERT(nvarchar(36), NEWID()), SYSDATETIME(), 'PERMISO', 'RESTAURAR_CONTROL_AUTORIZACION', 'exitoso',
 N'Restauración de 7 controles de doble autorización de SUPERADMIN (INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223)',
 N'{"ids":[101,112,123,130,138,300,325],"antes":{"Activo":1,"Permitido":1,"RequiereAutorizacion":0,"Nivel":null},"despues":{"Activo":0,"Permitido":0,"RequiereAutorizacion":1,"Nivel":2},"aprobacion":"<ID de aprobación SEC_RBAC>"}',
 N'<email del ejecutor autorizado>');

COMMIT TRANSACTION;

-- Verificación posterior (solo lectura): debe devolver 7
-- SELECT COUNT(*) FROM dbo.Usuario_PermisosRolModulo WHERE PermisoRolModuloID IN (101,112,123,130,138,300,325)
--   AND Activo=0 AND Permitido=0 AND RequiereAutorizacion=1 AND NivelAutorizacionRequerido=2;
-- Guard canónico: scripts/agent_guardrails/validate_rbac_permission_coverage.py debe seguir en 86/86 (ninguno de los 7 es exigido).

-- REVERSIÓN de R1 (vuelve al estado actual, solo con nueva autorización):
-- UPDATE dbo.Usuario_PermisosRolModulo SET Activo=1, Permitido=1, RequiereAutorizacion=0, NivelAutorizacionRequerido=NULL,
--   ModifiedBy='P0-R1-ROLLBACK-20261223', FechaModificacion=SYSDATETIME()
-- WHERE PermisoRolModuloID IN (101,112,123,130,138,300,325) AND RolID=6 AND ModifiedBy='P0-R1-RESTORE-DUAL-AUTH-20261223';
