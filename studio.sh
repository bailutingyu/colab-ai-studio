#!/usr/bin/env bash
# ==============================================================================
# Colab AI Studio · 11 合一云端 AI 创作工作站 一键总控脚本
# ==============================================================================
# 一套共享 ComfyUI + 11 大开源多模态创作模块 + 统一暗房门户网关 + 智能 VRAM 管家
# + Cloudflare HTTPS 公网穿透 (Basic Auth) + 6 分钟防休眠保活 + 零凭证算力同步桥
#
# 快速开始：
#   ./studio.sh start                     # 蹲守 96GB RTX PRO 6000 (G4) 并一键部署
#   ./studio.sh start --any-gpu           # 按 G4 -> A100 -> H100 -> L4 顺位自动抢卡并部署
#   ./studio.sh start --gpu L4            # 指定卡型部署 (G4 / A100 / H100 / L4 / T4)
#   ./studio.sh start --with-drive        # 部署前交互挂载 Google Drive（复用云盘模型缓存）
#   ./studio.sh status                    # 查看在线 GPU、算力余额、公网地址与实时显存
#   ./studio.sh free                      # 远程一键安全清理云端显存/内存缓存
#   ./studio.sh sync-drive                # 用低成本 CPU 实例把模型缓存同步到 Google Drive
#   ./studio.sh ai-info                   # 查看 /llms.txt、/openapi.json 等 AI Agent 接入信息
#   ./studio.sh stop                      # 一键停机释放 GPU 并确认 0 残留实例
# ==============================================================================

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")" && pwd)"
SCRIPT_DIR="$PROJECT_DIR/scripts"
APPS_DIR="$PROJECT_DIR/apps"
OUTPUT_DIR="$PROJECT_DIR/outputs"
mkdir -p "$OUTPUT_DIR"

# 可选加载同目录 .env 配置
if [[ -f "$PROJECT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$PROJECT_DIR/.env"
  set +a
fi

H3_SRC="$APPS_DIR/minimax-h3-webui"
QI_SRC="$APPS_DIR/qwen-image-webui"
TELA_SRC="$APPS_DIR/tela-webui"
TTS_SRC="$APPS_DIR/tts-webui"

H3_ZIP="$OUTPUT_DIR/MiniMaxH3-WebUI-colab.zip"
QI_ZIP="$OUTPUT_DIR/QwenImage-WebUI-colab.zip"
TELA_ZIP="$OUTPUT_DIR/Tela-WebUI-colab.zip"
TTS_ZIP="$OUTPUT_DIR/TTS-WebUI-colab.zip"

LIVE_INFO="$OUTPUT_DIR/studio_live.json"
KEEPALIVE_PID="$OUTPUT_DIR/studio_keepalive.pid"
KEEPALIVE_LOG="$OUTPUT_DIR/studio_keepalive.log"
USAGE_BRIDGE_PID="$OUTPUT_DIR/studio_usage_bridge.pid"
USAGE_BRIDGE_LOG="$OUTPUT_DIR/studio_usage_bridge.log"

SESSION_NAME="${STUDIO_SESSION_NAME:-colab-studio}"
TARGET_GPU="${STUDIO_GPU:-G4}"
INTERVAL="${STUDIO_HUNT_INTERVAL:-90}"
MAX_ROUNDS=0
WITH_DRIVE=0
WITH_REF=1
SMOKE_TEST=0
NO_KEEPALIVE=0
DAEMON_KEEPALIVE=0
ANY_GPU=0
CORE_ONLY=0
WEBUI_USER="${STUDIO_AUTH_USER:-admin}"
WEBUI_PASS="${STUDIO_AUTH_PASS:-}"
LLM_API_KEY="${STUDIO_LLM_API_KEY:-}"
CF_TUNNEL_TOKEN="${CLOUDFLARE_TUNNEL_TOKEN:-}"
CF_PUBLIC_URL="${CLOUDFLARE_PUBLIC_URL:-}"
HF_TOKEN_VAL="${HF_TOKEN:-}"

CMD="${1:-help}"
shift || true

while [[ $# -gt 0 ]]; do
  case "$1" in
    --gpu) TARGET_GPU="$2"; shift 2 ;;
    --interval) INTERVAL="$2"; shift 2 ;;
    --max-rounds) MAX_ROUNDS="$2"; shift 2 ;;
    --with-drive) WITH_DRIVE=1; shift ;;
    --with-ref) WITH_REF=1; shift ;;
    --no-ref) WITH_REF=0; shift ;;
    --core-only) CORE_ONLY=1; shift ;;
    --smoke-test) SMOKE_TEST=1; shift ;;
    --no-smoke-test) SMOKE_TEST=0; shift ;;
    --no-keepalive) NO_KEEPALIVE=1; shift ;;
    --daemon-keepalive) DAEMON_KEEPALIVE=1; shift ;;
    --any-gpu) ANY_GPU=1; shift ;;
    --session) SESSION_NAME="$2"; shift 2 ;;
    --user) WEBUI_USER="$2"; shift 2 ;;
    --pass) WEBUI_PASS="$2"; shift 2 ;;
    --llm-api-key) LLM_API_KEY="$2"; shift 2 ;;
    --cf-tunnel-token) CF_TUNNEL_TOKEN="$2"; shift 2 ;;
    --cf-url) CF_PUBLIC_URL="$2"; shift 2 ;;
    -h|--help) CMD="help"; shift ;;
    *) echo "[studio] 未知参数: $1" >&2; exit 1 ;;
  esac
