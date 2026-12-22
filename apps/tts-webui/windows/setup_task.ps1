# TTS-Station gateway scheduled task setup. ASCII ONLY in this file
# (Windows PowerShell 5 reads -File scripts as ANSI/GBK; Chinese would break parsing).
# Creates/refreshes task "TTSStation" (SYSTEM, run at boot), then starts it
# and verifies the gateway answers on 127.0.0.1:8321.

$py = "C:\tts\F5-TTS\.venv\Scripts\python.exe"
$script = "C:\tts\TTS-Station\gateway.py"

if (-not (Test-Path $py)) { Write-Output "ERR_NO_PYTHON $py"; exit 1 }
if (-not (Test-Path $script)) { Write-Output "ERR_NO_GATEWAY $script"; exit 1 }

# Stop a running gateway politely first (workers stay alive and get adopted back).
try {
  Invoke-WebRequest -UseBasicParsing -Method POST -Uri "http://127.0.0.1:8321/api/shutdown" -TimeoutSec 3 | Out-Null
  Start-Sleep -Seconds 1
} catch { }

schtasks /end /tn TTSStation 2>$null | Out-Null
schtasks /delete /tn TTSStation /f 2>$null | Out-Null

$tr = '"' + $py + '" "' + $script + '"'
schtasks /create /f /tn TTSStation /tr $tr /sc onstart /ru SYSTEM /rl HIGHEST | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Output "ERR_CREATE_TASK"; exit 1 }
schtasks /run /tn TTSStation | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Output "ERR_RUN_TASK"; exit 1 }

$ok = $false
for ($i = 0; $i -lt 20; $i++) {
  Start-Sleep -Seconds 1
  try {
    $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8321/api/ping" -TimeoutSec 2
    if ($r.StatusCode -eq 200) { $ok = $true; break }
  } catch { }
}
if ($ok) {
  Write-Output "PING_OK"
} else {
  Write-Output "PING_FAIL"
  $log = "C:\tts\TTS-Station\logs\gateway.log"
  if (Test-Path $log) { Get-Content $log -Tail 20 }
  exit 1
}
