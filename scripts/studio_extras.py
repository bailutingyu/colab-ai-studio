#!/usr/bin/env python3
"""AI 创作中枢扩展引擎 (studio_extras.py)：
  1. AI 友好自描述协议：/llms.txt, /openapi.json, /studio/api/skill.md, /.well-known/ai-plugin.json, /ai (/studio/api/manifest)
  2. 免克隆「直接文字配音 + 多人播客对话 + SRT 字幕 + 音频后期工具箱 + 预置内置声线」（零显存 Edge-TTS + ffmpeg）
  3. 跨模块云端零下载直传管道（资产总览、Qwen Image -> Tela/H3、TTS -> Tela/H3）
  4. 统一创作数据 Google Drive 增量备份与恢复（MyDrive/colab-studio-data/）
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
import wave
from pathlib import Path

WORK_DIR = Path("/content/studio_workspace")
IMAGE_OUT_DIR = Path("/content/QwenImage-WebUI/outputs")
VIDEO_OUT_DIR = Path("/content/MiniMaxH3-WebUI/outputs")
TELA_OUT_DIR = Path("/content/Tela-WebUI/outputs")
TTS_CONSOLE_DIR = Path("/content/TTS-Console")
TTS_OUT_DIR = TTS_CONSOLE_DIR / "outputs"
TTS_VOICES_DIR = TTS_CONSOLE_DIR / "voices"
DIRECT_TTS_DIR = WORK_DIR / "direct_tts_outputs"
AUDIO_PRO_OUT_DIR = WORK_DIR / "audio_pro_outputs"
POST_PRO_OUT_DIR = WORK_DIR / "video_post_outputs"
LORA_OUT_DIR = WORK_DIR / "lora_outputs"
LORA_DATASETS_DIR = WORK_DIR / "lora_datasets"
DRIVE_MOUNT = Path("/content/drive/MyDrive")
DRIVE_DATA_DIR = DRIVE_MOUNT / "colab-studio-data"

CURATED_VOICES = [
    # 普通话女声
    {"id": "zh-CN-XiaoxiaoNeural", "name": "晓晓 · 温柔自然女声", "group": "普通话女声", "lang": "zh-CN", "gender": "F", "style": "温暖亲切，适合口播/故事/日常"},
    {"id": "zh-CN-XiaoyiNeural", "name": "晓伊 · 灵动知性女声", "group": "普通话女声", "lang": "zh-CN", "gender": "F", "style": "清晰活泼，适合短视频/科普/解说"},
    # 普通话男声
    {"id": "zh-CN-YunxiNeural", "name": "云希 · 阳光青年男声", "group": "普通话男声", "lang": "zh-CN", "gender": "M", "style": "年轻自然，适合对话/视频号/教程"},
    {"id": "zh-CN-YunjianNeural", "name": "云健 · 磁性解说男声", "group": "普通话男声", "lang": "zh-CN", "gender": "M", "style": "沉稳有力，适合影视解说/纪录片"},
    {"id": "zh-CN-YunyangNeural", "name": "云扬 · 新闻播音男声", "group": "普通话男声", "lang": "zh-CN", "gender": "M", "style": "标准端庄，适合新闻/商业发布"},
    {"id": "zh-CN-YunxiaNeural", "name": "云夏 · 少年清亮男声", "group": "普通话男声", "lang": "zh-CN", "gender": "M", "style": "轻快少年感，适合动漫/儿童故事"},
    # 方言 / 粤语 / 台湾
    {"id": "zh-CN-liaoning-XiaobeiNeural", "name": "晓北 · 东北幽默女声", "group": "方言与港澳台", "lang": "zh-CN", "gender": "F", "style": "地道东北味，适合段子/脱口秀"},
    {"id": "zh-CN-shaanxi-XiaoniNeural", "name": "晓妮 · 陕西特色女声", "group": "方言与港澳台", "lang": "zh-CN", "gender": "F", "style": "陕西腔调，适合剧情/方言创作"},
    {"id": "zh-HK-HiuMaanNeural", "name": "晓曼 · 粤语温柔女声", "group": "方言与港澳台", "lang": "zh-HK", "gender": "F", "style": "香港粤语女声"},
    {"id": "zh-HK-WanLungNeural", "name": "云龙 · 粤语磁性男声", "group": "方言与港澳台", "lang": "zh-HK", "gender": "M", "style": "香港粤语男声"},
    {"id": "zh-TW-HsiaoChenNeural", "name": "晓臻 · 台湾甜美女声", "group": "方言与港澳台", "lang": "zh-TW", "gender": "F", "style": "台湾腔自然女声"},
    {"id": "zh-TW-YunJheNeural", "name": "云哲 · 台湾温和男声", "group": "方言与港澳台", "lang": "zh-TW", "gender": "M", "style": "台湾腔稳重男声"},
    # 英语 / 日语 / 韩语
    {"id": "en-US-EmmaMultilingualNeural", "name": "Emma · 英文自然女声 (多语)", "group": "英语 / 日韩", "lang": "en-US", "gender": "F", "style": "美式自然女声，中英混读极佳"},
    {"id": "en-US-AndrewMultilingualNeural", "name": "Andrew · 英文磁性男声 (多语)", "group": "英语 / 日韩", "lang": "en-US", "gender": "M", "style": "美式播客男声，中英混读极佳"},
    {"id": "en-US-AriaNeural", "name": "Aria · 英文知性女声", "group": "英语 / 日韩", "lang": "en-US", "gender": "F", "style": "标准美式英语女声"},
    {"id": "en-US-GuyNeural", "name": "Guy · 英文纪录片男声", "group": "英语 / 日韩", "lang": "en-US", "gender": "M", "style": "沉稳美式英语男声"},
    {"id": "en-GB-SoniaNeural", "name": "Sonia · 英伦优雅女声", "group": "英语 / 日韩", "lang": "en-GB", "gender": "F", "style": "英式英语女声"},
    {"id": "ja-JP-NanamiNeural", "name": "七海 · 日语自然女声", "group": "英语 / 日韩", "lang": "ja-JP", "gender": "F", "style": "标准日语女声"},
    {"id": "ja-JP-KeitaNeural", "name": "圭太 · 日语青年男声", "group": "英语 / 日韩", "lang": "ja-JP", "gender": "M", "style": "标准日语男声"},
    {"id": "ko-KR-SunHiNeural", "name": "善熙 · 韩语自然女声", "group": "英语 / 日韩", "lang": "ko-KR", "gender": "F", "style": "标准韩语女声"},
]

BUILTIN_CLONE_SEEDS = [
    ("preset-xiaoxiao", "内置·晓晓(温柔女声)", "zh-CN-XiaoxiaoNeural", "春风拂过湖面，阳光洒在安静的小院里，今天真是个适合记录灵感的好日子。"),
    ("preset-yunxi", "内置·云希(阳光男声)", "zh-CN-YunxiNeural", "欢迎来到云端全能创作中枢，不管是写剧本、画分镜还是配音，都能一站搞定。"),
    ("preset-yunjian", "内置·云健(影视解说)", "zh-CN-YunjianNeural", "夜幕降临，雨滴敲打着霓虹闪烁的街角，一场决定命运的较量才刚刚拉开序幕。"),
    ("preset-xiaoyi", "内置·晓伊(灵动女声)", "zh-CN-XiaoyiNeural", "大家好！今天用三分钟带你看懂这套多模态创作流水线，效率直接翻倍。"),
    ("preset-yunyang", "内置·云扬(标准播音)", "zh-CN-YunyangNeural", "本台最新消息，新一代本地与云端协同算力平台已完成全链路测试并正式投入使用。"),
    ("preset-emma", "内置·Emma(英文女声)", "en-US-EmmaMultilingualNeural", "Welcome to the cloud creative studio, where images, video, dialogue, and voice come together seamlessly."),
]

INSTALLED_TTS_ENGINES = ["f5", "index", "voxcpm", "qwen", "vibevoice"]


def _fmt_srt_time(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h = ms // 3600000
    ms %= 3600000
    m = ms // 60000
    ms %= 60000
    s = ms // 1000
    ms %= 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _wav_duration(path: Path) -> float:
    try:
        with wave.open(str(path), "rb") as w:
            return round(w.getnframes() / float(w.getframerate()), 2)
    except Exception:
        return 0.0


def _safe_id(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_\-]", "", str(raw or ""))
    return cleaned[:64]


def _normalize_rate(val: str | int | float | None) -> str:
    if val is None or val == "":
        return "+0%"
    if isinstance(val, (int, float)):
        v = max(-60, min(100, int(round(val))))
        return f"{v:+d}%"
    s = str(val).strip()
    if re.match(r"^[+-]?\d+%$", s):
        return s if s[0] in "+-" else f"+{s}"
    try:
        f = float(s)
        pct = int(round((f - 1.0) * 100)) if 0.4 <= f <= 2.2 else int(round(f))
        pct = max(-60, min(100, pct))
        return f"{pct:+d}%"
    except Exception:
        return "+0%"


def _normalize_pitch(val: str | int | float | None) -> str:
    if val is None or val == "":
        return "+0Hz"
    if isinstance(val, (int, float)):
        v = max(-30, min(30, int(round(val))))
        return f"{v:+d}Hz"
    s = str(val).strip()
    if re.match(r"^[+-]?\d+Hz$", s, re.I):
        num = int(re.sub(r"[^0-9+-]", "", s))
        return f"{max(-30, min(30, num)):+d}Hz"
    try:
        v = max(-30, min(30, int(round(float(s)))))
        return f"{v:+d}Hz"
    except Exception:
        return "+0Hz"


def _normalize_vol(val: str | int | float | None) -> str:
    if val is None or val == "":
        return "+0%"
    if isinstance(val, (int, float)):
        v = max(-50, min(50, int(round(val))))
        return f"{v:+d}%"
    s = str(val).strip()
    if re.match(r"^[+-]?\d+%$", s):
        return s if s[0] in "+-" else f"+{s}"
    return "+0%"


def _run_coro(coro):
    """兼容独立进程与已运行事件循环（如 Colab IPython 内核）的协程执行器。"""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


async def _edge_synth_one(text: str, voice: str, rate: str, pitch: str, volume: str, out_mp3: Path) -> list[dict]:
    import edge_tts

    comm = edge_tts.Communicate(text, voice=voice, rate=rate, pitch=pitch, volume=volume)
    subtitles: list[dict] = []
    with open(out_mp3, "wb") as f:
        async for chunk in comm.stream():
            ctype = chunk.get("type")
            if ctype == "audio":
                f.write(chunk["data"])
            elif ctype in ("SentenceBoundary", "WordBoundary"):
                start = chunk.get("offset", 0) / 10_000_000.0
                dur = chunk.get("duration", 0) / 10_000_000.0
                subtitles.append({
                    "kind": ctype,
                    "start": start,
                    "end": start + dur,
                    "text": chunk.get("text", ""),
                })
    return subtitles


def _boundaries_to_segments(bounds: list[dict], fallback_text: str, total_dur: float) -> list[dict]:
    sents = [b for b in bounds if b["kind"] == "SentenceBoundary" and b["text"].strip()]
    if sents:
        return [{"start": round(s["start"], 3), "end": round(s["end"], 3), "text": s["text"].strip()} for s in sents]
    words = [b for b in bounds if b["kind"] == "WordBoundary" and b["text"].strip()]
    if words:
        segs = []
        cur_txt = ""
        cur_s = words[0]["start"]
        cur_e = words[0]["end"]
        for w in words:
            t = w["text"]
            sep = " " if (cur_txt and cur_txt[-1].isascii() and cur_txt[-1].isalnum() and t[:1].isascii() and t[:1].isalnum()) else ""
            cur_txt += sep + t
            cur_e = w["end"]
            if len(cur_txt) >= 18 and re.search(r"[。！？!?，,；;]$", t) or len(cur_txt) >= 32:
                segs.append({"start": round(cur_s, 3), "end": round(cur_e, 3), "text": cur_txt.strip()})
                cur_txt = ""
                cur_s = cur_e
        if cur_txt.strip():
            segs.append({"start": round(cur_s, 3), "end": round(cur_e, 3), "text": cur_txt.strip()})
        if segs:
            return segs
    return [{"start": 0.0, "end": round(max(total_dur, 0.5), 3), "text": fallback_text.strip()}]


def _segments_to_srt(segs: list[dict]) -> str:
    lines = []
    for idx, seg in enumerate(segs, 1):
        lines.append(f"{idx}\n{_fmt_srt_time(seg['start'])} --> {_fmt_srt_time(seg['end'])}\n{seg['text']}\n")
    return "\n".join(lines).strip() + ("\n" if lines else "")


def _ffmpeg_to_wav(src: Path, dst: Path, normalize: bool = False, trim_silence: bool = False) -> None:
    af = []
    if trim_silence:
        af.append("silenceremove=start_periods=1:start_silence=0.1:start_threshold=-45dB:stop_periods=-1:stop_duration=0.35:stop_threshold=-45dB")
    if normalize:
        af.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src)]
    if af:
        cmd += ["-af", ",".join(af)]
    cmd += ["-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(dst)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not dst.exists():
        raise RuntimeError(f"ffmpeg 转换 WAV 失败: {r.stderr[-300:]}")


def _ffmpeg_wav_to_mp3(src_wav: Path, dst_mp3: Path) -> None:
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src_wav), "-c:a", "libmp3lame", "-b:a", "192k", str(dst_mp3)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not dst_mp3.exists():
        raise RuntimeError(f"ffmpeg 转换 MP3 失败: {r.stderr[-300:]}")


def _mirror_to_console_outputs(task_id: str, out_dir: Path, meta: dict) -> None:
    """将直接配音成品同步映射到 /content/TTS-Console/outputs/<task_id>/，统一兼容资产库与直传管道。"""
    if not TTS_OUT_DIR.exists():
        return
    cdir = TTS_OUT_DIR / task_id
    cdir.mkdir(parents=True, exist_ok=True)
    for fn in ("out.wav", "out.mp3", "out.srt"):
        sp = out_dir / fn
        if sp.exists():
            shutil.copy2(sp, cdir / fn)
    task_json = {
        "id": task_id,
        "status": "done",
        "engine": meta.get("engine", "direct-edge"),
        "voice_id": meta.get("voice", "direct"),
        "voice_name": meta.get("voice_name", meta.get("voice", "直接配音")),
        "text": meta.get("text", ""),
        "kind": meta.get("kind", "direct"),
        "duration_s": meta.get("duration_s", 0),
        "created": meta.get("created", time.strftime("%Y-%m-%d %H:%M:%S")),
        "finished": meta.get("created", time.strftime("%Y-%m-%d %H:%M:%S")),
        "direct_meta": meta,
    }
    (cdir / "task.json").write_text(json.dumps(task_json, ensure_ascii=False, indent=1), encoding="utf-8")


def direct_tts(req: dict) -> dict:
    """免参考音频直接文字转语音（0 显存，~1s 出 WAV + MP3 + SRT 字幕）。"""
    text = str(req.get("text") or "").strip()
    if not text:
        raise ValueError("text 不能为空")
    if len(text) > 15000:
        raise ValueError("单次直接配音上限 15,000 字")

    voice = str(req.get("voice") or "zh-CN-XiaoxiaoNeural").strip()
    rate = _normalize_rate(req.get("rate"))
    pitch = _normalize_pitch(req.get("pitch"))
    volume = _normalize_vol(req.get("volume"))
    normalize = bool(req.get("normalize", False))
    trim_silence = bool(req.get("trim_silence", False))

    task_id = f"direct_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    out_dir = DIRECT_TTS_DIR / task_id
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_mp3 = out_dir / "raw.mp3"
    out_wav = out_dir / "out.wav"
    out_mp3 = out_dir / "out.mp3"
    out_srt = out_dir / "out.srt"

    t0 = time.time()
    bounds = _run_coro(_edge_synth_one(text, voice, rate, pitch, volume, raw_mp3))
    if not raw_mp3.exists() or raw_mp3.stat().st_size < 100:
        raise RuntimeError("Edge-TTS 未返回有效音频，请检查文本内容或音色名称")

    _ffmpeg_to_wav(raw_mp3, out_wav, normalize=normalize, trim_silence=trim_silence)
    if normalize or trim_silence:
        _ffmpeg_wav_to_mp3(out_wav, out_mp3)
        raw_mp3.unlink(missing_ok=True)
    else:
        raw_mp3.replace(out_mp3)

    dur = _wav_duration(out_wav)
    segs = _boundaries_to_segments(bounds, text, dur)
    srt_text = _segments_to_srt(segs)
    out_srt.write_text(srt_text, encoding="utf-8")

    v_info = next((v for v in CURATED_VOICES if v["id"] == voice), None)
    meta = {
        "task_id": task_id,
        "kind": "direct",
        "engine": "direct-edge",
        "voice": voice,
        "voice_name": v_info["name"] if v_info else voice,
        "text": text,
        "rate": rate,
        "pitch": pitch,
        "volume": volume,
        "normalize": normalize,
        "trim_silence": trim_silence,
        "duration_s": dur,
        "elapsed_s": round(time.time() - t0, 2),
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "audio_url": f"/studio/api/tts/file/{task_id}/out.wav",
        "mp3_url": f"/studio/api/tts/file/{task_id}/out.mp3",
        "srt_url": f"/studio/api/tts/file/{task_id}/out.srt",
        "segments_count": len(segs),
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _mirror_to_console_outputs(task_id, out_dir, meta)
    return {"ok": True, **meta, "srt": srt_text, "segments": segs}


def dialogue_tts(req: dict) -> dict:
    """免参考音频多人播客 / 剧场对话配音（自动分角、停顿拼接、合并时间轴 SRT）。"""
    turns_in = req.get("turns")
    script = str(req.get("script") or "").strip()
    voice_map = req.get("voice_map") if isinstance(req.get("voice_map"), dict) else {}
    rate = _normalize_rate(req.get("rate"))
    pitch = _normalize_pitch(req.get("pitch"))
    pause_ms = max(0, min(2000, int(req.get("pause_ms") if req.get("pause_ms") is not None else 350)))
    normalize = bool(req.get("normalize", True))

    default_pool = [
        "zh-CN-YunxiNeural",
        "zh-CN-XiaoxiaoNeural",
        "zh-CN-YunjianNeural",
        "zh-CN-XiaoyiNeural",
        "zh-CN-YunyangNeural",
        "en-US-EmmaMultilingualNeural",
    ]
    parsed_turns: list[dict] = []
    auto_map: dict[str, str] = {}

    if isinstance(turns_in, list) and turns_in:
        for t in turns_in:
            if not isinstance(t, dict):
                continue
            txt = str(t.get("text") or "").strip()
            if not txt:
                continue
            spk = str(t.get("speaker") or "角色1").strip()
            v = str(t.get("voice") or voice_map.get(spk) or "").strip()
            if not v:
                if spk not in auto_map:
                    auto_map[spk] = default_pool[len(auto_map) % len(default_pool)]
                v = auto_map[spk]
            parsed_turns.append({
                "speaker": spk,
                "voice": v,
                "text": txt,
                "rate": _normalize_rate(t.get("rate") or rate),
                "pitch": _normalize_pitch(t.get("pitch") or pitch),
            })
    elif script:
        role_re = re.compile(r"^([^:：]{1,24}?)\s*[:：]\s*(.+)$")
        for line in script.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            m = role_re.match(s)
            if m:
                spk, txt = m.group(1).strip(), m.group(2).strip()
            elif parsed_turns:
                parsed_turns[-1]["text"] += " " + s
                continue
            else:
                spk, txt = "旁白", s
            v = str(voice_map.get(spk) or "").strip()
            if not v:
                if spk not in auto_map:
                    auto_map[spk] = default_pool[len(auto_map) % len(default_pool)]
                v = auto_map[spk]
            parsed_turns.append({"speaker": spk, "voice": v, "text": txt, "rate": rate, "pitch": pitch})

    if not parsed_turns:
        raise ValueError("请提供 turns 数组或「角色: 台词」格式的 script")
    if len(parsed_turns) > 80:
        raise ValueError("单次多人对话上限 80 轮")

    task_id = f"dialog_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
    out_dir = DIRECT_TTS_DIR / task_id
    out_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    with tempfile.TemporaryDirectory(prefix="studio_dlg_") as tmp:
        tmp_p = Path(tmp)
        concat_list = []
        silence_wav = tmp_p / "silence.wav"
        if pause_ms > 0:
            subprocess.run(
                ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"anullsrc=r=24000:cl=mono", "-t", f"{pause_ms/1000.0:.3f}", "-c:a", "pcm_s16le", str(silence_wav)],
                check=True,
            )

        all_segs: list[dict] = []
        cursor = 0.0
        for idx, tr in enumerate(parsed_turns):
            mp3_i = tmp_p / f"t_{idx:03d}.mp3"
            wav_i = tmp_p / f"t_{idx:03d}.wav"
            bounds = _run_coro(_edge_synth_one(tr["text"], tr["voice"], tr["rate"], tr["pitch"], "+0%", mp3_i))
            _ffmpeg_to_wav(mp3_i, wav_i, normalize=False, trim_silence=False)
            d_i = _wav_duration(wav_i)
            segs_i = _boundaries_to_segments(bounds, tr["text"], d_i)
            for s in segs_i:
                all_segs.append({
                    "start": round(cursor + s["start"], 3),
                    "end": round(cursor + s["end"], 3),
                    "speaker": tr["speaker"],
                    "text": f"{tr['speaker']}：{s['text']}",
                })
            concat_list.append(wav_i)
            cursor += d_i
            if pause_ms > 0 and idx < len(parsed_turns) - 1:
                concat_list.append(silence_wav)
                cursor += pause_ms / 1000.0

        list_txt = tmp_p / "list.txt"
        list_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in concat_list) + "\n", encoding="utf-8")
        merged_raw = tmp_p / "merged.wav"
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(list_txt), "-c:a", "pcm_s16le", str(merged_raw)], check=True)

        out_wav = out_dir / "out.wav"
        out_mp3 = out_dir / "out.mp3"
        out_srt = out_dir / "out.srt"
        _ffmpeg_to_wav(merged_raw, out_wav, normalize=normalize, trim_silence=False)
        _ffmpeg_wav_to_mp3(out_wav, out_mp3)

    dur = _wav_duration(out_wav)
    srt_text = _segments_to_srt(all_segs)
    out_srt.write_text(srt_text, encoding="utf-8")

    speakers_used = {}
    for tr in parsed_turns:
        speakers_used[tr["speaker"]] = tr["voice"]
    full_script = "\n".join(f"{tr['speaker']}: {tr['text']}" for tr in parsed_turns)

    meta = {
        "task_id": task_id,
        "kind": "dialogue",
        "engine": "direct-edge-dialog",
        "voice": ",".join(speakers_used.values()),
        "voice_name": f"多人对话 ({len(speakers_used)} 角色 · {len(parsed_turns)} 句)",
        "speakers": speakers_used,
        "turns_count": len(parsed_turns),
        "pause_ms": pause_ms,
        "normalize": normalize,
        "text": full_script,
        "duration_s": dur,
        "elapsed_s": round(time.time() - t0, 2),
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "audio_url": f"/studio/api/tts/file/{task_id}/out.wav",
        "mp3_url": f"/studio/api/tts/file/{task_id}/out.mp3",
        "srt_url": f"/studio/api/tts/file/{task_id}/out.srt",
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _mirror_to_console_outputs(task_id, out_dir, meta)
    return {"ok": True, **meta, "srt": srt_text, "segments": all_segs}


def postprocess_audio(req: dict) -> dict:
    """对已有配音任务执行 0 显存 ffmpeg 音频后期处理（-16 LUFS 响度归一化 / 静音裁剪 / 变速）。"""
    tid = _safe_id(req.get("task_id") or "")
    if not tid:
        raise ValueError("缺少 task_id")
    src = DIRECT_TTS_DIR / tid / "out.wav"
    if not src.exists():
        src = TTS_OUT_DIR / tid / "out.wav"
    if not src.exists():
        raise FileNotFoundError(f"找不到音频任务: {tid}")

    normalize = bool(req.get("normalize", True))
    trim_silence = bool(req.get("trim_silence", False))
    speed = float(req.get("speed") or 1.0)
    speed = max(0.5, min(2.0, speed))

    new_id = f"fx_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
    out_dir = DIRECT_TTS_DIR / new_id
    out_dir.mkdir(parents=True, exist_ok=True)
    out_wav = out_dir / "out.wav"
    out_mp3 = out_dir / "out.mp3"

    af = []
    if abs(speed - 1.0) > 0.01:
        af.append(f"atempo={speed:.3f}")
    if trim_silence:
        af.append("silenceremove=start_periods=1:start_silence=0.08:start_threshold=-45dB:stop_periods=-1:stop_duration=0.3:stop_threshold=-45dB")
    if normalize:
        af.append("loudnorm=I=-16:TP=-1.5:LRA=11")
    cmd = ["ffmpeg", "-y", "-v", "error", "-i", str(src)]
    if af:
        cmd += ["-af", ",".join(af)]
    cmd += ["-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(out_wav)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0 or not out_wav.exists():
        raise RuntimeError(f"音频后期失败: {r.stderr[-300:]}")
    _ffmpeg_wav_to_mp3(out_wav, out_mp3)

    dur = _wav_duration(out_wav)
    meta = {
        "task_id": new_id,
        "kind": "postprocess",
        "engine": "ffmpeg-fx",
        "source_task_id": tid,
        "voice": "postprocess",
        "voice_name": f"后期处理 ({tid[:14]})",
        "text": f"后期: norm={normalize}, trim={trim_silence}, speed={speed}x",
        "duration_s": dur,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "audio_url": f"/studio/api/tts/file/{new_id}/out.wav",
        "mp3_url": f"/studio/api/tts/file/{new_id}/out.mp3",
    }
    (out_dir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    _mirror_to_console_outputs(new_id, out_dir, meta)
    return {"ok": True, **meta}


def save_output_as_voice(req: dict) -> dict:
    """将任意直接配音成品一键存入 TTS-Console 声音库，便于后续交给 F5/Index/VoxCPM2/Qwen3 克隆精修。"""
    tid = _safe_id(req.get("task_id") or "")
    name = str(req.get("name") or "").strip()
    if not tid:
        raise ValueError("缺少 task_id")
    src = DIRECT_TTS_DIR / tid / "out.wav"
    meta_p = DIRECT_TTS_DIR / tid / "meta.json"
    if not src.exists():
        src = TTS_OUT_DIR / tid / "out.wav"
        meta_p = TTS_OUT_DIR / tid / "task.json"
    if not src.exists():
        raise FileNotFoundError(f"找不到成品音频: {tid}")
    old_meta = {}
    if meta_p.exists():
        try:
            old_meta = json.loads(meta_p.read_text(encoding="utf-8"))
        except Exception:
            pass
    transcript = str(req.get("transcript") or old_meta.get("text") or "").strip()[:300]
    voice_name = name or (old_meta.get("voice_name") or f"声线_{tid[-6:]}")
    vid = re.sub(r"[^A-Za-z0-9_\-]+", "-", f"saved-{tid[-8:]}").strip("-").lower() or f"saved-{uuid.uuid4().hex[:6]}"
    vdir = TTS_VOICES_DIR / vid
    vdir.mkdir(parents=True, exist_ok=True)
    # 截取前 10 秒作为最佳实践参考片段
    ref_wav = vdir / "ref.wav"
    subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", str(src), "-t", "10", "-ac", "1", "-ar", "24000", "-c:a", "pcm_s16le", str(ref_wav)],
        check=True,
    )
    dur = _wav_duration(ref_wav)
    vmeta = {
        "id": vid,
        "name": voice_name,
        "duration_s": dur,
        "transcript": transcript,
        "source": f"direct:{tid}",
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    (vdir / "meta.json").write_text(json.dumps(vmeta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "voice": vmeta}


def list_direct_history(limit: int = 25) -> list[dict]:
    if not DIRECT_TTS_DIR.exists():
        return []
    items = []
    for d in sorted(DIRECT_TTS_DIR.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
        if not d.is_dir():
            continue
        mp = d / "meta.json"
        if mp.exists():
            try:
                m = json.loads(mp.read_text(encoding="utf-8"))
                items.append(m)
            except Exception:
                pass
        if len(items) >= limit:
            break
    return items


def seed_builtin_voices() -> list[str]:
    """当声音库为空时，自动预置 6 个免上传高质量中文/英文入门参考声线，让克隆工作台也能开箱即用。"""
    TTS_VOICES_DIR.mkdir(parents=True, exist_ok=True)
    existing = [p for p in TTS_VOICES_DIR.iterdir() if p.is_dir() and (p / "meta.json").exists()]
    if existing:
        return []
    created = []
    for vid, name, edge_voice, text in BUILTIN_CLONE_SEEDS:
        vdir = TTS_VOICES_DIR / vid
        if (vdir / "meta.json").exists():
            continue
        try:
            vdir.mkdir(parents=True, exist_ok=True)
            mp3_tmp = vdir / "_tmp.mp3"
            wav_dst = vdir / "ref.wav"
            _run_coro(_edge_synth_one(text, edge_voice, "+0%", "+0Hz", "+0%", mp3_tmp))
            _ffmpeg_to_wav(mp3_tmp, wav_dst, normalize=True, trim_silence=False)
            mp3_tmp.unlink(missing_ok=True)
            dur = _wav_duration(wav_dst)
            meta = {
                "id": vid,
                "name": name,
                "duration_s": dur,
                "transcript": text,
                "source": f"builtin:{edge_voice}",
                "builtin": True,
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            (vdir / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            created.append(vid)
        except Exception:
            shutil.rmtree(vdir, ignore_errors=True)
    return created


def resolve_direct_tts_file(task_id: str, filename: str) -> Path | None:
    tid = _safe_id(task_id)
    fn = Path(filename).name
    if not tid or fn not in ("out.wav", "out.mp3", "out.srt", "meta.json"):
        return None
    for root in (DIRECT_TTS_DIR, TTS_OUT_DIR):
        p = root / tid / fn
        if p.is_file():
            return p
    return None


# ── 跨模块云端资产总览 & 零下载直传管道 ──────────────────────────────────────────

def list_studio_assets(limit: int = 16) -> dict:
    images, videos, tela_vids, tts_items = [], [], [], []

    if IMAGE_OUT_DIR.exists():
        imgs = [p for p in IMAGE_OUT_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
        for p in sorted(imgs, key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            st = p.stat()
            images.append({
                "file": p.name,
                "url": f"/apps/image/outputs/{urllib.parse.quote(p.name)}",
                "size_kb": round(st.st_size / 1024, 1),
                "mtime": int(st.st_mtime),
            })

    if VIDEO_OUT_DIR.exists():
        vlist = []
        for p in VIDEO_OUT_DIR.rglob("*.mp4"):
            if p.is_file():
                rel = p.relative_to(VIDEO_OUT_DIR)
                vlist.append((p.stat().st_mtime, p, rel))
        for mt, p, rel in sorted(vlist, key=lambda x: x[0], reverse=True)[:limit]:
            parts = rel.parts
            proj = parts[0] if len(parts) > 1 else ""
            url = "/apps/video/outputs/" + "/".join(urllib.parse.quote(c) for c in parts)
            videos.append({
                "project": proj,
                "file": p.name,
                "rel": rel.as_posix(),
                "url": url,
                "size_mb": round(p.stat().st_size / (1024 * 1024), 2),
                "mtime": int(mt),
            })

    if TELA_OUT_DIR.exists():
        tlist = [p for p in TELA_OUT_DIR.iterdir() if p.is_file() and p.suffix.lower() in (".mp4", ".png")]
        for p in sorted(tlist, key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            st = p.stat()
            tela_vids.append({
                "file": p.name,
                "url": f"/apps/tela/outputs/{urllib.parse.quote(p.name)}",
                "size_mb": round(st.st_size / (1024 * 1024), 2),
                "mtime": int(st.st_mtime),
            })

    seen_tids = set()
    cand_dirs = []
    for base in (DIRECT_TTS_DIR, TTS_OUT_DIR):
        if base.exists():
            for d in base.iterdir():
                if d.is_dir() and (d / "out.wav").is_file() and d.name not in seen_tids:
                    seen_tids.add(d.name)
                    cand_dirs.append(((d / "out.wav").stat().st_mtime, d))
    for mt, d in sorted(cand_dirs, key=lambda x: x[0], reverse=True)[:limit]:
        wav = d / "out.wav"
        meta = {}
        for mf in (d / "meta.json", d / "task.json"):
            if mf.exists():
                try:
                    meta = json.loads(mf.read_text(encoding="utf-8"))
                    break
                except Exception:
                    pass
        is_direct = (DIRECT_TTS_DIR / d.name / "out.wav").exists()
        tts_items.append({
            "task_id": d.name,
            "kind": meta.get("kind") or "clone",
            "engine": meta.get("engine") or "",
            "voice_name": meta.get("voice_name") or meta.get("voice_id") or "",
            "text_preview": str(meta.get("text") or "")[:48],
            "duration_s": meta.get("duration_s") or _wav_duration(wav),
            "url": f"/studio/api/tts/file/{d.name}/out.wav" if is_direct else f"/apps/tts/audio/out/{d.name}.wav",
            "has_srt": (d / "out.srt").exists(),
            "mtime": int(mt),
        })

    audio_pro_items, post_pro_items, loras_items = [], [], []
    if AUDIO_PRO_OUT_DIR.exists():
        for d in sorted(AUDIO_PRO_OUT_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            mp = d / "meta.json"
            if d.is_dir() and mp.exists():
                try:
                    m = json.loads(mp.read_text(encoding="utf-8"))
                    audio_pro_items.append({
                        "job_id": m.get("job_id") or d.name,
                        "kind": m.get("kind") or "",
                        "title": m.get("title") or d.name,
                        "url": ("/apps/audio" + m["url"]) if m.get("url", "").startswith("/") else m.get("url", ""),
                        "mtime": int(mp.stat().st_mtime),
                    })
                except Exception:
                    pass
    if POST_PRO_OUT_DIR.exists():
        for d in sorted(POST_PRO_OUT_DIR.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            mp = d / "meta.json"
            if d.is_dir() and mp.exists():
                try:
                    m = json.loads(mp.read_text(encoding="utf-8"))
                    post_pro_items.append({
                        "job_id": m.get("job_id") or d.name,
                        "kind": m.get("kind") or "",
                        "media_type": m.get("media_type") or "",
                        "title": m.get("title") or d.name,
                        "url": ("/apps/post" + m["url"]) if m.get("url", "").startswith("/") else m.get("url", ""),
                        "mtime": int(mp.stat().st_mtime),
                    })
                except Exception:
                    pass
    if LORA_OUT_DIR.exists():
        for p in sorted(LORA_OUT_DIR.rglob("*.safetensors"), key=lambda x: x.stat().st_mtime, reverse=True)[:limit]:
            st = p.stat()
            loras_items.append({
                "name": p.name,
                "size_mb": round(st.st_size / (1024 * 1024), 1),
                "url": f"/apps/lora/loras/{urllib.parse.quote(p.name)}",
                "mtime": int(st.st_mtime),
            })

    return {
        "ok": True,
        "images": images,
        "videos": videos,
        "tela": tela_vids,
        "tts": tts_items,
        "audio_pro": audio_pro_items,
        "post_pro": post_pro_items,
        "loras": loras_items,
    }


def _post_raw(url: str, blob: bytes, ctype: str = "application/octet-stream", timeout: float = 30.0) -> dict:
    req = urllib.request.Request(url, data=blob, headers={"Content-Type": ctype}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def pipe_image_to_video(req: dict, tela_port: int = 8920, video_port: int = 8899) -> dict:
    """云端零下载直传：将 Qwen Image 生成的图像直接送到 Tela 或 MiniMax H3 上传区。"""
    img_file = Path(str(req.get("image_file") or "")).name
    target = str(req.get("target") or "tela").lower()
    role = str(req.get("role") or "first_frame")
    if target not in ("tela", "video"):
        raise ValueError("target 必须是 'tela' 或 'video'")

    if not img_file:
        assets = list_studio_assets(limit=1)
        if not assets["images"]:
            raise FileNotFoundError("图像画廊当前为空，请先用 Qwen Image 2.1 生成一张图片")
        img_file = assets["images"][0]["file"]

    src = (IMAGE_OUT_DIR / img_file).resolve()
    if not str(src).startswith(str(IMAGE_OUT_DIR.resolve())) or not src.is_file():
        raise FileNotFoundError(f"找不到图像文件: {img_file}")

    blob = src.read_bytes()
    if target == "tela":
        up = _post_raw(f"http://127.0.0.1:{tela_port}/api/upload?name={urllib.parse.quote(img_file)}", blob)
        if up.get("name") and not up.get("url"):
            up["url"] = f"/uploads/{urllib.parse.quote(up['name'])}"
    else:
        up = _post_raw(f"http://127.0.0.1:{video_port}/api/upload?filename={urllib.parse.quote(img_file)}&kind=image", blob)

    return {
        "ok": True,
        "target": target,
        "role": role,
        "source_file": img_file,
        "preview_url": f"/apps/image/outputs/{urllib.parse.quote(img_file)}",
        "upload": up,
        "usage_hint": (
            f"在 POST /apps/{target}/api/generate 中传入 "
            + (f"first_frame='{up.get('name')}'" if role == "first_frame" else f"ref_images=['{up.get('name')}']")
        ),
    }


def pipe_tts_to_video(req: dict, tela_port: int = 8920, video_port: int = 8899) -> dict:
    """云端零下载直传：将 TTS 生成的音频直接送到 Tela 或 MiniMax H3 上传区作为音轨/参考音频。"""
    tid = _safe_id(req.get("task_id") or "")
    target = str(req.get("target") or "tela").lower()
    role = str(req.get("role") or "ref_audio")
    if target not in ("tela", "video"):
        raise ValueError("target 必须是 'tela' 或 'video'")

    if not tid:
        assets = list_studio_assets(limit=1)
        if not assets["tts"]:
            raise FileNotFoundError("TTS 成果库当前为空，请先生成一条配音")
        tid = assets["tts"][0]["task_id"]

    src = DIRECT_TTS_DIR / tid / "out.wav"
    if not src.exists():
        src = TTS_OUT_DIR / tid / "out.wav"
    if not src.is_file():
        raise FileNotFoundError(f"找不到音频任务: {tid}")

    fn = f"{tid}.wav"
    blob = src.read_bytes()
    if target == "tela":
        up = _post_raw(f"http://127.0.0.1:{tela_port}/api/upload?name={urllib.parse.quote(fn)}", blob, "audio/wav")
    else:
        up = _post_raw(f"http://127.0.0.1:{video_port}/api/upload?filename={urllib.parse.quote(fn)}&kind=audio", blob, "audio/wav")

    return {
        "ok": True,
        "target": target,
        "role": role,
        "task_id": tid,
        "upload": up,
        "usage_hint": (
            f"在 POST /apps/{target}/api/generate 中传入 "
            + (f"ref_audios=['{up.get('name')}']" if target == "tela" else f"guide_audio='{up.get('name')}' 或 ref_audios=['{up.get('name')}']")
        ),
    }


# ── Google Drive 统一数据备份 & 恢复 ─────────────────────────────────────────────

def _sync_tree_incremental(src: Path, dst: Path, overwrite: bool = False) -> tuple[int, int]:
    """增量同步目录，返回 (copied_files, copied_bytes)。"""
    if not src.exists():
        return 0, 0
    copied_n, copied_b = 0, 0
    if src.is_file():
        dst.parent.mkdir(parents=True, exist_ok=True)
        if overwrite or not dst.exists() or dst.stat().st_size != src.stat().st_size or src.stat().st_mtime > dst.stat().st_mtime + 1:
            shutil.copy2(src, dst)
            return 1, src.stat().st_size
        return 0, 0

    for p in src.rglob("*"):
        if not p.is_file() or p.name.endswith((".tmp", ".part", ".lock")):
            continue
        rel = p.relative_to(src)
        dp = dst / rel
        dp.parent.mkdir(parents=True, exist_ok=True)
        st = p.stat()
        if overwrite or not dp.exists() or dp.stat().st_size != st.st_size or st.st_mtime > dp.stat().st_mtime + 1:
            shutil.copy2(p, dp)
            copied_n += 1
            copied_b += st.st_size
    return copied_n, copied_b


def get_drive_status() -> dict:
    mounted = DRIVE_MOUNT.exists()
    out = {"ok": True, "drive_mounted": mounted, "backup_dir": str(DRIVE_DATA_DIR), "has_backup": False}
    if mounted:
        try:
            du = shutil.disk_usage(DRIVE_MOUNT)
            out["drive_free_gb"] = round(du.free / (1024**3), 1)
            out["drive_total_gb"] = round(du.total / (1024**3), 1)
        except Exception:
            pass
        meta_p = DRIVE_DATA_DIR / "backup_meta.json"
        if meta_p.exists():
            out["has_backup"] = True
            try:
                out["last_backup"] = json.loads(meta_p.read_text(encoding="utf-8"))
            except Exception:
                pass
    return out


def backup_studio_data() -> dict:
    if not DRIVE_MOUNT.exists():
        return {"ok": False, "drive_mounted": False, "error": "Google Drive 未挂载（/content/drive/MyDrive 不存在），请先挂载云盘再备份"}
    DRIVE_DATA_DIR.mkdir(parents=True, exist_ok=True)
    pairs = [
        ("qwen4_chats", WORK_DIR / "qwen4_chats.json", DRIVE_DATA_DIR / "qwen4_chats.json"),
        ("studio_settings", WORK_DIR / "studio_settings.json", DRIVE_DATA_DIR / "studio_settings.json"),
        ("tts_voices", TTS_VOICES_DIR, DRIVE_DATA_DIR / "tts_voices"),
        ("tts_direct", DIRECT_TTS_DIR, DRIVE_DATA_DIR / "tts_direct"),
        ("tts_outputs", TTS_OUT_DIR, DRIVE_DATA_DIR / "tts_outputs"),
        ("image_outputs", IMAGE_OUT_DIR, DRIVE_DATA_DIR / "image_outputs"),
        ("video_outputs", VIDEO_OUT_DIR, DRIVE_DATA_DIR / "video_outputs"),
        ("tela_outputs", TELA_OUT_DIR, DRIVE_DATA_DIR / "tela_outputs"),
        ("audio_pro_outputs", AUDIO_PRO_OUT_DIR, DRIVE_DATA_DIR / "audio_pro_outputs"),
        ("post_pro_outputs", POST_PRO_OUT_DIR, DRIVE_DATA_DIR / "post_pro_outputs"),
        ("lora_outputs", LORA_OUT_DIR, DRIVE_DATA_DIR / "lora_outputs"),
        ("lora_datasets", LORA_DATASETS_DIR, DRIVE_DATA_DIR / "lora_datasets"),
    ]
    t0 = time.time()
    stats = {}
    tot_n, tot_b = 0, 0
    for key, s, d in pairs:
        n, b = _sync_tree_incremental(s, d, overwrite=False)
        stats[key] = {"files": n, "mb": round(b / (1024 * 1024), 2)}
        tot_n += n
        tot_b += b
    meta = {
        "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "copied_files": tot_n,
        "copied_mb": round(tot_b / (1024 * 1024), 2),
        "elapsed_s": round(time.time() - t0, 2),
        "details": stats,
    }
    (DRIVE_DATA_DIR / "backup_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "drive_mounted": True, **meta}


def restore_studio_data(overwrite: bool = False) -> dict:
    if not DRIVE_MOUNT.exists():
        return {"ok": False, "drive_mounted": False, "error": "Google Drive 未挂载"}
    if not DRIVE_DATA_DIR.exists():
        return {"ok": False, "drive_mounted": True, "error": "云盘尚无备份目录 colab-studio-data"}
    pairs = [
        ("qwen4_chats", DRIVE_DATA_DIR / "qwen4_chats.json", WORK_DIR / "qwen4_chats.json"),
        ("studio_settings", DRIVE_DATA_DIR / "studio_settings.json", WORK_DIR / "studio_settings.json"),
        ("tts_voices", DRIVE_DATA_DIR / "tts_voices", TTS_VOICES_DIR),
        ("tts_direct", DRIVE_DATA_DIR / "tts_direct", DIRECT_TTS_DIR),
        ("tts_outputs", DRIVE_DATA_DIR / "tts_outputs", TTS_OUT_DIR),
        ("image_outputs", DRIVE_DATA_DIR / "image_outputs", IMAGE_OUT_DIR),
        ("video_outputs", DRIVE_DATA_DIR / "video_outputs", VIDEO_OUT_DIR),
        ("tela_outputs", DRIVE_DATA_DIR / "tela_outputs", TELA_OUT_DIR),
        ("audio_pro_outputs", DRIVE_DATA_DIR / "audio_pro_outputs", AUDIO_PRO_OUT_DIR),
        ("post_pro_outputs", DRIVE_DATA_DIR / "post_pro_outputs", POST_PRO_OUT_DIR),
        ("lora_outputs", DRIVE_DATA_DIR / "lora_outputs", LORA_OUT_DIR),
        ("lora_datasets", DRIVE_DATA_DIR / "lora_datasets", LORA_DATASETS_DIR),
    ]
    t0 = time.time()
    stats = {}
    tot_n, tot_b = 0, 0
    for key, s, d in pairs:
        n, b = _sync_tree_incremental(s, d, overwrite=overwrite)
        stats[key] = {"files": n, "mb": round(b / (1024 * 1024), 2)}
        tot_n += n
        tot_b += b
    return {
        "ok": True,
        "drive_mounted": True,
        "restored_files": tot_n,
        "restored_mb": round(tot_b / (1024 * 1024), 2),
        "elapsed_s": round(time.time() - t0, 2),
        "details": stats,
    }


# ── AI 友好自描述协议（公开无密钥 + 鉴权动态实时清单） ────────────────────────────

def build_llms_txt(base_url: str) -> str:
    b = base_url.rstrip("/")
    return f"""# AI Creative Hub (10-in-1 Cloud Workstation on NVIDIA RTX PRO 6000 96GB)

