#!/usr/bin/env python3
"""Qwen4-35B-A3B 无审查版云端管理器 + 线上 WebUI 宿主（监听 127.0.0.1:8001，按需托管 llama-server:8000）。

能力：
  - 托管原版 Qwen4 聊天 WebUI (GET /)，自动通过 GET /live_api.json 下发本域 /apps/llm/v1 接口
  - 顶部右上角注入轻量浮窗状态胶囊：一键启动模型 / 卸载显存，显示实时运行状态
  - 标准 OpenAI 兼容 API（GET /v1/models, POST /v1/chat/completions, POST /v1/completions）：
      * 支持 SSE 流式逐块透传（零缓冲、保留 reasoning_content 思考链）
      * 若模型待命未加载，收到对话请求自动在 ~6-10s 内按需拉起 llama-server 并转发
  - 显存控制接口（供统一工坊全栈显存管家调用）：
      * GET  /api/status  -> {"ok": true, "loaded": bool, "loading": bool, "busy": bool, ...}
      * POST /api/load    -> 阻塞拉起 llama-server 至就绪
      * POST /api/unload  -> 空闲时终止 llama-server 彻底归还 100% VRAM（忙碌时返回 409）
"""
from __future__ import annotations

import http.client
import http.server
import json
import os
import signal
import shutil
import socketserver
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
import sys

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

try:
    import studio_agent_harness as agent_harness
except Exception as _harness_imp_err:
    agent_harness = None  # type: ignore[assignment]
    print(f"[studio-llm] Warning: studio_agent_harness import failed: {_harness_imp_err}", flush=True)

HOST = os.environ.get("LLM_HOST", "127.0.0.1")
PORT = int(os.environ.get("LLM_PORT", "8001"))
LLAMA_PORT = int(os.environ.get("LLAMA_PORT", "8000"))
LLAMA_BIN = Path(os.environ.get("LLAMA_BIN", "/content/studio_workspace/llama/llama-server"))
LLAMA_LIB = Path(os.environ.get("LLAMA_LIB", "/content/studio_workspace/llama"))
MODEL_PATH = Path(os.environ.get("LLM_MODEL_PATH", "/content/studio_workspace/qwen4/Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf"))
MMPROJ_PATH = Path(os.environ.get("LLM_MMPROJ_PATH", "/content/studio_workspace/qwen4/mmproj-Qwen4-35B-A3B-Uncensored-BF16.gguf"))
MODEL_ALIAS = os.environ.get("LLM_MODEL_ALIAS", "OpenUncensored/Qwen4-35B-A3B-Uncensored-Q4_K_M")
API_KEY = os.environ.get("LLM_API_KEY", os.environ.get("STUDIO_LLM_API_KEY", ""))
CTX_SIZE = int(os.environ.get("LLM_CTX_SIZE", "131072"))
WEBUI_HTML = Path(os.environ.get("LLM_WEBUI_HTML", "/content/qwen4_webui/index.html"))
CHATS_PATH = Path(os.environ.get("LLM_CHATS_PATH", "/content/studio_workspace/qwen4_chats.json"))
LOG_PATH = Path(os.environ.get("LLM_LOG_PATH", "/content/studio_workspace/llama_server.log"))
BOOT_TS = time.strftime("%Y-%m-%dT%H:%M:%S")

_mgr_lock = threading.Lock()
_chats_lock = threading.Lock()
_proc: subprocess.Popen | None = None
_loading = False
_last_err = ""
_active_reqs = 0
_active_lock = threading.Lock()


def _enter_active_req() -> None:
    global _active_reqs
    with _active_lock:
        _active_reqs += 1


def _exit_active_req() -> None:
    global _active_reqs
    with _active_lock:
        _active_reqs = max(0, _active_reqs - 1)


def _has_mmproj() -> bool:
    try:
        return MMPROJ_PATH.exists() and MMPROJ_PATH.stat().st_size > 100 * 1024 * 1024
    except Exception:
        return False


