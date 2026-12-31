#!/usr/bin/env bash
set -euo pipefail

APP="${EDARSAHUB_APP:-/app}"
DEV_BRANCH="${EDARSAHUB_DEV_BRANCH:-Edarsahub_Desarrollo}"
BACKEND_SERVICE="backend"
BACKEND_PYTHONPATH="${EDARSAHUB_BACKEND_PYTHONPATH:-/app:/app/backend}"
SUPERVISOR_MAIN_CONF="${EDARSAHUB_SUPERVISOR_MAIN_CONF:-/etc/supervisor/conf.d/supervisord.conf}"

ensure_backend_pythonpath_supervisor_env() {
  if [ "${ENVIRONMENT:-preview}" = "production" ] || [ "${APP_ENV:-preview}" = "production" ]; then
    echo "BACKEND_PYTHONPATH_REPAIR_BLOCKED=PRODUCTION"
    exit 40
  fi

  if [ ! -f "$SUPERVISOR_MAIN_CONF" ]; then
    echo "BACKEND_PYTHONPATH_REPAIR_FAILED=SUPERVISOR_CONF_NOT_FOUND"
    echo "SUPERVISOR_MAIN_CONF=$SUPERVISOR_MAIN_CONF"
    exit 41
  fi

  /root/.venv/bin/python - "$SUPERVISOR_MAIN_CONF" "$BACKEND_PYTHONPATH" <<'PY2'
from pathlib import Path
import shutil
import sys
import time

conf = Path(sys.argv[1])
pythonpath = sys.argv[2]

text = conf.read_text()
lines = text.splitlines()

out = []
in_backend = False
backend_seen = False
env_seen = False
changed = False

for line in lines:
    if line.startswith("[program:"):
        if in_backend and not env_seen:
            out.append(f'environment=PYTHONPATH="{pythonpath}"')
            changed = True
        in_backend = line.strip() == "[program:backend]"
        backend_seen = backend_seen or in_backend
        env_seen = False

    if in_backend and line.startswith("environment="):
        raw = line[len("environment="):]
        parts = [p for p in raw.split(",") if p and not p.startswith("PYTHONPATH=")]
        parts.append(f'PYTHONPATH="{pythonpath}"')
        new_line = "environment=" + ",".join(parts)
        out.append(new_line)
        changed = changed or (new_line != line)
        env_seen = True
        continue

    out.append(line)

if in_backend and not env_seen:
    out.append(f'environment=PYTHONPATH="{pythonpath}"')
    changed = True

if not backend_seen:
    raise SystemExit("BACKEND_PROGRAM_NOT_FOUND")

if changed:
    backup = conf.with_name(conf.name + f".backup_pythonpath_{int(time.time())}")
    shutil.copy2(conf, backup)
    conf.write_text("\n".join(out) + "\n")
    print(f"PYTHONPATH_CANONICAL=APPLIED")
    print(f"SUPERVISOR_BACKUP={backup}")
else:
    print("PYTHONPATH_CANONICAL=ALREADY_PRESENT")
PY2
}

ensure_audit_relay_canonical_credentials() {
  local relay_repo="${EDARSAHUB_AUDIT_RELAY_REPO:-/data/db/edarsahub-audit-relay/repository}"
  local cred_file="${EDARSAHUB_GIT_CREDENTIALS_FILE:-/root/.git-credentials}"
  local evidence_url="https://github.com/rbalam/EDARSAHUB_AUDIT_EVIDENCE.git"

  if [ ! -d "$relay_repo/.git" ]; then
    echo "AUDIT_RELAY_CREDENTIALS=REPO_NOT_PRESENT"
    return 0
  fi

  if [ ! -f "$cred_file" ]; then
    echo "AUDIT_RELAY_CREDENTIALS=CANONICAL_STORE_MISSING"
    return 0
  fi

  git -C "$relay_repo" config --local --unset-all credential.helper || true
  git -C "$relay_repo" config --local credential.helper ""
  git -C "$relay_repo" config --local --add credential.helper "store --file=$cred_file"
  git -C "$relay_repo" config --local "credential.${evidence_url}.useHttpPath" "false"
  echo "AUDIT_RELAY_CREDENTIALS=CANONICAL_STORE_ALIGNED"
}

