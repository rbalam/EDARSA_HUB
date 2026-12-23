# Revisión del modelo de autorizaciones — caso R1
Fecha: 2026-12-23 · Incidente: INC-P0-SHARED-SQL-RBAC-INTEGRITY-20261223 (ABIERTO) · Estado: **PROPUESTA, sin implementar**
Sin cambios en código, SQL, permisos, credenciales, DOGHAUS 8018 ni Producción.

## 1. Contrato vigente (backend/modules/worker_console/r1_restore.py)
- 3 aprobaciones, una por “dominio” (`SEC_RBAC`, `TABLAJERIA`, `CAVA_SOCIOS`); cada una exige `es_superadmin`.
- Cualquier SUPERADMIN puede aprobar los tres dominios.
- Ejecutor: `RBAC_ADMIN` **distinto** de todos los aprobadores (`R1_EXECUTOR_MUST_DIFFER_FROM_APPROVERS`).
- Controles técnicos: huella SHA-256 del script R1, vigencia 72 h, preimagen exacta de las 7 filas con `UPDLOCK`, conteo = 7, transacción con rollback, bitácora RBAC y consumo de aprobaciones.

## 2. Diagnóstico: el contrato confunde capas
| Capa | Qué debería ser | Qué hace hoy | Problema |
|---|---|---|---|
| Autoridad final del propietario | Una decisión del titular (SUPERADMIN) sobre un alcance concreto | No existe como tal: el titular no puede ejecutar si aprobó | Se le niega al propietario ejecutar su propia decisión |
| Validación técnica del dominio | Evidencia de que el cambio es correcto para Tablajería y Cava | “Aprobación” jerárquica SUPERADMIN etiquetada como dominio | No valida nada técnico; los controles técnicos reales ya están en el sistema (preimagen, conteo, huella) |
| Validación independiente de seguridad | Revisión de SEC_RBAC por alguien distinto de quien origina el riesgo | Una aprobación SUPERADMIN más, que puede dar la misma persona | No es independiente: una persona aprueba los 3 dominios |
| Separación aprobación/ejecución | Quien propone o ejecuta no se autoaprueba | Se aplica humano contra humano y exige 2 SUPERADMIN | Con 2 SUPERADMIN reales, obliga a usar a otra persona como aprobador formal sin que aporte revisión técnica |

Conclusión: **sí confunde revisión técnica con aprobación jerárquica**. Tres aprobaciones “de dominio” dadas por cualquier SUPERADMIN equivalen a una aprobación jerárquica repetida, y la separación se aplica en la capa equivocada: el riesgo real del incidente vino de un **agente** que retiró controles sin revisión, no del propietario.

## 3. Finalidad legítima de cada control (no se elimina ninguno sin revisar)
- **Huella, vigencia, preimagen, conteo, transacción, bitácora y consumo:** evitan ejecutar un script distinto, sobre un estado inesperado o dos veces. Se conservan todos.
- **Separación aprobación/ejecución:** evita la autoautorización. Su objetivo legítimo son los **agentes** (Worker, JARVIS, asistentes) y los **cambios que amplían privilegios**.
- **Doble autorización de los 7 permisos (regla de negocio original):** las autorizaciones de Tablajería y Cava pasan por el flujo de autorización de nivel 2. R1 **restaura** esa regla; no la usa.

## 4. Modelo propuesto: autorización por capas y por dirección del riesgo
1. **Autoridad final del propietario.** Una sola aprobación del titular SUPERADMIN, ligada a la huella del alcance. El propietario **puede ejecutar** lo que él mismo aprobó.
2. **Validación técnica del dominio = evidencia automática**, no firma jerárquica. Para R1: preimagen exacta, 7 filas, ningún endpoint exige los 7 permisos y guard RBAC 86/86 antes y después. Si falla, no se ejecuta.
3. **Validación independiente de seguridad (SEC_RBAC), según la dirección del cambio:**
   - **Cambio que reduce privilegios o restaura un control** (R1): revisión independiente **posterior** dentro de un plazo definido (propuesta: 7 días). Aviso automático al resto de SUPERADMIN y reversión disponible.
   - **Cambio que amplía privilegios, retira controles o crea roles:** revisión independiente **previa** obligatoria por una persona distinta del ejecutor (cuatro ojos). Si solo hay un SUPERADMIN, el cambio espera.
4. **Separación aprobación/ejecución.**
   - **Agentes:** nunca aprueban, nunca se autoautorizan y solo ejecutan dentro de una aprobación humana vigente.
   - **Humanos:** el propietario puede aprobar y ejecutar cambios que reducen riesgo. Para ampliaciones aplica la regla de cuatro ojos del punto 3.
5. **Producción y base compartida.** Se mantiene la autorización humana explícita con alcance, impacto, registros afectados y reversión. R1 la cumple con su panel y su script.