def _load_chats_store() -> dict:
    with _chats_lock:
        try:
            if CHATS_PATH.exists():
                d = json.loads(CHATS_PATH.read_text(encoding="utf-8"))
                if isinstance(d, dict) and isinstance(d.get("chats"), list):
                    return d
                if isinstance(d, list):
                    return {"chats": d, "updatedAt": 0}
        except Exception:
            pass
        return {"chats": [], "updatedAt": 0}


def _save_chats_store(chats: list) -> dict:
    with _chats_lock:
        CHATS_PATH.parent.mkdir(parents=True, exist_ok=True)
        payload = {"chats": chats[:120], "updatedAt": int(time.time() * 1000)}
        raw = json.dumps(payload, ensure_ascii=False)
        if len(raw.encode("utf-8")) > 25 * 1024 * 1024:
            # 超过 25MB 时裁剪早期消息中的超大图 dataUrl，保留文本与最新图片
            trimmed = []
            for idx, c in enumerate(payload["chats"]):
                cc = dict(c)
                if idx >= 8 and isinstance(cc.get("messages"), list):
                    msgs = []
                    for m in cc["messages"]:
                        mm = dict(m)
                        if isinstance(mm.get("images"), list):
                            mm["images"] = [{"name": i.get("name", "image"), "dataUrl": ""} for i in mm["images"] if isinstance(i, dict)]
                        msgs.append(mm)
                    cc["messages"] = msgs
                trimmed.append(cc)
            payload["chats"] = trimmed
            raw = json.dumps(payload, ensure_ascii=False)
        tmp = CHATS_PATH.with_suffix(".json.tmp")
        tmp.write_text(raw, encoding="utf-8")
        tmp.replace(CHATS_PATH)
        return {"ok": True, "count": len(payload["chats"]), "updatedAt": payload["updatedAt"]}


def _query_gpu() -> dict:
    info = {"vram_used_mib": 0, "vram_total_mib": 0, "vram_free_mib": 0}
    if shutil.which("nvidia-smi"):
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            parts = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 3:
                info["vram_used_mib"] = int(float(parts[0]))
                info["vram_total_mib"] = int(float(parts[1]))
                info["vram_free_mib"] = int(float(parts[2]))
    return info


def _llama_healthy() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{LLAMA_PORT}/health", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def _is_loaded() -> bool:
    return _llama_healthy()


