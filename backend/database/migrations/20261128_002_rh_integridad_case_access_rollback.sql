-- RH Gate8F2: rollback artifact only. Never remove case records.
SET XACT_ABORT ON;
BEGIN TRY
 BEGIN TRANSACTION;
 DECLARE @existing int=(SELECT COUNT(*) FROM sys.tables WHERE schema_id=SCHEMA_ID('dbo')
 AND name IN ('RH_Integridad_Casos','RH_Integridad_CasoAsignaciones','RH_Integridad_CasoConflictos','RH_Integridad_CasoRevocaciones','RH_Integridad_CasoAccesoAuditoria'));
 IF @existing=0
 BEGIN COMMIT TRANSACTION; RETURN; END;
 IF @existing<>5 THROW 51073,'RH_INTEGRIDAD_ROLLBACK_PARTIAL_SCHEMA',1;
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