### Aplicado a R1
| Hoy | Propuesto |
|---|---|
| 3 aprobaciones SUPERADMIN + ejecutor distinto | 1 aprobación del propietario + validación técnica automática + ejecución por el propietario o un RBAC_ADMIN |
| Revisión de SEC_RBAC no garantizada (la misma persona puede firmar todo) | Revisión de SEC_RBAC posterior, registrada y con plazo; aviso al resto de SUPERADMIN |
| Bloquea al propietario si aprobó | El propietario ejecuta su decisión; la bitácora deja ambos actos con su identidad |

## 5. Riesgos
- **Concentración en una persona:** mitigada con aviso automático, bitácora, revisión posterior obligatoria y reversión inmediata disponible.
- **Mala clasificación de la dirección del riesgo:** la clasificación la hace el sistema comparando preimagen y estado final (si se activa un permiso o se borra una restricción, cuenta como ampliación), no la declara quien solicita.
- **Precedente:** el modelo exige cuatro ojos justo donde ocurrió el incidente (ampliación de privilegios), así que lo endurece donde importa.

## 6. Cambios necesarios (solo tras aprobación)
1. `r1_restore.py`: sustituir las 3 aprobaciones por 1 del propietario; agregar la validación técnica automática (guard 86/86 y comprobación de uso de los 7 permisos); permitir que el aprobador ejecute; registrar la revisión SEC_RBAC posterior pendiente con plazo.
2. Clasificador de dirección del riesgo (reduce/amplía) reutilizable para futuros cambios RBAC.
3. Pruebas: el propietario aprueba y ejecuta R1; una ampliación sin segunda persona se rechaza; un agente no puede aprobar; preimagen alterada → no ejecuta.
4. Knowledge Loop y Máximas de Oro **después** de aprobar y certificar.

## 7. Texto candidato para Máximas de Oro (no incorporado)
**Máxima 18 — Autoridad del propietario y controles por capas.** La autoridad final la tiene el titular (SUPERADMIN). La validación técnica se acredita con evidencia, no con firmas jerárquicas. La revisión independiente de seguridad es previa cuando el cambio amplía privilegios o retira controles, y posterior cuando los reduce o restaura. Ningún agente aprueba, se autoautoriza ni amplía su alcance. Ningún control existente se elimina sin revisar su finalidad, riesgo y regla de negocio.

## 8. GO aceptado con precisiones — estado de implementación (2026-12-23)
Estado: **IMPLEMENTADO Y PROBADO EN ENTORNO CONTROLADO · NO CERTIFICADO**. Máxima 18 preparada, no incorporada.
- `backend/modules/worker_console/change_risk.py`: clasificador con los 8 factores (entorno, criticidad, impacto, ampliación/reducción de privilegios, modificación de controles, sensibilidad, reversibilidad, dependencias entre dominios). Solo orienta: `advisory_only=True`, `grants_permissions=False`, y `merge_requirements` nunca rebaja el mínimo vigente.
- `r1_restore.py`: el contrato lo decide el **entorno destino**, nunca quien solicita. QA aislado solo con atestación canónica DBA_INFRA (`evaluate_dba_infra_runtime_readiness`: ejecutor operativo y sin riesgo de base compartida); en cualquier otro caso rige el procedimiento **vigente** de Producción, que queda sin cambios.
- Modelo por capas (solo QA aislado):
  - **Propietario:** una aprobación SUPERADMIN; puede ejecutar su propia decisión.
  - **Revisiones técnicas de dominio:** revisores con permisos del módulo (`EDITAR` o `ADMINISTRAR`), no necesitan ser SUPERADMIN.
  - **SEC_RBAC:** con `RBAC_ADMIN`, previa o posterior según el clasificador.
  - **Separación:** el revisor nunca ejecuta y el revisor posterior no puede ser el ejecutor.
  - **Revisión posterior:** plazo de 7 días, responsable por dominio, estados PENDIENTE, VENCIDA y COMPLETADA, aviso en Worker Console y registro en la bitácora RBAC.
- Reutiliza Gate19 y los registros canónicos `record_human_approval_artifact` (gate `…-CAPAS`), Control Plane, Worker V4 y la bitácora RBAC. No se creó otro mecanismo de autorización.
- Estado real (solo lectura): entorno `SHARED_PRODUCTION` y riesgo `CRITICO` (REDUCE). Para R1 rige el procedimiento vigente.
- Pruebas: `backend/tests/test_worker_console_change_risk_and_layered_r1.py` (12) y `test_worker_console_governance_review.py` (11), 23/23. Interfaz validada con respuestas simuladas.
- Pendiente para certificar: revisión independiente del modelo (SEC_RBAC + propietario de WORKER_CONTROL_PLANE), prueba en QA aislado real (no existe) y, después, incorporar la Máxima 18 al documento canónico y al Knowledge Loop.