done

check_colab_cli() {
  if ! command -v colab >/dev/null 2>&1; then
    echo "[studio] 未检测到 google-colab-cli (colab 命令)。请先安装：" >&2
    echo "         uv tool install google-colab-cli" >&2
    echo "         # 或 pip install google-colab-cli" >&2
    echo "         安装后运行 colab whoami 完成 Google 账号 OAuth 授权。" >&2
    exit 1
  fi
}

pack_dir_zip() {
  local src_dir="$1"
  local out_zip="$2"
  local label="$3"
  python3 - "$src_dir" "$out_zip" "$label" <<'PYEOF'
import sys, zipfile
from pathlib import Path

src, out, label = Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3]
if not src.is_dir():
    raise SystemExit(f"[studio] 找不到源目录: {src}")
out.parent.mkdir(parents=True, exist_ok=True)
EXCLUDE_DIRS = {".git", ".agents", "__pycache__", "outputs", "uploads", "thumbs", "memory", "voices", "logs", "tmp"}
EXCLUDE_FILES = {".running.json", ".gitignore", ".DS_Store", ".env", ".env.local"}
cnt = 0
with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
    for p in sorted(src.rglob("*")):
        rel = p.relative_to(src)
        if p.is_dir() or any(part in EXCLUDE_DIRS for part in rel.parts):
            continue
        if p.name in EXCLUDE_FILES or p.name.startswith(("._", ".env.")) or p.suffix in (".pyc", ".pyo", ".log", ".bak", ".pem", ".key") or (p.name == "config.json" and label != "TTS-WebUI"):
            continue
        zf.write(p, rel.as_posix())
        cnt += 1
print(f"[studio] 已打包 {label} ({cnt} 文件) -> {out.name} ({out.stat().st_size / 1024:.1f} KB)")
PYEOF
}

pack_all_zips() {
  pack_dir_zip "$QI_SRC" "$QI_ZIP" "QwenImage-WebUI"
  pack_dir_zip "$H3_SRC" "$H3_ZIP" "MiniMaxH3-WebUI"
  pack_dir_zip "$TELA_SRC" "$TELA_ZIP" "Tela-WebUI"
  pack_dir_zip "$TTS_SRC" "$TTS_ZIP" "TTS-WebUI"
}

ensure_zips() {
  [[ -f "$QI_ZIP" ]] || pack_dir_zip "$QI_SRC" "$QI_ZIP" "QwenImage-WebUI"
  [[ -f "$H3_ZIP" ]] || pack_dir_zip "$H3_SRC" "$H3_ZIP" "MiniMaxH3-WebUI"
  [[ -f "$TELA_ZIP" ]] || pack_dir_zip "$TELA_SRC" "$TELA_ZIP" "Tela-WebUI"
  [[ -f "$TTS_ZIP" ]] || pack_dir_zip "$TTS_SRC" "$TTS_ZIP" "TTS-WebUI"
}

try_gpu() {
  local gpu="$1"
  local hm="$2"
  local label="$gpu"
  local rc=0
  local tmp_log="$OUTPUT_DIR/.hunt_new.log"
  if [[ "$hm" == "1" ]]; then
    label="$gpu (High-RAM)"
    echo "[studio $(date '+%H:%M:%S')] 探测 GPU: $label ..." >&2
    COLAB_CLI_ASSIGN_RETRIES=0 colab new -s "$SESSION_NAME" --gpu "$gpu" --high-mem >"$tmp_log" 2>&1 || rc=$?
  else
    echo "[studio $(date '+%H:%M:%S')] 探测 GPU: $label ..." >&2
    COLAB_CLI_ASSIGN_RETRIES=0 colab new -s "$SESSION_NAME" --gpu "$gpu" >"$tmp_log" 2>&1 || rc=$?
  fi
  if [[ "$rc" -eq 0 ]]; then
    echo "$gpu:$label"
    return 0
  fi
  if grep -qiE "Service Unavailable|400|quota|capacity|not available|NO_BACKENDS" "$tmp_log"; then
    echo "[studio $(date '+%H:%M:%S')]   -> $label 暂缺（0 算力消耗）" >&2
    return 1
  fi
  echo "[studio] 申请异常 (rc=$rc)：" >&2
  tail -n 20 "$tmp_log" >&2
  return 2
}

