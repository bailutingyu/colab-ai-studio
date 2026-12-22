#!/bin/bash
# Deploy the Windows side (gateway + workers + asr + station.json) to the
# station directory named in ../config.json, and (re)start the gateway via a
# SYSTEM scheduled task.
# Usage: ./deploy.sh [ssh-alias]   (default: your-gpu-host, fallback your-gpu-host-2)
set -uo pipefail
cd "$(dirname "$0")"

ALIAS="${1:-}"
# Aliases come from ../config.json (windows.aliases); a Linux target (the WSL2
# station, 2026-09) is handed to deploy_linux.sh, Windows targets continue below.
ALIASES=$(python3 -c 'import json;print(" ".join((json.load(open("../config.json",encoding="utf-8")).get("windows") or {}).get("aliases") or ["your-gpu-host","your-gpu-host-2"]))' 2>/dev/null || echo "your-gpu-host your-gpu-host-2")
if [ -z "$ALIAS" ]; then
  for a in $ALIASES; do
    if ssh -o ConnectTimeout=8 -o BatchMode=yes "$a" "uname 2>/dev/null || Write-Output SSH_OK" 2>/dev/null | grep -qE "Linux|SSH_OK"; then
      ALIAS="$a"; break
    fi
  done
fi
if [ -n "$ALIAS" ] && ssh -o ConnectTimeout=8 -o BatchMode=yes "$ALIAS" "uname" 2>/dev/null | grep -q Linux; then
  exec ./deploy_linux.sh "$ALIAS"
fi
if [ -z "$ALIAS" ]; then
  for a in your-gpu-host your-gpu-host-2; do
    if ssh -o ConnectTimeout=8 -o BatchMode=yes "$a" "Write-Output SSH_OK" 2>/dev/null | grep -q SSH_OK; then
      ALIAS="$a"; break
    fi
  done
fi
if [ -z "$ALIAS" ]; then
  echo "DEPLOY_FAIL: no reachable ssh alias (tried your-gpu-host, your-gpu-host-2)"; exit 1
fi
echo "== deploying via $ALIAS =="

# station.json carries every Windows path, generated from config.json so the
# two sides can never drift apart.
STATION_JSON="$(mktemp)"
STATION_WIN=$(python3 - "$STATION_JSON" <<'PY'
import json, sys
c = json.load(open("../config.json", encoding="utf-8"))
w = c.get("windows") or {}
station = w.get("station") or r"C:\tts\TTS-Station"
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
STATION_FWD=$(printf '%s' "$STATION_WIN" | tr '\\' '/')
echo "-- station: $STATION_WIN"

echo "-- creating directories"
ssh "$ALIAS" "New-Item -ItemType Directory -Force -Path '$STATION_WIN', '$STATION_WIN\\workers', '$STATION_WIN\\refs', '$STATION_WIN\\out', '$STATION_WIN\\logs' | Out-Null; Write-Output DIR_OK" || exit 1

echo "-- copying files"
scp -q gateway.py asr_once.py "$ALIAS":"$STATION_FWD/" || exit 1
scp -q workers/*.py "$ALIAS":"$STATION_FWD/workers/" || exit 1
scp -q "$STATION_JSON" "$ALIAS":"$STATION_FWD/station.json" || exit 1
scp -q setup_task.ps1 "$ALIAS":'C:/Windows/Temp/tts_setup_task.ps1' || exit 1
rm -f "$STATION_JSON"

echo "-- installing scheduled task + starting gateway"
OUT=$(ssh "$ALIAS" 'powershell -NoProfile -ExecutionPolicy Bypass -File C:\Windows\Temp\tts_setup_task.ps1' 2>&1)
echo "$OUT"
if echo "$OUT" | grep -q PING_OK; then
  echo "DEPLOY_OK ($ALIAS)"
else
  echo "DEPLOY_FAIL: gateway did not answer /api/ping"; exit 1
fi
