// Bind to the authenticated client and a server-approved relative route.
export function createReportSender(api, route) {
  if (typeof route !== 'string' || !/^\/[a-z0-9_-]+(?:\/[a-z0-9_-]+)*$/i.test(route)) throw new Error('Ruta inválida');
  let busy = false;
  return async (payload, files) => {
    if (busy) throw new Error('Envío en curso');
    const body = new FormData();
    body.append('report', JSON.stringify(payload));
    body.append('request_id', globalThis.crypto.randomUUID());
    files.forEach((file, i) => body.append('images', file, 'captura-' + (i+1)));
    try {
      busy = true;
      const {data} = await api.post(route, body, {headers: {'Content-Type': 'multipart/form-data'}});
      if (!data?.id) throw new Error('Sin folio confirmado');
      return {id: data.id};
    } finally {
      busy = false;
    }
  };
}
