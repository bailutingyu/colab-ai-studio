#!/usr/bin/env python3
"""声音闭环工坊 (Audio Pro Studio, 监听 127.0.0.1:8930)：
  1. 🎵 AI 原创作曲 / 配乐 / 唱歌：ACE-Step 1.5 (acestep-v15-turbo + 5Hz-LM 1.7B)
  2. 🔊 视频自动配 Foley 音效 / 文本生音效：MMAudio (large_44k_v2, 44.1kHz)
  3. 🎛️ 人声 / 伴奏 4 轨分离 + 干声一键入 TTS 克隆声音库：Demucs v4 (htdemucs)

全部引擎按需懒加载，支持 POST /api/unload 一键释放 100% GPU 显存。
"""
from __future__ import annotations

import gc
import http.server
import json
import mimetypes
import os
import re
import shutil
import socketserver
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import urllib.request
import uuid
import wave
from pathlib import Path

os.environ["MPLBACKEND"] = "Agg"
os.environ["HF_HUB_DISABLE_XET"] = "1"

HOST = os.environ.get("AUDIO_PRO_HOST", "127.0.0.1")
PORT = int(os.environ.get("AUDIO_PRO_PORT", "8930"))
WORK = Path("/content/studio_workspace")
PRO = WORK / "audio_pro"
ACE_DIR = PRO / "ACE-Step-1.5"
MMA_DIR = PRO / "MMAudio"
OUT_DIR = WORK / "audio_pro_outputs"
UP_DIR = WORK / "audio_pro_uploads"
TTS_VOICES_DIR = Path("/content/TTS-Console/voices")

OUT_DIR.mkdir(parents=True, exist_ok=True)
UP_DIR.mkdir(parents=True, exist_ok=True)

