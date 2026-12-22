#!/usr/bin/env python3
"""视频后期升维工坊 (Video Post-Pro Studio, 监听 127.0.0.1:8940)：
  1. ✨ 视频/图像超分：SeedVR2-3B FP8 扩散视频超分 + Real-ESRGAN (写实/动漫) 极速超分
  2. 🎞️ 丝滑补帧：Practical-RIFE v4.25 GPU 光流补帧 (24 -> 48/60fps，保留原音轨)
  3. 🗣️ 精准对口型 / 口播数字人：ByteDance LatentSync 1.6 (512×512 高清唇形，支持视频或单图+TTS音频)
  4. ✂️ 智能主体抠像：BiRefNet 单图透明底 PNG + 视频逐帧绿幕/换背景/透明 WebM

按需懒加载 + 子进程级彻底释显存，支持 POST /api/unload 一键释放 100% GPU 显存。
"""
from __future__ import annotations

import gc
import http.server
import json
import mimetypes
import os
import re
import signal
import shutil
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import urllib.parse
import uuid
from pathlib import Path

os.environ["MPLBACKEND"] = "Agg"
os.environ["HF_HUB_DISABLE_XET"] = "1"

HOST = os.environ.get("POST_PRO_HOST", "127.0.0.1")
PORT = int(os.environ.get("POST_PRO_PORT", "8940"))
WORK = Path("/content/studio_workspace")
POST_DIR = WORK / "video_post"
SEEDVR2_DIR = POST_DIR / "SeedVR2"
RIFE_DIR = POST_DIR / "Practical-RIFE"
LATENT_DIR = POST_DIR / "LatentSync"
ESRGAN_DIR = POST_DIR / "realesrgan_weights"
BIREF_DIR = POST_DIR / "birefnet_model"
OUT_DIR = WORK / "video_post_outputs"
UP_DIR = WORK / "video_post_uploads"

OUT_DIR.mkdir(parents=True, exist_ok=True)
UP_DIR.mkdir(parents=True, exist_ok=True)

_lock = threading.Lock()
_models: dict = {"birefnet": None, "rife": None}
_subproc: subprocess.Popen | None = None
_job: dict = {
    "running": False, "id": "", "kind": "", "stage": "空闲待命", "progress": 0,
    "started": 0.0, "elapsed_s": 0.0, "error": "", "result": None, "logs": [],
}


def _log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(f"[post-pro] {line}", flush=True)
    with _lock:
        _job["logs"].append(line)
        _job["logs"] = _job["logs"][-80:]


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


def _loaded_list() -> list[str]:
    return [k for k, v in _models.items() if v is not None]


def _unload_all(force: bool = False) -> dict:
    global _subproc
    with _lock:
        if _job["running"] and not force:
            return {"ok": False, "busy": True, "error": "视频后期工坊有任务运行中，暂不卸载"}
        sp = _subproc
    before = _query_gpu()
    if sp is not None and sp.poll() is None and force:
        try:
            os.killpg(os.getpgid(sp.pid), signal.SIGKILL)
        except Exception:
            sp.kill()
        _subproc = None
    had = _loaded_list()
    for k in list(_models.keys()):
        _models[k] = None
    gc.collect()
    try:
        import torch
        if torch.cuda.is_available():
            torch.cuda.empty_cache()
            torch.cuda.ipc_collect()
    except Exception:
        pass
    time.sleep(0.5)
    after = _query_gpu()
    return {
        "ok": True,
        "unloaded": had,
        "freed_vram_mib": max(0, before["vram_used_mib"] - after["vram_used_mib"]),
        "vram_used_mib": after["vram_used_mib"],
    }


def _safe_source(raw: str) -> Path:
    p = Path(raw).resolve()
    allowed = (
        UP_DIR.resolve(), OUT_DIR.resolve(),
        Path("/content/Tela-WebUI/outputs").resolve(),
        Path("/content/MiniMaxH3-WebUI/outputs").resolve(),
        Path("/content/QwenImage-WebUI/outputs").resolve(),
        Path("/content/TTS-Console/outputs").resolve(),
        (WORK / "direct_tts_outputs").resolve(),
        (WORK / "audio_pro_outputs").resolve(),
    )
    if not p.is_file() or not any(str(p).startswith(str(r)) for r in allowed):
        raise FileNotFoundError(f"找不到允许读取的云端/上传文件: {raw}")
    return p


def _list_cloud_sources() -> dict:
    videos, images, audios = [], [], []
    for root, tag in (
        (Path("/content/Tela-WebUI/outputs"), "Tela"),
        (Path("/content/MiniMaxH3-WebUI/outputs"), "H3"),
        (WORK / "audio_pro_outputs", "AudioPro"),
        (OUT_DIR, "PostPro"),
    ):
        if root.exists():
            for p in sorted(root.rglob("*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True)[:15]:
                videos.append({"label": f"[{tag}] {p.name}", "path": str(p), "size_mb": round(p.stat().st_size / 1048576, 2)})
    for root, tag in (
        (Path("/content/QwenImage-WebUI/outputs"), "QwenImg"),
        (OUT_DIR, "PostPro"),
    ):
        if root.exists():
            imgs = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
            for p in sorted(imgs, key=lambda x: x.stat().st_mtime, reverse=True)[:15]:
                images.append({"label": f"[{tag}] {p.name}", "path": str(p), "size_mb": round(p.stat().st_size / 1048576, 2)})
    for root, tag in (
        (WORK / "direct_tts_outputs", "DirectTTS"),
        (Path("/content/TTS-Console/outputs"), "TTS"),
        (WORK / "audio_pro_outputs", "AudioPro"),
    ):
        if root.exists():
            auds = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in (".wav", ".mp3")]
            for p in sorted(auds, key=lambda x: x.stat().st_mtime, reverse=True)[:15]:
                audios.append({"label": f"[{tag}] {p.parent.name}/{p.name}", "path": str(p), "size_mb": round(p.stat().st_size / 1048576, 2)})
    return {"videos": videos[:25], "images": images[:25], "audios": audios[:25]}


def _list_history(limit: int = 30) -> list[dict]:
    items = []
    for d in sorted(OUT_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True):
        if not d.is_dir():
            continue
        mp = d / "meta.json"
        if mp.exists():
            try:
                items.append(json.loads(mp.read_text(encoding="utf-8")))
            except Exception:
                pass
        if len(items) >= limit:
            break
    return items


def _probe_video(path: Path) -> dict:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        capture_output=True, text=True, check=False,
    )
    info = {"width": 0, "height": 0, "fps": 24.0, "duration": 0.0, "has_audio": False}
    try:
        j = json.loads(r.stdout)
        info["duration"] = round(float((j.get("format") or {}).get("duration") or 0), 2)
        for s in j.get("streams") or []:
            if s.get("codec_type") == "video" and not info["width"]:
                info["width"] = int(s.get("width") or 0)
                info["height"] = int(s.get("height") or 0)
                fr = str(s.get("r_frame_rate") or "24/1")
                if "/" in fr:
                    a, b = fr.split("/", 1)
                    if float(b) > 0:
                        info["fps"] = round(float(a) / float(b), 3)
            elif s.get("codec_type") == "audio":
                info["has_audio"] = True
    except Exception:
        pass
    return info


