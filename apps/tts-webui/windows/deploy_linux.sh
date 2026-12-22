#!/bin/bash
# Deploy the station (gateway + workers + asr + station.json) to a Linux box
# (the WSL2 Ubuntu on the 4090 machine) and (re)start it as a systemd service.
# Usage: ./deploy_linux.sh <ssh-alias>      (called by deploy.sh when the alias is Linux)
set -uo pipefail
cd "$(dirname "$0")"
ALIAS="${1:?ssh alias required}"
echo "== deploying (linux) via $ALIAS =="

STATION_JSON="$(mktemp)"
STATION=$(python3 - "$STATION_JSON" <<'PY'
import json, sys
c = json.load(open("../config.json", encoding="utf-8"))
w = c.get("windows") or {}
station = w.get("station") or "/opt/tts/station"
out = {"station": station,
       "gateway_port": w.get("gateway_port") or 8321,
       "gateway_host": w.get("gateway_host") or "127.0.0.1",
       "allow_from": w.get("allow_from") or [],
       "asr_python": w.get("asr_python"),
       "engines": w.get("engines") or {},
       "gc": w.get("gc") or {}}
with open(sys.argv[1], "w", encoding="utf-8") as f:
    json.dump(out, f, ensure_ascii=False, indent=1)
print(station)
PY
) || { echo "DEPLOY_FAIL: cannot read ../config.json"; exit 1; }
echo "-- station: $STATION"

ssh "$ALIAS" "mkdir -p '$STATION/workers' '$STATION/refs' '$STATION/out' '$STATION/logs' && echo DIR_OK" || exit 1
scp -q gateway.py asr_once.py "$ALIAS":"$STATION/" || exit 1
scp -q workers/*.py "$ALIAS":"$STATION/workers/" || exit 1
scp -q "$STATION_JSON" "$ALIAS":"$STATION/station.json" || exit 1
scp -q tts-gateway.service "$ALIAS":/tmp/tts-gateway.service || exit 1
rm -f "$STATION_JSON"

# Ask the running gateway to exit politely (workers stay alive and get adopted
# back), then (re)install + restart the unit. KillMode=process keeps workers.
OUT=$(ssh "$ALIAS" 'curl -s -m 3 -X POST http://127.0.0.1:8321/api/shutdown >/dev/null 2>&1; sleep 1; sudo install -m 644 /tmp/tts-gateway.service /etc/systemd/system/tts-gateway.service && sudo systemctl daemon-reload && sudo systemctl enable tts-gateway >/dev/null 2>&1; sudo systemctl restart tts-gateway; for i in $(seq 1 20); do sleep 1; curl -fsS -m 2 http://127.0.0.1:8321/api/ping >/dev/null 2>&1 && { echo PING_OK; exit 0; }; done; echo PING_FAIL; systemctl status tts-gateway --no-pager | tail -5; tail -20 '"$STATION"'/logs/gateway.log' 2>&1)
echo "$OUT"
if echo "$OUT" | grep -q PING_OK; then echo "DEPLOY_OK ($ALIAS)"; else echo "DEPLOY_FAIL: gateway did not answer /api/ping"; exit 1; fi
