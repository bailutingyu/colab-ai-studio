#!/usr/bin/env python3
"""单卡 LoRA 炼丹工坊 (LoRA Forge, 监听 127.0.0.1:8950)：
  - 专为 RTX PRO 6000 (96 GB) 打造的 Qwen Image 2.1 BF16 私有化 LoRA 训练台
  - 零权重冗余：直接复用 /content/ComfyUI/models/ 里的满血 BF16 三件套
  - 内置 Qwen4-35B 多模态 (mmproj) 一键自动打标 + 网页微调打标
  - 训练完成自动安装至 /content/ComfyUI/models/loras/ 并备份至 Google Drive
"""
from __future__ import annotations

import base64
import gc
import http.server
import io
import json
import mimetypes
import os
import re
import shutil
import signal
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

os.environ["MPLBACKEND"] = "Agg"

HOST = os.environ.get("LORA_FORGE_HOST", "127.0.0.1")
PORT = int(os.environ.get("LORA_FORGE_PORT", "8950"))
WORK = Path("/content/studio_workspace")
TRAINER_PY = Path("/content/qwen21_lora_trainer.py")
COMFY_PYTHON = os.environ.get("COMFY_PYTHON", "/usr/bin/python3")
DATASETS_DIR = WORK / "lora_datasets"
LORA_OUT_DIR = WORK / "lora_outputs"
COMFY_MODELS = Path("/content/ComfyUI/models")
COMFY_LORAS = COMFY_MODELS / "loras"
DRIVE_LORAS = Path("/content/drive/MyDrive/colab-studio-data/loras")
QI_OUT_DIR = Path("/content/QwenImage-WebUI/outputs")
LLM_API_BASE = os.environ.get("LLM_LOCAL_BASE", "http://127.0.0.1:8001")
LLM_API_KEY = os.environ.get("STUDIO_LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL_ALIAS", "OpenUncensored/Qwen4-35B-A3B-Uncensored-Q4_K_M")

DATASETS_DIR.mkdir(parents=True, exist_ok=True)
LORA_OUT_DIR.mkdir(parents=True, exist_ok=True)
COMFY_LORAS.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()
_proc: subprocess.Popen | None = None
_job: dict = {
    "running": False, "kind": "", "project": "", "lora_name": "", "stage": "空闲待命",
    "progress": 0, "step": 0, "total_steps": 0, "loss": None, "started": 0.0,
    "elapsed_s": 0.0, "error": "", "output_lora": "", "logs": [],
}


def _log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(f"[lora-forge] {line}", flush=True)
    with _lock:
        _job["logs"].append(line)
        _job["logs"] = _job["logs"][-120:]


def _safe_name(raw: str, default: str = "my_lora") -> str:
    s = re.sub(r"[^A-Za-z0-9_\-\u4e00-\u9fff]", "_", str(raw or "").strip()).strip("_")
    return (s or default)[:48]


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