deploy_on_session() {
  local selected_gpu="$1"
  local selected_label="$2"
  ensure_zips

  if [[ "$WITH_DRIVE" == "1" ]]; then
    echo "[studio] 挂载 Google Drive（请在弹出的浏览器中确认授权后回车）..."
    colab drivemount -s "$SESSION_NAME"
  else
    echo "[studio] 无人值守部署模式：直接走 Hugging Face 高速拉取（若已挂载 Drive 自动优先复用本地缓存）。"
  fi

  echo "[studio] 上传 WebUI 打包与云端服务脚本到 $selected_label ..."
  colab upload -s "$SESSION_NAME" "$H3_ZIP" /content/MiniMaxH3-WebUI-colab.zip
  colab upload -s "$SESSION_NAME" "$QI_ZIP" /content/QwenImage-WebUI-colab.zip
  colab upload -s "$SESSION_NAME" "$TELA_ZIP" /content/Tela-WebUI-colab.zip
  colab upload -s "$SESSION_NAME" "$TTS_ZIP" /content/TTS-WebUI-colab.zip
  colab upload -s "$SESSION_NAME" "$PROJECT_DIR/webui/index.html" /content/qwen4_webui_index.html
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_deploy.py" /content/studio_deploy.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_asr_server.py" /content/studio_asr_server.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_llm_server.py" /content/studio_llm_server.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_agent_harness.py" /content/studio_agent_harness.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_tts_setup.py" /content/studio_tts_setup.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_gateway.py" /content/studio_gateway_v2.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_extras.py" /content/studio_extras.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_tunnel_watchdog.py" /content/studio_tunnel_watchdog.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/tela_studio_ui.html" /content/tela_studio_ui.html
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_audio_server.py" /content/studio_audio_server.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_post_server.py" /content/studio_post_server.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_lora_server.py" /content/studio_lora_server.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/qwen21_lora_trainer.py" /content/qwen21_lora_trainer.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_render_server.py" /content/studio_render_server.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_drive_server.py" /content/studio_drive_server.py
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/setup_render_env.py" /content/setup_render_env.py
  [[ -f "$PROJECT_DIR/docs/RENDER_ENV.md" ]] && colab upload -s "$SESSION_NAME" "$PROJECT_DIR/docs/RENDER_ENV.md" /content/RENDER_ENV.md
  colab upload -s "$SESSION_NAME" "$SCRIPT_DIR/studio_expand_6in1.py" /content/studio_expand_6in1.py

  local py_args=("--h3-zip" "/content/MiniMaxH3-WebUI-colab.zip" "--qi-zip" "/content/QwenImage-WebUI-colab.zip" "--webui-user" "$WEBUI_USER")
  if [[ -n "$WEBUI_PASS" ]]; then py_args+=("--webui-pass" "$WEBUI_PASS"); fi
  if [[ "$WITH_REF" == "1" ]]; then py_args+=("--with-ref"); fi
  if [[ "$SMOKE_TEST" == "1" ]]; then py_args+=("--smoke-test"); fi
  local args_json
  args_json="$(python3 -c 'import json, sys; print(json.dumps(sys.argv[1:]))' "${py_args[@]}")"
  local deploy_env_json
  deploy_env_json="$(python3 -c 'import json, sys; print(json.dumps({"HF_TOKEN": sys.argv[1]}))' "$HF_TOKEN_VAL")"

  echo "[studio] 阶段 1/2：部署共享 ComfyUI + Qwen Image 2.1 + MiniMax H3 + 统一创作工坊网关..."
  local attempt=1
  while (( attempt <= 3 )); do
    if colab exec -s "$SESSION_NAME" --timeout 0 <<PYEOF
import os, subprocess, sys
env = os.environ.copy()
for k, v in ($deploy_env_json).items():
    if v:
        env[k] = v
cmd = [sys.executable, "-u", "/content/studio_deploy.py", *($args_json)]
p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
assert p.stdout is not None
for line in p.stdout:
    print(line, end="", flush=True)
rc = p.wait()
if rc != 0:
    raise SystemExit(rc)
PYEOF
    then
      break
    fi
    if (( attempt == 3 )); then
      echo "[studio] 远端基础部署连续 3 次失败" >&2
      return 1
    fi
    echo "[studio] colab exec 连接抖动，5 秒后重试 ($attempt/3)..." >&2
    sleep 5
    attempt=$((attempt + 1))
  done

  if [[ "$CORE_ONLY" != "1" ]]; then
    echo "[studio] 阶段 2/2：扩展部署 Tela + WhisperX ASR + Qwen4-35B + TTS + Audio/Post/LoRA + 3D 渲染 + 云盘 + 11 合一门户..."
    local cf_env_json
    cf_env_json="$(python3 -c 'import json, sys; print(json.dumps({"CLOUDFLARE_TUNNEL_TOKEN": sys.argv[1], "CLOUDFLARE_PUBLIC_URL": sys.argv[2], "STUDIO_SESSION_NAME": sys.argv[3], "STUDIO_LLM_API_KEY": sys.argv[4], "HF_TOKEN": sys.argv[5]}))' "$CF_TUNNEL_TOKEN" "$CF_PUBLIC_URL" "$SESSION_NAME" "$LLM_API_KEY" "$HF_TOKEN_VAL")"
    colab exec -s "$SESSION_NAME" --timeout 0 <<PYEOF
import os, subprocess, sys
env = os.environ.copy()
for k, v in ($cf_env_json).items():
    if v:
        env[k] = v
p = subprocess.Popen([sys.executable, "-u", "/content/studio_expand_6in1.py"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
assert p.stdout is not None
for line in p.stdout:
    print(line, end="", flush=True)
rc = p.wait()
if rc != 0:
    raise SystemExit(rc)
PYEOF
  fi

  colab download -s "$SESSION_NAME" /content/studio_live_info.json "$LIVE_INFO"
  python3 - "$LIVE_INFO" "$SESSION_NAME" "$selected_gpu" "$selected_label" <<'PYEOF'
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
d = json.loads(p.read_text(encoding="utf-8"))
d["session_name"] = sys.argv[2]
d["selected_gpu"] = sys.argv[3]
d["selected_label"] = sys.argv[4]
p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
PYEOF
}

print_live_summary() {
  python3 - "$LIVE_INFO" <<'PYEOF'
import json, sys
from pathlib import Path
d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
gpu = d.get("gpu") or {}
tela = d.get("tela") or {}
qi = d.get("qwen_image_default_models") or {}
print("\n============================================================")
print("  Colab AI Studio · 11 合一云端创作工作站已就绪")
print("============================================================")
print(f"  Colab 会话名 : {d.get('session_name')}")
print(f"  运行 GPU     : {gpu.get('name')} ({gpu.get('vram_total_mib')} MiB, sm_{gpu.get('sm_arch')})")
print(f"  统一入口     : {d.get('studio_public_url')}")
print(f"  图像创作     : {d.get('image_public_url')}")
print(f"  视频创作     : {d.get('video_public_url')}")
for label, key in (
    ("Tela 极速    ", "tela_public_url"),
    ("LLM 对话     ", "llm_public_url"),
    ("TTS 语音克隆 ", "tts_public_url"),
    ("ASR 语音转录 ", "asr_public_url"),
    ("Audio 音乐   ", "audio_public_url"),
    ("Post 后期    ", "post_public_url"),
    ("LoRA 炼丹    ", "lora_public_url"),
    ("3D 渲染工坊  ", "render_public_url"),
    ("Drive 云盘   ", "drive_public_url"),
):
    if d.get(key):
        print(f"  {label}: {d.get(key)}")
if d.get("llm_api_base"):
    print(f"  OpenAI API   : {d.get('llm_api_base')}")
print("------------------------------------------------------------")
print(f"  登录账号     : {d.get('webui_auth_user')}")
print(f"  登录密码     : {d.get('webui_auth_pass')}")
if d.get("llm_api_key"):
    print(f"  LLM API Key  : {d.get('llm_api_key')}")
print(f"  图像默认精度 : {qi.get('unet')} + {qi.get('clip')}")
print(f"  Tela 状态    : {'已安装 ' + str(tela.get('version')) if tela.get('installed') else '未安装'}")
print("------------------------------------------------------------")
print("  远程清显存   : ./studio.sh free")
print("  查看状态     : ./studio.sh status")
print("  AI Agent 接入: ./studio.sh ai-info")
print("  一键停机     : ./studio.sh stop")
print("============================================================\n")
PYEOF
}

is_usage_bridge_alive() {
  [[ -f "$USAGE_BRIDGE_PID" ]] || return 1
  local pid
  pid="$(cat "$USAGE_BRIDGE_PID" 2>/dev/null || true)"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null || return 1
  ps -p "$pid" -o command= 2>/dev/null | grep -q "studio_usage_bridge.py"
}

ensure_usage_bridge_alive() {
  [[ -f "$LIVE_INFO" ]] || return 0
  if ! is_usage_bridge_alive; then
    echo "[keepalive $(date '+%Y-%m-%d %H:%M:%S')] 检测到算力同步桥未在线，正在自动重拉..."
    start_usage_bridge_daemon
  fi
}

start_usage_bridge_daemon() {
  stop_usage_bridge_daemon
  local bridge_script="$SCRIPT_DIR/studio_usage_bridge.py"
  [[ -f "$bridge_script" ]] || return 0
  touch "$USAGE_BRIDGE_LOG"
  local pid
  pid="$(python3 - "$bridge_script" "$LIVE_INFO" "$USAGE_BRIDGE_LOG" <<'PYEOF'
import shutil, subprocess, sys
from pathlib import Path
bridge_script, live_info, log_path = sys.argv[1], sys.argv[2], sys.argv[3]
py = str(Path.home() / ".local/share/uv/tools/google-colab-cli/bin/python")
if not Path(py).exists():
    py = shutil.which("python3") or sys.executable
with open(log_path, "ab") as lf:
    p = subprocess.Popen(
        [py, "-u", bridge_script, "--live-info", live_info],
        stdin=subprocess.DEVNULL,
        stdout=lf,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
    )
print(p.pid)
PYEOF
)"
  echo "$pid" > "$USAGE_BRIDGE_PID"
  sleep 1
  if kill -0 "$pid" 2>/dev/null; then
    echo "[studio] 已启动实时算力同步桥 (PID=${pid}, 日志: ${USAGE_BRIDGE_LOG})"
  else
    echo "[studio] 警告：实时算力同步桥启动失败，请查看 ${USAGE_BRIDGE_LOG}" >&2
  fi
}

stop_usage_bridge_daemon() {
  if [[ -f "$USAGE_BRIDGE_PID" ]]; then
    local pid
    pid="$(cat "$USAGE_BRIDGE_PID" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null && ps -p "$pid" -o command= 2>/dev/null | grep -q "studio_usage_bridge.py"; then
      kill "$pid" 2>/dev/null || true
      local i
      for i in {1..10}; do
        kill -0 "$pid" 2>/dev/null || break
        sleep 0.2
      done
      kill -0 "$pid" 2>/dev/null && kill -9 "$pid" 2>/dev/null || true
      echo "[studio] 已停止实时算力同步桥 (PID=$pid)"
    fi
    rm -f "$USAGE_BRIDGE_PID"
  fi
}

keepalive_loop() {
  echo "[studio $(date '+%H:%M:%S')] 启动防空闲保活 + 隧道自愈同步 + 空闲自动停机守护（每 6 分钟心跳，./studio.sh stop 可随时停止）..."
  local miss=0
  while true; do
    if colab sessions </dev/null 2>/dev/null | grep -q "\[$SESSION_NAME\]"; then
      miss=0
      local out=""
      out="$(python3 - "$SESSION_NAME" <<'PYWRAP' 2>&1 || true
import subprocess, sys
sess = sys.argv[1]
code = r'''
import base64, json, subprocess, time, urllib.request
from pathlib import Path
g = subprocess.run(
    ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
    capture_output=True, text=True, check=False
).stdout.strip()
pub_url = ""
idle_s, auto_m, should_stop = 0, 0, False
info_p = Path("/content/studio_live_info.json")
if info_p.exists():
    try:
        info = json.loads(info_p.read_text(encoding="utf-8"))
        pub_url = info.get("studio_public_url") or ""
        auth = "Basic " + base64.b64encode(f"{info['webui_auth_user']}:{info['webui_auth_pass']}".encode()).decode()
        req = urllib.request.Request("http://127.0.0.1:18899/studio/api/status", headers={"Authorization": auth})
        with urllib.request.urlopen(req, timeout=8) as r:
            st = json.loads(r.read().decode("utf-8"))
        idle_s = int(st.get("idle_seconds") or 0)
        auto_m = int(st.get("auto_stop_minutes") or 0)
        should_stop = bool(st.get("should_auto_stop"))
        if should_stop:
            try:
                breq = urllib.request.Request("http://127.0.0.1:18899/studio/api/backup-data", data=b"{}", headers={"Authorization": auth, "Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(breq, timeout=30).read()
            except Exception:
                pass
            print(f"keepalive-autostop idle={idle_s}s limit={auto_m}m", flush=True)
    except Exception:
        pass
print("keepalive-ok", time.strftime("%H:%M:%S"), f"gpu=[{g}]", f"idle={idle_s//60}m/{auto_m}m", f"url={pub_url}", flush=True)
'''
try:
    r = subprocess.run(["colab", "exec", "-s", sess, "--timeout", "45"], input=code, text=True, capture_output=True, timeout=70)
    lines = [ln for ln in (r.stdout + "\n" + r.stderr).splitlines() if any(k in ln for k in ("keepalive-ok", "keepalive-autostop", "Error", "Exception"))]
    print("\n".join(lines[-2:]))
except subprocess.TimeoutExpired:
    print("keepalive-timeout (killed after 70s, will retry next cycle)")
PYWRAP
)"
      echo "[keepalive $(date '+%Y-%m-%d %H:%M:%S')] ${out:-heartbeat-sent}"

      if [[ "$out" == *"url=https://"* && -f "$LIVE_INFO" ]]; then
        local remote_url
        remote_url="$(printf '%s\n' "$out" | sed -n 's/.*url=\(https:\/\/[^ ]*\).*/\1/p' | tail -n 1)"
        if [[ -n "$remote_url" ]]; then
          python3 - "$LIVE_INFO" "$remote_url" <<'PYSYNC'
import json, sys
from pathlib import Path
p, new_u = Path(sys.argv[1]), sys.argv[2].rstrip("/")
d = json.loads(p.read_text(encoding="utf-8"))
if d.get("studio_public_url") != new_u:
    d["studio_public_url"] = new_u
    for k, sub in (("image_public_url","/apps/image/"),("video_public_url","/apps/video/"),("tela_public_url","/apps/tela/"),("llm_public_url","/apps/llm/"),("llm_api_base","/apps/llm/v1"),("tts_public_url","/apps/tts/"),("asr_public_url","/apps/asr/"),("audio_public_url","/apps/audio/"),("post_public_url","/apps/post/"),("lora_public_url","/apps/lora/"),("render_public_url","/apps/render/"),("drive_public_url","/apps/drive/")):
        d[k] = new_u + sub
    p.write_text(json.dumps(d, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"[keepalive] 检测到隧道自愈更新 -> 已同步本地 URL: {new_u}", flush=True)
PYSYNC
        fi
      fi

      if [[ "$out" == *"keepalive-autostop"* ]]; then
        echo "[keepalive $(date '+%Y-%m-%d %H:%M:%S')] 达到空闲自动停机阈值，已触发云盘备份并释放 [$SESSION_NAME]..."
        stop_usage_bridge_daemon
        colab stop -s "$SESSION_NAME" || true
        rm -f "$KEEPALIVE_PID" "$LIVE_INFO"
        break
      fi

      ensure_usage_bridge_alive
    else
      miss=$((miss + 1))
      echo "[keepalive $(date '+%Y-%m-%d %H:%M:%S')] 未检测到会话 [$SESSION_NAME] ($miss/3)"
      if (( miss >= 3 )); then
        echo "[keepalive $(date '+%Y-%m-%d %H:%M:%S')] 连续 3 次未检测到会话，保活守护退出。"
        stop_usage_bridge_daemon
        rm -f "$KEEPALIVE_PID"
        break
      fi
    fi
    sleep 360
  done
}

start_keepalive_daemon() {
  stop_keepalive_daemon
  start_usage_bridge_daemon
  : > "$KEEPALIVE_LOG"
  local script_abs="$PROJECT_DIR/$(basename "$0")"
  local pid
  pid="$(python3 - "$script_abs" "$SESSION_NAME" "$KEEPALIVE_LOG" <<'PYEOF'
import subprocess, sys
script_abs, session_name, log_path = sys.argv[1], sys.argv[2], sys.argv[3]
with open(log_path, "ab") as lf:
    p = subprocess.Popen(
        ["bash", script_abs, "keepalive-fg", "--session", session_name],
        stdin=subprocess.DEVNULL,
        stdout=lf,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        close_fds=True,
    )
print(p.pid)
PYEOF
)"
  echo "$pid" > "$KEEPALIVE_PID"
  sleep 2
  if kill -0 "$pid" 2>/dev/null; then
    echo "[studio] 已启动后台常驻保活守护 (PID=${pid}, 日志: ${KEEPALIVE_LOG})"
  else
    echo "[studio] 警告：后台保活守护启动失败，请查看 ${KEEPALIVE_LOG}" >&2
    return 1
  fi
}

