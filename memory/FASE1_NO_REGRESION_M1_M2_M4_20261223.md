# Fase 1 (M1, M2, M4) y no regresión funcional transversal
Fecha: 2026-12-23 · GO: Fase 1 en Desarrollo + preparación M0 · Sin SQL compartido, permisos, credenciales, DOGHAUS 8018 ni Producción.

## 1. Diagnóstico de capacidades de regresión existentes (antes)
| Capacidad | Existía | Límite |
|---|---|---|
| `pytest` (1,005 archivos de prueba) | Sí | Solo las suites que pide cada job; sin selección por impacto |
| `frontend_build` | Sí | Compilación: no prueba funcionalidad |
| `validate:navigation` | Sí (prebuild) | Solo navegación empresarial |
| Control RBAC (`validate_rbac_permission_coverage.py`) | Sí | Cobertura de permisos, no funcionalidad |
| Pruebas de navegador MB23-E | Sí | WebKit no instalado en Preview → fallan por entorno |
| `qa_stress_isolated_load`, `autonomous_engineering_audit` | Sí | Carga aislada / auditoría; no regresión por consumidor |
| Lint | **No** | Errores de nombres no definidos llegaron a integrarse (Cava, RhNominas, `tarea_routes`) |
| Análisis de impacto | **No** | Nadie listaba consumidores antes de cambiar contratos compartidos |
| Certificación funcional | **No** | `INTEGRATED`/`CERTIFIED` se leían como "funciona" |

## 2. Implementado en Fase 1
| Bloque | Qué | Dónde |
|---|---|---|
| M1 Inspección | `repository_contract_audit` admite `git_history` (máx. 200 commits, solo metadatos, archivos sensibles excluidos). Sin terminal ni rutas fuera del repositorio | `tools/mirror_sync/repository_contract_audit.py` |
| M2 Calidad | Nuevo check `static_lint`: ruff (`F,E9`) + oxlint (`no-undef`, `jsx-no-undef`) sobre archivos cambiados; compara contra `base_sha` y **solo falla con errores nuevos**; herramienta ausente = FAIL (no "pasa por omisión") | `tools/mirror_sync/static_lint_check.py` |
| M2.1 Impacto | Nuevo check `impact_analysis`: consumidores por import, tabla SQL, endpoint (backend→frontend) y contratos compartidos; sugiere pruebas de regresión | `tools/mirror_sync/impact_analysis.py` |
| M3.2 Gate | `regression_gate` en el resultado de **toda integración**: pruebas aprobadas / fallidas / no ejecutadas, errores de lint nuevos vs preexistentes, consumidores sin validar y `functional_certification`. Nunca permite certificación funcional positiva sin validación funcional real (M3) | `tools/mirror_sync/regression_gate.py` + `universal_job_dispatcher.py` |
| M4 Convergencia | Panel de solo lectura en Worker Console → Revisiones: HEAD vs GitHub, commits locales (solo plataforma / no revisado), cambios sin integrar, bloqueo del índice (libre / activo / abandonado con titulares), cola del Worker, bloqueos abandonados en evidencia y MCP. No publica ni corrige | `backend/modules/worker_console/convergence.py`, `ConvergencePanel.jsx` |

Registro: ambos checks están en `ALLOWED_CHECKS` y `READ_ONLY_CHECKS` del bridge y del dispatcher; el bridge rechaza campos extra y rutas inseguras.

## 3. Matriz de dependencias (caso DOGHAUS, generada por `impact_analysis`)
Archivos cambiados: `api_connections/routes.py`, `api_connections/assignment_repository.py`, `pages/Servidores.js`.
- **Contratos compartidos tocados:** SERVER_REGISTRY, CATALOGOS, RBAC, FECHAS_FILTROS, SINCRONIZADORES, DASHBOARDS_INFORMES.
- **Tablas:** `Servidores_Conexiones`, `Sistema_Empresas`, `Sistema_EmpresasServidores`, `Sistema_SucursalServidorMapeo`, `Sistema_Sucursales`, `Unidades_Negocio`.
- **44 dominios consumidores.** Los relevantes para el incidente son COMERCIAL (7 archivos), **COMERCIAL_V2 (8)**: `mpro_closed_api.py`, `repository_comercial_edarsahub.py`, `sync_comercial_edarsahub.py`, `conciliacion_datos_repository.py`, `presupuestos_repository.py`…, COMERCIAL_ANALYTICS, COMERCIAL_BENCHMARK y COMERCIAL_ENRIQUECIDO.
- **43 suites de prueba sugeridas.**

