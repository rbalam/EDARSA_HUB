-- RH Gate8F2: migration artifact for a future, separately authorized Development execution.
-- COA remains the administrative case reference. Do not store testimony or PII in COA.
SET XACT_ABORT ON;
BEGIN TRY
 BEGIN TRANSACTION;
 IF OBJECT_ID('dbo.COA_Expedientes','U') IS NULL OR OBJECT_ID('dbo.Usuario_Catalogo','U') IS NULL
  THROW 51070,'RH_INTEGRIDAD_DEPENDENCY_MISSING',1;
 IF COL_LENGTH('dbo.COA_Expedientes','ExpedienteID') IS NULL
    OR COL_LENGTH('dbo.COA_Expedientes','PublicUUID') IS NULL
    OR COL_LENGTH('dbo.Usuario_Catalogo','UsuarioID') IS NULL
  THROW 51071,'RH_INTEGRIDAD_CANONICAL_KEY_MISSING',1;
 DECLARE @existing int=(SELECT COUNT(*) FROM sys.tables WHERE schema_id=SCHEMA_ID('dbo')
  AND name IN ('RH_Integridad_Casos','RH_Integridad_CasoAsignaciones','RH_Integridad_CasoConflictos','RH_Integridad_CasoRevocaciones','RH_Integridad_CasoAccesoAuditoria'));
 IF @existing<>0
  THROW 51072,'RH_INTEGRIDAD_EXISTING_SCHEMA_REQUIRES_INDEPENDENT_RECONCILIATION',1;
 CREATE TABLE dbo.RH_Integridad_Casos(
  IntegridadCasoID bigint IDENTITY(1,1) NOT NULL CONSTRAINT PK_RH_Integridad_Casos PRIMARY KEY,
  ExpedienteID bigint NOT NULL,
  -- Case UUID is derived from canonical COA_Expedientes.PublicUUID via ExpedienteID.
  Confidencial bit NOT NULL CONSTRAINT DF_RH_Integridad_Casos_Confidencial DEFAULT(1),
  Activo bit NOT NULL CONSTRAINT DF_RH_Integridad_Casos_Activo DEFAULT(0),
  FechaAltaUTC datetime2(3) NOT NULL CONSTRAINT DF_RH_Integridad_Casos_Fecha DEFAULT(sysutcdatetime()),
  CONSTRAINT UQ_RH_Integridad_Casos_Expediente UNIQUE(ExpedienteID),
  CONSTRAINT CK_RH_Integridad_Casos_Confidencial CHECK(Confidencial=1),
  CONSTRAINT FK_RH_Integridad_Casos_Expediente FOREIGN KEY(ExpedienteID) REFERENCES dbo.COA_Expedientes(ExpedienteID)
 );
 CREATE TABLE dbo.RH_Integridad_CasoAsignaciones(
  AsignacionID bigint IDENTITY(1,1) NOT NULL CONSTRAINT PK_RH_Integridad_CasoAsignaciones PRIMARY KEY,
  IntegridadCasoID bigint NOT NULL,
  UsuarioID int NOT NULL,
  AsignacionActiva bit NOT NULL CONSTRAINT DF_RH_Integridad_Asignacion_Activa DEFAULT(0),
  FechaAsignacionUTC datetime2(3) NOT NULL CONSTRAINT DF_RH_Integridad_Asignacion_Fecha DEFAULT(sysutcdatetime()),
  FechaFinUTC datetime2(3) NULL,
  AsignadoPorUsuarioID int NOT NULL,
  CONSTRAINT UQ_RH_Integridad_CasoAsignaciones_CasoUsuario UNIQUE(IntegridadCasoID,UsuarioID),
  CONSTRAINT FK_RH_Integridad_Asignaciones_Caso FOREIGN KEY(IntegridadCasoID) REFERENCES dbo.RH_Integridad_Casos(IntegridadCasoID),
  CONSTRAINT FK_RH_Integridad_Asignaciones_Usuario FOREIGN KEY(UsuarioID) REFERENCES dbo.Usuario_Catalogo(UsuarioID),
  CONSTRAINT FK_RH_Integridad_Asignaciones_Aprobador FOREIGN KEY(AsignadoPorUsuarioID) REFERENCES dbo.Usuario_Catalogo(UsuarioID),
  CONSTRAINT CK_RH_Integridad_Asignaciones_Fin CHECK(FechaFinUTC IS NULL OR FechaFinUTC>=FechaAsignacionUTC),
  CONSTRAINT CK_RH_Integridad_Asignaciones_ActivaFin CHECK(AsignacionActiva=0 OR FechaFinUTC IS NULL)
 );
 CREATE INDEX IX_RH_Integridad_Asignaciones_Usuario ON dbo.RH_Integridad_CasoAsignaciones(UsuarioID,AsignacionActiva,IntegridadCasoID);
 CREATE TABLE dbo.RH_Integridad_CasoConflictos(
  ConflictoID bigint IDENTITY(1,1) NOT NULL CONSTRAINT PK_RH_Integridad_CasoConflictos PRIMARY KEY,
  AsignacionID bigint NOT NULL,
  Verificado bit NOT NULL CONSTRAINT DF_RH_Integridad_Conflictos_Verificado DEFAULT(0),
  TieneConflicto bit NOT NULL CONSTRAINT DF_RH_Integridad_Conflictos_Conflicto DEFAULT(1),
  VerificadoPorUsuarioID int NULL,
  FechaVerificacionUTC datetime2(3) NULL,
  CONSTRAINT UQ_RH_Integridad_CasoConflictos_Asignacion UNIQUE(AsignacionID),
  CONSTRAINT FK_RH_Integridad_Conflictos_Asignacion FOREIGN KEY(AsignacionID) REFERENCES dbo.RH_Integridad_CasoAsignaciones(AsignacionID),
  CONSTRAINT FK_RH_Integridad_Conflictos_Verificador FOREIGN KEY(VerificadoPorUsuarioID) REFERENCES dbo.Usuario_Catalogo(UsuarioID),
  -- Cross-table COI reviewer independence requires the future trusted SQL case owner.
  CONSTRAINT CK_RH_Integridad_Conflictos_Verificacion CHECK(
   (Verificado=0 AND FechaVerificacionUTC IS NULL AND VerificadoPorUsuarioID IS NULL)
   OR (Verificado=1 AND FechaVerificacionUTC IS NOT NULL AND VerificadoPorUsuarioID IS NOT NULL))
 );
 CREATE TABLE dbo.RH_Integridad_CasoRevocaciones(
  RevocacionID bigint IDENTITY(1,1) NOT NULL CONSTRAINT PK_RH_Integridad_CasoRevocaciones PRIMARY KEY,
  AsignacionID bigint NOT NULL,
  Revocado bit NOT NULL CONSTRAINT DF_RH_Integridad_Revocaciones_Revocado DEFAULT(1),
  FechaRevocacionUTC datetime2(3) NOT NULL CONSTRAINT DF_RH_Integridad_Revocaciones_Fecha DEFAULT(sysutcdatetime()),
  RevocadoPorUsuarioID int NOT NULL,
  CONSTRAINT FK_RH_Integridad_Revocaciones_Asignacion FOREIGN KEY(AsignacionID) REFERENCES dbo.RH_Integridad_CasoAsignaciones(AsignacionID),
  CONSTRAINT FK_RH_Integridad_Revocaciones_Usuario FOREIGN KEY(RevocadoPorUsuarioID) REFERENCES dbo.Usuario_Catalogo(UsuarioID),
  CONSTRAINT CK_RH_Integridad_Revocaciones_SoloRevocacion CHECK(Revocado=1)
 );
 CREATE INDEX IX_RH_Integridad_Revocaciones_Asignacion ON dbo.RH_Integridad_CasoRevocaciones(AsignacionID,FechaRevocacionUTC DESC);
 CREATE TABLE dbo.RH_Integridad_CasoAccesoAuditoria(
  AuditoriaID bigint IDENTITY(1,1) NOT NULL CONSTRAINT PK_RH_Integridad_CasoAccesoAuditoria PRIMARY KEY,
  IntegridadCasoID bigint NOT NULL,
  ActorUsuarioID int NOT NULL,
  AccionCodigo varchar(64) NOT NULL,
  Permitido bit NOT NULL,
  MotivoCodigo varchar(80) NOT NULL,
  FechaUTC datetime2(3) NOT NULL CONSTRAINT DF_RH_Integridad_Auditoria_Fecha DEFAULT(sysutcdatetime()),
  CONSTRAINT FK_RH_Integridad_Auditoria_Caso FOREIGN KEY(IntegridadCasoID) REFERENCES dbo.RH_Integridad_Casos(IntegridadCasoID),
  CONSTRAINT FK_RH_Integridad_Auditoria_Actor FOREIGN KEY(ActorUsuarioID) REFERENCES dbo.Usuario_Catalogo(UsuarioID),
  CONSTRAINT CK_RH_Integridad_Auditoria_Accion CHECK(LEN(LTRIM(RTRIM(AccionCodigo)))>0),
  CONSTRAINT CK_RH_Integridad_Auditoria_Motivo CHECK(LEN(LTRIM(RTRIM(MotivoCodigo)))>0)
 );
 CREATE INDEX IX_RH_Integridad_Auditoria_Caso_Fecha ON dbo.RH_Integridad_CasoAccesoAuditoria(IntegridadCasoID,FechaUTC DESC);
 -- Security requires a separate SQL-backed trusted owner, strong UUID linkage,
 -- explicit enterprise scope, immutable revocation checks and audit-on-read.
 -- No route, grants, case activations or witness data are introduced here.
 COMMIT TRANSACTION;
END TRY
BEGIN CATCH
 IF @@TRANCOUNT>0 ROLLBACK TRANSACTION;
 THROW;
END CATCH;
