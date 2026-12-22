"""把网页参数拼成 ComfyUI 的 API 格式 prompt（/prompt 接口吃的那种）。

Qwen Image 2.1 的文生图和图像编辑用的是**同一套三个模型文件**，区别只在节点接法：

    文生图   UNET ─────────────────────► KSampler ◄─ EmptyLatentImage(width,height)
             CLIP ─► TextEncodeQwenImage21 ─┘(positive/negative)

    图像编辑 UNET ─► QwenImage21Cache ─────► KSampler ◄─ TextEncodeQwenImage21.latent（跟 image_1 同尺寸）
             CLIP ┐                            ▲        或 EmptyLatentImage（自定义尺寸时）
             VAE  ┴► TextEncodeQwenImage21 ────┘(positive/negative)
             LoadImage×N ─► images.image_N ─┘

节点连线照抄官方模板 image_qwen_image_2_1_t2i / image_qwen_image_2_1_image_edit
（ComfyUI v0.37.0 自带，`comfyui_workflow_templates_json`），只是把子图摊平了。

几个 API 格式的写法坑（源码 comfy_api/latest/_io.py 里核实过）：
- 可增长输入（Autogrow）在 API prompt 里是点号键：`"images.image_1": ["节点号", 0]`
- 动态组合（DynamicCombo）的子项也是点号键：`"format": "png"` + `"format.bit_depth": "8-bit"`
- 有参考图时 vae 必须接给编码节点，否则参考图只被视觉塔看到、不会以 latent 拼进序列
"""
from __future__ import annotations

import math
import random

# 节点号固定，进度解析（server.py 的 stage 表）靠它们认节点
N_UNET, N_CLIP, N_VAE = "unet", "clip", "vae"
N_ENC, N_CACHE, N_EMPTY, N_KS, N_DEC, N_SAVE = "enc", "cache", "empty", "ks", "dec", "save"
SAMPLER_NODE = N_KS

MAX_REFS = 10                      # 官方模板开到 image_10；节点本身支持到 16
MAX_PIXELS = 5_000_000             # 原生 2K 是 4.2MP，再往上显存和画质都没保证

ASPECTS = {                        # 和核心 ResolutionSelector 节点的选项一致
    "1:1": 1.0, "2:3": 2 / 3, "3:2": 3 / 2, "3:4": 3 / 4, "4:3": 4 / 3,
    "9:16": 9 / 16, "16:9": 16 / 9, "21:9": 21 / 9,
}

SAMPLERS = ["euler", "euler_ancestral", "dpmpp_2m", "dpmpp_2m_sde", "res_multistep",
            "lcm", "uni_pc", "ddim"]
SCHEDULERS = ["simple", "normal", "sgm_uniform", "beta", "karras", "exponential", "linear_quadratic"]


def size_for(aspect: str, megapixels: float, multiple: int = 32) -> tuple[int, int]:
    """复刻核心 ResolutionSelector：按总像素与宽高比算尺寸，取到 multiple 的倍数。

    模型说明里写的是 Prefer multiples of 32，所以默认 32 而不是模板里的 8。
    """
    ratio = ASPECTS.get(aspect, 1.0)
    # 1 MP 按 1024² 算而不是 1,000,000：这样 1:1 正好 1024×1024、4 MP 正好原生 2K（2048×2048）
    total = max(0.1, min(16.0, float(megapixels))) * 1024 * 1024
    w = math.sqrt(total * ratio)
    h = w / ratio
    w = max(multiple, int(round(w / multiple)) * multiple)
    h = max(multiple, int(round(h / multiple)) * multiple)
    return w, h