## 4. Aplicación al caso DOGHAUS / Comercial / Tablero Ejecutivo
Cadena verificada en código:
1. La corrección DOGHAUS escribe la asignación en `Sistema_EmpresasServidores`, `Unidades_Negocio` y `Servidores_Conexiones`.
2. `comercial_v2/mpro_closed_api.py` resuelve la fuente de ventas: `Sistema_EmpresasServidores` con `RolConexion=VENTAS_DIA_API_LOCAL`, y luego `Servidores_Conexiones` (API_LOCAL). DOGHAUS 8017 es una API_LOCAL.
3. `TableroEjecutivo.js` consume `/v2/comercial/kpis-diarios/{unidad}` y `/v2/comercial/periodos/contrato`.

Conclusión: cambiar la asignación o la unidad de una API_LOCAL cambia la fuente de datos del Tablero. Con el modelo nuevo, ese job habría mostrado COMERCIAL_V2 y FRONTEND:TABLEROEJECUTIVO como consumidores y `functional_certification = FUNCIONALIDAD_NO_VALIDADA`, no "certificado".
Lint del caso, ya ejecutado: 0 errores nuevos y 11 preexistentes en `Servidores.js` y `routes.py`.
Pendiente: validación funcional del Tablero con DOGHAUS en QA aislado (M3.1), que depende de M0.

## 5. Gate de no regresión (propuesta para revisión)
- **Para todo job con cambios de código:**
  - `static_lint` sin errores nuevos (bloquea la integración).
  - `impact_analysis`, que es informativo y alimenta el gate.
  - Las pruebas del dominio y las suites sugeridas.
- **`functional_certification`:**
  - `REGRESION_NUEVA_SIN_RESOLVER`: hay checks fallidos o lint nuevo.
  - `PRUEBAS_NO_EJECUTADAS`: no corrió algún check solicitado.
  - `FUNCIONALIDAD_NO_VALIDADA`: no hubo validación funcional; es el caso normal hasta M3.
  - `VALIDACION_FUNCIONAL_EJECUTADA`: solo con checks funcionales de M3.
- **Certificación funcional positiva:** solo con validación funcional ejecutada y sin consumidores pendientes. Hoy es imposible por diseño, porque M3 no existe.
- **Propuesta de obligatoriedad, pendiente de aprobación del propietario de WORKER_CONTROL_PLANE:** que el bridge exija `static_lint` e `impact_analysis` en todo job MUTATION que toque `.py`/`.js`/`.jsx`. Hoy son opt-in para no bloquear trabajos concurrentes de otras sesiones sin aviso.

## 6. Plan de pruebas por criticidad
| Criticidad | Dominios | Antes de integrar | Antes de certificar funcionalmente |
|---|---|---|---|
| CRÍTICA | RBAC, Server Registry, finanzas/contabilidad, sincronizadores, scheduler | lint + impacto + pytest dominio + suites sugeridas + control RBAC | QA aislado: prueba del caso + consumidores, auditoría SQL pre/post de solo lectura |
| ALTA | Comercial, dashboards/Tablero, catálogos, Usuarios/Roles, Cava | lint + impacto + pytest dominio y consumidores | QA: prueba de API y de pantalla del original y de los consumidores |
| MEDIA | Pantalla única sin contrato compartido | lint + build + `validate:navigation` | Prueba de pantalla |
| BAJA | Documentación | `git_diff_check` | No aplica |

## 7. Máxima de Oro 19 (preparada, NO incorporada)
> **Máxima 19 — No regresión funcional transversal.** Ninguna mejora o reparación podrá considerarse certificada si provoca la pérdida, degradación o alteración no autorizada de otra funcionalidad. Toda modificación deberá preservar los contratos canónicos, declarar su impacto sobre los dominios consumidores y superar las pruebas de regresión correspondientes. La compilación y las pruebas unitarias no constituyen certificación funcional.

Se incorporará al documento canónico y al Knowledge Loop tras la revisión independiente y la certificación (M3 en QA).

## 8. Knowledge Loop
Nueva lección `LESSON-P0-CROSS-DOMAIN-FUNCTIONAL-REGRESSION-DOGHAUS-TABLERO-20261223` (`RESOLUCION_PENDIENTE`). Antecedentes revisados: Usuarios/Roles (JSX huérfano, `filter(matches)`), Servidores (comentario JSX), Cava `SociosList` y `RhNominas` (no definidos), sincronizador comercial (`ticket_subtotal`) y DOGHAUS→Tablero.

## 9. M7 Jarvis (preparación)
El planificador de Jarvis deberá ejecutar `impact_analysis` antes de proponer un cambio, incluir las suites sugeridas en los checks del job y no proponer certificación funcional mientras `positive_functional_certification_allowed=false`. Esto se implementa en Fase 3.

