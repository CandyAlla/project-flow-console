#!/bin/zsh

set -euo pipefail

SCRIPT_DIR="${0:A:h}"
PROFILE="${PROJECT_FLOW_PROFILE:-}"
if [[ -n "$PROFILE" ]]; then
  PROFILE_PORT="$(/usr/bin/python3 -c 'import json,sys; print(json.load(open(sys.argv[1], encoding="utf-8")).get("port", 4318))' "$PROFILE")"
  PORT="${PROJECT_FLOW_PORT:-$PROFILE_PORT}"
  HEALTH_PATH="api/health"
else
  PORT="${PROJECT_FLOW_HUB_PORT:-4318}"
  HEALTH_PATH="api/hub/projects"
fi
URL="http://127.0.0.1:${PORT}/"

cd "$SCRIPT_DIR"

CONTROLLER_RUNNING=0
if /usr/bin/curl --silent --fail "${URL}${HEALTH_PATH}" >/dev/null 2>&1; then
  CONTROLLER_RUNNING=1
fi

# Keep an already-running legacy single-project service untouched. Its active jobs
# must finish in the process that owns them; the Hub can take over after restart.
if [[ "$CONTROLLER_RUNNING" == "0" && -z "$PROFILE" ]] && /usr/bin/curl --silent --fail "${URL}api/health" >/dev/null 2>&1; then
  CONTROLLER_RUNNING=1
fi

MEMORY_PID=""
MEMORY_PORT="${DEVCONDUCTOR_MEMORY_PORT:-4328}"
MEMORY_URL="http://127.0.0.1:${MEMORY_PORT}/health"
cleanup_memory() {
  if [[ -n "$MEMORY_PID" ]]; then
    /bin/kill "$MEMORY_PID" >/dev/null 2>&1 || true
    wait "$MEMORY_PID" >/dev/null 2>&1 || true
  fi
}
trap cleanup_memory EXIT INT TERM
if [[ "${DEVCONDUCTOR_MEMORY_AUTOSTART:-1}" != "0" ]] && ! /usr/bin/curl --silent --fail "$MEMORY_URL" >/dev/null 2>&1; then
  if [[ "$CONTROLLER_RUNNING" == "1" ]]; then
    # The existing controller outlives this launcher. Keep its recovered memory
    # service independent of the launcher's EXIT cleanup and Terminal lifetime.
    /bin/mkdir -p "$SCRIPT_DIR/.runtime/memory"
    /usr/bin/nohup /usr/bin/python3 "$SCRIPT_DIR/memory_hub.py" --port "$MEMORY_PORT" \
      </dev/null >>"$SCRIPT_DIR/.runtime/memory/service.log" 2>&1 &!
  else
    /usr/bin/python3 "$SCRIPT_DIR/memory_hub.py" --port "$MEMORY_PORT" &
    MEMORY_PID="$!"
  fi
  for _ in {1..20}; do
    /usr/bin/curl --silent --fail "$MEMORY_URL" >/dev/null 2>&1 && break
    /bin/sleep 0.1
  done
fi

if [[ "$CONTROLLER_RUNNING" == "1" ]]; then
  /usr/bin/open "$URL"
  exit 0
fi

(
  /bin/sleep 0.8
  /usr/bin/open "$URL"
) &

if [[ -n "$PROFILE" ]]; then
  /usr/bin/python3 "$SCRIPT_DIR/server.py" --profile "$PROFILE" --port "$PORT"
  exit "$?"
fi

/usr/bin/python3 "$SCRIPT_DIR/hub.py" --port "$PORT"
