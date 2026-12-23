import api from "../lib/api";

// MB-P0-06: Usar cliente HTTP canónico `api` (axios) en lugar de solicitudes crudas.
// Garantiza propagación de `error.response.status` (impidiendo que 401/403 reales
// se clasifiquen como transitorios fail-open), envío de cookies/Bearer y refresh
// coordinado sin romper URLs relativas.
export async function fetchAccessContext(unidadNegocioId = null) {
  const params = {};
  if (unidadNegocioId) {
    params.unidad_negocio_id = unidadNegocioId;
  }
  const response = await api.get("/auth/access-context", { params });
  return response.data;
}

export async function selectAccessUnit(unidadNegocioId) {
  const response = await api.post("/auth/access-context/select-unit", {
    unidad_negocio_id: unidadNegocioId,
  });
  return response.data;
}