def _ensure_loaded(timeout: int = 120) -> dict:
    global _proc, _loading, _last_err
    with _mgr_lock:
        if _llama_healthy():
            return {"ok": True, "already_loaded": True, "model": MODEL_ALIAS, "gpu": _query_gpu()}
        if not LLAMA_BIN.exists():
            _last_err = f"找不到 llama-server: {LLAMA_BIN}"
            return {"ok": False, "error": _last_err}
        if not MODEL_PATH.exists():
            _last_err = f"找不到模型文件: {MODEL_PATH}"
            return {"ok": False, "error": _last_err}

        _loading = True
        _last_err = ""
        t0 = time.time()
        try:
            # 清理残留进程
            subprocess.run(f"pkill -f 'llama-server.*--port {LLAMA_PORT}' || true", shell=True)
            time.sleep(0.5)
            env = os.environ.copy()
            env["LD_LIBRARY_PATH"] = f"{LLAMA_LIB}:{env.get('LD_LIBRARY_PATH', '')}"
            cmd = [
                str(LLAMA_BIN),
                "-m", str(MODEL_PATH),
                "--alias", MODEL_ALIAS,
                "--host", "127.0.0.1",
                "--port", str(LLAMA_PORT),
                "-ngl", "999",
                "-c", str(CTX_SIZE),
                "--flash-attn", "on",
                "-ctk", "q8_0",
                "-ctv", "q8_0",
                "--parallel", "2",
                "--jinja",
                "--reasoning-format", "deepseek",
            ]
            if _has_mmproj():
                cmd += ["--mmproj", str(MMPROJ_PATH)]
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            fh = open(LOG_PATH, "w", encoding="utf-8")
            _proc = subprocess.Popen(
                cmd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            while time.time() - t0 < timeout:
                if _proc.poll() is not None:
                    fh.close()
                    tail = LOG_PATH.read_text(encoding="utf-8", errors="replace")[-1500:]
                    _last_err = f"llama-server 退出 (rc={_proc.returncode}): {tail}"
                    return {"ok": False, "error": _last_err}
                if _llama_healthy():
                    fh.close()
                    return {
                        "ok": True,
                        "loaded": True,
                        "elapsed": round(time.time() - t0, 2),
                        "model": MODEL_ALIAS,
                        "gpu": _query_gpu(),
                    }
                time.sleep(0.8)
            fh.close()
            _last_err = f"等待 llama-server 启动超时 ({timeout}s)"
            return {"ok": False, "error": _last_err}
        finally:
            _loading = False


def _unload_model(force: bool = False) -> dict:
    global _proc
    with _active_lock:
        act = _active_reqs
    if act > 0 and not force:
        return {"ok": False, "busy": True, "active_requests": act, "error": f"当前有 {act} 个 Qwen4 生成请求进行中，暂不卸载"}
    with _mgr_lock:
        before = _query_gpu()
        had = _llama_healthy() or (_proc is not None and _proc.poll() is None)
        if _proc is not None and _proc.poll() is None:
            try:
                os.killpg(os.getpgid(_proc.pid), signal.SIGTERM)
            except Exception:
                try:
                    _proc.terminate()
                except Exception:
                    pass
            try:
                _proc.wait(timeout=8)
            except Exception:
                try:
                    os.killpg(os.getpgid(_proc.pid), signal.SIGKILL)
                except Exception:
                    pass
        subprocess.run(f"pkill -9 -f 'llama-server.*--port {LLAMA_PORT}' || true", shell=True)
        _proc = None
        time.sleep(0.8)
        after = _query_gpu()
        return {
            "ok": True,
            "was_loaded": had,
            "loaded": False,
            "freed_vram_mib": max(0, before["vram_used_mib"] - after["vram_used_mib"]),
            "vram_used_mib": after["vram_used_mib"],
        }


INJECT_WIDGET = r"""
<style>
  .q4-cloud-pill {
    display: inline-flex; align-items: center; gap: 7px;
    padding: 4px 10px; border-radius: 999px; margin-left: 6px;
    background: var(--surface, #1D1C1A); color: var(--text-secondary, #A4A099);
    border: 1px solid var(--border, #2E2C29);
    font-size: 11.5px; font-family: var(--font-sans, sans-serif);
    white-space: nowrap;
  }
  .q4-dot { width: 7px; height: 7px; border-radius: 50%; background: #5A5751; flex-shrink: 0; }
  .q4-dot.on { background: #62C88E; box-shadow: 0 0 8px rgba(98,200,142,0.7); }
  .q4-dot.loading { background: #E2A441; animation: q4p 1s infinite; }
  @keyframes q4p { 0%,100%{opacity:1} 50%{opacity:.35} }
  .q4-btn {
    border: 1px solid rgba(226,164,65,0.42); background: rgba(226,164,65,0.14);
    color: #EDBC67; font-size: 11px; padding: 2px 8px; border-radius: 999px;
    cursor: pointer; transition: background .15s;
  }
  .q4-btn:hover:not(:disabled) { background: rgba(226,164,65,0.24); }
  .q4-btn:disabled { opacity: .45; cursor: not-allowed; }
  .q4-pipe-btn {
    height: 26px; padding: 0 8px; border-radius: 999px;
    border: 1px solid rgba(226,164,65,0.28); background: rgba(226,164,65,0.08);
    color: #EDBC67; cursor: pointer; font-size: 11.5px;
    display: inline-flex; align-items: center; gap: 3px;
    transition: background .14s, border-color .14s;
  }
  .q4-pipe-btn:hover { background: rgba(226,164,65,0.2); border-color: rgba(226,164,65,0.55); }
  @media (max-width: 720px) { .q4-cloud-pill span#q4StateTxt { display: none; } }
</style>
<script>
(function(){
  function mountPill(){
    var left = document.querySelector(".main > header.topbar .topbar-left");
    if (!left || document.getElementById("q4CloudPill")) return;
    var pill = document.createElement("div");
    pill.className = "q4-cloud-pill";
    pill.id = "q4CloudPill";
    pill.innerHTML = '<span class="q4-dot" id="q4Dot"></span><span id="q4StateTxt">检测中…</span><button class="q4-btn" id="q4BtnLoad">⚡ 启动</button><button class="q4-btn" id="q4BtnUnload">🧹 卸载</button>';
    left.appendChild(pill);

    var dot = document.getElementById("q4Dot");
    var txt = document.getElementById("q4StateTxt");
    var bLoad = document.getElementById("q4BtnLoad");
    var bUnload = document.getElementById("q4BtnUnload");
    async function refresh(){
      try {
        var r = await fetch("/api/status", { cache: "no-store" });
        if (!r.ok) return;
        var d = await r.json();
        var mm = d.vision ? " · 识图" : "";
        dot.className = "q4-dot" + (d.loading ? " loading" : d.loaded ? " on" : "");
        if (d.loading) { txt.textContent = "加载中…"; bLoad.disabled = true; bUnload.disabled = true; }
        else if (d.loaded) { txt.textContent = "已驻留显存 (131K" + mm + ")"; bLoad.style.display = "none"; bUnload.style.display = ""; bUnload.disabled = false; }
        else { txt.textContent = "0G 待命" + mm + " · 自动唤醒"; bLoad.style.display = ""; bLoad.disabled = false; bUnload.style.display = "none"; }
      } catch {}
    }
    bLoad.onclick = async () => {
      bLoad.disabled = true; txt.textContent = "启动中 (~4s)…"; dot.className = "q4-dot loading";
      try { await fetch("/api/load", { method: "POST" }); } finally { refresh(); }
    };
    bUnload.onclick = async () => {
      bUnload.disabled = true;
      try { await fetch("/api/unload", { method: "POST" }); } finally { refresh(); }
    };
    refresh();
    setInterval(refresh, 4000);

    // 监听回复动作条，自动注入「送去生图 / 送去 Tela / 送去配音」跨模块联动按钮
    function wirePipeButtons(){
      document.querySelectorAll(".msg.assistant .msg-actions").forEach(function(bar){
        if (bar.dataset.studioWired) return;
        bar.dataset.studioWired = "1";
        var bodyEl = bar.closest(".asst-wrap") && bar.closest(".asst-wrap").querySelector(".md-body");
        if (!bodyEl) return;
        var specs = [
          { target: "image", label: "🖼️ 送去生图" },
          { target: "tela",  label: "⚡ 送去 Tela" },
          { target: "tts",   label: "🎙️ 送去配音" }
        ];
        specs.forEach(function(sp){
          var b = document.createElement("button");
          b.className = "q4-pipe-btn";
          b.textContent = sp.label;
          b.title = "直接将本段回复发送到对应创作工坊输入框";
          b.onclick = function(){
            var txt = (bodyEl.innerText || "").trim();
            if (!txt) return;
            if (window.parent && window.parent !== window) {
              window.parent.postMessage({ type: "studio-send-to", target: sp.target, text: txt }, "*");
            } else {
              navigator.clipboard && navigator.clipboard.writeText(txt);
            }
          };
          bar.appendChild(b);
        });
      });
    }
    var msgBox = document.getElementById("messages");
    if (msgBox) {
      new MutationObserver(wirePipeButtons).observe(msgBox, { childList: true, subtree: true });
      wirePipeButtons();
    }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mountPill);
  else mountPill();
})();
</script>
"""


def _render_webui_html() -> bytes:
    if WEBUI_HTML.exists():
        html = WEBUI_HTML.read_text(encoding="utf-8", errors="replace")
    else:
        html = "<html><body><h1>Qwen4 WebUI missing</h1></body></html>"
    html = html.replace(
        'baseUrl: "/apps/llm/v1"',
        'baseUrl: "/apps/llm/v1"',
    )
    html = html.replace(
        'model: "OpenUncensored/Qwen4-35B-A3B-Uncensored-FP8"',
        f'model: "{MODEL_ALIAS}"',
    )
    html = html.replace('>Uncensored FP8<', '>Uncensored Q4_K_M<')
    html = html.replace('id="ctxBadge">1M<', 'id="ctxBadge">131K<')
    html = html.replace(
        'Qwen4-35B-A3B Uncensored · FP8 满血直连 · 1M 上下文',
        'Qwen4-35B-A3B Uncensored · 多模态识图 · 131K 上下文 · 云端对话持久化',
    )
    html = html.replace(
        'Qwen4-35B-A3B Uncensored FP8 · RTX PRO 6000 (96 GB) 直连',
        'Qwen4-35B-A3B Uncensored · RTX PRO 6000 (96 GB) · 支持图片识图与跨模块联动',
    )
    # 注入云端对话持久化（防换公网域名丢历史对话）
    save_old = '''  function saveChats() {
    try { localStorage.setItem(STORE_CHATS, JSON.stringify(chats)); }
    catch (e) { console.warn("localStorage quota:", e); }
  }'''
    save_new = '''  let _cloudSaveTimer = null;
  function syncChatsToCloud() {
    clearTimeout(_cloudSaveTimer);
    _cloudSaveTimer = setTimeout(() => {
      fetch("/api/chats", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ chats })
      }).catch(() => {});
    }, 550);
  }
  function saveChats() {
    try { localStorage.setItem(STORE_CHATS, JSON.stringify(chats)); }
    catch (e) { console.warn("localStorage quota:", e); }
    syncChatsToCloud();
  }
  async function hydrateCloudChats() {
    try {
      const r = await fetch("/api/chats?t=" + Date.now(), { cache: "no-store" });
      if (!r.ok) return;
      const d = await r.json();
      if (!d || !Array.isArray(d.chats) || !d.chats.length) {
        if (chats.some(c => c.messages && c.messages.length)) syncChatsToCloud();
        return;
      }
      const byId = new Map();
      for (const c of d.chats) if (c && c.id) byId.set(c.id, c);
      for (const c of chats) {
        if (!c || !c.id) continue;
        const ex = byId.get(c.id);
        if (!ex || (c.messages?.length || 0) > (ex.messages?.length || 0)) byId.set(c.id, c);
      }
      const merged = Array.from(byId.values())
        .filter(c => (c.messages && c.messages.length > 0) || c.id === activeChatId)
        .sort((a, b) => (b.createdAt || 0) - (a.createdAt || 0));
      if (merged.length) {
        chats = merged;
        if (!chats.find(c => c.id === activeChatId)) activeChatId = chats[0].id;
        try { localStorage.setItem(STORE_CHATS, JSON.stringify(chats)); } catch {}
        renderSidebar();
        renderMessages();
      }
    } catch {}
  }'''
    if save_old in html:
        html = html.replace(save_old, save_new, 1)
    boot_old = '  syncLiveApiConfig().finally(() => checkConnection(false));'
    boot_new = '  hydrateCloudChats();\n  syncLiveApiConfig().finally(() => checkConnection(false));'
    if boot_old in html:
        html = html.replace(boot_old, boot_new, 1)
    idx = html.rfind("</body>")
    if idx != -1:
        html = html[:idx] + INJECT_WIDGET + html[idx:]
    else:
        html += INJECT_WIDGET
    return html.encode("utf-8")


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj: dict, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _proxy_llama(self, path: str, body: bytes | None):
        global _active_reqs
        if not _llama_healthy():
            res = _ensure_loaded(timeout=120)
            if not res.get("ok"):
                self._json({"error": {"message": res.get("error") or "Qwen4 模型加载失败", "type": "server_error"}}, 503)
                return

        if path.startswith("/v1/chat/completions") and body:
            try:
                j = json.loads(body.decode("utf-8"))
                if isinstance(j, dict) and j.get("reasoning_effort") == "off":
                    ctk = j.setdefault("chat_template_kwargs", {})
                    if "enable_thinking" not in ctk:
                        ctk["enable_thinking"] = False
                    body = json.dumps(j, ensure_ascii=False).encode("utf-8")
            except Exception:
                pass

        with _active_lock:
            _active_reqs += 1
        conn = http.client.HTTPConnection("127.0.0.1", LLAMA_PORT, timeout=600)
        try:
            fwd = {"Host": f"127.0.0.1:{LLAMA_PORT}", "Connection": "close"}
            if self.headers.get("Content-Type"):
                fwd["Content-Type"] = self.headers["Content-Type"]
            if self.headers.get("Accept"):
                fwd["Accept"] = self.headers["Accept"]
            conn.request(self.command, path, body=body, headers=fwd)
            resp = conn.getresponse()
            ctype = resp.getheader("Content-Type") or "application/json"
            is_sse = "text/event-stream" in ctype.lower()

            self.send_response(resp.status, resp.reason)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            if is_sse:
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                while True:
                    chunk = resp.read1(1024) if hasattr(resp, "read1") else resp.read(256)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
            else:
                raw = resp.read()
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            self._json({"error": {"message": f"LLM proxy error: {e}", "type": "server_error"}}, 502)
        finally:
            conn.close()
            with _active_lock:
                _active_reqs = max(0, _active_reqs - 1)

    def _handle_agent_completions(self, body: bytes | None):
        if agent_harness is None:
            self._json({"error": {"message": "studio_agent_harness 模块未就绪", "type": "server_error"}}, 503)
            return
        try:
            req_payload = json.loads((body or b"{}").decode("utf-8"))
            if not isinstance(req_payload, dict):
                raise ValueError("JSON body must be an object")
        except Exception as e:
            self._json({"error": {"message": f"Invalid JSON: {e}", "type": "invalid_request_error"}}, 400)
            return

        is_stream = bool(req_payload.get("stream", True))
        if not is_stream:
            try:
                res = agent_harness.run_agent_session(
                    req_payload=req_payload,
                    model_alias=MODEL_ALIAS,
                    ensure_loaded_fn=_ensure_loaded,
                    unload_model_fn=lambda: _unload_model(force=False),
                    enter_active_fn=_enter_active_req,
                    exit_active_fn=_exit_active_req,
                    emit_event=lambda _evt: True,
                )
                self._json(res, 200)
            except Exception as e:
                self._json({"ok": False, "error": {"message": str(e), "type": "agent_error"}}, 500)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()

        write_lock = threading.Lock()
        client_alive = True

        def _emit_sse(evt: dict) -> bool:
            nonlocal client_alive
            if not client_alive:
                return False
            chunk = ("data: " + json.dumps(evt, ensure_ascii=False) + "\n\n").encode("utf-8")
            with write_lock:
                try:
                    self.wfile.write(chunk)
                    self.wfile.flush()
                    return True
                except (BrokenPipeError, ConnectionResetError, OSError):
                    client_alive = False
                    return False

        try:
            agent_harness.run_agent_session(
                req_payload=req_payload,
                model_alias=MODEL_ALIAS,
                ensure_loaded_fn=_ensure_loaded,
                unload_model_fn=lambda: _unload_model(force=False),
                enter_active_fn=_enter_active_req,
                exit_active_fn=_exit_active_req,
                emit_event=_emit_sse,
            )
        except Exception as e:
            _emit_sse({"agent_event": "error", "message": f"{type(e).__name__}: {e}"})
        finally:
            if client_alive:
                try:
                    with write_lock:
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                except Exception:
                    pass

    def _handle(self):
        raw_path = self.path
        path_only = raw_path.split("?", 1)[0]
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else None

        if path_only in ("/", "/index.html") and self.command in ("GET", "HEAD"):
            self._send(200, _render_webui_html(), "text/html; charset=utf-8")
            return

        if path_only == "/live_api.json" and self.command in ("GET", "HEAD"):
            self._json({
                "baseUrl": "/apps/llm/v1",
                "apiKey": API_KEY,
                "model": MODEL_ALIAS,
                "updatedAt": BOOT_TS,
            })
            return

        if path_only == "/api/chats":
            if self.command in ("GET", "HEAD"):
                store = _load_chats_store()
                self._json({"ok": True, "chats": store.get("chats", []), "updatedAt": store.get("updatedAt", 0)})
                return
            if self.command == "POST":
                try:
                    req = json.loads((body or b"{}").decode("utf-8"))
                    chats = req.get("chats") if isinstance(req, dict) else None
                    if not isinstance(chats, list):
                        self._json({"ok": False, "error": "chats must be a list"}, 400)
                        return
                    self._json(_save_chats_store(chats))
                except Exception as e:
                    self._json({"ok": False, "error": str(e)}, 400)
                return

        if path_only == "/api/status" and self.command in ("GET", "HEAD"):
            with _active_lock:
                act = _active_reqs
            self._json({
                "ok": True,
                "loaded": _is_loaded(),
                "loading": _loading,
                "busy": act > 0 or _loading,
                "active_requests": act,
                "model": MODEL_ALIAS,
                "model_file": MODEL_PATH.name,
                "model_present": MODEL_PATH.exists(),
                "vision": _has_mmproj(),
                "mmproj_file": MMPROJ_PATH.name if _has_mmproj() else "",
                "ctx_size": CTX_SIZE,
                "last_error": _last_err,
                "gpu": _query_gpu(),
            })
            return

        if path_only == "/api/load" and self.command == "POST":
            res = _ensure_loaded(timeout=120)
            self._json(res, 200 if res.get("ok") else 500)
            return

        if path_only == "/api/unload" and self.command == "POST":
            force = False
            if body:
                try:
                    force = bool(json.loads(body.decode("utf-8")).get("force", False))
                except Exception:
                    pass
            res = _unload_model(force=force)
            code = 409 if res.get("busy") else (200 if res.get("ok") else 500)
            self._json(res, code)
            return

        if path_only in ("/v1/agent/tools", "/api/agent/tools") and self.command in ("GET", "HEAD"):
            if agent_harness is None:
                self._json({"ok": False, "error": "studio_agent_harness 未加载"}, 503)
            else:
                self._json({
                    "ok": True,
                    "tools": agent_harness.TOOLS_SCHEMA,
                    "titles": agent_harness.TOOL_TITLES,
                    "default_max_steps": agent_harness.DEFAULT_MAX_STEPS,
                })
            return

        if path_only in ("/v1/agent/completions", "/api/agent/completions") and self.command == "POST":
            self._handle_agent_completions(body)
            return

        if path_only == "/v1/models" and self.command in ("GET", "HEAD"):
            if _llama_healthy():
                self._proxy_llama(raw_path, None)
            else:
                self._json({
                    "object": "list",
                    "data": [{
                        "id": MODEL_ALIAS,
                        "object": "model",
                        "owned_by": "OpenUncensored",
                        "status": "standby_auto_load",
                        "vision": _has_mmproj(),
                        "max_model_len": CTX_SIZE,
                    }],
                })
            return

        if path_only.startswith("/v1/"):
            self._proxy_llama(raw_path, body)
            return

        self._json({"error": f"Not found: {path_only}"}, 404)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = _handle


if __name__ == "__main__":
    print(f"[studio-llm] Listening on http://{HOST}:{PORT} (model={MODEL_ALIAS}, ctx={CTX_SIZE})", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