stop_keepalive_daemon() {
  stop_usage_bridge_daemon
  if [[ -f "$KEEPALIVE_PID" ]]; then
    local pid
    pid="$(cat "$KEEPALIVE_PID" 2>/dev/null || true)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      pkill -P "$pid" 2>/dev/null || true
      kill "$pid" 2>/dev/null || true
      echo "[studio] 已停止保活守护进程 (PID=$pid)"
    fi
    rm -f "$KEEPALIVE_PID"
  fi
}

case "$CMD" in
  start|hunt-g4|hunt-any)
    check_colab_cli
    if [[ "$CMD" == "hunt-any" ]]; then ANY_GPU=1; fi
    if colab sessions </dev/null 2>/dev/null | grep -q "\[$SESSION_NAME\]"; then
      echo "[studio] 检测到已有活跃会话 [$SESSION_NAME]，直接在其上部署/更新统一工坊！"
      SEL_GPU="EXISTING"
      SEL_LABEL="Existing ($SESSION_NAME)"
    else
      targets=("${TARGET_GPU}:0")
      if [[ "$ANY_GPU" == "1" ]]; then
        targets=("G4:0" "A100:0" "A100:1" "H100:0" "L4:0")
      fi
      round=0
      hit=""
      while true; do
        round=$((round + 1))
        echo "[studio $(date '+%H:%M:%S')] === 第 ${round} 轮探测 (${targets[*]}) ==="
        for entry in "${targets[@]}"; do
          g="${entry%%:*}"
          hm="${entry##*:}"
          if hit="$(try_gpu "$g" "$hm")"; then
            break 2
          fi
        done
        if (( MAX_ROUNDS > 0 && round >= MAX_ROUNDS )); then
          echo "[studio] 已达最大轮数 ($MAX_ROUNDS)，退出。"
          exit 1
        fi
        echo "[studio $(date '+%H:%M:%S')] 暂未抢到目标卡，等待 ${INTERVAL}s 后继续..."
        sleep "$INTERVAL"
      done
      SEL_GPU="${hit%%:*}"
      SEL_LABEL="${hit#*:}"
      echo "[studio] 成功抢到 GPU: $SEL_LABEL (会话名: $SESSION_NAME)！"
    fi

    deploy_on_session "$SEL_GPU" "$SEL_LABEL"
    print_live_summary
    colab usage </dev/null || true
    if [[ "$DAEMON_KEEPALIVE" == "1" ]]; then
      start_keepalive_daemon
    elif [[ "$NO_KEEPALIVE" != "1" ]]; then
      start_usage_bridge_daemon
      keepalive_loop
    fi
    ;;

  keepalive)
    check_colab_cli
    start_keepalive_daemon
    ;;

  usage-bridge)
    check_colab_cli
    start_usage_bridge_daemon
    ;;

  keepalive-fg)
    check_colab_cli
    keepalive_loop
    ;;

  status)
    check_colab_cli
    echo "=== Colab 活跃会话 ==="
    colab sessions </dev/null
    echo ""
    echo "=== 算力余额与消耗速率 ==="
    colab usage </dev/null
    echo ""
    echo "=== 本地守护状态 ==="
    if [[ -f "$KEEPALIVE_PID" ]] && kill -0 "$(cat "$KEEPALIVE_PID" 2>/dev/null)" 2>/dev/null; then
      echo "保活守护运行中 (PID=$(cat "$KEEPALIVE_PID"), 日志: $KEEPALIVE_LOG)"
      tail -n 3 "$KEEPALIVE_LOG" 2>/dev/null || true
    else
      echo "保活守护未运行（执行 ./studio.sh keepalive 可后台启动）"
    fi
    if is_usage_bridge_alive; then
      echo "算力同步桥运行中 (PID=$(cat "$USAGE_BRIDGE_PID"), 日志: $USAGE_BRIDGE_LOG)"
      tail -n 2 "$USAGE_BRIDGE_LOG" 2>/dev/null || true
    else
      echo "算力同步桥未运行（执行 ./studio.sh usage-bridge 可启动）"
    fi
    if [[ -f "$LIVE_INFO" ]]; then
      print_live_summary
      python3 - "$LIVE_INFO" <<'PYEOF'