> Self-describing entry point for AI agents & automation tools (including Codex / Claude Code / Antigravity).
> Base URL: `{b}`

## 1. Machine-Readable Discovery Endpoints
- `GET {b}/llms.txt` — This human & AI guide (public, no auth required, contains no secrets).
- `GET {b}/openapi.json` — OpenAPI 3.1.0 machine-readable schema for all 10 modules + studio orchestration APIs (public).
- `GET {b}/studio/api/skill.md` — Ready-to-ingest Agent Skill guide with Python/curl recipes (public).
- `GET {b}/ai` (alias: `GET {b}/studio/api/manifest`) — **Live runtime manifest** (requires Basic Auth): live GPU/VRAM, all 10 online modules, live TTS voice library, recent assets, and ready-to-call pipe commands.
- `GET {b}/apps/render/api/env` — **Full 3D Render Environment Guide (`RENDER_ENV.md` + manifest)** (requires Basic Auth): Blender 5.2.1 LTS OptiX, Three.js WebGL2 NVIDIA GPU, FFmpeg NVENC/libvmaf paths, workdir (`/content/render_work`), and copy-paste curl recipes.

## 2. Authentication
- **Portal & All Modules (`/studio/api/*`, `/apps/*`)**: HTTP **Basic Auth** (`Authorization: Basic base64(user:pass)`). Ask the user for credentials if not provided.
- **OpenAI-Compatible LLM (`/apps/llm/v1/*`)**: Accepts **either** HTTP Basic Auth **or** `Authorization: Bearer <LLM_API_KEY>` (CORS enabled).