def _run_subproc(cmd: list[str], cwd: Path | None = None, env: dict | None = None) -> None:
    global _subproc
    e = os.environ.copy()
    e["TMPDIR"] = "/dev/shm/post_tmp"
    Path("/dev/shm/post_tmp").mkdir(parents=True, exist_ok=True)
    if env:
        e.update(env)
    _log(">>> " + " ".join(str(x) for x in cmd[:8]) + (" ..." if len(cmd) > 8 else ""))
    p = subprocess.Popen(
        cmd, cwd=str(cwd) if cwd else None, env=e,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1, start_new_session=True,
    )
    with _lock:
        _subproc = p
    try:
        assert p.stdout is not None
        for ln in p.stdout:
            s = ln.rstrip()
            if s:
                _log(s[-180:])
        rc = p.wait()
        if rc != 0:
            raise RuntimeError(f"子进程执行失败 (rc={rc})")
    finally:
        with _lock:
            _subproc = None


def _remux_audio(video_no_audio: Path, audio_source: Path, final_mp4: Path) -> None:
    vi = _probe_video(audio_source)
    if vi["has_audio"]:
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(video_no_audio), "-i", str(audio_source),
             "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(final_mp4)],
            check=True,
        )
    else:
        shutil.copy2(video_no_audio, final_mp4)


# ── Engine 1: Upscale (SeedVR2-3B FP8 Diffusion + Real-ESRGAN Fast) ─────────────

def _run_upscale(job_id: str, params: dict) -> dict:
    src = _safe_source(params["source_path"])
    engine = str(params.get("engine") or "seedvr2").lower()
    target_res = max(512, min(2160, int(params.get("target_res") or 1080)))
    scale = max(2, min(4, int(params.get("scale") or 2)))
    model_variant = str(params.get("model") or "x4plus")
    is_img = src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
    jdir = OUT_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    if engine == "seedvr2":
        cli = SEEDVR2_DIR / "inference_cli.py"
        if not cli.exists():
            raise RuntimeError("SeedVR2 尚未安装，请改选 Real-ESRGAN 极速超分")
        ext = ".png" if is_img else ".mp4"
        raw_out = jdir / f"seedvr2_raw{ext}"
        with _lock:
            _job["stage"] = f"SeedVR2-3B FP8 扩散超分 ({target_res}p)…"
            _job["progress"] = 35
        cmd = [
            sys.executable, str(cli), str(src),
            "--output", str(raw_out),
            "--dit_model", "seedvr2_ema_3b_fp8_e4m3fn.safetensors",
            "--model_dir", str(SEEDVR2_DIR / "models"),
            "--resolution", str(target_res),
            "--batch_size", "5" if not is_img else "1",
            "--color_correction", "lab",
        ]
        _run_subproc(cmd, cwd=SEEDVR2_DIR)
        # SeedVR2 有时写到输出目录下自动命名文件，做兜底查找
        cand = raw_out if raw_out.is_file() else next(iter(sorted(jdir.glob(f"*{ext}"), key=lambda x: x.stat().st_mtime, reverse=True)), None)
        if not cand:
            raise RuntimeError("SeedVR2 未产出输出文件")
        if is_img:
            final = jdir / "upscaled.png"
            if cand != final:
                shutil.copy2(cand, final)
            return {
                "job_id": job_id, "kind": "upscale", "media_type": "image",
                "title": f"SeedVR2 超分 {target_res}p · {src.name}",
                "url": f"/outputs/{job_id}/upscaled.png",
            }
        final = jdir / "upscaled.mp4"
        _remux_audio(cand, src, final)
        if cand != final:
            cand.unlink(missing_ok=True)
        vi = _probe_video(final)
        return {
            "job_id": job_id, "kind": "upscale", "media_type": "video",
            "title": f"SeedVR2 超分 {vi['width']}×{vi['height']} · {src.name}",
            "width": vi["width"], "height": vi["height"], "fps": vi["fps"], "duration_s": vi["duration"],
            "url": f"/outputs/{job_id}/upscaled.mp4",
        }

    # Real-ESRGAN GPU 极速超分 (spandrel 通用加载，零 basicsr/torchvision 版本冲突)
    import cv2
    import numpy as np
    import torch
    import spandrel

    w_name = "RealESRGAN_x4plus_anime_6B.pth" if model_variant == "anime" else "RealESRGAN_x4plus.pth"
    w_path = ESRGAN_DIR / w_name
    if not w_path.exists():
        raise FileNotFoundError(f"缺少超分权重: {w_path}")
    _log(f"加载 Real-ESRGAN ({w_name}, scale={scale}x)...")
    with _lock:
        _job["stage"] = f"Real-ESRGAN {scale}x GPU 超分中…"
        _job["progress"] = 35
    desc = spandrel.ModelLoader(device="cuda").load_from_file(str(w_path))
    model = desc.model.eval().to("cuda").half()

    def upscale_bgr(img_bgr: np.ndarray) -> np.ndarray:
        h, w = img_bgr.shape[:2]
        rgb = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        t = torch.from_numpy(rgb).permute(2, 0, 1).unsqueeze(0).to("cuda", dtype=torch.float16)
        # 超过 1280px 做 512px 分块防止显存峰值过高
        with torch.inference_mode():
            if max(h, w) <= 1024:
                out = model(t)
            else:
                tile, pad = 512, 32
                sc = desc.scale
                out = torch.zeros((1, 3, h * sc, w * sc), device="cuda", dtype=torch.float16)
                for y in range(0, h, tile):
                    for x in range(0, w, tile):
                        y0, x0 = max(0, y - pad), max(0, x - pad)
                        y1, x1 = min(h, y + tile + pad), min(w, x + tile + pad)
                        patch = model(t[:, :, y0:y1, x0:x1])
                        oy0, ox0 = (y - y0) * sc, (x - x0) * sc
                        oy1, ox1 = oy0 + min(tile, h - y) * sc, ox0 + min(tile, w - x) * sc
                        out[:, :, y * sc:(y + min(tile, h - y)) * sc, x * sc:(x + min(tile, w - x)) * sc] = patch[:, :, oy0:oy1, ox0:ox1]
        arr = (out.squeeze(0).permute(1, 2, 0).clamp(0, 1).float().cpu().numpy() * 255.0).round().astype(np.uint8)
        bgr = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)
        if scale != desc.scale:
            bgr = cv2.resize(bgr, (w * scale, h * scale), interpolation=cv2.INTER_AREA)
        return bgr

    try:
        if is_img:
            img = cv2.imread(str(src), cv2.IMREAD_COLOR)
            up = upscale_bgr(img)
            out_p = jdir / "upscaled.png"
            cv2.imwrite(str(out_p), up)
            return {
                "job_id": job_id, "kind": "upscale", "media_type": "image",
                "title": f"Real-ESRGAN {scale}x ({up.shape[1]}×{up.shape[0]}) · {src.name}",
                "url": f"/outputs/{job_id}/upscaled.png",
            }
        vi = _probe_video(src)
        cap = cv2.VideoCapture(str(src))
        fps = vi["fps"] or cap.get(cv2.CAP_PROP_FPS) or 24.0
        total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
        raw_mp4 = jdir / "_up_raw.mp4"
        writer = None
        idx = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            up = upscale_bgr(frame)
            if writer is None:
                oh, ow = up.shape[:2]
                writer = subprocess.Popen(
                    ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
                     "-s", f"{ow}x{oh}", "-r", str(fps), "-i", "-",
                     "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p", str(raw_mp4)],
                    stdin=subprocess.PIPE,
                )
            assert writer.stdin is not None
            writer.stdin.write(up.tobytes())
            idx += 1
            if total_f and idx % 15 == 0:
                with _lock:
                    _job["progress"] = min(92, 20 + int(70 * idx / total_f))
        cap.release()
        if writer and writer.stdin:
            writer.stdin.close()
            writer.wait()
        final = jdir / "upscaled.mp4"
        _remux_audio(raw_mp4, src, final)
        raw_mp4.unlink(missing_ok=True)
        vi2 = _probe_video(final)
        return {
            "job_id": job_id, "kind": "upscale", "media_type": "video",
            "title": f"Real-ESRGAN {scale}x ({vi2['width']}×{vi2['height']}) · {src.name}",
            "width": vi2["width"], "height": vi2["height"], "fps": vi2["fps"], "duration_s": vi2["duration"],
            "url": f"/outputs/{job_id}/upscaled.mp4",
        }
    finally:
        del model
        gc.collect()
        torch.cuda.empty_cache()


