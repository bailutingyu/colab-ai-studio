#!/usr/bin/env python3
"""WhisperX large-v3 云端 ASR 转录服务（兼容 /transcribe REST API + 独立暗黑 WebUI + 显存按需卸载）。

接口：
  GET  /              暗黑转录工作台页面（拖拽上传音视频 / 参数设置 / 时间轴校对 / SRT & TXT & JSON 导出 / 显存控制）
  GET  /health        {"ok": true, "model": "large-v3", "loaded": bool, "busy": bool, "gpu": {...}, ...}
  POST /transcribe    multipart: audio=<文件>, [language], [sequential=0|1], [beam_size=1..5]
                      -> {"srt", "segments", "segments_raw", "language", "mode", "text", "elapsed", "id"}
  POST /load          按需预加载 WhisperX large-v3 模型
  POST /unload        空闲时立即卸载 WhisperX + 对齐模型并释放 GPU 显存（忙碌时返回 409）
  GET  /api/history   最近 30 条转录记录列表（不含大 segments）
  GET  /api/history/<id> 单条完整转录记录
  DELETE /api/history/<id> 删除单条记录
  POST /shutdown      自杀端点（与原版保持一致，无凭据时返回 403）
"""
from __future__ import annotations

import gc
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
import warnings
from collections import deque

os.environ["MPLBACKEND"] = "Agg"
warnings.filterwarnings("ignore")


def _patch_torch_load_weights_only() -> None:
    try:
        import torch
        if not hasattr(torch.load, "__wrapped__"):
            _orig = torch.load

            def _patched(*a, **k):
                k["weights_only"] = False
                return _orig(*a, **k)

            _patched.__wrapped__ = _orig  # type: ignore[attr-defined]
            torch.load = _patched  # type: ignore[assignment]
    except Exception:
        pass


_patch_torch_load_weights_only()

from flask import Flask, Response, jsonify, request  # noqa: E402

app = Flask(__name__)

TOKEN = os.environ.get("ASR_TOKEN", "")
ASR_USER = os.environ.get("ASR_USER", "")
ASR_PASS = os.environ.get("ASR_PASS", "")
MODEL = os.environ.get("ASR_MODEL", "large-v3")
DEVICE = os.environ.get("ASR_DEVICE", "cuda")
TMP_ROOT = os.environ.get("ASR_TMP") or None
INITIAL_PROMPT = os.environ.get(
    "ASR_INITIAL_PROMPT",
    "以下是普通话的句子，请使用简体中文并加上适当的标点符号。",
)
ALIGN_LANGS = {s.strip() for s in os.environ.get("ASR_ALIGN_LANGS", "zh,en").split(",") if s.strip()}


def _env_non_negative_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, str(default))))
    except (TypeError, ValueError):
        return default


IDLE_TIMEOUT_SEC = _env_non_negative_int("ASR_IDLE_TIMEOUT_SEC", 0)
if TMP_ROOT:
    try:
        os.makedirs(TMP_ROOT, exist_ok=True)
    except OSError:
        TMP_ROOT = None

_model = None
_align_cache: dict = {}
_lock = threading.Lock()
_last_transcribe_at = time.monotonic()
_current_task: dict | None = None
_history: deque[dict] = deque(maxlen=30)
_history_map: dict[str, dict] = {}


def _check_auth() -> bool:
    if ASR_USER or ASR_PASS:
        a = request.authorization
        return bool(a and a.username == ASR_USER and a.password == ASR_PASS)
    if TOKEN:
        return request.headers.get("X-ASR-Token") == TOKEN
    return True


def _query_gpu() -> dict:
    info = {"vram_used_mib": 0, "vram_total_mib": 0, "util_pct": 0}
    if shutil.which("nvidia-smi"):
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            parts = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 3:
                info["vram_used_mib"] = int(float(parts[0]))
                info["vram_total_mib"] = int(float(parts[1]))
                info["util_pct"] = int(float(parts[2]))
    return info


def _get_model():
    global _model
    if _model is None:
        import torch
        import whisperx
        device = DEVICE
        if device == "cuda" and not torch.cuda.is_available():
            device = "cpu"
        compute = "float16" if device == "cuda" else "int8"
        _model = whisperx.load_model(MODEL, device, compute_type=compute)
    return _model


def _get_align(lang: str):
    if lang not in ALIGN_LANGS:
        print(f"[asr_server] 跳过 {lang} 的强制对齐（不在白名单）", flush=True)
        return None
    if lang not in _align_cache:
        import whisperx
        am = None
        try:
            am = whisperx.load_align_model(language_code=lang, device=DEVICE)
        except Exception:
            if lang in ("zh", "zh-cn", "zh-tw"):
                for alt in (
                    "facebook/mms-1b-all",
                    "ydshieh/wav2vec2-large-xlsr-53-chinese-zh-cn-gpt",
                ):
                    try:
                        am = whisperx.load_align_model(language_code=lang, device=DEVICE, model_name=alt)
                        break
                    except Exception:
                        continue
        _align_cache[lang] = am
    return _align_cache[lang]


def _unload_models() -> dict:
    global _model
    before = _query_gpu()
    had = _model is not None or bool(_align_cache)
    if _model is not None:
        try:
            # ctranslate2 原生释放 GPU 权重显存
            if hasattr(_model, "model") and hasattr(_model.model, "model") and hasattr(_model.model.model, "unload_model"):
                _model.model.model.unload_model()
        except Exception:
            pass
    _model = None
    _align_cache.clear()
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass
    time.sleep(0.3)
    after = _query_gpu()
    return {
        "ok": True,
        "was_loaded": had,
        "loaded": False,
        "freed_vram_mib": max(0, before["vram_used_mib"] - after["vram_used_mib"]),
        "vram_used_mib": after["vram_used_mib"],
    }