WORKER_SERVICE="edarsahub-universal-worker"
MCP_SERVICE="edarsahub-worker-mcp"
INSTALLER="$APP/tools/bootstrap/install_bootstrap_watchdog.sh"
SAFETY_GUARD="$APP/tools/mirror_sync/shared_app_safety_guard.sh"
PREFERRED_JOB_ID="${1:-}"

log(){ printf '%s %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

cd "$APP"

test -r "$SAFETY_GUARD" || {
  echo "PREVIEW_RUNTIME_RECOVERY=SAFETY_GUARD_MISSING"
  echo "PRODUCTION_TOUCHED=NO"
  exit 79
}
. "$SAFETY_GUARD"

ENV_NAME="$(printf '%s' "${EDARSA_ENV:-${APP_ENV:-${ENVIRONMENT:-PREVIEW}}}" | tr '[:lower:]' '[:upper:]')"
case "$ENV_NAME" in
  *PROD*)
    echo "PREVIEW_RUNTIME_RECOVERY=BLOCKED_PRODUCTION_ENV"
    echo "PRODUCTION_TOUCHED=NO"
    exit 80
    ;;
esac

BRANCH="$(git branch --show-current)"
if [ "$BRANCH" != "$DEV_BRANCH" ]; then
  echo "PREVIEW_RUNTIME_RECOVERY=BLOCKED_WRONG_BRANCH"
  echo "EXPECTED=$DEV_BRANCH"
  echo "ACTUAL=$BRANCH"
  exit 81
fi

if [ -n "$(edarsahub_effective_status)" ]; then
  echo "PREVIEW_RUNTIME_RECOVERY=DEFERRED_LOCAL_DIRTY"
  echo "LOCAL_WORK_PRESERVATION_REQUIRED=YES"
  echo "PRODUCTION_TOUCHED=NO"
  exit 82
fi
if edarsahub_expected_platform_system_deps_drift; then
  echo "PLATFORM_MANAGED_SYSTEM_DEPS_DRIFT=IGNORED_EXPECTED_EMPTY_RUNTIME"
fi

if [ -n "$PREFERRED_JOB_ID" ] && ! [[ "$PREFERRED_JOB_ID" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{2,120}$ ]]; then
  echo "PREVIEW_RUNTIME_RECOVERY=INVALID_PREFERRED_JOB_ID"
  exit 83
fi

log "PREVIEW_RUNTIME_RECOVERY=FETCH"
git fetch --quiet origin "$DEV_BRANCH"

read -r LOCAL_AHEAD REMOTE_AHEAD <<EOF
$(git rev-list --left-right --count "HEAD...origin/$DEV_BRANCH")
EOF

if [ "$LOCAL_AHEAD" -ne 0 ]; then
  echo "PREVIEW_RUNTIME_RECOVERY=BLOCKED_LOCAL_AHEAD"
  echo "LOCAL_AHEAD=$LOCAL_AHEAD"
  echo "REMOTE_AHEAD=$REMOTE_AHEAD"
  echo "PRODUCTION_TOUCHED=NO"
  exit 84
fi

if [ "$REMOTE_AHEAD" -gt 0 ]; then
  git merge --ff-only "origin/$DEV_BRANCH"
  log "PREVIEW_RUNTIME_RECOVERY=FAST_FORWARD_APPLIED"
else
  log "PREVIEW_RUNTIME_RECOVERY=ALREADY_ALIGNED"
fi

test -x "$INSTALLER" || chmod 0755 "$INSTALLER"
"$INSTALLER"

RECOVERY_STARTED_EPOCH="$(date +%s)"
ensure_backend_pythonpath_supervisor_env
ensure_audit_relay_canonical_credentials
supervisorctl reread || true
supervisorctl update || true
supervisorctl restart "$BACKEND_SERVICE"