# ── Engine 2: Practical-RIFE v4.25 Frame Interpolation (24 -> 48/60fps) ─────────

def _run_interpolate(job_id: str, params: dict) -> dict:
    import cv2
    import numpy as np
    import torch
    import torch.nn.functional as F

    src = _safe_source(params["source_path"])
    mult = int(params.get("multiplier") or 2)
    mult = 4 if mult >= 4 else 2
    target_fps = float(params.get("target_fps") or 0)
    jdir = OUT_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    rife_tl = RIFE_DIR / "train_log"
    if not (rife_tl / "flownet.pkl").exists():
        raise FileNotFoundError(f"缺少 RIFE v4.25 权重: {rife_tl}/flownet.pkl")
    if str(RIFE_DIR) not in sys.path:
        sys.path.insert(0, str(RIFE_DIR))

    if _models["rife"] is None:
        _log("加载 Practical-RIFE v4.25 光流补帧模型到 GPU...")
        from train_log.RIFE_HDv3 import Model
        m = Model()
        m.load_model(str(rife_tl), -1)
        m.eval()
        m.device()
        _models["rife"] = m

    model = _models["rife"]
    vi = _probe_video(src)
    cap = cv2.VideoCapture(str(src))
    src_fps = vi["fps"] or cap.get(cv2.CAP_PROP_FPS) or 24.0
    out_fps = target_fps if target_fps >= src_fps else round(src_fps * mult, 2)
    total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    ph = ((h - 1) // 64 + 1) * 64
    pw = ((w - 1) // 64 + 1) * 64
    padding = (0, pw - w, 0, ph - h)

    _log(f"RIFE v4.25 补帧: {w}×{h} {src_fps:.1f}fps -> {out_fps:.1f}fps ({mult}x, 共 {total_f} 帧)...")
    with _lock:
        _job["stage"] = f"RIFE v4.25 补帧 ({src_fps:.0f}→{out_fps:.0f}fps)…"
        _job["progress"] = 25

    def to_tensor(bgr):
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
        t = torch.from_numpy(rgb).permute(2, 0, 1).unsqueeze(0).to("cuda")
        return F.pad(t, padding)

    def to_bgr(t):
        arr = (t[0, :, :h, :w].permute(1, 2, 0).clamp(0, 1).cpu().numpy() * 255.0).round().astype(np.uint8)
        return cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)

    raw_mp4 = jdir / "_rife_raw.mp4"
    writer = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
         "-s", f"{w}x{h}", "-r", str(round(src_fps * mult, 3)), "-i", "-",
         "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p", str(raw_mp4)],
        stdin=subprocess.PIPE,
    )
    assert writer.stdin is not None
    ok, prev = cap.read()
    if not ok:
        raise RuntimeError("无法读取视频帧")
    t_prev = to_tensor(prev)
    idx = 0
    with torch.inference_mode():
        while True:
            ok, nxt = cap.read()
            if not ok:
                writer.stdin.write(prev.tobytes())
                break
            writer.stdin.write(prev.tobytes())
            t_nxt = to_tensor(nxt)
            # 简单切镜检测，防止硬切镜头出现鬼影
            diff = float(torch.mean(torch.abs(t_nxt - t_prev)).item())
            if diff > 0.32:
                for _ in range(mult - 1):
                    writer.stdin.write(prev.tobytes())
            else:
                if mult == 2:
                    mid = model.inference(t_prev, t_nxt, 0.5)
                    writer.stdin.write(to_bgr(mid).tobytes())
                else:
                    for ts in (0.25, 0.5, 0.75):
                        mid = model.inference(t_prev, t_nxt, ts)
                        writer.stdin.write(to_bgr(mid).tobytes())
            prev, t_prev = nxt, t_nxt
            idx += 1
            if total_f and idx % 15 == 0:
                with _lock:
                    _job["progress"] = min(90, 25 + int(65 * idx / total_f))
    cap.release()
    writer.stdin.close()
    writer.wait()

    # 若指定了精确 60fps（如 24->48->60），通过 fps 滤镜精准定帧率并合入原音轨
    final = jdir / "interpolated.mp4"
    if target_fps > 0 and abs(target_fps - src_fps * mult) > 0.5:
        tmp_fps = jdir / "_rife_fps.mp4"
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-i", str(raw_mp4), "-vf", f"fps={target_fps}",
             "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p", str(tmp_fps)],
            check=True,
        )
        _remux_audio(tmp_fps, src, final)
        tmp_fps.unlink(missing_ok=True)
    else:
        _remux_audio(raw_mp4, src, final)
    raw_mp4.unlink(missing_ok=True)

    vi2 = _probe_video(final)
    return {
        "job_id": job_id, "kind": "interpolate", "media_type": "video",
        "title": f"RIFE 补帧 {vi2['fps']:.0f}fps · {src.name}",
        "width": vi2["width"], "height": vi2["height"], "fps": vi2["fps"], "duration_s": vi2["duration"],
        "url": f"/outputs/{job_id}/interpolated.mp4",
    }


