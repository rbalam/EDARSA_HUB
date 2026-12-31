// Presentación de solicitudes INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223 (DBA_INFRA y SEC_RBAC)
// Ejecutar en la consola del navegador con tu sesión iniciada en Preview (Worker Console abierto).
// Idempotente: request_key evita duplicados si se ejecuta dos veces. Solo registra solicitudes de revisión (auto_dispatch=false).
(async () => {
  const token = sessionStorage.getItem('edarsa_memory_token');
  const bodies = [
 {
  "objective": "Revisar INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223 M0 por prioridad: (4) acreditar EDARSAHUB_QA aislada en red privada con atestacion LAB-EDARSAHUB-QA-DBA; (5) normalizar cuentas SQL tecnicas (HUB_App aplicacion, HUB_Auditor_SQL agentes y guard RBAC, login de migracion solo en QA) validando las dependencias de los modulos que hoy usan HRLectura. Evidencia: memory/M4_M0_MANIFIESTO_Y_DIAGNOSTICO_20261223.md y /root/reconcile/M0_PROPUESTA_NORMALIZACION_CUENTAS_20261223.sql. Solo revision: sin cambios de credenciales ni privilegios.",
  "bounded_context": "WORKER_CONTROL_PLANE",
  "mode": "READ_ONLY",
  "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
  "request_key": "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223-M0-DBA-REVIEW",
  "constraints": {
   "target_domain": "DBA_INFRA",
   "incident_id": "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
   "priority_class": "HIGH",
   "auto_dispatch": false,
   "acceptance_criteria": [
    "EDARSAHUB_QA aislada y atestada (LAB-EDARSAHUB-QA-DBA)",
    "Matriz de privilegios efectiva validada por DBA",
    "Inventario de dependencias por identidad aprobado",
    "Identidad de solo lectura para agentes y guard RBAC definida",
    "Plan de reversion verificado"
   ]
  }
 },
 {
  "objective": "Revisar y decidir INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223 por prioridad: (1) restaurar 7 controles de doble autorizacion (ids 101,112,123,130,138,300,325) segun memory/R1_RESTAURAR_7_CONTROLES_DOBLE_AUTORIZACION_20261223.sql; (2) cuentas SUPERADMIN segun memory/VALIDACION_REMEDIACION_R1_R5_20261223.md seccion 3; (3) separar la identidad personal de ricardo@edarsa.com.mx de las identidades tecnicas de MCP y Worker; (6) corregir la falta de bitacora en Usuario_RBAC_Bitacora para cambios directos de permisos; R2-R5 segun memory/RECONCILIACION_SEGURIDAD_INC_P0_SHARED_SQL_RBAC_20261223.md. Solo revision: sin concesiones, reversiones ni ejecucion.",
  "bounded_context": "WORKER_CONTROL_PLANE",
  "mode": "READ_ONLY",
  "capability": "CROSS_DOMAIN_HANDOFF_REGISTER",
  "request_key": "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223-R1R5-SECRBAC-REVIEW",
  "constraints": {
   "target_domain": "SEC_RBAC",
   "incident_id": "INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223",
   "priority_class": "HIGH",
   "auto_dispatch": false,
   "acceptance_criteria": [
    "Decision firmada sobre R1 por SEC_RBAC, Tablajeria y Cava Socios",
    "Decision individual por cada una de las 8 cuentas SUPERADMIN",
    "Diseno aprobado de identidades de servicio MCP y Worker separadas de la cuenta personal",
    "Regla aprobada: todo cambio de Usuario_PermisosRolModulo registra Usuario_RBAC_Bitacora",
    "Decision por clase R2-R5 documentada"
   ]
  }
 }
];
  for (const b of bodies) {
    const r = await fetch('/api/internal/worker/objectives', {method: 'POST', credentials: 'include',
      headers: {'Content-Type': 'application/json', ...(token ? {Authorization: 'Bearer ' + token} : {})}, body: JSON.stringify(b)});
    const j = await r.json().catch(() => ({}));
    console.log(b.constraints.target_domain, r.status, j.handoff_id || j.job_id || '', j.status || '', j.detail || '');
  }
})();