## 3. Nine Integrated AI Modules
1. **Image Generation & Editing — Qwen Image 2.1 (Full BF16)** (`/apps/image/`)
   - `POST /apps/image/api/generate` -> JSON `{{"prompt": "...", "width": 1024, "height": 1024, "steps": 30}}` (supports 1–10 `@` ref image editing & RGBA transparent cutouts)
   - `GET  /apps/image/api/status` -> poll until `running == false`; outputs at `/apps/image/outputs/<file>`
   - `POST /apps/image/api/upload?filename=x.png` -> raw image bytes
2. **Video Generation (ComfyUI) — MiniMax H3 (Pika 6-Step + Ref2VA, Shared High-Spec INT8)** (`/apps/video/`)
   - `POST /apps/video/api/generate` -> JSON `{{"mode": "t2v"|"i2v"|"r2v", "prompt": "...", "seconds": 5, "quality": "high"|"standard"|"light", "aspect": "16:9", "turbo": true}}`
   - `GET  /apps/video/api/job` -> poll until `running == false`; download via `GET /apps/video/outputs/<urlencode(project)>/<file>` (**NOTE: Do NOT use HEAD, server returns 501; use GET!**)
   - `POST /apps/video/api/upload?filename=x.png&kind=image|audio|video` -> raw bytes