# ── Engine 3: ByteDance LatentSync 1.6 (512×512 Lip-Sync / Talking Head) ────────

def _run_lipsync(job_id: str, params: dict) -> dict:
    audio_src = _safe_source(params["audio_path"])
    video_raw = str(params.get("video_path") or "").strip()
    image_raw = str(params.get("image_path") or "").strip()
    if not video_raw and not image_raw:
        raise ValueError("请提供人物视频 (video_path) 或单张人物肖像图 (image_path)")

    steps = max(10, min(40, int(params.get("steps") or 20)))
    guidance = float(params.get("guidance_scale") or 1.5)
    seed = int(params.get("seed") or 1247)
    jdir = OUT_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    # 统一音频为 16k/44.1k 标准 WAV 并测时长
    aud_wav = jdir / "_aud.wav"
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(audio_src), "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(aud_wav)], check=True)
    aud_dur = _probe_video(aud_wav)["duration"] or 5.0

    in_vid = jdir / "_in_25fps.mp4"
    if video_raw:
        vsrc = _safe_source(video_raw)
        src_name = vsrc.name
        # LatentSync 1.6 要求 25fps，若视频短于音频则无缝循环对齐音频时长
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-stream_loop", "-1", "-i", str(vsrc), "-t", f"{aud_dur:.2f}",
             "-r", "25", "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2", "-an",
             "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p", str(in_vid)],
            check=True,
        )
    else:
        isrc = _safe_source(image_raw)
        src_name = isrc.name
        _log(f"单图口播数字人模式：将 {isrc.name} 转为 {aud_dur:.1f}s 25fps 基底视频...")
        subprocess.run(
            ["ffmpeg", "-y", "-v", "error", "-loop", "1", "-i", str(isrc), "-t", f"{aud_dur:.2f}",
             "-r", "25", "-vf", "scale='min(1024,iw)':-2,scale=trunc(iw/2)*2:trunc(ih/2)*2",
             "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p", str(in_vid)],
            check=True,
        )

    out_mp4 = jdir / "lipsync.mp4"
    cfg_yaml = LATENT_DIR / "configs/unet/stage2_512.yaml"
    if not cfg_yaml.exists():
        cfg_yaml = LATENT_DIR / "configs/unet/stage2.yaml"
    ckpt = LATENT_DIR / "checkpoints/latentsync_unet.pt"
    if not ckpt.exists():
        raise FileNotFoundError(f"缺少 LatentSync 1.6 权重: {ckpt}")

    with _lock:
        _job["stage"] = f"LatentSync 1.6 (512p) 精准唇形同步中…"
        _job["progress"] = 45
    cmd = [
        sys.executable, "-m", "scripts.inference",
        "--unet_config_path", str(cfg_yaml),
        "--inference_ckpt_path", str(ckpt),
        "--inference_steps", str(steps),
        "--guidance_scale", str(guidance),
        "--seed", str(seed),
        "--video_path", str(in_vid),
        "--audio_path", str(aud_wav),
        "--video_out_path", str(out_mp4),
    ]
    _run_subproc(cmd, cwd=LATENT_DIR, env={"PYTHONPATH": str(LATENT_DIR)})
    in_vid.unlink(missing_ok=True)
    aud_wav.unlink(missing_ok=True)
    if not out_mp4.is_file():
        raise RuntimeError("LatentSync 未生成输出视频（请确认画面中有清晰正面人脸）")
    vi = _probe_video(out_mp4)
    return {
        "job_id": job_id, "kind": "lipsync", "media_type": "video",
        "title": f"口播对口型 512p · {src_name}",
        "width": vi["width"], "height": vi["height"], "fps": vi["fps"], "duration_s": vi["duration"],
        "url": f"/outputs/{job_id}/lipsync.mp4",
    }


# ── Engine 4: BiRefNet Image & Video Matting / Background Replace ───────────────

