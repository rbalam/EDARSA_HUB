import { getToken } from "../../lib/api";

const API = process.env.REACT_APP_BACKEND_URL || "";
const BASE = `${API}/api/worker/console/governance`;

const ERROR_ES = {
  HANDOFF_CIRCULAR_DEPENDENCY: "Bloqueada: hay expedientes escalados en sentido contrario que deben decidirse primero.",
  HANDOFF_TERMINAL_CERTIFICATION_INVALID: "El trabajo que resolvió este expediente no tiene certificación terminal.",
  HANDOFF_RESOLUTION_JOB_REQUIRED: "Este expediente no tiene un trabajo de resolución; solo puede reemplazarse.",
  HANDOFF_SUPERSEDE_PROOFS_REQUIRED: "Para reemplazar se requiere el trabajo sustituto y la referencia de autorización.",
  HANDOFF_SEMANTIC_ASSESSMENT_INCOMPLETE: "Para resolver deben cumplirse todos los criterios de aceptación.",
  R1_EXECUTOR_MUST_DIFFER_FROM_APPROVERS: "Quien ejecuta no puede ser uno de los aprobadores.",
  R1_APPROVER_SUPERADMIN_REQUIRED: "Solo un SUPERADMIN puede aprobar.",
  R1_APPROVALS_INCOMPLETE: "Faltan aprobaciones.",
  R1_NOT_PENDING: "Los controles ya no están en el estado esperado.",
  R1_PRECONDITION_FAILED: "La precondición SQL no se cumplió; no se modificó nada.",
};

export function explainError(code) {
  const key = Object.keys(ERROR_ES).find((k) => String(code || "").includes(k));
  return key ? ERROR_ES[key] : String(code || "Error desconocido");
}

async function request(method, path, body) {
  const token = getToken();
  const res = await fetch(`${BASE}${path}`, {
    method,
    credentials: "include",
    headers: {
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(body ? { "Content-Type": "application/json" } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  });
  const json = await res.json().catch(() => ({}));
  if (!res.ok) {
    const d = json?.detail;
    const code = d?.error || d?.diagnostic?.code || d?.diagnostic?.error || d?.mensaje || (typeof d === "string" ? d : `HTTP ${res.status}`);
    const err = new Error(explainError(code));
    err.status = res.status;
    err.code = code;
    throw err;
  }
  return json;
}

export const govGet = (path) => request("GET", path);
export const govPost = (path, body) => request("POST", path, body || {});
