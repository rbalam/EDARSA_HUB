from pathlib import Path
import subprocess

def test_scheduler_log_normalization():
    src = (Path(__file__).resolve().parents[2] / "frontend/src/pages/Scheduler.jsx").read_text(encoding="utf-8")
    assert ".map(normalizeSchedulerLog)" in src
    js = src[src.index("const normalizeSchedulerLog ="):src.index("const ExecutionStatusBadge =")]
    subprocess.run(["node", "-e", js + """
const f = normalizeSchedulerLog, a = require('assert').strict;
const stamp = '2026-12-17T15:00:00Z';
const r = f({accion:'FINISH', exito:false, fecha_accion:stamp, detalles_json:JSON.stringify({status:'warning',duration_ms:0,processed_count:3,message:'aviso'})});
a.equal(r.status,'warning'); a.equal(r.started_at,stamp); a.equal(r.duration_ms,0);
a.equal(r.message,'aviso'); a.equal(r.processed_count,3);
a.equal(f({accion:'START'}).status,'running');
a.equal(f({accion:'SKIPPED',exito:true}).status,'skipped');
a.equal(f({accion:'FINISH',exito:0,detalles_json:'{'}).status,'failed');
a.equal(f({status:'success',detalles_json:null}).status,'success');
a.equal(f({detalles_json:{error_detail:'detalle'}}).error_detail,'detalle');
a.equal(f({}).status,'');
"""], check=True, timeout=10)
