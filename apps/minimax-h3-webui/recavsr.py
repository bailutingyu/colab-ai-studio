"""ReCaVSR 超分：档位表、切点检测、工作流构造、音轨回填。

上游：中科大的 ReCaVSR（单步流式扩散视频超分，底座 Wan2.2 TI2V-5B），ComfyUI 节点是
PedroMarinhoDev/ComfyUI-ReCaVSR（需 ComfyUI ≥ 0.44）。它先处理 21 帧、之后每次 8 帧，
每块只去噪一步，沿用上一块的 latent 和注意力缓存；自带的 FlashDecoder 解完一块就编码进视频，
所以**片子再长也不多占内存**，只多费时间和硬盘。

2026-11-12 4090 实测（int8 主模型 + fast 内核 + FlashDecoder，热启动，同片对 SeedVR2 2K）：
  - 5 秒 119 帧 → 2K：33 秒（SeedVR2 326 秒）；10 秒 243 帧：2K 53 秒、1080p 29 秒、4K 130 秒
    （SeedVR2 2K 562 秒，默认参数还会把 48 GB 内存撑爆）。显存峰值约 17 GB，ComfyUI 内存约 9.7 GB。
  - 人脸不换人（皇帝 / 新娘 / 老人 / 口播医生都忠实），比 SeedVR2 略软一点。
  - **画面里的字糊得比 SeedVR2 狠**：图标标签 Finder → "Fodor"、Photoshop → "Phdochop"。
    带 UI / 文字的片子仍走 SeedVR2。
  - **切点之后会变糊**：模型把整条片当一个镜头，硬切后的头半秒还沾着上一个镜头，
    比按镜头拆开超分软 20–26%，短镜头整段软约 10%。所以本引擎先用 ffmpeg 找切点
    （场景分阈值 0.2：实测真切点 0.31–0.63，段内大动作 / 运镜最高 0.10），
    在**同一条工作流里**用核心节点 Video Slice 按镜头切、各自超分、ConcatenateVideo 转封装拼回，
    耗时和整条直接超几乎一样（16 秒 5 个切点：97.6 秒 vs 93 秒）。
  - 缩放倍数可以传非 0.25 整倍数（1440 / 768 = 1.875），直接出目标尺寸，不用先超 2 倍再缩。
  - 拆段时每段音频各自重编码，拼完会短约 0.16 秒、接缝错位 8–32 ms——所以下载回来后
    用 ffmpeg 把源片原音轨直接装回去（不重编码），没拆段时也这么做，声音和源片逐字节一致。
  - 节点的 `decoder: vae`（Wan2.2 VAE 解码）别用：2688×1536 解码 18 分钟没完、显存吃满、
    /interrupt 打不断，只能重启 ComfyUI。这里写死 FlashDecoder。

本机没有 ffmpeg 时：不拆段（整条一次超）、音轨用节点自己带的，照样能出片，只是多切点的片子
切点后会软一点。
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

NODE = "ReCaVSRUpscale"
LOADER_NODE = "ReCaVSRLoader"
NODE_REPO = "https://github.com/PedroMarinhoDev/ComfyUI-ReCaVSR"
MIN_COMFY = "0.44.0"
FOLDER = "recavsr"                      # 节点注册的 models 子目录
REPO_OFFICIAL = "kopper/ReCaVSR"        # 原版：bf16 主模型 + prompt + FlashDecoder
REPO_INT8 = "PedroMarinhoDev/ReCaVSR-ComfyUI"   # 节点作者转的 int8 ConvRot 主模型

# ---------- 档位 ----------

# 短边目标；倍数 = 目标短边 / 源片短边，节点按这个倍数逐边四舍五入（768 源片 → 1440 正好 1.875 倍）。
# fps 是 4090 热启动、int8 主模型时「输出帧 / 秒」的实测值，估时用。
RESOLUTIONS = [
    {"key": "1440", "short": 1440, "label": "2K（推荐）", "fps": 4.6,
     "hint": "10 秒片约 1 分钟"},
    {"key": "1080", "short": 1080, "label": "1080p", "fps": 10.3,
     "hint": "最快，10 秒片约半分钟"},
    {"key": "2160", "short": 2160, "label": "4K", "fps": 1.9,
     "hint": "原生直出 4K，10 秒片约 2 分钟多"},
]
DEFAULT_RESOLUTION = "1440"
RES_BY_KEY = {r["key"]: r for r in RESOLUTIONS}
LOAD_SECS = 15                          # 冷启动把 6 GB 主模型搬上卡、首次编译 Triton 内核

SCENE_THRESHOLD = 0.2                   # ffmpeg scene 分；实测真切点 ≥ 0.31，段内动作 ≤ 0.10
MIN_SHOT_FRAMES = 6                     # 比这还短的「镜头」（闪白、误检）并进前一段
MAX_SEGMENTS = 100                      # ConcatenateVideo 的 autogrow 上限


def pick_transformer(names: list[str]) -> str:
    """int8 优先：同卡快 1.4–1.8 倍、少 4 GB 显存，画面和 bf16 差 47–48 dB（看不出）。"""
    names = [n for n in names if n.split("/")[-1].startswith("transformer")]
    return (next((n for n in names if "int8" in n.lower()), "")
            or next(iter(names), ""))


def scale_for(src_short: int, target_short: int) -> float:
    """目标短边 / 源片短边，保留 5 位小数（节点逐边四舍五入，768 → 1440 正好是 1.875）。"""
    if not src_short:
        raise ValueError("拿不到源片分辨率")
    return round(target_short / src_short, 5)


def parse_size(text: str) -> tuple[int, int]:
    """画廊索引里的 size 是「768×1344」这种；超过的片子是「短边 1440」，那种返回 (0, 0)。"""
    m = re.search(r"(\d+)\s*[×xX*]\s*(\d+)", str(text or ""))
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


# ---------- 本机 ffmpeg：探测、找切点、装回原音轨 ----------

def have_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def probe(path: str | Path) -> dict:
    """{width, height, fps, frames, has_audio}。要 ffprobe；没有就返回空字典。"""
    if not shutil.which("ffprobe"):
        return {}
    r = subprocess.run(["ffprobe", "-v", "error", "-count_packets", "-show_entries",
                        "stream=codec_type,width,height,r_frame_rate,nb_read_packets",
                        "-of", "json", str(path)], capture_output=True, text=True, timeout=120)
    try:
        streams = json.loads(r.stdout or "{}").get("streams") or []
    except ValueError:
        return {}
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not v:
        return {}
    num, _, den = str(v.get("r_frame_rate") or "24/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 24.0
    return {"width": int(v.get("width") or 0), "height": int(v.get("height") or 0),
            "fps": fps, "frames": int(v.get("nb_read_packets") or 0),
            "has_audio": any(s.get("codec_type") == "audio" for s in streams)}


def detect_cuts(path: str | Path, fps: float, threshold: float = SCENE_THRESHOLD) -> list[int]:
    """硬切点（新镜头第一帧的帧号）。没有 ffmpeg 或出错返回空列表 = 不拆段。"""
    if not shutil.which("ffmpeg"):
        return []
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-an", "-vf",
                        f"select=gt(scene\\,{threshold}),metadata=print", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=1800)
    times = [float(t) for t in re.findall(r"pts_time:([0-9.]+)", r.stderr or "")]
    return sorted({round(t * fps) for t in times if t > 0})


def plan_segments(cuts: list[int], total: int,
                  min_frames: int = MIN_SHOT_FRAMES, max_segments: int = MAX_SEGMENTS) -> list[tuple[int, int]]:
    """切点 → [(起始帧, 帧数), …]。太短的镜头并进前一段；段数超上限就合并最短的相邻段。"""
    bounds = [0]
    for c in sorted(set(cuts)):
        if 0 < c < total and c - bounds[-1] >= min_frames:
            bounds.append(c)
    if len(bounds) > 1 and total - bounds[-1] < min_frames:
        bounds.pop()                     # 片尾的碎镜头并进前一段
    bounds.append(total)
    segs = [(a, b - a) for a, b in zip(bounds, bounds[1:]) if b > a]
    while len(segs) > max_segments:
        i = min(range(1, len(segs)), key=lambda k: segs[k - 1][1] + segs[k][1])
        segs[i - 1:i + 1] = [(segs[i - 1][0], segs[i - 1][1] + segs[i][1])]
    return segs


def restore_audio(upscaled: str | Path, source: str | Path) -> bool:
    """把源片的原音轨原样装回超分结果（画面只转封装、音频不重编码）。成功返回 True，失败原片不动。"""
    if not shutil.which("ffmpeg"):
        return False
    up = Path(upscaled)
    tmp = up.with_name(up.stem + ".remux" + up.suffix)
    r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(up), "-i", str(source),
                        "-map", "0:v:0", "-map", "1:a:0?", "-c", "copy", "-shortest",
                        "-movflags", "+faststart", str(tmp)], capture_output=True, text=True, timeout=600)
    if r.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
        tmp.unlink(missing_ok=True)
        return False
    tmp.replace(up)
    return True


# ---------- 工作流 ----------

def build(video_name: str, *, transformer: str, scale: float, segments: list[tuple[int, int]] | None = None,
          fps: float = 24.0, seed: int = 42, filename_prefix: str = "upscale/recavsr") -> dict:
    """拼一份 API 格式工作流。

    segments 为空或只有一段：载入视频 → ReCaVSR → 保存。
    多段：载入视频 → 每段一个 Video Slice（只记时间窗口、不解码，ReCaVSR 读帧时遵守它，
    仍是流式）→ 各自 ReCaVSR → ConcatenateVideo（已编码的片段直接转封装）→ 保存。
    """
    wf: dict = {
        "1": {"class_type": "LoadVideo", "inputs": {"file": video_name}},
        "2": {"class_type": LOADER_NODE, "inputs": {"transformer": transformer}},
    }
    up_inputs = {"model": ["2", 0], "scale": float(scale), "color_fix": "none", "seed": int(seed),
                 "decoder": "flashdecoder", "kernels": "fast", "kv_offload": False, "encoder": "auto"}
    segs = list(segments or [])
    if len(segs) <= 1:
        wf["10"] = {"class_type": NODE, "inputs": {**up_inputs, "video": ["1", 0]}}
        last = ["10", 0]
    else:
        concat = {"codec": "auto"}
        for i, (start, length) in enumerate(segs):
            s, u = f"s{i}", f"u{i}"
            # 起点取帧时刻；时长按帧数算。节点按 pts >= start 取帧，float 误差落不到相邻帧上
            wf[s] = {"class_type": "Video Slice", "inputs": {
                "video": ["1", 0], "start_time": round(start / fps, 6),
                "duration": round(length / fps, 6), "strict_duration": False}}
            wf[u] = {"class_type": NODE, "inputs": {**up_inputs, "video": [s, 0]}}
            # autogrow 输入在 API 格式里是点号平铺：videos.video0、videos.video1 …
            concat[f"videos.video{i}"] = [u, 0]
        wf["90"] = {"class_type": "ConcatenateVideo", "inputs": concat}
        last = ["90", 0]
    wf["99"] = {"class_type": "SaveVideo", "inputs": {
        "video": last, "filename_prefix": filename_prefix, "format": "auto", "codec": "auto"}}
    return wf


def estimate_seconds(frames: int, target_short: int) -> int:
    """粗估整条耗时（秒），4090 基准，含冷启动。"""
    r = next((x for x in RESOLUTIONS if x["short"] == int(target_short)), RES_BY_KEY[DEFAULT_RESOLUTION])
    return int(LOAD_SECS + frames / r["fps"])