BACKEND_READY=0
BACKEND_HTTP_CODE=000
for attempt in $(seq 1 18); do
  STATUS_OUT="$(supervisorctl status "$BACKEND_SERVICE" 2>&1 || true)"
  printf '%s\n' "$STATUS_OUT"
  BACKEND_HTTP_CODE="$(curl --silent --show-error \
    --connect-timeout 2 --max-time 5 \
    --output /tmp/edarsahub-backend-ready.json --write-out '%{http_code}' \
    "http://127.0.0.1:8001/api/health" || true)"
  echo "BACKEND_READY_ATTEMPT=$attempt"
  echo "BACKEND_READY_HTTP_CODE=$BACKEND_HTTP_CODE"

  case "$BACKEND_HTTP_CODE" in
    [1-5][0-9][0-9])
      BACKEND_READY=1
      break
      ;;
  esac
  sleep 5
done

if [ "$BACKEND_READY" -ne 1 ]; then
  echo "PREVIEW_RUNTIME_RECOVERY=BACKEND_NOT_READY"
  echo "FINAL_BACKEND_HTTP_CODE=$BACKEND_HTTP_CODE"
  echo "PRODUCTION_TOUCHED=NO"
  exit 88
fi

echo "PREVIEW_BACKEND_READY=YES"
if supervisorctl status "$MCP_SERVICE" >/dev/null 2>&1; then
  supervisorctl restart "$MCP_SERVICE" || supervisorctl start "$MCP_SERVICE"
  supervisorctl status "$MCP_SERVICE"
fi
supervisorctl restart "$WORKER_SERVICE" || supervisorctl start "$WORKER_SERVICE"
sleep 4
supervisorctl status "$WORKER_SERVICE"

QUEUE_SHA="$(git ls-remote origin refs/heads/worker/requests | awk '{print $1}')"
test "${#QUEUE_SHA}" -eq 40

HEADERS=(
  -H "X-Worker-Queue-Sha: $QUEUE_SHA"
  -H "Content-Type: application/json"
)
if [ -n "$PREFERRED_JOB_ID" ]; then
  HEADERS+=( -H "X-Worker-Preferred-Job-Id: $PREFERRED_JOB_ID" )
fi

HTTP_CODE="$(curl --silent --show-error \
  --connect-timeout 3 --max-time 20 \
  --output /tmp/edarsahub-local-wake.json --write-out '%{http_code}' \
  --request POST "http://127.0.0.1:8001/api/internal/worker/wake" \
  "${HEADERS[@]}" \
  --data '{}' || true)"

cat /tmp/edarsahub-local-wake.json 2>/dev/null || true
echo
echo "LOCAL_WAKE_HTTP_CODE=$HTTP_CODE"

case "$HTTP_CODE" in
  200|202|429)
    ;;
  409)
    if ! grep -qi 'worker wake already in progress' /tmp/edarsahub-local-wake.json 2>/dev/null; then
      echo "PREVIEW_RUNTIME_RECOVERY=WAKE_CONFLICT"
      exit 85
    fi
    ;;
  *)
    echo "PREVIEW_RUNTIME_RECOVERY=LOCAL_WAKE_FAILED"
    exit 86
    ;;
esac

for attempt in $(seq 1 12); do
  if [ -r "$APP/.git/universal-worker-queue/runtime/last_cycle_utc" ]; then
    LAST_CYCLE="$(cat "$APP/.git/universal-worker-queue/runtime/last_cycle_utc" 2>/dev/null || true)"
    LAST_CYCLE_EPOCH="$(date -d "$LAST_CYCLE" +%s 2>/dev/null || echo 0)"
    echo "WORKER_HEARTBEAT_ATTEMPT=$attempt"
    echo "WORKER_LAST_CYCLE_UTC=$LAST_CYCLE"
    if [ "$LAST_CYCLE_EPOCH" -ge "$RECOVERY_STARTED_EPOCH" ]; then
      echo "WORKER_HEARTBEAT_FRESH=YES"
      echo "PREVIEW_RUNTIME_RECOVERY=COMPLETE"
      echo "PRODUCTION_TOUCHED=NO"
      exit 0
    fi
  fi
  sleep 5
done

echo "PREVIEW_RUNTIME_RECOVERY=WORKER_HEARTBEAT_NOT_CONFIRMED"
echo "PRODUCTION_TOUCHED=NO"
exit 87
