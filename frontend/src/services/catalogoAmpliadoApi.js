import api from '@/lib/api';

const ROOT = '/catalogo-ampliado';
const data = response => response?.data?.data ?? response?.data;

export const catalogoAmpliadoApi = {
  listEmpresas: async () => data(await api.get(`${ROOT}/empresas`)),
  getConfiguracion: async empresaId => data(await api.get(`${ROOT}/empresas/${empresaId}/configuracion`)),
  updateConfiguracion: async (empresaId, payload) => data(await api.put(`${ROOT}/empresas/${empresaId}/configuracion`, payload)),

  listPersonas: async (empresaId, params = {}) => data(await api.get(`${ROOT}/personas`, { params: { ...(empresaId ? { empresa_id: empresaId } : {}), ...params } })),
  createPersona: async payload => data(await api.post(`${ROOT}/personas`, payload)),
  updatePersona: async (personaId, payload) => data(await api.put(`${ROOT}/personas/${personaId}`, payload)),

  listVinculos: async personaId => data(await api.get(`${ROOT}/personas/${personaId}/vinculos`)),
  createVinculo: async (personaId, payload) => data(await api.post(`${ROOT}/personas/${personaId}/vinculos`, payload)),
  deactivateVinculo: async (personaId, vinculoId) => data(await api.delete(`${ROOT}/personas/${personaId}/vinculos/${vinculoId}`)),
  listVinculoDestinos: async (tipo, q = '') => data(await api.get(`${ROOT}/catalogos/vinculos-destino`, { params: { tipo, ...(q ? { q } : {}) } })),

  listRoles: async (incluirInactivos = false) => data(await api.get(`${ROOT}/roles-corporativos`, { params: incluirInactivos ? { incluir_inactivos: true } : {} })),
  createRolCorporativo: async payload => data(await api.post(`${ROOT}/roles-corporativos`, payload)),
  updateRolCorporativo: async (rolId, payload) => data(await api.put(`${ROOT}/roles-corporativos/${rolId}`, payload)),

  listEmpresaRoles: async (empresaId, params = {}) => data(await api.get(`${ROOT}/empresas/${empresaId}/roles`, { params })),
  assignRole: async (empresaId, payload) => data(await api.post(`${ROOT}/empresas/${empresaId}/roles`, payload)),
  updateEmpresaRole: async (empresaId, relacionId, payload) => data(await api.put(`${ROOT}/empresas/${empresaId}/roles/${relacionId}`, payload)),

  listTiposDocumento: async (incluirInactivos = false) => data(await api.get(`${ROOT}/tipos-documento`, { params: incluirInactivos ? { incluir_inactivos: true } : {} })),
  createTipoDocumento: async payload => data(await api.post(`${ROOT}/tipos-documento`, payload)),
  updateTipoDocumento: async (tipoId, payload) => data(await api.put(`${ROOT}/tipos-documento/${tipoId}`, payload)),

  listDocumentos: async (empresaId, params = {}) => data(await api.get(`${ROOT}/empresas/${empresaId}/documentos`, { params })),
  createDocumento: async (empresaId, payload) => data(await api.post(`${ROOT}/empresas/${empresaId}/documentos`, payload)),
  updateDocumento: async (documentoId, payload, empresaId) =>
    data(await api.put(`${ROOT}/documentos/${documentoId}`, payload, { params: empresaId ? { empresa_id: empresaId } : {} })),

  listVersiones: async (documentoId, empresaId) =>
    data(await api.get(`${ROOT}/documentos/${documentoId}/versiones`, { params: empresaId ? { empresa_id: empresaId } : {} })),
  createVersion: async (documentoId, payload, empresaId) =>
    data(await api.post(`${ROOT}/documentos/${documentoId}/versiones`, payload, { params: empresaId ? { empresa_id: empresaId } : {} })),
  uploadVersion: async (documentoId, formData, empresaId) =>
    data(
      await api.post(`${ROOT}/documentos/${documentoId}/versiones/upload`, formData, {
        headers: { 'Content-Type': 'multipart/form-data' },
        params: empresaId ? { empresa_id: empresaId } : {},
      })
    ),
  downloadVersionFile: async (documentoId, versionId, empresaId) =>
    api.get(`${ROOT}/documentos/${documentoId}/versiones/${versionId}/archivo`, {
      responseType: 'blob',
      params: empresaId ? { empresa_id: empresaId } : {},
    }),
  reviewVersion: async (documentoId, versionId, payload, empresaId) =>
    data(
      await api.post(`${ROOT}/documentos/${documentoId}/versiones/${versionId}/revision`, payload, {
        params: empresaId ? { empresa_id: empresaId } : {},
      })
    ),
  getKardex: async (documentoId, empresaId) =>
    data(await api.get(`${ROOT}/documentos/${documentoId}/kardex`, { params: empresaId ? { empresa_id: empresaId } : {} })),

  listVencimientos: async (empresaId, dias, incluirVencidos = true, incluirVigentes = false) =>
    data(
      await api.get(`${ROOT}/empresas/${empresaId}/vencimientos`, {
        params: { dias, incluir_vencidos: incluirVencidos, incluir_vigentes: incluirVigentes },
      })
    ),
  getCumplimientoResumen: async (empresaId, dias) => data(await api.get(`${ROOT}/empresas/${empresaId}/cumplimiento/resumen`, { params: { dias } })),
  listAlertas: async (empresaId, incluirInactivos = false) => data(await api.get(`${ROOT}/empresas/${empresaId}/alertas/reglas`, { params: incluirInactivos ? { incluir_inactivos: true } : {} })),
  createAlerta: async (empresaId, payload) => data(await api.post(`${ROOT}/empresas/${empresaId}/alertas/reglas`, payload)),
  updateAlerta: async (empresaId, reglaId, payload) => data(await api.put(`${ROOT}/empresas/${empresaId}/alertas/reglas/${reglaId}`, payload)),
  listAlertaEventos: async (empresaId, limit = 200) => data(await api.get(`${ROOT}/empresas/${empresaId}/alertas/eventos`, { params: { limit } })),
};

export default catalogoAmpliadoApi;
