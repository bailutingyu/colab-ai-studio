#!/usr/bin/env python3
"""AI 创作中枢 · RTX PRO 6000 九合一云端工作站统一网关与门户 (127.0.0.1:18899)。

九大 AI 创作模块统一入口 + 细粒度「显存 (VRAM) / 内存 (RAM)」切应用调度策略 + 跨模块联动：
  1. 🖼️ 图像创作 · Qwen Image 2.1 (满血 BF16)          -> /apps/image/  (127.0.0.1:8907)
  2. 🎬 视频创作 · MiniMax H3 · ComfyUI (Pika 6 步)    -> /apps/video/  (127.0.0.1:8899)
  3. ⚡ 极速视频 · MiniMax H3 · Tela 高规格 INT8       -> /apps/tela/   (127.0.0.1:8920)
  4. 🤖 旗舰对话 · Qwen4-35B-A3B 无审查版 (131K+识图)  -> /apps/llm/    (127.0.0.1:8001)
  5. 🎙️ 语音创作 · 直接配音 + 5 引擎克隆工作台          -> /apps/tts/    (127.0.0.1:8323, 网关 8321)
  6. 📝 语音转录 · WhisperX large-v3           -> /apps/asr/    (127.0.0.1:9911)
  7. 🎵 音频工坊 · ACE-Step 1.5 + MMAudio + Demucs v4  -> /apps/audio/  (127.0.0.1:8930)
  8. 🎞️ 视频后期 · SeedVR2 + RIFE + LatentSync + 抠像  -> /apps/post/   (127.0.0.1:8940)
  9. 🔥 LoRA炼丹 · 原生 Qwen-Image 2.1 BF16 单卡微调   -> /apps/lora/   (127.0.0.1:8950)
"""
from __future__ import annotations

import base64
import ctypes
import gc
import hmac
import http.client
import http.server
import json
import os
import re
import secrets
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)
import studio_extras as extras  # noqa: E402

COMFY_PORT = int(os.environ.get("STUDIO_COMFY_PORT", "8188"))
IMAGE_PORT = int(os.environ.get("STUDIO_IMAGE_PORT", "8907"))
VIDEO_PORT = int(os.environ.get("STUDIO_VIDEO_PORT", "8899"))
TELA_PORT = int(os.environ.get("STUDIO_TELA_PORT", "8920"))
LLM_PORT = int(os.environ.get("STUDIO_LLM_PORT", "8001"))
TTS_PORT = int(os.environ.get("STUDIO_TTS_PORT", "8323"))
TTS_GW_PORT = int(os.environ.get("STUDIO_TTS_GW_PORT", "8321"))
ASR_PORT = int(os.environ.get("STUDIO_ASR_PORT", "9911"))
AUDIO_PRO_PORT = int(os.environ.get("STUDIO_AUDIO_PRO_PORT", "8930"))
POST_PRO_PORT = int(os.environ.get("STUDIO_POST_PRO_PORT", "8940"))
LORA_FORGE_PORT = int(os.environ.get("STUDIO_LORA_FORGE_PORT", "8950"))
RENDER_STUDIO_PORT = int(os.environ.get("STUDIO_RENDER_PORT", "8960"))
DRIVE_STUDIO_PORT = int(os.environ.get("STUDIO_DRIVE_PORT", "8970"))
LISTEN_PORT = int(os.environ.get("STUDIO_LISTEN_PORT", "18899"))

AUTH_USER = os.environ.get("STUDIO_AUTH_USER", "admin")
AUTH_PASS = os.environ.get("STUDIO_AUTH_PASS", "").strip() or f"studio-{secrets.token_urlsafe(12)}"
EXPECTED_BASIC = "Basic " + base64.b64encode(f"{AUTH_USER}:{AUTH_PASS}".encode()).decode()
LLM_API_KEY = os.environ.get("STUDIO_LLM_API_KEY", "").strip()
EXPECTED_BEARER = f"Bearer {LLM_API_KEY}" if LLM_API_KEY else ""
GPU_LABEL_FALLBACK = os.environ.get("STUDIO_GPU_LABEL", "NVIDIA RTX PRO 6000")
SETTINGS_FILE = Path(os.environ.get("STUDIO_SETTINGS_FILE", "/content/studio_workspace/studio_settings.json"))
COMPUTE_USAGE_FILE = Path(os.environ.get("STUDIO_COMPUTE_USAGE_FILE", "/content/studio_workspace/compute_usage.json"))

# 品牌素材：门户徽记、标签页图标、iOS 主屏图标。公开可读（浏览器取图标时不带登录信息），可长缓存。
BRAND_ASSETS_B64 = {
    "favicon.svg": ("image/svg+xml", (
        "PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAzMiAzMiI+PGRlZnM+PGxpbmVhckdy"
        "YWRpZW50IGlkPSJhIiB4MT0iMCIgeTE9IjAiIHgyPSIwIiB5Mj0iMSI+PHN0b3Agb2Zmc2V0PSIwIiBzdG9wLWNvbG9yPSIjRjJD"
        "Nzc5Ii8+PHN0b3Agb2Zmc2V0PSIxIiBzdG9wLWNvbG9yPSIjQ0Q4QzMyIi8+PC9saW5lYXJHcmFkaWVudD48L2RlZnM+PGNpcmNs"
        "ZSBjeD0iMTYiIGN5PSIxNiIgcj0iMTQuNiIgZmlsbD0idXJsKCNhKSIvPjxwYXRoIGQ9Ik0xMCAxN0E2IDYgMCAwIDEgMjIgMTda"
        "IiBmaWxsPSIjMjIxQjEyIi8+PHBhdGggZD0iTTYuNCAxOC42SDI1LjYiIHN0cm9rZT0iIzIyMUIxMiIgc3Ryb2tlLXdpZHRoPSIy"
        "LjQiIHN0cm9rZS1saW5lY2FwPSJyb3VuZCIvPjwvc3ZnPg=="
    )),
    "favicon-32.png": ("image/png", (
        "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"
    )),
    "favicon.ico": ("image/x-icon", (
        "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"
    )),
    "mark-128.png": ("image/png", (
        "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"
        "gg=="
    )),
    "apple-touch-icon.png": ("image/png", (
        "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"
        "H3c/7tCP/z9cDMFRSGXy+gAAAABJRU5ErkJggg=="
    )),
}
# <<< BRAND_ASSETS
BRAND_ASSETS = {k: (ct, base64.b64decode("".join(v))) for k, (ct, v) in BRAND_ASSETS_B64.items()}
BRAND_ALIASES = {"/favicon.ico": "favicon.ico", "/apple-touch-icon.png": "apple-touch-icon.png", "/apple-touch-icon-precomposed.png": "apple-touch-icon.png"}
BRAND_ICON_LINKS = ('<link rel="icon" href="/studio/brand/favicon.svg" type="image/svg+xml">'
                    '<link rel="icon" href="/studio/brand/favicon-32.png" sizes="32x32" type="image/png">')

DEFAULT_SETTINGS = {
    "switch_mode": "threshold",   # "off" | "threshold" | "always"
    "vram_threshold_pct": 65,     # 仅 threshold 模式生效 (40~90)
    "clear_vram": True,           # 切应用时是否清 GPU 显存
    "clear_ram": False,           # 切应用时是否清系统内存缓存（关闭可保留 ComfyUI RAM 热缓存）
    "auto_stop_minutes": 0,       # 空闲自动停机阈值（0=常驻不停, 60 / 120 / 240）
    "compute_total_cu": 0.0,      # 用户自定义总算力额度（0=未设定，按开机基准参考）
}

_last_activity_ts = time.time()
_POLL_NOISE_PREFIXES = (
    "/studio/api/status", "/studio/api/assets", "/studio/api/drive-status",
    "/studio/api/compute-usage",
    "/llms.txt", "/openapi.json", "/studio/api/skill.md", "/.well-known/",
)
_POLL_NOISE_SUBSTRS = (
    "/api/status", "/api/job", "/api/state", "/api/ping", "/health", "/api/director/run",
)


def _mark_activity(path_only: str, method: str) -> None:
    global _last_activity_ts
    if method == "OPTIONS":
        return
    if any(path_only.startswith(p) for p in _POLL_NOISE_PREFIXES):
        return
    if method in ("GET", "HEAD") and any(s in path_only for s in _POLL_NOISE_SUBSTRS):
        return
    _last_activity_ts = time.time()

UPSTREAMS = {
    "image": ("127.0.0.1", IMAGE_PORT),
    "video": ("127.0.0.1", VIDEO_PORT),
    "tela": ("127.0.0.1", TELA_PORT),
    "llm": ("127.0.0.1", LLM_PORT),
    "tts": ("127.0.0.1", TTS_PORT),
    "asr": ("127.0.0.1", ASR_PORT),
    "audio": ("127.0.0.1", AUDIO_PRO_PORT),
    "post": ("127.0.0.1", POST_PRO_PORT),
    "lora": ("127.0.0.1", LORA_FORGE_PORT),
    "render": ("127.0.0.1", RENDER_STUDIO_PORT),
    "drive": ("127.0.0.1", DRIVE_STUDIO_PORT),
}

APP_TO_BACKEND = {
    "image": "comfy",
    "video": "comfy",
    "tela": "tela",
    "llm": "llm",
    "tts": "tts",
    "asr": "asr",
    "audio": "audio",
    "post": "post",
    "lora": "lora",
    "render": "render",
}


def load_settings() -> dict:
    cfg = dict(DEFAULT_SETTINGS)
    try:
        if SETTINGS_FILE.exists():
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                if saved.get("switch_mode") in ("off", "threshold", "always"):
                    cfg["switch_mode"] = saved["switch_mode"]
                if "vram_threshold_pct" in saved:
                    cfg["vram_threshold_pct"] = max(30, min(95, int(saved["vram_threshold_pct"])))
                if "clear_vram" in saved:
                    cfg["clear_vram"] = bool(saved["clear_vram"])
                if "clear_ram" in saved:
                    cfg["clear_ram"] = bool(saved["clear_ram"])
                if "auto_stop_minutes" in saved:
                    v = int(saved["auto_stop_minutes"])
                    if v in (0, 60, 120, 240):
                        cfg["auto_stop_minutes"] = v
                if "compute_total_cu" in saved:
                    tv = float(saved["compute_total_cu"])
                    if tv >= 0:
                        cfg["compute_total_cu"] = round(tv, 2)
    except Exception:
        pass
    return cfg


def save_settings(patch: dict) -> dict:
    cfg = load_settings()
    if patch.get("switch_mode") in ("off", "threshold", "always"):
        cfg["switch_mode"] = patch["switch_mode"]
    if "vram_threshold_pct" in patch:
        try:
            cfg["vram_threshold_pct"] = max(30, min(95, int(patch["vram_threshold_pct"])))
        except (TypeError, ValueError):
            pass
    if "clear_vram" in patch:
        cfg["clear_vram"] = bool(patch["clear_vram"])
    if "clear_ram" in patch:
        cfg["clear_ram"] = bool(patch["clear_ram"])
    if "auto_stop_minutes" in patch:
        try:
            v = int(patch["auto_stop_minutes"])
            if v in (0, 60, 120, 240):
                cfg["auto_stop_minutes"] = v
        except (TypeError, ValueError):
            pass
    if "compute_total_cu" in patch:
        try:
            tv = float(patch["compute_total_cu"])
            if tv >= 0:
                cfg["compute_total_cu"] = round(tv, 2)
        except (TypeError, ValueError):
            pass
    try:
        SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass
    return cfg


# ── Colab 算力余额状态 + 本地同步桥长轮询协调 ──
_GATEWAY_START_TS = time.time()
_cu_lock = threading.RLock()


def query_uptime_seconds() -> int:
    """返回当前 Colab 实例自开机以来的真实在线秒数（兼容网关热重启与容器环境）。"""
    now = time.time()
    p1_age: float | None = None
    try:
        p1_ctime = os.stat("/proc/1").st_ctime
        if 0 < p1_ctime <= now:
            p1_age = now - p1_ctime
    except OSError:
        pass
    proc_up: float | None = None
    try:
        proc_up = float(Path("/proc/uptime").read_text(encoding="utf-8").split()[0])
    except Exception:
        pass
    if proc_up is not None and p1_age is not None:
        return max(0, int(proc_up if abs(proc_up - p1_age) <= 600 else p1_age))
    if p1_age is not None:
        return max(0, int(p1_age))
    if proc_up is not None:
        return max(0, int(proc_up))
    return max(0, int(now - _GATEWAY_START_TS))
_cu_cond = threading.Condition(_cu_lock)
_cu_boot_id = f"{int(time.time())}-{os.getpid()}"
_cu_refresh_seq = 0
_cu_data_seq = 0
_cu_bridge_last_seen = 0.0
_cu_state: dict = {}