def _fmt_ts(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _segments_to_srt(segments: list[dict]) -> str:
    merged = []
    cur = None
    for seg in segments:
        if cur is None:
            cur = {"start": seg["start"], "end": seg["end"], "text": seg["text"]}
        else:
            dur = seg["end"] - cur["start"]
            if (cur["end"] - cur["start"]) < 1.0 and dur <= 10.0:
                cur["end"] = seg["end"]
                cur["text"] += " " + seg["text"]
            else:
                merged.append(cur)
                cur = {"start": seg["start"], "end": seg["end"], "text": seg["text"]}
    if cur:
        merged.append(cur)
    out = []
    for i, seg in enumerate(merged, 1):
        out.append(f"{i}\n{_fmt_ts(seg['start'])} --> {_fmt_ts(seg['end'])}\n{seg['text'].strip()}\n")
    return "\n".join(out) + "\n"


def _strip_prompt_echo(segments: list[dict]) -> list[dict]:
    out = []
    for s in segments:
        norm = (s.get("text") or "").strip().strip("。.,，！!？? ")
        if norm and norm in INITIAL_PROMPT:
            continue
        out.append(s)
    return out


def _merge_punctuated(raw_segments: list[dict], aligned_segments: list[dict]) -> list[dict]:
    if not aligned_segments or len(raw_segments) != len(aligned_segments):
        return raw_segments
    return [
        {"start": a["start"], "end": a["end"], "text": r["text"]}
        for r, a in zip(raw_segments, aligned_segments)
    ]


def _clean_segments(segments: list[dict]) -> list[dict]:
    result = []
    for seg in segments:
        d: dict = {
            "start": round(float(seg["start"]), 3),
            "end": round(float(seg["end"]), 3),
            "text": str(seg["text"]).strip(),
        }
        if "words" in seg:
            d["words"] = [
                {
                    "word": str(w.get("word", "")).strip(),
                    "start": round(float(w.get("start", 0)), 3),
                    "end": round(float(w.get("end", 0)), 3),
                    "score": round(float(w.get("score", 0)), 3) if w.get("score") else None,
                }
                for w in seg["words"]
                if str(w.get("word", "")).strip()
            ]
        result.append(d)
    return result


ASR_UI_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>语音转写 · WhisperX large-v3</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@400..700&family=Martian+Mono:wdth,wght@87.5,400;87.5,500&display=swap">
<style>
  :root {
    color-scheme: dark;
    --bg: #151413;
    --sunk: #100F0E;
    --in: #131211;
    --tx2: #C3BEB5;
    --fa: #706C65;
    --acc: #E2A441;
    --acc2: #EDBC67;
    --acc-bg: rgba(226,164,65,0.12);
    --acc-bd: rgba(226,164,65,0.42);
    --bd2: #413E39;
    --tx: #F1EFEA;
    --mu: #98938B;
    --bad: #E06458;
    --bad-bg: rgba(224,100,88,0.12);
    --bad-tx: #F2A49C;
    --ease: cubic-bezier(.22,1,.36,1);
    --panel: #1D1C1A;
    --panel2: #252421;
    --border: #2A2826;
    --border-hi: #413E39;
    --text: #F1EFEA;
    --muted: #98938B;
    --accent: #E2A441;
    --accent-ink: #EDBC67;
    --accent-bg: rgba(226,164,65,0.14);
    --accent-bd: rgba(226,164,65,0.42);
    --on-acc: #1A1306;
    --ok: #62C88E;
    --warn: #E2A441;
    --font: "Hanken Grotesk", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    --num: "Martian Mono", "SF Mono", ui-monospace, Menlo, Consolas, monospace;
    --mono: "SF Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; min-height: 100%;
    background: var(--bg); color: var(--text);
    font-family: var(--font); font-size: 14px; line-height: 1.5; -webkit-font-smoothing: antialiased;
  }
  button, input, select, textarea { font: inherit; color: inherit; }
  [hidden]{display:none!important}
  ::selection{background:rgba(226,164,65,.32)}
  :focus-visible{outline:2px solid var(--acc);outline-offset:2px}
  .ico{width:16px;height:16px;fill:none;stroke:currentColor;stroke-width:1.75;stroke-linecap:round;stroke-linejoin:round;flex-shrink:0}
  .led{width:7px;height:7px;border-radius:50%;background:var(--fa);flex-shrink:0;transition:background .3s,box-shadow .3s}
  .led[data-s="idle"]{background:rgba(98,200,142,.78)}
  .led[data-s="warm"]{background:var(--acc);box-shadow:0 0 6px rgba(226,164,65,.6)}
  .led[data-s="busy"]{background:var(--acc);box-shadow:0 0 9px rgba(226,164,65,.95);animation:blink 1.1s ease-in-out infinite}
  .led[data-s="err"],.led[data-s="off"]{background:var(--bad);box-shadow:0 0 6px rgba(224,100,88,.5)}
  @keyframes blink{0%,100%{opacity:1}50%{opacity:.3}}
  .toasts{position:fixed;right:16px;bottom:16px;z-index:99;display:flex;flex-direction:column;align-items:flex-end;gap:8px;pointer-events:none}
  .toast{display:flex;align-items:flex-start;gap:10px;max-width:min(440px,calc(100vw - 32px));padding:11px 14px;border-radius:10px;background:#23211F;border:1px solid var(--bd2);color:var(--tx);font-size:13px;line-height:1.5;box-shadow:0 28px 70px -18px rgba(0,0,0,.78),0 2px 8px rgba(0,0,0,.3);pointer-events:auto;opacity:0;transform:translateY(10px);transition:opacity .2s,transform .3s var(--ease);overflow-wrap:anywhere}
  .toast.show{opacity:1;transform:none}
  .toast .ico{margin-top:2px;color:var(--mu)}
  .toast.ok .ico{color:var(--ok)}.toast.warn .ico{color:var(--acc)}.toast.err .ico{color:var(--bad)}
  .btn.armed{border-color:rgba(224,100,88,.5)!important;background:var(--bad-bg)!important;color:var(--bad-tx)!important}
  .logd summary{display:inline-flex;align-items:center;gap:6px;cursor:pointer;list-style:none;font-size:12px;color:var(--mu);user-select:none}
  .logd summary::-webkit-details-marker{display:none}
  .logd summary .ico{width:13px;height:13px;transition:transform .2s var(--ease)}
  .logd[open] summary .ico{transform:rotate(90deg)}
  .logd summary:hover{color:var(--tx2)}
  .logd .n{font:400 10.5px var(--num);color:var(--fa)}
  @media(prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
  
  .wrap { max-width: 1240px; margin: 0 auto; padding: 20px 22px 48px; }
  .head {
    display: flex; align-items: center; justify-content: space-between; gap: 14px;
    padding-bottom: 16px; border-bottom: 1px solid var(--border); flex-wrap: wrap;
  }
  .head { align-items: flex-end; padding-bottom: 18px; }
  .title-box h1 { margin: 0; font-size: 20px; font-weight: 650; letter-spacing: -.01em; display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .badge {
    font: 500 10.5px var(--num);
    padding: 3px 8px; border-radius: 999px;
    background: var(--accent-bg); color: var(--accent-ink); border: 1px solid var(--accent-bd);
  }
  .sub { margin-top: 5px; font-size: 12.5px; line-height: 1.6; color: var(--muted); max-width: 78ch; }
  .status-bar { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .pill {
    display: inline-flex; align-items: center; gap: 8px; height: 34px; max-width: min(360px, 100%);
    font-size: 12.5px; padding: 0 13px; border-radius: 999px; color: var(--tx2) !important; white-space: nowrap;
    background: var(--panel); border: 1px solid var(--border); color: var(--muted);
  }
  #stTxt { overflow: hidden; text-overflow: ellipsis; }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: var(--fa); flex-shrink: 0; transition: background .3s, box-shadow .3s; }
  .dot.idle { background: rgba(98,200,142,.78); }
  .dot.loaded { background: var(--accent); box-shadow: 0 0 6px rgba(226,164,65,.6); }
  .dot.busy { background: var(--accent); box-shadow: 0 0 9px rgba(226,164,65,.95); animation: blink 1.1s ease-in-out infinite; }
  .dot.off { background: var(--bad); box-shadow: 0 0 6px rgba(224,100,88,.5); }
  .btn {
    appearance: none; border: 1px solid var(--border-hi); background: var(--panel2); color: var(--text);
    font-family: var(--font); font-size: 13px; font-weight: 500; white-space: nowrap; text-decoration: none;
    height: 34px; padding: 0 14px; border-radius: 9px; cursor: pointer;
    display: inline-flex; align-items: center; justify-content: center; gap: 7px; transition: background .15s, border-color .15s, color .15s, opacity .15s;
  }
  .btn:hover:not(:disabled) { background: #2E2C29; }
  .btn:disabled { opacity: .4; cursor: not-allowed; }
  .btn .ico { width: 15px; height: 15px; }
  .btn-sm { height: 28px; padding: 0 10px; font-size: 12px; border-radius: 7px; gap: 6px; }
  .btn-sm .ico { width: 14px; height: 14px; }
  .btn-icon { width: 34px; padding: 0; }
  .btn-sm.btn-icon { width: 28px; }
  .btn-quiet { background: transparent; border-color: var(--border); color: var(--tx2); }
  .btn-quiet:hover:not(:disabled) { background: var(--panel2); color: var(--text); }
  .btn-primary {
    background: var(--accent); border-color: var(--accent); color: var(--on-acc);
    height: 40px; padding: 0 22px; font-weight: 600; font-size: 13.5px;
  }
  .btn-primary:hover:not(:disabled) { background: var(--acc2); border-color: var(--acc2); }

  .grid { display: grid; grid-template-columns: 1fr 310px; gap: 18px; margin-top: 18px; }
  @media (max-width: 960px) { .grid { grid-template-columns: 1fr; } }

  .card {
    background: var(--panel); border: 1px solid var(--border); border-radius: 14px; padding: 18px; min-width: 0;
  }
  .drop {
    border: 1.5px dashed var(--border-hi); border-radius: 12px;
    padding: 30px 20px; text-align: center; cursor: pointer;
    background: var(--sunk); transition: border-color .18s, background .18s;
  }
  .drop:hover, .drop.over { border-color: var(--accent); background: var(--accent-bg); }
  .drop-icon { width: 40px; height: 40px; margin: 0 auto 10px; border-radius: 50%; display: grid; place-items: center; color: var(--acc2); background: var(--acc-bg); border: 1px solid var(--acc-bd); }
  .drop-icon .ico { width: 18px; height: 18px; }
  .drop:focus-visible { outline: 2px solid var(--acc); outline-offset: 2px; }
  .drop-title { font-size: 14px; font-weight: 600; }
  .drop-title b { color: var(--acc2); font-weight: 600; }
  .drop-hint { font-size: 12px; color: var(--muted); margin-top: 4px; }
  .file-chip {
    margin-top: 12px; display: none; align-items: center; justify-content: space-between; gap: 10px;
    padding: 10px 13px; border-radius: 10px; background: var(--panel2); border: 1px solid var(--border);
    font-size: 12.5px;
  }
  .file-chip.show { display: flex; }
  .preview-audio { width: 100%; margin-top: 12px; height: 36px; display: none; }
  .preview-audio.show { display: block; }

  .controls {
    display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px; margin-top: 14px;
  }
  @media (max-width: 640px) { .controls { grid-template-columns: 1fr; } }
  .field label { display: block; font-size: 12.5px; font-weight: 500; color: var(--tx2); margin-bottom: 7px; }
  .field select {
    width: 100%; height: 38px; background: var(--in); color: var(--text);
    border: 1px solid var(--bd2); border-radius: 9px; padding: 0 32px 0 11px;
    font-family: var(--font); font-size: 13.5px; outline: none; cursor: pointer; text-overflow: ellipsis;
    appearance: none; -webkit-appearance: none; transition: border-color .15s, box-shadow .15s;
    background-image: url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%2398938B' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E");
    background-repeat: no-repeat; background-position: right 10px center; background-size: 14px;
  }
  .field select option { background: #1D1C1A; color: var(--text); }
  .field select:hover { border-color: #57534C; }
  .field select:focus { border-color: var(--accent); box-shadow: 0 0 0 3px rgba(226,164,65,.14); }
  .actions-row {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    margin-top: 18px; padding-top: 16px; border-top: 1px solid var(--border); flex-wrap: wrap;
  }
  .run-note { font-size: 12px; color: var(--muted); font-family: var(--num); min-width: 0; overflow-wrap: anywhere; }
  .run-note.err { color: var(--bad-tx); }
  .run-note.ok { color: var(--ok); }

  .result-card { margin-top: 18px; display: none; }
  .result-card.show { display: block; }
  .res-head {
    display: flex; align-items: center; justify-content: space-between; gap: 10px;
    flex-wrap: wrap; padding-bottom: 12px; border-bottom: 1px solid var(--border);
  }
  .seg-tabs { display: inline-flex; background: var(--sunk); border-radius: 9px; padding: 3px; gap: 2px; border: 1px solid var(--border); max-width: 100%; overflow-x: auto; }
  .seg-tab {
    border: 0; background: transparent; color: var(--muted); font-size: 12.5px; font-weight: 500;
    height: 28px; padding: 0 12px; border-radius: 7px; cursor: pointer; white-space: nowrap; transition: background .15s, color .15s;
  }
  .seg-tab:hover { color: var(--text); }
  .seg-tab.active { background: var(--accent-bg); color: var(--accent-ink); box-shadow: inset 0 0 0 1px var(--accent-bd); }
  .res-meta { font-size: 11.5px; color: var(--muted); font-family: var(--num); white-space: nowrap; }
  .res-body { margin-top: 12px; max-height: 520px; overflow: auto; }
  .seg-list { display: flex; flex-direction: column; gap: 6px; }
  .seg-row {
    display: grid; grid-template-columns: 118px 1fr; gap: 12px; align-items: baseline;
    padding: 8px 10px; border-radius: 8px; background: rgba(241,239,234,0.02);
    border: 1px solid transparent; cursor: pointer; transition: all .12s;
  }
  .seg-row:hover { background: var(--panel2); border-color: var(--border); }
  .seg-row.playing { background: var(--accent-bg); border-color: var(--accent-bd); }
  .batch-list { margin-top: 10px; display: none; flex-direction: column; gap: 6px; }
  .batch-list.show { display: flex; }
  .batch-item {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    padding: 7px 8px 7px 12px; border-radius: 9px; background: var(--panel2); border: 1px solid var(--border);
    font-size: 12.5px; cursor: pointer; transition: border-color .15s;
  }
  .batch-item:hover { border-color: var(--border-hi); }
  .batch-item .nm { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
  .batch-item .nm small { color: var(--fa); font-family: var(--num); font-size: 10.5px; margin-left: 6px; }
  .batch-st { font-family: var(--num); font-size: 10.5px; color: var(--muted); white-space: nowrap; }
  .batch-st.ok { color: var(--ok); }
  .batch-st.run { color: var(--accent-ink); }
  .batch-st.err { color: var(--bad-tx); }
  .flow-acts {
    display: flex; align-items: center; gap: 8px; flex-wrap: wrap;
    margin-top: 12px; padding-top: 12px; border-top: 1px solid var(--border);
  }
  .btn-flow, .btn-flow-tts {
    border-color: var(--accent-bd); background: var(--accent-bg); color: var(--accent-ink);
  }
  .btn-flow:hover:not(:disabled), .btn-flow-tts:hover:not(:disabled) { background: rgba(226,164,65,0.2); }
  .flow-l { font-size: 12px; color: var(--muted); margin-right: 2px; }
  .seg-ts { font-family: var(--num); font-size: 11px; color: var(--accent-ink); white-space: nowrap; }
  .seg-txt { font-size: 14px; line-height: 1.65; color: var(--text); }
  pre.raw-out {
    margin: 0; padding: 14px; border-radius: 10px; background: var(--sunk);
    border: 1px solid var(--border); font-family: var(--mono); font-size: 12.5px;
    line-height: 1.65; white-space: pre-wrap; word-break: break-word; color: #E6E2DA;
  }

  .side-title { font-size: 14px; font-weight: 600; margin: 0 0 12px; display: flex; justify-content: space-between; align-items: center; gap: 8px; }
  .side-title small { font-weight: 400; font-size: 11.5px; color: var(--fa); margin-left: 6px; }
  .hist-list { display: flex; flex-direction: column; gap: 8px; max-height: 620px; overflow: auto; }
  .hist-item {
    padding: 10px 12px; border-radius: 10px; background: var(--panel2); border: 1px solid var(--border);
    cursor: pointer; transition: all .14s;
  }
  .hist-item:hover { border-color: var(--accent-bd); }
  .hist-item.active { border-color: var(--accent); background: var(--accent-bg); }
  .hist-name { font-size: 12.5px; font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .hist-sub { font-size: 10.5px; color: var(--fa); font-family: var(--num); margin-top: 3px; }
  .hist-snip { font-size: 12px; color: #C4BFB6; margin-top: 5px; display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden; line-height: 1.45; }
  .empty { font-size: 12.5px; line-height: 1.6; color: var(--muted); text-align: center; padding: 22px 12px; border: 1px dashed var(--border-hi); border-radius: 11px; }
  @media (max-width: 640px) { .wrap { padding: 16px 14px 48px; } .head { align-items: flex-start; } .title-box h1 { font-size: 18px; } .card { padding: 14px; border-radius: 12px; } .res-head > div:last-child { width: 100%; } }
</style>
</head>
<body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <symbol id="i-up" viewBox="0 0 24 24"><path d="M12 15V4M7 9l5-5 5 5"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/></symbol>
  <symbol id="i-down" viewBox="0 0 24 24"><path d="M12 4v11M7 10l5 5 5-5"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/></symbol>
  <symbol id="i-refresh" viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/></symbol>
  <symbol id="i-eraser" viewBox="0 0 24 24"><path d="M20 20H9l-5-5a2 2 0 0 1 0-2.8l9.2-9.2a2 2 0 0 1 2.8 0l5 5a2 2 0 0 1 0 2.8L12 20"/><path d="M6.5 10.5l7 7"/></symbol>
  <symbol id="i-stop" viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2.5"/></symbol>
  <symbol id="i-play" viewBox="0 0 24 24"><path d="M7 4.5v15l12.5-7.5z" fill="currentColor" stroke="none"/></symbol>
  <symbol id="i-check" viewBox="0 0 24 24"><path d="M20 6L9 17l-5-5"/></symbol>
  <symbol id="i-alert" viewBox="0 0 24 24"><path d="M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/></symbol>
  <symbol id="i-info" viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 16v-4M12 8h.01"/></symbol>
  <symbol id="i-close" viewBox="0 0 24 24"><path d="M18 6L6 18M6 6l12 12"/></symbol>
  <symbol id="i-chev" viewBox="0 0 24 24"><path d="M9 6l6 6-6 6"/></symbol>
  <symbol id="i-arrow" viewBox="0 0 24 24"><path d="M5 12h14M13 6l6 6-6 6"/></symbol>
  <symbol id="i-send" viewBox="0 0 24 24"><path d="M22 2L11 13"/><path d="M22 2l-7 20-4-9-9-4z"/></symbol>
  <symbol id="i-plus" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></symbol>
  <symbol id="i-trash" viewBox="0 0 24 24"><path d="M4 7h16M9 7V4.5h6V7M6.5 7l.9 12.2a1.5 1.5 0 0 0 1.5 1.3h6.2a1.5 1.5 0 0 0 1.5-1.3L17.5 7"/></symbol>
  <symbol id="i-image" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.5"/><path d="M21 16l-5-5-6 6-3-3-4 4"/></symbol>
  <symbol id="i-copy" viewBox="0 0 24 24"><rect x="9" y="9" width="12" height="12" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></symbol>
  <symbol id="i-tag" viewBox="0 0 24 24"><path d="M20.6 13.4l-7.2 7.2a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8z"/><circle cx="7.5" cy="7.5" r="1.5"/></symbol>
  <symbol id="i-wave" viewBox="0 0 24 24"><path d="M3 10v4M7 7v10M11 4v16M15 8v8M19 10v4"/></symbol>
  <symbol id="i-film" viewBox="0 0 24 24"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="M7 4v16M17 4v16M2 12h20"/></symbol>
</svg>
<div class="wrap">
  <div class="head">
    <div class="title-box">
      <h1>语音转写 <span class="badge">WhisperX large-v3</span></h1>
      <div class="sub">中文自动加标点，按词对齐时间戳，可导出 SRT 字幕。提供标准远程转录接口 /transcribe；模型按需加载，支持显存一键释放。</div>
    </div>
    <div class="status-bar">
      <div class="pill"><span id="stDot" class="dot"></span><span id="stTxt">检测中…</span></div>
      <button class="btn" id="btnLoad" title="提前把 WhisperX large-v3 加载进显存，第一条转写更快"><svg class="ico" aria-hidden="true"><use href="#i-play"/></svg>预加载模型</button>
      <button class="btn" id="btnUnload" title="卸载 WhisperX 模型与对齐缓存，归还显存"><svg class="ico" aria-hidden="true"><use href="#i-eraser"/></svg>释放显存</button>
    </div>
  </div>

  <div class="grid">
    <div>
      <div class="card">
        <input type="file" id="fileInp" accept="audio/*,video/*,.mp3,.wav,.m4a,.mp4,.mov,.webm,.flac,.ogg,.aac" multiple hidden>
        <div class="drop" id="dropZone" role="button" tabindex="0" aria-label="选择或拖入音频、视频文件">
          <div class="drop-icon"><svg class="ico" aria-hidden="true"><use href="#i-up"/></svg></div>
          <div class="drop-title">把音频或视频拖到这里，或<b>点击选择</b></div>
          <div class="drop-hint">可以一次放多个文件排队转写 · MP3 / WAV / M4A / FLAC / MP4 / MOV / WEBM</div>
        </div>
        <div class="batch-list" id="batchList"></div>
        <audio id="audioPlayer" class="preview-audio" controls></audio>

        <div class="controls">
          <div class="field">
            <label>识别语言</label>
            <select id="selLang">
              <option value="">自动检测（推荐）</option>
              <option value="zh">中文</option>
              <option value="en">英文</option>
              <option value="ja">日语</option>
              <option value="ko">韩语</option>
            </select>
          </div>
          <div class="field">
            <label>推理模式</label>
            <select id="selSeq">
              <option value="1" selected>高精度 · 简体加标点</option>
              <option value="0">批处理 · 长音频更快</option>
            </select>
          </div>
          <div class="field">
            <label>解码束宽 beam_size</label>
            <select id="selBeam">
              <option value="5" selected>5 · 最准</option>
              <option value="3">3 · 均衡</option>
              <option value="1">1 · 最快</option>
            </select>
          </div>
        </div>

        <div class="actions-row">
          <button class="btn btn-primary" id="btnRun" disabled>开始转写</button>
          <div class="run-note" id="runNote">先添加文件。首次转写会自动加载模型，约 5–10 秒</div>
        </div>
      </div>

      <div class="card result-card" id="resCard">
        <div class="res-head">
          <div class="seg-tabs">
            <button class="seg-tab active" data-view="timeline">时间轴</button>
            <button class="seg-tab" data-view="text">纯文本</button>
            <button class="seg-tab" data-view="srt">SRT 字幕</button>
            <button class="seg-tab" data-view="json">JSON</button>
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <span class="res-meta" id="resMeta"></span>
            <button class="btn btn-sm" id="btnCopy" title="复制当前视图的内容"><svg class="ico" aria-hidden="true"><use href="#i-copy"/></svg>复制</button>
            <button class="btn btn-sm" id="btnDlSrt"><svg class="ico" aria-hidden="true"><use href="#i-down"/></svg>SRT</button>
            <button class="btn btn-sm" id="btnDlTxt"><svg class="ico" aria-hidden="true"><use href="#i-down"/></svg>TXT</button>
            <button class="btn btn-sm" id="btnDlJson"><svg class="ico" aria-hidden="true"><use href="#i-down"/></svg>JSON</button>
          </div>
        </div>
        <div class="res-body" id="resBody"></div>
        <div class="flow-acts">
          <span class="flow-l">接着做</span>
          <button class="btn btn-flow" id="btnSendLlm" title="带上全文跳到 Qwen4 35B，润色、总结或改写"><svg class="ico" aria-hidden="true"><use href="#i-send"/></svg>交给 Qwen4 润色总结</button>
          <button class="btn btn-flow-tts" id="btnSendTts" title="带上文稿跳到 TTS，直接克隆配音"><svg class="ico" aria-hidden="true"><use href="#i-send"/></svg>交给 TTS 配音</button>
        </div>
      </div>
    </div>

    <div class="card">
      <div class="side-title">
        <span>转写记录<small>本次运行期间</small></span>
        <button class="btn btn-sm btn-quiet btn-icon" id="btnRefHist" title="刷新记录" aria-label="刷新记录"><svg class="ico" aria-hidden="true"><use href="#i-refresh"/></svg></button>
      </div>
      <div class="hist-list" id="histList">
        <div class="empty">还没有转写记录。左边添加音视频，转完会自动出现在这里。</div>
      </div>
    </div>
  </div>
</div>
<div class="toasts" id="toasts" aria-live="polite"></div>

<script>
(function(){
  const $ = (id) => document.getElementById(id);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);
  const ICO = (id) => '<svg class="ico" aria-hidden="true"><use href="#' + id + '"/></svg>';
  const gb = (mib) => (Math.round((mib || 0) / 1024 * 10) / 10).toFixed(1);
  const TOAST_ICO = { ok: "i-check", warn: "i-alert", err: "i-alert" };
  function toast(msg, kind) {
    kind = kind || "";
    let box = $("toasts");
    if (!box) {
      box = document.createElement("div");
      box.id = "toasts"; box.className = "toasts"; box.setAttribute("aria-live", "polite");
      document.body.appendChild(box);
    }
    const el = document.createElement("div");
    el.className = "toast " + kind;
    el.setAttribute("role", kind === "err" ? "alert" : "status");
    el.innerHTML = ICO(TOAST_ICO[kind] || "i-info") + "<span></span>";
    el.querySelector("span").textContent = msg;
    box.appendChild(el);
    while (box.children.length > 3) box.firstElementChild.remove();
    requestAnimationFrame(() => requestAnimationFrame(() => el.classList.add("show")));
    setTimeout(() => { el.classList.remove("show"); setTimeout(() => el.remove(), 300); }, kind === "err" ? 6500 : 3800);
  }
  // 两步确认：第一次点按钮变红并提示，3.5 秒内再点一次才执行
  function armConfirm(btn, label, fn) {
    if (btn.dataset.armed === "1") { clearTimeout(btn._armT); disarm(btn); fn(); return; }
    btn._armHTML = btn.innerHTML; btn.dataset.armed = "1"; btn.classList.add("armed"); btn.textContent = label;
    btn._armT = setTimeout(() => disarm(btn), 3500);
  }
  function disarm(btn) {
    if (btn.dataset.armed !== "1") return;
    btn.dataset.armed = ""; btn.classList.remove("armed"); btn.innerHTML = btn._armHTML;
  }
  function setPill(el, s, text) {
    el.querySelector(".led").dataset.s = s;
    el.querySelector(".t").textContent = text;
    el.title = text;
  }
  let fileQueue = [];   // [{file, status, res, err}]
  let audioObjUrl = null;
  let currentRes = null;
  let currentView = "timeline";
  let running = false;

  const dropZone = document.getElementById("dropZone");
  const fileInp = document.getElementById("fileInp");
  const batchList = document.getElementById("batchList");
  const audioPlayer = document.getElementById("audioPlayer");
  const btnRun = document.getElementById("btnRun");
  const runNote = document.getElementById("runNote");

  function fmtTs(s){
    const m = Math.floor(s / 60), sec = (s % 60).toFixed(1).padStart(4, "0");
    return String(m).padStart(2, "0") + ":" + sec;
  }

  function bindAudioPreview(f){
    if (audioObjUrl) { URL.revokeObjectURL(audioObjUrl); audioObjUrl = null; }
    if (!f) { audioPlayer.classList.remove("show"); return; }
    audioObjUrl = URL.createObjectURL(f);
    audioPlayer.src = audioObjUrl;
    audioPlayer.classList.add("show");
  }

  function renderQueue(){
    if (!fileQueue.length) {
      batchList.classList.remove("show");
      batchList.innerHTML = "";
      btnRun.disabled = true;
      btnRun.textContent = "开始转写";
      bindAudioPreview(null);
      return;
    }
    batchList.classList.add("show");
    batchList.innerHTML = "";
    fileQueue.forEach((item, idx) => {
      const row = document.createElement("div");
      row.className = "batch-item";
      const stCls = item.status === "done" ? "ok" : item.status === "running" ? "run" : item.status === "error" ? "err" : "";
      const stTxt = item.status === "done" ? ("完成 · " + item.res.elapsed + " s") : item.status === "running" ? "转写中…" : item.status === "error" ? "失败" : "排队";
      row.title = item.err ? ("失败原因：" + item.err) : "点击预览这条音频";
      row.innerHTML = `<span class="nm">${idx+1}. ${esc(item.file.name)}<small>${(item.file.size/1048576).toFixed(1)} MB</small></span><div style="display:flex;align-items:center;gap:8px;"><span class="batch-st ${stCls}">${stTxt}</span><button class="btn btn-sm btn-quiet btn-icon" title="移出队列" aria-label="移出队列"${item.status === "running" ? " disabled" : ""}>${ICO("i-close")}</button></div>`;
      row.querySelector("button").onclick = (e) => { e.stopPropagation(); fileQueue.splice(idx, 1); renderQueue(); };
      row.onclick = (e) => {
        if (e.target.closest("button")) return;
        bindAudioPreview(item.file);
        if (item.res) { currentRes = item.res; renderResult(); }
      };
      batchList.appendChild(row);
    });
    const pending = fileQueue.filter(x => x.status === "pending" || x.status === "error").length;
    btnRun.disabled = pending === 0;
    btnRun.textContent = fileQueue.length > 1 ? `批量转写 · ${pending} 个文件` : "开始转写";
    if (!running) runNote.className = "run-note", runNote.textContent = pending ? (fileQueue.length > 1 ? `队列里有 ${pending} 个文件待转写` : "准备好了。首次转写会自动加载模型，约 5–10 秒") : "队列已全部转写完成";
  }

  function addFiles(files){
    const arr = Array.from(files || []);
    if (!arr.length) return;
    arr.forEach(f => fileQueue.push({ file: f, status: "pending", res: null, err: null }));
    bindAudioPreview(fileQueue[fileQueue.length - 1].file);
    renderQueue();
  }

  dropZone.addEventListener("click", () => fileInp.click());
  dropZone.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); fileInp.click(); } });
  fileInp.addEventListener("change", () => { addFiles(fileInp.files); fileInp.value = ""; });
  dropZone.addEventListener("dragover", e => { e.preventDefault(); dropZone.classList.add("over"); });
  dropZone.addEventListener("dragleave", () => dropZone.classList.remove("over"));
  dropZone.addEventListener("drop", e => {
    e.preventDefault(); dropZone.classList.remove("over");
    addFiles(e.dataTransfer.files);
  });

  // 音频播放时自动高亮当前时间轴字幕行
  audioPlayer.addEventListener("timeupdate", () => {
    const t = audioPlayer.currentTime;
    document.querySelectorAll(".seg-row[data-start]").forEach(el => {
      const s = Number(el.dataset.start), e = Number(el.dataset.end);
      el.classList.toggle("playing", t >= s && t <= e);
    });
  });

  // 跨模块一键流转（发给 Qwen4 润色 / 发给 TTS 配音）
  document.getElementById("btnSendLlm").addEventListener("click", () => {
    if (!currentRes || !currentRes.text) return;
    const prompt = "请帮我整理、提炼要点并润色以下语音转录文稿（保留原意，修正口语重复）：\n\n" + currentRes.text;
    if (window.parent !== window) {
      window.parent.postMessage({ type: "studio-send-to", target: "llm", text: prompt }, location.origin);
    } else {
      navigator.clipboard.writeText(prompt).then(() => toast("已复制润色提示词", "ok"));
    }
  });
  document.getElementById("btnSendTts").addEventListener("click", () => {
    if (!currentRes || !currentRes.text) return;
    if (window.parent !== window) {
      window.parent.postMessage({ type: "studio-send-to", target: "tts", text: currentRes.text }, location.origin);
    } else {
      navigator.clipboard.writeText(currentRes.text).then(() => toast("已复制文稿", "ok"));
    }
  });

  function renderResult(){
    if (!currentRes) return;
    document.getElementById("resCard").classList.add("show");
    const segs = currentRes.segments || [];
    document.getElementById("resMeta").textContent =
      (currentRes.language || "?") + " · " + segs.length + " 段 · " + (currentRes.elapsed || 0) + " s";
    const body = document.getElementById("resBody");
    if (currentView === "timeline") {
      const box = document.createElement("div");
      box.className = "seg-list";
      const displaySegs = (currentRes.segments_punctuated && currentRes.segments_punctuated.length)
        ? currentRes.segments_punctuated : segs;
      displaySegs.forEach(s => {
        const row = document.createElement("div");
        row.className = "seg-row";
        row.dataset.start = s.start;
        row.dataset.end = s.end;
        row.innerHTML = `<span class="seg-ts">${fmtTs(s.start)} → ${fmtTs(s.end)}</span><span class="seg-txt"></span>`;
        row.querySelector(".seg-txt").textContent = s.text;
        row.addEventListener("click", () => {
          if (audioPlayer.classList.contains("show")) {
            audioPlayer.currentTime = Math.max(0, s.start);
            audioPlayer.play().catch(()=>{});
          }
        });
        box.appendChild(row);
      });
      body.innerHTML = "";
      body.appendChild(box);
    } else if (currentView === "text") {
      const pre = document.createElement("pre");
      pre.className = "raw-out";
      pre.textContent = currentRes.text || "";
      body.innerHTML = ""; body.appendChild(pre);
    } else if (currentView === "srt") {
      const pre = document.createElement("pre");
      pre.className = "raw-out";
      pre.textContent = currentRes.srt || "";
      body.innerHTML = ""; body.appendChild(pre);
    } else {
      const pre = document.createElement("pre");
      pre.className = "raw-out";
      pre.textContent = JSON.stringify(currentRes.segments || [], null, 2);
      body.innerHTML = ""; body.appendChild(pre);
    }
  }

  document.querySelectorAll(".seg-tab").forEach(b => {
    b.addEventListener("click", () => {
      currentView = b.dataset.view;
      document.querySelectorAll(".seg-tab").forEach(x => x.classList.toggle("active", x === b));
      renderResult();
    });
  });

  function downloadText(content, fname, mime){
    const blob = new Blob([content], {type: mime});
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = fname; a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1500);
  }

  document.getElementById("btnCopy").addEventListener("click", () => {
    if (!currentRes) return;
    const txt = currentView === "srt" ? currentRes.srt
      : currentView === "json" ? JSON.stringify(currentRes.segments, null, 2)
      : currentRes.text;
    navigator.clipboard.writeText(txt || "").then(() => toast("已复制到剪贴板", "ok"), () => toast("复制失败，浏览器没有给剪贴板权限", "err"));
  });
  document.getElementById("btnDlSrt").addEventListener("click", () => {
    if (!currentRes) return;
    const base = (currentRes.filename || "transcript").replace(/\.[^.]+$/, "");
    downloadText(currentRes.srt || "", base + ".srt", "text/plain;charset=utf-8");
  });
  document.getElementById("btnDlTxt").addEventListener("click", () => {
    if (!currentRes) return;
    const base = (currentRes.filename || "transcript").replace(/\.[^.]+$/, "");
    downloadText(currentRes.text || "", base + ".txt", "text/plain;charset=utf-8");
  });
  document.getElementById("btnDlJson").addEventListener("click", () => {
    if (!currentRes) return;
    const base = (currentRes.filename || "transcript").replace(/\.[^.]+$/, "");
    downloadText(JSON.stringify(currentRes, null, 2), base + ".json", "application/json;charset=utf-8");
  });

  btnRun.addEventListener("click", async () => {
    const todo = fileQueue.filter(x => x.status === "pending" || x.status === "error");
    if (!todo.length) return;
    btnRun.disabled = true;
    running = true;
    let doneCnt = 0;
    for (const item of todo) {
      item.status = "running";
      renderQueue();
      bindAudioPreview(item.file);
      const t0 = Date.now();
      const timer = setInterval(() => {
        runNote.className = "run-note";
        runNote.textContent = `转写中 ${doneCnt+1}/${todo.length} · ${item.file.name} · ${((Date.now() - t0)/1000).toFixed(1)} s`;
      }, 300);
      try {
        const fd = new FormData();
        fd.append("audio", item.file);
        const lang = document.getElementById("selLang").value;
        if (lang) fd.append("language", lang);
        fd.append("sequential", document.getElementById("selSeq").value);
        fd.append("beam_size", document.getElementById("selBeam").value);
        const r = await fetch("/transcribe", { method: "POST", body: fd });
        const d = await r.json();
        if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
        item.status = "done";
        item.res = d;
        currentRes = d;
        doneCnt++;
        runNote.className = "run-note ok";
        runNote.textContent = `完成 ${doneCnt}/${todo.length} · ${item.file.name} · ${d.elapsed} s`;
        renderResult();
        loadHistory();
        pollHealth();
      } catch (e) {
        item.status = "error";
        item.err = e.message;
        runNote.className = "run-note err";
        runNote.textContent = "转写失败：" + e.message;
        toast(item.file.name + " 转写失败：" + e.message, "err");
      } finally {
        clearInterval(timer);
        renderQueue();
      }
    }
    running = false;
    if (doneCnt && doneCnt === todo.length) { runNote.className = "run-note ok"; runNote.textContent = todo.length > 1 ? `全部完成 · ${doneCnt} 个文件` : runNote.textContent; }
    if (todo.length > 1) toast(`批量转写结束：成功 ${doneCnt}，失败 ${todo.length - doneCnt}`, doneCnt === todo.length ? "ok" : "warn");
  });

  document.getElementById("btnLoad").addEventListener("click", async () => {
    const b = document.getElementById("btnLoad");
    b.disabled = true;
    toast("正在把 WhisperX large-v3 加载进显存…");
    try {
      const r = await fetch("/load", { method: "POST" });
      const d = await r.json();
      if (d.ok) toast("模型已就绪 · " + d.elapsed + " s", "ok"); else toast("加载失败：" + d.error, "err");
      pollHealth();
    } catch (e) { toast("加载失败：" + e.message, "err"); }
    finally { b.disabled = false; }
  });

  document.getElementById("btnUnload").addEventListener("click", async () => {
    try {
      const r = await fetch("/unload", { method: "POST" });
      const d = await r.json();
      if (d.ok) toast("已释放显存 " + gb(d.freed_vram_mib) + " GB", "ok"); else toast(d.error || "正在转写，稍后再试", "warn");
      pollHealth();
    } catch (e) { toast(e.message, "err"); }
  });

  async function loadHistory(){
    try {
      const r = await fetch("/api/history");
      const d = await r.json();
      const box = document.getElementById("histList");
      const items = d.items || [];
      if (!items.length) {
        box.innerHTML = '<div class="empty">还没有转写记录。左边添加音视频，转完会自动出现在这里。</div>';
        return;
      }
      box.innerHTML = "";
      items.forEach(it => {
        const div = document.createElement("div");
        div.className = "hist-item" + (currentRes && currentRes.id === it.id ? " active" : "");
        div.innerHTML = `<div class="hist-name"></div><div class="hist-sub">${esc(it.at)} · ${esc(it.language)} · ${esc(it.elapsed)} s</div><div class="hist-snip"></div>`;
        div.querySelector(".hist-name").textContent = it.filename;
        div.querySelector(".hist-snip").textContent = it.snippet || "(空)";
        div.addEventListener("click", async () => {
          const rr = await fetch("/api/history/" + encodeURIComponent(it.id));
          if (rr.ok) { currentRes = await rr.json(); renderResult(); loadHistory(); }
        });
        box.appendChild(div);
      });
    } catch (e) {}
  }

  async function pollHealth(){
    try {
      const r = await fetch("/health");
      const d = await r.json();
      const dot = document.getElementById("stDot");
      const txt = document.getElementById("stTxt");
      dot.className = "dot " + (d.busy ? "busy" : d.loaded ? "loaded" : "idle");
      if (d.busy) txt.textContent = "转写中" + (d.current_file ? " · " + d.current_file : "");
      else if (d.loaded) txt.textContent = "模型已在显存 · " + d.model;
      else txt.textContent = "待命 · 未占显存";
      txt.parentNode.title = txt.textContent;
    } catch (e) {
      document.getElementById("stDot").className = "dot off";
      document.getElementById("stTxt").textContent = "连接中断，重试中…";
    }
  }

  document.getElementById("btnRefHist").addEventListener("click", loadHistory);
  pollHealth();
  loadHistory();
  setInterval(() => { if (!document.hidden) pollHealth(); }, 4000);
})();
</script>
</body>
</html>
"""


@app.route("/")
def index():
    return Response(ASR_UI_HTML, mimetype="text/html; charset=utf-8")


@app.route("/health")
def health():
    idle_seconds = max(0, int(time.monotonic() - _last_transcribe_at))
    return jsonify({
        "ok": True,
        "model": MODEL,
        "loaded": _model is not None,
        "align_loaded": list(_align_cache.keys()),
        "busy": _lock.locked(),
        "current_file": (_current_task or {}).get("filename"),
        "auth": "basic" if (ASR_USER or ASR_PASS) else ("token" if TOKEN else "none"),
        "idle_seconds": idle_seconds,
        "idle_timeout_seconds": IDLE_TIMEOUT_SEC,
        "gpu": _query_gpu(),
    })


@app.route("/load", methods=["POST"])
def load_endpoint():
    if not _check_auth():
        return jsonify({"error": "unauthorized"}), 401
    t0 = time.time()
    with _lock:
        _get_model()
    return jsonify({"ok": True, "loaded": True, "model": MODEL, "elapsed": round(time.time() - t0, 2)})


@app.route("/unload", methods=["POST"])
def unload_endpoint():
    if not _check_auth():
        return jsonify({"error": "unauthorized"}), 401
    if not _lock.acquire(blocking=False):
        return jsonify({"ok": False, "busy": True, "error": "ASR 正在转录中，暂不卸载显存"}), 409
    try:
        return jsonify(_unload_models())
    finally:
        _lock.release()


@app.route("/api/history")
def history_list():
    if not _check_auth():
        return jsonify({"error": "unauthorized"}), 401
    items = [
        {
            "id": x["id"],
            "filename": x["filename"],
            "at": x["at"],
            "language": x["language"],
            "mode": x["mode"],
            "elapsed": x["elapsed"],
            "snippet": (x.get("text") or "")[:120],
        }
        for x in _history
    ]
    return jsonify({"items": items})


@app.route("/api/history/<item_id>", methods=["GET", "DELETE"])
def history_item(item_id: str):
    if not _check_auth():
        return jsonify({"error": "unauthorized"}), 401
    if request.method == "DELETE":
        rec = _history_map.pop(item_id, None)
        if rec:
            try:
                _history.remove(rec)
            except ValueError:
                pass
        return jsonify({"ok": True})
    rec = _history_map.get(item_id)
    if not rec:
        return jsonify({"error": "not found"}), 404
    return jsonify(rec)


@app.route("/shutdown", methods=["POST"])
def shutdown():
    if not (ASR_USER or ASR_PASS or TOKEN):
        return jsonify({"error": "shutdown disabled: 服务未配置任何鉴权凭据"}), 403
    if not _check_auth():
        return jsonify({"error": "unauthorized"}), 401
    busy = _lock.locked()

    def _die():
        time.sleep(0.3)
        os._exit(0)

    threading.Thread(target=_die, daemon=True).start()
    return jsonify({"ok": True, "busy": busy, "message": "转录进行中，已强制停止" if busy else "已停止"})


@app.route("/transcribe", methods=["POST"])
def transcribe():
    global _last_transcribe_at, _current_task
    if not _check_auth():
        return jsonify({"error": "unauthorized"}), 401
    f = request.files.get("audio")
    if not f:
        return jsonify({"error": "no audio file"}), 400

    sequential = (request.form.get("sequential") or "0") == "1"
    try:
        beam_size = max(1, min(5, int(request.form.get("beam_size") or 5)))
    except (TypeError, ValueError):
        beam_size = 5

    tmpdir = None
    t0 = time.time()
    orig_name = f.filename or "audio.m4a"
    try:
        _last_transcribe_at = time.monotonic()
        tmpdir = tempfile.mkdtemp(prefix="asr_", dir=TMP_ROOT)
        ext = os.path.splitext(orig_name)[1] or ".m4a"
        audio_path = os.path.join(tmpdir, "in" + ext)
        f.save(audio_path)

        import whisperx
        with _lock:
            _current_task = {"filename": orig_name, "started_at": time.time()}
            try:
                model = _get_model()
                audio = whisperx.load_audio(audio_path)
                if sequential:
                    wm = model.model
                    segs, info = wm.transcribe(
                        audio,
                        language=(request.form.get("language") or None),
                        initial_prompt=INITIAL_PROMPT,
                        beam_size=beam_size,
                        vad_filter=True,
                        condition_on_previous_text=False,
                        no_speech_threshold=0.6,
                        compression_ratio_threshold=2.4,
                    )
                    raw_segments = [
                        {
                            "start": s.start,
                            "end": s.end,
                            "text": s.text,
                            "no_speech_prob": getattr(s, "no_speech_prob", None),
                            "avg_logprob": getattr(s, "avg_logprob", None),
                            "compression_ratio": getattr(s, "compression_ratio", None),
                        }
                        for s in segs
                    ]
                    raw_segments = _strip_prompt_echo(raw_segments)
                    detected = info.language
                    result = {"segments": [dict(s) for s in raw_segments]}
                else:
                    result = model.transcribe(audio, batch_size=16, language=(request.form.get("language") or None))
                    detected = result.get("language") or (request.form.get("language") or "en")
                    raw_segments = [
                        {"start": s["start"], "end": s["end"], "text": s["text"]}
                        for s in result["segments"]
                    ]

                am = _get_align(detected) if result.get("segments") else None
                if am:
                    try:
                        result = whisperx.align(
                            result["segments"], am[0], am[1], audio, DEVICE, return_char_alignments=False
                        )
                    except Exception as _ae:
                        print(f"[asr_server] align 失败，降级为句级: {type(_ae).__name__}: {_ae}", flush=True)

                segments = result["segments"]
                _last_transcribe_at = time.monotonic()
            finally:
                _current_task = None

        punctuated = _merge_punctuated(raw_segments, segments)
        srt_text = _segments_to_srt(punctuated)
        plain_text = "\n".join(s["text"].strip() for s in punctuated if s.get("text", "").strip())
        rec = {
            "id": secrets.token_hex(6),
            "filename": orig_name,
            "at": time.strftime("%H:%M:%S"),
            "elapsed": round(time.time() - t0, 2),
            "srt": srt_text,
            "text": plain_text,
            "segments": _clean_segments(segments),
            "segments_punctuated": [
                {"start": round(float(s["start"]), 3), "end": round(float(s["end"]), 3), "text": s["text"].strip()}
                for s in punctuated
            ],
            "segments_raw": raw_segments,
            "language": detected,
            "mode": "sequential" if sequential else "batched",
        }
        _history.appendleft(rec)
        _history_map[rec["id"]] = rec
        while len(_history_map) > len(_history):
            keep = {x["id"] for x in _history}
            for k in list(_history_map):
                if k not in keep:
                    _history_map.pop(k, None)
        return jsonify(rec)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 500
    finally:
        if tmpdir:
            shutil.rmtree(tmpdir, ignore_errors=True)


if __name__ == "__main__":
    host = os.environ.get("ASR_HOST", "127.0.0.1")
    port = int(os.environ.get("ASR_PORT", "9911"))
    print(f"[asr_server] Listening on http://{host}:{port} (model={MODEL}, device={DEVICE})", flush=True)
    app.run(host=host, port=port, threaded=True)