def _list_datasets() -> list[dict]:
    out = []
    for d in sorted(DATASETS_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not d.is_dir():
            continue
        imgs = [p for p in sorted(d.iterdir()) if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
        caps = sum(1 for p in imgs if p.with_suffix(".txt").exists() and p.with_suffix(".txt").read_text(encoding="utf-8", errors="replace").strip())
        out.append({"name": d.name, "images": len(imgs), "captioned": caps})
    return out


def _get_dataset_items(project: str) -> list[dict]:
    pdir = DATASETS_DIR / _safe_name(project)
    if not pdir.exists():
        return []
    items = []
    for p in sorted(pdir.iterdir()):
        if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
            cp = p.with_suffix(".txt")
            cap = cp.read_text(encoding="utf-8", errors="replace").strip() if cp.exists() else ""
            items.append({
                "file": p.name,
                "url": f"/datasets/{urllib.parse.quote(pdir.name)}/{urllib.parse.quote(p.name)}",
                "caption": cap,
                "size_kb": round(p.stat().st_size / 1024, 1),
            })
    return items


def _list_loras() -> list[dict]:
    seen = {}
    for root, src in ((LORA_OUT_DIR, "trained"), (COMFY_LORAS, "comfy")):
        if not root.exists():
            continue
        for p in sorted(root.rglob("*.safetensors"), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.name not in seen:
                seen[p.name] = {
                    "name": p.name,
                    "source": src,
                    "in_comfy": (COMFY_LORAS / p.name).exists(),
                    "in_drive": (DRIVE_LORAS / p.name).exists(),
                    "size_mb": round(p.stat().st_size / 1048576, 1),
                    "mtime": time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime)),
                    "url": f"/loras/{urllib.parse.quote(p.name)}",
                }
    return list(seen.values())


def _auto_caption_worker(project: str, trigger: str, style_hint: str, overwrite: bool, unload_after: bool) -> None:
    from PIL import Image

    pdir = DATASETS_DIR / _safe_name(project)
    imgs = [p for p in sorted(pdir.iterdir()) if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
    if not imgs:
        raise RuntimeError("该数据集为空，请先上传图片或从 Qwen Image 画廊导入")

    # 释放可能占着大显存的其它模块，确保 Qwen4 顺利加载
    _log(f"准备调用本机 Qwen4-35B 视觉多模态为 {len(imgs)} 张图自动打标...")
    done = 0
    for idx, img_p in enumerate(imgs, 1):
        txt_p = img_p.with_suffix(".txt")
        if not overwrite and txt_p.exists() and txt_p.read_text(encoding="utf-8", errors="replace").strip():
            done += 1
            continue
        with _lock:
            _job["stage"] = f"Qwen4 识图打标中 ({idx}/{len(imgs)})…"
            _job["progress"] = int(100 * (idx - 1) / max(len(imgs), 1))
        # 缩放至 768px 以内转 JPEG base64，提速 5x
        im = Image.open(img_p).convert("RGB")
        im.thumbnail((768, 768))
        buf = io.BytesIO()
        im.save(buf, format="JPEG", quality=88)
        b64 = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()

        prompt_txt = (
            "Describe this image concisely in 1-2 natural English sentences for Qwen-Image LoRA training. "
            "Focus on subject appearance, clothing, pose, lighting, camera framing, and background. "
            "Do not say 'this image shows'. Output only the caption."
        )
        if style_hint:
            prompt_txt += f" Special focus: {style_hint}."
        payload = {
            "model": LLM_MODEL,
            "reasoning_effort": "off",
            "max_tokens": 160,
            "temperature": 0.3,
            "messages": [{"role": "user", "content": [
                {"type": "image_url", "image_url": {"url": b64}},
                {"type": "text", "text": prompt_txt},
            ]}],
        }
        req = urllib.request.Request(
            f"{LLM_API_BASE}/v1/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {LLM_API_KEY}"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as r:
            res = json.loads(r.read().decode("utf-8"))
        cap = str(res["choices"][0]["message"]["content"] or "").strip().replace("\n", " ")
        if trigger:
            cap = f"{trigger}, {cap}"
        txt_p.write_text(cap + "\n", encoding="utf-8")
        done += 1
        _log(f"[{idx}/{len(imgs)}] {img_p.name} -> {cap[:90]}")

    if unload_after:
        try:
            req = urllib.request.Request(f"{LLM_API_BASE}/api/unload", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
            urllib.request.urlopen(req, timeout=20).read()
            _log("已自动卸载 Qwen4 显存，随时可开始 LoRA 训练")
        except Exception:
            pass


def _run_subproc(cmd: list[str], cwd: Path, parse_steps: bool = False) -> None:
    global _proc
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    env["TMPDIR"] = "/dev/shm/lora_tmp"
    Path("/dev/shm/lora_tmp").mkdir(parents=True, exist_ok=True)
    _log(">>> " + " ".join(str(x) for x in cmd[:8]) + " ...")
    p = subprocess.Popen(
        cmd, cwd=str(cwd), env=env, stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1, start_new_session=True,
    )
    with _lock:
        _proc = p
    try:
        assert p.stdout is not None
        step_re = re.compile(r"step\s+(\d+)\s*/\s*(\d+)", re.I)
        loss_re = re.compile(r"(?:avr_loss|loss)[=:\s]+([0-9.eE+-]+)")
        for raw in p.stdout:
            s = raw.strip()
            if not s:
                continue
            if "[1/3]" in s:
                with _lock:
                    _job["stage"] = "[1/3] 预编码 Qwen-Image 2.1 VAE Latents…"
                    _job["progress"] = 10
            elif "[2/3]" in s:
                with _lock:
                    _job["stage"] = "[2/3] 预编码 Qwen3-VL-8B 文本向量…"
                    _job["progress"] = 18
            elif "[3/3]" in s:
                with _lock:
                    _job["stage"] = "[3/3] BF16 单卡训练 Qwen-Image 2.1 LoRA…"
                    _job["progress"] = 24
            if parse_steps:
                sm = step_re.search(s)
                lm = loss_re.search(s)
                with _lock:
                    if sm:
                        st, tot = int(sm.group(1)), int(sm.group(2))
                        if tot > 0:
                            _job["step"] = st
                            _job["total_steps"] = tot
                            _job["progress"] = min(96, 24 + int(72 * st / tot))
                    if lm:
                        try:
                            _job["loss"] = round(float(lm.group(1)), 5)
                        except Exception:
                            pass
            _log(s[-220:])
        rc = p.wait()
        if rc != 0:
            raise RuntimeError(f"训练命令异常退出 (rc={rc})")
    finally:
        with _lock:
            _proc = None


def _train_worker(params: dict) -> str:
    project = _safe_name(params.get("project") or "")
    lora_name = _safe_name(params.get("lora_name") or f"{project}_lora")
    pdir = DATASETS_DIR / project
    imgs = [p for p in sorted(pdir.iterdir()) if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
    if len(imgs) < 1:
        raise RuntimeError(f"数据集 {project} 里没有图片")

    # 若有图片未打标，自动补默认触发词标签避免缓存报错
    default_cap = str(params.get("default_caption") or lora_name).strip()
    for p in imgs:
        tp = p.with_suffix(".txt")
        if not tp.exists() or not tp.read_text(encoding="utf-8", errors="replace").strip():
            tp.write_text(default_cap + "\n", encoding="utf-8")

    dit = COMFY_MODELS / "diffusion_models/qwen_image_2.1_bf16.safetensors"
    vae = COMFY_MODELS / "vae/qwen_image_2.1_vae_bf16.safetensors"
    te = COMFY_MODELS / "text_encoders/qwen3vl_8b_bf16.safetensors"
    for fp in (dit, vae, te):
        if not fp.exists():
            raise FileNotFoundError(f"缺少复用权重: {fp}")
    if not TRAINER_PY.exists():
        raise FileNotFoundError(f"缺少原生训练脚本: {TRAINER_PY}")

    rank = max(4, min(128, int(params.get("rank") or 16)))
    epochs = max(1, min(200, int(params.get("epochs") or 10)))
    repeats = max(1, min(50, int(params.get("repeats") or 10)))
    explicit_steps = int(params.get("steps") or 0)
    total_steps = max(1, min(10000, explicit_steps if explicit_steps > 0 else len(imgs) * epochs * repeats))
    lr = str(params.get("lr") or "1e-4").strip()
    res = max(512, min(1536, int(params.get("resolution") or 1024)))
    batch_size = max(1, min(4, int(params.get("batch_size") or 1)))
    algorithm = str(params.get("algorithm") or "lora").lower()
    if algorithm not in ("lora", "lokr", "oft"):
        algorithm = "lora"

    run_dir = LORA_OUT_DIR / f"{lora_name}_{time.strftime('%Y%m%d_%H%M%S')}"
    run_dir.mkdir(parents=True, exist_ok=True)
    final_lora = run_dir / f"{lora_name}.safetensors"

    # 训练前自动卸载 ComfyUI/Qwen4 显存，确保 96 GB 独享给炼丹
    try:
        urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8188/free", data=b'{"unload_models":true,"free_memory":false}', headers={"Content-Type": "application/json"}, method="POST"), timeout=10).read()
    except Exception:
        pass

    with _lock:
        _job["stage"] = f"启动 ComfyUI 原生 Qwen-Image 2.1 BF16 炼丹 ({total_steps} steps, rank={rank})…"
        _job["total_steps"] = total_steps
        _job["progress"] = 6

    cmd = [
        COMFY_PYTHON, "-u", str(TRAINER_PY),
        "--dataset-dir", str(pdir),
        "--output-path", str(final_lora),
        "--dit", str(dit),
        "--vae", str(vae),
        "--text-encoder", str(te),
        "--resolution", str(res),
        "--rank", str(rank),
        "--steps", str(total_steps),
        "--batch-size", str(batch_size),
        "--lr", lr,
        "--algorithm", algorithm,
        "--default-caption", default_cap,
    ]
    _run_subproc(cmd, cwd=Path("/content/ComfyUI"), parse_steps=True)

    if not final_lora.exists():
        raise RuntimeError("训练结束但未找到产出的 .safetensors 文件")

    # 自动部署到 ComfyUI/models/loras/ 与 Google Drive
    dst_comfy = COMFY_LORAS / final_lora.name
    shutil.copy2(final_lora, dst_comfy)
    _log(f"✅ 已自动安装到 ComfyUI: {dst_comfy}")
    if Path("/content/drive/MyDrive").exists():
        DRIVE_LORAS.mkdir(parents=True, exist_ok=True)
        shutil.copy2(final_lora, DRIVE_LORAS / final_lora.name)
        _log(f"☁️ 已自动备份到 Google Drive: {DRIVE_LORAS / final_lora.name}")
    return final_lora.name


def _stop_job(force: bool = True) -> dict:
    global _proc
    with _lock:
        if _job["running"] and not force:
            return {"ok": False, "busy": True, "error": "LoRA 炼丹进行中，暂不强制中断"}
        p = _proc
    if p is not None and p.poll() is None:
        try:
            os.killpg(os.getpgid(p.pid), signal.SIGTERM)
            p.wait(timeout=5)
        except Exception:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGKILL)
            except Exception:
                pass
        _proc = None
    gc.collect()
    return {"ok": True, "stopped": p is not None, "gpu": _query_gpu()}


UI_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>LoRA 训练 · Qwen Image 2.1</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@400..700&family=Martian+Mono:wdth,wght@87.5,400;87.5,500&display=swap">
<style>
:root{color-scheme:dark;
  --bg:#151413;--sunk:#100F0E;--in:#131211;--panel:#1A1917;--card:#1D1C1A;--s1:#252421;--s2:#2E2C29;
  --bd:#2A2826;--bd2:#413E39;--tx:#F1EFEA;--tx2:#C3BEB5;--mu:#98938B;--fa:#706C65;
  --acc:#E2A441;--acc2:#EDBC67;--acc-bg:rgba(226,164,65,.12);--acc-bg2:rgba(226,164,65,.2);--acc-bd:rgba(226,164,65,.42);--on:#1A1306;
  --ok:#62C88E;--bad:#E06458;--bad-bg:rgba(224,100,88,.12);--bad-tx:#F2A49C;
  --font:"Hanken Grotesk","PingFang SC","Hiragino Sans GB","Microsoft YaHei",-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;
  --num:"Martian Mono","SF Mono",ui-monospace,Menlo,Consolas,monospace;
  --mono:"SF Mono",ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;
  --ease:cubic-bezier(.22,1,.36,1);}
*{box-sizing:border-box}
html,body{margin:0;background:var(--bg);color:var(--tx);font-family:var(--font);font-size:14px;line-height:1.5;-webkit-font-smoothing:antialiased}
button,input,select,textarea{font:inherit;color:inherit}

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

.wrap{max-width:1240px;margin:0 auto;padding:22px 24px 64px}
.hd{display:flex;align-items:flex-end;justify-content:space-between;gap:14px 20px;flex-wrap:wrap;padding-bottom:18px;border-bottom:1px solid var(--bd)}
.hd h1{margin:0;font-size:20px;font-weight:650;letter-spacing:-.01em;line-height:1.3}
.hd .sub{margin:5px 0 0;font-size:12.5px;line-height:1.6;color:var(--mu);max-width:78ch}
.hd-r{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
.pill{display:inline-flex;align-items:center;gap:8px;height:34px;padding:0 13px;border-radius:999px;background:var(--panel);border:1px solid var(--bd);color:var(--tx2);font-size:12.5px;white-space:nowrap;max-width:min(360px,100%)}
.pill .t{overflow:hidden;text-overflow:ellipsis}
.tabs{display:flex;gap:2px;padding:3px;margin:20px 0 16px;border-radius:11px;background:var(--sunk);border:1px solid var(--bd);width:max-content;max-width:100%;overflow-x:auto;scrollbar-width:none}
.tabs::-webkit-scrollbar{display:none}
.tb{appearance:none;border:0;background:transparent;color:var(--mu);height:34px;padding:0 15px;border-radius:8px;cursor:pointer;font-size:13px;font-weight:500;white-space:nowrap;display:inline-flex;align-items:center;gap:8px;transition:background .15s,color .15s}
.tb small{font:400 10.5px var(--num);color:var(--fa)}
.tb:hover{color:var(--tx)}
.tb.on{background:var(--acc-bg2);color:var(--acc2);box-shadow:inset 0 0 0 1px var(--acc-bd)}
.tb.on small{color:rgba(237,188,103,.72)}
.grid{display:grid;grid-template-columns:minmax(0,1.1fr) minmax(0,1fr);gap:16px;align-items:start}
.grid.solo{margin-top:20px}
.stack{display:flex;flex-direction:column;gap:16px;min-width:0}
.card{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:18px 18px 20px;min-width:0}
.card-h{display:flex;align-items:center;justify-content:space-between;gap:10px;min-height:28px;flex-wrap:wrap}
.card-h h2,.card-h h3{margin:0;font-size:14px;font-weight:600;display:flex;align-items:center}
.step{font:500 11px var(--num);color:var(--acc2);margin-right:10px}
.meta{font:400 11.5px var(--num);color:var(--fa);white-space:nowrap}
.pane{display:none}.pane.on{display:block;animation:rise .28s var(--ease)}
@keyframes rise{from{opacity:0;transform:translateY(4px)}to{opacity:1;transform:none}}
label.lbl{display:flex;align-items:baseline;flex-wrap:wrap;gap:4px 8px;font-size:12.5px;font-weight:500;color:var(--tx2);margin:16px 0 7px}
.pane>label.lbl:first-child,.card-h+label.lbl{margin-top:4px}
.lbl-note{font-weight:400;color:var(--fa);font-size:11.5px}
.lbl-row{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;margin:16px 0 7px}
.lbl-row label.lbl{margin:0}
textarea,select,input[type=text],input[type=number],input:not([type]){width:100%;background:var(--in);color:var(--tx);border:1px solid var(--bd2);border-radius:9px;padding:9px 11px;font-size:13.5px;line-height:1.55;outline:none;transition:border-color .15s,box-shadow .15s,opacity .15s}
textarea{resize:vertical;min-height:76px;display:block}
select,input[type=text],input[type=number],input:not([type]){height:38px;padding-top:0;padding-bottom:0}
select{appearance:none;-webkit-appearance:none;padding-right:32px;cursor:pointer;text-overflow:ellipsis;background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24' fill='none' stroke='%2398938B' stroke-width='2' stroke-linecap='round' stroke-linejoin='round'%3E%3Cpath d='M6 9l6 6 6-6'/%3E%3C/svg%3E");background-repeat:no-repeat;background-position:right 10px center;background-size:14px}
select option{background:#1D1C1A;color:var(--tx)}
textarea:hover,select:hover,input:hover{border-color:#57534C}
textarea:focus,select:focus,input:focus{border-color:var(--acc);box-shadow:0 0 0 3px rgba(226,164,65,.14)}
textarea::placeholder,input::placeholder{color:var(--fa)}
textarea.dim{opacity:.45}
input[type=checkbox]{accent-color:var(--acc);width:15px;height:15px;margin:0;flex-shrink:0}
.chk{display:inline-flex;align-items:center;gap:8px;font-size:12.5px;color:var(--tx2);cursor:pointer;user-select:none}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.row+.row{margin-top:10px}
.grow{flex:1 1 220px;min-width:0;width:auto}
.cols2,.cols3{display:grid;gap:0 12px}
.cols2{grid-template-columns:repeat(2,minmax(0,1fr))}
.cols3{grid-template-columns:repeat(3,minmax(0,1fr))}
.hint{font-size:12px;color:var(--mu);margin-top:7px;overflow-wrap:anywhere}
.hint:empty{display:none}
.hint.ok{color:var(--ok)}.hint.err{color:var(--bad-tx)}
.tip{font-size:12.5px;line-height:1.75;color:var(--mu);margin:16px 0 0;max-width:68ch}
.tip b{color:var(--tx2);font-weight:600}
.presets{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:9px}
.presets-l{font-size:11.5px;color:var(--fa);margin-right:2px}
.chip{appearance:none;height:28px;padding:0 11px;border-radius:999px;border:1px solid var(--bd2);background:transparent;color:var(--tx2);font-size:12px;cursor:pointer;transition:border-color .15s,color .15s,background .15s}
.chip:hover{border-color:var(--acc-bd);color:var(--acc2);background:var(--acc-bg)}
.btn{appearance:none;display:inline-flex;align-items:center;justify-content:center;gap:7px;height:34px;padding:0 14px;border-radius:9px;cursor:pointer;white-space:nowrap;border:1px solid var(--bd2);background:var(--s1);color:var(--tx);font-size:13px;font-weight:500;text-decoration:none;transition:background .15s,border-color .15s,color .15s,opacity .15s}
.btn:hover:not(:disabled){background:var(--s2)}
.btn:disabled{opacity:.4;cursor:not-allowed}
.btn .ico{width:15px;height:15px}
.btn-sm{height:28px;padding:0 10px;font-size:12px;border-radius:7px;gap:6px}
.btn-sm .ico{width:14px;height:14px}
.btn-icon{width:34px;padding:0}
.btn-sm.btn-icon{width:28px}
.btn-quiet{background:transparent;border-color:var(--bd);color:var(--tx2)}
.btn-quiet:hover:not(:disabled){background:var(--s1);color:var(--tx)}
.btn.go{height:40px;padding:0 22px;background:var(--acc);border-color:var(--acc);color:var(--on);font-weight:600;font-size:13.5px}
.btn.go:hover:not(:disabled){background:var(--acc2);border-color:var(--acc2)}
.btn-acc{border-color:var(--acc-bd);background:var(--acc-bg);color:var(--acc2)}
.btn-acc:hover:not(:disabled){background:var(--acc-bg2)}
.btn-danger{border-color:rgba(224,100,88,.5);background:var(--bad-bg);color:var(--bad-tx)}
.btn-danger:hover:not(:disabled){background:rgba(224,100,88,.2)}
.act{display:flex;align-items:center;gap:10px 16px;flex-wrap:wrap;margin-top:20px;padding-top:16px;border-top:1px solid var(--bd)}
.note{font-size:12px;color:var(--mu)}
.job-h{display:flex;align-items:center;gap:9px;min-height:22px}
.job-h b{font-size:14px;font-weight:600;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.job-t{font:400 11.5px var(--num);color:var(--mu);white-space:nowrap}
.prog{height:4px;border-radius:99px;background:rgba(241,239,234,.07);overflow:hidden;margin:12px 0 2px}
.prog i{display:block;height:100%;width:0;border-radius:inherit;background:rgba(226,164,65,.5);transition:width .5s var(--ease)}
.prog.run i{background:linear-gradient(90deg,var(--acc) 0%,var(--acc2) 50%,var(--acc) 100%);background-size:200% 100%;animation:flow 1.6s linear infinite}
@keyframes flow{from{background-position:100% 0}to{background-position:-100% 0}}
.err-box{margin-top:12px;padding:10px 12px;border-radius:10px;background:var(--bad-bg);border:1px solid rgba(224,100,88,.32);color:var(--bad-tx);font-size:12.5px;line-height:1.55;white-space:pre-wrap;word-break:break-word;max-height:168px;overflow:auto}
.logd{margin-top:12px}
pre.log{margin:8px 0 0;padding:10px 12px;background:var(--sunk);border:1px solid var(--bd);border-radius:9px;font:11.5px/1.6 var(--mono);color:#B8B3AA;max-height:220px;overflow:auto;white-space:pre-wrap;word-break:break-word}
.sect{margin-top:20px;padding-top:16px;border-top:1px solid var(--bd)}
.hist-item{padding:12px;border-radius:11px;background:var(--panel);border:1px solid var(--bd);margin-top:10px;transition:border-color .4s,background .4s}
.hist-item.fresh{border-color:var(--acc-bd);background:#221E18}
.hi-h{display:flex;align-items:center;justify-content:space-between;gap:10px}
.hi-t{font-size:13px;font-weight:600;min-width:0;overflow-wrap:anywhere;display:flex;align-items:center;flex-wrap:wrap;gap:4px 8px}
.hi-m{font:400 11px var(--num);color:var(--fa);white-space:nowrap}
.new-tag{font-size:10.5px;font-weight:500;color:var(--acc2);border:1px solid var(--acc-bd);border-radius:999px;padding:0 7px;line-height:18px;white-space:nowrap}
.hi-acts{display:flex;gap:6px;flex-wrap:wrap;margin-top:10px}
.hist-item audio{display:block;width:100%;height:36px;margin-top:10px}
.hist-item video,.hist-item img.media{display:block;width:100%;max-height:300px;margin-top:10px;border-radius:9px;background:#000;object-fit:contain}
.hist-item img.media.alpha{background:repeating-conic-gradient(#262421 0% 25%,#1A1917 0% 50%) 50%/16px 16px}
.stem{display:flex;align-items:center;gap:10px;margin-top:8px}
.stem-k{width:34px;font-size:12px;color:var(--mu);flex-shrink:0}
.stem audio{flex:1;min-width:0;height:32px;margin:0}
.empty{padding:22px 14px;text-align:center;color:var(--mu);font-size:12.5px;line-height:1.6;border:1px dashed var(--bd2);border-radius:11px;margin-top:10px}
.tag{display:inline-flex;align-items:center;height:20px;padding:0 7px;border-radius:999px;font-size:11px;border:1px solid var(--bd2);color:var(--tx2);white-space:nowrap}
.tag.ok{color:var(--ok);border-color:rgba(98,200,142,.35)}
@media(max-width:920px){.grid{grid-template-columns:minmax(0,1fr)}}
@media(max-width:640px){
  .wrap{padding:16px 14px 48px}.hd{align-items:flex-start}.hd h1{font-size:18px}
  .card{padding:14px 14px 16px;border-radius:12px}.tabs{width:100%}.tb{padding:0 12px}.tb small{display:none}
  .cols3{grid-template-columns:repeat(2,minmax(0,1fr))}
}
.grid{grid-template-columns:minmax(0,1.2fr) minmax(0,1fr)}
@media(max-width:960px){.grid{grid-template-columns:minmax(0,1fr)}}
.capbox{margin-top:14px;padding:4px 14px 14px;border-radius:11px;background:var(--panel);border:1px solid var(--bd)}
.capbox .row{margin-top:14px}
.img-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(160px,1fr));gap:10px;margin-top:16px;max-height:560px;overflow:auto;padding-right:2px}
.img-item{background:var(--panel);border:1px solid var(--bd);border-radius:11px;padding:7px;display:flex;flex-direction:column;gap:7px;min-width:0}
.img-item img{width:100%;aspect-ratio:4/3;height:auto;object-fit:cover;border-radius:7px;background:var(--sunk);display:block}
.img-item textarea{font-size:12px;line-height:1.5;min-height:62px;padding:6px 8px;border-radius:7px}
.img-item textarea.saved{border-color:rgba(98,200,142,.6);box-shadow:0 0 0 3px rgba(98,200,142,.12)}
.img-item textarea.nocap{border-style:dashed}
.img-foot{display:flex;justify-content:space-between;align-items:center;gap:6px;font-size:11px;color:var(--fa)}
.img-foot span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.lora-row{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:10px 12px;border-radius:10px;background:var(--panel);border:1px solid var(--bd);margin-top:8px;flex-wrap:wrap}
.lora-row b{font-size:13px;font-weight:600;overflow-wrap:anywhere}
.lora-meta{display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:4px}
.job-in{margin-top:20px;padding-top:16px;border-top:1px solid var(--bd)}
#dsNew{width:190px;flex:0 1 190px}
@media(max-width:640px){#dsNew{flex:1 1 100%;width:100%}}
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
  <header class="hd">
    <div>
      <h1>LoRA 训练 · Qwen Image 2.1</h1>
      <p class="sub">单卡 96 GB 直跑 BF16 · 直接复用 ComfyUI 里的模型权重 · Qwen4 识图自动打标 · 练好的 LoRA 自动入库并备份到 Drive。</p>
    </div>
    <div class="hd-r">
      <span class="pill" id="stPill"><i class="led"></i><span class="t">检测中…</span></span>
      <button class="btn btn-danger" id="btnStop" style="display:none;"><svg class="ico" aria-hidden="true"><use href="#i-stop"/></svg>停止训练</button>
    </div>
  </header>

  <div class="grid solo">
    <!-- 左：数据集与打标 -->
    <section class="card">
      <div class="card-h"><h2><span class="step">01</span>训练图集与打标</h2><span id="dsCnt" class="meta"></span></div>
      <label class="lbl" for="dsSel">数据集</label>
      <div class="row">
        <select id="dsSel" class="grow"></select>
        <input id="dsNew" placeholder="新数据集名，如 my_char" aria-label="新数据集名">
        <button class="btn" id="btnNewDs"><svg class="ico" aria-hidden="true"><use href="#i-plus"/></svg>新建</button>
      </div>
      <div class="row">
        <input type="file" id="upImgs" accept="image/*" multiple hidden>
        <button class="btn" id="btnUpImgs"><svg class="ico" aria-hidden="true"><use href="#i-up"/></svg>上传本地图片</button>
        <button class="btn" id="btnImpQi" title="从 Qwen Image 画廊直接导入最近 15 张，不经过本地"><svg class="ico" aria-hidden="true"><use href="#i-image"/></svg>导入 Qwen Image 最近 15 张</button>
      </div>
      <div class="capbox">
        <div class="cols2">
          <div><label class="lbl" for="capTrig">触发词 <span class="lbl-note">可留空</span></label><input id="capTrig" placeholder="如 my_style"></div>
          <div><label class="lbl" for="capHint">打标侧重</label><input id="capHint" placeholder="如 character face / product"></div>
        </div>
        <div class="row">
          <button class="btn btn-acc" id="btnAutoCap"><svg class="ico" aria-hidden="true"><use href="#i-tag"/></svg>Qwen4 识图自动打标</button>
          <span class="note">只给还没标注的图打标，完成后自动卸载 Qwen4</span>
        </div>
      </div>
      <div id="imgGrid" class="img-grid"></div>
    </section>

    <!-- 右：训练参数、进度、权重库 -->
    <div class="stack">
      <section class="card">
        <div class="card-h"><h2><span class="step">02</span>训练参数</h2></div>
        <div class="cols3">
          <div><label class="lbl" for="tName">LoRA 名称</label><input id="tName" value="my_qwen21_lora"></div>
          <div><label class="lbl" for="tRank">Rank</label><select id="tRank"><option value="16" selected>16 · 通用</option><option value="32">32 · 精细画风</option><option value="64">64 · 极限细节</option></select></div>
          <div><label class="lbl" for="tLr">学习率</label><input id="tLr" value="1e-4"></div>
        </div>
        <div class="cols3">
          <div><label class="lbl" for="tSteps">总步数 <span class="lbl-note">0 = 自动</span></label><input type="number" id="tSteps" value="300" min="0" max="10000"></div>
          <div><label class="lbl" for="tAlgo">算法</label><select id="tAlgo"><option value="lora" selected>LoRA · 通用</option><option value="lokr">LoKr · 高压缩</option><option value="oft">OFT · 保真风格</option></select></div>
          <div><label class="lbl" for="tRes">分辨率</label><select id="tRes"><option value="768">768 · 快</option><option value="1024" selected>1024 · 推荐</option><option value="1280">1280 · 超清</option></select></div>
        </div>
        <div class="act">
          <button class="btn go" id="btnTrain">开始训练</button>
          <span class="note">96 GB 显存一般 10–20 分钟出结果</span>
        </div>
        <div class="job-in" aria-live="polite">
          <div class="job-h"><i class="led" id="jobLed"></i><b id="jobStage">空闲待命</b><span class="job-t" id="jobStat"></span></div>
          <div class="prog"><i id="jobBar"></i></div>
          <div id="jobErr" class="err-box" hidden></div>
          <details class="logd" open hidden><summary><svg class="ico" aria-hidden="true"><use href="#i-chev"/></svg>训练日志 <span class="n"></span></summary><pre id="jobLog" class="log"></pre></details>
        </div>
      </section>

      <section class="card">
        <div class="card-h">
          <h2><span class="step">03</span>LoRA 权重库</h2>
          <button class="btn btn-sm btn-quiet" id="btnRefL"><svg class="ico" aria-hidden="true"><use href="#i-refresh"/></svg>刷新</button>
        </div>
        <div id="loraList"></div>
      </section>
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
  async function api(m, p, b) {
    const r = await fetch(p, { method: m, headers: b ? { "Content-Type": "application/json" } : {}, body: b ? JSON.stringify(b) : undefined });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || ("HTTP " + r.status));
    return d;
  }
  // 右侧任务面板：阶段、进度、错误、可折叠日志
  function renderJob(j, o) {
    o = o || {};
    const run = !!j.running;
    $("jobLed").dataset.s = run ? "busy" : j.error ? "err" : (j.result || j.stage) ? "idle" : "";
    $("jobStage").textContent = run ? (j.stage || "运行中…") : j.error ? "上次任务失败" : (j.stage || "空闲待命");
    $(o.metaId || "jobTime").textContent = o.meta != null ? o.meta : (j.elapsed_s ? j.elapsed_s + " s" : "");
    const pct = run ? Math.max(o.minPct || 12, j.progress || 20) : (j.error ? 0 : (o.donePct != null ? o.donePct : (j.result ? 100 : 0)));
    $("jobBar").style.width = pct + "%";
    $("jobBar").parentNode.classList.toggle("run", run);
    const err = $("jobErr");
    err.hidden = !j.error; err.textContent = j.error || "";
    const logs = j.logs || [];
    const lg = $("jobLog"), wrap = lg.closest("details");
    wrap.hidden = !logs.length;
    const n = wrap.querySelector(".n");
    if (n) n.textContent = logs.length ? logs.length + " 行" : "";
    const txt = logs.slice(-(o.logN || 40)).join("\n");
    if (lg.textContent !== txt) {
      const atBottom = lg.scrollHeight - lg.scrollTop - lg.clientHeight < 28;
      lg.textContent = txt;
      if (atBottom) lg.scrollTop = lg.scrollHeight;
    }
  }
  const KIND = { train: "训练", caption: "打标", "auto-caption": "打标", autocaption: "打标" };
  let curDs = "default_dataset";
  const dsPath = () => "/api/datasets/" + encodeURIComponent(curDs);

  async function loadDatasets(){
    const d = await api("GET", "/api/datasets");
    const list = d.datasets || [];
    const sel = $("dsSel");
    if (!list.length) {
      await api("POST", "/api/datasets", { name: "default_dataset" });
      return loadDatasets();
    }
    if (!list.find(x => x.name === curDs)) curDs = list[0].name;
    sel.innerHTML = "";
    list.forEach(x => {
      const o = new Option(`${x.name}（${x.images} 张 · 已标注 ${x.captioned}）`, x.name);
      if (x.name === curDs) o.selected = true;
      sel.appendChild(o);
    });
    return loadItems();
  }
  async function loadItems(){
    const d = await api("GET", dsPath());
    const items = d.items || [];
    const capped = items.filter(it => (it.caption || "").trim()).length;
    $("dsCnt").textContent = items.length ? `${items.length} 张 · 已标注 ${capped}` : "";
    const grid = $("imgGrid");
    if (!items.length) {
      grid.innerHTML = '<div class="empty" style="grid-column:1/-1">这个数据集还没有图片。上传本地图片，或从 Qwen Image 导入最近的成品；一般 15–40 张就够。</div>';
      return;
    }
    grid.innerHTML = "";
    items.forEach(it => {
      const div = document.createElement("div");
      div.className = "img-item";
      div.innerHTML = `<img src="${esc(it.url)}" alt="" loading="lazy"><textarea placeholder="标注文本，或用上方 Qwen4 自动打标" aria-label="标注 ${esc(it.file)}"></textarea><div class="img-foot"><span title="${esc(it.file)}">${esc(it.file)}</span><button class="btn btn-sm btn-quiet btn-icon" title="删除这张图" aria-label="删除 ${esc(it.file)}">${ICO("i-trash")}</button></div>`;
      const ta = div.querySelector("textarea");
      ta.value = it.caption || "";
      ta.classList.toggle("nocap", !ta.value.trim());
      ta.onchange = async () => {
        try {
          await api("POST", dsPath() + "/caption-edit", { file: it.file, caption: ta.value });
          ta.classList.toggle("nocap", !ta.value.trim());
          ta.classList.add("saved"); setTimeout(() => ta.classList.remove("saved"), 1200);
        } catch (e) { toast("标注保存失败：" + e.message, "err"); }
      };
      const del = div.querySelector("button");
      del.onclick = () => armConfirm(del, "删除？", async () => {
        try { await api("DELETE", dsPath() + "/file?name=" + encodeURIComponent(it.file)); loadDatasets(); }
        catch (e) { toast("删除失败：" + e.message, "err"); }
      });
      grid.appendChild(div);
    });
  }
  $("dsSel").onchange = (e) => { curDs = e.target.value; loadItems().catch(err => toast(err.message, "err")); };
  async function newDs(){
    const n = $("dsNew").value.trim();
    if (!n) { $("dsNew").focus(); return; }
    try {
      const r = await api("POST", "/api/datasets", { name: n });
      curDs = r.name; $("dsNew").value = "";
      await loadDatasets();
      toast("已新建数据集 " + r.name, "ok");
    } catch (e) { toast("新建失败：" + e.message, "err"); }
  }
  $("btnNewDs").onclick = newDs;
  $("dsNew").addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.isComposing) newDs(); });

  $("btnUpImgs").onclick = () => $("upImgs").click();
  $("upImgs").onchange = async (e) => {
    const files = Array.from(e.target.files);
    e.target.value = "";
    if (!files.length) return;
    const b = $("btnUpImgs"), html = b.innerHTML;
    b.disabled = true;
    let ok = 0, bad = 0;
    for (const f of files) {
      b.textContent = `上传中 ${ok + bad + 1}/${files.length}`;
      try {
        const r = await fetch(dsPath() + "/upload?name=" + encodeURIComponent(f.name), { method: "POST", body: await f.arrayBuffer() });
        if (r.ok) ok++; else bad++;
      } catch (err) { bad++; }
    }
    b.disabled = false; b.innerHTML = html;
    toast(bad ? `上传完成 ${ok} 张，失败 ${bad} 张` : `已上传 ${ok} 张`, bad ? "warn" : "ok");
    loadDatasets().catch(() => {});
  };
  $("btnImpQi").onclick = async () => {
    const b = $("btnImpQi"); b.disabled = true;
    try {
      const r = await api("POST", dsPath() + "/import-cloud", { limit: 15 });
      toast("已从 Qwen Image 画廊导入 " + r.imported + " 张", "ok");
      loadDatasets().catch(() => {});
    } catch (e) { toast(e.message, "err"); }
    finally { b.disabled = false; }
  };
  $("btnAutoCap").onclick = async () => {
    try {
      await api("POST", dsPath() + "/auto-caption", {
        trigger: $("capTrig").value.trim(),
        style_hint: $("capHint").value.trim(),
        overwrite: false, unload_after: true,
      });
      toast("已开始自动打标", "ok");
      poll();
    } catch (e) { toast(e.message, "err"); }
  };
  $("btnTrain").onclick = async () => {
    try {
      await api("POST", "/api/train", {
        project: curDs,
        lora_name: $("tName").value.trim() || (curDs + "_lora"),
        rank: Number($("tRank").value || 16),
        lr: $("tLr").value.trim() || "1e-4",
        steps: Number($("tSteps").value || 300),
        algorithm: $("tAlgo").value || "lora",
        resolution: Number($("tRes").value || 1024),
      });
      toast("训练已开始", "ok");
      poll();
    } catch (e) { toast(e.message, "err"); }
  };
  $("btnStop").onclick = () => armConfirm($("btnStop"), "再点一次确认停止", async () => {
    try { await api("POST", "/api/stop", { force: true }); toast("已发送停止指令", "ok"); poll(); }
    catch (e) { toast(e.message, "err"); }
  });

  async function loadLoras(){
    try {
      const d = await api("GET", "/api/loras");
      const list = d.loras || [];
      $("loraList").innerHTML = list.length ? list.map(l =>
        `<div class="lora-row"><div style="min-width:0"><b>${esc(l.name)}</b><div class="lora-meta"><span class="meta">${esc(l.size_mb)} MB · ${esc(l.mtime)}</span>${l.in_comfy ? '<span class="tag ok">已入 ComfyUI</span>' : ""}${l.in_drive ? '<span class="tag">已备份 Drive</span>' : ""}</div></div><a class="btn btn-sm" href="${esc(l.url)}" download>${ICO("i-down")}下载</a></div>`
      ).join("") : '<div class="empty">还没有练好的 LoRA。训练完成后会自动出现在这里，并同步到 ComfyUI。</div>';
    } catch (e) {}
  }
  $("btnRefL").onclick = loadLoras;

  let wasRunning = false;
  async function poll(){
    try {
      const s = await api("GET", "/api/status");
      const j = s.job || {};
      const kind = KIND[j.kind] || j.kind || "任务";
      setPill($("stPill"), j.running ? "busy" : "idle", j.running ? "运行中 · " + kind : "待命 · 未占显存");
      const stop = $("btnStop");
      stop.style.display = j.running ? "" : "none";
      if (!j.running) disarm(stop);
      $("btnTrain").disabled = !!j.running;
      $("btnAutoCap").disabled = !!j.running;
      const stat = [];
      if (j.total_steps) stat.push(`step ${j.step}/${j.total_steps}`);
      if (j.loss !== null && j.loss !== undefined) stat.push(`loss ${j.loss}`);
      if (j.elapsed_s) stat.push(`${j.elapsed_s} s`);
      renderJob(j, { metaId: "jobStat", meta: stat.join(" · "), minPct: 8, donePct: j.progress || 0, logN: 35 });
      if (wasRunning && !j.running) {
        loadDatasets().catch(() => {}); loadLoras();
        toast(j.error ? kind + "失败" : kind + "完成", j.error ? "err" : "ok");
      }
      wasRunning = !!j.running;
    } catch (e) { setPill($("stPill"), "off", "连接中断，重试中…"); }
  }
  loadDatasets().catch(e => toast("数据集读取失败：" + e.message, "err"));
  loadLoras(); poll();
  setInterval(() => { if (!document.hidden) poll(); }, 2500);
})();
</script>
</body></html>
"""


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

    def _read_body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n > 0 else b""

    def _serve_file(self, path: Path):
        if not path.is_file():
            self._json({"error": "not found"}, 404)
            return
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        size = path.stat().st_size
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            with open(path, "rb") as f:
                while True:
                    b = f.read(65536)
                    if not b:
                        break
                    self.wfile.write(b)

    def _start_bg(self, kind: str, project: str, lora_name: str, fn):
        with _lock:
            if _job["running"]:
                raise RuntimeError(f"当前已有任务运行中 ({_job['kind']})")
            _job.update({
                "running": True, "kind": kind, "project": project, "lora_name": lora_name,
                "stage": "启动中…", "progress": 5, "step": 0, "total_steps": 0, "loss": None,
                "started": time.time(), "elapsed_s": 0.0, "error": "", "output_lora": "", "logs": [],
            })

        def _w():
            try:
                out = fn()
                with _lock:
                    _job["stage"] = "完成"
                    _job["progress"] = 100
                    _job["output_lora"] = str(out or "")
                    _job["elapsed_s"] = round(time.time() - _job["started"], 1)
            except Exception as e:
                _log(f"❌ 失败: {e}")
                traceback.print_exc()
                with _lock:
                    _job["stage"] = "失败"
                    _job["error"] = str(e)
            finally:
                with _lock:
                    _job["running"] = False

        threading.Thread(target=_w, daemon=True).start()

    def _handle(self):
        u = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(u.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if path in ("/", "/index.html") and self.command in ("GET", "HEAD"):
                self._send(200, UI_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path.startswith("/datasets/") and self.command in ("GET", "HEAD"):
                fp = (DATASETS_DIR / path[len("/datasets/"):]).resolve()
                if str(fp).startswith(str(DATASETS_DIR.resolve())):
                    self._serve_file(fp)
                    return
                self._json({"error": "forbidden"}, 403)
                return
            if path.startswith("/loras/") and self.command in ("GET", "HEAD"):
                fn = Path(path[len("/loras/"):]).name
                for root in (COMFY_LORAS, LORA_OUT_DIR):
                    for cand in root.rglob(fn):
                        if cand.is_file():
                            self._serve_file(cand)
                            return
                self._json({"error": "not found"}, 404)
                return
            if path == "/api/status" and self.command in ("GET", "HEAD"):
                with _lock:
                    j = dict(_job)
                    if j["running"] and j["started"]:
                        j["elapsed_s"] = round(time.time() - j["started"], 1)
                self._json({
                    "ok": True, "busy": bool(j["running"]), "trainer_ready": TRAINER_PY.exists(),
                    "qwen21_ready": (COMFY_MODELS / "diffusion_models/qwen_image_2.1_bf16.safetensors").exists(),
                    "job": j, "gpu": _query_gpu(),
                })
                return
            if path == "/api/loras" and self.command in ("GET", "HEAD"):
                self._json({"ok": True, "loras": _list_loras()})
                return
            if path == "/api/datasets":
                if self.command in ("GET", "HEAD"):
                    self._json({"ok": True, "datasets": _list_datasets()})
                    return
                if self.command == "POST":
                    b = json.loads(self._read_body().decode("utf-8") or "{}")
                    name = _safe_name(b.get("name") or "dataset")
                    (DATASETS_DIR / name).mkdir(parents=True, exist_ok=True)
                    self._json({"ok": True, "name": name})
                    return
            if path.startswith("/api/datasets/"):
                rest = path[len("/api/datasets/"):]
                parts = rest.split("/", 1)
                proj = _safe_name(parts[0])
                pdir = DATASETS_DIR / proj
                pdir.mkdir(parents=True, exist_ok=True)
                if len(parts) == 1 and self.command in ("GET", "HEAD"):
                    self._json({"ok": True, "name": proj, "items": _get_dataset_items(proj)})
                    return
                sub = parts[1] if len(parts) > 1 else ""
                if sub == "upload" and self.command == "POST":
                    fn = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]", "_", Path((q.get("name") or ["img.png"])[0]).name)
                    dst = pdir / fn
                    dst.write_bytes(self._read_body())
                    self._json({"ok": True, "file": dst.name})
                    return
                if sub == "file" and self.command == "DELETE":
                    fn = Path((q.get("name") or [""])[0]).name
                    fp = (pdir / fn).resolve()
                    if str(fp).startswith(str(pdir.resolve())):
                        fp.unlink(missing_ok=True)
                        fp.with_suffix(".txt").unlink(missing_ok=True)
                    self._json({"ok": True})
                    return
                if sub == "import-cloud" and self.command == "POST":
                    b = json.loads(self._read_body().decode("utf-8") or "{}")
                    lim = max(1, min(50, int(b.get("limit") or 15)))
                    cnt = 0
                    if QI_OUT_DIR.exists():
                        imgs = [p for p in QI_OUT_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
                        for p in sorted(imgs, key=lambda x: x.stat().st_mtime, reverse=True)[:lim]:
                            shutil.copy2(p, pdir / p.name)
                            cnt += 1
                    self._json({"ok": True, "imported": cnt})
                    return
                if sub == "caption-edit" and self.command == "POST":
                    b = json.loads(self._read_body().decode("utf-8") or "{}")
                    fn = Path(str(b.get("file") or "")).name
                    fp = (pdir / fn).resolve()
                    if str(fp).startswith(str(pdir.resolve())) and fp.is_file():
                        fp.with_suffix(".txt").write_text(str(b.get("caption") or "").strip() + "\n", encoding="utf-8")
                    self._json({"ok": True})
                    return
                if sub == "auto-caption" and self.command == "POST":
                    b = json.loads(self._read_body().decode("utf-8") or "{}")
                    self._start_bg(
                        "caption", proj, "",
                        lambda: _auto_caption_worker(
                            proj, str(b.get("trigger") or "").strip(), str(b.get("style_hint") or "").strip(),
                            bool(b.get("overwrite", False)), bool(b.get("unload_after", True)),
                        ),
                    )
                    self._json({"ok": True})
                    return
            if path == "/api/train" and self.command == "POST":
                b = json.loads(self._read_body().decode("utf-8") or "{}")
                proj = _safe_name(b.get("project") or "")
                lname = _safe_name(b.get("lora_name") or f"{proj}_lora")
                self._start_bg("train", proj, lname, lambda: _train_worker(b))
                self._json({"ok": True, "lora_name": lname})
                return
            if path in ("/api/stop", "/api/unload") and self.command == "POST":
                b = json.loads(self._read_body().decode("utf-8") or "{}")
                res = _stop_job(force=bool(b.get("force", path == "/api/stop")))
                self._json(res, 409 if res.get("busy") else 200)
                return
            self._json({"error": f"Not found: {path}"}, 404)
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 400)

    do_GET = do_POST = do_HEAD = do_DELETE = _handle


if __name__ == "__main__":
    print(f"[lora-forge] Listening on http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