3. **Fast Blackwell Video — MiniMax H3 Tela (v0.4.34 · Shared High-Spec INT8)** (`/apps/tela/`)
   - Shares the exact same high-spec `INT8` FL2VA + Ref2VA + Qwen3-VL 32B weights with ComfyUI (zero weight duplication, higher fidelity than NVFP4).
   - `POST /apps/tela/api/generate` -> JSON `{{"mode": "t2v"|"i2v"|"r2v", "prompt": "...", "aspect": "16:9", "quality": "hd"|"sd", "seconds": 5, "fast": true, "spark": true}}`
   - `GET  /apps/tela/api/job` -> poll until `running == false`; video at `/apps/tela/outputs/<file>`
   - `POST /apps/tela/api/upload?name=x.png` -> raw bytes
4. **Flagship Multimodal LLM — Qwen4-35B-A3B Uncensored (131K ctx + Vision mmproj)** (`/apps/llm/`)
   - `POST /apps/llm/v1/chat/completions` -> Standard OpenAI protocol (supports `stream`, `reasoning_effort: "off"|"low"|"high"`, and multimodal vision `image_url`!). Auto-wakes on GPU in ~4s from 0G standby.
   - `GET  /apps/llm/v1/models` · `GET /apps/llm/api/status` · `GET/POST /apps/llm/api/chats` (server-side persisted chat history)
5. **Voice Synthesis & Cloning — Direct TTS + 5 Neural Cloning Engines** (`/apps/tts/`)
   - **Direct Text-to-Speech (ZERO reference audio, ZERO VRAM, ~1s, outputs WAV + MP3 + SRT!)**:
     - `GET  /studio/api/tts/voices` -> 20+ curated Chinese/Cantonese/Taiwan/English/Japanese/Korean neural voices
     - `POST /studio/api/tts/direct` -> JSON `{{"text": "...", "voice": "zh-CN-XiaoxiaoNeural", "rate": "+0%", "pitch": "+0Hz", "normalize": true}}`
     - `POST /studio/api/tts/dialogue` -> JSON `{{"script": "主持人: ...\\n嘉宾: ...", "pause_ms": 350, "normalize": true}}`
     - `POST /studio/api/tts/postprocess` -> JSON `{{"task_id": "...", "normalize": true, "trim_silence": false, "speed": 1.0}}`
   - **Voice Cloning (5 GPU engines: `f5`, `index`, `voxcpm`, `qwen`, `vibevoice` + 6 built-in starter voices)**:
     - `GET  /apps/tts/api/state` · `POST /apps/tts/api/generate`
6. **Speech Transcription — WhisperX large-v3** (`/apps/asr/`)
   - `POST /apps/asr/transcribe` -> `multipart/form-data` with field `audio` (returns `text`, `segments_punctuated`, `srt`, `language`)
   - `GET  /apps/asr/health` · `POST /apps/asr/unload`
7. **Audio Pro Studio — ACE-Step 1.5 Music + MMAudio V2A Foley + Demucs v4 Stems** (`/apps/audio/`)
   - `POST /apps/audio/api/music` -> JSON `{{"prompt": "cinematic lo-fi piano...", "lyrics": "[Instrumental]", "duration": 30, "bpm": 100, "steps": 8}}` (AI song / BGM)
   - `POST /apps/audio/api/foley` -> JSON `{{"prompt": "rain on neon street", "video_path": "<optional cloud mp4>", "duration": 8, "steps": 25}}` (Video-to-Audio synced Foley or Text-to-SFX, auto-muxes MP4)
   - `POST /apps/audio/api/separate` -> JSON `{{"source_path": "<audio/video path>"}}` (Demucs v4 4-stem: vocals / drums / bass / other)
   - `POST /apps/audio/api/send-to-tts` -> JSON `{{"stem_path": "...", "name": "声线名", "auto_asr": true}}` (1-click dry vocals -> TTS Voice Library!)
   - `GET  /apps/audio/api/status` · `GET /apps/audio/api/cloud-sources` · `POST /apps/audio/api/upload?name=x.wav` · `POST /apps/audio/api/unload`
8. **Video Post-Pro Studio — SeedVR2-3B FP8 + Real-ESRGAN + RIFE v4.25 + LatentSync 1.6 + BiRefNet** (`/apps/post/`)
   - `POST /apps/post/api/upscale` -> JSON `{{"source_path": "...", "engine": "seedvr2"|"realesrgan", "target_res": 1080, "scale": 2, "model": "x4plus"|"anime"}}`
   - `POST /apps/post/api/interpolate` -> JSON `{{"source_path": "...", "multiplier": 2|4, "target_fps": 60}}` (RIFE v4.25 GPU optical flow, keeps original audio)
   - `POST /apps/post/api/lipsync` -> JSON `{{"audio_path": "...", "video_path": "..." OR "image_path": "...", "steps": 20}}` (LatentSync 1.6 512p lip-sync / single-portrait talking head)
   - `POST /apps/post/api/matting` -> JSON `{{"source_path": "...", "bg_mode": "transparent"|"green"|"black"|"white"|"image", "bg_image_path": ""}}` (BiRefNet RGBA PNG or video matting)
   - `GET  /apps/post/api/status` · `GET /apps/post/api/cloud-sources` · `POST /apps/post/api/upload?name=x.mp4` · `POST /apps/post/api/unload`
9. **Single-GPU LoRA Forge — Native ComfyUI Qwen Image 2.1 BF16 LoRA Trainer** (`/apps/lora/`)
   - Zero duplicate weights (directly reuses `/content/ComfyUI/models` BF16 trio) + built-in Qwen4 Vision auto-captioning + auto-install to `ComfyUI/models/loras/` & Drive backup.
   - `GET/POST /apps/lora/api/datasets` · `POST /apps/lora/api/datasets/<name>/import-cloud` · `POST /apps/lora/api/datasets/<name>/auto-caption`
   - `POST /apps/lora/api/train` -> JSON `{{"project": "...", "lora_name": "...", "rank": 16, "steps": 300, "lr": "1e-4", "resolution": 1024, "algorithm": "lora"|"lokr"|"oft"}}`
   - `GET  /apps/lora/api/status` · `GET /apps/lora/api/loras` · `POST /apps/lora/api/stop`