## 10. Frente paralelo M0
Sin cambios de credenciales ni privilegios. Las solicitudes a DBA_INFRA y SEC_RBAC siguen preparadas en Worker Console → Revisiones. Para presentarlas debe quedar inactivo el expediente escalado #1 (DBA) y los de SEC_RBAC (matriz de los 8). Requisitos de QA sin cambio: `EDARSAHUB_QA` aislada en red privada, acreditación `LAB-EDARSAHUB-QA-DBA`, login de migración dedicado y `HUB_Auditor_SQL` para lecturas de agentes.

## 11. Evidencia de no regresión de esta Fase 1
Comparación de las 81 suites que cubren bridge, dispatcher, publicador e inspección, ejecutadas con los cambios y sobre una copia limpia de GitHub (`HEAD` antes de los cambios):
- Con cambios: **883 aprobadas, 22 fallidas**. Copia limpia: las mismas 22 fallan. **Regresiones nuevas: 0.**
- Regresión detectada y corregida durante la fase: `test_gate_chain_publisher::test_worker_result_semantic_extract_supported`. `gate_chain_publisher.py` tiene su propia lista de checks permitidos y faltaba registrar `static_lint` e `impact_analysis`.
- 22 fallas preexistentes, no atribuibles a esta fase; quedan a cargo del propietario de WORKER_CONTROL_PLANE:
  - `tests/test_agent_guard_recovery_g2.py::test_g2_contention_vs_real_agent_guard_error_classification`
  - `tests/test_agent_guard_recovery_g2.py::test_g2_handoff_reconciles_already_certified_source_job_with_fingerprint_and_identity`
  - `tests/test_universal_worker_flow_certification.py::test_flow_step_by_step_canonicalize_to_publish_success`
  - `tests/test_universal_worker_flow_certification.py::test_git_concurrency_lineage_invalid`
  - `tests/test_universal_worker_flow_certification.py::test_git_concurrency_staged_scope_mismatch`
  - `tests/test_worker_authorization_consent_bridge_g1.py::test_auth_rbac_p0_b_exact_context_ownership`
  - `tests/test_worker_authorization_consent_bridge_g1.py::test_sql_connections_8of10_exact_context_ownership`
  - `tests/test_worker_coa_gate6f_semantic_capability.py::test_coa_gate6f_capability_registered_and_fixed_scope`
  - `tests/test_worker_coa_gate6f_semantic_capability.py::test_coa_gate6f_workflow_write_file_emits_matching_source_and_expected_sha256`
  - `tests/test_worker_gate19_sql_dispatch_authorization.py::test_native_sql_records_two_validations_and_only_calls_intercepted_executor`
  - `tests/test_worker_mcp_dev_ingress_gate_b.py::test_development_mutation_builds_valid_v2_job_and_publishes_once`
  - `tests/test_worker_objective_certification_r2.py::test_g3_result_valid`
  - `tests/test_worker_remote_semantic_ingress_gate2a.py::test_worker_repair_bounded_declaration_rejects_unknown_incident`
  - `tests/test_worker_remote_semantic_ingress_gate2a.py::test_worker_repair_bounded_delegates_to_canonical_planner`
  - `tests/test_worker_remote_semantic_ingress_gate2a.py::test_worker_repair_bounded_fails_closed_on_production_violation`
  - `tests/test_worker_remote_semantic_ingress_gate2a.py::test_worker_repair_bounded_rejects_uncommitted_publication`
  - `tests/test_worker_remote_semantic_ingress_gate2a.py::test_worker_repair_bounded_rejects_unknown_constraints`
  - `tests/test_worker_remote_semantic_ingress_gate2a.py::test_worker_repair_bounded_rejects_wrong_context`
  - `tests/test_worker_repair_auto_loop_contract.py::test_auto_loop_only_orchestrates_existing_components`
  - `tests/test_worker_repair_auto_loop_contract.py::test_production_remains_forbidden`
  - `tests/test_worker_server_registry_metadata_update_capability.py::test_bridge_accepts_governed_api_local_health_test`
  - `tests/test_worker_server_registry_metadata_update_capability.py::test_bridge_rejects_secret_or_inline_execution_fields_for_api_local_health_test`
- Pruebas propias: 10 (Fase 1) + 23 (gobierno R1/clasificador) + suites de lecciones: todas aprobadas.
- Funcionalidad: **NO VALIDADA** en QA (M3 depende de M0). La pestaña Revisiones y el panel de convergencia responden 401 sin sesión; no se probaron con una sesión real.
- Primera ejecución real del gate: el job R1 fue **bloqueado por `static_lint`** (1 error nuevo F401 en la prueba nueva; 3 preexistentes en bridge y dispatcher, que no bloquean); se corrigió y se reenvió como R2.