import base64, json, sys, time, urllib.request
from pathlib import Path
d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
auth = "Basic " + base64.b64encode(f"{d['webui_auth_user']}:{d['webui_auth_pass']}".encode()).decode()
try:
    req = urllib.request.Request(f"{d['studio_public_url']}/studio/api/status", headers={"Authorization": auth})
    with urllib.request.urlopen(req, timeout=10) as r:
        st = json.loads(r.read().decode("utf-8"))
    g, rm, q = st.get("gpu") or {}, st.get("ram") or {}, st.get("queue") or {}
    print(
        f"[health] 公网在线 | ComfyUI={st.get('comfy_ok')} | 图像={st.get('image_ok')} | "
        f"视频={st.get('video_ok')} | Tela={st.get('tela_ok')} | LLM={st.get('llm_ok')} | "
        f"TTS={st.get('tts_ok')} | ASR={st.get('asr_ok')}"
    )
    print(f"[health] 显存 {g.get('vram_used_mib',0)/1024:.1f}/{g.get('vram_total_mib',0)/1024:.1f} GB | 内存 {rm.get('used_mib',0)/1024:.1f}/{rm.get('total_mib',0)/1024:.1f} GB | 队列 run={q.get('running',0)} pend={q.get('pending',0)}")
except Exception as e:
    print(f"[health] 公网探活失败: {e}")