def _load_compute_usage_disk() -> None:
    global _cu_state
    try:
        if COMPUTE_USAGE_FILE.exists():
            d = json.loads(COMPUTE_USAGE_FILE.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                _cu_state = d
    except Exception:
        pass


def _save_compute_usage_disk() -> None:
    try:
        COMPUTE_USAGE_FILE.parent.mkdir(parents=True, exist_ok=True)
        COMPUTE_USAGE_FILE.write_text(json.dumps(_cu_state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


_load_compute_usage_disk()


def get_compute_usage_snapshot() -> dict:
    cfg = load_settings()
    custom_total = float(cfg.get("compute_total_cu") or 0.0)
    now = time.time()
    with _cu_lock:
        st = dict(_cu_state)
        bridge_seen = _cu_bridge_last_seen
        data_seq = _cu_data_seq
        refresh_seq = _cu_refresh_seq

    bridge_online = (now - bridge_seen) <= 75.0 if bridge_seen > 0 else False
    has_data = isinstance(st.get("balance"), (int, float))
    balance = round(float(st["balance"]), 2) if has_data else None
    rate = round(float(st.get("rate_hourly") or 0.0), 2) if has_data else None
    assignments = int(st.get("assignments") or 0) if has_data else 0
    fetched_at = float(st.get("fetched_at") or 0.0) if has_data else 0.0
    age_sec = max(0, int(now - fetched_at)) if fetched_at > 0 else None

    session_start = st.get("session_start_balance")
    session_start = round(float(session_start), 2) if isinstance(session_start, (int, float)) else None
    peak_balance = st.get("peak_balance")
    peak_balance = round(float(peak_balance), 2) if isinstance(peak_balance, (int, float)) else None

    if custom_total > 0:
        total_cu = round(custom_total, 2)
        total_source = "custom"
    elif peak_balance and (balance is None or peak_balance >= balance):
        total_cu = peak_balance
        total_source = "peak"
    elif session_start is not None:
        total_cu = session_start
        total_source = "session_start"
    else:
        total_cu = None
        total_source = "unset"

    used_cu = None
    remaining_pct = None
    if has_data and total_cu and total_cu > 0:
        used_cu = round(max(0.0, total_cu - balance), 2)
        remaining_pct = round(max(0.0, min(100.0, balance / total_cu * 100.0)), 1)

    session_used = None
    if has_data and session_start is not None:
        session_used = round(max(0.0, session_start - balance), 2)

    est_hours = None
    if has_data and rate and rate > 0:
        est_hours = round(balance / rate, 1)

    up_sec = query_uptime_seconds()
    return {
        "has_data": has_data,
        "balance": balance,
        "rate_hourly": rate,
        "total_cu": total_cu,
        "custom_total_cu": round(custom_total, 2),
        "total_source": total_source,
        "used_cu": used_cu,
        "remaining_pct": remaining_pct,
        "estimated_hours": est_hours,
        "assignments": assignments,
        "session_start_balance": session_start,
        "session_used_cu": session_used,
        "peak_balance": peak_balance,
        "fetched_at": fetched_at,
        "age_seconds": age_sec,
        "uptime_seconds": up_sec,
        "boot_at": round(now - up_sec, 1),
        "bridge_online": bridge_online,
        "bridge_last_seen": bridge_seen,
        "source": st.get("source") or "",
        "last_error": st.get("last_error") or "",
        "data_seq": data_seq,
        "refresh_seq": refresh_seq,
    }


def update_compute_usage(payload: dict) -> dict:
    global _cu_data_seq, _cu_bridge_last_seen
    now = time.time()
    # 若本地桥传来记忆中的 total_cu，且云端当前未设定，自动恢复
    if "hint_total_cu" in payload:
        try:
            ht = float(payload["hint_total_cu"])
            cfg = load_settings()
            if ht > 0 and float(cfg.get("compute_total_cu") or 0.0) <= 0:
                save_settings({"compute_total_cu": ht})
        except (TypeError, ValueError):
            pass
    if "total_cu" in payload:
        try:
            tv = float(payload["total_cu"])
            if tv >= 0:
                save_settings({"compute_total_cu": tv})
        except (TypeError, ValueError):
            pass

    with _cu_cond:
        _cu_bridge_last_seen = now
        if payload.get("error"):
            _cu_state["last_error"] = str(payload["error"])[:300]
            _cu_state["received_at"] = now
            _cu_data_seq += 1
            _save_compute_usage_disk()
            _cu_cond.notify_all()
        elif "balance" in payload:
            bal = float(payload["balance"])
            rate = float(payload.get("rate_hourly") or 0.0)
            assign = int(payload.get("assignments") or 0)
            fetched_at = float(payload.get("fetched_at") or now)
            if not isinstance(_cu_state.get("session_start_balance"), (int, float)):
                _cu_state["session_start_balance"] = round(bal, 2)
                _cu_state["session_start_at"] = fetched_at
            prev_peak = float(_cu_state.get("peak_balance") or 0.0)
            hint_peak = float(payload.get("peak_balance") or 0.0)
            _cu_state["peak_balance"] = round(max(prev_peak, hint_peak, bal), 2)
            _cu_state["balance"] = round(bal, 4)
            _cu_state["rate_hourly"] = round(rate, 4)
            _cu_state["assignments"] = assign
            if isinstance(payload.get("eligible_gpus"), list):
                _cu_state["eligible_gpus"] = payload["eligible_gpus"]
            _cu_state["fetched_at"] = fetched_at
            _cu_state["received_at"] = now
            _cu_state["source"] = str(payload.get("source") or "google-colab-live")
            _cu_state["last_error"] = ""
            _cu_data_seq += 1
            _save_compute_usage_disk()
            _cu_cond.notify_all()
        else:
            _cu_cond.notify_all()

    snap = get_compute_usage_snapshot()
    return {"ok": True, "boot_id": _cu_boot_id, "usage": snap, "refresh_seq": snap["refresh_seq"], "data_seq": snap["data_seq"]}


def request_compute_usage_refresh(wait_sec: float = 10.0) -> dict:
    global _cu_refresh_seq
    now = time.time()
    with _cu_cond:
        bridge_online = (now - _cu_bridge_last_seen) <= 75.0 if _cu_bridge_last_seen > 0 else False
        start_data_seq = _cu_data_seq
        _cu_refresh_seq += 1
        req_seq = _cu_refresh_seq
        _cu_cond.notify_all()
        if bridge_online:
            deadline = time.time() + max(1.0, min(wait_sec, 15.0))
            while _cu_data_seq <= start_data_seq:
                rem = deadline - time.time()
                if rem <= 0:
                    break
                _cu_cond.wait(timeout=rem)
            refreshed = _cu_data_seq > start_data_seq
        else:
            refreshed = False

    snap = get_compute_usage_snapshot()
    if not bridge_online:
        return {
            "ok": True,
            "refreshed": False,
            "bridge_online": False,
            "reason": "本地算力同步桥未在线，显示最近一次缓存数据（请在本地运行 studio_usage_bridge.py 或 ./studio.sh usage-bridge）",
            "usage": snap,
        }
    err = snap.get("last_error") or ""
    return {
        "ok": True,
        "refreshed": refreshed and not err,
        "bridge_online": snap["bridge_online"],
        "reason": err if err else ("" if refreshed else "刷新超时，本地同步桥仍在连接 Google Colab，请稍后再试"),
        "req_seq": req_seq,
        "usage": snap,
    }


def poll_compute_usage_refresh(after_seq: int, timeout_sec: float = 45.0, client_boot_id: str = "") -> dict:
    global _cu_bridge_last_seen
    timeout_sec = max(1.0, min(float(timeout_sec), 55.0))
    deadline = time.time() + timeout_sec
    with _cu_cond:
        _cu_bridge_last_seen = time.time()
        # 网关热更新/重启后 _cu_refresh_seq 会归零，若客户端还持旧 boot_id 或更大的 after_seq，自动重置为 0
        if (client_boot_id and client_boot_id != _cu_boot_id) or after_seq > _cu_refresh_seq:
            after_seq = 0
        while _cu_refresh_seq <= after_seq:
            rem = deadline - time.time()
            if rem <= 0:
                break
            _cu_cond.wait(timeout=rem)
            _cu_bridge_last_seen = time.time()
        need = _cu_refresh_seq > after_seq
        seq = _cu_refresh_seq
    cfg = load_settings()
    return {
        "ok": True,
        "boot_id": _cu_boot_id,
        "need_refresh": need,
        "seq": seq,
        "custom_total_cu": float(cfg.get("compute_total_cu") or 0.0),
    }


# 注入子应用的公共脚本：前缀重写 + 暖炭暗房统一滚动条 + 跨模块一键填词桥
PREFIX_SHIM_TMPL = r"""<style id="studio-embed-style">
::-webkit-scrollbar { width: 7px; height: 7px; }
::-webkit-scrollbar-track { background: transparent; }
::-webkit-scrollbar-thumb { background: rgba(241,239,234,0.14); border-radius: 99px; }
::-webkit-scrollbar-thumb:hover { background: rgba(241,239,234,0.26); }
</style>
__APP_THEME_CSS__
<script>
(function(){
  var P = "__PREFIX__";
  var APP = "__APP_KEY__";
  var RE = /^\/(api|web|outputs|uploads|thumbs|audio|datasets|loras|transcribe|health|load|unload|shutdown|live_api\.json|v1)(\/|\?|$)/;
  function rw(u){
    if (typeof u !== "string" || !u) return u;
    if (u.indexOf(P + "/") === 0 || u === P) return u;
    if (RE.test(u)) return P + u;
    return u;
  }
  var _fetch = window.fetch.bind(window);
  window.fetch = function(input, init){
    if (typeof input === "string") return _fetch(rw(input), init);
    if (input && typeof input === "object" && typeof input.url === "string") {
      try {
        var u = new URL(input.url, location.origin);
        if (u.origin === location.origin) {
          var np = rw(u.pathname + u.search);
          if (np !== u.pathname + u.search) {
            return _fetch(new Request(u.origin + np, input), init);
          }
        }
      } catch (e) {}
    }
    return _fetch(input, init);
  };
  if (window.XMLHttpRequest && XMLHttpRequest.prototype.open) {
    var _xo = XMLHttpRequest.prototype.open;
    XMLHttpRequest.prototype.open = function(m, url){
      var args = Array.prototype.slice.call(arguments);
      if (typeof url === "string") args[1] = rw(url);
      return _xo.apply(this, args);
    };
  }
  if (window.EventSource) {
    var _ES = window.EventSource;
    window.EventSource = function(url, cfg){
      return new _ES(typeof url === "string" ? rw(url) : url, cfg);
    };
    window.EventSource.prototype = _ES.prototype;
  }
  var _setAttr = Element.prototype.setAttribute;
  Element.prototype.setAttribute = function(k, v){
    if ((k === "src" || k === "href" || k === "poster") && typeof v === "string") v = rw(v);
    return _setAttr.call(this, k, v);
  };
  function patchProp(proto, prop){
    if (!proto) return;
    var d = Object.getOwnPropertyDescriptor(proto, prop);
    if (d && d.set) {
      Object.defineProperty(proto, prop, {
        configurable: true,
        enumerable: d.enumerable,
        get: d.get,
        set: function(v){ return d.set.call(this, typeof v === "string" ? rw(v) : v); }
      });
    }
  }
  patchProp(HTMLImageElement.prototype, "src");
  patchProp(HTMLVideoElement.prototype, "src");
  patchProp(HTMLVideoElement.prototype, "poster");
  patchProp(HTMLAudioElement.prototype, "src");
  patchProp(HTMLSourceElement.prototype, "src");
  patchProp(HTMLAnchorElement.prototype, "href");
  if (window.Audio) {
    var _Audio = window.Audio;
    window.Audio = function(src){
      return arguments.length ? new _Audio(typeof src === "string" ? rw(src) : src) : new _Audio();
    };
    window.Audio.prototype = _Audio.prototype;
  }
  function fixNode(el){
    if (!el || el.nodeType !== 1) return;
    ["href", "src", "poster"].forEach(function(attr){
      var val = el.getAttribute && el.getAttribute(attr);
      if (val) {
        var nv = rw(val);
        if (nv !== val) _setAttr.call(el, attr, nv);
      }
    });
    if (el.querySelectorAll) {
      var list = el.querySelectorAll("a[href],img[src],video[src],audio[src],source[src],video[poster]");
      for (var i = 0; i < list.length; i++) {
        var c = list[i];
        ["href", "src", "poster"].forEach(function(attr){
          var v = c.getAttribute(attr);
          if (v) {
            var nv = rw(v);
            if (nv !== v) _setAttr.call(c, attr, nv);
          }
        });
      }
    }
  }
  var mo = new MutationObserver(function(muts){
    for (var i = 0; i < muts.length; i++) {
      var m = muts[i];
      if (m.type === "attributes" && m.target) fixNode(m.target);
      else if (m.addedNodes) {
        for (var j = 0; j < m.addedNodes.length; j++) fixNode(m.addedNodes[j]);
      }
    }
  });
  mo.observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ["href", "src", "poster"] });

  // 默认对齐集合体暗色皮肤（除非用户已在子应用手动切过亮色）
  try {
    if (APP === "tts" && !localStorage.getItem("theme")) localStorage.setItem("theme", "dark");
    if (APP === "image" && !localStorage.getItem("qiw-theme")) localStorage.setItem("qiw-theme", "dark");
    if (APP === "video" && !localStorage.getItem("h3theme")) localStorage.setItem("h3theme", "dark");
  } catch (e) {}

  // 门户快捷键转发：焦点在子应用里时，Alt/Option+数字、Alt/Option+F、Cmd/Ctrl+K 仍交给门户处理（按物理键位识别，Mac 可用）
  if (window.parent && window.parent !== window) {
    window.addEventListener("keydown", function(e){
      var code = e.code || "";
      var meta = e.metaKey || e.ctrlKey;
      var hot = (e.altKey && !meta && (/^(Digit|Numpad)[0-9]$/.test(code) || code === "KeyF")) ||
                (meta && !e.altKey && !e.shiftKey && code === "KeyK");
      if (!hot) return;
      e.preventDefault();
      e.stopPropagation();
      try {
        window.parent.postMessage({ type: "studio-hotkey", code: code, key: e.key, altKey: e.altKey, metaKey: e.metaKey, ctrlKey: e.ctrlKey, shiftKey: e.shiftKey }, location.origin);
      } catch (err) {}
    }, true);
  }

  // 跨模块文本注入桥：接收来自父门户的一键发送文本（如 ASR 转录 -> Qwen4 / TTS）
  window.addEventListener("message", function(ev){
    var msg = ev && ev.data;
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "studio-fill-text" && typeof msg.text === "string") {
      if (APP === "tts") {
        ["#directTtsText", "#genText"].forEach(function(sel){
          var el = document.querySelector(sel);
          if (el) {
            el.value = msg.text;
            el.dispatchEvent(new Event("input", { bubbles: true }));
            el.dispatchEvent(new Event("change", { bubbles: true }));
          }
        });
        return;
      }
      var sels = {
        llm: ["#promptInput", "textarea"],
        tts: ["#genText", "textarea"],
        image: ["#prompt", "textarea"],
        video: ["#prompt", "textarea"],
        tela: ["#fPrompt", "textarea"]
      }[APP] || ["textarea"];
      for (var i = 0; i < sels.length; i++) {
        var ta = document.querySelector(sels[i]);
        if (ta) {
          ta.value = msg.text;
          ta.dispatchEvent(new Event("input", { bubbles: true }));
          ta.dispatchEvent(new Event("change", { bubbles: true }));
          ta.focus();
          break;
        }
      }
    }
  });
})();
</script>"""

# Warm Obsidian Atelier · 全站统一暗房主题 Token 覆盖层（零破坏各子应用原版布局与亮色模式）
APP_THEME_OVERRIDES = {
    "image": r"""<style id="studio-atelier-image">
:root:not([data-theme="light"]), :root[data-theme="dark"] {
  --bg: #151413 !important;
  --sf: #1D1C1A !important;
  --sf2: #252421 !important;
  --ln: #2E2C29 !important;
  --ln2: #3F3C37 !important;
  --tx: #F1EFEA !important;
  --tx2: #A4A099 !important;
  --mu: #827E77 !important;
  --acc: #E2A441 !important;
  --acc-ink: #E2A441 !important;
  --on-acc: #1A1306 !important;
  --acc-bg: rgba(226, 164, 65, .14) !important;
  --acc-bd: rgba(226, 164, 65, .42) !important;
  --ok: #62C88E !important;
  --media: #0F0E0D !important;
  --fade0: rgba(21, 20, 19, 0) !important;
  --fade1: rgba(21, 20, 19, .95) !important;
  --overlay: rgba(21, 20, 19, .88) !important;
}
</style>""",
    "video": r"""<style id="studio-atelier-video">
:root[data-theme="dark"] {
  --bg: #151413 !important;
  --surface: #1D1C1A !important;
  --text: #F1EFEA !important;
  --accent: #E2A441 !important;
  --divider: rgba(241, 239, 234, 0.16) !important;
  --n100: #1B1A18 !important; --n200: #252421 !important; --n300: #33312D !important; --n400: #4A4741 !important;
  --n500: #6E6A63 !important; --n600: #8E8981 !important; --n700: #ABA69E !important; --n800: #C9C4BC !important; --n900: #F1EFEA !important;
  --a100: #251E13 !important; --a200: #342917 !important; --a300: #4C3B20 !important; --a400: #7A5C2C !important;
  --a500: #C48A30 !important; --a600: #E2A441 !important; --a700: #EDBC67 !important; --a800: #F4CF8D !important; --a900: #FAE4BA !important;
  --media: #0E0D0C !important;
  --on-accent: #1A1306 !important;
}
</style>""",
    "llm": r"""<style id="studio-atelier-llm">
:root, [data-theme="dark"] {
  --bg: #151413 !important;
  --sidebar-bg: #11100F !important;
  --surface: #1D1C1A !important;
  --surface-hover: #252421 !important;
  --popover: #1D1C1A !important;
  --user-bubble: #242220 !important;
  --border: #2E2C29 !important;
  --border-strong: #3F3C37 !important;
  --text: #F1EFEA !important;
  --text-secondary: #A4A099 !important;
  --text-muted: #7E7A73 !important;
  --accent: #E2A441 !important;
  --accent-soft: rgba(226, 164, 65, 0.14) !important;
  --send-bg: #E2A441 !important;
  --send-fg: #1A1306 !important;
  --code-bg: #0F0E0D !important;
  --code-head: #1B1A18 !important;
  --err: #E06458 !important;
}
</style>""",
    "tts": r"""<style id="studio-atelier-tts">
:root:not([data-theme="light"]), :root[data-theme="dark"] {
  --bg: #151413 !important;
  --card: #1D1C1A !important;
  --card2: #191816 !important;
  --panel: #1D1C1A !important;
  --input: #171614 !important;
  --line: #2E2C29 !important;
  --line2: #252421 !important;
  --text: #F1EFEA !important;
  --mut: #98938B !important;
  --mut2: #76726B !important;
  --acc: #E2A441 !important;
  --acc-ink: #EDBC67 !important;
  --acc-bg: rgba(226, 164, 65, 0.14) !important;
  --on-acc: #1A1306 !important;
  --warn: #E2A441 !important;
  --bad: #E06458 !important;
  --shadow: 0 12px 36px rgba(0, 0, 0, 0.45) !important;
}
</style>""",
}

# 针对 TTS 云端体验的无侵入精修：隐藏本地 Windows 部署/Finder 按钮、标记云端未装引擎
TTS_CLOUD_POLISH = r"""<style>
#deployBtn, #failDeploy, #connPanel .cptitle::after { }
#deployBtn, #failDeploy { display: none !important; }
.cloud-uninstalled { opacity: 0.42 !important; border-style: dashed !important; }
.cloud-uninstalled::after { content: " · 未装"; font-size: 10px; opacity: 0.78; }
</style>
<script>
window.addEventListener("DOMContentLoaded", function(){
  var INSTALLED = { f5: 1, index: 1, voxcpm: 1, qwen: 1, vibevoice: 1 };
  function polishTTS(){
    // 隐藏云端无意义的「Finder 中显示」链接
    document.querySelectorAll("button, a").forEach(function(el){
      var t = (el.textContent || "").trim();
      if (t === "Finder" || t === "在 Finder 显示" || t === "定位") el.style.display = "none";
    });
    // 标注云端未安装引擎（保留 5 大已装主力引擎高亮突出）
    document.querySelectorAll("[data-eng], [data-engine]").forEach(function(el){
      var k = el.getAttribute("data-eng") || el.getAttribute("data-engine");
      if (k && !INSTALLED[k]) {
        el.classList.add("cloud-uninstalled");
        el.title = "云端当前未安装此引擎（已装主力：F5-TTS / IndexTTS-2 / VoxCPM2 / Qwen3-TTS / VibeVoice）";
      }
    });
    var ct = document.querySelector("#connPanel .cptitle");
    if (ct && ct.textContent.indexOf("Windows") >= 0) ct.textContent = "云端算力站连接";
  }
  setTimeout(polishTTS, 600);
  setInterval(polishTTS, 2500);
});
</script>"""


PORTAL_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="color-scheme" content="dark">
<title>Colab AI Studio · 11合1云端创作工作站</title>
<link rel="icon" href="/studio/brand/favicon.svg" type="image/svg+xml">
<link rel="icon" href="/studio/brand/favicon-32.png" sizes="32x32" type="image/png">
<link rel="apple-touch-icon" href="/studio/brand/apple-touch-icon.png">
<meta name="theme-color" content="#151413">
<meta name="apple-mobile-web-app-title" content="AI 创作中枢">
<link rel="alternate" type="text/markdown" href="/llms.txt" title="AI Agent Guide (llms.txt)">
<link rel="describedby" type="application/openapi+json" href="/openapi.json" title="OpenAPI 3.1 Schema">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@400..700&family=Martian+Mono:wdth,wght@87.5,400;87.5,500&display=swap">
<style>
  :root {
    --bar-h: 52px;
    --bg: #151413;
    --bg-sunk: #100F0E;
    --panel: #1A1917;
    --card-hi: #22201E;
    --surface: #252421;
    --surface-hi: #2E2C29;
    --line: #2A2826;
    --line-hi: #413E39;
    --text: #F1EFEA;
    --text-2: #C3BEB5;
    --muted: #98938B;
    --faint: #706C65;
    --acc: #E2A441;
    --acc-ink: #EDBC67;
    --acc-bg: rgba(226, 164, 65, 0.12);
    --acc-bg-hi: rgba(226, 164, 65, 0.2);
    --acc-bd: rgba(226, 164, 65, 0.42);
    --on-acc: #1A1306;
    --ok: #62C88E;
    --danger: #E06458;
    --danger-bg: rgba(224, 100, 88, 0.12);
    --r-sm: 6px;
    --r: 10px;
    --r-lg: 14px;
    --font: "Hanken Grotesk", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    --num: "Martian Mono", "SF Mono", ui-monospace, Menlo, Consolas, monospace;
    --code: "SF Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    --ease: cubic-bezier(0.22, 1, 0.36, 1);
    --shadow-pop: 0 28px 70px -18px rgba(0, 0, 0, 0.78), 0 2px 8px rgba(0, 0, 0, 0.3);
  }
  * { box-sizing: border-box; }
  [hidden] { display: none !important; }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%;
    background: var(--bg); color: var(--text);
    font-family: var(--font); font-size: 14px; line-height: 1.5;
    overflow: hidden; -webkit-font-smoothing: antialiased;
  }
  button { font: inherit; color: inherit; }
  ::selection { background: rgba(226, 164, 65, 0.32); }
  :focus-visible { outline: 2px solid var(--acc); outline-offset: 2px; }
  ::-webkit-scrollbar { width: 8px; height: 8px; }
  ::-webkit-scrollbar-track { background: transparent; }
  ::-webkit-scrollbar-thumb { background: rgba(241, 239, 234, 0.12); border-radius: 99px; border: 2px solid transparent; background-clip: padding-box; }
  ::-webkit-scrollbar-thumb:hover { background-color: rgba(241, 239, 234, 0.24); }

  .ico { width: 16px; height: 16px; fill: none; stroke: currentColor; stroke-width: 1.75; stroke-linecap: round; stroke-linejoin: round; flex-shrink: 0; }
  kbd {
    font: 500 10.5px/1 var(--code); padding: 3px 5px; border-radius: 4px;
    background: var(--surface); border: 1px solid var(--line-hi); color: var(--muted);
    white-space: nowrap;
  }

  /* LED 状态灯：idle 在线待命 / warm 驻留显存 / busy 运行中 / off 离线 */
  .led { width: 6px; height: 6px; border-radius: 50%; background: var(--faint); flex-shrink: 0; transition: background .3s, box-shadow .3s; }
  .led[data-s="idle"] { background: rgba(98, 200, 142, 0.78); }
  .led[data-s="warm"] { background: var(--acc); box-shadow: 0 0 6px rgba(226, 164, 65, 0.6); }
  .led[data-s="busy"] { background: var(--acc); box-shadow: 0 0 9px rgba(226, 164, 65, 0.95); animation: blink 1.1s ease-in-out infinite; }
  .led[data-s="off"] { background: var(--danger); box-shadow: 0 0 6px rgba(224, 100, 88, 0.5); }
  @keyframes blink { 0%, 100% { opacity: 1; } 50% { opacity: 0.3; } }

  /* ── 按钮 ── */
  .btn {
    appearance: none; display: inline-flex; align-items: center; justify-content: center; gap: 7px;
    height: 34px; padding: 0 14px; border-radius: 9px; cursor: pointer; white-space: nowrap;
    border: 1px solid var(--line-hi); background: var(--surface); color: var(--text);
    font-size: 13px; font-weight: 500; transition: background .15s, border-color .15s, color .15s, opacity .15s;
    text-decoration: none;
  }
  .btn:hover:not(:disabled) { background: var(--surface-hi); }
  .btn:disabled { opacity: 0.4; cursor: not-allowed; }
  .btn .ico { width: 15px; height: 15px; }
  .btn-primary { background: var(--acc); border-color: var(--acc); color: var(--on-acc); font-weight: 600; }
  .btn-primary:hover:not(:disabled) { background: var(--acc-ink); }
  .btn-quiet { background: transparent; border-color: var(--line); color: var(--text-2); }
  .btn-quiet:hover:not(:disabled) { background: var(--surface); color: var(--text); }
  .btn-sm { height: 28px; padding: 0 10px; font-size: 12px; border-radius: 7px; }
  .link-btn {
    appearance: none; border: 0; background: none; padding: 0; cursor: pointer;
    color: var(--acc-ink); font-size: inherit; font-weight: 500; text-decoration: underline;
    text-decoration-color: var(--acc-bd); text-underline-offset: 3px;
  }
  .link-btn:hover { text-decoration-color: currentColor; }
  .icon-btn {
    width: 34px; height: 34px; border-radius: 9px; border: 1px solid transparent;
    background: transparent; color: var(--muted); display: grid; place-items: center; cursor: pointer;
    transition: background .15s, color .15s;
  }
  .icon-btn:hover:not(:disabled) { color: var(--text); background: var(--surface); }
  .icon-btn:disabled { opacity: .35; cursor: not-allowed; }

  /* ── 顶栏 ── */
  .topbar {
    height: var(--bar-h); position: relative; z-index: 40;
    display: grid; grid-template-columns: auto minmax(0, 1fr) auto; align-items: center; gap: 12px;
    padding: 0 10px 0 8px;
    background: var(--bg); border-bottom: 1px solid var(--line);
  }
  .brand {
    appearance: none; display: inline-flex; align-items: center; gap: 9px; height: 36px;
    padding: 0 10px 0 6px; border: 0; border-radius: 9px; background: transparent; cursor: pointer;
    font-size: 14px; font-weight: 650; letter-spacing: 0.01em; white-space: nowrap; transition: background .15s;
  }
  .brand:hover { background: var(--surface); }
  .brand-mark { position: relative; width: 28px; height: 28px; flex-shrink: 0; }
  .brand-mark img { display: block; width: 28px; height: 28px; filter: drop-shadow(0 1px 2px rgba(0, 0, 0, 0.55)); }
  .brand-led {
    position: absolute; right: -3px; bottom: -3px; padding: 2px; border-radius: 50%;
    background: var(--bg); display: grid; place-items: center; transition: background .15s;
  }
  .brand:hover .brand-led { background: var(--surface); }
  .brand-led .led { width: 7px; height: 7px; }

  .tabs {
    justify-self: center; max-width: 100%; display: flex; align-items: center; gap: 2px;
    padding: 3px; border-radius: 11px; background: var(--bg-sunk); border: 1px solid var(--line);
    overflow-x: auto; scrollbar-width: none;
  }
  .tabs::-webkit-scrollbar { display: none; }
  .tab {
    appearance: none; position: relative; height: 30px; padding: 0 10px; border: 0; border-radius: 8px;
    display: inline-flex; align-items: center; gap: 7px; flex-shrink: 0; cursor: pointer;
    background: transparent; color: var(--muted); font-size: 12.5px; font-weight: 500; white-space: nowrap;
    transition: color .15s, background .15s;
  }
  .tab:hover { color: var(--text); background: rgba(241, 239, 234, 0.05); }
  .tab .ico { width: 15px; height: 15px; }
  .tab-ico { position: relative; display: grid; place-items: center; }
  .tab-ico .led { position: absolute; top: -2px; right: -3px; width: 5px; height: 5px; box-shadow: 0 0 0 1.5px var(--bg-sunk); }
  .tab-ico .led[data-s="idle"] { opacity: .8; }
  .tab[aria-selected="true"] { color: var(--acc-ink); background: var(--acc-bg); box-shadow: inset 0 0 0 1px var(--acc-bd); }
  .tab[aria-selected="true"] .tab-ico .led { box-shadow: 0 0 0 1.5px #2A2216; }
  .tab[data-app="home"][aria-selected="true"] { color: var(--text); background: var(--surface); box-shadow: inset 0 0 0 1px var(--line-hi); }
  .tab-sep { width: 1px; height: 14px; background: var(--line-hi); margin: 0 3px; flex-shrink: 0; }

  .tb-right { display: flex; align-items: center; gap: 6px; }
  .cu-group {
    display: flex; align-items: stretch; height: 34px; border-radius: 9px; overflow: hidden;
    border: 1px solid var(--acc-bd); background: var(--panel);
  }
  .cu-btn {
    appearance: none; display: grid; align-content: center; gap: 4px; min-width: 92px; padding: 0 9px;
    border: 0; background: transparent; cursor: pointer; text-align: left; transition: background .15s;
  }
  .cu-btn:hover { background: var(--surface); }
  .cu-head { display: flex; justify-content: space-between; align-items: baseline; gap: 6px; font-size: 10px; letter-spacing: .04em; color: var(--muted); line-height: 1; }
  .cu-head b { font: 500 10px/1 var(--num); letter-spacing: 0; color: var(--acc-ink); }
  .cu-val-row { display: flex; align-items: baseline; justify-content: space-between; gap: 4px; line-height: 1; }
  .cu-val { font: 600 10.5px/1 var(--num); color: var(--text); white-space: nowrap; }
  .cu-val small { font: 400 9px/1 var(--num); color: var(--muted); margin-left: 2px; }
  .cu-rate { font: 400 9.5px/1 var(--num); color: var(--faint); white-space: nowrap; }
  .cu-bar { height: 2.5px; border-radius: 2px; background: rgba(241, 239, 234, 0.08); overflow: hidden; }
  .cu-bar-fill { height: 100%; width: 100%; transform-origin: left center; transform: scaleX(0); background: var(--acc); transition: transform .6s var(--ease), background .3s; }
  .cu-bar-fill.ok { background: var(--ok); }
  .cu-bar-fill.danger { background: var(--danger); }
  .cu-refresh {
    appearance: none; width: 30px; border: 0; border-left: 1px solid var(--line); background: transparent;
    color: var(--acc-ink); display: grid; place-items: center; cursor: pointer; transition: background .15s, color .15s;
  }
  .cu-refresh:hover:not(:disabled) { color: var(--text); background: var(--surface); }
  .cu-refresh:disabled { opacity: .45; cursor: wait; }
  .cu-refresh .ico { width: 13px; height: 13px; }
  .spin { animation: spin .75s linear infinite; }
  @keyframes spin { to { transform: rotate(360deg); } }
  .res-group {
    display: flex; align-items: stretch; height: 34px; border-radius: 9px; overflow: hidden;
    border: 1px solid var(--line); background: var(--panel);
  }
  .tb-meter {
    appearance: none; display: flex; align-items: center; gap: 10px; padding: 0 10px;
    border: 0; background: transparent; cursor: pointer; transition: background .15s;
  }
  .tb-meter:hover, .tb-meter[aria-expanded="true"] { background: var(--surface); }
  .mm { display: grid; gap: 5px; width: 76px; text-align: left; }
  .mm-head { display: flex; justify-content: space-between; align-items: baseline; font-size: 10px; letter-spacing: .06em; color: var(--muted); }
  .mm-head b { font: 500 10px var(--num); letter-spacing: 0; color: var(--text-2); }
  .mm-track { height: 3px; border-radius: 2px; background: rgba(241, 239, 234, 0.08); overflow: hidden; }
  .mm-fill { height: 100%; width: 100%; transform-origin: left center; transform: scaleX(0); background: var(--ok); transition: transform .6s var(--ease), background .3s; }
  .mm-fill.warn { background: var(--acc); }
  .mm-fill.danger { background: var(--danger); }
  .res-free {
    appearance: none; width: 34px; border: 0; border-left: 1px solid var(--line); background: transparent;
    color: var(--muted); display: grid; place-items: center; cursor: pointer; transition: background .15s, color .15s;
  }
  .res-free:hover:not(:disabled) { color: var(--acc-ink); background: var(--surface); }
  .res-free:disabled { opacity: .4; cursor: wait; }
  .cmd-btn {
    appearance: none; height: 34px; display: inline-flex; align-items: center; gap: 8px; padding: 0 7px 0 10px;
    border-radius: 9px; border: 1px solid var(--line); background: var(--panel); color: var(--muted);
    font-size: 12.5px; cursor: pointer; transition: background .15s, color .15s, border-color .15s;
  }
  .cmd-btn:hover { color: var(--text); border-color: var(--line-hi); }
  .ai-btn {
    appearance: none; height: 34px; display: inline-flex; align-items: center; gap: 7px; padding: 0 12px;
    border-radius: 9px; border: 1px solid var(--acc-bd); background: var(--acc-bg); color: var(--acc-ink);
    font-size: 12.5px; font-weight: 600; cursor: pointer; white-space: nowrap; transition: background .15s;
  }
  .ai-btn:hover { background: var(--acc-bg-hi); }
  .drive-btn {
    appearance: none; position: relative; width: 34px; height: 34px; border-radius: 9px; border: 1px solid var(--line);
    background: var(--panel); color: var(--muted); display: grid; place-items: center; cursor: pointer;
    transition: background .15s, color .15s, border-color .15s;
  }
  .drive-btn:hover { color: var(--text); background: var(--surface); border-color: var(--line-hi); }
  .drive-btn.active { color: var(--acc-ink); background: var(--acc-bg); border-color: var(--acc-bd); }
  .drive-btn .led { position: absolute; right: 4px; bottom: 4px; width: 6px; height: 6px; box-shadow: 0 0 0 1.5px var(--panel); }
  .tb-sep { width: 1px; height: 18px; background: var(--line); margin: 0 2px; }

  /* ── 主舞台 ── */
  .stage { position: relative; width: 100%; height: calc(100vh - var(--bar-h)); height: calc(100dvh - var(--bar-h)); background: var(--bg); }
  .frame { position: absolute; inset: 0; width: 100%; height: 100%; border: 0; background: var(--bg); display: none; }
  .frame.active { display: block; }

  /* 子模块加载 / 离线遮罩 */
  .veil { position: absolute; inset: 0; z-index: 5; display: grid; place-items: center; padding: 24px; background: var(--bg); }
  .veil-card { width: min(380px, 100%); display: grid; gap: 14px; animation: rise .4s var(--ease) both; }
  .veil-ico { width: 44px; height: 44px; border-radius: 12px; display: grid; place-items: center; color: var(--acc-ink); background: var(--panel); border: 1px solid var(--line-hi); position: relative; }
  .veil-ico .ico { width: 20px; height: 20px; }
  .veil-ico .led { position: absolute; top: -3px; right: -3px; width: 9px; height: 9px; box-shadow: 0 0 0 2px var(--bg); }
  .veil-title { font-size: 18px; font-weight: 650; }
  .veil-model { font-size: 12.5px; color: var(--muted); margin-top: 2px; }
  .veil-sub { font-size: 13px; color: var(--text-2); line-height: 1.6; margin: 0; }
  .veil-bar { height: 2px; border-radius: 1px; background: rgba(241, 239, 234, 0.08); overflow: hidden; }
  .veil-bar i { display: block; width: 36%; height: 100%; background: var(--acc); border-radius: 1px; animation: slide 1.3s var(--ease) infinite; }
  @keyframes slide { from { transform: translateX(-100%); } to { transform: translateX(290%); } }
  .veil-actions { display: flex; gap: 8px; flex-wrap: wrap; }

  /* ── 总览首页 ── */
  .home-pane { position: absolute; inset: 0; overflow-y: auto; display: none; background: var(--bg); }
  .home-pane.active { display: block; }
  .home-wrap { max-width: 1240px; margin: 0 auto; padding: 36px 32px 72px; display: grid; gap: 32px; }
  .reveal { animation: rise .55s var(--ease) both; animation-delay: calc(var(--i, 0) * 60ms); }
  @keyframes rise { from { opacity: 0; transform: translateY(8px); } to { opacity: 1; transform: none; } }

  .deck {
    display: grid; grid-template-columns: minmax(260px, 0.9fr) minmax(0, 1.5fr); gap: 40px; align-items: end;
    padding-bottom: 28px; border-bottom: 1px solid var(--line);
  }
  .eyebrow { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; font-size: 12px; color: var(--muted); letter-spacing: .04em; }
  .chip {
    font: 500 10.5px var(--num); letter-spacing: 0; color: var(--acc-ink); padding: 3px 9px; border-radius: 99px;
    background: var(--acc-bg); border: 1px solid var(--acc-bd); white-space: nowrap;
  }
  .chip.chip-sub { color: var(--text-2); background: var(--panel); border-color: var(--line-hi); }
  .deck h1 { margin: 12px 0 0; font-size: 30px; line-height: 1.15; font-weight: 700; letter-spacing: -0.015em; }
  .deck-id { display: flex; align-items: center; gap: 20px; min-width: 0; }
  .deck-logo { width: 64px; height: 64px; flex-shrink: 0; filter: drop-shadow(0 8px 22px rgba(226, 164, 65, 0.16)) drop-shadow(0 2px 4px rgba(0, 0, 0, 0.5)); }
  .deck-status { margin: 12px 0 0; font-size: 13.5px; color: var(--text-2); line-height: 1.65; max-width: 44ch; }
  .deck-status b { color: var(--text); font-weight: 600; }
  .deck-status .warn { color: var(--danger); }
  .deck-right { display: grid; gap: 14px; }
  .meters { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 10px; }
  .meter { padding: 13px 14px 13px; border-radius: 12px; background: var(--panel); border: 1px solid var(--line); display: grid; gap: 9px; min-width: 0; align-content: start; }
  .meter.meter-cu { border-color: var(--acc-bd); background: linear-gradient(180deg, rgba(226, 164, 65, 0.055), transparent 62%), var(--panel); gap: 8px; }
  .meter-k { display: flex; justify-content: space-between; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); }
  .meter-k-l { display: inline-flex; align-items: center; gap: 5px; min-width: 0; }
  .meter-k span:last-child { font: 400 10.5px var(--num); color: var(--faint); white-space: nowrap; }
  .mini-ref {
    appearance: none; width: 20px; height: 20px; padding: 0; border: 0; border-radius: 5px;
    background: transparent; color: var(--acc-ink); display: grid; place-items: center; cursor: pointer;
    transition: background .15s, color .15s;
  }
  .mini-ref:hover:not(:disabled) { background: var(--acc-bg-hi); color: var(--text); }
  .mini-ref:disabled { opacity: .45; cursor: wait; }
  .mini-ref .ico { width: 12px; height: 12px; }
  .meter-v { font: 500 20px/1 var(--num); letter-spacing: -0.02em; color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .meter-v small { font-size: 11.5px; color: var(--muted); letter-spacing: 0; margin-left: 3px; }
  .meter-sub { display: flex; align-items: center; justify-content: space-between; gap: 6px; font: 400 10.5px/1.2 var(--num); color: var(--muted); min-width: 0; }
  .meter-sub > span { min-width: 0; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .meter-sub button { appearance: none; border: 0; padding: 0; background: transparent; color: var(--acc-ink); font: inherit; cursor: pointer; white-space: nowrap; flex-shrink: 0; text-decoration: underline; text-decoration-color: var(--acc-bd); text-underline-offset: 2px; }
  .meter-sub button:hover { text-decoration-color: currentColor; }
  .ladder { position: relative; height: 10px; color: var(--ok); }
  .ladder::before, .ladder-fill {
    content: ""; position: absolute; inset: 0;
    background: repeating-linear-gradient(90deg, currentColor 0 3px, transparent 3px 5px);
  }
  .ladder::before { color: rgba(241, 239, 234, 0.075); }
  .ladder-fill { clip-path: inset(0 100% 0 0); transition: clip-path .7s var(--ease), color .3s; }
  .ladder.warn { color: var(--acc); }
  .ladder.danger { color: var(--danger); }
  .ladder-mark { position: absolute; top: -4px; bottom: -4px; width: 2px; margin-left: -1px; border-radius: 1px; background: var(--text); opacity: .65; transition: left .4s var(--ease); }
  .policy-line { display: flex; align-items: center; gap: 10px; font-size: 12.5px; color: var(--muted); line-height: 1.5; }
  .policy-line .ico { color: var(--faint); width: 15px; height: 15px; }
  .policy-line span { flex: 1; min-width: 0; }

  .home-grid { display: grid; grid-template-columns: minmax(0, 1fr) 372px; gap: 32px; align-items: start; }
  .sec-head { display: flex; align-items: baseline; justify-content: space-between; gap: 12px; margin-bottom: 14px; }
  .sec-head h2 { margin: 0; font-size: 16px; font-weight: 650; }
  .sec-meta { font-size: 12px; color: var(--faint); display: inline-flex; align-items: center; gap: 6px; }

  .rack { display: grid; gap: 22px; }
  .rack-group { display: grid; gap: 8px; }
  .rack-label { display: flex; align-items: baseline; gap: 10px; padding-left: 2px; }
  .rack-no { font: 500 10.5px var(--num); color: var(--acc-ink); }
  .rack-title { font-size: 13px; font-weight: 600; color: var(--text); }
  .rack-sub { font-size: 12px; color: var(--faint); }
  .units { border: 1px solid var(--line); border-radius: 12px; background: var(--panel); overflow: hidden; }
  .unit {
    appearance: none; width: 100%; display: grid; grid-template-columns: 22px minmax(0, 1fr) auto auto 16px;
    align-items: center; gap: 16px; padding: 15px 16px 15px 18px; border: 0; border-top: 1px solid var(--line);
    background: transparent; text-align: left; cursor: pointer; transition: background .15s;
  }
  .unit:first-child { border-top: 0; }
  .unit:hover { background: var(--card-hi); }
  .unit:focus-visible { outline-offset: -2px; border-radius: 12px; }
  .unit-ico { position: relative; display: grid; place-items: center; color: var(--muted); transition: color .15s; }
  .unit-ico .ico { width: 19px; height: 19px; }
  .unit-ico .led { position: absolute; top: -3px; right: -4px; width: 7px; height: 7px; box-shadow: 0 0 0 2px var(--panel); }
  .unit:hover .unit-ico { color: var(--acc-ink); }
  .unit:hover .unit-ico .led { box-shadow: 0 0 0 2px var(--card-hi); }
  .unit-main { min-width: 0; display: grid; gap: 3px; }
  .unit-name { display: flex; align-items: baseline; gap: 10px; min-width: 0; font-size: 14.5px; font-weight: 600; }
  .unit-model { font-size: 12px; font-weight: 400; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .unit-desc { font-size: 12.5px; color: var(--faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .unit-state { font-size: 12px; color: var(--muted); white-space: nowrap; }
  .unit-state[data-s="idle"] { color: var(--muted); }
  .unit-state[data-s="warm"], .unit-state[data-s="busy"] { color: var(--acc-ink); }
  .unit-state[data-s="off"] { color: var(--danger); }
  .unit .ico.unit-go { width: 16px; height: 16px; color: var(--faint); opacity: 0; transform: translateX(-4px); transition: opacity .2s, transform .25s var(--ease), color .2s; }
  .unit:hover .ico.unit-go, .unit:focus-visible .ico.unit-go { opacity: 1; transform: none; color: var(--acc-ink); }

  .side { display: grid; gap: 20px; position: sticky; top: 24px; }
  .assets { border: 1px solid var(--line); border-radius: 12px; background: var(--panel); overflow: hidden; }
  .assets-head { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 12px 12px 16px; border-bottom: 1px solid var(--line); }
  .assets-head h2 { margin: 0; font-size: 14px; font-weight: 650; }
  .seg { display: inline-flex; gap: 2px; padding: 2px; border-radius: 8px; background: var(--bg-sunk); border: 1px solid var(--line); }
  .seg button {
    appearance: none; height: 26px; padding: 0 10px; border: 0; border-radius: 6px; background: transparent;
    color: var(--muted); font-size: 12px; font-weight: 500; cursor: pointer; white-space: nowrap; transition: background .15s, color .15s;
  }
  .seg button:hover { color: var(--text); }
  .seg button[aria-pressed="true"] { background: var(--surface-hi); color: var(--text); box-shadow: 0 1px 2px rgba(0, 0, 0, 0.3); }
  .seg button .n { font: 400 10px var(--num); color: var(--faint); margin-left: 4px; }
  .assets-body { padding: 14px 16px 16px; display: grid; gap: 12px; }
  .assets-lede { margin: 0; font-size: 12.5px; color: var(--muted); line-height: 1.55; }
  .thumbs { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; }
  .thumb {
    appearance: none; position: relative; aspect-ratio: 1; padding: 0; border: 0; border-radius: 8px; overflow: hidden;
    background: var(--bg-sunk); cursor: pointer;
  }
  .thumb img { width: 100%; height: 100%; object-fit: cover; display: block; transition: transform .35s var(--ease), opacity .3s; opacity: 0; }
  .thumb img.ld { opacity: 1; }
  .thumb:hover img { transform: scale(1.05); }
  .thumb::after { content: ""; position: absolute; inset: 0; border-radius: 8px; box-shadow: inset 0 0 0 1px rgba(241, 239, 234, 0.06); transition: box-shadow .15s; pointer-events: none; }
  .thumb[aria-pressed="true"]::after { box-shadow: inset 0 0 0 2px var(--acc), inset 0 0 0 4px rgba(16, 15, 14, 0.55); }
  .thumb:focus-visible { outline-offset: 1px; }
  .asset-meta { display: flex; justify-content: space-between; gap: 10px; font-size: 12px; color: var(--muted); min-width: 0; }
  .asset-meta b { font: 400 11px var(--num); color: var(--text-2); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; min-width: 0; }
  .asset-meta span { white-space: nowrap; }
  .asset-actions { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .asset-actions .btn { padding: 0 10px; font-size: 12.5px; }
  .voices { display: grid; gap: 2px; margin: -4px -8px; }
  .voice {
    display: grid; grid-template-columns: 32px minmax(0, 1fr) auto; gap: 10px; align-items: center;
    padding: 8px; border-radius: 9px; cursor: pointer; transition: background .15s;
  }
  .voice:hover { background: var(--card-hi); }
  .voice[aria-checked="true"] { background: var(--acc-bg); box-shadow: inset 0 0 0 1px var(--acc-bd); }
  .voice:focus-visible { outline-offset: -2px; }
  .play {
    appearance: none; width: 32px; height: 32px; border-radius: 50%; border: 1px solid var(--line-hi);
    background: var(--surface); color: var(--text); display: grid; place-items: center; cursor: pointer; transition: background .15s, color .15s;
  }
  .play:hover { background: var(--surface-hi); color: var(--acc-ink); }
  .play .ico { width: 13px; height: 13px; }
  .play.on { background: var(--acc); border-color: var(--acc); color: var(--on-acc); }
  .voice-main { min-width: 0; display: grid; gap: 2px; }
  .voice-name { font-size: 13px; font-weight: 500; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .voice-text { font-size: 11.5px; color: var(--faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .voice-dur { font: 400 11px var(--num); color: var(--muted); }
  .empty { display: grid; gap: 10px; justify-items: start; padding: 4px 0 2px; }
  .empty p { margin: 0; font-size: 12.5px; color: var(--muted); line-height: 1.6; }

  .tips { display: grid; gap: 10px; padding: 0 2px; }
  .tips h3 { margin: 0; font-size: 12px; font-weight: 600; color: var(--muted); letter-spacing: .04em; }
  .tip { display: flex; align-items: center; justify-content: space-between; gap: 12px; font-size: 12.5px; color: var(--text-2); }
  .tip span:last-child { display: inline-flex; gap: 4px; }

  .api { border: 1px solid var(--line); border-radius: 12px; background: var(--panel); overflow: hidden; }
  .api summary {
    display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 15px 18px;
    cursor: pointer; list-style: none; font-size: 13.5px; font-weight: 600;
  }
  .api summary::-webkit-details-marker { display: none; }
  .api summary .sum-l { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .api summary .sum-l .ico { color: var(--muted); }
  .api summary small { font-size: 12px; font-weight: 400; color: var(--faint); }
  .api summary .chev { transition: transform .25s var(--ease); color: var(--faint); }
  .api[open] summary .chev { transform: rotate(90deg); }
  .api-rows { margin: 0; }
  .api-row { display: grid; grid-template-columns: 112px minmax(0, 1fr); gap: 18px; padding: 13px 18px; border-top: 1px solid var(--line); }
  .api-row dt { font-size: 12.5px; color: var(--text-2); padding-top: 3px; }
  .api-row dd { margin: 0; display: grid; gap: 7px; min-width: 0; }
  .api-codes { display: flex; flex-wrap: wrap; gap: 6px; }
  .code {
    appearance: none; font: 400 11.5px/1.4 var(--code); color: var(--acc-ink); background: var(--acc-bg);
    padding: 3px 8px; border: 0; border-radius: 5px; cursor: copy; text-align: left; transition: background .15s;
    overflow-wrap: anywhere;
  }
  .code:hover { background: var(--acc-bg-hi); }
  .api-note { font-size: 12px; color: var(--faint); }

  /* ── 算力抽屉 ── */
  .scrim {
    position: fixed; inset: var(--bar-h) 0 0 0; z-index: 55; background: rgba(10, 9, 8, 0.42);
    opacity: 0; pointer-events: none; transition: opacity .25s;
  }
  .scrim.show { opacity: 1; pointer-events: auto; }
  .drawer {
    position: fixed; top: var(--bar-h); right: 0; bottom: 0; z-index: 60; width: 408px; max-width: 100vw;
    display: flex; flex-direction: column; background: var(--panel); border-left: 1px solid var(--line-hi);
    box-shadow: -24px 0 60px -20px rgba(0, 0, 0, 0.6);
    transform: translateX(102%); visibility: hidden; transition: transform .32s var(--ease), visibility 0s linear .32s;
  }
  .drawer.show { transform: none; visibility: visible; transition: transform .32s var(--ease), visibility 0s; }
  .drawer-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; padding: 18px 16px 14px 20px; border-bottom: 1px solid var(--line); }
  .drawer-head h2 { margin: 0; font-size: 16px; font-weight: 650; }
  .drawer-head p { margin: 3px 0 0; font: 400 11px var(--num); color: var(--muted); }
  .drawer-body { flex: 1; overflow-y: auto; padding: 0 20px; overscroll-behavior: contain; }
  .d-sec { padding: 18px 0; border-bottom: 1px solid var(--line); display: grid; gap: 12px; }
  .d-sec:last-child { border-bottom: 0; }
  .d-title { display: flex; align-items: baseline; justify-content: space-between; gap: 10px; margin: 0; font-size: 13px; font-weight: 600; }
  .d-title span { font: 400 11px var(--num); color: var(--faint); }
  .d-note { margin: 0; font-size: 12px; color: var(--muted); line-height: 1.6; }
  .d-meters { display: grid; gap: 12px; }
  .d-meter { display: grid; grid-template-columns: 54px minmax(0, 1fr) 92px; align-items: center; gap: 12px; font-size: 12px; color: var(--muted); }
  .d-meter b { font: 500 11px var(--num); color: var(--text-2); text-align: right; white-space: nowrap; }
  .d-meter .ladder { height: 8px; }
  .cu-head-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
  .cu-head-row .d-title { margin: 0; flex: 1; min-width: 0; }
  .cu-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 8px; }
  .cu-stat {
    padding: 10px 10px 9px; border-radius: 10px; background: var(--bg-sunk); border: 1px solid var(--line);
    display: grid; gap: 5px; min-width: 0;
  }
  .cu-stat.hi { border-color: var(--acc-bd); background: var(--acc-bg); }
  .cu-stat-k { display: flex; align-items: center; justify-content: space-between; gap: 4px; font-size: 11px; color: var(--muted); }
  .cu-stat-v { font: 600 15px/1.1 var(--num); color: var(--text); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .cu-stat.hi .cu-stat-v { color: var(--acc-ink); }
  .cu-stat-sub { font: 400 10.5px/1.2 var(--num); color: var(--faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .cu-edit-btn {
    appearance: none; border: 0; padding: 1px 5px; border-radius: 4px; background: rgba(241, 239, 234, 0.06);
    color: var(--acc-ink); font-size: 10.5px; cursor: pointer; transition: background .15s;
  }
  .cu-edit-btn:hover { background: var(--acc-bg-hi); }
  .cu-editor {
    display: flex; align-items: center; gap: 6px; padding: 8px 10px; border-radius: 9px;
    background: var(--bg-sunk); border: 1px solid var(--acc-bd);
  }
  .cu-editor[hidden] { display: none; }
  .cu-editor input {
    flex: 1; min-width: 0; height: 28px; padding: 0 8px; border-radius: 6px; border: 1px solid var(--line-hi);
    background: var(--panel); color: var(--text); font: 500 12px var(--num); outline: none;
  }
  .cu-editor input:focus { border-color: var(--acc); }
  .cu-meta { display: flex; align-items: center; justify-content: space-between; gap: 8px; font-size: 11.5px; color: var(--faint); }
  .cu-meta .online { color: var(--ok); }
  .cu-meta .offline { color: var(--acc-ink); }
  .cu-uptime {
    display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 8px 11px;
    border-radius: 9px; background: var(--bg-sunk); border: 1px solid var(--line);
  }
  .cu-up-k { display: inline-flex; align-items: baseline; gap: 7px; font-size: 12px; color: var(--muted); min-width: 0; }
  .cu-up-k small { font: 400 10.5px var(--num); color: var(--faint); white-space: nowrap; }
  .cu-up-v { font: 600 13px/1.1 var(--num); color: var(--text); white-space: nowrap; }
  .seg.wide { display: grid; grid-template-columns: repeat(3, 1fr); width: 100%; }
  .seg.wide.four { grid-template-columns: repeat(4, 1fr); }
  .seg.wide button { height: 30px; padding: 0 4px; font-size: 12.5px; }
  .seg.wide button[aria-pressed="true"] { background: var(--acc-bg-hi); color: var(--acc-ink); box-shadow: inset 0 0 0 1px var(--acc-bd); }
  .range-box { display: grid; gap: 8px; padding: 2px 0; }
  .range-head { display: flex; justify-content: space-between; gap: 10px; font-size: 12.5px; color: var(--text-2); }
  .range-head b { font: 500 11.5px var(--num); color: var(--acc-ink); }
  input[type="range"] { width: 100%; margin: 0; accent-color: var(--acc); cursor: pointer; }
  .toggles { display: grid; }
  .toggle { display: grid; grid-template-columns: minmax(0, 1fr) auto; gap: 14px; align-items: center; padding: 11px 0; border-top: 1px solid var(--line); cursor: pointer; }
  .toggle:first-child { border-top: 0; padding-top: 2px; }
  .toggle b { display: block; font-size: 13px; font-weight: 500; }
  .toggle small { display: block; margin-top: 3px; font-size: 11.5px; color: var(--muted); line-height: 1.5; }
  .switch { position: relative; width: 36px; height: 21px; flex-shrink: 0; }
  .switch input { position: absolute; opacity: 0; width: 100%; height: 100%; margin: 0; cursor: pointer; }
  .slider { position: absolute; inset: 0; border-radius: 99px; background: #3A3732; transition: background .2s; pointer-events: none; }
  .slider::before { content: ""; position: absolute; left: 3px; top: 3px; width: 15px; height: 15px; border-radius: 50%; background: var(--text); transition: transform .25s var(--ease), background .2s; }
  .switch input:checked + .slider { background: var(--acc); }
  .switch input:checked + .slider::before { transform: translateX(15px); background: var(--on-acc); }
  .switch input:focus-visible + .slider { outline: 2px solid var(--acc); outline-offset: 2px; }
  .engines { display: grid; }
  .eng { display: grid; grid-template-columns: 8px minmax(0, 1fr) auto; align-items: center; gap: 10px; padding: 8px 0; border-top: 1px solid var(--line); font-size: 12.5px; }
  .eng:first-child { border-top: 0; padding-top: 0; }
  .eng-name { display: flex; align-items: baseline; gap: 8px; min-width: 0; }
  .eng-name span:last-child { font-size: 11.5px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .eng-name span.hot { color: var(--acc-ink); }
  .eng .btn-sm { height: 24px; padding: 0 9px; font-size: 11.5px; }
  .drawer-foot { padding: 14px 20px 16px; border-top: 1px solid var(--line); display: grid; gap: 10px; background: var(--panel); }
  .foot-row { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; }
  .drive-row { display: flex; align-items: center; justify-content: space-between; gap: 10px; font-size: 12px; color: var(--muted); }
  .drive-row span { display: inline-flex; align-items: center; gap: 7px; }

  /* ── 命令面板 ── */
  .overlay { position: fixed; inset: 0; z-index: 90; background: rgba(10, 9, 8, 0.58); display: flex; justify-content: center; align-items: flex-start; padding: 12vh 16px 16px; }
  .cmdk {
    width: 640px; max-width: 100%; max-height: min(560px, 76vh); display: flex; flex-direction: column;
    background: var(--panel); border: 1px solid var(--line-hi); border-radius: 14px; box-shadow: var(--shadow-pop);
    overflow: hidden; animation: pop .2s var(--ease) both;
  }
  @keyframes pop { from { opacity: 0; transform: translateY(-6px) scale(.985); } to { opacity: 1; transform: none; } }
  .cmdk-input { display: flex; align-items: center; gap: 12px; height: 54px; padding: 0 16px; border-bottom: 1px solid var(--line); }
  .cmdk-input .ico { color: var(--muted); width: 17px; height: 17px; }
  .cmdk-input input { flex: 1; min-width: 0; border: 0; outline: 0; background: transparent; color: var(--text); font: 400 15px var(--font); }
  .cmdk-input input::placeholder { color: var(--faint); }
  .cmdk-list { flex: 1; overflow-y: auto; padding: 6px; overscroll-behavior: contain; }
  .cmdk-group { padding: 10px 10px 5px; font-size: 11px; color: var(--faint); letter-spacing: .06em; }
  .cmdk-item { display: grid; grid-template-columns: 18px minmax(0, 1fr) auto; align-items: center; gap: 12px; padding: 9px 10px; border-radius: 8px; cursor: pointer; }
  .cmdk-item .ico { color: var(--muted); }
  .cmdk-item.active { background: var(--surface); }
  .cmdk-item.active .ico { color: var(--acc-ink); }
  .ci-main { display: flex; align-items: baseline; gap: 10px; min-width: 0; }
  .ci-label { font-size: 13.5px; white-space: nowrap; }
  .ci-sub { font-size: 12px; color: var(--faint); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .ci-end { display: inline-flex; align-items: center; gap: 8px; }
  .ci-end .ico { width: 14px; height: 14px; color: var(--acc-ink); }
  .cmdk-empty { padding: 28px 16px; text-align: center; font-size: 13px; color: var(--muted); }
  .cmdk-foot { display: flex; gap: 16px; flex-wrap: wrap; padding: 10px 16px; border-top: 1px solid var(--line); font-size: 11.5px; color: var(--faint); }
  .cmdk-foot span { display: inline-flex; align-items: center; gap: 5px; }

  /* ── AI 接管弹窗 ── */
  .overlay.center { align-items: center; padding: 16px; }
  .modal {
    width: 660px; max-width: 100%; max-height: calc(100dvh - 32px); overflow-y: auto; padding: 22px 22px 20px;
    background: var(--panel); border: 1px solid var(--line-hi); border-radius: 14px; box-shadow: var(--shadow-pop);
    animation: pop .2s var(--ease) both; display: grid; gap: 14px;
  }
  .modal-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; }
  .modal-head h2 { margin: 0; font-size: 17px; font-weight: 650; }
  .modal-head p { margin: 6px 0 0; font-size: 12.5px; color: var(--muted); line-height: 1.6; max-width: 56ch; }
  .modal-head p code { font: 400 11.5px var(--code); color: var(--acc-ink); background: var(--acc-bg); padding: 1px 5px; border-radius: 4px; }
  .modal-links { display: flex; flex-wrap: wrap; gap: 6px; }
  .modal pre {
    margin: 0; padding: 14px; border-radius: 10px; background: var(--bg-sunk); border: 1px solid var(--line);
    color: #E2DDD3; font: 400 11.5px/1.7 var(--code); white-space: pre-wrap; max-height: 300px; overflow-y: auto;
  }
  .modal-foot { display: flex; justify-content: flex-end; gap: 8px; }

  /* ── 提示 ── */
  .toasts { position: fixed; right: 16px; bottom: 16px; z-index: 99; display: flex; flex-direction: column; align-items: flex-end; gap: 8px; pointer-events: none; }
  .toast {
    display: flex; align-items: flex-start; gap: 10px; max-width: min(440px, calc(100vw - 32px)); padding: 11px 14px;
    border-radius: 10px; background: #23211F; border: 1px solid var(--line-hi); color: var(--text);
    font-size: 13px; line-height: 1.5; box-shadow: var(--shadow-pop); pointer-events: auto;
    opacity: 0; transform: translateY(10px); transition: opacity .2s, transform .3s var(--ease);
  }
  .toast.show { opacity: 1; transform: none; }
  .toast .ico { margin-top: 2px; color: var(--muted); }
  .toast.ok .ico { color: var(--ok); }
  .toast.warn .ico { color: var(--acc); }
  .toast.err .ico { color: var(--danger); }

  /* ── 响应式 ── */
  @media (max-width: 1560px) { .cmd-btn .cmd-label { display: none; } }
  @media (max-width: 1380px) { .mm.ram-m { display: none; } .cu-btn { min-width: 86px; padding: 0 8px; } }
  @media (max-width: 1260px) { .meters { grid-template-columns: repeat(2, minmax(0, 1fr)); } }
  @media (max-width: 1200px) {
    .tab .tab-label { display: none; }
    .tab[aria-selected="true"] .tab-label { display: inline; }
    .tab { padding: 0 9px; }
  }
  @media (max-width: 1100px) {
    .deck { grid-template-columns: 1fr; gap: 24px; align-items: start; }
    .home-grid { grid-template-columns: 1fr; }
    .side { position: static; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); align-items: start; }
  }
  @media (max-width: 960px) { .ai-btn .ai-label { display: none; } .ai-btn { padding: 0 9px; } .cu-rate { display: none; } }
  @media (max-width: 860px) {
    :root { --bar-h: 98px; }
    .topbar { grid-template-columns: minmax(0, 1fr) auto; grid-template-rows: 52px 46px; row-gap: 0; padding: 0 8px; }
    .tabs { grid-column: 1 / -1; grid-row: 2; justify-self: stretch; margin-bottom: 8px; }
    .tab .tab-label { display: inline; }
    .tab { padding: 0 10px; }
    .side { grid-template-columns: 1fr; }
  }
  @media (max-width: 640px) {
    .home-wrap { padding: 24px 16px 56px; gap: 26px; }
    .deck h1 { font-size: 25px; }
    .deck-id { gap: 14px; }
    .deck-logo { width: 48px; height: 48px; }
    .meters { grid-template-columns: 1fr; gap: 8px; }
    .meter { grid-template-columns: 76px minmax(0, 1fr) auto; align-items: center; gap: 12px; padding: 12px 14px; }
    .meter-k { display: block; }
    .meter-k span:last-child, .meter-sub { display: none; }
    .cu-group .cu-head, .cu-group .cu-bar { display: none; }
    .cu-btn { min-width: auto; padding: 0 8px; align-content: center; }
    .meter-v { font-size: 14px; grid-column: 3; grid-row: 1; }
    .meter .ladder { grid-column: 2; grid-row: 1; }
    .unit { grid-template-columns: 22px minmax(0, 1fr) auto; gap: 12px; padding: 13px 14px; }
    .unit-key, .unit .ico.unit-go { display: none; }
    .unit-name { flex-direction: column; gap: 1px; }
    .unit-desc { display: none; }
    .api-row { grid-template-columns: 1fr; gap: 8px; }
    .cmd-btn kbd, #rackMeta, .tips { display: none; }
    .mm.vram-m { width: 58px; }
    .mm.vram-m .mm-head > span { display: none; }
    .mm.vram-m .mm-head { justify-content: flex-start; }
    .tb-meter { padding: 0 9px; }
    .drawer { width: 100vw; }
    .cmdk-foot { display: none; }
    .overlay { padding-top: 8vh; }
  }
  @media (prefers-reduced-motion: reduce) {
    *, *::before, *::after { animation-duration: .01ms !important; animation-iteration-count: 1 !important; transition-duration: .01ms !important; }
  }
</style>
</head>
<body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <symbol id="i-home" viewBox="0 0 24 24"><rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/></symbol>
  <symbol id="i-image" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.5"/><path d="M21 16l-5-5-6 6-3-3-4 4"/></symbol>
  <symbol id="i-video" viewBox="0 0 24 24"><rect x="2" y="5" width="15" height="14" rx="2"/><path d="M17 10l5-3v10l-5-3z"/></symbol>
  <symbol id="i-bolt" viewBox="0 0 24 24"><path d="M13 2L3 14h9l-1 8 10-12h-9l1-8z"/></symbol>
  <symbol id="i-chat" viewBox="0 0 24 24"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></symbol>
  <symbol id="i-mic" viewBox="0 0 24 24"><rect x="9" y="2" width="6" height="11" rx="3"/><path d="M5 10a7 7 0 0 0 14 0M12 17v5M8 22h8"/></symbol>
  <symbol id="i-text" viewBox="0 0 24 24"><path d="M4 7h16M4 12h12M4 17h9"/><circle cx="19" cy="17" r="2"/></symbol>
  <symbol id="i-music" viewBox="0 0 24 24"><path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/></symbol>
  <symbol id="i-film" viewBox="0 0 24 24"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="M7 4v16M17 4v16M2 12h20"/></symbol>
  <symbol id="i-flame" viewBox="0 0 24 24"><path d="M12 2c1 4-2 6-2 10a4 4 0 1 0 8 0c0-3-2-5-2-8 2 2 5 4 5 9a9 9 0 1 1-18 0c0-4 3-7 9-11z"/></symbol>
  <symbol id="i-cube" viewBox="0 0 24 24"><path d="M12 2.8L20.5 7.5v9L12 21.2 3.5 16.5v-9L12 2.8z"/><path d="M12 12l8.5-4.5M12 12v9.2M12 12L3.5 7.5"/></symbol>
  <symbol id="i-search" viewBox="0 0 24 24"><circle cx="11" cy="11" r="7"/><path d="M20 20l-3.6-3.6"/></symbol>
  <symbol id="i-bot" viewBox="0 0 24 24"><rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 4v4M2 13v3M22 13v3M9 13v1.5M15 13v1.5"/></symbol>
  <symbol id="i-eraser" viewBox="0 0 24 24"><path d="M20 20H9l-5-5a2 2 0 0 1 0-2.8l9.2-9.2a2 2 0 0 1 2.8 0l5 5a2 2 0 0 1 0 2.8L12 20"/><path d="M6.5 10.5l7 7"/></symbol>
  <symbol id="i-refresh" viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/></symbol>
  <symbol id="i-external" viewBox="0 0 24 24"><path d="M14 3h7v7M10 14L21 3"/><path d="M21 14v5a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5"/></symbol>
  <symbol id="i-close" viewBox="0 0 24 24"><path d="M18 6L6 18M6 6l12 12"/></symbol>
  <symbol id="i-arrow" viewBox="0 0 24 24"><path d="M5 12h14M13 6l6 6-6 6"/></symbol>
  <symbol id="i-chev" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></symbol>
  <symbol id="i-play" viewBox="0 0 24 24"><path d="M7 4.5v15l12.5-7.5z" fill="currentColor" stroke="none"/></symbol>
  <symbol id="i-pause" viewBox="0 0 24 24"><rect x="6" y="4.5" width="4" height="15" rx="1" fill="currentColor" stroke="none"/><rect x="14" y="4.5" width="4" height="15" rx="1" fill="currentColor" stroke="none"/></symbol>
  <symbol id="i-send" viewBox="0 0 24 24"><path d="M22 2L11 13"/><path d="M22 2l-7 20-4-9-9-4z"/></symbol>
  <symbol id="i-cloud" viewBox="0 0 24 24"><path d="M17.5 19a4.5 4.5 0 1 0-1.4-8.8A6 6 0 0 0 4.6 12.6 3.5 3.5 0 0 0 6 19z"/></symbol>
  <symbol id="i-sliders" viewBox="0 0 24 24"><path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3M1 14h6M9 8h6M17 16h6"/></symbol>
  <symbol id="i-gauge" viewBox="0 0 24 24"><path d="M12 14l4-4"/><path d="M3.3 19a10 10 0 1 1 17.4 0"/></symbol>
  <symbol id="i-check" viewBox="0 0 24 24"><path d="M20 6L9 17l-5-5"/></symbol>
  <symbol id="i-alert" viewBox="0 0 24 24"><path d="M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></symbol>
  <symbol id="i-info" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 16v-4M12 8h.01"/></symbol>
  <symbol id="i-code" viewBox="0 0 24 24"><path d="M16 18l6-6-6-6M8 6l-6 6 6 6"/></symbol>
  <symbol id="i-copy" viewBox="0 0 24 24"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></symbol>
  <symbol id="i-doc" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M8 13h8M8 17h5"/></symbol>
</svg>

<header class="topbar">
  <button class="brand" id="brandHome" title="回到总览">
    <span class="brand-mark"><img src="/studio/brand/mark-128.png" width="28" height="28" alt=""><span class="brand-led"><i class="led" id="dot" data-s="idle"></i></span></span>
    <span class="brand-name">AI 创作中枢</span>
  </button>

  <nav class="tabs" id="tabs" role="tablist" aria-label="模块"></nav>

  <div class="tb-right">
    <button class="icon-btn" id="btnReload" title="刷新当前模块" aria-label="刷新当前模块" hidden><svg class="ico"><use href="#i-refresh"/></svg></button>
    <button class="icon-btn" id="btnPopout" title="在新标签页单独打开当前模块" aria-label="在新标签页打开当前模块" hidden><svg class="ico"><use href="#i-external"/></svg></button>
    <span class="tb-sep" id="tbSep" hidden></span>
    <div class="cu-group" id="cuGroup">
      <button class="cu-btn" id="cuTrigger" title="查看 Colab 算力余额与每小时消耗">
        <span class="cu-head"><span>算力</span><b data-bind="cu-bal-short">--</b></span>
        <span class="cu-bar"><span class="cu-bar-fill" data-bar="cu"></span></span>
      </button>
      <button class="cu-refresh" id="btnCuRefresh" data-cu-refresh title="实时刷新 Colab 算力余额" aria-label="实时刷新 Colab 算力余额"><svg class="ico"><use href="#i-refresh"/></svg></button>
    </div>
    <div class="res-group">
      <button class="tb-meter" id="resTrigger" aria-expanded="false" aria-controls="resDrawer" title="算力与切换策略">
        <span class="mm vram-m"><span class="mm-head"><span>VRAM</span><b data-bind="vram-short">--</b></span><span class="mm-track"><span class="mm-fill" data-bar="vram"></span></span></span>
        <span class="mm ram-m"><span class="mm-head"><span>RAM</span><b data-bind="ram-short">--</b></span><span class="mm-track"><span class="mm-fill" data-bar="ram"></span></span></span>
      </button>
      <button class="res-free" id="btnQuickFree" data-free title="立即释放空闲显存" aria-label="立即释放空闲显存"><svg class="ico"><use href="#i-eraser"/></svg></button>
    </div>
    <button class="drive-btn" id="btnDriveApp" title="云盘文件管理（Google Drive）" aria-label="云盘文件管理"><svg class="ico"><use href="#i-cloud"/></svg><i class="led" id="driveLed" data-s="off"></i></button>
    <button class="cmd-btn" id="btnCmd" title="搜索模块与操作"><svg class="ico"><use href="#i-search"/></svg><span class="cmd-label">搜索与命令</span><kbd data-kbd="cmdk">⌘K</kbd></button>
    <button class="ai-btn" id="btnAiHandoff" title="把工作站交给任意 AI Agent 操作"><svg class="ico"><use href="#i-bot"/></svg><span class="ai-label">AI 接管</span></button>
  </div>
</header>

<main class="stage" id="stage">
  <section id="pane-home" class="home-pane" aria-label="控制台总览">
    <div class="home-wrap">
      <header class="deck reveal" style="--i:0">
        <div class="deck-id">
          <img class="deck-logo" src="/studio/brand/mark-128.png" width="64" height="64" alt="">
          <div>
          <div class="eyebrow"><span>云端工作站</span><span class="chip" id="heroGpu">RTX PRO 6000 · 96GB</span><span class="chip chip-sub" id="heroUptime" hidden>已在线 --</span></div>
          <h1>AI 创作中枢</h1>
          <p class="deck-status" id="deckStatus">正在连接工作站…</p>
          </div>
        </div>
        <div class="deck-right">
          <div class="meters">
            <div class="meter">
              <div class="meter-k"><span>显存 VRAM</span><span data-bind="vram-pct">--%</span></div>
              <div class="meter-v" data-bind="vram-long">-- <small>GB</small></div>
              <div class="ladder" data-ladder="vram"><div class="ladder-fill"></div><i class="ladder-mark" data-mark="vram" title="自动清理阈值" hidden></i></div>
            </div>
            <div class="meter">
              <div class="meter-k"><span>内存 RAM</span><span data-bind="ram-pct">--%</span></div>
              <div class="meter-v" data-bind="ram-long">-- <small>GB</small></div>
              <div class="ladder" data-ladder="ram"><div class="ladder-fill"></div></div>
            </div>
            <div class="meter">
              <div class="meter-k"><span>GPU 负载</span><span data-bind="gpu-temp">--°C</span></div>
              <div class="meter-v" data-bind="gpu-util">--<small>%</small></div>
              <div class="ladder" data-ladder="gpu"><div class="ladder-fill"></div></div>
            </div>
            <div class="meter meter-cu" id="heroCuCard">
              <div class="meter-k">
                <span class="meter-k-l"><span>Colab 算力</span><button class="mini-ref" data-cu-refresh title="立即向 Google 实时查询最新算力余额" aria-label="刷新算力余额"><svg class="ico"><use href="#i-refresh"/></svg></button></span>
                <span data-bind="cu-rate-short">--/h</span>
              </div>
              <div class="meter-v" data-bind="cu-bal-hero">--<small>CU</small></div>
              <div class="ladder" data-ladder="cu"><div class="ladder-fill"></div></div>
              <div class="meter-sub"><span data-bind="cu-hero-total">等待同步…</span><button id="btnHeroCuEdit" type="button">设总额</button></div>
            </div>
          </div>
          <div class="policy-line">
            <svg class="ico"><use href="#i-sliders"/></svg>
            <span id="policyText">切换策略加载中…</span>
            <button class="link-btn" id="heroPolicyBtn">调整</button>
          </div>
        </div>
      </header>

      <div class="home-grid">
        <section aria-labelledby="rackTitle" class="reveal" style="--i:1">
          <div class="sec-head">
            <h2 id="rackTitle">模块</h2>
            <span class="sec-meta" id="rackMeta"></span>
          </div>
          <div class="rack" id="rack"></div>
        </section>

        <aside class="side reveal" style="--i:2">
          <section class="assets" aria-labelledby="assetsTitle">
            <div class="assets-head">
              <h2 id="assetsTitle">云端直传</h2>
              <div class="seg" role="group" aria-label="成品类型">
                <button data-asset-tab="image" aria-pressed="true">图像<span class="n" id="nImg"></span></button>
                <button data-asset-tab="tts" aria-pressed="false">配音<span class="n" id="nTts"></span></button>
              </div>
            </div>
            <div class="assets-body">
              <p class="assets-lede" id="assetsLede">选一张最近生成的图，不用下载，直接送去当视频首帧。</p>
              <div id="assetsView"></div>
              <div class="asset-meta" id="assetMeta" hidden><b id="assetName"></b><span id="assetInfo"></span></div>
              <div class="asset-actions" id="assetActions">
                <button class="btn btn-primary" id="pipeTela"><svg class="ico"><use href="#i-bolt"/></svg><span>送到 Tela</span></button>
                <button class="btn" id="pipeVideo"><svg class="ico"><use href="#i-video"/></svg><span>送到 H3</span></button>
              </div>
            </div>
          </section>
          <section class="tips" aria-label="快捷键">
            <h3>快捷键</h3>
            <div class="tip"><span>搜索模块与操作</span><span><kbd data-kbd="cmdk">⌘K</kbd></span></div>
            <div class="tip"><span>直达模块 / 回到总览</span><span><kbd data-kbd="alt">⌥</kbd><kbd>1–9</kbd><kbd>0</kbd></span></div>
            <div class="tip"><span>立即释放空闲显存</span><span><kbd data-kbd="alt">⌥</kbd><kbd>F</kbd></span></div>
          </section>
        </aside>
      </div>

      <details class="api reveal" style="--i:3">
        <summary>
          <span class="sum-l"><svg class="ico"><use href="#i-code"/></svg><span>开发者与 AI Agent 接口</span><small>点击路径即可复制完整地址</small></span>
          <svg class="ico chev"><use href="#i-chev"/></svg>
        </summary>
        <dl class="api-rows" id="apiRows"></dl>
      </details>
    </div>
  </section>

  <div class="veil" id="veil" hidden>
    <div class="veil-card" role="status" aria-live="polite">
      <div class="veil-ico"><svg class="ico"><use id="veilIcon" href="#i-image"/></svg><i class="led" id="veilLed"></i></div>
      <div>
        <div class="veil-title" id="veilTitle"></div>
        <div class="veil-model" id="veilModel"></div>
      </div>
      <p class="veil-sub" id="veilSub"></p>
      <div class="veil-bar" id="veilBar"><i></i></div>
      <div class="veil-actions" id="veilActions">
        <button class="btn btn-sm" id="veilRetry"><svg class="ico"><use href="#i-refresh"/></svg>重新加载</button>
        <button class="btn btn-sm btn-quiet" id="veilPanel"><svg class="ico"><use href="#i-gauge"/></svg>查看引擎状态</button>
        <button class="btn btn-sm btn-quiet" id="veilDismiss">仍然显示页面</button>
      </div>
    </div>
  </div>
</main>

<!-- 算力与切换策略抽屉 -->
<div class="scrim" id="scrim"></div>
<aside class="drawer" id="resDrawer" role="dialog" aria-modal="false" aria-labelledby="drawerTitle">
  <div class="drawer-head">
    <div>
      <h2 id="drawerTitle">算力与切换策略</h2>
      <p id="popGpuMini">RTX PRO 6000</p>
    </div>
    <button class="icon-btn" id="btnCloseDrawer" aria-label="关闭"><svg class="ico"><use href="#i-close"/></svg></button>
  </div>
  <div class="drawer-body">
    <section class="d-sec" id="cuDrawerSec">
      <div class="cu-head-row">
        <h3 class="d-title">Colab 算力余额<span id="cuSyncAge">等待同步</span></h3>
        <button class="btn btn-sm btn-quiet" id="btnDrawerCuRefresh" data-cu-refresh><svg class="ico"><use href="#i-refresh"/></svg>刷新</button>
      </div>
      <div class="cu-grid">
        <div class="cu-stat">
          <div class="cu-stat-k"><span>总算力</span><button class="cu-edit-btn" id="btnCuEditTotal" type="button">编辑</button></div>
          <div class="cu-stat-v" id="cuTotalVal">--</div>
          <div class="cu-stat-sub" id="cuTotalSub">可自定义总额</div>
        </div>
        <div class="cu-stat hi">
          <div class="cu-stat-k"><span>剩余算力</span></div>
          <div class="cu-stat-v" id="cuRemainVal">--</div>
          <div class="cu-stat-sub" id="cuRemainSub">--</div>
        </div>
        <div class="cu-stat">
          <div class="cu-stat-k"><span>当前消耗</span></div>
          <div class="cu-stat-v" id="cuRateVal">--</div>
          <div class="cu-stat-sub" id="cuEstSub">--</div>
        </div>
      </div>
      <div class="cu-editor" id="cuTotalEditor" hidden>
        <input type="number" id="cuTotalInput" min="0" step="10" placeholder="输入总算力 (如 3500，填 0 清除)">
        <button class="btn btn-sm btn-primary" id="btnCuTotalSave" type="button">保存</button>
        <button class="btn btn-sm btn-quiet" id="btnCuTotalCancel" type="button">取消</button>
      </div>
      <div class="ladder" data-ladder="cu"><div class="ladder-fill"></div></div>
      <div class="cu-meta"><span id="cuBridgeState">检测同步桥…</span><span id="cuAssignText">--</span></div>
      <div class="cu-uptime">
        <span class="cu-up-k"><span>本次已在线</span><small id="cuBootTime"></small></span>
        <b class="cu-up-v" id="cuUptimeVal">--</b>
      </div>
    </section>

    <section class="d-sec">
      <h3 class="d-title">实时读数<span id="popIdleMini">--</span></h3>
      <div class="d-meters">
        <div class="d-meter"><span>显存</span><div class="ladder" data-ladder="vram"><div class="ladder-fill"></div><i class="ladder-mark" data-mark="vram" hidden></i></div><b data-bind="vram-long-plain">--</b></div>
        <div class="d-meter"><span>内存</span><div class="ladder" data-ladder="ram"><div class="ladder-fill"></div></div><b data-bind="ram-long-plain">--</b></div>
        <div class="d-meter"><span>GPU</span><div class="ladder" data-ladder="gpu"><div class="ladder-fill"></div></div><b data-bind="gpu-plain">--</b></div>
      </div>
    </section>

    <section class="d-sec">
      <h3 class="d-title">切换模块时自动清理</h3>
      <div class="seg wide" id="modeSeg" role="group" aria-label="清理时机">
        <button data-mode="off" title="96 GB 显存可同时保留多个模型，来回秒切">不清理</button>
        <button data-mode="threshold" title="显存占用达到阈值时才释放旧模型，兼顾速度与防爆显存">智能阈值</button>
        <button data-mode="always" title="每次切换模块都卸载上一个模块">每次都清</button>
      </div>
      <div class="range-box" id="threshBox">
        <div class="range-head"><span>显存占用超过这个比例才清理</span><b id="threshVal">65%</b></div>
        <input type="range" id="threshRange" min="40" max="90" step="5" value="65" aria-label="显存清理阈值">
      </div>
      <div class="toggles">
        <label class="toggle">
          <span><b>清理显存（VRAM）</b><small>卸载上一个模块的模型权重，给新模块腾出显卡</small></span>
          <span class="switch"><input type="checkbox" id="chkClearVram" checked><span class="slider"></span></span>
        </label>
        <label class="toggle">
          <span><b>清理内存缓存（RAM）</b><small>一并清空 ComfyUI 内存缓存。关闭则保留热缓存，切回来更快</small></span>
          <span class="switch"><input type="checkbox" id="chkClearRam"><span class="slider"></span></span>
        </label>
      </div>
    </section>

    <section class="d-sec">
      <h3 class="d-title">各引擎显存驻留<span id="popTempMini">--</span></h3>
      <div class="engines" id="backendList"></div>
    </section>

    <section class="d-sec">
      <h3 class="d-title">空闲自动停机</h3>
      <div class="seg wide four" id="autoStopSeg" role="group" aria-label="空闲自动停机">
        <button data-min="0" title="常驻在线，不自动停机">常驻</button>
        <button data-min="60" title="空闲满 1 小时，先备份再停机">1 小时</button>
        <button data-min="120" title="空闲满 2 小时，先备份再停机">2 小时</button>
        <button data-min="240" title="空闲满 4 小时，先备份再停机">4 小时</button>
      </div>
      <p class="d-note">空闲满设定时长后，先把数据备份到 Google Drive 再停机，防止忘关一直耗算力。</p>
    </section>
  </div>
  <div class="drawer-foot">
    <div class="foot-row">
      <button class="btn" id="btnFreeVramOnly" data-free><svg class="ico"><use href="#i-eraser"/></svg>清理显存</button>
      <button class="btn" id="btnFreeBoth" data-free><svg class="ico"><use href="#i-eraser"/></svg>清理显存和内存</button>
    </div>
    <div class="drive-row">
      <span><svg class="ico"><use href="#i-cloud"/></svg><span id="popDriveMini">检测云盘…</span></span>
      <span style="display:inline-flex;gap:6px;">
        <button class="btn btn-sm" id="btnOpenDrive">打开云盘</button>
        <button class="btn btn-sm btn-quiet" id="btnBackupDrive">备份到 Drive</button>
      </span>
    </div>
  </div>
</aside>

<!-- 命令面板 -->
<div class="overlay" id="cmdkBg" hidden>
  <div class="cmdk" role="dialog" aria-modal="true" aria-label="搜索模块与操作">
    <div class="cmdk-input">
      <svg class="ico"><use href="#i-search"/></svg>
      <input id="cmdkInput" type="text" placeholder="搜索模块或操作，例如：配音、清理、Tela…" autocomplete="off" spellcheck="false" role="combobox" aria-expanded="true" aria-controls="cmdkList">
      <kbd>Esc</kbd>
    </div>
    <div class="cmdk-list" id="cmdkList" role="listbox"></div>
    <div class="cmdk-foot">
      <span><kbd>↑</kbd><kbd>↓</kbd>选择</span>
      <span><kbd>↵</kbd>执行</span>
      <span><kbd data-kbd="alt">⌥</kbd><kbd>1–9</kbd>直达模块</span>
    </div>
  </div>
</div>

<!-- AI 接管 -->
<div class="overlay center" id="aiModalBg" hidden>
  <div class="modal" role="dialog" aria-modal="true" aria-labelledby="aiTitle">
    <div class="modal-head">
      <div>
        <h2 id="aiTitle">交给 AI Agent 操作</h2>
        <p>工作站自带公开的自描述协议（<code>/llms.txt</code>、<code>/openapi.json</code>、<code>/studio/api/skill.md</code>）和需要登录的实时清单（<code>/ai</code>）。把下面这段话发给任意 AI Agent，它就能调用全部 9 个引擎和云端直传。</p>
      </div>
      <button class="icon-btn" id="btnCloseAiModal" aria-label="关闭"><svg class="ico"><use href="#i-close"/></svg></button>
    </div>
    <div class="modal-links">
      <a class="btn btn-sm btn-quiet" href="/llms.txt" target="_blank" rel="noopener"><svg class="ico"><use href="#i-doc"/></svg>/llms.txt</a>
      <a class="btn btn-sm btn-quiet" href="/openapi.json" target="_blank" rel="noopener"><svg class="ico"><use href="#i-code"/></svg>/openapi.json</a>
      <a class="btn btn-sm btn-quiet" href="/studio/api/skill.md" target="_blank" rel="noopener"><svg class="ico"><use href="#i-doc"/></svg>/studio/api/skill.md</a>
      <a class="btn btn-sm btn-quiet" href="/ai" target="_blank" rel="noopener"><svg class="ico"><use href="#i-bolt"/></svg>/ai 实时清单</a>
    </div>
    <pre id="aiPromptBox"></pre>
    <div class="modal-foot">
      <button class="btn btn-primary" id="btnCopyAiPrompt"><svg class="ico"><use href="#i-copy"/></svg>复制这段指令</button>
    </div>
  </div>
</div>

<div class="toasts" id="toasts" aria-live="polite"></div>

<script>
(function(){
  "use strict";
  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const icon = (id, cls) => `<svg class="ico${cls ? " " + cls : ""}" aria-hidden="true"><use href="#${id}"/></svg>`;
  const IS_MAC = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || "");
  const ALT = IS_MAC ? "⌥" : "Alt+";
  $$('[data-kbd="cmdk"]').forEach((k) => { k.textContent = IS_MAC ? "⌘K" : "Ctrl K"; });
  $$('[data-kbd="alt"]').forEach((k) => { k.textContent = IS_MAC ? "⌥" : "Alt"; });

  // ── 模块清单（顶栏、模块列表、命令面板共用） ──
  const MODS = [
    { id: "image", key: "1", name: "图像", title: "图像创作", short: "Qwen Image 2.1", model: "Qwen Image 2.1 · 满血 BF16", icon: "i-image", url: "/apps/image/",
      desc: "文生图、1–10 图引用编辑、RGBA 透明底贴纸、中英海报排字", kw: "tuxiang shengtu image qwen 生图 改图 海报 透明" },
    { id: "video", key: "2", name: "视频", title: "视频创作", short: "MiniMax H3", model: "MiniMax H3 · ComfyUI", icon: "i-video", url: "/apps/video/",
      desc: "文生 / 首尾帧 / 9 图参考生 + 节点画布编排，Pika 6 步与 8 步 Turbo + SageAttention 2.2", kw: "shipin video h3 minimax comfyui pika 参考生 首尾帧 画布 canvas" },
    { id: "tela", key: "3", name: "Tela", title: "极速视频", short: "Tela INT8", model: "Tela v0.5.25 · 共享 INT8", icon: "i-bolt", url: "/apps/tela/",
      desc: "与 ComfyUI 共用 INT8 双权重，文生 / 首尾帧 / 多图锁人物极速出片", kw: "tela jisu shipin 极速 出片 int8" },
    { id: "llm", key: "4", name: "对话", title: "旗舰对话", short: "Qwen4 35B", model: "Qwen4 35B-A3B · 无审查 · 131K", icon: "i-chat", url: "/apps/llm/",
      desc: "多模态识图、对话云端存档，回复可一键送往生图 / Tela / 配音", kw: "duihua chat llm qwen4 对话 分镜 脚本 识图" },
    { id: "tts", key: "5", name: "配音", title: "语音创作", short: "TTS 工作台", model: "直接配音 + 5 引擎克隆", icon: "i-mic", url: "/apps/tts/",
      desc: "20+ 音色免参考配音、多人播客附 SRT，F5 / IndexTTS-2 / VoxCPM2 / Qwen3-TTS / VibeVoice", kw: "peiyin tts voice 配音 克隆 播客 声音" },
    { id: "asr", key: "6", name: "转录", title: "语音转录", short: "WhisperX", model: "WhisperX large-v3", icon: "i-text", url: "/apps/asr/",
      desc: "多文件批量转录、字幕同步高亮，导出 SRT / TXT / JSON，可送往对话润色或配音", kw: "zhuanlu asr whisper 转录 字幕 srt 听写" },
    { id: "audio", key: "7", name: "音乐", title: "音频工坊", short: "Audio Pro", model: "ACE-Step 1.5 · MMAudio · Demucs v4", icon: "i-music", url: "/apps/audio/",
      desc: "8 步出整首 BGM、按视频画面自动拟音、四轨人声分离", kw: "yinyue music audio 作曲 拟音 音效 分离 bgm" },
    { id: "post", key: "8", name: "后期", title: "视频后期", short: "Post-Pro", model: "SeedVR2 · RIFE · LatentSync · BiRefNet", icon: "i-film", url: "/apps/post/",
      desc: "扩散超分到 4K、补帧到 60fps、唇形同步与单图口播、逐帧抠像", kw: "houqi post 超分 补帧 对口型 抠像 4k 60fps" },
    { id: "lora", key: "9", name: "炼丹", title: "LoRA 炼丹", short: "Qwen 2.1 LoRA", model: "Qwen-Image 2.1 BF16 单卡微调", icon: "i-flame", url: "/apps/lora/",
      desc: "训练人物 / 商品 / 画风 LoRA，Qwen4 自动打标，训完自动入库并备份", kw: "liandan lora 训练 微调 打标" },
    { id: "render", key: "r", name: "3D渲染", title: "3D 渲染", short: "Render Studio", model: "Blender 5.2.1 OptiX · Three.js · NVENC", icon: "i-cube", url: "/apps/render/",
      desc: "上传本地 .blend / .zip，RTX PRO 6000 Cycles OptiX 渲染、Three.js 4K WebGL2 与 NVENC 视频编码", kw: "render 3d blender optix cycles eevee three threejs webgl ffmpeg nvenc xuanran 渲染 建模" },
    { id: "drive", key: "d", name: "云盘", title: "云盘管理", short: "Google Drive", model: "个人文件读写 · 系统目录只读保护", icon: "i-cloud", url: "/apps/drive/",
      desc: "浏览、拖拽上传、在线预览、下载与整理你的 Google Drive；工坊系统模型与备份自动收拢至只读保护区", kw: "drive cloud yunpan wangpan 云盘 网盘 上传 下载 备份" },
  ];
  const MOD = {}; MODS.forEach((m) => { MOD[m.id] = m; });
  const RACK = [
    { no: "01", title: "文本", sub: "写脚本与分镜", mods: ["llm"] },
    { no: "02", title: "画面", sub: "生图、出片与 3D 渲染", mods: ["image", "video", "tela", "render"] },
    { no: "03", title: "声音", sub: "配音、转录与配乐", mods: ["tts", "asr", "audio"] },
    { no: "04", title: "精修与云盘", sub: "后期升维、模型训练与 Google Drive", mods: ["post", "lora", "drive"] },
  ];
  const TAB_GROUPS = [["image", "video", "tela", "render"], ["llm"], ["tts", "asr", "audio"], ["post", "lora"]];
  const APPS = { home: { url: null, label: "控制台总览" } };
  MODS.forEach((m) => { APPS[m.id] = { url: m.url, label: m.title + " · " + m.short }; });
  const KEYMAP = { "0": "home" }; MODS.forEach((m) => { KEYMAP[m.key] = m.id; });

  // ── 渲染顶栏、模块列表、子应用 iframe、接口速查 ──
  const tabsEl = $("#tabs");
  let tabsHtml = `<button class="tab" role="tab" data-app="home" title="控制台总览（${ALT}0）"><span class="tab-ico">${icon("i-home")}</span><span class="tab-label">总览</span></button>`;
  TAB_GROUPS.forEach((g) => {
    tabsHtml += '<span class="tab-sep" aria-hidden="true"></span>';
    g.forEach((id) => {
      const m = MOD[id];
      tabsHtml += `<button class="tab" role="tab" data-app="${id}" title="${esc(m.title + " · " + m.model)}（${ALT}${m.key}）"><span class="tab-ico">${icon(m.icon)}<i class="led" data-led="${id}"></i></span><span class="tab-label">${esc(m.name)}</span></button>`;
    });
  });
  tabsEl.innerHTML = tabsHtml;

  $("#rack").innerHTML = RACK.map((g) => `
    <div class="rack-group">
      <div class="rack-label"><span class="rack-no">${g.no}</span><span class="rack-title">${g.title}</span><span class="rack-sub">${g.sub}</span></div>
      <div class="units">${g.mods.map((id) => { const m = MOD[id]; return `
        <button class="unit" data-open="${id}">
          <span class="unit-ico">${icon(m.icon)}<i class="led" data-led="${id}"></i></span>
          <span class="unit-main">
            <span class="unit-name"><span>${esc(m.title)}</span><span class="unit-model">${esc(m.model)}</span></span>
            <span class="unit-desc">${esc(m.desc)}</span>
          </span>
          <span class="unit-state" id="ms-${id}">检测中</span>
          <kbd class="unit-key">${ALT}${m.key}</kbd>
          ${icon("i-arrow", "unit-go")}
        </button>`; }).join("")}</div>
    </div>`).join("");
  $("#rackMeta").innerHTML = `按 <kbd>${IS_MAC ? "⌥" : "Alt"}</kbd> + 数字直达`;

  const stage = $("#stage");
  const veilEl = $("#veil");
  const frameState = {}, framePending = {}, frameStart = {}, veilDismissed = {};
  MODS.forEach((m) => {
    const f = document.createElement("iframe");
    f.id = "frame-" + m.id;
    f.className = "frame";
    f.title = m.title + " · " + m.model;
    f.setAttribute("allow", "clipboard-read; clipboard-write; microphone; camera; autoplay; fullscreen");
    f.addEventListener("load", () => {
      if (!frameState[m.id] || !f.getAttribute("src")) return;
      frameState[m.id] = "ready";
      (framePending[m.id] || []).splice(0).forEach((fn) => { try { fn(); } catch (e) {} });
      updateVeil();
    });
    stage.insertBefore(f, veilEl);
  });

  const API_ROWS = [
    ["AI 发现", ["GET /llms.txt", "GET /openapi.json", "GET /studio/api/skill.md", "GET /ai"], "丢给任意 AI，自动理解全站协议和实时资产、音色清单"],
    ["全站调度", ["GET /studio/api/status", "GET /studio/api/compute-usage", "POST /studio/api/compute-usage/refresh", "POST /studio/api/free", "POST /studio/api/backup-data"], "查询 9 个模块状态、实时 Colab 算力余额、分别清理显存 / 内存与云盘备份"],
    ["云端直传", ["GET /studio/api/assets", "POST /studio/api/pipe/image-to-video", "POST /studio/api/pipe/tts-to-video"], "不下载，直接把图片或配音交给 Tela / MiniMax H3"],
    ["图像", ["POST /apps/image/api/generate", "GET /apps/image/api/status"], "Qwen Image 2.1 文生图、编辑与下载"],
    ["视频", ["POST /apps/video/api/generate", "GET /apps/video/api/job"], "MiniMax H3 文生 / 图生 / 参考生（共享 INT8）"],
    ["Tela", ["POST /apps/tela/api/generate", "GET /apps/tela/api/job"], "Tela v0.5.25 高规格 INT8 极速出片与热常驻"],
    ["对话", ["POST /apps/llm/v1/chat/completions", "GET /apps/llm/api/chats"], "OpenAI 协议，可用 Bearer 直连，支持识图与云端存档"],
    ["配音", ["POST /studio/api/tts/direct", "POST /studio/api/tts/dialogue", "POST /apps/tts/api/generate"], "免参考直接配音、多人播客，以及 5 个克隆引擎"],
    ["转录", ["POST /apps/asr/transcribe", "POST /apps/asr/unload"], "WhisperX large-v3 语音转录，支持词级时间戳与 SRT / JSON 导出"],
    ["音乐", ["POST /apps/audio/api/music", "POST /apps/audio/api/foley", "POST /apps/audio/api/separate", "POST /apps/audio/api/send-to-tts"], "ACE-Step 1.5 作曲、MMAudio 视频拟音、Demucs 四轨分离"],
    ["后期", ["POST /apps/post/api/upscale", "POST /apps/post/api/interpolate", "POST /apps/post/api/lipsync", "POST /apps/post/api/matting"], "SeedVR2 / ESRGAN 超分、RIFE 60fps、LatentSync 1.6、BiRefNet 抠像"],
    ["炼丹", ["POST /apps/lora/api/datasets", "POST /apps/lora/api/auto-caption", "POST /apps/lora/api/train"], "Qwen-Image 2.1 BF16 LoRA / LoKr / OFT 微调与自动入库"],
    ["3D 渲染", ["GET /apps/render/api/env", "POST /apps/render/api/upload", "POST /apps/render/api/jobs/blender", "POST /apps/render/api/jobs/three", "POST /apps/render/api/jobs/ffmpeg", "GET /apps/render/api/zip"], "Blender 5.2.1 Cycles OptiX、Three.js 4K WebGL2 GPU 与 FFmpeg NVENC 远程渲染（附 RENDER_ENV.md）"],
    ["云盘", ["GET /apps/drive/api/list", "POST /apps/drive/api/upload", "GET /apps/drive/api/download", "POST /apps/drive/api/mkdir", "DELETE /apps/drive/api/item"], "Google Drive 个人区文件管理（上传/下载/预览/删除），6 个工坊系统目录强制只读保护"],
  ];
  $("#apiRows").innerHTML = API_ROWS.map(([k, codes, note]) => `
    <div class="api-row"><dt>${esc(k)}</dt><dd>
      <div class="api-codes">${codes.map((c) => `<button class="code" data-copy="${esc(c.split(" ").pop())}" title="复制完整地址">${esc(c)}</button>`).join("")}</div>
      <div class="api-note">${esc(note)}</div>
    </dd></div>`).join("");

  // ── 提示 ──
  const TOAST_ICON = { ok: "i-check", warn: "i-alert", err: "i-alert", "": "i-info" };
  function showToast(msg, kind) {
    kind = kind || "";
    const box = $("#toasts");
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.setAttribute("role", kind === "err" ? "alert" : "status");
    el.innerHTML = icon(TOAST_ICON[kind] || "i-info") + "<span></span>";
    el.querySelector("span").textContent = msg;
    box.appendChild(el);
    while (box.children.length > 3) box.firstElementChild.remove();
    requestAnimationFrame(() => requestAnimationFrame(() => el.classList.add("show")));
    setTimeout(() => { el.classList.remove("show"); setTimeout(() => el.remove(), 300); }, kind === "err" ? 6000 : 3800);
  }

  async function copyText(text) {
    try { await navigator.clipboard.writeText(text); return true; } catch (e) {}
    try {
      const ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      const ok = document.execCommand("copy"); ta.remove(); return ok;
    } catch (e) { return false; }
  }

  // ── 状态 ──
  const hashKey = (location.hash || "").replace(/^#/, "");
  let activeApp = APPS[hashKey] ? hashKey : "home";
  try {
    if (!APPS[hashKey]) {
      const saved = localStorage.getItem("studio_last_app");
      if (saved && APPS[saved]) activeApp = saved;
    }
  } catch (e) {}
  let lastTotalVramG = 95.6;
  let modState = {};
  let connOk = true, failCount = 0, serverOffset = 0, lastStatus = null;

  // ── 切换模块时的清理策略 ──
  const policy = { switch_mode: "threshold", vram_threshold_pct: 65, clear_vram: true, clear_ram: false, auto_stop_minutes: 0 };
  let lastPolicyEdit = 0;
  try {
    const raw = localStorage.getItem("studio_mem_policy_v2");
    if (raw) Object.assign(policy, JSON.parse(raw));
  } catch (e) {}

  function savePolicy(syncServer) {
    lastPolicyEdit = Date.now();
    try { localStorage.setItem("studio_mem_policy_v2", JSON.stringify(policy)); } catch (e) {}
    renderPolicyUI();
    if (syncServer !== false) {
      fetch("/studio/api/settings", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(policy) }).catch(() => {});
    }
  }
  function adoptServerPolicy(d) {
    if (!d || !d.switch_mode || Date.now() - lastPolicyEdit < 8000) return;
    const keys = ["switch_mode", "vram_threshold_pct", "clear_vram", "clear_ram", "auto_stop_minutes"];
    if (keys.every((k) => policy[k] === d[k])) return;
    keys.forEach((k) => { if (k in d) policy[k] = d[k]; });
    try { localStorage.setItem("studio_mem_policy_v2", JSON.stringify(policy)); } catch (e) {}
    renderPolicyUI();
  }
  function scopeText() {
    if (policy.clear_vram && policy.clear_ram) return "显存和内存缓存";
    if (policy.clear_vram) return "显存";
    if (policy.clear_ram) return "内存缓存";
    return "";
  }
  function policySummary() {
    const scope = scopeText();
    if (policy.switch_mode === "off" || !scope) return "切换模块时不自动清理，96 GB 显存可同时驻留多个模型，来回秒切。";
    if (policy.switch_mode === "threshold") {
      const g = Math.round(lastTotalVramG * policy.vram_threshold_pct / 100);
      return `切换模块时，显存超过 ${policy.vram_threshold_pct}%（约 ${g} GB）才自动清理${scope}` + (policy.clear_ram ? "。" : "，保留内存热缓存。");
    }
    return `每次切换模块都自动清理${scope}。`;
  }
  function renderPolicyUI() {
    $$("#modeSeg button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.mode === policy.switch_mode)));
    $("#threshBox").hidden = policy.switch_mode !== "threshold";
    $("#threshRange").value = policy.vram_threshold_pct;
    const g = Math.round(lastTotalVramG * policy.vram_threshold_pct / 100);
    $("#threshVal").textContent = policy.vram_threshold_pct + "% · 约 " + g + " GB";
    $("#chkClearVram").checked = !!policy.clear_vram;
    $("#chkClearRam").checked = !!policy.clear_ram;
    $$("#autoStopSeg button").forEach((b) => b.setAttribute("aria-pressed", String(Number(b.dataset.min) === Number(policy.auto_stop_minutes || 0))));
    $("#policyText").textContent = policySummary();
    const showMark = policy.switch_mode === "threshold" && (policy.clear_vram || policy.clear_ram);
    $$('[data-mark="vram"]').forEach((el) => { el.hidden = !showMark; el.style.left = policy.vram_threshold_pct + "%"; });
  }

  fetch("/studio/api/settings", { cache: "no-store" })
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => { if (d && d.switch_mode) { lastPolicyEdit = 0; adoptServerPolicy(d); } })
    .catch(() => {});

  $$("#modeSeg button").forEach((b) => b.addEventListener("click", () => { policy.switch_mode = b.dataset.mode; savePolicy(); }));
  $("#threshRange").addEventListener("input", (e) => { policy.vram_threshold_pct = Number(e.target.value); lastPolicyEdit = Date.now(); renderPolicyUI(); });
  $("#threshRange").addEventListener("change", () => savePolicy());
  $("#chkClearVram").addEventListener("change", (e) => { policy.clear_vram = e.target.checked; savePolicy(); });
  $("#chkClearRam").addEventListener("change", (e) => { policy.clear_ram = e.target.checked; savePolicy(); });
  $$("#autoStopSeg button").forEach((b) => b.addEventListener("click", () => {
    policy.auto_stop_minutes = Number(b.dataset.min || 0);
    savePolicy();
    showToast(policy.auto_stop_minutes ? ("空闲满 " + (policy.auto_stop_minutes / 60) + " 小时后会先备份再自动停机") : "已设为常驻在线，不会自动停机", "ok");
  }));

  // ── 算力抽屉 ──
  const drawer = $("#resDrawer"), scrim = $("#scrim"), resTrg = $("#resTrigger");
  function openDrawer() {
    drawer.classList.add("show"); scrim.classList.add("show");
    resTrg.setAttribute("aria-expanded", "true");
    pollStatus();
    setTimeout(() => $("#btnCloseDrawer").focus({ preventScroll: true }), 50);
  }
  function closeDrawer(restoreFocus) {
    if (!drawer.classList.contains("show")) return false;
    drawer.classList.remove("show"); scrim.classList.remove("show");
    resTrg.setAttribute("aria-expanded", "false");
    if (restoreFocus !== false) resTrg.focus({ preventScroll: true });
    return true;
  }
  resTrg.addEventListener("click", () => (drawer.classList.contains("show") ? closeDrawer() : openDrawer()));
  $("#cuTrigger").addEventListener("click", () => { openDrawer(); $("#cuDrawerSec").scrollIntoView({ behavior: "smooth", block: "nearest" }); });
  $("#btnHeroCuEdit").addEventListener("click", () => { openDrawer(); openCuTotalEditor(); });
  scrim.addEventListener("click", () => closeDrawer());
  $("#btnCloseDrawer").addEventListener("click", () => closeDrawer());
  $("#heroPolicyBtn").addEventListener("click", openDrawer);

  // ── Colab 算力余额实时刷新与总算力基准设置 ──
  let lastCompute = null, cuRefreshing = false, lastUptimeSec = null, lastBootAt = null;
  function fmtAge(sec) {
    if (sec === null || sec === undefined) return "等待同步";
    if (sec < 12) return "刚刚更新";
    if (sec < 60) return sec + " 秒前";
    const m = Math.floor(sec / 60);
    if (m < 60) return m + " 分钟前";
    return Math.floor(m / 60) + " 小时前";
  }
  function fmtUptime(sec, compact) {
    if (typeof sec !== "number" || !isFinite(sec) || sec < 0) return "--";
    const s = Math.floor(sec);
    if (s < 60) return compact ? "<1m" : (Math.max(1, s) + " 秒");
    const totalM = Math.floor(s / 60);
    if (totalM < 60) return compact ? (totalM + "m") : (totalM + " 分钟");
    const totalH = Math.floor(totalM / 60), m = totalM % 60;
    if (totalH < 24) return compact ? (totalH + "h " + m + "m") : (totalH + " 小时 " + m + " 分");
    const d = Math.floor(totalH / 24), h = totalH % 24;
    return compact ? (d + "d " + h + "h " + m + "m") : (d + " 天 " + h + " 小时 " + m + " 分");
  }
  function fmtBootAt(bootAt) {
    if (typeof bootAt !== "number" || !isFinite(bootAt) || bootAt <= 0) return "";
    const dt = new Date(bootAt * 1000);
    const now = new Date();
    const hm = String(dt.getHours()).padStart(2, "0") + ":" + String(dt.getMinutes()).padStart(2, "0");
    const sameDay = dt.getFullYear() === now.getFullYear() && dt.getMonth() === now.getMonth() && dt.getDate() === now.getDate();
    if (sameDay) return hm + " 开机";
    const yest = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1);
    if (dt.getFullYear() === yest.getFullYear() && dt.getMonth() === yest.getMonth() && dt.getDate() === yest.getDate()) {
      return "昨日 " + hm + " 开机";
    }
    return String(dt.getMonth() + 1).padStart(2, "0") + "-" + String(dt.getDate()).padStart(2, "0") + " " + hm + " 开机";
  }
  function renderUptime(upSec, bootAt) {
    if (typeof upSec === "number" && isFinite(upSec) && upSec >= 0) lastUptimeSec = upSec;
    if (typeof bootAt === "number" && isFinite(bootAt) && bootAt > 0) lastBootAt = bootAt;
    if (lastUptimeSec === null) return;
    const longTxt = fmtUptime(lastUptimeSec, false);
    const shortTxt = fmtUptime(lastUptimeSec, true);
    const bootTxt = fmtBootAt(lastBootAt);
    const upEl = $("#cuUptimeVal");
    if (upEl) upEl.textContent = longTxt;
    const btEl = $("#cuBootTime");
    if (btEl) btEl.textContent = bootTxt ? ("· " + bootTxt) : "";
    const heroUp = $("#heroUptime");
    if (heroUp) {
      heroUp.hidden = false;
      heroUp.textContent = "已在线 " + shortTxt;
      heroUp.title = "本次实例已在线 " + longTxt + (bootTxt ? ("（" + bootTxt + "）") : "");
    }
  }
  function fmtCuNum(v, digits) {
    if (typeof v !== "number" || !isFinite(v)) return "--";
    return v.toFixed(digits === undefined ? 2 : digits);
  }
  function setCuRefreshing(on) {
    cuRefreshing = on;
    $$("[data-cu-refresh]").forEach((b) => {
      b.disabled = on;
      const ico = b.querySelector(".ico");
      if (ico) ico.classList.toggle("spin", on);
    });
  }
  function renderCompute(cu) {
    if (!cu) return;
    lastCompute = cu;
    const has = !!cu.has_data && typeof cu.balance === "number";
    const bal = has ? cu.balance : null;
    const rate = has && typeof cu.rate_hourly === "number" ? cu.rate_hourly : null;
    const tot = typeof cu.total_cu === "number" && cu.total_cu > 0 ? cu.total_cu : null;
    const pct = typeof cu.remaining_pct === "number" ? cu.remaining_pct : (has ? 100 : 0);

    bind("cu-bal-short", has ? (fmtCuNum(bal, 0) + " CU") : "--", true);
    bind("cu-bal-hero", (has ? fmtCuNum(bal, 1) : "--") + "<small>CU</small>");
    bind("cu-rate-short", rate !== null ? (fmtCuNum(rate, 2) + "/h") : "--/h", true);
    bind("cu-total-short", tot ? ("/" + Math.round(tot)) : "", true);

    const barEl = $('[data-bar="cu"]');
    if (barEl) {
      barEl.style.transform = "scaleX(" + (Math.max(0, Math.min(100, pct)) / 100) + ")";
      barEl.classList.toggle("ok", pct >= 35);
      barEl.classList.toggle("danger", pct > 0 && pct < 15);
    }
    $$('[data-ladder="cu"]').forEach((el) => {
      el.querySelector(".ladder-fill").style.clipPath = "inset(0 " + (100 - Math.max(0, Math.min(100, pct))) + "% 0 0)";
      el.classList.toggle("warn", pct < 35 && pct >= 15);
      el.classList.toggle("danger", pct > 0 && pct < 15);
    });

    // 总览卡片底行
    const estTxt = typeof cu.estimated_hours === "number" ? (cu.estimated_hours >= 48 ? (Math.round(cu.estimated_hours / 24) + "天") : (cu.estimated_hours.toFixed(0) + "h")) : "";
    let heroTot = "等待同步…";
    if (tot) {
      const prefix = cu.total_source === "custom" ? "总 " : (cu.total_source === "peak" ? "峰值 " : "开机 ");
      heroTot = prefix + Math.round(tot) + (estTxt ? (" · 约" + estTxt) : "");
    } else if (has) {
      heroTot = estTxt ? ("预计 " + estTxt) : "已同步";
    }
    bind("cu-hero-total", heroTot, true);
    const heroEditBtn = $("#btnHeroCuEdit");
    if (heroEditBtn) heroEditBtn.textContent = cu.total_source === "custom" ? "改总额" : "设总额";

    // 抽屉三栏详情
    $("#cuSyncAge").textContent = has ? fmtAge(cu.age_seconds) : (cu.bridge_online ? "同步中…" : "尚未同步");
    $("#cuTotalVal").textContent = tot ? fmtCuNum(tot, 2) : "未设定";
    $("#cuTotalSub").textContent = cu.total_source === "custom"
      ? (typeof cu.used_cu === "number" ? ("已用 " + fmtCuNum(cu.used_cu, 2) + " CU") : "已自定义总额")
      : (cu.total_source === "peak" ? "历史最高观测值" : (cu.total_source === "session_start" ? "本次开机余额" : "点右上角编辑设定"));
    $("#cuRemainVal").textContent = has ? fmtCuNum(bal, 2) : "--";
    if (has && typeof cu.remaining_pct === "number") {
      $("#cuRemainSub").textContent = "剩余 " + cu.remaining_pct.toFixed(1) + "%";
    } else if (has && typeof cu.session_used_cu === "number") {
      $("#cuRemainSub").textContent = "本次已耗 " + fmtCuNum(cu.session_used_cu, 2);
    } else {
      $("#cuRemainSub").textContent = "单位: CU";
    }
    $("#cuRateVal").textContent = rate !== null ? (fmtCuNum(rate, 2) + "/h") : "--";
    if (typeof cu.estimated_hours === "number") {
      const days = Math.round(cu.estimated_hours / 24);
      $("#cuEstSub").textContent = "约 " + cu.estimated_hours.toFixed(0) + "h · " + days + "天";
    } else {
      $("#cuEstSub").textContent = rate === 0 ? "当前 0 消耗" : "--";
    }

    const bEl = $("#cuBridgeState");
    if (cu.bridge_online) {
      bEl.innerHTML = '<span class="online">● 实时桥在线</span> · 点刷新即时查 Google';
    } else {
      bEl.innerHTML = '<span class="offline">● 本地同步桥离线</span> · 显示缓存';
    }
    const sessNote = (has && typeof cu.session_used_cu === "number" && cu.session_used_cu > 0)
      ? (" · 本次已用 " + fmtCuNum(cu.session_used_cu, 2)) : "";
    $("#cuAssignText").textContent = has ? ((cu.assignments || 0) + " 个活跃实例" + sessNote) : "";
    if (typeof cu.uptime_seconds === "number") renderUptime(cu.uptime_seconds, cu.boot_at);

    const tipParts = [
      "总算力: " + (tot ? (fmtCuNum(tot, 2) + " CU" + (cu.total_source === "custom" ? "" : "（参考基准）")) : "未设定（点击编辑）"),
      "剩余算力: " + (has ? (fmtCuNum(bal, 2) + " CU") : "--"),
      "每小时消耗: " + (rate !== null ? (fmtCuNum(rate, 2) + " CU/hr") : "--"),
    ];
    if (typeof cu.estimated_hours === "number") tipParts.push("预计可用: " + cu.estimated_hours.toFixed(1) + " 小时");
    if (lastUptimeSec !== null) {
      const bt = fmtBootAt(lastBootAt);
      tipParts.push("已在线时长: " + fmtUptime(lastUptimeSec, false) + (bt ? ("（" + bt + "）") : ""));
    }
    tipParts.push("状态: " + (cu.bridge_online ? "实时桥在线" : "同步桥离线") + " · " + fmtAge(cu.age_seconds));
    $("#cuTrigger").title = tipParts.join("\n");
  }

  async function refreshComputeUsage(silent) {
    if (cuRefreshing) return;
    setCuRefreshing(true);
    try {
      const r = await fetch("/studio/api/compute-usage/refresh", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const d = await r.json();
      if (d && d.usage) renderCompute(d.usage);
      if (!silent) {
        if (d && d.refreshed && d.usage && d.usage.has_data) {
          const u = d.usage;
          const tStr = u.total_cu ? (" / 总 " + fmtCuNum(u.total_cu, 0)) : "";
          showToast("算力已实时刷新：剩余 " + fmtCuNum(u.balance, 2) + tStr + " CU · 消耗 " + fmtCuNum(u.rate_hourly, 2) + " CU/h", "ok");
        } else {
          showToast((d && d.reason) || "未能实时刷新，已显示最近一次数据", "warn");
        }
      }
    } catch (e) {
      if (!silent) showToast("算力刷新失败：" + e.message, "err");
    } finally {
      setCuRefreshing(false);
    }
  }
  $$("[data-cu-refresh]").forEach((b) => b.addEventListener("click", (e) => { e.stopPropagation(); refreshComputeUsage(false); }));

  function openCuTotalEditor() {
    const ed = $("#cuTotalEditor"), inp = $("#cuTotalInput");
    ed.hidden = false;
    const cur = (lastCompute && lastCompute.custom_total_cu > 0)
      ? lastCompute.custom_total_cu
      : (lastCompute && lastCompute.total_cu ? Math.ceil(lastCompute.total_cu / 100) * 100 : "");
    inp.value = cur;
    setTimeout(() => { inp.focus(); inp.select(); }, 40);
  }
  async function saveCuTotal() {
    const raw = $("#cuTotalInput").value.trim();
    const val = raw === "" ? 0 : Number(raw);
    if (!isFinite(val) || val < 0) { showToast("请输入有效的非负数字", "warn"); return; }
    try {
      const r = await fetch("/studio/api/settings", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ compute_total_cu: val }),
      });
      if (!r.ok) throw new Error("HTTP " + r.status);
      $("#cuTotalEditor").hidden = true;
      const u = await fetch("/studio/api/compute-usage", { cache: "no-store" }).then((x) => x.json());
      if (u && u.usage) renderCompute(u.usage);
      showToast(val > 0 ? ("已将总算力基准设为 " + fmtCuNum(val, 2) + " CU") : "已清除自定义总算力基准", "ok");
    } catch (e) {
      showToast("保存总算力失败：" + e.message, "err");
    }
  }
  $("#btnCuEditTotal").addEventListener("click", () => {
    const ed = $("#cuTotalEditor");
    if (ed.hidden) openCuTotalEditor(); else ed.hidden = true;
  });
  $("#btnCuTotalSave").addEventListener("click", saveCuTotal);
  $("#btnCuTotalCancel").addEventListener("click", () => { $("#cuTotalEditor").hidden = true; });
  $("#cuTotalInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); saveCuTotal(); }
    else if (e.key === "Escape") { e.preventDefault(); $("#cuTotalEditor").hidden = true; }
  });

  // ── AI 接管 ──
  const aiBg = $("#aiModalBg");
  let aiReturnFocus = null;
  function buildAiPromptText() {
    const base = location.origin;
    return [
      "你可以直接操作我的「AI 创作中枢 · RTX PRO 6000 九合一云端工作站」：",
      "入口地址：" + base,
      "",
      "1. 请先读取自描述接口文档（公开免密）：",
      "   - 总览指南：" + base + "/llms.txt",
      "   - OpenAPI 3.1：" + base + "/openapi.json",
      "   - Agent Skill：" + base + "/studio/api/skill.md",
      "2. 用 Basic Auth 读取实时状态、已有声音库与云端成品清单：",
      "   - GET " + base + "/ai",
      "3. 账号密码：请使用我发给你的 Basic Auth 账号/密码（Qwen4 `/apps/llm/v1` 另支持 Bearer Key）。",
      "4. 远程 3D 渲染（Blender 5.2.1 OptiX / Three.js 4K WebGL2 / FFmpeg NVENC）：先读 `GET " + base + "/apps/render/api/env` 获取完整环境说明（RENDER_ENV.md）与上传/渲染 API。",
      "",
      "十大引擎全齐：Qwen Image 2.1 生图/改图、MiniMax H3 & Tela 共享高规格 INT8 视频、3D 渲染工坊（Blender 5.2.1 OptiX + Three.js WebGL2 GPU + FFmpeg NVENC）、Qwen4-35B 多模态对话、直接配音/多人播客 + 5 引擎声音克隆、WhisperX large-v3 语音转录、Audio Pro、Post-Pro、以及原生 Qwen-Image 2.1 BF16 单卡 LoRA 炼丹！"
    ].join("\n");
  }
  function openAiModal() {
    aiReturnFocus = document.activeElement;
    $("#aiPromptBox").textContent = buildAiPromptText();
    aiBg.hidden = false;
    setTimeout(() => $("#btnCopyAiPrompt").focus({ preventScroll: true }), 30);
  }
  function closeAiModal() {
    if (aiBg.hidden) return false;
    aiBg.hidden = true;
    if (aiReturnFocus && aiReturnFocus.focus) aiReturnFocus.focus({ preventScroll: true });
    return true;
  }
  async function copyAiPrompt() {
    const ok = await copyText(buildAiPromptText());
    if (ok) { showToast("已复制 AI 接管指令，粘贴给任意 AI Agent 即可", "ok"); closeAiModal(); }
    else showToast("复制失败，请手动选中文本复制", "warn");
  }
  $("#btnAiHandoff").addEventListener("click", openAiModal);
  $("#btnCloseAiModal").addEventListener("click", closeAiModal);
  aiBg.addEventListener("click", (e) => { if (e.target === aiBg) closeAiModal(); });
  $("#btnCopyAiPrompt").addEventListener("click", copyAiPrompt);

  $("#apiRows").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-copy]");
    if (!b) return;
    const url = location.origin + b.dataset.copy;
    showToast((await copyText(url)) ? ("已复制 " + url) : "复制失败", "ok");
  });

  // ── 云端成品与直传 ──
  let assets = { images: [], tts: [] };
  let assetTab = "image", selImg = null, selTts = null, assetSig = "";
  const player = new Audio();
  let playingId = null;
  player.addEventListener("ended", () => { playingId = null; paintPlay(); });

  function timeAgo(mtime) {
    if (!mtime) return "";
    const s = Math.max(0, Date.now() / 1000 + serverOffset - mtime);
    if (s < 60) return "刚刚";
    if (s < 3600) return Math.floor(s / 60) + " 分钟前";
    if (s < 86400) return Math.floor(s / 3600) + " 小时前";
    return Math.floor(s / 86400) + " 天前";
  }
  function fileStem(f) { return String(f || "").replace(/\.[a-z0-9]+$/i, ""); }

  async function refreshAssets() {
    try {
      const r = await fetch("/studio/api/assets", { cache: "no-store" });
      if (!r.ok) return;
      assets = await r.json();
      renderAssets();
    } catch (e) {}
  }
  function paintPlay() {
    $$(".voice").forEach((row) => {
      const on = row.dataset.id === playingId && !player.paused;
      const btn = row.querySelector(".play");
      btn.classList.toggle("on", on);
      btn.innerHTML = icon(on ? "i-pause" : "i-play");
      btn.setAttribute("aria-label", on ? "暂停" : "试听");
    });
  }
  function renderAssets() {
    const imgs = (assets.images || []).slice(0, 6);
    const tts = (assets.tts || []).slice(0, 5);
    if (!imgs.some((x) => x.file === selImg)) selImg = imgs[0] ? imgs[0].file : null;
    if (!tts.some((x) => x.task_id === selTts)) selTts = tts[0] ? tts[0].task_id : null;
    $("#nImg").textContent = (assets.images || []).length || "";
    $("#nTts").textContent = (assets.tts || []).length || "";
    $$("[data-asset-tab]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.assetTab === assetTab)));
    const view = $("#assetsView");
    const sig = assetTab + "|" + imgs.map((x) => x.file).join(",") + "|" + tts.map((x) => x.task_id).join(",");
    if (sig !== assetSig) {
      assetSig = sig;
      if (assetTab === "image") {
        view.innerHTML = imgs.length
          ? `<div class="thumbs">${imgs.map((x) => `<button class="thumb" data-file="${esc(x.file)}" aria-pressed="false" title="${esc(x.file)}"><img src="${esc(x.url)}" alt="${esc(fileStem(x.file))}" loading="lazy" decoding="async"></button>`).join("")}</div>`
          : `<div class="empty"><p>还没有图像成品。在图像创作里生成后会出现在这里，可以直接送去做视频首帧。</p><button class="btn btn-sm" data-open="image">${icon("i-image")}打开图像创作</button></div>`;
        $$(".thumb img", view).forEach((im) => { const done = () => im.classList.add("ld"); if (im.complete) done(); else { im.addEventListener("load", done, { once: true }); im.addEventListener("error", done, { once: true }); } });
      } else {
        view.innerHTML = tts.length
          ? `<div class="voices" role="radiogroup" aria-label="最近配音">${tts.map((x) => `<div class="voice" role="radio" tabindex="0" data-id="${esc(x.task_id)}" aria-checked="false"><button class="play" data-play="${esc(x.task_id)}" aria-label="试听">${icon("i-play")}</button><span class="voice-main"><span class="voice-name">${esc(x.voice_name || x.task_id)}</span><span class="voice-text">${esc((x.text_preview || "").replace(/\s+/g, " "))}</span></span><span class="voice-dur">${x.duration_s ? Number(x.duration_s).toFixed(1) + "s" : ""}</span></div>`).join("")}</div>`
          : `<div class="empty"><p>还没有配音成品。在语音创作里合成后会出现在这里，可以直接送去当视频音轨。</p><button class="btn btn-sm" data-open="tts">${icon("i-mic")}打开语音创作</button></div>`;
        paintPlay();
      }
    }
    const isImg = assetTab === "image";
    $("#assetsLede").textContent = isImg ? "选一张最近生成的图，不用下载，直接送去当视频首帧。" : "选一条最近的配音，不用下载，直接送去当视频音轨。";
    $$(".thumb", view).forEach((t) => t.setAttribute("aria-pressed", String(t.dataset.file === selImg)));
    $$(".voice", view).forEach((v) => v.setAttribute("aria-checked", String(v.dataset.id === selTts)));
    const cur = isImg ? imgs.find((x) => x.file === selImg) : tts.find((x) => x.task_id === selTts);
    $("#assetMeta").hidden = !cur;
    if (cur) {
      if (isImg) {
        $("#assetName").textContent = fileStem(cur.file);
        $("#assetInfo").textContent = [cur.size_kb ? (cur.size_kb / 1024).toFixed(1) + " MB" : "", timeAgo(cur.mtime)].filter(Boolean).join(" · ");
      } else {
        const eng = String(cur.engine || "");
        $("#assetName").textContent = (cur.kind === "dialogue" ? "多人播客" : eng.indexOf("direct") === 0 ? "直接配音" : "克隆配音") + (cur.has_srt ? " · 附 SRT" : "");
        $("#assetInfo").textContent = timeAgo(cur.mtime);
      }
    }
    $("#assetActions").hidden = !cur;
    $("#pipeTela span").textContent = isImg ? "送到 Tela 首帧" : "送到 Tela 音轨";
    $("#pipeVideo span").textContent = isImg ? "送到 H3 首帧" : "送到 H3 音轨";
  }
  $$("[data-asset-tab]").forEach((b) => b.addEventListener("click", () => { assetTab = b.dataset.assetTab; renderAssets(); }));
  $("#assetsView").addEventListener("click", (e) => {
    const play = e.target.closest("[data-play]");
    if (play) {
      e.stopPropagation();
      const id = play.dataset.play;
      const item = (assets.tts || []).find((x) => x.task_id === id);
      if (!item || !item.url) return;
      if (playingId === id && !player.paused) { player.pause(); }
      else { if (playingId !== id) { player.src = item.url; playingId = id; } player.play().catch(() => showToast("无法播放这条配音", "warn")); }
      selTts = id; renderAssets();
      setTimeout(paintPlay, 60);
      return;
    }
    const thumb = e.target.closest(".thumb");
    if (thumb) { selImg = thumb.dataset.file; renderAssets(); return; }
    const voice = e.target.closest(".voice");
    if (voice) { selTts = voice.dataset.id; renderAssets(); }
  });
  $("#assetsView").addEventListener("keydown", (e) => {
    const voice = e.target.closest(".voice");
    if (voice && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); selTts = voice.dataset.id; renderAssets(); }
  });
  player.addEventListener("play", paintPlay);
  player.addEventListener("pause", paintPlay);

  async function runPipe(kind, target) {
    const isImg = kind === "image";
    const url = isImg ? "/studio/api/pipe/image-to-video" : "/studio/api/pipe/tts-to-video";
    const role = isImg ? "first_frame" : (target === "tela" ? "ref_audio" : "guide_audio");
    const body = { target, role };
    if (isImg && selImg) body.image_file = selImg;
    if (!isImg && selTts) body.task_id = selTts;
    const btns = [$("#pipeTela"), $("#pipeVideo")];
    btns.forEach((b) => { b.disabled = true; });
    try {
      const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.error || ("HTTP " + r.status));
      showToast("已直传到 " + APPS[target].label + ((d.upload && d.upload.name) ? "（" + d.upload.name + "）" : ""), "ok");
      switchApp(target, true);
      if (target === "tela") {
        ensureLoaded("tela", () => postToFrame("tela", { type: "studio-attach-media", role, upload: d.upload, preview_url: d.preview_url || "" }, 300));
      }
    } catch (e) {
      showToast("直传没有成功：" + e.message, "err");
    } finally {
      btns.forEach((b) => { b.disabled = false; });
    }
  }
  $("#pipeTela").addEventListener("click", () => runPipe(assetTab, "tela"));
  $("#pipeVideo").addEventListener("click", () => runPipe(assetTab, "video"));

  // ── Google Drive 备份与云盘直达 ──
  async function backupDrive() {
    if (lastStatus && !lastStatus.drive_mounted) {
      closeDrawer(false);
      switchApp("drive", true);
      showToast("Google Drive 尚未挂载，请按云盘页面提示完成一次终端授权", "warn");
      return;
    }
    const btn = $("#btnBackupDrive");
    btn.disabled = true;
    const old = btn.textContent;
    btn.textContent = "备份中…";
    try {
      const r = await fetch("/studio/api/backup-data", { method: "POST" });
      const d = await r.json();
      if (d.ok) showToast("已备份到 Drive：" + d.copied_files + " 个文件，" + d.copied_mb + " MB", "ok");
      else {
        showToast(d.error || "云盘未挂载，已为你打开云盘挂载指引", "warn");
        if (d.drive_mounted === false) { closeDrawer(false); switchApp("drive", true); }
      }
    } catch (e) { showToast("备份出错：" + e.message, "err"); }
    finally { btn.disabled = false; btn.textContent = old; }
  }
  $("#btnBackupDrive").addEventListener("click", backupDrive);
  $("#btnOpenDrive").addEventListener("click", () => { closeDrawer(false); switchApp("drive", true); });
  $("#btnDriveApp").addEventListener("click", () => switchApp("drive", true));

  // ── 子应用加载 ──
  function frameOf(app) { return document.getElementById("frame-" + app); }
  function postToFrame(app, msg, delay) {
    setTimeout(() => { const f = frameOf(app); if (f && f.contentWindow) f.contentWindow.postMessage(msg, location.origin); }, delay || 0);
  }
  function ensureLoaded(app, cb) {
    const m = MOD[app];
    if (!m) return;
    if (frameState[app] === "ready") { if (cb) cb(); return; }
    if (cb) (framePending[app] = framePending[app] || []).push(cb);
    if (!frameState[app]) {
      frameState[app] = "loading";
      frameStart[app] = Date.now();
      frameOf(app).src = m.url;
      setTimeout(updateVeil, 10500);
    }
  }
  function reloadFrame(app) {
    const m = MOD[app], f = frameOf(app);
    if (!m || !f) return;
    frameState[app] = "loading";
    frameStart[app] = Date.now();
    veilDismissed[app] = false;
    try { if (f.getAttribute("src")) f.contentWindow.location.reload(); else f.src = m.url; }
    catch (e) { f.src = m.url; }
    updateVeil();
    setTimeout(updateVeil, 10500);
  }
  function popout() {
    if (activeApp === "home" || !APPS[activeApp].url) return;
    window.open(APPS[activeApp].url, "_blank", "noopener");
  }
  function updateVeil() {
    if (activeApp === "home") { veilEl.hidden = true; return; }
    const m = MOD[activeApp];
    const st = modState[activeApp];
    const lost = !connOk;
    const offline = connOk && st && st.s === "off" && !veilDismissed[activeApp];
    const loading = frameState[activeApp] === "loading";
    if (!lost && !offline && !loading) { veilEl.hidden = true; return; }
    veilEl.hidden = false;
    $("#veilIcon").setAttribute("href", "#" + m.icon);
    $("#veilLed").dataset.s = lost ? "off" : (st ? st.s : "");
    $("#veilTitle").textContent = m.title;
    $("#veilModel").textContent = m.model;
    const slow = loading && Date.now() - (frameStart[activeApp] || 0) > 10000;
    let sub;
    if (lost) sub = "和工作站的连接中断了，恢复后会自动继续。如果一直连不上，可能是实例已停机或隧道地址变了。";
    else if (offline) sub = "这个模块的后端服务没有响应。可以重新加载，或者打开算力面板看看引擎状态。";
    else if (slow) sub = "还在连接…首次打开要经过隧道加载页面，慢的时候需要十几秒。";
    else sub = "正在打开…";
    $("#veilSub").textContent = sub;
    $("#veilBar").hidden = offline;
    $("#veilActions").hidden = !(offline || slow || lost);
    $("#veilPanel").hidden = !offline;
    $("#veilDismiss").hidden = !offline;
  }
  $("#veilRetry").addEventListener("click", () => { if (activeApp !== "home") reloadFrame(activeApp); });
  $("#veilPanel").addEventListener("click", openDrawer);
  $("#veilDismiss").addEventListener("click", () => { veilDismissed[activeApp] = true; updateVeil(); });

  async function switchApp(target, fromUser, fillText) {
    if (!APPS[target]) target = "home";
    const prev = activeApp;
    activeApp = target;
    try { localStorage.setItem("studio_last_app", target); } catch (e) {}
    if (location.hash !== "#" + target) history.replaceState(null, "", "#" + target);

    $$(".tab", tabsEl).forEach((b) => {
      const on = b.dataset.app === target;
      b.setAttribute("aria-selected", String(on));
      b.tabIndex = on ? 0 : -1;
      if (on && fromUser !== undefined) b.scrollIntoView({ block: "nearest", inline: "nearest" });
    });
    $("#pane-home").classList.toggle("active", target === "home");
    $("#btnDriveApp").classList.toggle("active", target === "drive");
    $$(".frame").forEach((f) => f.classList.toggle("active", f.id === "frame-" + target));
    const onHome = target === "home";
    $("#btnReload").hidden = onHome;
    $("#btnPopout").hidden = onHome;
    $("#tbSep").hidden = onHome;
    document.title = onHome ? "AI 创作中枢 · 九合一云端工作站" : (MOD[target].title + " · AI 创作中枢");

    if (onHome) refreshAssets();
    else ensureLoaded(target, fillText ? () => postToFrame(target, { type: "studio-fill-text", text: fillText }, 260) : null);
    updateVeil();

    if (fromUser && prev !== target && prev !== "home" && target !== "home" && policy.switch_mode !== "off" && (policy.clear_vram || policy.clear_ram)) {
      try {
        const r = await fetch("/studio/api/switch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            from: prev, to: target, mode: policy.switch_mode, vram_threshold_pct: policy.vram_threshold_pct,
            clear_vram: policy.clear_vram, clear_ram: policy.clear_ram,
          }),
        });
        const d = await r.json();
        if (d.skipped_by_policy) {
          // 阈值未触发：安静切换，不打扰
        } else if (d.skipped_busy && d.skipped_busy.length) {
          showToast("已切换到 " + APPS[target].label + "，" + d.skipped_busy.join("、") + " 正在运行，没有中断它", "warn");
        } else {
          const fv = (d.freed_vram_mib || 0) / 1024, fr = (d.freed_ram_mib || 0) / 1024;
          if (fv >= 0.3 || fr >= 0.5) showToast("已切换到 " + APPS[target].label + "，自动释放显存 " + fv.toFixed(1) + " GB / 内存 " + fr.toFixed(1) + " GB", "ok");
        }
        pollStatus();
      } catch (e) {}
    }
  }

  // 子应用发来的跨模块跳转、文本传递、素材直传与快捷键
  window.addEventListener("message", (ev) => {
    if (ev.origin !== location.origin) return;
    const msg = ev && ev.data;
    if (!msg || typeof msg !== "object") return;
    if (msg.type === "studio-hotkey") { handleHotkey(msg); return; }
    if (msg.type === "studio-send-to" && msg.target && APPS[msg.target]) {
      switchApp(msg.target, true, msg.text || "");
      showToast("已把内容送到 " + APPS[msg.target].label, "ok");
    } else if (msg.type === "studio-pipe-open" && msg.target && APPS[msg.target]) {
      switchApp(msg.target, true);
      if (msg.target === "tela") {
        ensureLoaded("tela", () => postToFrame("tela", { type: "studio-attach-media", role: msg.role || "ref_audio", upload: msg.upload || {} }, 300));
      }
      showToast("已把素材直传到 " + APPS[msg.target].label, "ok");
    }
  });

  $("#brandHome").addEventListener("click", () => switchApp("home", true));
  tabsEl.addEventListener("click", (e) => { const b = e.target.closest(".tab"); if (b) switchApp(b.dataset.app, true); });
  tabsEl.addEventListener("keydown", (e) => {
    if (e.key !== "ArrowRight" && e.key !== "ArrowLeft" && e.key !== "Home" && e.key !== "End") return;
    const tabs = $$(".tab", tabsEl);
    const i = tabs.indexOf(document.activeElement);
    if (i < 0) return;
    e.preventDefault();
    const n = e.key === "Home" ? 0 : e.key === "End" ? tabs.length - 1 : (i + (e.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
    tabs[n].focus();
  });
  document.addEventListener("click", (e) => { const c = e.target.closest("[data-open]"); if (c) switchApp(c.dataset.open, true); });

  // ── 释放显存 / 内存 ──
  let freeing = false;
  async function doFree(clearVram, clearRam, targets) {
    if (freeing) return;
    freeing = true;
    $$("[data-free]").forEach((b) => { b.disabled = true; });
    try {
      const payload = { clear_vram: clearVram, clear_ram: clearRam };
      if (targets) payload.targets = targets;
      const r = await fetch("/studio/api/free", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      const d = await r.json();
      const fv = (d.freed_vram_mib || 0) / 1024, fr = (d.freed_ram_mib || 0) / 1024;
      const busy = d.skipped_busy || [];
      if (busy.length && fv < 0.2) {
        showToast(busy.join("、") + " 正在运行，已跳过，没有中断任务", "warn");
      } else {
        const what = clearVram && clearRam ? "显存和内存" : clearVram ? "显存" : "内存";
        showToast("已清理" + what + "：释放显存 " + fv.toFixed(1) + " GB / 内存 " + fr.toFixed(1) + " GB" + (busy.length ? "；跳过运行中的 " + busy.join("、") : ""), "ok");
      }
      await pollStatus();
    } catch (e) {
      showToast("清理请求出错：" + e.message, "err");
    } finally {
      freeing = false;
      $$("[data-free]").forEach((b) => { b.disabled = false; });
    }
  }
  $("#btnQuickFree").addEventListener("click", () => doFree(true, policy.clear_ram));
  $("#btnFreeVramOnly").addEventListener("click", () => doFree(true, false));
  $("#btnFreeBoth").addEventListener("click", () => doFree(true, true));
  $("#btnReload").addEventListener("click", () => { if (activeApp !== "home") reloadFrame(activeApp); });
  $("#btnPopout").addEventListener("click", popout);

  // ── 命令面板 ──
  const cmdkBg = $("#cmdkBg"), cmdkInput = $("#cmdkInput"), cmdkList = $("#cmdkList");
  let cmdItems = [], cmdShown = [], cmdIdx = 0, cmdReturnFocus = null;
  function buildCmdItems() {
    const items = [];
    items.push({ g: "模块", icon: "i-home", label: "控制台总览", hint: ALT + "0", kw: "home zonglan 总览 首页", run: () => switchApp("home", true) });
    MODS.forEach((m) => items.push({ g: "模块", icon: m.icon, label: m.title, sub: m.model, hint: ALT + m.key, kw: m.name + " " + m.kw, run: () => switchApp(m.id, true) }));
    if (activeApp !== "home") {
      const t = MOD[activeApp].title;
      items.push({ g: "当前模块", icon: "i-refresh", label: "刷新「" + t + "」", kw: "reload refresh shuaxin 刷新 重载", run: () => reloadFrame(activeApp) });
      items.push({ g: "当前模块", icon: "i-external", label: "在新标签页打开「" + t + "」", kw: "popout open tab xinchuangkou 新窗口 新标签", run: popout });
    }
    items.push({ g: "算力", icon: "i-refresh", label: "实时刷新 Colab 算力余额", kw: "cu compute usage balance suanli yue 算力 余额 刷新 消耗", run: () => refreshComputeUsage(false) });
    items.push({ g: "算力", icon: "i-gauge", label: "打开算力与切换策略面板", kw: "gpu vram ram suanli celue 显存 内存 策略 引擎", run: openDrawer });
    items.push({ g: "算力", icon: "i-eraser", label: "立即清理显存", hint: ALT + "F", kw: "free vram qingli 清理 释放 显存", run: () => doFree(true, false) });
    items.push({ g: "算力", icon: "i-eraser", label: "清理显存和内存缓存", kw: "free ram vram qingli 内存 清理 释放", run: () => doFree(true, true) });
    [["off", "切换模块时不自动清理"], ["threshold", "切换模块时按显存阈值清理"], ["always", "每次切换模块都清理"]].forEach(([mode, label]) => items.push({
      g: "切换策略", icon: "i-sliders", label, check: policy.switch_mode === mode, kw: "policy celue 策略 自动 清理 " + mode,
      run: () => { policy.switch_mode = mode; savePolicy(); showToast("已改为：" + label, "ok"); },
    }));
    const img = (assets.images || []).find((x) => x.file === selImg) || (assets.images || [])[0];
    const voice = (assets.tts || []).find((x) => x.task_id === selTts) || (assets.tts || [])[0];
    if (img) {
      items.push({ g: "云端直传", icon: "i-send", label: "图像 → Tela 首帧", sub: fileStem(img.file), kw: "pipe zhichuan 直传 tela 首帧 图", run: () => { selImg = img.file; runPipe("image", "tela"); } });
      items.push({ g: "云端直传", icon: "i-send", label: "图像 → H3 首帧", sub: fileStem(img.file), kw: "pipe zhichuan 直传 h3 video 首帧 图", run: () => { selImg = img.file; runPipe("image", "video"); } });
    }
    if (voice) {
      items.push({ g: "云端直传", icon: "i-send", label: "配音 → Tela 音轨", sub: voice.voice_name || voice.task_id, kw: "pipe zhichuan 直传 tela 音轨 配音", run: () => { selTts = voice.task_id; runPipe("tts", "tela"); } });
      items.push({ g: "云端直传", icon: "i-send", label: "配音 → H3 音轨", sub: voice.voice_name || voice.task_id, kw: "pipe zhichuan 直传 h3 video 音轨 配音", run: () => { selTts = voice.task_id; runPipe("tts", "video"); } });
    }
    items.push({ g: "其他", icon: "i-copy", label: "复制 AI 接管指令", kw: "ai agent jieguan copy fuzhi 复制 接管", run: copyAiPrompt });
    items.push({ g: "其他", icon: "i-bot", label: "查看 AI 接入说明", kw: "ai agent llms openapi 接入 说明", run: openAiModal });
    items.push({ g: "其他", icon: "i-cloud", label: "备份数据到 Google Drive", kw: "backup drive beifen 备份 云盘", run: backupDrive });
    return items;
  }
  function filterCmd() {
    const toks = cmdkInput.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    cmdShown = !toks.length ? cmdItems : cmdItems.filter((it) => {
      const hay = (it.label + " " + (it.sub || "") + " " + (it.kw || "") + " " + it.g).toLowerCase();
      return toks.every((t) => hay.indexOf(t) >= 0);
    });
    cmdIdx = 0;
    renderCmd();
  }
  function renderCmd() {
    if (!cmdShown.length) { cmdkList.innerHTML = '<div class="cmdk-empty">没有匹配的模块或操作</div>'; return; }
    let html = "", group = null;
    cmdShown.forEach((it, i) => {
      if (it.g !== group) { group = it.g; html += `<div class="cmdk-group">${esc(group)}</div>`; }
      html += `<div class="cmdk-item${i === cmdIdx ? " active" : ""}" role="option" data-idx="${i}" aria-selected="${i === cmdIdx}">${icon(it.icon)}<span class="ci-main"><span class="ci-label">${esc(it.label)}</span>${it.sub ? `<span class="ci-sub">${esc(it.sub)}</span>` : ""}</span><span class="ci-end">${it.check ? icon("i-check") : ""}${it.hint ? `<kbd>${esc(it.hint)}</kbd>` : ""}</span></div>`;
    });
    cmdkList.innerHTML = html;
    const act = cmdkList.querySelector(".cmdk-item.active");
    if (act) act.scrollIntoView({ block: "nearest" });
  }
  function openCmdk() {
    if (!cmdkBg.hidden) return;
    closeDrawer(false);
    cmdReturnFocus = document.activeElement;
    cmdItems = buildCmdItems();
    cmdkInput.value = "";
    cmdkBg.hidden = false;
    filterCmd();
    setTimeout(() => cmdkInput.focus(), 10);
  }
  function closeCmdk(restore) {
    if (cmdkBg.hidden) return false;
    cmdkBg.hidden = true;
    if (restore !== false && cmdReturnFocus && cmdReturnFocus.focus && document.body.contains(cmdReturnFocus)) cmdReturnFocus.focus({ preventScroll: true });
    return true;
  }
  function toggleCmdk() { if (cmdkBg.hidden) openCmdk(); else closeCmdk(); }
  function runCmd(i) {
    const it = cmdShown[i];
    if (!it) return;
    closeCmdk(false);
    try { it.run(); } catch (e) { showToast(String(e && e.message || e), "err"); }
  }
  cmdkInput.addEventListener("input", filterCmd);
  cmdkInput.addEventListener("keydown", (e) => {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!cmdShown.length) return;
      cmdIdx = (cmdIdx + (e.key === "ArrowDown" ? 1 : -1) + cmdShown.length) % cmdShown.length;
      renderCmd();
    } else if (e.key === "Enter") {
      e.preventDefault(); runCmd(cmdIdx);
    }
  });
  cmdkList.addEventListener("mousemove", (e) => {
    const it = e.target.closest(".cmdk-item");
    if (!it) return;
    const i = Number(it.dataset.idx);
    if (i !== cmdIdx) { cmdIdx = i; $$(".cmdk-item", cmdkList).forEach((el) => { const on = Number(el.dataset.idx) === i; el.classList.toggle("active", on); el.setAttribute("aria-selected", String(on)); }); }
  });
  cmdkList.addEventListener("click", (e) => { const it = e.target.closest(".cmdk-item"); if (it) runCmd(Number(it.dataset.idx)); });
  cmdkBg.addEventListener("click", (e) => { if (e.target === cmdkBg) closeCmdk(); });
  $("#btnCmd").addEventListener("click", openCmdk);

  // ── 快捷键（按物理键位识别，Mac 上 Option+数字也能用；子应用里按也会转发过来） ──
  function handleHotkey(e) {
    const meta = !!(e.metaKey || e.ctrlKey);
    const code = e.code || "";
    const key = String(e.key || "").toLowerCase();
    if (meta && !e.altKey && !e.shiftKey && (code === "KeyK" || key === "k")) { toggleCmdk(); return true; }
    if (e.altKey && !meta) {
      const m = /^(?:Digit|Numpad)([0-9])$/.exec(code);
      const d = m ? m[1] : (/^[0-9]$/.test(key) ? key : null);
      if (d !== null && KEYMAP[d]) { closeCmdk(false); switchApp(KEYMAP[d], true); return true; }
      if (code === "KeyF" || (!code && key === "f")) { doFree(true, policy.clear_ram); return true; }
    }
    return false;
  }
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (closeCmdk() || closeAiModal() || closeDrawer()) e.preventDefault();
      return;
    }
    if (e.key === "Tab" && !aiBg.hidden) {
      const f = $$("button, a[href]", aiBg).filter((el) => !el.disabled && el.offsetParent !== null);
      if (f.length) {
        if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
      }
    }
    if (handleHotkey(e)) e.preventDefault();
  });

  // ── 实时状态 ──
  function bind(name, html, asText) {
    $$('[data-bind="' + name + '"]').forEach((el) => { if (asText) el.textContent = html; else el.innerHTML = html; });
  }
  function level(pct) { return pct >= 85 ? "danger" : pct >= 65 ? "warn" : ""; }
  function setLadder(name, pct) {
    const p = Math.max(0, Math.min(100, pct || 0));
    $$('[data-ladder="' + name + '"]').forEach((el) => {
      el.classList.remove("warn", "danger");
      // GPU 满载是正常出图状态，只用琥珀色表示“正在工作”，不标红
      const lv = name === "gpu" ? (p > 0 ? "warn" : "") : level(p); if (lv) el.classList.add(lv);
      const fill = el.querySelector(".ladder-fill");
      if (fill) fill.style.clipPath = "inset(0 " + (100 - p).toFixed(1) + "% 0 0)";
    });
  }
  function setBar(name, pct) {
    const p = Math.max(0, Math.min(100, pct || 0));
    $$('[data-bar="' + name + '"]').forEach((el) => {
      el.style.transform = "scaleX(" + (p / 100).toFixed(4) + ")";
      el.classList.remove("warn", "danger");
      const lv = level(p); if (lv) el.classList.add(lv);
    });
  }

  function computeStates(sv) {
    const comfy = sv.comfy || {}, tela = sv.tela || {}, llm = sv.llm || {}, tts = sv.tts || {}, asr = sv.asr || {};
    const audio = sv.audio || {}, post = sv.post || {}, lora = sv.lora || {}, render = sv.render || {}, drive = sv.drive || {};
    const q = (comfy.running || 0) + (comfy.pending || 0);
    const comfyBusy = q > 0;
    const ttsLoaded = tts.loaded_engines || [], audLoaded = audio.loaded_models || [], postLoaded = post.loaded_models || [];
    const S = (ok, busy, warm, busyText, warmText, idleText) => (!ok ? { s: "off", text: "离线" } : busy ? { s: "busy", text: busyText } : warm ? { s: "warm", text: warmText } : { s: "idle", text: idleText });
    return {
      image: S(sv.image && sv.image.ok, comfyBusy, false, "队列中 " + q, "", "在线待命"),
      video: S(sv.video && sv.video.ok, comfyBusy, false, "队列中 " + q, "", "在线待命"),
      tela: S(tela.ok, tela.busy, tela.serve_loaded, "渲染中", "热常驻", "INT8 就绪"),
      llm: S(llm.ok, llm.loading || llm.busy, llm.loaded, llm.loading ? "加载中" : "生成中", "驻留显存", "待命 · 未占显存"),
      tts: S(tts.ok, tts.busy, ttsLoaded.length > 0, "合成中", "已载 " + ttsLoaded.join("、"), "待命 · 未占显存"),
      asr: S(asr.ok, asr.busy, asr.loaded, "转录中", "驻留显存", "待命 · 未占显存"),
      audio: S(audio.ok, audio.busy, audLoaded.length > 0, "生成中", "已载 " + audLoaded.join("、"), "待命 · 未占显存"),
      post: S(post.ok, post.busy, postLoaded.length > 0, "处理中", "已载 " + postLoaded.join("、"), "待命 · 未占显存"),
      lora: S(lora.ok, lora.busy, false, "炼丹中", "", "待命 · 未占显存"),
      render: S(render.ok, render.busy, false, "渲染中", "", render.ready ? "OptiX 就绪" : "待命"),
      drive: S(drive.ok, false, false, "", "", drive.mounted ? ("已挂载" + (drive.total_text ? (" · " + drive.used_text + " / " + drive.total_text) : "")) : "未挂载 · 点此指引"),
    };
  }

  function renderEngines(sv) {
    const comfy = sv.comfy || {}, tela = sv.tela || {}, llm = sv.llm || {}, tts = sv.tts || {}, asr = sv.asr || {};
    const audio = sv.audio || {}, post = sv.post || {}, lora = sv.lora || {}, render = sv.render || {};
    const L = (a) => (a || []).join("、");
    const rows = [
      { key: "comfy", name: "ComfyUI（图像 / 视频）", ok: comfy.ok, busy: comfy.busy || (comfy.running || 0) + (comfy.pending || 0) > 0, hot: false, text: !comfy.ok ? "离线" : ((comfy.running || 0) + (comfy.pending || 0)) ? ("队列 " + ((comfy.running || 0) + (comfy.pending || 0))) : "待命" },
      { key: "tela", name: "Tela INT8", ok: tela.ok, busy: tela.busy, hot: tela.serve_loaded, text: !tela.ok ? "离线" : tela.busy ? "渲染中" : tela.serve_loaded ? "热常驻" : "待命" },
      { key: "render", name: "3D 渲染（OptiX）", ok: render.ok, busy: render.busy, hot: false, text: !render.ok ? "离线" : render.busy ? "渲染中" : "待命" },
      { key: "llm", name: "Qwen4 35B", ok: llm.ok, busy: llm.busy, hot: llm.loaded || llm.loading, text: !llm.ok ? "离线" : llm.loading ? "加载中" : llm.loaded ? "驻留显存" : "未占显存" },
      { key: "tts", name: "TTS 克隆", ok: tts.ok, busy: tts.busy, hot: (tts.loaded_engines || []).length > 0, text: !tts.ok ? "离线" : tts.busy ? "合成中" : (tts.loaded_engines || []).length ? ("已载 " + L(tts.loaded_engines)) : "未占显存" },
      { key: "asr", name: "WhisperX", ok: asr.ok, busy: asr.busy, hot: asr.loaded, text: !asr.ok ? "离线" : asr.busy ? "转录中" : asr.loaded ? "驻留显存" : "未占显存" },
      { key: "audio", name: "Audio Pro", ok: audio.ok, busy: audio.busy, hot: (audio.loaded_models || []).length > 0, text: !audio.ok ? "离线" : audio.busy ? "生成中" : (audio.loaded_models || []).length ? ("已载 " + L(audio.loaded_models)) : "未占显存" },
      { key: "post", name: "Post-Pro", ok: post.ok, busy: post.busy, hot: (post.loaded_models || []).length > 0, text: !post.ok ? "离线" : post.busy ? "处理中" : (post.loaded_models || []).length ? ("已载 " + L(post.loaded_models)) : "未占显存" },
      { key: "lora", name: "LoRA 炼丹", ok: lora.ok, busy: lora.busy, hot: false, text: !lora.ok ? "离线" : lora.busy ? "炼丹中" : "未占显存" },
    ];
    $("#backendList").innerHTML = rows.map((r) => {
      const s = !r.ok ? "off" : r.busy ? "busy" : r.hot ? "warm" : "idle";
      return `<div class="eng"><i class="led" data-s="${s}"></i><span class="eng-name"><span>${esc(r.name)}</span><span class="${r.hot || r.busy ? "hot" : ""}">${esc(r.text)}</span></span><button class="btn btn-sm btn-quiet" data-unload="${r.key}" ${(!r.ok || r.busy || !(r.hot || r.key === "comfy")) ? "disabled" : ""}>${r.busy ? "运行中" : "卸载"}</button></div>`;
    }).join("");
  }
  $("#backendList").addEventListener("click", (e) => { const b = e.target.closest("[data-unload]"); if (b && !b.disabled) doFree(true, policy.clear_ram, [b.dataset.unload]); });

  function renderConn() {
    $("#dot").dataset.s = !connOk ? "off" : $("#dot").dataset.s;
    if (!connOk) $("#deckStatus").innerHTML = '<span class="warn">和工作站的连接中断了</span>，正在自动重试。如果一直连不上，可能是实例已停机或隧道地址变了。';
    updateVeil();
  }

  function renderStatus(s) {
    const g = s.gpu || {}, rm = s.ram || {}, sv = s.services || {};
    if (g.vram_total_mib > 0) {
      const uG = g.vram_used_mib / 1024, tG = g.vram_total_mib / 1024, pct = uG / tG * 100;
      lastTotalVramG = tG;
      bind("vram-short", uG.toFixed(0) + "/" + tG.toFixed(0) + "G", true);
      bind("vram-long", uG.toFixed(1) + "<small>/ " + tG.toFixed(0) + " GB</small>");
      bind("vram-long-plain", uG.toFixed(1) + " / " + tG.toFixed(0) + " GB", true);
      bind("vram-pct", pct.toFixed(0) + "%", true);
      setBar("vram", pct); setLadder("vram", pct);
    }
    if (rm.total_mib > 0) {
      const uR = rm.used_mib / 1024, tR = rm.total_mib / 1024, pct = uR / tR * 100;
      bind("ram-short", uR.toFixed(0) + "/" + tR.toFixed(0) + "G", true);
      bind("ram-long", uR.toFixed(1) + "<small>/ " + tR.toFixed(0) + " GB</small>");
      bind("ram-long-plain", uR.toFixed(1) + " / " + tR.toFixed(0) + " GB", true);
      bind("ram-pct", pct.toFixed(0) + "%", true);
      setBar("ram", pct); setLadder("ram", pct);
    }
    const util = Number(g.util_pct ?? 0);
    bind("gpu-util", (g.util_pct ?? "--") + "<small>%</small>");
    bind("gpu-temp", (g.temp_c ?? "--") + "°C", true);
    bind("gpu-plain", (g.util_pct ?? "--") + "% · " + (g.temp_c ?? "--") + "°C", true);
    setLadder("gpu", util);
    const shortGpu = (g.name || "GPU").replace(/^NVIDIA\s+/i, "").replace(/\s+Server Edition/i, "");
    $("#heroGpu").textContent = shortGpu + " · " + Math.round((g.vram_total_mib || 0) / 1024) + "GB";
    if (typeof s.uptime_seconds === "number") renderUptime(s.uptime_seconds, s.boot_at);
    $("#popGpuMini").textContent = lastUptimeSec !== null ? (shortGpu + " · 已在线 " + fmtUptime(lastUptimeSec, true)) : shortGpu;
    $("#popTempMini").textContent = (g.util_pct ?? "--") + "% · " + (g.temp_c ?? "--") + "°C";

    modState = computeStates(sv);
    MODS.forEach((m) => {
      const st = modState[m.id];
      $$('[data-led="' + m.id + '"]').forEach((el) => { el.dataset.s = st.s; });
      const ms = document.getElementById("ms-" + m.id);
      if (ms) { ms.textContent = st.text; ms.dataset.s = st.s; }
    });

    const busyNames = MODS.filter((m) => modState[m.id].s === "busy").map((m) => m.title);
    const offNames = MODS.filter((m) => modState[m.id].s === "off").map((m) => m.title);
    const online = MODS.length - offNames.length;
    $("#dot").dataset.s = offNames.length === MODS.length ? "off" : busyNames.length ? "busy" : "idle";
    const idleMin = Math.floor((s.idle_seconds || 0) / 60);
    const parts = [];
    parts.push(offNames.length ? `<b>${online}/${MODS.length}</b> 个模块在线，<span class="warn">${esc(offNames.join("、"))} 离线</span>` : `<b>${MODS.length}</b> 个模块全部在线`);
    parts.push(busyNames.length ? `<b>${esc(busyNames.join("、"))}</b> 正在运行` : (idleMin > 0 ? `已空闲 ${idleMin} 分钟` : "当前空闲"));
    parts.push(s.drive_mounted ? "Google Drive 已挂载" : "Google Drive 未挂载");
    $("#deckStatus").innerHTML = parts.join(" · ") + "。";
    $("#popIdleMini").textContent = busyNames.length ? "任务运行中" : ("空闲 " + idleMin + " 分钟");
    $("#popDriveMini").textContent = s.drive_mounted ? "Google Drive 已挂载" : "Google Drive 未挂载";
    const dLed = $("#driveLed");
    if (dLed) dLed.dataset.s = s.drive_mounted ? "idle" : "off";
    $("#btnDriveApp").title = s.drive_mounted ? "云盘文件管理（Google Drive 已挂载）" : "云盘文件管理（Google Drive 未挂载，点击查看挂载方法）";
    if (s.compute) renderCompute(s.compute);
    renderEngines(sv);
    adoptServerPolicy(s.settings);
    renderPolicyUI();
    updateVeil();
  }

  let polling = false;
  async function pollStatus() {
    if (polling) return;
    polling = true;
    try {
      const r = await fetch("/studio/api/status", { cache: "no-store" });
      if (!r.ok) throw new Error("HTTP " + r.status);
      const s = await r.json();
      lastStatus = s;
      failCount = 0;
      if (typeof s.ts === "number") serverOffset = s.ts - Date.now() / 1000;
      if (!connOk) { connOk = true; showToast("已重新连上工作站", "ok"); }
      renderStatus(s);
    } catch (e) {
      failCount += 1;
      if (failCount >= 2 && connOk) { connOk = false; showToast("和工作站的连接中断了，正在自动重试…", "err"); renderConn(); }
    } finally {
      polling = false;
    }
  }
  let pollTimer = null, assetTimer = null;
  function schedulePoll() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => { await pollStatus(); schedulePoll(); }, document.hidden ? 15000 : (connOk ? 3500 : 5000));
  }
  function scheduleAssets() {
    clearTimeout(assetTimer);
    assetTimer = setTimeout(async () => { if (!document.hidden && activeApp === "home") await refreshAssets(); scheduleAssets(); }, 12000);
  }
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) { pollStatus(); if (activeApp === "home") refreshAssets(); schedulePoll(); }
  });

  renderPolicyUI();
  renderAssets();
  switchApp(activeApp);
  pollStatus();
  if (activeApp !== "home") refreshAssets();
  schedulePoll();
  scheduleAssets();
})();
</script>
</body>
</html>
"""


def _http_json(method: str, url: str, payload: dict | None = None, timeout: float = 3.0) -> dict | None:
    try:
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        hdrs = {"Content-Type": "application/json"} if data is not None else {}
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def _http_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def _trim_host_ram() -> None:
    gc.collect()
    try:
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def query_gpu_stats() -> dict:
    info = {
        "name": GPU_LABEL_FALLBACK,
        "vram_used_mib": 0,
        "vram_total_mib": 0,
        "vram_free_mib": 0,
        "util_pct": 0,
        "temp_c": 0,
    }
    if shutil.which("nvidia-smi"):
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,memory.free,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True, text=True, check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 6:
                info["name"] = parts[0]
                info["vram_used_mib"] = int(float(parts[1]))
                info["vram_total_mib"] = int(float(parts[2]))
                info["vram_free_mib"] = int(float(parts[3]))
                info["util_pct"] = int(float(parts[4]))
                info["temp_c"] = int(float(parts[5]))
    return info


def query_ram_stats() -> dict:
    mem = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" in line:
                    k, v = line.split(":", 1)
                    mem[k.strip()] = int(v.strip().split()[0])
        tot = mem.get("MemTotal", 0) // 1024
        avail = mem.get("MemAvailable", mem.get("MemFree", 0)) // 1024
        return {"total_mib": tot, "free_mib": avail, "used_mib": max(0, tot - avail)}
    except Exception:
        return {"total_mib": 0, "free_mib": 0, "used_mib": 0}


def query_all_services() -> dict:
    cq = _http_json("GET", f"http://127.0.0.1:{COMFY_PORT}/queue", timeout=2.0)
    comfy = {
        "ok": cq is not None,
        "running": len((cq or {}).get("queue_running") or []),
        "pending": len((cq or {}).get("queue_pending") or []),
    }
    comfy["busy"] = comfy["running"] > 0 or comfy["pending"] > 0

    image = {"ok": _http_ok(f"http://127.0.0.1:{IMAGE_PORT}/api/meta", timeout=2.0)}
    video = {"ok": _http_ok(f"http://127.0.0.1:{VIDEO_PORT}/api/config", timeout=2.0)}

    t_ping = _http_json("GET", f"http://127.0.0.1:{TELA_PORT}/api/ping", timeout=1.5)
    t_job = _http_json("GET", f"http://127.0.0.1:{TELA_PORT}/api/job", timeout=1.5) if t_ping else None
    tela = {
        "ok": t_ping is not None,
        "busy": bool((t_job or {}).get("running")),
        "serve_loaded": bool((t_ping or {}).get("serve_running")),
    }

    ls = _http_json("GET", f"http://127.0.0.1:{LLM_PORT}/api/status", timeout=2.0)
    llm = {
        "ok": ls is not None,
        "loaded": bool((ls or {}).get("loaded")),
        "loading": bool((ls or {}).get("loading")),
        "busy": bool((ls or {}).get("busy")),
        "vision": bool((ls or {}).get("vision")),
        "model": (ls or {}).get("model") or "",
        "ctx_size": (ls or {}).get("ctx_size") or 0,
    }

    tts_ui_ok = _http_ok(f"http://127.0.0.1:{TTS_PORT}/", timeout=1.5)
    tg = _http_json("GET", f"http://127.0.0.1:{TTS_GW_PORT}/api/status", timeout=2.0)
    loaded_engs = []
    tts_busy = False
    if tg and isinstance(tg.get("engines"), dict):
        for ek, ev in tg["engines"].items():
            st = (ev or {}).get("state")
            if st in ("ready", "loading"):
                loaded_engs.append(ek)
            if (ev or {}).get("busy_task") or st == "loading":
                tts_busy = True
    tts = {
        "ok": tts_ui_ok and (tg is not None),
        "ui_ok": tts_ui_ok,
        "gateway_ok": tg is not None,
        "loaded_engines": loaded_engs,
        "busy": tts_busy,
    }

    ah = _http_json("GET", f"http://127.0.0.1:{ASR_PORT}/health", timeout=2.0)
    asr = {
        "ok": ah is not None,
        "loaded": bool((ah or {}).get("loaded")),
        "busy": bool((ah or {}).get("busy")),
        "model": (ah or {}).get("model") or "large-v3",
    }

    aus = _http_json("GET", f"http://127.0.0.1:{AUDIO_PRO_PORT}/api/status", timeout=2.0)
    audio = {
        "ok": aus is not None,
        "busy": bool((aus or {}).get("busy")),
        "loaded_models": (aus or {}).get("loaded_models") or [],
    }

    ps = _http_json("GET", f"http://127.0.0.1:{POST_PRO_PORT}/api/status", timeout=2.0)
    post = {
        "ok": ps is not None,
        "busy": bool((ps or {}).get("busy")),
        "loaded_models": (ps or {}).get("loaded_models") or [],
    }

    lrs = _http_json("GET", f"http://127.0.0.1:{LORA_FORGE_PORT}/api/status", timeout=2.0)
    lora = {
        "ok": lrs is not None,
        "busy": bool((lrs or {}).get("busy")),
        "qwen21_ready": bool((lrs or {}).get("qwen21_ready")),
    }

    rs = _http_json("GET", f"http://127.0.0.1:{RENDER_STUDIO_PORT}/api/status", timeout=2.0)
    render = {
        "ok": rs is not None,
        "busy": bool((rs or {}).get("busy")),
        "ready": bool(((rs or {}).get("env") or {}).get("ready")),
    }

    ds = _http_json("GET", f"http://127.0.0.1:{DRIVE_STUDIO_PORT}/api/status", timeout=2.0)
    du = (ds or {}).get("usage") or {}
    drive = {
        "ok": ds is not None,
        "busy": False,
        "mounted": bool((ds or {}).get("mounted")),
        "free_text": du.get("drive_free_text") or "",
        "used_text": du.get("drive_used_text") or "",
        "total_text": du.get("drive_total_text") or "",
    }

    return {"comfy": comfy, "image": image, "video": video, "tela": tela, "llm": llm, "tts": tts, "asr": asr, "audio": audio, "post": post, "lora": lora, "render": render, "drive": drive}


def free_backends(
    targets: list[str] | None = None,
    clear_vram: bool = True,
    clear_ram: bool = True,
    force: bool = False,
) -> dict:
    before_gpu = query_gpu_stats()
    before_ram = query_ram_stats()
    if not clear_vram and not clear_ram:
        return {
            "ok": True, "noop": True, "busy": False, "skipped_busy": [], "details": {},
            "clear_vram": False, "clear_ram": False,
            "freed_vram_mib": 0, "freed_ram_mib": 0,
            "before": {"vram_used_mib": before_gpu["vram_used_mib"], "ram_used_mib": before_ram["used_mib"]},
            "after": {"vram_used_mib": before_gpu["vram_used_mib"], "ram_used_mib": before_ram["used_mib"]},
        }

    all_targets = targets or ["comfy", "tela", "llm", "tts", "asr", "audio", "post", "lora"]
    sv = query_all_services()
    details: dict = {}
    skipped_busy: list[str] = []

    if "comfy" in all_targets and sv["comfy"]["ok"]:
        if sv["comfy"]["busy"] and not force:
            skipped_busy.append("ComfyUI")
            details["comfy"] = {"skipped": True, "busy": True}
        else:
            r = _http_json(
                "POST", f"http://127.0.0.1:{COMFY_PORT}/free",
                {"unload_models": bool(clear_vram), "free_memory": bool(clear_ram)},
                timeout=20.0,
            )
            details["comfy"] = {"ok": True, "unload_models": bool(clear_vram), "free_memory": bool(clear_ram), "resp": r}

    if clear_vram:
        if "tela" in all_targets and sv["tela"]["ok"]:
            if sv["tela"]["busy"] and not force:
                skipped_busy.append("Tela")
                details["tela"] = {"skipped": True, "busy": True}
            else:
                r = _http_json("POST", f"http://127.0.0.1:{TELA_PORT}/api/free", {}, timeout=15.0)
                details["tela"] = {"ok": r is not None, "resp": r}

        if "llm" in all_targets and sv["llm"]["ok"] and (sv["llm"]["loaded"] or sv["llm"]["loading"]):
            if sv["llm"]["busy"] and not force:
                skipped_busy.append("Qwen4")
                details["llm"] = {"skipped": True, "busy": True}
            else:
                r = _http_json("POST", f"http://127.0.0.1:{LLM_PORT}/api/unload", {"force": force}, timeout=20.0)
                details["llm"] = {"ok": bool(r and r.get("ok")), "resp": r}

        if "tts" in all_targets and sv["tts"]["gateway_ok"] and sv["tts"]["loaded_engines"]:
            if sv["tts"]["busy"] and not force:
                skipped_busy.append("TTS")
                details["tts"] = {"skipped": True, "busy": True}
            else:
                unloaded = []
                for ek in sv["tts"]["loaded_engines"]:
                    _http_json("POST", f"http://127.0.0.1:{TTS_GW_PORT}/api/engines/{ek}/unload", {}, timeout=15.0)
                    unloaded.append(ek)
                details["tts"] = {"ok": True, "unloaded": unloaded}

        if "asr" in all_targets and sv["asr"]["ok"] and sv["asr"]["loaded"]:
            if sv["asr"]["busy"] and not force:
                skipped_busy.append("ASR")
                details["asr"] = {"skipped": True, "busy": True}
            else:
                r = _http_json("POST", f"http://127.0.0.1:{ASR_PORT}/unload", {}, timeout=15.0)
                details["asr"] = {"ok": bool(r and r.get("ok")), "resp": r}

        if "audio" in all_targets and sv["audio"]["ok"] and sv["audio"]["loaded_models"]:
            if sv["audio"]["busy"] and not force:
                skipped_busy.append("AudioPro")
                details["audio"] = {"skipped": True, "busy": True}
            else:
                r = _http_json("POST", f"http://127.0.0.1:{AUDIO_PRO_PORT}/api/unload", {"force": force}, timeout=20.0)
                details["audio"] = {"ok": bool(r and r.get("ok")), "resp": r}

        if "post" in all_targets and sv["post"]["ok"] and sv["post"]["loaded_models"]:
            if sv["post"]["busy"] and not force:
                skipped_busy.append("PostPro")
                details["post"] = {"skipped": True, "busy": True}
            else:
                r = _http_json("POST", f"http://127.0.0.1:{POST_PRO_PORT}/api/unload", {"force": force}, timeout=20.0)
                details["post"] = {"ok": bool(r and r.get("ok")), "resp": r}

        if "lora" in all_targets and sv["lora"]["ok"] and sv["lora"]["busy"]:
            if not force:
                skipped_busy.append("LoRAForge")
                details["lora"] = {"skipped": True, "busy": True}
            else:
                r = _http_json("POST", f"http://127.0.0.1:{LORA_FORGE_PORT}/api/stop", {"force": True}, timeout=15.0)
                details["lora"] = {"ok": bool(r and r.get("ok")), "resp": r}

        if "render" in all_targets and sv["render"]["ok"] and sv["render"]["busy"]:
            if not force:
                skipped_busy.append("3DRender")
                details["render"] = {"skipped": True, "busy": True}
            else:
                r = _http_json("POST", f"http://127.0.0.1:{RENDER_STUDIO_PORT}/api/unload", {"force": True}, timeout=15.0)
                details["render"] = {"ok": bool(r and r.get("ok")), "resp": r}

    if clear_ram:
        _trim_host_ram()

    time.sleep(0.7)
    after_gpu = query_gpu_stats()
    after_ram = query_ram_stats()
    return {
        "ok": True,
        "busy": bool(skipped_busy) and len(skipped_busy) == len(all_targets),
        "skipped_busy": skipped_busy,
        "clear_vram": bool(clear_vram),
        "clear_ram": bool(clear_ram),
        "details": details,
        "freed_vram_mib": max(0, before_gpu["vram_used_mib"] - after_gpu["vram_used_mib"]),
        "freed_ram_mib": max(0, before_ram["used_mib"] - after_ram["used_mib"]),
        "before": {"vram_used_mib": before_gpu["vram_used_mib"], "ram_used_mib": before_ram["used_mib"]},
        "after": {"vram_used_mib": after_gpu["vram_used_mib"], "ram_used_mib": after_ram["used_mib"]},
    }


def rewrite_subapp_html(raw: bytes, prefix: str, app_key: str) -> bytes:
    html = raw.decode("utf-8", errors="replace")
    html = html.replace('href="/web/', f'href="{prefix}/web/')
    html = html.replace("href='/web/", f"href='{prefix}/web/")
    html = html.replace('src="/web/', f'src="{prefix}/web/')
    html = html.replace("src='/web/", f"src='{prefix}/web/")
    shim = (
        PREFIX_SHIM_TMPL
        .replace("__PREFIX__", prefix)
        .replace("__APP_KEY__", app_key)
        .replace("__APP_THEME_CSS__", APP_THEME_OVERRIDES.get(app_key, ""))
    )
    if app_key == "tts":
        shim += "\n" + TTS_CLOUD_POLISH + "\n" + extras.TTS_DIRECT_UI_INJECT
    if not re.search(r"<link[^>]+rel=[\"']?(?:shortcut )?icon", html, flags=re.IGNORECASE):
        shim = BRAND_ICON_LINKS + "\n" + shim
    m = re.search(r"<head[^>]*>", html, flags=re.IGNORECASE)
    if m:
        html = html[: m.end()] + "\n" + shim + "\n" + html[m.end() :]
    else:
        html = shim + "\n" + html
    return html.encode("utf-8")


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class StudioGatewayHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send_bytes(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8", extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(self, obj: dict, code: int = 200, extra: dict | None = None):
        self._send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), extra=extra)

    def _base_url(self) -> str:
        host = (self.headers.get("Host") or f"127.0.0.1:{LISTEN_PORT}").strip()
        xfp = (self.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
        if xfp in ("http", "https"):
            scheme = xfp
        elif host.startswith(("127.0.0.1", "localhost")):
            scheme = "http"
        else:
            scheme = "https"
        return f"{scheme}://{host}"

    def _read_json_body(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length > 0 else b"{}"
        try:
            d = json.loads(body.decode("utf-8") or "{}")
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _build_status_payload(self) -> dict:
        global _last_activity_ts
        sv = query_all_services()
        cfg = load_settings()
        any_busy = bool(
            sv["comfy"]["busy"] or sv["tela"]["busy"] or sv["llm"]["busy"]
            or sv["tts"]["busy"] or sv["asr"]["busy"]
            or sv["audio"]["busy"] or sv["post"]["busy"] or sv["lora"]["busy"]
            or sv["render"]["busy"]
        )
        now_ts = time.time()
        if any_busy:
            _last_activity_ts = now_ts
        idle_sec = 0 if any_busy else max(0, int(now_ts - _last_activity_ts))
        auto_min = int(cfg.get("auto_stop_minutes") or 0)
        should_stop = bool(auto_min > 0 and not any_busy and idle_sec >= auto_min * 60)
        up_sec = query_uptime_seconds()
        return {
            "ok": True,
            "comfy_ok": sv["comfy"]["ok"],
            "image_ok": sv["image"]["ok"],
            "video_ok": sv["video"]["ok"],
            "tela_ok": sv["tela"]["ok"],
            "llm_ok": sv["llm"]["ok"],
            "tts_ok": sv["tts"]["ok"],
            "asr_ok": sv["asr"]["ok"],
            "audio_ok": sv["audio"]["ok"],
            "post_ok": sv["post"]["ok"],
            "lora_ok": sv["lora"]["ok"],
            "render_ok": sv["render"]["ok"],
            "drive_ok": sv["drive"]["ok"],
            "any_busy": any_busy,
            "idle_seconds": idle_sec,
            "uptime_seconds": up_sec,
            "boot_at": round(now_ts - up_sec, 1),
            "auto_stop_minutes": auto_min,
            "should_auto_stop": should_stop,
            "drive_mounted": extras.DRIVE_MOUNT.exists(),
            "services": sv,
            "settings": cfg,
            "gpu": query_gpu_stats(),
            "ram": query_ram_stats(),
            "compute": get_compute_usage_snapshot(),
            "queue": {"running": sv["comfy"]["running"], "pending": sv["comfy"]["pending"]},
            "ts": now_ts,
        }

    def _handle_brand_asset(self, path_only: str) -> bool:
        """品牌图标公开可读：浏览器取 favicon、iOS 取主屏图标时不会带登录信息。"""
        name = BRAND_ALIASES.get(path_only)
        if name is None and path_only.startswith("/studio/brand/"):
            name = path_only[len("/studio/brand/"):]
        if name is None or name not in BRAND_ASSETS or self.command not in ("GET", "HEAD"):
            return False
        ctype, body = BRAND_ASSETS[name]
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
        return True

    def _handle_public_discovery(self, path_only: str) -> bool:
        """AI 友好公开自描述端点（不含任何密码/密钥，允许任意 AI 无鉴权直接读取）。"""
        cors = {"Access-Control-Allow-Origin": "*", "Access-Control-Allow-Methods": "GET, HEAD, OPTIONS"}
        if path_only in ("/llms.txt", "/openapi.json", "/studio/api/skill.md", "/.well-known/ai-plugin.json"):
            if self.command == "OPTIONS":
                self._send_bytes(204, b"", "text/plain", extra=cors)
                return True
            if self.command not in ("GET", "HEAD"):
                self._send_json({"error": "Method not allowed"}, 405, extra=cors)
                return True
            b = self._base_url()
            if path_only == "/llms.txt":
                self._send_bytes(200, extras.build_llms_txt(b).encode("utf-8"), "text/markdown; charset=utf-8", extra=cors)
            elif path_only == "/studio/api/skill.md":
                self._send_bytes(200, extras.build_skill_md(b).encode("utf-8"), "text/markdown; charset=utf-8", extra=cors)
            elif path_only == "/openapi.json":
                self._send_json(extras.build_openapi_json(b), 200, extra=cors)
            else:
                self._send_json(extras.build_ai_plugin_json(b), 200, extra=cors)
            return True
        return False

    def _serve_local_file(self, path: Path) -> None:
        ext = path.suffix.lower()
        ctype = {
            ".wav": "audio/wav",
            ".mp3": "audio/mpeg",
            ".srt": "text/plain; charset=utf-8",
            ".json": "application/json; charset=utf-8",
        }.get(ext, "application/octet-stream")
        size = path.stat().st_size
        rng = self.headers.get("Range") or ""
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        if m and (m.group(1) or m.group(2)):
            start = int(m.group(1)) if m.group(1) else 0
            end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
            if start > end or start >= size:
                self._send_bytes(416, b"", ctype)
                return
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                with open(path, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        buf = f.read(min(65536, left))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        left -= len(buf)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            with open(path, "rb") as f:
                while True:
                    buf = f.read(65536)
                    if not buf:
                        break
                    self.wfile.write(buf)

    def _check_auth(self, path_only: str) -> bool:
        if self.command == "OPTIONS" and path_only.startswith("/apps/llm/v1/"):
            self._send_bytes(
                204, b"", "text/plain",
                extra={
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "Authorization, Content-Type",
                    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                },
            )
            return False

        auth = self.headers.get("Authorization") or ""
        is_basic = hmac.compare_digest(auth, EXPECTED_BASIC)
        is_bearer = bool(EXPECTED_BEARER) and hmac.compare_digest(auth, EXPECTED_BEARER)

        # 同源 CSRF 防护：拦截带浏览器跨站 Origin / Sec-Fetch-Site 的非安全写请求
        if self.command not in ("GET", "HEAD", "OPTIONS"):
            req_host = (self.headers.get("Host") or "").strip().lower()
            origin = (self.headers.get("Origin") or "").strip()
            sfs = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
            origin_bad = False
            if origin and origin.lower() != "null":
                try:
                    o_netloc = urllib.parse.urlparse(origin).netloc.lower()
                    if req_host and o_netloc and o_netloc != req_host:
                        origin_bad = True
                except Exception:
                    origin_bad = True
            if (sfs == "cross-site" or origin_bad) and not is_bearer:
                self._send_json(403, {"ok": False, "error": "Cross-site request blocked (CSRF protection)"})
                return False

        if is_basic:
            return True
        if (
            (path_only.startswith("/apps/llm/v1/") and not path_only.startswith("/apps/llm/v1/agent"))
            or path_only in ("/apps/llm/live_api.json", "/apps/llm/api/status")
        ):
            if is_bearer:
                return True

        body = b"Authentication required"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="AI Creative Studio"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
        return False

    def _resolve_route(self, raw_path: str) -> tuple[str | None, str, str]:
        for key in UPSTREAMS:
            pref = f"/apps/{key}"
            if raw_path == pref or raw_path.startswith(pref + "/"):
                rest = raw_path[len(pref):] or "/"
                return key, rest, pref

        ref = self.headers.get("Referer") or ""
        for key in UPSTREAMS:
            if f"/apps/{key}" in ref:
                return key, raw_path, f"/apps/{key}"
        return None, raw_path, ""

    def _handle_studio_api(self, path_only: str):
        if path_only == "/studio/api/status" and self.command in ("GET", "HEAD"):
            self._send_json(self._build_status_payload())
            return

        if path_only == "/studio/api/compute-usage":
            if self.command in ("GET", "HEAD"):
                self._send_json({"ok": True, "usage": get_compute_usage_snapshot()})
                return
            if self.command == "POST":
                try:
                    self._send_json(update_compute_usage(self._read_json_body()), 200)
                except Exception as e:
                    self._send_json({"ok": False, "error": str(e)}, 400)
                return

        if path_only == "/studio/api/compute-usage/refresh" and self.command == "POST":
            body = self._read_json_body()
            wait_s = float(body.get("wait") or 10.0)
            self._send_json(request_compute_usage_refresh(wait_sec=wait_s), 200)
            return

        if path_only == "/studio/api/compute-usage/poll" and self.command == "GET":
            qs = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                after_seq = int((qs.get("after_seq") or ["0"])[0])
            except ValueError:
                after_seq = 0
            try:
                timeout_s = float((qs.get("timeout") or ["45"])[0])
            except ValueError:
                timeout_s = 45.0
            client_boot = (qs.get("boot_id") or [""])[0]
            self._send_json(poll_compute_usage_refresh(after_seq=after_seq, timeout_sec=timeout_s, client_boot_id=client_boot), 200)
            return

        if path_only == "/studio/api/manifest" and self.command in ("GET", "HEAD"):
            self._send_json(extras.build_live_manifest(self._base_url(), self._build_status_payload(), TTS_PORT))
            return

        if path_only == "/studio/api/assets" and self.command in ("GET", "HEAD"):
            self._send_json(extras.list_studio_assets())
            return

        if path_only == "/studio/api/drive-status" and self.command in ("GET", "HEAD"):
            self._send_json(extras.get_drive_status())
            return

        if path_only == "/studio/api/backup-data" and self.command == "POST":
            res = extras.backup_studio_data()
            self._send_json(res, 200 if res.get("ok") else 400)
            return

        if path_only == "/studio/api/restore-data" and self.command == "POST":
            req_json = self._read_json_body()
            res = extras.restore_studio_data(overwrite=bool(req_json.get("overwrite", False)))
            self._send_json(res, 200 if res.get("ok") else 400)
            return

        if path_only == "/studio/api/pipe/image-to-video" and self.command == "POST":
            try:
                res = extras.pipe_image_to_video(self._read_json_body(), TELA_PORT, VIDEO_PORT)
                self._send_json(res, 200)
            except FileNotFoundError as e:
                self._send_json({"ok": False, "error": str(e)}, 404)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return

        if path_only == "/studio/api/pipe/tts-to-video" and self.command == "POST":
            try:
                res = extras.pipe_tts_to_video(self._read_json_body(), TELA_PORT, VIDEO_PORT)
                self._send_json(res, 200)
            except FileNotFoundError as e:
                self._send_json({"ok": False, "error": str(e)}, 404)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return

        # ── 免参考直接文字配音 / 多人播客对话 / 音频后期 API ──
        if path_only == "/studio/api/tts/voices" and self.command in ("GET", "HEAD"):
            self._send_json({"ok": True, "voices": extras.CURATED_VOICES})
            return

        if path_only == "/studio/api/tts/history" and self.command in ("GET", "HEAD"):
            self._send_json({"ok": True, "items": extras.list_direct_history()})
            return

        if path_only == "/studio/api/tts/direct" and self.command == "POST":
            try:
                self._send_json(extras.direct_tts(self._read_json_body()), 200)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return

        if path_only == "/studio/api/tts/dialogue" and self.command == "POST":
            try:
                self._send_json(extras.dialogue_tts(self._read_json_body()), 200)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return

        if path_only == "/studio/api/tts/postprocess" and self.command == "POST":
            try:
                self._send_json(extras.postprocess_audio(self._read_json_body()), 200)
            except FileNotFoundError as e:
                self._send_json({"ok": False, "error": str(e)}, 404)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return

        if path_only == "/studio/api/tts/save-as-voice" and self.command == "POST":
            try:
                self._send_json(extras.save_output_as_voice(self._read_json_body()), 200)
            except FileNotFoundError as e:
                self._send_json({"ok": False, "error": str(e)}, 404)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 400)
            return

        if path_only.startswith("/studio/api/tts/file/") and self.command in ("GET", "HEAD"):
            parts = path_only[len("/studio/api/tts/file/"):].split("/", 1)
            if len(parts) == 2:
                fp = extras.resolve_direct_tts_file(parts[0], parts[1])
                if fp:
                    self._serve_local_file(fp)
                    return
            self._send_json({"ok": False, "error": "Audio file not found"}, 404)
            return

        if path_only == "/studio/api/settings":
            if self.command in ("GET", "HEAD"):
                self._send_json(load_settings())
                return
            if self.command == "POST":
                self._send_json(save_settings(self._read_json_body()))
                return

        if path_only in ("/studio/api/free", "/studio/api/switch") and self.command == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req_json = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                req_json = {}
            force = bool(req_json.get("force", False))
            saved = load_settings()
            clear_vram = bool(req_json["clear_vram"]) if "clear_vram" in req_json else True
            clear_ram = bool(req_json["clear_ram"]) if "clear_ram" in req_json else True
            try:
                if path_only == "/studio/api/switch":
                    mode = req_json.get("mode") or saved["switch_mode"]
                    thresh = int(req_json.get("vram_threshold_pct") or saved["vram_threshold_pct"])
                    clear_vram = bool(req_json["clear_vram"]) if "clear_vram" in req_json else saved["clear_vram"]
                    clear_ram = bool(req_json["clear_ram"]) if "clear_ram" in req_json else saved["clear_ram"]
                    src = str(req_json.get("from") or "")
                    dst = str(req_json.get("to") or "")

                    if mode == "off" or (not clear_vram and not clear_ram):
                        self._send_json({"ok": True, "skipped_by_policy": True, "reason": "policy_off", "from": src, "to": dst})
                        return

                    gpu = query_gpu_stats()
                    vram_pct = (gpu["vram_used_mib"] * 100.0 / max(gpu["vram_total_mib"], 1)) if gpu["vram_total_mib"] else 0.0
                    if mode == "threshold" and vram_pct < thresh:
                        self._send_json({
                            "ok": True, "skipped_by_policy": True, "reason": "below_threshold",
                            "vram_pct": round(vram_pct, 1), "threshold_pct": thresh, "from": src, "to": dst,
                        })
                        return

                    targets = []
                    if src in APP_TO_BACKEND:
                        targets.append(APP_TO_BACKEND[src])
                    if vram_pct >= thresh:
                        dst_b = APP_TO_BACKEND.get(dst, "")
                        for b in ("comfy", "tela", "llm", "tts", "asr", "audio", "post", "lora"):
                            if b != dst_b and b not in targets:
                                targets.append(b)
                    res = free_backends(targets=targets or ["comfy"], clear_vram=clear_vram, clear_ram=clear_ram, force=force)
                    res["from"] = src
                    res["to"] = dst
                    res["mode"] = mode
                    self._send_json(res, 200)
                else:
                    targets = req_json.get("targets") if isinstance(req_json.get("targets"), list) else None
                    res = free_backends(targets=targets, clear_vram=clear_vram, clear_ram=clear_ram, force=force)
                    code = 409 if res.get("busy") else (200 if res.get("ok") else 500)
                    self._send_json(res, code)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
            return

        self._send_json({"error": "Not found"}, 404)

    def _proxy(self, app_key: str, target_path: str, prefix: str):
        host, port = UPSTREAMS[app_key]
        path_only = target_path.split("?", 1)[0]
        is_root_html = path_only in ("/", "/index.html")
        is_llm_api = app_key == "llm" and path_only.startswith("/v1/")

        length = int(self.headers.get("Content-Length") or 0)
        req_body = self.rfile.read(length) if length > 0 else None

        fwd_headers = {}
        skip = {
            "host", "origin", "referer", "authorization", "connection",
            "proxy-connection", "keep-alive", "upgrade", "te", "trailer", "transfer-encoding",
        }
        if is_root_html:
            skip.add("accept-encoding")
        for k, v in self.headers.items():
            if k.lower() not in skip:
                fwd_headers[k] = v
        fwd_headers["Host"] = f"{host}:{port}"
        if self.headers.get("Origin"):
            fwd_headers["Origin"] = f"http://{host}:{port}"
        fwd_headers["Connection"] = "close"

        conn = http.client.HTTPConnection(host, port, timeout=600)
        try:
            conn.request(self.command, target_path, body=req_body, headers=fwd_headers)
            resp = conn.getresponse()
            ctype = resp.getheader("Content-Type") or ""
            cenc = (resp.getheader("Content-Encoding") or "").lower()
            is_sse = "text/event-stream" in ctype.lower()

            if is_root_html and "text/html" in ctype.lower() and not cenc:
                raw = resp.read()
                rewritten = rewrite_subapp_html(raw, prefix, app_key)
                self.send_response(resp.status, resp.reason)
                hop = {"transfer-encoding", "connection", "keep-alive", "content-length"}
                for k, v in resp.getheaders():
                    if k.lower() not in hop:
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(rewritten)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(rewritten)
                return

            self.send_response(resp.status, resp.reason)
            hop = {"transfer-encoding", "connection", "keep-alive"}
            for k, v in resp.getheaders():
                if k.lower() not in hop:
                    self.send_header(k, v)
            if is_llm_api:
                self.send_header("Access-Control-Allow-Origin", "*")
            if is_sse:
                self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                if is_sse:
                    while True:
                        chunk = resp.read1(1024) if hasattr(resp, "read1") else resp.read(256)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        self.wfile.flush()
                else:
                    while True:
                        chunk = resp.read(65536)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            err = f"Gateway upstream error ({app_key}): {e}".encode("utf-8")
            self._send_bytes(502, err, "text/plain; charset=utf-8")
        finally:
            conn.close()

    def _handle(self):
        raw_path = self.path
        path_only = raw_path.split("?", 1)[0]
        if self._handle_public_discovery(path_only):
            return
        if self._handle_brand_asset(path_only):
            return
        if not self._check_auth(path_only):
            return
        _mark_activity(path_only, self.command)

        if path_only in ("/ai", "/agent") and self.command in ("GET", "HEAD"):
            self._send_json(extras.build_live_manifest(self._base_url(), self._build_status_payload(), TTS_PORT))
            return

        if path_only in ("/", "/index.html"):
            self._send_bytes(200, PORTAL_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return

        if path_only in tuple(f"/apps/{k}" for k in UPSTREAMS):
            self.send_response(302)
            self.send_header("Location", path_only + "/")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return

        if path_only.startswith("/studio/api/"):
            self._handle_studio_api(path_only)
            return

        app_key, target_path, prefix = self._resolve_route(raw_path)
        if app_key:
            self._proxy(app_key, target_path, prefix)
            return

        self._send_json({"error": f"Unknown path: {path_only}"}, 404)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = _handle


if __name__ == "__main__":
    print(
        f"[studio-gateway-v4-9in1] Listening on http://127.0.0.1:{LISTEN_PORT} "
        f"(image={IMAGE_PORT}, video={VIDEO_PORT}, tela={TELA_PORT}, llm={LLM_PORT}, tts={TTS_PORT}, asr={ASR_PORT}, audio={AUDIO_PRO_PORT}, post={POST_PRO_PORT}, lora={LORA_FORGE_PORT})",
        flush=True,
    )
    ThreadingHTTPServer(("127.0.0.1", LISTEN_PORT), StudioGatewayHandler).serve_forever()
