-- RH Gate8F2: rollback artifact only. Never remove case records.
SET XACT_ABORT ON;
BEGIN TRY
 BEGIN TRANSACTION;
 DECLARE @existing int=(SELECT COUNT(*) FROM sys.tables WHERE schema_id=SCHEMA_ID('dbo')
 AND name IN ('RH_Integridad_Casos','RH_Integridad_CasoAsignaciones','RH_Integridad_CasoConflictos','RH_Integridad_CasoRevocaciones','RH_Integridad_CasoAccesoAuditoria'));
 IF @existing=0
 BEGIN COMMIT TRANSACTION; RETURN; END;
 IF @existing<>5 THROW 51073,'RH_INTEGRIDAD_ROLLBACK_PARTIAL_SCHEMA',1;
 IF COL_LENGTH('dbo.RH_Integridad_Casos','IntegridadCasoID') IS NULL
 OR COL_LENGTH('dbo.RH_Integridad_Casos','ExpedienteID') IS NULL
 OR COL_LENGTH('dbo.RH_Integridad_CasoAsignaciones','AsignacionID') IS NULL
 OR COL_LENGTH('dbo.RH_Integridad_CasoConflictos','ConflictoID') IS NULL
 OR COL_LENGTH('dbo.RH_Integridad_CasoRevocaciones','RevocacionID') IS NULL
 OR COL_LENGTH('dbo.RH_Integridad_CasoAccesoAuditoria','AuditoriaID') IS NULL
 OR NOT EXISTS(SELECT 1 FROM sys.foreign_keys WHERE parent_object_id=OBJECT_ID('dbo.RH_Integridad_Casos')
  AND referenced_object_id=OBJECT_ID('dbo.COA_Expedientes') AND name='FK_RH_Integridad_Casos_Expediente')
 OR NOT EXISTS(SELECT 1 FROM sys.key_constraints WHERE parent_object_id=OBJECT_ID('dbo.RH_Integridad_Casos')
  AND name='UQ_RH_Integridad_Casos_Expediente')
 THROW 51075,'RH_INTEGRIDAD_ROLLBACK_SCHEMA_NOT_VERIFIED',1;
 IF EXISTS(SELECT 1 FROM sys.foreign_keys f WHERE f.referenced_object_id IN (
  OBJECT_ID('dbo.RH_Integridad_Casos'),OBJECT_ID('dbo.RH_Integridad_CasoAsignaciones'),
  OBJECT_ID('dbo.RH_Integridad_CasoConflictos'),OBJECT_ID('dbo.RH_Integridad_CasoRevocaciones'),
  OBJECT_ID('dbo.RH_Integridad_CasoAccesoAuditoria')) AND f.parent_object_id NOT IN (
  OBJECT_ID('dbo.RH_Integridad_CasoAsignaciones'),OBJECT_ID('dbo.RH_Integridad_CasoConflictos'),
  OBJECT_ID('dbo.RH_Integridad_CasoRevocaciones'),OBJECT_ID('dbo.RH_Integridad_CasoAccesoAuditoria')))
 THROW 51076,'RH_INTEGRIDAD_ROLLBACK_EXTERNAL_DEPENDENCY',1;
 IF EXISTS(SELECT 1 FROM dbo.RH_Integridad_CasoAccesoAuditoria)
 OR EXISTS(SELECT 1 FROM dbo.RH_Integridad_CasoRevocaciones)
 OR EXISTS(SELECT 1 FROM dbo.RH_Integridad_CasoConflictos)
 OR EXISTS(SELECT 1 FROM dbo.RH_Integridad_CasoAsignaciones)
 OR EXISTS(SELECT 1 FROM dbo.RH_Integridad_Casos)
  THROW 51074,'RH_INTEGRIDAD_ROLLBACK_DATA_PRESENT',1;
 DROP TABLE dbo.RH_Integridad_CasoAccesoAuditoria;
 DROP TABLE dbo.RH_Integridad_CasoRevocaciones;
 DROP TABLE dbo.RH_Integridad_CasoConflictos;
 DROP TABLE dbo.RH_Integridad_CasoAsignaciones;
 DROP TABLE dbo.RH_Integridad_Casos;
 COMMIT TRANSACTION;
END TRY
BEGIN CATCH
 IF @@TRANCOUNT>0 ROLLBACK TRANSACTION;
 THROW;
END CATCH;