10. **3D Render Studio — Blender 5.2.1 LTS (Cycles NVIDIA OptiX / EEVEE) + Three.js WebGL2 NVIDIA GPU + FFmpeg NVENC/libvmaf** (`/apps/render/`)
   - Designed for remote rendering from Mac/local projects (e.g., Codex offloading `.blend` / Three.js / FFmpeg jobs to RTX PRO 6000 96GB via existing HTTPS, no extra ports).
   - High-speed workspace `/content/render_work` (`projects/`, `assets/`, `outputs/`, `cache/`, `logs/` backed by 67GB+ `/dev/shm` RAM disk).
   - `GET  /apps/render/api/env` -> Full `RENDER_ENV.md`, verified software versions & paths (`/usr/local/bin/blender`, `/opt/render/node26/bin/node`, `/opt/render/three`, `/usr/local/bin/ffmpeg`, `/opt/render/venv/bin/python`).
   - `POST /apps/render/api/upload?dir=projects&subdir=<name>&unzip=1` -> Upload `.blend`, `.zip` (auto-extracted), `.py`, `.mjs`, assets (header `X-Filename: ...` or multipart, up to 2 GB).
   - `POST /apps/render/api/jobs/blender` -> JSON `{{"blend_file": "projects/p/scene.blend", "python_script": "", "engine": "CYCLES_OPTIX"|"CYCLES_CUDA"|"BLENDER_EEVEE", "mode": "frame"|"animation"|"script_only", "frame": 1, "frame_start": 1, "frame_end": 120, "width": 1920, "height": 1080, "samples": 128, "output_format": "PNG"|"OPEN_EXR", "encode_mp4": true, "fps": 24, "free_ai_vram": true}}` (auto-uses OptiX + OpenImageDenoise GPU).
   - `POST /apps/render/api/jobs/three` -> JSON `{{"entry_script": "projects/p/render_4k.mjs", "output_name": "shot1"}}` (Node 26 + Playwright Chromium with `--use-gl=angle --use-angle=gl-egl` verified on NVIDIA RTX PRO 6000 WebGL 2).
   - `POST /apps/render/api/jobs/ffmpeg` -> JSON `{{"input_file": "outputs/.../in.mp4", "codec": "h264_nvenc"|"hevc_nvenc"|"av1_nvenc"|"libx264"|"libx264rgb", "cq": 18}}` OR `{{"args": [...]}}`.
   - `POST /apps/render/api/jobs/shell` -> JSON `{{"cwd": "projects/p", "command": "blender -b ... && ffmpeg ..."}}` (auto-sources `/opt/render/env.sh`).
   - `GET  /apps/render/api/jobs` · `GET /apps/render/api/jobs/<id>` · `POST /apps/render/api/jobs/<id>/cancel`
   - `GET  /apps/render/api/files?dir=outputs` · `GET /apps/render/api/file/<rel_path>` · `GET /apps/render/api/zip?path=outputs/<dir>` · `DELETE /apps/render/api/file/<rel_path>`
11. **Google Drive File Manager** (`/apps/drive/`)
   - Manage personal files on mounted Google Drive (`/content/drive/MyDrive`) via browser or HTTP API, while the 6 studio system directories (`colab-qwen-image-2.1`, `colab-minimax-h3`, `colab-qwen4-cache`, `colab-studio-audio`, `colab-studio-pro`, `colab-studio-data`) are grouped under read-only `__system__` (writes/deletes rejected with 403).
   - `GET /apps/drive/api/list?path=...` · `POST /apps/drive/api/upload?dir=...&unzip=0` · `GET /apps/drive/api/download?path=...` · `GET /apps/drive/api/zip?path=...` · `POST /apps/drive/api/mkdir` · `POST /apps/drive/api/rename` · `POST /apps/drive/api/move` · `DELETE /apps/drive/api/item?path=...` · `POST /apps/drive/api/copy-to-render` · `POST /apps/drive/api/import-from-render`

## 4. Zero-Download Cloud Pipelines & Resource Orchestration
- `GET  /studio/api/status` -> Live VRAM, RAM, 9 module health/busy flags, idle time & auto-stop timer
- `POST /studio/api/free` -> `{{"clear_vram": true, "clear_ram": false, "targets": ["comfy","tela","llm","tts","asr","audio","post","lora"]}}` (safe: skips busy backends unless `force: true`)
- `GET/POST /studio/api/settings` -> Configure switch cleanup policy (`switch_mode`: `off|threshold|always`, `clear_vram`, `clear_ram`, `auto_stop_minutes`: `0|60|120|240`)
- `GET  /studio/api/assets` -> List latest generated images, videos, tela clips, TTS audios, Audio Pro, Post-Pro & trained LoRAs on the VM
- `POST /studio/api/pipe/image-to-video` -> `{{"image_file": "xxx.png", "target": "tela"|"video", "role": "first_frame"|"ref_image"}}` (zero download!)
- `POST /studio/api/pipe/tts-to-video` -> `{{"task_id": "direct_...", "target": "tela"|"video", "role": "ref_audio"|"guide_audio"}}`
- `POST /studio/api/backup-data` & `POST /studio/api/restore-data` -> Sync chats, voices, settings, datasets, LoRAs & outputs to/from Google Drive (`MyDrive/colab-studio-data/`)

## 5. Best Practices for AI Agents
1. First call `GET {b}/ai` (with Basic Auth) to discover live voices, recent assets, and current VRAM usage.
2. Prefer `POST /studio/api/tts/direct` (1s, 0 VRAM) for quick narration/subtitles, or `f5` / `index` / `vibevoice` for custom voice cloning.
3. Prefer `/apps/tela/api/generate` (`fast: true, spark: true`) for fast high-spec INT8 MiniMax H3 video generation; then chain `/apps/post/api/upscale` (SeedVR2-3B) + `/apps/post/api/interpolate` (RIFE 60fps) + `/apps/audio/api/foley` (MMAudio) or `/apps/audio/api/music` (ACE-Step 1.5)!
4. Use `/apps/audio/api/cloud-sources` and `/apps/post/api/cloud-sources` to pick VM file paths directly with zero upload overhead.
5. Before switching between heavy workloads when VRAM > 65%, call `POST /studio/api/free` with `{{"clear_vram": true, "clear_ram": false}}`.
"""


def build_skill_md(base_url: str) -> str:
    b = base_url.rstrip("/")
    return f"""---
name: cloud-ai-creative-hub
description: Operate the 9-in-1 Cloud AI Creative Workstation (Qwen Image 2.1 BF16, MiniMax H3 ComfyUI & Tela High-Spec INT8, Qwen4-35B Multimodal LLM, Direct & Cloning TTS, WhisperX ASR, Audio Pro [ACE-Step 1.5 / MMAudio / Demucs v4], Video Post-Pro [SeedVR2-3B / Real-ESRGAN / RIFE v4.25 / LatentSync 1.6 / BiRefNet], and Native Qwen-Image 2.1 BF16 LoRA Forge) via unified HTTP APIs.
---

# Cloud AI Creative Hub (9-in-1) · Agent Skill

Base URL: `{b}`
Auth: HTTP Basic Auth for `/studio/api/*` and `/apps/*`; Bearer Token also accepted on `/apps/llm/v1/*`.

## Quick Discovery Flow (Always Start Here)
1. Call `GET {b}/ai` (Basic Auth) to inspect live GPU VRAM, all 9 modules' online status, available TTS voices, and recent cloud assets.
2. Full OpenAPI 3.1 schema is always live at `GET {b}/openapi.json`.

## Core Recipes (Python Stdlib, Zero External Dependencies)

### 1. Direct Text-to-Speech + SRT Subtitles (Zero VRAM, ~1s)
```python
POST {b}/studio/api/tts/direct
{{"text": "欢迎来到九合一云端创作中枢", "voice": "zh-CN-XiaoxiaoNeural", "rate": "+0%", "normalize": true}}
```

### 2. AI Music / BGM (ACE-Step 1.5) & Video Foley (MMAudio) & Stem Separation (Demucs v4)
```python
POST {b}/apps/audio/api/music   {{"prompt": "upbeat lo-fi jazz piano, warm vinyl", "lyrics": "[Instrumental]", "duration": 20, "steps": 8}}
POST {b}/apps/audio/api/foley   {{"prompt": "heavy rain on neon street", "video_path": "/content/Tela-WebUI/outputs/xxx.mp4", "steps": 25}}
POST {b}/apps/audio/api/separate {{"source_path": "/content/..."}}
# Poll GET {b}/apps/audio/api/status until job.running == false
```

### 3. Video Post-Pro: 4K Upscale / 60fps RIFE / 512p Lip-Sync / BiRefNet Matting
```python
POST {b}/apps/post/api/upscale     {{"source_path": "/content/Tela-WebUI/outputs/xxx.mp4", "engine": "seedvr2", "target_res": 1080}}
POST {b}/apps/post/api/interpolate {{"source_path": "/content/Tela-WebUI/outputs/xxx.mp4", "multiplier": 2, "target_fps": 60}}
POST {b}/apps/post/api/lipsync     {{"image_path": "/content/QwenImage-WebUI/outputs/face.png", "audio_path": "/content/studio_workspace/direct_tts_outputs/.../out.wav"}}
POST {b}/apps/post/api/matting     {{"source_path": "/content/QwenImage-WebUI/outputs/xxx.png", "bg_mode": "transparent"}}
# Poll GET {b}/apps/post/api/status until job.running == false
```

### 4. Native Qwen-Image 2.1 BF16 LoRA Training + Qwen4 Auto-Caption
```python
POST {b}/apps/lora/api/datasets                     {{"name": "my_style"}}
POST {b}/apps/lora/api/datasets/my_style/import-cloud {{"limit": 12}}
POST {b}/apps/lora/api/datasets/my_style/auto-caption {{"trigger": "my_style", "unload_after": true}}
POST {b}/apps/lora/api/train                        {{"project": "my_style", "lora_name": "my_style_v1", "rank": 16, "steps": 300, "resolution": 1024}}
```

### 5. Qwen4-35B Multimodal Chat (Text + Vision) & Safe VRAM Cleanup
- Chat: `POST {b}/apps/llm/v1/chat/completions` (Bearer Token or Basic Auth, supports `image_url`)
- Safe Cleanup: `POST {b}/studio/api/free` `{{"clear_vram": true, "clear_ram": false}}`