def _run_matting(job_id: str, params: dict) -> dict:
    import cv2
    import numpy as np
    import torch
    from PIL import Image
    from torchvision import transforms
    from transformers import AutoModelForImageSegmentation

    src = _safe_source(params["source_path"])
    bg_mode = str(params.get("bg_mode") or "transparent").lower()  # transparent | green | black | white | image
    bg_img_path = _safe_source(params["bg_image_path"]) if params.get("bg_image_path") else None
    is_img = src.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")
    jdir = OUT_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    if _models["birefnet"] is None:
        _log("加载 BiRefNet 高精度主体抠像模型到 GPU...")
        with _lock:
            _job["stage"] = "加载 BiRefNet 模型…"
            _job["progress"] = 20
        m = AutoModelForImageSegmentation.from_pretrained(str(BIREF_DIR), trust_remote_code=True)
        m.to("cuda").eval().half()
        _models["birefnet"] = m

    model = _models["birefnet"]
    tfm = transforms.Compose([
        transforms.Resize((1024, 1024)),
        transforms.ToTensor(),
        transforms.Normalize([0.485, 0.456, 0.406], [0.229, 0.224, 0.225]),
    ])

    def infer_alpha(rgb_np: np.ndarray) -> np.ndarray:
        h, w = rgb_np.shape[:2]
        pil = Image.fromarray(rgb_np)
        inp = tfm(pil).unsqueeze(0).to("cuda", dtype=torch.float16)
        with torch.inference_mode():
            preds = model(inp)[-1].sigmoid()
        mask = preds[0].squeeze().float().cpu().numpy()
        return cv2.resize(mask, (w, h), interpolation=cv2.INTER_LINEAR)

    def composite_rgb(rgb_np: np.ndarray, alpha: np.ndarray, bg_rgb: np.ndarray) -> np.ndarray:
        a = alpha[:, :, None]
        out = rgb_np.astype(np.float32) * a + bg_rgb.astype(np.float32) * (1.0 - a)
        return np.clip(out, 0, 255).astype(np.uint8)

    if is_img:
        pil = Image.open(src).convert("RGB")
        rgb = np.array(pil)
        alpha = infer_alpha(rgb)
        if bg_mode == "transparent":
            rgba = np.dstack([rgb, (alpha * 255).clip(0, 255).astype(np.uint8)])
            out_p = jdir / "cutout.png"
            Image.fromarray(rgba, mode="RGBA").save(str(out_p))
        else:
            h, w = rgb.shape[:2]
            if bg_mode == "image" and bg_img_path:
                bg_np = np.array(Image.open(bg_img_path).convert("RGB").resize((w, h), Image.Resampling.LANCZOS))
            else:
                col = {"green": (0, 255, 0), "white": (255, 255, 255), "black": (0, 0, 0)}.get(bg_mode, (0, 255, 0))
                bg_np = np.full((h, w, 3), col, dtype=np.uint8)
            out_p = jdir / "cutout.png"
            Image.fromarray(composite_rgb(rgb, alpha, bg_np)).save(str(out_p))
        return {
            "job_id": job_id, "kind": "matting", "media_type": "image",
            "title": f"BiRefNet 抠图 ({bg_mode}) · {src.name}",
            "url": f"/outputs/{job_id}/cutout.png",
        }

    # 视频逐帧抠像（默认绿幕 MP4 或换自定义背景 MP4）
    if bg_mode == "transparent":
        bg_mode = "green"
    vi = _probe_video(src)
    cap = cv2.VideoCapture(str(src))
    fps = vi["fps"] or cap.get(cv2.CAP_PROP_FPS) or 24.0
    total_f = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    w, h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if bg_mode == "image" and bg_img_path:
        bg_np = np.array(Image.open(bg_img_path).convert("RGB").resize((w, h), Image.Resampling.LANCZOS))
    else:
        col = {"green": (0, 255, 0), "white": (255, 255, 255), "black": (0, 0, 0)}.get(bg_mode, (0, 255, 0))
        bg_np = np.full((h, w, 3), col, dtype=np.uint8)

    with _lock:
        _job["stage"] = f"BiRefNet 视频逐帧抠像 ({bg_mode})…"
        _job["progress"] = 25
    raw_mp4 = jdir / "_mat_raw.mp4"
    writer = subprocess.Popen(
        ["ffmpeg", "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{w}x{h}", "-r", str(fps), "-i", "-",
         "-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p", str(raw_mp4)],
        stdin=subprocess.PIPE,
    )
    assert writer.stdin is not None
    idx = 0
    while True:
        ok, frame_bgr = cap.read()
        if not ok:
            break
        rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
        alpha = infer_alpha(rgb)
        comp = composite_rgb(rgb, alpha, bg_np)
        writer.stdin.write(comp.tobytes())
        idx += 1
        if total_f and idx % 10 == 0:
            with _lock:
                _job["progress"] = min(92, 25 + int(65 * idx / total_f))
    cap.release()
    writer.stdin.close()
    writer.wait()

    final = jdir / "matted.mp4"
    _remux_audio(raw_mp4, src, final)
    raw_mp4.unlink(missing_ok=True)
    vi2 = _probe_video(final)
    return {
        "job_id": job_id, "kind": "matting", "media_type": "video",
        "title": f"BiRefNet 视频抠像 ({bg_mode}) · {src.name}",
        "width": vi2["width"], "height": vi2["height"], "fps": vi2["fps"], "duration_s": vi2["duration"],
        "url": f"/outputs/{job_id}/matted.mp4",
    }


def _start_job(kind: str, params: dict) -> str:
    with _lock:
        if _job["running"]:
            raise RuntimeError(f"当前已有后期任务运行中 ({_job['kind']})，请稍候")
        jid = f"{kind}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
        _job.update({
            "running": True, "id": jid, "kind": kind, "stage": "准备中…", "progress": 5,
            "started": time.time(), "elapsed_s": 0.0, "error": "", "result": None, "logs": [],
        })

    def _worker():
        try:
            if kind == "upscale":
                res = _run_upscale(jid, params)
            elif kind == "interpolate":
                res = _run_interpolate(jid, params)
            elif kind == "lipsync":
                res = _run_lipsync(jid, params)
            elif kind == "matting":
                res = _run_matting(jid, params)
            else:
                raise ValueError(f"未知后期任务: {kind}")
            res["elapsed_s"] = round(time.time() - _job["started"], 2)
            res["created"] = time.strftime("%Y-%m-%d %H:%M:%S")
            (OUT_DIR / jid / "meta.json").write_text(json.dumps(res, ensure_ascii=False, indent=2), encoding="utf-8")
            with _lock:
                _job["stage"] = "完成"
                _job["progress"] = 100
                _job["result"] = res
                _job["elapsed_s"] = res["elapsed_s"]
            _log(f"✅ 任务完成 ({res['elapsed_s']}s)")
        except Exception as e:
            _log(f"❌ 失败: {e}")
            traceback.print_exc()
            with _lock:
                _job["stage"] = "失败"
                _job["error"] = str(e)
        finally:
            with _lock:
                _job["running"] = False

    threading.Thread(target=_worker, daemon=True).start()
    return jid