def normalize(params: dict) -> dict:
    """把网页传来的参数清洗成确定的一份（seed 定死、尺寸算好），入库和拼图都用它。"""
    p = dict(params or {})
    refs = [str(x) for x in (p.get("refs") or []) if x][:MAX_REFS]
    mode = "edit" if refs else "t2i"

    seed = p.get("seed")
    try:
        seed = int(seed)
    except (TypeError, ValueError):
        seed = -1
    if seed < 0:
        seed = random.randint(0, 2**53 - 1)     # JS 端安全整数上限，前端显示不失真

    raw_aspect = str(p.get("aspect") or "1:1").strip()
    if raw_aspect in ASPECTS or raw_aspect in ("orig", "custom") or ":" in raw_aspect:
        aspect = raw_aspect
    else:
        aspect = "1:1"
    try:
        mp = float(p.get("megapixels") or 1.0)
    except (TypeError, ValueError):
        mp = 1.0
    mp = max(0.25, min(4.0, mp))               # 模型原生上限 2K = 4MP
    # 网页现在直接给具体宽高（按比例列出的档位）；没给或不合法就退回按比例+像素量算
    try:
        w_req, h_req = int(p.get("width")), int(p.get("height"))
    except (TypeError, ValueError):
        w_req = h_req = 0
    if 256 <= w_req <= 4096 and 256 <= h_req <= 4096:
        width, height = w_req // 32 * 32, h_req // 32 * 32
        if width * height > MAX_PIXELS:
            raise ValueError(f"尺寸 {width}×{height} 太大（超过 {MAX_PIXELS // 1_000_000} MP），24G 显存吃不下")
        mp = round(width * height / (1024 * 1024), 3)
    else:
        width, height = size_for(aspect if aspect in ASPECTS else "1:1", mp)

    try:
        resolution = int(p.get("resolution") if p.get("resolution") is not None else 1024)
    except (TypeError, ValueError):
        resolution = 1024
    resolution = max(0, min(4096, resolution // 32 * 32))

    def _clamp(key, lo, hi, default, cast=int):
        try:
            v = cast(p.get(key))
        except (TypeError, ValueError):
            v = default
        return max(lo, min(hi, v))

    sampler = str(p.get("sampler") or "euler")
    scheduler = str(p.get("scheduler") or "simple")
    return {
        "mode": mode,
        "prompt": str(p.get("prompt") or "").strip(),
        "negative": str(p.get("negative") or "").strip(),
        "refs": refs,
        "aspect": aspect,
        "megapixels": mp,
        "width": width,
        "height": height,
        "custom_size": bool(p["custom_size"]) if "custom_size" in p else True,
        "resolution": resolution,
        "steps": _clamp("steps", 1, 100, 25),
        "cfg": _clamp("cfg", 1.0, 20.0, 1.0, float),
        "seed": seed,
        "sampler": sampler if sampler in SAMPLERS else "euler",
        "scheduler": scheduler if scheduler in SCHEDULERS else "simple",
        "cache_device": str(p.get("cache_device") or "auto"),
        "cache_dtype": str(p.get("cache_dtype") or "default"),
        "format": "png",                       # 只出 PNG：抠图/透明底要 alpha 通道
        "filename_prefix": str(p.get("filename_prefix") or "QwenImage2.1/qiw"),
    }


def build(params: dict, models: dict) -> dict:
    """params 须是 normalize() 之后的；models = {"unet":..., "clip":..., "vae":...}。"""
    p = params
    g: dict[str, dict] = {
        N_UNET: {"class_type": "UNETLoader",
                 "inputs": {"unet_name": models["unet"], "weight_dtype": "default"}},
        N_CLIP: {"class_type": "CLIPLoader",
                 "inputs": {"clip_name": models["clip"], "type": "qwen_image", "device": "default"}},
        N_VAE: {"class_type": "VAELoader", "inputs": {"vae_name": models["vae"]}},
    }

    enc_inputs: dict = {
        "clip": [N_CLIP, 0],
        "prompt": p["prompt"],
        "negative_prompt": p["negative"],
        "resolution": p["resolution"],
    }
    model_src = [N_UNET, 0]

    if p["mode"] == "edit":
        for i, name in enumerate(p["refs"], start=1):
            nid = f"img{i}"
            g[nid] = {"class_type": "LoadImage", "inputs": {"image": name}}
            enc_inputs[f"images.image_{i}"] = [nid, 0]
        enc_inputs["vae"] = [N_VAE, 0]
        # 参考图的前缀 KV 缓存：每步不用重算参考图那段序列，官方编辑模板就这么接
        g[N_CACHE] = {"class_type": "QwenImage21Cache",
                      "inputs": {"model": [N_UNET, 0],
                                 "device": p["cache_device"], "dtype": p["cache_dtype"]}}
        model_src = [N_CACHE, 0]

    g[N_ENC] = {"class_type": "TextEncodeQwenImage21", "inputs": enc_inputs}

    if p["mode"] == "t2i" or p["custom_size"]:
        g[N_EMPTY] = {"class_type": "EmptyLatentImage",
                      "inputs": {"width": p["width"], "height": p["height"], "batch_size": 1}}
        latent = [N_EMPTY, 0]
    else:
        latent = [N_ENC, 2]          # 编码节点顺手给的空 latent，尺寸跟 image_1 一致

    g[N_KS] = {"class_type": "KSampler", "inputs": {
        "model": model_src,
        "positive": [N_ENC, 0],
        "negative": [N_ENC, 1],
        "latent_image": latent,
        "seed": p["seed"],
        "steps": p["steps"],
        "cfg": p["cfg"],
        "sampler_name": p["sampler"],
        "scheduler": p["scheduler"],
        "denoise": 1.0,
    }}
    g[N_DEC] = {"class_type": "VAEDecode", "inputs": {"samples": [N_KS, 0], "vae": [N_VAE, 0]}}
    g[N_SAVE] = {"class_type": "SaveImageAdvanced", "inputs": {
        "images": [N_DEC, 0],
        "filename_prefix": p["filename_prefix"],
        "format": "png",
        "format.bit_depth": "8-bit",
        "format.input_color_space": "sRGB",
    }}
    return g


STAGE_NAMES = {
    N_UNET: "加载主模型", N_CLIP: "加载文本编码器", N_VAE: "加载 VAE",
    N_ENC: "编码提示词与参考图", N_CACHE: "准备参考图缓存", N_EMPTY: "准备画布",
    N_KS: "采样中", N_DEC: "解码画面", N_SAVE: "写出图片",
}


def stage_of(node_id: str) -> str:
    nid = str(node_id)
    if nid.startswith("img"):
        return "读取参考图"
    return STAGE_NAMES.get(nid, f"执行节点 {nid}")