### 6. Remote 3D Rendering on RTX PRO 6000 (Blender 5.2.1 OptiX / Three.js WebGL2 / FFmpeg NVENC)
```bash
# 1) Read full environment & verified GPU flags (RENDER_ENV.md)
curl -sS -u "$USER:$PASS" "{b}/apps/render/api/env"

# 2) Upload local .blend or zipped project (auto-unzip into /content/render_work/projects/myproj/)
curl -sS -u "$USER:$PASS" -X POST "{b}/apps/render/api/upload?dir=projects&subdir=myproj&unzip=1" \\
  -H "X-Filename: project.zip" --data-binary @project.zip

# 3) Submit Blender 5.2.1 Cycles OptiX + OpenImageDenoise GPU render
curl -sS -u "$USER:$PASS" -X POST "{b}/apps/render/api/jobs/blender" \\
  -H "Content-Type: application/json" \\
  -d '{{"blend_file":"projects/myproj/scene.blend","engine":"CYCLES_OPTIX","mode":"animation","frame_start":1,"frame_end":60,"encode_mp4":true,"output_name":"shot01"}}'

# 4) Poll job & download output file or zipped frames
curl -sS -u "$USER:$PASS" "{b}/apps/render/api/jobs/<job_id>"
curl -sS -u "$USER:$PASS" -o shot01.zip "{b}/apps/render/api/zip?path=outputs/shot01"
```
"""


def build_openapi_json(base_url: str) -> dict:
    b = base_url.rstrip("/")
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "AI Creative Hub · 9-in-1 Cloud Workstation API",
            "version": "4.0.0",
            "description": "Unified gateway for 9 AI suites on RTX PRO 6000 96GB: Qwen Image 2.1 (BF16), MiniMax H3 (ComfyUI + Tela Shared High-Spec INT8), Qwen4-35B-A3B Uncensored (131K + Vision), Direct & Cloning TTS, WhisperX large-v3 ASR, Audio Pro (ACE-Step 1.5 / MMAudio / Demucs v4), Video Post-Pro (SeedVR2-3B / Real-ESRGAN / RIFE v4.25 / LatentSync 1.6 / BiRefNet), and Native Qwen-Image 2.1 BF16 LoRA Forge.",
        },
        "servers": [{"url": b}],
        "components": {
            "securitySchemes": {
                "BasicAuth": {"type": "http", "scheme": "basic"},
                "BearerAuth": {"type": "http", "scheme": "bearer", "description": "Accepted on /apps/llm/v1/*"},
            }
        },
        "security": [{"BasicAuth": []}],
        "paths": {
            "/llms.txt": {"get": {"summary": "AI agent guide (public, no secrets)", "security": [], "responses": {"200": {"description": "Markdown guide"}}}},
            "/studio/api/skill.md": {"get": {"summary": "Agent skill file (public)", "security": [], "responses": {"200": {"description": "Markdown skill"}}}},
            "/ai": {"get": {"summary": "Live dynamic runtime manifest (9 modules, voices, recent assets, VRAM)", "responses": {"200": {"description": "JSON manifest"}}}},
            "/studio/api/status": {"get": {"summary": "Live GPU VRAM, RAM, 9 module statuses, idle timer & auto-stop state", "responses": {"200": {"description": "Status JSON"}}}},
            "/studio/api/settings": {
                "get": {"summary": "Get VRAM/RAM switch cleanup & idle auto-stop policy", "responses": {"200": {"description": "Settings JSON"}}},
                "post": {
                    "summary": "Update policy (switch_mode, vram_threshold_pct, clear_vram, clear_ram, auto_stop_minutes)",
                    "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {
                        "switch_mode": {"type": "string", "enum": ["off", "threshold", "always"]},
                        "vram_threshold_pct": {"type": "integer", "minimum": 30, "maximum": 95},
                        "clear_vram": {"type": "boolean"},
                        "clear_ram": {"type": "boolean"},
                        "auto_stop_minutes": {"type": "integer", "enum": [0, 60, 120, 240]},
                    }}}}},
                    "responses": {"200": {"description": "Saved settings"}},
                },
            },
            "/studio/api/free": {
                "post": {
                    "summary": "Release idle VRAM and/or RAM across all 8 GPU backends safely",
                    "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {
                        "clear_vram": {"type": "boolean", "default": True},
                        "clear_ram": {"type": "boolean", "default": False},
                        "targets": {"type": "array", "items": {"type": "string", "enum": ["comfy", "tela", "llm", "tts", "asr", "audio", "post", "lora"]}},
                        "force": {"type": "boolean", "default": False},
                    }}}}},
                    "responses": {"200": {"description": "Cleanup result"}},
                }
            },
            "/studio/api/assets": {"get": {"summary": "List recent generated images, videos, tela clips, TTS, Audio Pro, Post-Pro & LoRAs", "responses": {"200": {"description": "Assets list"}}}},
            "/studio/api/pipe/image-to-video": {"post": {"summary": "Zero-download cloud pipe: transfer Qwen Image output straight into Tela or MiniMax H3", "responses": {"200": {"description": "Uploaded handle"}}}},
            "/studio/api/pipe/tts-to-video": {"post": {"summary": "Zero-download cloud pipe: transfer TTS audio straight into Tela or MiniMax H3", "responses": {"200": {"description": "Uploaded audio handle"}}}},
            "/studio/api/tts/voices": {"get": {"summary": "List curated zero-VRAM direct TTS neural voices", "responses": {"200": {"description": "Voices catalog"}}}},
            "/studio/api/tts/direct": {"post": {"summary": "Direct Text-to-Speech (0 VRAM, ~1s, outputs WAV + MP3 + SRT)", "responses": {"200": {"description": "Generated audio URLs & SRT"}}}},
            "/studio/api/tts/dialogue": {"post": {"summary": "Direct Multi-Speaker Podcast / Drama TTS with merged SRT subtitles", "responses": {"200": {"description": "Merged multi-speaker WAV/MP3/SRT"}}}},
            "/studio/api/tts/postprocess": {"post": {"summary": "Audio post-processing (-16 LUFS loudnorm, silence trim, speed)", "responses": {"200": {"description": "Processed audio URLs"}}}},
            "/studio/api/backup-data": {"post": {"summary": "Incrementally backup chats, voices, settings, datasets, LoRAs & outputs to Google Drive", "responses": {"200": {"description": "Backup summary"}}}},
            "/studio/api/restore-data": {"post": {"summary": "Restore all studio data from Google Drive", "responses": {"200": {"description": "Restore summary"}}}},
            "/apps/image/api/generate": {"post": {"summary": "Generate or edit image with Qwen Image 2.1 (BF16)", "responses": {"200": {"description": "Task accepted"}}}},
            "/apps/image/api/status": {"get": {"summary": "Poll Qwen Image 2.1 task status & outputs", "responses": {"200": {"description": "Status JSON"}}}},
            "/apps/video/api/generate": {"post": {"summary": "Generate video with MiniMax H3 ComfyUI (Pika 6-step / Ref2VA INT8)", "responses": {"200": {"description": "Task accepted"}}}},
            "/apps/video/api/job": {"get": {"summary": "Poll MiniMax H3 ComfyUI job status", "responses": {"200": {"description": "Job JSON"}}}},
            "/apps/tela/api/generate": {"post": {"summary": "Generate video with Tela v0.4.34 Shared High-Spec INT8 engine", "responses": {"200": {"description": "Task accepted"}}}},
            "/apps/tela/api/job": {"get": {"summary": "Poll Tela job status", "responses": {"200": {"description": "Job JSON"}}}},
            "/apps/llm/v1/chat/completions": {"post": {"summary": "OpenAI-compatible chat & vision completions (Qwen4-35B-A3B Uncensored)", "security": [{"BearerAuth": []}, {"BasicAuth": []}], "responses": {"200": {"description": "Completion or SSE stream"}}}},
            "/apps/tts/api/state": {"get": {"summary": "Get TTS Cloning Workbench voices, engines & tasks", "responses": {"200": {"description": "State JSON"}}}},
            "/apps/tts/api/generate": {"post": {"summary": "Submit voice-cloning TTS job (f5/index/voxcpm/qwen/vibevoice)", "responses": {"200": {"description": "Task accepted"}}}},
            "/apps/asr/transcribe": {"post": {"summary": "Transcribe audio/video with WhisperX large-v3 (multipart field: audio)", "responses": {"200": {"description": "Transcript + SRT + timestamps"}}}},
            "/apps/audio/api/music": {"post": {"summary": "Generate AI music/BGM/song with ACE-Step 1.5", "responses": {"200": {"description": "Job started"}}}},
            "/apps/audio/api/foley": {"post": {"summary": "Generate video-synced Foley SFX or text SFX with MMAudio large_44k_v2", "responses": {"200": {"description": "Job started"}}}},
            "/apps/audio/api/separate": {"post": {"summary": "4-stem audio separation (vocals/drums/bass/other) with Demucs v4", "responses": {"200": {"description": "Job started"}}}},
            "/apps/audio/api/send-to-tts": {"post": {"summary": "1-click import separated vocals into TTS Voice Library with optional WhisperX ASR", "responses": {"200": {"description": "Imported voice"}}}},
            "/apps/audio/api/status": {"get": {"summary": "Poll Audio Pro job status & history", "responses": {"200": {"description": "Status JSON"}}}},
            "/apps/post/api/upscale": {"post": {"summary": "Upscale video/image with SeedVR2-3B FP8 diffusion or Real-ESRGAN", "responses": {"200": {"description": "Job started"}}}},
            "/apps/post/api/interpolate": {"post": {"summary": "Interpolate video to 48/60fps with Practical-RIFE v4.25 (keeps audio)", "responses": {"200": {"description": "Job started"}}}},
            "/apps/post/api/lipsync": {"post": {"summary": "512p Lip-Sync or single-portrait talking head with ByteDance LatentSync 1.6", "responses": {"200": {"description": "Job started"}}}},
            "/apps/post/api/matting": {"post": {"summary": "BiRefNet transparent RGBA image cutout or video matting/bg-replace", "responses": {"200": {"description": "Job started"}}}},
            "/apps/post/api/status": {"get": {"summary": "Poll Video Post-Pro job status & history", "responses": {"200": {"description": "Status JSON"}}}},
            "/apps/lora/api/datasets": {"get": {"summary": "List LoRA datasets", "responses": {"200": {"description": "Datasets"}}}, "post": {"summary": "Create LoRA dataset", "responses": {"200": {"description": "Created"}}}},
            "/apps/lora/api/train": {"post": {"summary": "Start single-GPU Native ComfyUI Qwen-Image 2.1 BF16 LoRA training (lora/lokr/oft)", "responses": {"200": {"description": "Training started"}}}},
            "/apps/lora/api/status": {"get": {"summary": "Poll LoRA Forge training progress, step & loss", "responses": {"200": {"description": "Status JSON"}}}},
            "/apps/lora/api/loras": {"get": {"summary": "List trained & ComfyUI LoRA weights", "responses": {"200": {"description": "LoRAs list"}}}},
            "/apps/render/api/env": {"get": {"summary": "Get 3D Render Studio environment manifest & RENDER_ENV.md (Blender 5.2.1 OptiX, Three.js WebGL2 GPU, FFmpeg NVENC/libvmaf)", "responses": {"200": {"description": "Environment JSON + Markdown"}}}},
            "/apps/render/api/status": {"get": {"summary": "Get 3D Render Studio GPU, high-speed storage & active render job status", "responses": {"200": {"description": "Status JSON"}}}},
            "/apps/render/api/upload": {"post": {"summary": "Upload .blend, .zip (auto-unzip), .py, .mjs or assets to /content/render_work", "responses": {"200": {"description": "Uploaded file & extracted paths"}}}},
            "/apps/render/api/files": {"get": {"summary": "List files in /content/render_work/{projects,assets,outputs,cache,logs}", "responses": {"200": {"description": "Files list"}}}},
            "/apps/render/api/jobs/blender": {"post": {"summary": "Submit Blender 5.2.1 LTS Cycles OptiX / CUDA / EEVEE headless render job", "responses": {"200": {"description": "Job started"}}}},
            "/apps/render/api/jobs/three": {"post": {"summary": "Submit Node 26 + Playwright Chromium NVIDIA WebGL2 Three.js 4K offscreen render job", "responses": {"200": {"description": "Job started"}}}},
            "/apps/render/api/jobs/ffmpeg": {"post": {"summary": "Submit FFmpeg NVENC (h264/hevc/av1_nvenc), libx264rgb or libvmaf job", "responses": {"200": {"description": "Job started"}}}},
            "/apps/render/api/jobs/shell": {"post": {"summary": "Run custom 3D/video render pipeline command inside /content/render_work with /opt/render/env.sh", "responses": {"200": {"description": "Job started"}}}},
            "/apps/render/api/jobs": {"get": {"summary": "List render jobs, progress, peak GPU metrics & outputs", "responses": {"200": {"description": "Jobs list"}}}},
            "/apps/render/api/zip": {"get": {"summary": "Download an output directory as a zip archive", "responses": {"200": {"description": "ZIP stream"}}}},
            "/apps/drive/api/list": {"get": {"summary": "List Google Drive files (system studio dirs grouped in read-only __system__)", "responses": {"200": {"description": "Directory listing"}}}},
            "/apps/drive/api/upload": {"post": {"summary": "Upload file to personal Google Drive directory (403 on system dirs)", "responses": {"200": {"description": "Uploaded"}}}},
            "/apps/drive/api/download": {"get": {"summary": "Download or preview file from Google Drive", "responses": {"200": {"description": "File stream"}}}},
            "/apps/drive/api/item": {"delete": {"summary": "Delete personal file/folder on Google Drive (403 on system dirs)", "responses": {"200": {"description": "Deleted"}}}},
        },
    }


def build_ai_plugin_json(base_url: str) -> dict:
    b = base_url.rstrip("/")
    return {
        "schema_version": "v1",
        "name_for_human": "AI Creative Hub (9-in-1 Cloud Studio)",
        "name_for_model": "ai_creative_hub",
        "description_for_human": "Unified RTX PRO 6000 96GB cloud workstation for image, video (ComfyUI + Tela INT8), multimodal LLM, direct & cloning TTS, WhisperX ASR, AI music/Foley/stem separation, video upscale/RIFE/lip-sync/matting, and Qwen-Image 2.1 BF16 LoRA training.",
        "description_for_model": f"Read {b}/llms.txt and {b}/openapi.json for full instructions, or call authenticated GET {b}/ai for live voices, models, and assets.",
        "auth": {"type": "http", "authorization_type": "basic"},
        "api": {"type": "openapi", "url": f"{b}/openapi.json"},
        "llms_txt": f"{b}/llms.txt",
        "skill_md": f"{b}/studio/api/skill.md",
    }


def build_live_manifest(base_url: str, status_data: dict, tts_port: int = 8323) -> dict:
    b = base_url.rstrip("/")
    clone_voices = []
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{tts_port}/api/state", timeout=2.5) as r:
            st = json.loads(r.read().decode("utf-8", errors="replace"))
            for v in (st.get("voices") or [])[:40]:
                clone_voices.append({
                    "id": v.get("id"),
                    "name": v.get("name"),
                    "duration_s": v.get("duration_s"),
                    "has_transcript": bool(v.get("transcript")),
                    "builtin": bool(v.get("builtin")),
                })
    except Exception:
        pass

    sv = status_data.get("services") or {}
    assets = list_studio_assets(limit=8)
    return {
        "ok": True,
        "studio": {
            "name": "AI Creative Hub · RTX PRO 6000 (9-in-1)",
            "base_url": b,
            "gpu": status_data.get("gpu"),
            "ram": status_data.get("ram"),
            "idle_seconds": status_data.get("idle_seconds", 0),
            "auto_stop_minutes": status_data.get("auto_stop_minutes", 0),
            "drive_mounted": status_data.get("drive_mounted", False),
            "settings": status_data.get("settings"),
        },
        "discovery": {
            "llms_txt": f"{b}/llms.txt",
            "openapi_json": f"{b}/openapi.json",
            "skill_md": f"{b}/studio/api/skill.md",
        },
        "modules": {
            "image": {"online": bool((sv.get("image") or {}).get("ok")), "base": f"{b}/apps/image", "precision": "BF16", "generate": f"{b}/apps/image/api/generate", "status": f"{b}/apps/image/api/status"},
            "video": {"online": bool((sv.get("video") or {}).get("ok")), "base": f"{b}/apps/video", "engine": "MiniMax H3 ComfyUI (Pika 6-step + Ref2VA Shared INT8)", "generate": f"{b}/apps/video/api/generate", "job": f"{b}/apps/video/api/job", "note": "Do NOT send HEAD requests; use GET"},
            "tela": {"online": bool((sv.get("tela") or {}).get("ok")), "base": f"{b}/apps/tela", "engine": "Tela v0.4.34 Shared High-Spec INT8 (FL2VA + Ref2VA)", "generate": f"{b}/apps/tela/api/generate", "job": f"{b}/apps/tela/api/job"},
            "llm": {
                "online": bool((sv.get("llm") or {}).get("ok")),
                "loaded": bool((sv.get("llm") or {}).get("loaded")),
                "vision": bool((sv.get("llm") or {}).get("vision")),
                "model": (sv.get("llm") or {}).get("model") or "OpenUncensored/Qwen4-35B-A3B-Uncensored-Q4_K_M",
                "ctx_size": (sv.get("llm") or {}).get("ctx_size") or 131072,
                "openai_base": f"{b}/apps/llm/v1",
                "chats_api": f"{b}/apps/llm/api/chats",
            },
            "tts": {
                "online": bool((sv.get("tts") or {}).get("ok")),
                "direct_tts": {
                    "voices_url": f"{b}/studio/api/tts/voices",
                    "single_url": f"{b}/studio/api/tts/direct",
                    "dialogue_url": f"{b}/studio/api/tts/dialogue",
                    "postprocess_url": f"{b}/studio/api/tts/postprocess",
                    "curated_voices_count": len(CURATED_VOICES),
                    "default_voice": "zh-CN-XiaoxiaoNeural",
                },
                "cloning_tts": {
                    "base": f"{b}/apps/tts",
                    "installed_engines": INSTALLED_TTS_ENGINES,
                    "loaded_engines": (sv.get("tts") or {}).get("loaded_engines") or [],
                    "voices": clone_voices,
                },
            },
            "asr": {"online": bool((sv.get("asr") or {}).get("ok")), "base": f"{b}/apps/asr", "model": "WhisperX large-v3", "transcribe": f"{b}/apps/asr/transcribe"},
            "audio": {
                "online": bool((sv.get("audio") or {}).get("ok")),
                "base": f"{b}/apps/audio",
                "engines": ["ACE-Step 1.5 (Music/BGM)", "MMAudio large_44k_v2 (V2A Foley/SFX)", "Demucs v4 htdemucs (4-Stem)"],
                "music": f"{b}/apps/audio/api/music",
                "foley": f"{b}/apps/audio/api/foley",
                "separate": f"{b}/apps/audio/api/separate",
                "send_to_tts": f"{b}/apps/audio/api/send-to-tts",
                "status": f"{b}/apps/audio/api/status",
            },
            "post": {
                "online": bool((sv.get("post") or {}).get("ok")),
                "base": f"{b}/apps/post",
                "engines": ["SeedVR2-3B FP8", "Real-ESRGAN", "Practical-RIFE v4.25", "LatentSync 1.6 (512p)", "BiRefNet"],
                "upscale": f"{b}/apps/post/api/upscale",
                "interpolate": f"{b}/apps/post/api/interpolate",
                "lipsync": f"{b}/apps/post/api/lipsync",
                "matting": f"{b}/apps/post/api/matting",
                "status": f"{b}/apps/post/api/status",
            },
            "lora": {
                "online": bool((sv.get("lora") or {}).get("ok")),
                "base": f"{b}/apps/lora",
                "engine": "Native ComfyUI Qwen-Image 2.1 BF16 LoRA/LoKr/OFT Trainer + Qwen4 Auto-Caption",
                "datasets": f"{b}/apps/lora/api/datasets",
                "train": f"{b}/apps/lora/api/train",
                "loras": f"{b}/apps/lora/api/loras",
                "status": f"{b}/apps/lora/api/status",
            },
            "render": {
                "online": bool((sv.get("render") or {}).get("ok")),
                "base": f"{b}/apps/render",
                "engines": ["Blender 5.2.1 LTS (Cycles NVIDIA OptiX + OIDN GPU / EEVEE)", "Three.js + Playwright Chromium (NVIDIA EGL WebGL2 4K)", "FFmpeg NVENC (H.264/HEVC/AV1) + libx264rgb + libvmaf"],
                "env_doc": f"{b}/apps/render/api/env",
                "upload": f"{b}/apps/render/api/upload",
                "blender_job": f"{b}/apps/render/api/jobs/blender",
                "three_job": f"{b}/apps/render/api/jobs/three",
                "ffmpeg_job": f"{b}/apps/render/api/jobs/ffmpeg",
                "shell_job": f"{b}/apps/render/api/jobs/shell",
                "jobs": f"{b}/apps/render/api/jobs",
                "zip": f"{b}/apps/render/api/zip",
                "status": f"{b}/apps/render/api/status",
            },
            "drive": {
                "online": bool((sv.get("drive") or {}).get("ok")),
                "mounted": bool((sv.get("drive") or {}).get("mounted")),
                "base": f"{b}/apps/drive",
                "list": f"{b}/apps/drive/api/list",
                "upload": f"{b}/apps/drive/api/upload",
                "download": f"{b}/apps/drive/api/download",
                "status": f"{b}/apps/drive/api/status",
            },
        },
        "cloud_pipes": {
            "assets": f"{b}/studio/api/assets",
            "image_to_video": f"{b}/studio/api/pipe/image-to-video",
            "tts_to_video": f"{b}/studio/api/pipe/tts-to-video",
            "backup_data": f"{b}/studio/api/backup-data",
            "restore_data": f"{b}/studio/api/restore-data",
        },
        "recent_assets": assets,
    }


# ── 注入 TTS-Console 的「直接文字配音 + 多人播客 + 音频后期」全功能面板 ─────────────

TTS_DIRECT_UI_INJECT = r"""
<style id="studio-tts-direct-css">
.dt-wrap { max-width: 960px; margin: 0 auto; padding: 20px 18px 56px; color: var(--text, #F1EFEA); }
.dt-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap; margin-bottom: 14px; }
.dt-head h1 { margin: 0; font-size: 20px; font-weight: 650; }
.dt-sub { font-size: 12.5px; color: var(--mut, #98938B); margin-top: 3px; }
.dt-seg { display: inline-flex; background: var(--card, #1D1C1A); border: 1px solid var(--line, #2E2C29); border-radius: 999px; padding: 3px; gap: 3px; }
.dt-seg button { border: 0; background: transparent; color: var(--mut, #98938B); font-size: 12.5px; padding: 6px 14px; border-radius: 999px; cursor: pointer; font-weight: 500; }
.dt-seg button.on { background: rgba(226,164,65,0.16); color: #EDBC67; box-shadow: inset 0 0 0 1px rgba(226,164,65,0.45); }
.dt-card { background: var(--card, #1D1C1A); border: 1px solid var(--line, #2E2C29); border-radius: 13px; padding: 16px; margin-bottom: 14px; }
.dt-ta { width: 100%; min-height: 135px; resize: vertical; background: var(--input, #171614); color: var(--text, #F1EFEA); border: 1px solid var(--line, #2E2C29); border-radius: 10px; padding: 12px 14px; font-size: 14.5px; line-height: 1.65; outline: none; font-family: inherit; }
.dt-ta:focus { border-color: #E2A441; }
.dt-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; margin-top: 12px; }
.dt-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(195px, 1fr)); gap: 7px; margin-top: 10px; max-height: 225px; overflow-y: auto; padding-right: 4px; }
.dt-vchip { text-align: left; border: 1px solid var(--line, #2E2C29); background: var(--input, #171614); color: var(--text, #F1EFEA); border-radius: 9px; padding: 8px 10px; cursor: pointer; transition: all .14s; }
.dt-vchip:hover { border-color: #413E39; background: #242220; }
.dt-vchip.on { border-color: rgba(226,164,65,0.65); background: rgba(226,164,65,0.13); }
.dt-vchip .vn { font-size: 12.5px; font-weight: 600; }
.dt-vchip .vs { font-size: 11px; color: var(--mut, #98938B); margin-top: 2px; }
.dt-ctl { display: flex; align-items: center; gap: 8px; font-size: 12.5px; color: var(--mut, #98938B); background: var(--input, #171614); border: 1px solid var(--line, #2E2C29); border-radius: 9px; padding: 6px 11px; }
.dt-ctl b { color: #EDBC67; font-family: monospace; min-width: 42px; text-align: right; }
.dt-ctl input[type=range] { width: 92px; accent-color: #E2A441; }
.dt-go { border: 0; background: #E2A441; color: #1A1306; font-weight: 650; font-size: 13.5px; padding: 9px 20px; border-radius: 999px; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; }
.dt-go:hover:not(:disabled) { background: #EDBC67; }
.dt-go:disabled { opacity: 0.45; cursor: not-allowed; }
.dt-btn { border: 1px solid var(--line, #2E2C29); background: #252421; color: var(--text, #F1EFEA); font-size: 12px; padding: 5px 11px; border-radius: 8px; cursor: pointer; text-decoration: none; display: inline-flex; align-items: center; gap: 4px; }
.dt-btn:hover { border-color: rgba(226,164,65,0.5); color: #EDBC67; }
.dt-res { display: none; }
.dt-res.show { display: block; }
.dt-srt { margin-top: 10px; max-height: 150px; overflow-y: auto; background: #11100F; border: 1px solid var(--line, #2E2C29); border-radius: 8px; padding: 10px; font-family: monospace; font-size: 11.5px; color: #C9C4BC; white-space: pre-wrap; }
.dt-spk-row { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 8px; }
.dt-spk-item { display: inline-flex; align-items: center; gap: 6px; background: var(--input, #171614); border: 1px solid var(--line, #2E2C29); border-radius: 8px; padding: 5px 9px; font-size: 12px; }
.dt-spk-item select { background: #252421; color: #F1EFEA; border: 1px solid #3F3C37; border-radius: 6px; padding: 3px 6px; font-size: 12px; }
.dt-hist-item { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 9px 11px; border-radius: 9px; background: var(--input, #171614); border: 1px solid var(--line, #2E2C29); margin-top: 7px; flex-wrap: wrap; }
</style>
<script>
window.addEventListener("DOMContentLoaded", function(){
  var brand = document.querySelector(".brandname");
  if (brand) brand.textContent = "TTS 语音创作台";

  var nav = document.querySelector("header.topbar nav.tabs");
  var main = document.querySelector("main");
  if (!nav || !main || document.getElementById("tab-direct-tts")) return;

  // 在原版「工作台 / 成果库 / 声音库」最左侧增加「直接文字配音」标签
  var dtBtn = document.createElement("button");
  dtBtn.className = "tabbtn";
  dtBtn.id = "btnTabDirectTts";
  dtBtn.textContent = "⚡ 直接配音";
  dtBtn.title = "免参考音频、0 显存直接文字转语音 + 多人播客对话 + SRT 字幕";
  nav.insertBefore(dtBtn, nav.firstChild);

  var sec = document.createElement("section");
  sec.className = "tab";
  sec.id = "tab-direct-tts";
  sec.style.display = "none";
  sec.innerHTML = [
    '<div class="dt-wrap">',
    '  <div class="dt-head">',
    '    <div><h1>⚡ 直接文字配音 · 免参考音秒出音频</h1><div class="dt-sub">20+ 精选神经音色（普通话 / 粤语 / 台湾 / 方言 / 英日韩）· 0 显存占用 · 自动同步生成 SRT 字幕</div></div>',
    '    <div class="dt-seg" id="dtModeSeg"><button class="on" data-m="single">🎙️ 单人朗读</button><button data-m="dialogue">🎭 多人播客/对话</button></div>',
    '  </div>',
    '  <div class="dt-card">',
    '    <textarea id="directTtsText" class="dt-ta" placeholder="直接输入或粘贴任意文稿，点下方按钮 1 秒生成音频 + SRT 字幕…"></textarea>',
    '    <div class="dt-row" style="justify-content:space-between;">',
    '      <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">',
    '        <span id="dtCharCnt" style="font-size:12px;color:var(--mut,#98938B);font-family:monospace;">0 字</span>',
    '        <button class="dt-btn" id="dtDemoSingle">填入单人示例</button>',
    '        <button class="dt-btn" id="dtDemoDialog" style="display:none;">填入双人播客示例</button>',
    '      </div>',
    '      <div style="display:flex;gap:8px;flex-wrap:wrap;">',
    '        <label class="dt-ctl">语速 <input type="range" id="dtRate" min="-50" max="80" step="5" value="0"><b id="dtRateVal">+0%</b></label>',
    '        <label class="dt-ctl">音调 <input type="range" id="dtPitch" min="-20" max="20" step="2" value="0"><b id="dtPitchVal">+0Hz</b></label>',
    '        <label class="dt-ctl" id="dtPauseBox" style="display:none;">句间停顿 <input type="range" id="dtPause" min="100" max="1200" step="50" value="350"><b id="dtPauseVal">350ms</b></label>',
    '        <label class="dt-ctl" style="cursor:pointer;"><input type="checkbox" id="dtNorm" checked> -16 LUFS 响度均衡</label>',
    '        <label class="dt-ctl" style="cursor:pointer;"><input type="checkbox" id="dtTrim"> 去首尾静音</label>',
    '      </div>',
    '    </div>',
    '    <div id="dtSingleVoiceBox">',
    '      <div class="dt-row" id="dtGroupBar" style="margin-top:12px;gap:6px;"></div>',
    '      <div class="dt-grid" id="dtVoiceGrid"></div>',
    '    </div>',
    '    <div id="dtDialogVoiceBox" style="display:none;margin-top:12px;">',
    '      <div style="font-size:12px;color:var(--mut,#98938B);">每行写「角色名: 台词」，系统自动识别角色并分配独立音色：</div>',
    '      <div class="dt-spk-row" id="dtSpkList"></div>',
    '    </div>',
    '    <div class="dt-row" style="margin-top:14px;">',
    '      <button class="dt-go" id="dtBtnGen">⚡ 立即生成音频 + SRT 字幕</button>',
    '      <span id="dtStatus" style="font-size:12.5px;color:var(--mut,#98938B);">就绪 · 无需参考录音、不占显卡显存</span>',
    '    </div>',
    '  </div>',
    '  <div class="dt-card dt-res" id="dtResultCard">',
    '    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap;">',
    '      <div><b id="dtResTitle">生成完成</b> <span id="dtResMeta" style="font-size:12px;color:var(--mut,#98938B);font-family:monospace;"></span></div>',
    '      <div style="display:flex;gap:6px;flex-wrap:wrap;" id="dtResActs"></div>',
    '    </div>',
    '    <audio id="dtPlayer" controls style="width:100%;margin-top:10px;"></audio>',
    '    <pre id="dtSrtBox" class="dt-srt"></pre>',
    '  </div>',
    '  <div class="dt-card">',
    '    <div style="display:flex;justify-content:space-between;align-items:center;"><b style="font-size:13.5px;">最近直接配音记录</b><button class="dt-btn" id="dtRefreshHist">↻ 刷新</button></div>',
    '    <div id="dtHistList" style="margin-top:6px;font-size:12.5px;color:var(--mut,#98938B);">加载中…</div>',
    '  </div>',
    '</div>'
  ].join("");
  main.appendChild(sec);

  var dtMode = "single";
  var voices = [];
  var selGroup = "全部";
  var selVoice = "zh-CN-XiaoxiaoNeural";
  var spkVoiceMap = {};
  var lastTask = null;

  function showDirectTab(){
    nav.querySelectorAll(".tabbtn").forEach(function(b){ b.classList.remove("on"); });
    dtBtn.classList.add("on");
    main.querySelectorAll("section.tab").forEach(function(s){
      s.classList.remove("on");
      if (s.id !== "tab-direct-tts") s.style.display = "none";
    });
    sec.style.display = "block";
    sec.classList.add("on");
  }

  dtBtn.addEventListener("click", showDirectTab);
  nav.querySelectorAll(".tabbtn[data-tab]").forEach(function(b){
    b.addEventListener("click", function(){
      dtBtn.classList.remove("on");
      sec.style.display = "none";
      sec.classList.remove("on");
      main.querySelectorAll("section.tab").forEach(function(s){
        if (s.id !== "tab-direct-tts") s.style.display = "";
      });
    });
  });

  var ta = document.getElementById("directTtsText");
  var stEl = document.getElementById("dtStatus");
  var rateEl = document.getElementById("dtRate"), pitchEl = document.getElementById("dtPitch"), pauseEl = document.getElementById("dtPause");

  function syncSliders(){
    var rv = Number(rateEl.value); document.getElementById("dtRateVal").textContent = (rv >= 0 ? "+" : "") + rv + "%";
    var pv = Number(pitchEl.value); document.getElementById("dtPitchVal").textContent = (pv >= 0 ? "+" : "") + pv + "Hz";
    document.getElementById("dtPauseVal").textContent = pauseEl.value + "ms";
  }
  rateEl.oninput = pitchEl.oninput = pauseEl.oninput = syncSliders;

  function detectSpeakers(){
    if (dtMode !== "dialogue") return;
    var lines = (ta.value || "").split("\n");
    var found = [];
    lines.forEach(function(l){
      var m = l.trim().match(/^([^:：]{1,24}?)\s*[:：]\s*(.+)$/);
      if (m && found.indexOf(m[1].trim()) < 0) found.push(m[1].trim());
    });
    var defaults = ["zh-CN-YunxiNeural", "zh-CN-XiaoxiaoNeural", "zh-CN-YunjianNeural", "zh-CN-XiaoyiNeural"];
    var box = document.getElementById("dtSpkList");
    box.innerHTML = "";
    if (!found.length) {
      box.innerHTML = '<span style="font-size:12px;color:var(--mut,#98938B);">暂未检测到角色，请按「角色A: 台词」格式输入</span>';
      return;
    }
    found.forEach(function(spk, idx){
      if (!spkVoiceMap[spk]) spkVoiceMap[spk] = defaults[idx % defaults.length];
      var wrap = document.createElement("div");
      wrap.className = "dt-spk-item";
      var sel = document.createElement("select");
      voices.forEach(function(v){
        var o = document.createElement("option");
        o.value = v.id; o.textContent = v.name;
        if (v.id === spkVoiceMap[spk]) o.selected = true;
        sel.appendChild(o);
      });
      sel.onchange = function(){ spkVoiceMap[spk] = sel.value; };
      wrap.innerHTML = "<b>" + spk + "</b>";
      wrap.appendChild(sel);
      box.appendChild(wrap);
    });
  }

  ta.addEventListener("input", function(){
    document.getElementById("dtCharCnt").textContent = ta.value.length + " 字";
    detectSpeakers();
  });

  document.querySelectorAll("#dtModeSeg button").forEach(function(b){
    b.onclick = function(){
      dtMode = b.dataset.m;
      document.querySelectorAll("#dtModeSeg button").forEach(function(x){ x.classList.toggle("on", x === b); });
      var isDlg = dtMode === "dialogue";
      document.getElementById("dtSingleVoiceBox").style.display = isDlg ? "none" : "";
      document.getElementById("dtDialogVoiceBox").style.display = isDlg ? "" : "none";
      document.getElementById("dtPauseBox").style.display = isDlg ? "" : "none";
      document.getElementById("dtDemoSingle").style.display = isDlg ? "none" : "";
      document.getElementById("dtDemoDialog").style.display = isDlg ? "" : "none";
      ta.placeholder = isDlg
        ? "每行「角色: 台词」，例如：\n主持人: 欢迎来到云端全能创作中枢！\n嘉宾: 这里的六大引擎都能免下载联动，太丝滑了。"
        : "直接输入或粘贴任意文稿，点下方按钮 1 秒生成音频 + SRT 字幕…";
      detectSpeakers();
    };
  });

  document.getElementById("dtDemoSingle").onclick = function(){
    ta.value = "欢迎使用云端 AI 创作中枢的直接文字配音功能。无需准备任何参考录音，不占用显卡显存，输入文稿一秒即可生成广播级配音与精准字幕。";
    ta.dispatchEvent(new Event("input"));
  };
  document.getElementById("dtDemoDialog").onclick = function(){
    ta.value = "主持人: 大家好，欢迎来到今天的科技播客！最近云端创作工作站体验怎么样？\n嘉宾: 太爽了！文字配音、声音克隆、画图和视频生成全在一个页面里，连文件都不用来回下载。\n主持人: 确实，现在我们正在听的这段双人对话，就是一秒自动合成的。";
    ta.dispatchEvent(new Event("input"));
  };

  function renderVoices(){
    var groups = ["全部"];
    voices.forEach(function(v){ if (groups.indexOf(v.group) < 0) groups.push(v.group); });
    var gb = document.getElementById("dtGroupBar");
    gb.innerHTML = "";
    groups.forEach(function(g){
      var b = document.createElement("button");
      b.className = "dt-btn";
      if (g === selGroup) { b.style.borderColor = "#E2A441"; b.style.color = "#EDBC67"; }
      b.textContent = g;
      b.onclick = function(){ selGroup = g; renderVoices(); };
      gb.appendChild(b);
    });
    var grid = document.getElementById("dtVoiceGrid");
    grid.innerHTML = "";
    voices.filter(function(v){ return selGroup === "全部" || v.group === selGroup; }).forEach(function(v){
      var c = document.createElement("button");
      c.className = "dt-vchip" + (v.id === selVoice ? " on" : "");
      c.innerHTML = '<div class="vn">' + v.name + '</div><div class="vs">' + v.style + '</div>';
      c.onclick = function(){ selVoice = v.id; renderVoices(); };
      grid.appendChild(c);
    });
  }

  function showResult(d){
    lastTask = d;
    var card = document.getElementById("dtResultCard");
    card.classList.add("show");
    document.getElementById("dtResTitle").textContent = "✅ " + (d.voice_name || "生成完成");
    document.getElementById("dtResMeta").textContent = (d.duration_s || 0) + "s · 耗时 " + (d.elapsed_s || 0) + "s · " + d.task_id;
    var pl = document.getElementById("dtPlayer");
    pl.src = d.audio_url + "?t=" + Date.now();
    pl.play().catch(function(){});
    document.getElementById("dtSrtBox").textContent = d.srt || "(无字幕)";
    var acts = document.getElementById("dtResActs");
    acts.innerHTML = "";
    function addLink(lbl, href, dl){
      var a = document.createElement("a"); a.className = "dt-btn"; a.textContent = lbl; a.href = href; if (dl) a.download = dl; acts.appendChild(a);
    }
    addLink("⬇ WAV", d.audio_url, d.task_id + ".wav");
    if (d.mp3_url) addLink("⬇ MP3", d.mp3_url, d.task_id + ".mp3");
    if (d.srt_url) addLink("⬇ SRT 字幕", d.srt_url, d.task_id + ".srt");

    function addAct(lbl, fn){
      var b = document.createElement("button"); b.className = "dt-btn"; b.textContent = lbl; b.onclick = fn; acts.appendChild(b);
    }
    addAct("⚡ 直传 Tela 视频", function(){ pipeAudio(d.task_id, "tela"); });
    addAct("🎬 直传 H3 视频", function(){ pipeAudio(d.task_id, "video"); });
    addAct("🧬 存入克隆声音库", async function(){
      stEl.textContent = "正在导入声音库…";
      var r = await fetch("/studio/api/tts/save-as-voice", {
        method: "POST", headers: {"Content-Type":"application/json"},
        body: JSON.stringify({ task_id: d.task_id, name: (d.voice_name || d.task_id).slice(0, 18) })
      });
      var j = await r.json();
      stEl.textContent = j.ok ? "✅ 已存入「声音库」(" + j.voice.id + ")，可去声音克隆页精修" : ("失败: " + (j.error || ""));
    });
  }

  async function pipeAudio(tid, target){
    stEl.textContent = "正在云端直传音频到 " + target + "…";
    try {
      var r = await fetch("/studio/api/pipe/tts-to-video", {
        method: "POST", headers: {"Content-Type":"application/json"},
        body: JSON.stringify({ task_id: tid, target: target, role: target === "tela" ? "ref_audio" : "guide_audio" })
      });
      var j = await r.json();
      if (!j.ok) throw new Error(j.error || "直传失败");
      stEl.textContent = "✅ 已云端直传至 " + target + " (" + (j.upload && j.upload.name) + ")";
      if (window.parent && window.parent !== window) {
        window.parent.postMessage({ type: "studio-pipe-open", target: target, role: j.role, upload: j.upload }, "*");
      }
    } catch (e) { stEl.textContent = "❌ " + e.message; }
  }

  async function loadHistory(){
    try {
      var r = await fetch("/studio/api/tts/history", { cache: "no-store" });
      var d = await r.json();
      var box = document.getElementById("dtHistList");
      var list = d.items || [];
      if (!list.length) { box.textContent = "暂无记录，在上方输入文字即可 1 秒生成。"; return; }
      box.innerHTML = "";
      list.slice(0, 12).forEach(function(it){
        var row = document.createElement("div");
        row.className = "dt-hist-item";
        row.innerHTML = '<div style="min-width:0;flex:1;"><div style="font-weight:600;color:#F1EFEA;">' + (it.voice_name || it.voice) + ' <span style="font-family:monospace;font-size:11px;color:#98938B;">' + (it.duration_s||0) + 's · ' + (it.created||"") + '</span></div><div style="font-size:11.5px;color:#98938B;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">' + (it.text||"").slice(0, 64) + '</div></div>';
        var right = document.createElement("div");
        right.style.cssText = "display:flex;gap:5px;align-items:center;flex-wrap:wrap;";
        var au = document.createElement("audio"); au.controls = true; au.src = it.audio_url; au.style.height = "28px";
        right.appendChild(au);
        var bT = document.createElement("button"); bT.className = "dt-btn"; bT.textContent = "⚡ Tela"; bT.onclick = function(){ pipeAudio(it.task_id, "tela"); };
        right.appendChild(bT);
        var aD = document.createElement("a"); aD.className = "dt-btn"; aD.textContent = "⬇"; aD.href = it.mp3_url || it.audio_url; aD.download = it.task_id + ".mp3";
        right.appendChild(aD);
        row.appendChild(right);
        box.appendChild(row);
      });
    } catch (e) {}
  }

  document.getElementById("dtRefreshHist").onclick = loadHistory;

  document.getElementById("dtBtnGen").onclick = async function(){
    var txt = ta.value.trim();
    if (!txt) { stEl.textContent = "请先输入配音文稿"; return; }
    var btn = document.getElementById("dtBtnGen");
    btn.disabled = true;
    stEl.textContent = dtMode === "dialogue" ? "正在分角合成多人对话 + 拼接音频…" : "正在合成音频与 SRT 字幕…";
    try {
      var url = dtMode === "dialogue" ? "/studio/api/tts/dialogue" : "/studio/api/tts/direct";
      var body = dtMode === "dialogue"
        ? { script: txt, voice_map: spkVoiceMap, pause_ms: Number(pauseEl.value), rate: document.getElementById("dtRateVal").textContent, pitch: document.getElementById("dtPitchVal").textContent, normalize: document.getElementById("dtNorm").checked }
        : { text: txt, voice: selVoice, rate: document.getElementById("dtRateVal").textContent, pitch: document.getElementById("dtPitchVal").textContent, normalize: document.getElementById("dtNorm").checked, trim_silence: document.getElementById("dtTrim").checked };
      var r = await fetch(url, { method: "POST", headers: {"Content-Type":"application/json"}, body: JSON.stringify(body) });
      var d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.error || ("HTTP " + r.status));
      stEl.textContent = "✅ 合成完成 (" + d.duration_s + "s 音频，耗时 " + d.elapsed_s + "s)";
      showResult(d);
      loadHistory();
    } catch (e) {
      stEl.textContent = "❌ 合成失败: " + e.message;
    } finally {
      btn.disabled = false;
    }
  };

  // 初始化音色列表与历史
  fetch("/studio/api/tts/voices", { cache: "no-store" })
    .then(function(r){ return r.json(); })
    .then(function(d){ voices = d.voices || []; renderVoices(); })
    .catch(function(){});
  loadHistory();
  syncSliders();
});
</script>
"""
