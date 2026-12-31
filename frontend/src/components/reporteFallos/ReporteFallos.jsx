import React, {useEffect, useRef, useState} from 'react';
import {createTelemetry} from './telemetria';

export default function ReporteFallos({enabled, submitReport, telemetry}) {
  if (!enabled || typeof submitReport !== 'function') return null;
  return <Reporter send={submitReport} telemetry={telemetry}/>;
}

function Reporter({send, telemetry}) {
  const dialog = useRef(null);
  const lock = useRef(false);
  const [files, setFiles] = useState([]);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [buffer] = useState(() => telemetry || createTelemetry());
  useEffect(() => buffer.listen(), [buffer]);
  function add(list) {
    if (lock.current) return;
    const batch = Array.from(list);
    if (!batch.length || files.length + batch.length > 3 ||
        batch.some(f => !['image/png','image/jpeg'].includes(f.type) || !f.size || f.size > 2097152)) {
      setNotice('Admite hasta 3 imágenes PNG o JPEG de 2 MB cada una.');
      return;
    }
    setFiles([...files, ...batch]);
    setNotice('');
  }
  async function submit(e) {
    e.preventDefault();
    if (lock.current) return;
    const form = e.currentTarget;
    const data = new FormData(form);
    lock.current = true;
    setBusy(true);
    try {
      const result = await send({action:data.get('action'),actual:data.get('actual'),
        expected:data.get('expected'),blocked:data.has('blocked'),events:buffer.snapshot()}, files);
      if (!result || !result.id) throw new Error();
      dialog.current?.close();
      setNotice('Reporte registrado.');
    } catch {
      setNotice('No se confirmó el envío. Verifica tus reportes antes de reintentar.');
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  return <>
    <button type="button" onClick={() => {setNotice(''); dialog.current.showModal();}}>Reportar problema</button>
    <span role="status">{notice}</span>
    <dialog ref={dialog} aria-label="Reportar problema" onCancel={e => {if (busy) e.preventDefault();}}
      onClose={e => {e.currentTarget.querySelector('form').reset(); setFiles([]);}}
      onPaste={e => {if (e.clipboardData.files.length) {e.preventDefault(); add(e.clipboardData.files);}}}
      onDragOver={e => e.preventDefault()} onDrop={e => {e.preventDefault(); add(e.dataTransfer.files);}}>
      <form onSubmit={submit}>
        <fieldset disabled={busy}>
          <legend>Reportar problema</legend>
          {Object.entries({action:'¿Qué intentabas hacer?',actual:'¿Qué sucedió?',expected:'¿Qué esperabas?'}).map(([name,label]) =>
            <label key={name} style={{display:'block'}}>{label}<br/><textarea name={name} required maxLength={1000}/></label>)}
          <label><input name="blocked" type="checkbox"/>No puedo continuar</label>
          <p>Pega o arrastra capturas. Oculta datos personales y contraseñas antes de adjuntarlas.</p>
          <input aria-label="Capturas" type="file" multiple accept="image/png,image/jpeg"
            onChange={e => {add(e.target.files); e.target.value='';}}/>
          {files.map((file,i) => <Preview key={i} file={file} remove={() => setFiles(files.filter((_,j)=>j!==i))}/>)}
          <p>Se incluirán tipos y tiempos de errores del último minuto.</p>
          <div role="status">{notice}</div>
          <button type="button" onClick={() => {setNotice('');dialog.current.close();}}>Cancelar</button>
          <button type="submit">{busy?'Enviando…':'Enviar reporte'}</button>
        </fieldset>
      </form>
    </dialog>
  </>;
}

function Preview({file,remove}) {
  const [src,setSrc] = useState('');
  useEffect(() => {
    const url = URL.createObjectURL(file);
    setSrc(url);
    return () => URL.revokeObjectURL(url);
  },[file]);
  return <div><img width="160" alt="Vista previa" src={src || undefined}/>
    <button type="button" onClick={remove}>Quitar</button></div>;
}