PYEOF
    else
      echo "尚未生成部署信息 ($LIVE_INFO)。"
    fi
    ;;

  free)
    if [[ ! -f "$LIVE_INFO" ]]; then
      echo "[studio] 找不到 $LIVE_INFO，请先启动工作站。" >&2
      exit 1
    fi
    python3 - "$LIVE_INFO" <<'PYEOF'
import base64, json, sys, urllib.request
from pathlib import Path
d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
auth = "Basic " + base64.b64encode(f"{d['webui_auth_user']}:{d['webui_auth_pass']}".encode()).decode()
req = urllib.request.Request(
    f"{d['studio_public_url']}/studio/api/free",
    data=b"{}",
    headers={"Authorization": auth, "Content-Type": "application/json"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=25) as r:
    res = json.loads(r.read().decode("utf-8"))
print(json.dumps(res, ensure_ascii=False, indent=2))
PYEOF
    ;;

  repack)
    pack_all_zips
    ;;

  sync-drive)
    check_colab_cli
    ensure_zips
    local_sess="drive-sync-studio"
    created_cpu=0
    if colab sessions </dev/null 2>/dev/null | grep -q "\[$SESSION_NAME\]"; then
      echo "[studio] 检测到活跃会话 [$SESSION_NAME]，直接将现成模型同步进 Google Drive..."
      local_sess="$SESSION_NAME"
    else
      echo "[studio] 启动低消耗 CPU 实例 [$local_sess] 预缓存模型到 Google Drive..."
      colab new -s "$local_sess"
      created_cpu=1
    fi
    echo "[studio] 挂载 Google Drive（请在弹出的浏览器页面点允许后回到终端回车）..."
    colab drivemount -s "$local_sess"
    colab upload -s "$local_sess" "$TELA_ZIP" /content/Tela-WebUI-colab.zip
    colab upload -s "$local_sess" "$TTS_ZIP" /content/TTS-WebUI-colab.zip
    colab upload -s "$local_sess" "$SCRIPT_DIR/tela_studio_ui.html" /content/tela_studio_ui.html
    colab upload -s "$local_sess" "$SCRIPT_DIR/sync_studio_6in1_to_drive.py" /content/sync_studio_6in1_to_drive.py
    colab exec -s "$local_sess" --timeout 0 -f "$SCRIPT_DIR/sync_studio_6in1_to_drive.py"
    if [[ "$created_cpu" == "1" ]]; then
      echo "[studio] 云盘同步完毕，自动释放 CPU 实例 [$local_sess]..."
      colab stop -s "$local_sess"
    fi
    ;;

  ai-info)
    if [[ ! -f "$LIVE_INFO" ]]; then
      echo "[studio] 尚未生成部署信息 ($LIVE_INFO)。" >&2
      exit 1
    fi
    python3 - "$LIVE_INFO" <<'PYEOF'
import json, sys
from pathlib import Path
d = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
u = d["studio_public_url"].rstrip("/")
print("=== AI Agent 自描述接入地址 ===")
print(f"  公开文档 (免密) : {u}/llms.txt")
print(f"  OpenAPI 3.1    : {u}/openapi.json")
print(f"  Agent Skill    : {u}/studio/api/skill.md")
print(f"  实时清单 (鉴权) : {u}/ai")
print(f"  Basic Auth     : {d['webui_auth_user']} / {d['webui_auth_pass']}")
if d.get("llm_api_key"):
    print(f"  LLM OpenAI API : {u}/apps/llm/v1  (Bearer: {d.get('llm_api_key')})")
PYEOF
    ;;

  stop)
    check_colab_cli
    stop_keepalive_daemon
    echo "[studio] 正在停机释放会话 '$SESSION_NAME'..."
    colab stop -s "$SESSION_NAME" || true
    rm -f "$LIVE_INFO"
    colab sessions </dev/null
    colab usage </dev/null
    ;;

  *)
    sed -n '2,21p' "$0"
    ;;
esac