for p in (str(ACE_DIR), str(MMA_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

_lock = threading.Lock()
_models: dict = {"demucs": None, "ace_dit": None, "ace_llm": None, "mma_net": None, "mma_feat": None, "mma_cfg": None}
_job: dict = {
    "running": False, "id": "", "kind": "", "stage": "空闲待命", "progress": 0,
    "started": 0.0, "elapsed_s": 0.0, "error": "", "result": None, "logs": [],
}


def _log(msg: str) -> None:
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(f"[audio-pro] {line}", flush=True)
    with _lock:
        _job["logs"].append(line)
        _job["logs"] = _job["logs"][-60:]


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
    out = []
    if _models["demucs"] is not None:
        out.append("demucs")
    if _models["ace_dit"] is not None:
        out.append("acestep")
    if _models["mma_net"] is not None:
        out.append("mmaudio")
    return out


def _unload_all(force: bool = False) -> dict:
    with _lock:
        if _job["running"] and not force:
            return {"ok": False, "busy": True, "error": "声音闭环工坊有任务运行中，暂不卸载"}
    before = _query_gpu()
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


def _wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return round(w.getnframes() / float(w.getframerate()), 2)
    except Exception:
        r = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, check=False,
        )
        try:
            return round(float(r.stdout.strip()), 2)
        except Exception:
            return 0.0


def _probe_duration(path: Path) -> float:
    return _wav_duration(path)


def _list_cloud_sources() -> dict:
    videos, audios = [], []
    for root, prefix, tag in (
        (Path("/content/Tela-WebUI/outputs"), "tela", "Tela"),
        (Path("/content/MiniMaxH3-WebUI/outputs"), "video", "H3"),
    ):
        if root.exists():
            for p in sorted(root.rglob("*.mp4"), key=lambda x: x.stat().st_mtime, reverse=True)[:15]:
                videos.append({
                    "label": f"[{tag}] {p.name}",
                    "path": str(p),
                    "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                })
    for root, tag in (
        (OUT_DIR, "AudioPro"),
        (WORK / "direct_tts_outputs", "DirectTTS"),
        (Path("/content/TTS-Console/outputs"), "TTS"),
    ):
        if root.exists():
            for p in sorted(root.rglob("*.wav"), key=lambda x: x.stat().st_mtime, reverse=True)[:15]:
                audios.append({
                    "label": f"[{tag}] {p.parent.name}/{p.name}",
                    "path": str(p),
                    "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                })
    return {"videos": videos[:20], "audios": audios[:20]}


def _safe_local_source(raw_path: str) -> Path:
    p = Path(raw_path).resolve()
    allowed = (
        UP_DIR.resolve(), OUT_DIR.resolve(),
        Path("/content/Tela-WebUI/outputs").resolve(),
        Path("/content/MiniMaxH3-WebUI/outputs").resolve(),
        Path("/content/TTS-Console/outputs").resolve(),
        (WORK / "direct_tts_outputs").resolve(),
    )
    if not p.is_file() or not any(str(p).startswith(str(r)) for r in allowed):
        raise FileNotFoundError(f"找不到允许读取的媒体文件: {raw_path}")
    return p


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


# ── Engine 1: Demucs v4 (4-stem separation) ─────────────────────────────────────

def _run_demucs(job_id: str, params: dict) -> dict:
    import torch
    import soundfile as sf
    from demucs.apply import apply_model
    from demucs.pretrained import get_model

    src = _safe_local_source(params["source_path"])
    jdir = OUT_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    _log(f"加载 Demucs v4 (htdemucs) 准备分离: {src.name}")
    if _models["demucs"] is None:
        _models["demucs"] = get_model("htdemucs").to("cuda").eval()
    model = _models["demucs"]

    # 用 ffmpeg 统一解码为 44.1kHz stereo WAV（兼容 mp4/mp3/m4a/flac/wav）
    wav_in = jdir / "_input_44k.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "2", "-ar", str(model.samplerate), "-c:a", "pcm_s16le", str(wav_in)],
        check=True,
    )
    data, sr = sf.read(str(wav_in), dtype="float32", always_2d=True)  # (T, C)
    wav_in.unlink(missing_ok=True)
    wav_t = torch.from_numpy(data.T).unsqueeze(0).to("cuda")  # (1, 2, T)

    _log("正在 GPU 分离人声 / 鼓点 / 贝斯 / 伴奏 4 轨...")
    with _lock:
        _job["stage"] = "Demucs GPU 分离中…"
        _job["progress"] = 45
    with torch.inference_mode():
        ref = wav_t.mean(0)
        wav_norm = (wav_t - ref.mean()) / (ref.std() + 1e-8)
        sources = apply_model(model, wav_norm, device="cuda", shifts=1, split=True, overlap=0.25, progress=False)[0]
        sources = sources * ref.std() + ref.mean()

    stems = {}
    stem_names = list(model.sources)  # ['drums', 'bass', 'other', 'vocals']
    no_vocals = None
    for idx, name in enumerate(stem_names):
        arr = sources[idx].detach().cpu().numpy().T
        out_p = jdir / f"{name}.wav"
        sf.write(str(out_p), arr, sr)
        stems[name] = f"/outputs/{job_id}/{name}.wav"
        if name != "vocals":
            no_vocals = arr if no_vocals is None else (no_vocals + arr)
    if no_vocals is not None:
        sf.write(str(jdir / "no_vocals.wav"), no_vocals, sr)
        stems["no_vocals"] = f"/outputs/{job_id}/no_vocals.wav"

    dur = _wav_duration(jdir / "vocals.wav")
    return {
        "job_id": job_id,
        "kind": "demucs",
        "title": f"人声分离 · {src.name}",
        "source_name": src.name,
        "duration_s": dur,
        "stems": stems,
        "primary_url": stems.get("vocals", ""),
    }


# ── Engine 2: ACE-Step 1.5 (AI Music / BGM / Song Generation) ───────────────────

def _run_acestep(job_id: str, params: dict) -> dict:
    from acestep.handler import AceStepHandler
    from acestep.llm_inference import LLMHandler
    from acestep.inference import GenerationConfig, GenerationParams, generate_music

    jdir = OUT_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    caption = str(params.get("caption") or "").strip()
    if not caption:
        raise ValueError("请填写音乐风格描述 (caption)")
    instrumental = bool(params.get("instrumental", False))
    lyrics = str(params.get("lyrics") or "").strip()
    if instrumental or not lyrics:
        lyrics = "[Instrumental]"
        instrumental = True
    duration = float(params.get("duration") or 30.0)
    duration = max(10.0, min(240.0, duration))
    steps = max(4, min(50, int(params.get("steps") or 8)))
    bpm = int(params["bpm"]) if params.get("bpm") not in (None, "", 0) else None
    seed = int(params["seed"]) if params.get("seed") not in (None, "") else -1
    use_lm = bool(params.get("use_lm", True))
    vocal_lang = str(params.get("vocal_language") or "zh" if not instrumental else "unknown")

    if _models["ace_dit"] is None:
        _log("首次加载 ACE-Step 1.5 Turbo DiT + VAE + Qwen3-Embedding 到 GPU...")
        with _lock:
            _job["stage"] = "加载 ACE-Step 1.5 模型…"
            _job["progress"] = 20
        dh = AceStepHandler()
        msg, ok = dh.initialize_service(
            project_root=str(ACE_DIR),
            config_path="acestep-v15-turbo",
            device="cuda",
            use_flash_attention=False,
            compile_model=False,
            offload_to_cpu=False,
            offload_dit_to_cpu=False,
        )
        if not ok:
            raise RuntimeError(f"ACE-Step DiT 初始化失败: {msg}")
        _models["ace_dit"] = dh
        _log("ACE-Step 1.5 DiT 就绪")

    lh = None
    if use_lm:
        if _models["ace_llm"] is None:
            _log("加载 ACE-Step 5Hz-LM-1.7B 编曲规划器 (PyTorch 后端)...")
            lh_new = LLMHandler()
            msg, ok = lh_new.initialize(
                checkpoint_dir=str(ACE_DIR / "checkpoints"),
                lm_model_path="acestep-5Hz-lm-1.7B",
                backend="pt",
                device="cuda",
                offload_to_cpu=False,
            )
            if ok:
                _models["ace_llm"] = lh_new
                _log("ACE-Step 5Hz-LM-1.7B 就绪")
            else:
                _log(f"LM 初始化跳过（改用纯 DiT 直出）: {msg}")
        lh = _models["ace_llm"]

    _log(f"开始作曲 ({duration:.0f}s, {steps}步, {'纯器乐' if instrumental else '带人声'})...")
    with _lock:
        _job["stage"] = f"ACE-Step 1.5 作曲中 ({duration:.0f}s)…"
        _job["progress"] = 55

    gp = GenerationParams(
        task_type="text2music",
        caption=caption,
        lyrics=lyrics,
        instrumental=instrumental,
        vocal_language=vocal_lang,
        bpm=bpm,
        duration=duration,
        inference_steps=steps,
        seed=seed,
        thinking=bool(lh is not None),
    )
    gc_cfg = GenerationConfig(
        batch_size=1,
        use_random_seed=(seed < 0),
        seeds=[seed] if seed >= 0 else None,
        audio_format="wav",
    )
    res = generate_music(_models["ace_dit"], lh, gp, gc_cfg, save_dir=str(jdir))
    if not res.success or not res.audios:
        raise RuntimeError(res.error or res.status_message or "ACE-Step 未返回音频")

    raw_audio = Path(res.audios[0]["path"])
    out_wav = jdir / "music.wav"
    out_mp3 = jdir / "music.mp3"
    if raw_audio.resolve() != out_wav.resolve():
        shutil.copy2(raw_audio, out_wav)
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(out_wav), "-c:a", "libmp3lame", "-b:a", "256k", str(out_mp3)], check=True)
    dur = _wav_duration(out_wav)
    return {
        "job_id": job_id,
        "kind": "music",
        "title": f"AI 作曲 · {caption[:26]}",
        "caption": caption,
        "lyrics": lyrics,
        "instrumental": instrumental,
        "duration_s": dur,
        "wav_url": f"/outputs/{job_id}/music.wav",
        "mp3_url": f"/outputs/{job_id}/music.mp3",
        "primary_url": f"/outputs/{job_id}/music.mp3",
    }


# ── Engine 3: MMAudio large_44k_v2 (Video-to-Audio Foley + Text-to-SFX) ─────────

def _run_mmaudio(job_id: str, params: dict) -> dict:
    import torch
    import torchaudio
    from mmaudio.eval_utils import all_model_cfg, generate, load_video
    from mmaudio.model.flow_matching import FlowMatching
    from mmaudio.model.networks import get_my_mmaudio
    from mmaudio.model.utils.features_utils import FeaturesUtils

    jdir = OUT_DIR / job_id
    jdir.mkdir(parents=True, exist_ok=True)

    prompt = str(params.get("prompt") or "").strip()
    neg_prompt = str(params.get("negative_prompt") or "").strip()
    duration = float(params.get("duration") or 8.0)
    steps = max(10, min(50, int(params.get("steps") or 25)))
    cfg_strength = float(params.get("cfg_strength") or 4.5)
    seed = int(params["seed"]) if params.get("seed") not in (None, "") else int(time.time()) % 100000
    video_src = _safe_local_source(params["video_path"]) if params.get("video_path") else None
    mix_original = bool(params.get("mix_original", False))

    if not video_src and not prompt:
        raise ValueError("视频配音效需要选择视频，或输入音效提示词 (prompt)")

    orig_cwd = os.getcwd()
    os.chdir(str(MMA_DIR))
    try:
        if _models["mma_net"] is None:
            _log("首次加载 MMAudio large_44k_v2 (44.1kHz) 到 GPU...")
            with _lock:
                _job["stage"] = "加载 MMAudio large_44k_v2…"
                _job["progress"] = 25
            mcfg = all_model_cfg["large_44k_v2"]
            net = get_my_mmaudio(mcfg.model_name).to("cuda", torch.bfloat16).eval()
            net.load_weights(torch.load(mcfg.model_path, map_location="cuda", weights_only=True))
            feat = FeaturesUtils(
                tod_vae_ckpt=mcfg.vae_path,
                synchformer_ckpt=mcfg.synchformer_ckpt,
                enable_conditions=True,
                mode=mcfg.mode,
                bigvgan_vocoder_ckpt=mcfg.bigvgan_16k_path,
                need_vae_encoder=False,
            ).to("cuda", torch.bfloat16).eval()
            _models["mma_net"] = net
            _models["mma_feat"] = feat
            _models["mma_cfg"] = mcfg
            _log("MMAudio large_44k_v2 就绪")

        mcfg = _models["mma_cfg"]
        seq_cfg = mcfg.seq_cfg
        clip_frames, sync_frames = None, None
        if video_src is not None:
            vid_dur = _probe_duration(video_src)
            if vid_dur > 0:
                duration = min(30.0, vid_dur)
            _log(f"读取视频帧进行视觉-声音对齐 ({video_src.name}, {duration:.1f}s)...")
            vinfo = load_video(video_src, duration)
            clip_frames = vinfo.clip_frames.unsqueeze(0)
            sync_frames = vinfo.sync_frames.unsqueeze(0)
            duration = vinfo.duration_sec

        seq_cfg.duration = duration
        _models["mma_net"].update_seq_lengths(seq_cfg.latent_seq_len, seq_cfg.clip_seq_len, seq_cfg.sync_seq_len)

        _log(f"MMAudio 生成 44.1kHz 同步音效 ({duration:.1f}s, {steps}步)...")
        with _lock:
            _job["stage"] = "MMAudio 生成音效中…"
            _job["progress"] = 60

        rng = torch.Generator(device="cuda").manual_seed(seed)
        fm = FlowMatching(min_sigma=0, inference_mode="euler", num_steps=steps)
        with torch.inference_mode():
            audios = generate(
                clip_frames, sync_frames, [prompt],
                negative_text=[neg_prompt],
                feature_utils=_models["mma_feat"],
                net=_models["mma_net"],
                fm=fm, rng=rng, cfg_strength=cfg_strength,
            )
        audio = audios.float().cpu()[0]
        out_wav = jdir / "sfx.wav"
        torchaudio.save(str(out_wav), audio, seq_cfg.sampling_rate)

        out_mp4_url = ""
        if video_src is not None:
            out_mp4 = jdir / "video_with_sfx.mp4"
            if mix_original:
                # 尝试将原音轨与新 Foley 音效柔和混音；若原视频无音轨则直接替换
                r = subprocess.run(
                    [
                        "ffmpeg", "-y", "-v", "error", "-i", str(video_src), "-i", str(out_wav),
                        "-filter_complex", "[0:a]volume=0.85[a0];[1:a]volume=0.65[a1];[a0][a1]amix=inputs=2:duration=shortest[aout]",
                        "-map", "0:v:0", "-map", "[aout]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out_mp4),
                    ],
                    capture_output=True, text=True,
                )
                if r.returncode != 0:
                    subprocess.run(
                        ["ffmpeg", "-y", "-v", "error", "-i", str(video_src), "-i", str(out_wav),
                         "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out_mp4)],
                        check=True,
                    )
            else:
                subprocess.run(
                    ["ffmpeg", "-y", "-v", "error", "-i", str(video_src), "-i", str(out_wav),
                     "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-shortest", str(out_mp4)],
                    check=True,
                )
            out_mp4_url = f"/outputs/{job_id}/video_with_sfx.mp4"

        return {
            "job_id": job_id,
            "kind": "sfx",
            "title": f"视频配音效 · {video_src.name}" if video_src else f"SFX · {prompt[:24]}",
            "prompt": prompt,
            "duration_s": round(duration, 2),
            "wav_url": f"/outputs/{job_id}/sfx.wav",
            "video_url": out_mp4_url,
            "primary_url": out_mp4_url or f"/outputs/{job_id}/sfx.wav",
        }
    finally:
        os.chdir(orig_cwd)


def _start_job(kind: str, params: dict) -> str:
    with _lock:
        if _job["running"]:
            raise RuntimeError(f"当前已有任务运行中 ({_job['kind']})，请稍候")
        jid = f"{kind}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
        _job.update({
            "running": True, "id": jid, "kind": kind, "stage": "准备中…", "progress": 5,
            "started": time.time(), "elapsed_s": 0.0, "error": "", "result": None, "logs": [],
        })

    def _worker():
        try:
            if kind == "demucs":
                res = _run_demucs(jid, params)
            elif kind == "music":
                res = _run_acestep(jid, params)
            elif kind == "sfx":
                res = _run_mmaudio(jid, params)
            else:
                raise ValueError(f"未知任务类型: {kind}")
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


def _vocals_to_tts(job_id: str, name: str) -> dict:
    jid = re.sub(r"[^A-Za-z0-9_\-]", "", job_id)
    src = OUT_DIR / jid / "vocals.wav"
    if not src.is_file():
        raise FileNotFoundError(f"找不到分离人声文件: {jid}/vocals.wav")
    vid = re.sub(r"[^A-Za-z0-9_\-]+", "-", f"demucs-{jid[-8:]}").strip("-").lower()
    vdir = TTS_VOICES_DIR / vid
    vdir.mkdir(parents=True, exist_ok=True)
    ref_wav = vdir / "ref.wav"
    # 提取前 10 秒干净人声，去首尾静音并归一化
    subprocess.run(
        [
            "ffmpeg", "-y", "-v", "error", "-i", str(src),
            "-af", "silenceremove=start_periods=1:start_silence=0.1:start_threshold=-40dB,loudnorm=I=-16:TP=-1.5",
            "-t", "10", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(ref_wav),
        ],
        check=True,
    )
    dur = _wav_duration(ref_wav)
    # 尝试调用本机 WhisperX 自动转写参考文本
    transcript = ""
    try:
        b = "----DemucsAsr" + uuid.uuid4().hex
        body = (
            f"--{b}\r\nContent-Disposition: form-data; name=\"sequential\"\r\n\r\n1\r\n"
            f"--{b}\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"ref.wav\"\r\nContent-Type: audio/wav\r\n\r\n"
        ).encode() + ref_wav.read_bytes() + f"\r\n--{b}--\r\n".encode()
        req = urllib.request.Request("http://127.0.0.1:9911/transcribe", data=body, headers={"Content-Type": f"multipart/form-data; boundary={b}"}, method="POST")
        with urllib.request.urlopen(req, timeout=120) as r:
            transcript = str(json.loads(r.read().decode("utf-8")).get("text") or "").strip()
    except Exception:
        pass
    meta = {
        "id": vid,
        "name": (name or f"分离人声_{jid[-5:]}").strip(),
        "duration_s": dur,
        "transcript": transcript,
        "source": f"demucs:{jid}",
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (vdir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "voice": meta}


UI_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>音乐与音效 · Audio</title>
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
      <h1>音乐、音效与音轨分离</h1>
      <p class="sub">ACE-Step 1.5 原创作曲 · MMAudio 44.1 kHz 视频配音效 · Demucs v4 人声分离。模型按需加载，空闲时不占显存。</p>
    </div>
    <div class="hd-r">
      <span class="pill" id="stPill"><i class="led"></i><span class="t">检测中…</span></span>
      <button class="btn" id="btnUnload" title="卸载已加载的音频模型，归还显存"><svg class="ico" aria-hidden="true"><use href="#i-eraser"/></svg>释放显存</button>
    </div>
  </header>

  <nav class="tabs" role="tablist" aria-label="功能">
    <button class="tb on" data-t="music" role="tab" aria-selected="true">作曲 / 配乐 <small>ACE-Step 1.5</small></button>
    <button class="tb" data-t="sfx" role="tab" aria-selected="false">视频配音效 <small>MMAudio</small></button>
    <button class="tb" data-t="demucs" role="tab" aria-selected="false">人声 / 伴奏分离 <small>Demucs v4</small></button>
  </nav>

  <div class="grid">
    <section class="card">
      <!-- 1. ACE-Step 1.5 -->
      <div class="pane on" id="p-music">
        <label class="lbl" for="mCap">风格、情绪与乐器 <span class="lbl-note">中英文都可以</span></label>
        <textarea id="mCap" rows="3" placeholder="例：cinematic warm orchestral piano and strings, hopeful emotional film score, 92 BPM"></textarea>
        <div class="presets">
          <span class="presets-l">预设</span>
          <button type="button" class="chip" data-cap="cinematic epic orchestral film score, emotional piano, sweeping strings, subtle taiko percussion, warm atmosphere" data-inst="1">电影史诗配乐</button>
          <button type="button" class="chip" data-cap="Chinese guofeng instrumental, guzheng, bamboo flute, gentle rain ambience, peaceful healing, 78 BPM" data-inst="1">国风治愈 BGM</button>
          <button type="button" class="chip" data-cap="cyberpunk synthwave electronic, driving bassline, neon night atmosphere, punchy drums, 118 BPM" data-inst="1">赛博朋克电子</button>
          <button type="button" class="chip" data-cap="Mandarin pop ballad, gentle female vocal, acoustic guitar and soft piano, warm studio production, 88 BPM" data-inst="0" data-lyr="[verse]\n夜色落进咖啡杯底\n霓虹映着未完的梦境\n[chorus]\n风轻轻吹过城市的边际\n把所有星光唱给你听">中文女声演唱</button>
        </div>
        <div class="lbl-row">
          <label class="lbl" for="mLyr">歌词</label>
          <label class="chk"><input type="checkbox" id="mInst" checked> 纯器乐（无人声）</label>
        </div>
        <textarea id="mLyr" rows="4" placeholder="[verse]&#10;第一段歌词…&#10;[chorus]&#10;副歌歌词…&#10;&#10;填了歌词会自动取消「纯器乐」"></textarea>
        <div class="cols3">
          <div><label class="lbl" for="mDur">时长（秒）</label><input type="number" id="mDur" value="30" min="10" max="240"></div>
          <div><label class="lbl" for="mSteps">推理步数 <span class="lbl-note">Turbo 8</span></label><input type="number" id="mSteps" value="8" min="4" max="50"></div>
          <div><label class="lbl" for="mBpm">BPM</label><input type="number" id="mBpm" placeholder="自动"></div>
        </div>
        <div class="act">
          <button class="btn go" id="btnGenMusic">开始作曲</button>
          <label class="chk" title="用 5Hz-LM 1.7B 先规划编曲结构，再生成音频"><input type="checkbox" id="mLm" checked> 智能编曲（5Hz-LM 1.7B）</label>
        </div>
      </div>

      <!-- 2. MMAudio -->
      <div class="pane" id="p-sfx">
        <label class="lbl" for="sCloudVid">视频来源 <span class="lbl-note">不选视频就按文字描述生成音效</span></label>
        <div class="row">
          <select id="sCloudVid" class="grow"><option value="">不选视频 · 纯文字生成音效</option></select>
          <input type="file" id="sFile" accept="video/*" hidden>
          <button class="btn" id="btnUpVid"><svg class="ico" aria-hidden="true"><use href="#i-up"/></svg>上传视频</button>
          <button class="btn btn-icon" id="btnRefSrc" title="刷新云端素材" aria-label="刷新云端素材"><svg class="ico" aria-hidden="true"><use href="#i-refresh"/></svg></button>
        </div>
        <div id="sUpHint" class="hint"></div>
        <label class="lbl" for="sPrompt">音效描述 <span class="lbl-note">英文效果最好；选了视频时写想强化的声音</span></label>
        <textarea id="sPrompt" rows="3" placeholder="例：heavy rain hitting neon street asphalt, distant thunder, soft footsteps on wet stone"></textarea>
        <div class="presets">
          <span class="presets-l">预设</span>
          <button type="button" class="chip" data-sp="heavy rain falling on city street, distant soft thunder, cinematic ambient">雨夜雷声</button>
          <button type="button" class="chip" data-sp="crisp mechanical keyboard typing clicks in a quiet sunlit wooden room">机械键盘</button>
          <button type="button" class="chip" data-sp="cinematic whoosh transition impact followed by warm deep sub bass">电影转场冲击</button>
        </div>
        <div class="cols3">
          <div><label class="lbl" for="sDur">时长（秒）<span class="lbl-note">纯文字时</span></label><input type="number" id="sDur" value="8" min="2" max="25"></div>
          <div><label class="lbl" for="sSteps">采样步数</label><input type="number" id="sSteps" value="25" min="10" max="50"></div>
          <div><label class="lbl" for="sCfg">CFG 强度</label><input type="number" id="sCfg" value="4.5" step="0.5" min="1" max="10"></div>
        </div>
        <div class="act">
          <button class="btn go" id="btnGenSfx">生成音效</button>
          <label class="chk"><input type="checkbox" id="sMix"> 保留原视频声音并混音</label>
        </div>
      </div>

      <!-- 3. Demucs -->
      <div class="pane" id="p-demucs">
        <label class="lbl" for="dCloudSrc">音频或视频来源 <span class="lbl-note">MP3 / WAV / MP4 都行</span></label>
        <div class="row">
          <select id="dCloudSrc" class="grow"><option value="">选择云端素材，或上传本地文件</option></select>
          <input type="file" id="dFile" accept="audio/*,video/*" hidden>
          <button class="btn" id="btnUpAud"><svg class="ico" aria-hidden="true"><use href="#i-up"/></svg>上传音视频</button>
        </div>
        <div id="dUpHint" class="hint"></div>
        <p class="tip">用 <b>Demucs v4（htdemucs）</b>拆出人声、伴奏、鼓、贝斯和其他器乐。分离完成后，结果里的<b>「人声存入 TTS 声音库」</b>会自动截取 10 秒干净人声，并用 WhisperX 转写参考文本，可直接用于声音克隆。</p>
        <div class="act">
          <button class="btn go" id="btnRunDemucs">开始分离</button>
        </div>
      </div>
    </section>

    <!-- 右侧：任务状态与历史 -->
    <section class="card" aria-live="polite">
      <div class="job-h"><i class="led" id="jobLed"></i><b id="jobStage">空闲待命</b><span class="job-t" id="jobTime"></span></div>
      <div class="prog"><i id="jobBar"></i></div>
      <div id="jobErr" class="err-box" hidden></div>
      <details class="logd" hidden><summary><svg class="ico" aria-hidden="true"><use href="#i-chev"/></svg>运行日志 <span class="n"></span></summary><pre id="jobLog" class="log"></pre></details>
      <div class="sect">
        <div class="card-h">
          <h3>最近生成</h3>
          <button class="btn btn-sm btn-quiet" id="btnRefHist"><svg class="ico" aria-hidden="true"><use href="#i-refresh"/></svg>刷新</button>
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
  const KIND = { music: "作曲", sfx: "音效", demucs: "分离", separate: "分离" };
  const STEM = { vocals: "人声", no_vocals: "伴奏", drums: "鼓", bass: "贝斯", other: "其他" };
  async function uploadRaw(file){
    const r = await fetch("/api/upload?name=" + encodeURIComponent(file.name), { method: "POST", body: await file.arrayBuffer() });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(d.error || "上传失败");
    return d.path;
  }

  document.querySelectorAll(".tb").forEach(b => b.onclick = () => {
    document.querySelectorAll(".tb").forEach(x => { x.classList.toggle("on", x === b); x.setAttribute("aria-selected", x === b ? "true" : "false"); });
    ["music","sfx","demucs"].forEach(k => $("p-" + k).classList.toggle("on", k === b.dataset.t));
  });

  // 作曲：纯器乐与歌词联动
  function syncInst(){ $("mLyr").classList.toggle("dim", $("mInst").checked); }
  $("mInst").onchange = syncInst;
  $("mLyr").addEventListener("input", () => {
    if ($("mLyr").value.trim() && $("mInst").checked) { $("mInst").checked = false; syncInst(); }
  });
  document.querySelectorAll(".chip[data-cap]").forEach(c => c.onclick = () => {
    $("mCap").value = c.dataset.cap;
    $("mInst").checked = c.dataset.inst === "1";
    $("mLyr").value = (c.dataset.lyr || "").replace(/\\n/g, "\n");
    syncInst();
  });
  syncInst();
  document.querySelectorAll(".chip[data-sp]").forEach(c => c.onclick = () => { $("sPrompt").value = c.dataset.sp; });

  // 云端素材下拉：保留本地上传项与当前选择
  function fillOpts(sel, list, placeholder, fmt){
    const keep = sel.value;
    const local = Array.from(sel.options).filter(o => o.dataset.local);
    sel.innerHTML = "";
    sel.appendChild(new Option(placeholder, ""));
    local.forEach(o => sel.appendChild(o));
    list.forEach(v => sel.appendChild(new Option(fmt(v), v.path)));
    if (Array.from(sel.options).some(o => o.value === keep)) sel.value = keep;
  }
  async function loadSources(){
    const s = await api("GET", "/api/cloud-sources");
    fillOpts($("sCloudVid"), s.videos || [], "不选视频 · 纯文字生成音效", v => v.label + "（" + v.size_mb + " MB）");
    fillOpts($("dCloudSrc"), (s.videos || []).concat(s.audios || []), "选择云端素材，或上传本地文件", v => v.label);
  }
  $("btnRefSrc").onclick = async () => {
    try { await loadSources(); toast("云端素材已刷新", "ok"); } catch (e) { toast("刷新失败：" + e.message, "err"); }
  };
  function bindUpload(btnId, inpId, selId, hintId){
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
  bindUpload("btnUpVid", "sFile", "sCloudVid", "sUpHint");
  bindUpload("btnUpAud", "dFile", "dCloudSrc", "dUpHint");

  async function submit(btn, path, body){
    btn.disabled = true;
    try { await api("POST", path, body); toast("已提交，开始运行", "ok"); poll(); }
    catch (e) { toast(e.message, "err"); btn.disabled = false; }
  }
  $("btnGenMusic").onclick = () => submit($("btnGenMusic"), "/api/music", {
    caption: $("mCap").value.trim(),
    lyrics: $("mLyr").value.trim(),
    instrumental: $("mInst").checked,
    duration: Number($("mDur").value || 30),
    steps: Number($("mSteps").value || 8),
    bpm: $("mBpm").value || null,
    use_lm: $("mLm").checked,
  });
  $("btnGenSfx").onclick = () => submit($("btnGenSfx"), "/api/sfx", {
    video_path: $("sCloudVid").value || "",
    prompt: $("sPrompt").value.trim(),
    duration: Number($("sDur").value || 8),
    steps: Number($("sSteps").value || 25),
    cfg_strength: Number($("sCfg").value || 4.5),
    mix_original: $("sMix").checked,
  });
  $("btnRunDemucs").onclick = () => {
    const sp = $("dCloudSrc").value;
    if (!sp) { toast("先选一个云端素材，或上传本地音视频", "warn"); $("dCloudSrc").focus(); return; }
    submit($("btnRunDemucs"), "/api/separate", { source_path: sp });
  };
  $("btnUnload").onclick = async () => {
    const b = $("btnUnload");
    b.disabled = true;
    try { const r = await api("POST", "/api/unload", {}); toast("已释放显存 " + gb(r.freed_vram_mib) + " GB", "ok"); poll(); }
    catch (e) { toast(e.message, "err"); }
    finally { b.disabled = false; }
  };

  function head(r, fresh){
    return `<div class="hi-h"><div class="hi-t">${esc(r.title)}${fresh ? '<span class="new-tag">刚完成</span>' : ""}</div><span class="hi-m">${esc(r.duration_s || 0)} s</span></div>`;
  }
  function dl(url, label){ return url ? `<a class="btn btn-sm" href="${esc(url)}" download>${ICO("i-down")}${label}</a>` : ""; }
  function renderResultCard(r, fresh){
    if (!r) return "";
    const cls = "hist-item" + (fresh ? " fresh" : "");
    if (r.kind === "demucs") {
      const s = r.stems || {};
      return `<div class="${cls}">${head(r, fresh)}`
        + Object.keys(STEM).filter(k => s[k]).map(k =>
          `<div class="stem"><span class="stem-k">${STEM[k]}</span><audio controls preload="none" src="${esc(s[k])}"></audio><a class="btn btn-sm btn-icon" href="${esc(s[k])}" download title="下载${STEM[k]}" aria-label="下载${STEM[k]}">${ICO("i-down")}</a></div>`
        ).join("")
        + `<div class="hi-acts"><button class="btn btn-sm btn-acc" data-vocals="${esc(r.job_id)}">${ICO("i-send")}人声存入 TTS 声音库</button></div></div>`;
    }
    if (r.kind === "sfx" && r.video_url) {
      return `<div class="${cls}">${head(r, fresh)}<video controls preload="metadata" src="${esc(r.video_url)}"></video><div class="hi-acts">${dl(r.video_url, "带音效 MP4")}${dl(r.wav_url, "纯音效 WAV")}</div></div>`;
    }
    return `<div class="${cls}">${head(r, fresh)}<audio controls preload="metadata" src="${esc(r.primary_url)}"></audio><div class="hi-acts">${dl(r.wav_url, "WAV")}${dl(r.mp3_url, "MP3")}</div></div>`;
  }
  document.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-vocals]");
    if (!b) return;
    b.disabled = true;
    try {
      const r = await api("POST", "/api/vocals-to-tts", { job_id: b.dataset.vocals });
      toast("已存入 TTS 声音库：" + r.voice.name + (r.voice.transcript ? "。参考文本：" + r.voice.transcript : ""), "ok");
    } catch (err) { toast("导入失败：" + err.message, "err"); }
    finally { b.disabled = false; }
  });

  async function loadHist(fresh){
    try {
      const d = await api("GET", "/api/history");
      const items = (d.items || []).slice(0, 8);
      $("histBox").innerHTML = items.length
        ? items.map((r, i) => renderResultCard(r, fresh && i === 0)).join("")
        : '<div class="empty">还没有作品。左边选一个功能开始生成，结果会出现在这里。</div>';
    } catch (e) {}
  }
  $("btnRefHist").onclick = () => loadHist(false);

  let lastDoneId = null;
  async function poll(){
    try {
      const s = await api("GET", "/api/status");
      const lm = s.loaded_models || [];
      const j = s.job || {};
      setPill($("stPill"), s.busy ? "busy" : lm.length ? "warm" : "idle",
        s.busy ? "运行中 · " + (KIND[j.kind] || j.kind || "任务") : lm.length ? "已载入 " + lm.join("、") : "待命 · 未占显存");
      renderJob(j);
      if (lastDoneId === null) lastDoneId = j.running ? "" : (j.id || "");
      else if (j.result && j.id !== lastDoneId && !j.running) {
        lastDoneId = j.id;
        loadHist(true);
        toast("任务完成：" + (j.result.title || KIND[j.kind] || ""), "ok");
      }
      ["btnGenMusic","btnGenSfx","btnRunDemucs"].forEach(id => { $(id).disabled = !!j.running; });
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
                rel = path[len("/outputs/"):]
                fp = (OUT_DIR / rel).resolve()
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
                fn = Path((q.get("name") or ["media.bin"])[0]).name
                fn = re.sub(r"[^A-Za-z0-9._\-\u4e00-\u9fff]", "_", fn)
                dst = UP_DIR / f"{int(time.time())}_{uuid.uuid4().hex[:5]}_{fn}"
                dst.write_bytes(self._read_body())
                self._json({"ok": True, "name": dst.name, "path": str(dst)})
                return
            if path == "/api/music" and self.command == "POST":
                body = json.loads(self._read_body().decode("utf-8") or "{}")
                self._json({"ok": True, "job_id": _start_job("music", body)})
                return
            if path == "/api/sfx" and self.command == "POST":
                body = json.loads(self._read_body().decode("utf-8") or "{}")
                self._json({"ok": True, "job_id": _start_job("sfx", body)})
                return
            if path == "/api/separate" and self.command == "POST":
                body = json.loads(self._read_body().decode("utf-8") or "{}")
                self._json({"ok": True, "job_id": _start_job("demucs", body)})
                return
            if path == "/api/vocals-to-tts" and self.command == "POST":
                body = json.loads(self._read_body().decode("utf-8") or "{}")
                self._json(_vocals_to_tts(str(body.get("job_id") or ""), str(body.get("name") or "")))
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
    print(f"[audio-pro] Listening on http://{HOST}:{PORT}", flush=True)
    ThreadingHTTPServer((HOST, PORT), Handler).serve_forever()