UI_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>视频后期 · Post</title>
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
.grid{grid-template-columns:minmax(0,1fr) minmax(0,1.1fr)}
@media(max-width:920px){.grid{grid-template-columns:minmax(0,1fr)}}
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
      <h1>视频后期：超分、补帧、对口型、抠像</h1>
      <p class="sub">SeedVR2 扩散超分 · Real-ESRGAN · RIFE v4.25 补帧 · LatentSync 1.6 对口型 · BiRefNet 抠像。素材可直接选云端成片，不用下载；模型按需加载。</p>
    </div>
    <div class="hd-r">
      <span class="pill" id="stPill"><i class="led"></i><span class="t">检测中…</span></span>
      <button class="btn" id="btnRefSrc" title="重新读取 Tela / H3 / Qwen Image / TTS 的云端成品"><svg class="ico" aria-hidden="true"><use href="#i-refresh"/></svg>刷新素材</button>
      <button class="btn" id="btnUnload" title="卸载已加载的后期模型，归还显存"><svg class="ico" aria-hidden="true"><use href="#i-eraser"/></svg>释放显存</button>
    </div>
  </header>

  <nav class="tabs" role="tablist" aria-label="功能">
    <button class="tb on" data-t="upscale" role="tab" aria-selected="true">超分 <small>SeedVR2 · ESRGAN</small></button>
    <button class="tb" data-t="interpolate" role="tab" aria-selected="false">补帧 <small>RIFE 4.25</small></button>
    <button class="tb" data-t="lipsync" role="tab" aria-selected="false">对口型 <small>LatentSync 1.6</small></button>
    <button class="tb" data-t="matting" role="tab" aria-selected="false">抠像 <small>BiRefNet</small></button>
  </nav>

  <div class="grid">
    <section class="card">
      <!-- 1. Upscale -->
      <div class="pane on" id="p-upscale">
        <label class="lbl" for="uSrc">视频或图片 <span class="lbl-note">云端成品（Tela / H3 / Qwen Image）或本地上传</span></label>
        <div class="row">
          <select id="uSrc" class="grow"></select>
          <input type="file" id="uFile" accept="video/*,image/*" hidden>
          <button class="btn" id="btnUpU"><svg class="ico" aria-hidden="true"><use href="#i-up"/></svg>上传</button>
        </div>
        <div id="uHint" class="hint"></div>
        <label class="lbl" for="uEng">超分引擎</label>
        <select id="uEng">
          <option value="seedvr2">SeedVR2-3B FP8 · 扩散级画质，慢</option>
          <option value="realesrgan">Real-ESRGAN · 2× / 4× 极速</option>
        </select>
        <div data-eng="seedvr2">
          <label class="lbl" for="uRes">目标短边分辨率</label>
          <select id="uRes">
            <option value="1080" selected>1080p</option>
            <option value="1440">1440p（2K）</option>
            <option value="2160">2160p（4K）</option>
          </select>
        </div>
        <div class="cols2" data-eng="realesrgan" hidden>
          <div><label class="lbl" for="uScale">放大倍率</label><select id="uScale"><option value="2" selected>2×</option><option value="4">4×</option></select></div>
          <div><label class="lbl" for="uMod">画面风格</label><select id="uMod"><option value="x4plus">写实 / 电影（x4plus）</option><option value="anime">动漫（anime_6B）</option></select></div>
        </div>
        <div class="act"><button class="btn go" id="btnGoU">开始超分</button></div>
      </div>

      <!-- 2. RIFE -->
      <div class="pane" id="p-interpolate">
        <label class="lbl" for="rSrc">视频 <span class="lbl-note">Tela / H3 成片、超分结果或本地 MP4</span></label>
        <div class="row">
          <select id="rSrc" class="grow"></select>
          <input type="file" id="rFile" accept="video/*" hidden>
          <button class="btn" id="btnUpR"><svg class="ico" aria-hidden="true"><use href="#i-up"/></svg>上传</button>
        </div>
        <div id="rHint" class="hint"></div>
        <div class="cols2">
          <div><label class="lbl" for="rMult">插帧倍率</label><select id="rMult"><option value="2" selected>2×（24 → 48 fps）</option><option value="4">4×（24 → 96 fps）</option></select></div>
          <div><label class="lbl" for="rFps">输出帧率</label><select id="rFps"><option value="0">按倍率</option><option value="48">48 fps</option><option value="60" selected>60 fps</option></select></div>
        </div>
        <div class="act"><button class="btn go" id="btnGoR">开始补帧</button></div>
      </div>

      <!-- 3. LatentSync 1.6 -->
      <div class="pane" id="p-lipsync">
        <label class="lbl" for="lFace"><span class="step">01</span>人物视频或人物照片 <span class="lbl-note">照片会做成口播数字人</span></label>
        <div class="row">
          <select id="lFace" class="grow"></select>
          <input type="file" id="lFaceFile" accept="video/*,image/*" hidden>
          <button class="btn" id="btnUpLF"><svg class="ico" aria-hidden="true"><use href="#i-up"/></svg>上传</button>
        </div>
        <div id="lFHint" class="hint"></div>
        <label class="lbl" for="lAud"><span class="step">02</span>驱动配音 <span class="lbl-note">TTS 配音、克隆成品，或上传 WAV / MP3</span></label>
        <div class="row">
          <select id="lAud" class="grow"></select>
          <input type="file" id="lAudFile" accept="audio/*" hidden>
          <button class="btn" id="btnUpLA"><svg class="ico" aria-hidden="true"><use href="#i-up"/></svg>上传</button>
        </div>
        <div id="lAHint" class="hint"></div>
        <div class="cols2">
          <div><label class="lbl" for="lSteps">扩散步数 <span class="lbl-note">推荐 20</span></label><input type="number" id="lSteps" value="20" min="10" max="40"></div>
          <div><label class="lbl" for="lCfg">口型引导强度 <span class="lbl-note">CFG</span></label><input type="number" id="lCfg" value="1.5" step="0.1" min="1.0" max="3.0"></div>
        </div>
        <div class="act"><button class="btn go" id="btnGoL">生成对口型视频</button><span class="note">输出 512p</span></div>
      </div>

      <!-- 4. BiRefNet -->
      <div class="pane" id="p-matting">
        <label class="lbl" for="mSrc">图片或视频 <span class="lbl-note">图片出透明 PNG，视频逐帧处理</span></label>
        <div class="row">
          <select id="mSrc" class="grow"></select>
          <input type="file" id="mFile" accept="image/*,video/*" hidden>
          <button class="btn" id="btnUpM"><svg class="ico" aria-hidden="true"><use href="#i-up"/></svg>上传</button>
        </div>
        <div id="mHint" class="hint"></div>
        <div class="cols2">
          <div>
            <label class="lbl" for="mBg">输出背景</label>
            <select id="mBg">
              <option value="transparent">透明（图片 PNG）/ 绿幕（视频）</option>
              <option value="green">纯绿幕 #00FF00</option>
              <option value="black">纯黑</option>
              <option value="white">纯白</option>
              <option value="image">换成指定背景图</option>
            </select>
          </div>
          <div>
            <label class="lbl" for="mBgImg">背景图 <span class="lbl-note">选「换成指定背景图」时用</span></label>
            <select id="mBgImg" disabled><option value="">（无）</option></select>
          </div>
        </div>
        <div class="act"><button class="btn go" id="btnGoM">开始抠像</button></div>
      </div>
    </section>

    <section class="card" aria-live="polite">
      <div class="job-h"><i class="led" id="jobLed"></i><b id="jobStage">空闲待命</b><span class="job-t" id="jobTime"></span></div>
      <div class="prog"><i id="jobBar"></i></div>
      <div id="jobErr" class="err-box" hidden></div>
      <details class="logd" hidden><summary><svg class="ico" aria-hidden="true"><use href="#i-chev"/></svg>运行日志 <span class="n"></span></summary><pre id="jobLog" class="log"></pre></details>
      <div class="sect">
        <div class="card-h">
          <h3>后期成品</h3>
          <button class="btn btn-sm btn-quiet" id="btnRefH"><svg class="ico" aria-hidden="true"><use href="#i-refresh"/></svg>刷新</button>
        </div>
        <div id="histBox"></div>
      </div>
    </section>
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
  const KIND = { upscale: "超分", interpolate: "补帧", lipsync: "对口型", matting: "抠像" };
  async function uploadRaw(file){
    const r = await fetch("/api/upload?name=" + encodeURIComponent(file.name), { method: "POST", body: await file.arrayBuffer() });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || "上传失败");
    return d.path;
  }
  document.querySelectorAll(".tb").forEach(b => b.onclick = () => {
    document.querySelectorAll(".tb").forEach(x => { x.classList.toggle("on", x === b); x.setAttribute("aria-selected", x === b ? "true" : "false"); });
    ["upscale","interpolate","lipsync","matting"].forEach(k => $("p-" + k).classList.toggle("on", k === b.dataset.t));
  });

  // 超分：只显示当前引擎相关的参数
  function syncEng(){
    const eng = $("uEng").value;
    document.querySelectorAll("[data-eng]").forEach(el => { el.hidden = el.dataset.eng !== eng; });
  }
  $("uEng").onchange = syncEng; syncEng();
  function syncBg(){ $("mBgImg").disabled = $("mBg").value !== "image"; }
  $("mBg").onchange = syncBg; syncBg();

  function fillSel(id, list, placeholder){
    const s = $(id);
    const keep = s.value;
    const local = Array.from(s.options).filter(o => o.dataset.local);
    s.innerHTML = "";
    s.appendChild(new Option(placeholder, ""));
    local.forEach(o => s.appendChild(o));
    list.forEach(x => s.appendChild(new Option(x.label, x.path)));
    if (Array.from(s.options).some(o => o.value === keep)) s.value = keep;
  }
  async function loadSources(){
    const s = await api("GET", "/api/cloud-sources");
    const allMedia = (s.videos || []).concat(s.images || []);
    fillSel("uSrc", allMedia, "选择云端视频或图片…");
    fillSel("rSrc", s.videos || [], "选择云端视频…");
    fillSel("lFace", allMedia, "选择人物视频或人物照片…");
    fillSel("lAud", s.audios || [], "选择驱动配音…");
    fillSel("mSrc", allMedia, "选择要抠像的图片或视频…");
    fillSel("mBgImg", s.images || [], "（无）");
  }
  $("btnRefSrc").onclick = async () => {
    const b = $("btnRefSrc"); b.disabled = true;
    try { await loadSources(); toast("云端素材已刷新", "ok"); } catch (e) { toast("刷新失败：" + e.message, "err"); }
    finally { b.disabled = false; }
  };

  function bindUp(btnId, inpId, selId, hintId){
    $(btnId).onclick = () => $(inpId).click();
    $(inpId).onchange = async (e) => {
      const f = e.target.files[0];
      e.target.value = "";
      if (!f) return;
      const hint = $(hintId);
      hint.className = "hint"; hint.textContent = "正在上传 " + f.name + " …";
      $(btnId).disabled = true;
      try {
        const path = await uploadRaw(f);
        const sel = $(selId);
        const o = new Option("本地上传 · " + f.name, path);
        o.dataset.local = "1";
        sel.insertBefore(o, sel.options[1] || null);
        sel.value = path;
        hint.className = "hint ok"; hint.textContent = "已上传并选中：" + f.name;
      } catch (err) {
        hint.className = "hint err"; hint.textContent = "上传失败：" + err.message;
      } finally { $(btnId).disabled = false; }
    };
  }
  bindUp("btnUpU", "uFile", "uSrc", "uHint");
  bindUp("btnUpR", "rFile", "rSrc", "rHint");
  bindUp("btnUpLF", "lFaceFile", "lFace", "lFHint");
  bindUp("btnUpLA", "lAudFile", "lAud", "lAHint");
  bindUp("btnUpM", "mFile", "mSrc", "mHint");

  async function submit(btn, path, body){
    btn.disabled = true;
    try { await api("POST", path, body); toast("已提交，开始运行", "ok"); poll(); }
    catch (e) { toast(e.message, "err"); btn.disabled = false; }
  }
  function need(selId, msg){
    const v = $(selId).value;
    if (!v) { toast(msg, "warn"); $(selId).focus(); }
    return v;
  }
  $("btnGoU").onclick = () => {
    const sp = need("uSrc", "先选一个素材，或上传本地文件"); if (!sp) return;
    submit($("btnGoU"), "/api/upscale", { source_path: sp, engine: $("uEng").value, target_res: Number($("uRes").value), scale: Number($("uScale").value), model: $("uMod").value });
  };
  $("btnGoR").onclick = () => {
    const sp = need("rSrc", "先选一个视频，或上传本地 MP4"); if (!sp) return;
    submit($("btnGoR"), "/api/interpolate", { source_path: sp, multiplier: Number($("rMult").value), target_fps: Number($("rFps").value) });
  };
  $("btnGoL").onclick = () => {
    const face = need("lFace", "先选人物视频或人物照片"); if (!face) return;
    const aud = need("lAud", "再选一段驱动配音"); if (!aud) return;
    const body = { audio_path: aud, steps: Number($("lSteps").value || 20), guidance_scale: Number($("lCfg").value || 1.5) };
    if (/\.(png|jpe?g|webp)$/i.test(face)) body.image_path = face; else body.video_path = face;
    submit($("btnGoL"), "/api/lipsync", body);
  };
  $("btnGoM").onclick = () => {
    const sp = need("mSrc", "先选一个素材，或上传本地文件"); if (!sp) return;
    const mode = $("mBg").value;
    if (mode === "image" && !$("mBgImg").value) { toast("选了「换成指定背景图」，还需要挑一张背景图", "warn"); $("mBgImg").focus(); return; }
    submit($("btnGoM"), "/api/matting", { source_path: sp, bg_mode: mode, bg_image_path: mode === "image" ? $("mBgImg").value : "" });
  };
  $("btnUnload").onclick = async () => {
    const b = $("btnUnload"); b.disabled = true;
    try { const r = await api("POST", "/api/unload", {}); toast("已释放显存 " + gb(r.freed_vram_mib) + " GB", "ok"); poll(); }
    catch (e) { toast(e.message, "err"); }
    finally { b.disabled = false; }
  };

  function renderCard(r, fresh){
    if (!r || !r.url) return "";
    const media = r.media_type === "image"
      ? `<img class="media alpha" src="${esc(r.url)}" alt="" loading="lazy">`
      : `<video controls preload="metadata" src="${esc(r.url)}"></video>`;
    return `<div class="hist-item${fresh ? " fresh" : ""}"><div class="hi-h"><div class="hi-t">${esc(r.title)}${fresh ? '<span class="new-tag">刚完成</span>' : ""}</div><a class="btn btn-sm" href="${esc(r.url)}" download>${ICO("i-down")}下载</a></div>${media}</div>`;
  }
  async function loadHist(fresh){
    try {
      const d = await api("GET", "/api/history");
      const items = (d.items || []).slice(0, 8);
      $("histBox").innerHTML = items.length
        ? items.map((r, i) => renderCard(r, fresh && i === 0)).join("")
        : '<div class="empty">还没有后期成品。左边选素材开始处理，结果会出现在这里。</div>';
    } catch (e) {}
  }
  $("btnRefH").onclick = () => loadHist(false);

  let lastId = null;
  async function poll(){
    try {
      const s = await api("GET", "/api/status");
      const lm = s.loaded_models || [];
      const j = s.job || {};
      setPill($("stPill"), s.busy ? "busy" : lm.length ? "warm" : "idle",
        s.busy ? "处理中 · " + (KIND[j.kind] || j.kind || "任务") : lm.length ? "已载入 " + lm.join("、") : "待命 · 未占显存");
      renderJob(j, { logN: 25 });
      if (lastId === null) lastId = j.running ? "" : (j.id || "");
      else if (j.result && j.id !== lastId && !j.running) {
        lastId = j.id;
        loadHist(true); loadSources().catch(() => {});
        toast("处理完成：" + (j.result.title || KIND[j.kind] || ""), "ok");
      }
      ["btnGoU","btnGoR","btnGoL","btnGoM"].forEach(id => { $(id).disabled = !!j.running; });
    } catch (e) { setPill($("stPill"), "off", "连接中断，重试中…"); }
  }
  loadSources().catch(() => {}); loadHist(false); poll();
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
        rng = self.headers.get("Range") or ""
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        if m and (m.group(1) or m.group(2)):
            start = int(m.group(1)) if m.group(1) else 0
            end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                with open(path, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        b = f.read(min(65536, left))
                        if not b:
                            break
                        self.wfile.write(b)
                        left -= len(b)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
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

    def _handle(self):
        u = urllib.parse.urlparse(self.path)
        path = urllib.parse.unquote(u.path)
        q = urllib.parse.parse_qs(u.query)
        try:
            if path in ("/", "/index.html") and self.command in ("GET", "HEAD"):
                self._send(200, UI_HTML.encode("utf-8"), "text/html; charset=utf-8")
                return
            if path.startswith("/outputs/") and self.command in ("GET", "HEAD"):
                fp = (OUT_DIR / path[len("/outputs/"):]).resolve()
                if not str(fp).startswith(str(OUT_DIR.resolve())):
                    self._json({"error": "forbidden"}, 403)
                    return
                self._serve_file(fp)
                return
            if path == "/api/status" and self.command in ("GET", "HEAD"):
                with _lock:
                    j = dict(_job)
                    if j["running"] and j["started"]:
                        j["elapsed_s"] = round(time.time() - j["started"], 1)
                self._json({"ok": True, "busy": bool(j["running"]), "loaded_models": _loaded_list(), "job": j, "gpu": _query_gpu()})
                return
            if path == "/api/history" and self.command in ("GET", "HEAD"):
                self._json({"ok": True, "items": _list_history()})
                return
            if path == "/api/cloud-sources" and self.command in ("GET", "HEAD"):
                self._json({"ok": True, **_list_cloud_sources()})
                return
            if path == "/api/upload" and self.command == "POST":
                fn = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]", "_", Path((q.get("name") or ["media.bin"])[0]).name)
                dst = UP_DIR / f"{int(time.time())}_{uuid.uuid4().hex[:5]}_{fn}"
                dst.write_bytes(self._read_body())
                self._json({"ok": True, "name": dst.name, "path": str(dst)})
                return
            if path in ("/api/upscale", "/api/interpolate", "/api/lipsync", "/api/matting") and self.command == "POST":
                kind = path.rsplit("/", 1)[-1]
                body = json.loads(self._read_body().decode("utf-8") or "{}")
                self._json({"ok": True, "job_id": _start_job(kind, body)})
                return
            if path == "/api/unload" and self.command == "POST":
                body = json.loads(self._read_body().decode("utf-8") or "{}")
                res = _unload_all(force=bool(body.get("force", False)))
                self._json(res, 409 if res.get("busy") else 200)
                return
            self._json({"error": f"Not found: {path}"}, 404)
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 400)

    do_GET = do_POST = do_HEAD = do_DELETE = _handle


if __name__ == "__main__":
    print(f"[post-pro] Listening on http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
