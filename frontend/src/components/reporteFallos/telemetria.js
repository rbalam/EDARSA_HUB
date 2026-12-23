export function createTelemetry(now = () => performance.now()) {
  let events = [];
  const prune = t => {events = events.filter(e => t >= e.at && t - e.at <= 60000);};
  function record(kind) {
    if (!['js','network','server','timeout'].includes(kind)) return;
    const at = now();
    prune(at);
    events.push({kind,at});
    events = events.slice(-30);
  }
  function snapshot() {
    const t = now();
    prune(t);
    return events.map(e => ({kind:e.kind,ageMs:Math.floor(t-e.at)}));
  }
  function listen() {
    const error = () => record('js');
    const offline = () => record('network');
    window.addEventListener('error',error);
    window.addEventListener('unhandledrejection',error);
    window.addEventListener('offline',offline);
    const timer = window.setInterval(() => prune(now()),1000);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener('error',error);
      window.removeEventListener('unhandledrejection',error);
      window.removeEventListener('offline',offline);
      events = [];
    };
  }
  return {record,snapshot,listen};
}
