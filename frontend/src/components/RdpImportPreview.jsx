import { useRef, useState } from 'react';
import api from '@/lib/api';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';

function extractFields(bytes) {
  const encoding = bytes[0] === 255 && bytes[1] === 254 ? 'utf-16le' : bytes[0] === 254 && bytes[1] === 255 ? 'utf-16be' : 'utf-8';
  const text = new TextDecoder(encoding, { fatal: true }).decode(bytes);
  if (text.includes('\u0000')) throw new Error('Invalid encoding');
  const fields = new Map();
  for (const line of text.split(/\r\n|\r|\n/)) {
    const key = line.split(':', 1)[0].trim().toLowerCase();
    if (key !== 'full address' && key !== 'server port') continue;
    const m = line.match(/^[^:]+:([^:]+):(.*)$/);
    if (fields.has(key) || !m || m[1] !== (key === 'full address' ? 's' : 'i')) throw new Error('Invalid field');
    fields.set(key, m[2].trim());
  }
  const address = fields.get('full address');
  const port = fields.get('server port') ?? '';
  if (!address || address.length > 300 || (fields.has('server port') && !/^[0-9]{1,5}$/.test(port))) throw new Error('Invalid endpoint');
  return { address, port };
}
export default function RdpImportPreview() {
  const [address, setAddress] = useState('');
  const [port, setPort] = useState('');
  const [result, setResult] = useState(null);
  const [error, setError] = useState('');
  const [busy, setBusy] = useState(false);
  const seq = useRef(0);
  const reset = () => { seq.current++; setResult(null); setError(''); setBusy(false); };
  const importFile = async e => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;
    reset(); setAddress(''); setPort('');
    const id = seq.current;
    if (!file.size || file.size > 65536) { setError('Selecciona un archivo RDP de hasta 64 KiB.'); return; }
    setBusy(true);
    try {
      const fields = extractFields(new Uint8Array(await file.arrayBuffer()));
      if (seq.current === id) { setAddress(fields.address); setPort(fields.port); }
    } catch { if (seq.current === id) setError('Revisa la dirección, el puerto y la codificación del archivo RDP.'); }
    finally { if (seq.current === id) setBusy(false); }
  };
  const preview = async () => {
    reset(); const id = seq.current;
    if (port && !/^[0-9]{1,5}$/.test(port)) { setError('El puerto debe estar entre 1 y 65535.'); return; }
    if (address.includes('@') || /[\s/\\]/.test(address.trim())) { setError('Escribe solo el dominio o IP, sin credenciales ni URL.'); return; }
    setBusy(true);
    try {
      const response = await api.post('/integrations-center/remote-access/rdp-preview', { address, port: port ? Number(port) : null });
      if (seq.current === id) setResult(response.data?.data || null);
    } catch (e) { if (seq.current === id) setError(e.response?.status === 403 ? 'Solicita acceso al administrador de permisos de Servidores.' : 'Revisa la dirección y el puerto en la configuración del escritorio remoto de origen.'); }
    finally { if (seq.current === id) setBusy(false); }
  };
  const exportRdp = async () => {
    if (!result || busy) return;
    const id = seq.current;
    setBusy(true); setError('');
    try {
      const response = await api.post('/integrations-center/remote-access/rdp-export', {
        address: result.host, port: result.port,
      }, { responseType: 'blob' });
      if (seq.current !== id) return;
      const url = URL.createObjectURL(response.data);
      const link = document.createElement('a');
      try {
        link.href = url;
        link.download = 'edarsa-remote.rdp';
        document.body.appendChild(link);
        link.click();
      } finally {
        link.remove();
        setTimeout(() => URL.revokeObjectURL(url), 1000);
      }
    } catch {
      if (seq.current === id) setError('No se pudo generar el archivo. Comprueba tus permisos y vuelve a validar.');
    } finally { if (seq.current === id) setBusy(false); }
  };
  return <section className="space-y-4 rounded-lg border p-4" aria-label="Vista previa RDP">
    <h2 className="text-lg font-semibold">Importar escritorio remoto</h2>
    <p>Solo se envían dirección y puerto. No se guarda ni se conecta a ningún equipo.</p>
    <Label htmlFor="rdp-file">Archivo RDP</Label>
    <Input id="rdp-file" type="file" accept=".rdp" onChange={importFile} disabled={busy} />
    <Label htmlFor="rdp-address">Dirección del equipo</Label>
    <Input id="rdp-address" value={address} maxLength={300} onChange={e => { reset(); setAddress(e.target.value); }} />
    <Label htmlFor="rdp-port">Puerto opcional</Label>
    <Input id="rdp-port" value={port} maxLength={5} inputMode="numeric" onChange={e => { reset(); setPort(e.target.value); }} />
    <Button type="button" disabled={busy || !address.trim()} onClick={preview}>Validar configuración</Button>
    {error && <p role="alert">{error}</p>}
    {result && <div role="status"><p>Servidor: {result.host}</p><p>Puerto: {result.port}</p><p>Sintaxis válida. Disponibilidad y autorización remota no verificadas.</p></div>}
    {result && <div className="space-y-2">
      <p>Configuración básica sin credenciales ni gateway. No conserva opciones avanzadas del archivo original. Úsala solo para equipos a los que tengas acceso autorizado; no inicia una sesión automáticamente.</p>
      <Button type="button" variant="outline" disabled={busy} onClick={exportRdp}>Descargar configuración RDP</Button>
    </div>}
  </section>;
}
