# EDARSAHUB V1.0 — instrucciones globales para GitHub Copilot / VS Code

Usar `AGENTS.md` como contrato principal del repositorio.

Prioridad operativa:
1. Antigravity
2. Codex
3. GitHub Copilot / VS Code
4. Claude minimizado

Agentes Copilot disponibles:
- EDARSA Copilot Supervisor: coordina, no edita.
- EDARSA Auditor: audita, no edita.
- EDARSA Coder: implementa cambios minimos.
- EDARSA Validator: valida y bloquea.

No crear `.claude/agents` excepto `.claude/agents/edarsa-claude-haiku-auditor.md`, permitido solo como auditor Claude Haiku de solo lectura, uso excepcional y bajo autorización explícita.

Reglas críticas:
- Rama obligatoria: `Edarsahub_Desarrollo`.
- No tocar producción.
- No push/deploy sin autorización explícita.
- No MongoDB en módulos críticos.
- No conexiones live para endpoints/tableros/reportes.
- No mocks.
- No hardcodes.
- No fuentes paralelas.
- No tocar RBAC ni debilitarlo.
- No patch sin evidencia exacta.
- DB solo `SELECT` para auditorías.
- KPI Ventas = `ventas_total` con IVA.
- Unidad de negocio: fuente `dbo.Unidades_Negocio`, llave `unidad_negocio_pk`.

## EDARSA Committer

- EDARSA Committer: crea commits locales solo despues de Validator APROBADO.
- No hace push.
- No deploy.
- No Produccion.
- No reset.
- No checkout destructivo.

## Flujo autonomo

Usar cadena:

`Supervisor -> Auditor -> Coder -> Validator -> Committer -> Supervisor`

Cada agente debe terminar con bloque `HANDOFF`.

<!-- EDARSAHUB_ATOMIC_WORKFLOW_START -->

## MÁXIMA DE ORO — CAMBIOS ATÓMICOS Y BASE ESTABLE

1. Trabajar sobre una rama, HEAD y workspace verificados.
2. Un bloque de trabajo corresponde a un solo objetivo funcional.
3. No mezclar dominios ni restaurar masivamente stashes, recoveries o worktrees.
4. Si existía una versión funcional, recuperarla y comparar antes de crear lógica nueva.
5. No parchar sin evidencia exacta de la causa.
6. Modificar únicamente los archivos declarados en el alcance.
7. Validar el dominio antes de ampliar el trabajo.
8. No incorporar respaldos, dumps, archivos temporales ni salidas de herramientas.
9. Commit, push, deploy y SQL requieren autorización expresa.
10. Ante una condición inesperada, detenerse y reportar; no improvisar.

Documento normativo:
`docs/operacion/MODO_TRABAJO_CAMBIOS_ATOMICOS.md`

<!-- EDARSAHUB_ATOMIC_WORKFLOW_END -->


# EDARSAHUB_AGENT_GOVERNANCE
# Adapter: GitHub Copilot

Read AGENTS.md and docs/agent-governance/AGENT_POLICY.md before modifying anything.
Read docs/agent-governance/checkpoints/CURRENT.md and preserve its CxP NEXT. For EDARSAHUB_MCP_RECOVERY only, when the limited exception is recorded in ACTIVE_DECISIONS.md and its dedicated checkpoint exists, also read docs/agent-governance/checkpoints/MCP_UNIVERSAL_WORKER.md and continue only from that checkpoint's NEXT for READ_ONLY audit and governance preparation. Keep CxP paused. Use only the existing Universal Worker for this governance formalization. No MCP implementation or technical JOB, no in-process flag, no Production, no parallel execution, and one writer maximum.
Run tools/agent_guard/bootstrap_agent_context.sh and tools/agent_guard/preflight_agent.sh.
Never guess. Audit before creating. Preserve shared workspace.


## Interoperabilidad M4 entre agentes (ChatGPT, AGY, GitHub Copilot, EDARSA Copilot Supervisor)

- Todo intercambio de paquetes de cambio utiliza exclusivamente el Universal Worker V4 existente (`PREPARED_CHANGE_LIFECYCLE`: `PREPARE` / `GET` / `SUBMIT` + `GATE_AUTHORIZATION_LIFECYCLE`: `REQUEST_CONSENT`), mediante el ingreso HTTP autenticado (`/api/internal/worker/*`) o el cliente canónico `tools/mirror_sync/worker_agent_ingress_client.py`.
- Prohibido pedir al usuario copiar o pegar paquetes JSON manualmente, exponer tokens/credenciales, leer archivos arbitrarios del filesystem o autoautorizar mutaciones.
- `GET` resuelve paquetes preparados por `prepared_id`, `handoff_id` o `request_key` bajo RBAC del dominio y `get_go_context` expone `prepared_changes` activos.
