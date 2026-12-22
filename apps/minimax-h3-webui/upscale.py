"""SeedVR2 视频超分：工作流构造与档位表。

用的是 **ComfyUI 核心自带**的 SeedVR2 节点（comfy_extras/nodes_seedvr.py），
不需要装任何第三方插件——只要 ComfyUI 够新，再把模型放进 models/ 即可。

模型必须用 Comfy-Org/seedvr2 仓库那份。网上另有一套第三方 CLI 用的权重
（numz / AInVFX 打包，文件名带 ema_ / mixed_block35），ComfyUI 的 UNETLoader
认不出来，会报 "Could not detect model type"。
"""
from __future__ import annotations

# ---------- 档位 ----------

# 短边目标。SeedVR2 是「按目标分辨率重建」，不是按整数倍放大，
# 所以这里给的是最终短边像素数。
RESOLUTIONS = [
    {"key": "1440", "short": 1440, "stretch": 0,
     "label": "2K（推荐）", "hint": "画质最好的一档"},
    {"key": "1440+2160", "short": 1440, "stretch": 2160,
     "label": "4K（先 2K 超分再拉伸 · 推荐）",
     "hint": "比直接超到 4K 更清晰，也快得多"},
    {"key": "1080", "short": 1080, "stretch": 0,
     "label": "1080p", "hint": "最快，画质略降"},
    {"key": "2160", "short": 2160, "stretch": 0,
     "label": "4K 原生超分（不推荐）",
     "hint": "慢一倍多，且放大倍率太高时模型趋于平滑，细节反而比 2K 少"},
]
DEFAULT_RESOLUTION = "1440"
RES_BY_KEY = {r["key"]: r for r in RESOLUTIONS}

COLOR_METHODS = ["lab", "wavelet", "adain", "none"]
DEFAULT_COLOR = "lab"

# 分块：SeedVR2 靠块内的跨帧注意力保持时序稳定，**块与块的接缝处会有跳变**。
# 4090 上量过：块大小 5 帧时，接缝那一帧的帧间差分比块内高 51%（尖峰精确落在
# 5 的倍数上），而块内部的差分几乎等于源片——也就是说退化全集中在接缝。
# 所以显存允许时块开大些更稳。auto 让 ComfyUI 按可用显存自己挑，最省心；
# 想手动控制就把 chunking_mode 改 "manual" 再调 frames_per_chunk。
#
# 注意「块越大越好」有个限度：块从 5 加到 9 时接缝数量减半，但每道接缝的
# 跳变反而更明显（边界差分 1.644 vs 1.552），加权下来只好 2%，却要多吃一倍显存。
# ⚠️ auto 会挑过大的块，7B ＋ 294 帧实测直接把 24GB 卡撑爆：nvidia-smi 显存
# 24081/24564 MiB 吃满、torch 自报已分配 29.1GB（超出物理显存＝在反复往内存搬
# 权重），跑了 72 分钟还没完，而同一条片子 CLI 版 14.5 分钟就出。auto 的说明是
# "predict the largest chunk that fits free VRAM"，但它只看当下空闲显存，
# 没算上模型自身随后要占的那 7.7GB。
# 所以 7B 一律走 manual＋17（对齐同源项目在 4090 上标定过的 batch 17）。
DEFAULT_CHUNKING = "manual"
DEFAULT_FRAMES_PER_CHUNK = 17      # 必须 4n+1
DEFAULT_OVERLAP = 0

# VAE 平铺尺寸。**用 ComfyUI 节点自己的默认值 512/64，别照抄 SeedVR2 CLI 的 1024/128。**
#
# 这两条路的 VAE 实现不是一回事：CLI 用 1024 跑得飞快，ComfyUI 节点用 1024 会
# 慢四倍还 offload。原因是节点里的 attention 是 O(像素²)——单块面积翻倍，
# 该块耗时翻四倍，块数只减少一半，净亏一倍。2K 输出 2520×1440 实测账：
#
#   tile/overlap    块数     attention 相对成本    124 帧实测
#   1024/128        3×2 = 6        1.00×          >70 分钟还没跑完，且 offload
#    768/64         4×2 = 8        0.42×          （未测）
#    512/64         6×4 = 24       0.25×          **6.0 分钟** ← 节点默认，采用
#    384/64         8×5 = 40       0.13×          （未测，可再往下试）
#
# 6.0 分钟这个数比 SeedVR2 官方 CLI 跑同一条片子（6.6 分钟）还快 9%——所以
# ComfyUI 这条路本身没问题，之前慢十几倍纯粹是参数抄错了对象。
#
# 直觉会说"块少＝快"，实测正相反：小块虽然块数多、重叠冗余也多，总成本反而低。
# 显存同理——单块小，峰值就低，不会像 1024 那样把 24GB 卡逼到 offload。
DEFAULT_TILE = 512
DEFAULT_TILE_OVERLAP = 64


def resolve_size(src_w: int, src_h: int, short_edge: int) -> tuple[int, int]:
    """按短边等比缩放，宽高都取偶数。"""
    if not src_w or not src_h:
        raise ValueError("拿不到源视频分辨率")
    scale = short_edge / min(src_w, src_h)
    return (max(2, round(src_w * scale / 2) * 2),
            max(2, round(src_h * scale / 2) * 2))


def build(video_name: str, short_edge: int, *,
          dit_model: str, vae_model: str, seed: int = 42,
          stretch_to: int = 0,
          color_correction: str = DEFAULT_COLOR,
          chunking_mode: str = DEFAULT_CHUNKING,
          frames_per_chunk: int = DEFAULT_FRAMES_PER_CHUNK,
          temporal_overlap: int = DEFAULT_OVERLAP,
          tile_size: int = DEFAULT_TILE, tile_overlap: int = DEFAULT_TILE_OVERLAP,
          filename_prefix: str = "upscale/seedvr2") -> dict:
    """拼一份 API 格式的超分工作流。

    链路：载入视频 → 拆成帧+音轨 → 按短边缩放 → 补边 → VAE 编码
    → 按时间分块 → 构造条件 → 单步采样 → 合并 → VAE 解码 → 颜色校正对齐
    → 装回音轨 → 保存。

    缩放交给 ComfyUI 的 ResizeImagesByShorterEdge 按短边做，所以本地既不用
    装 ffmpeg、也不用先探测源视频分辨率——传什么尺寸的片子都能超。
    """
    chunk_inputs = {
        "latent": ["6", 0],
        "temporal_overlap": int(temporal_overlap),
        "chunking_mode": chunking_mode,
    }
    if chunking_mode == "manual":
        # chunking_mode 是 COMFY_DYNAMICCOMBO_V3：选 manual 之后它的子输入在 API
        # 格式里是**点号平铺**的 chunking_mode.frames_per_chunk，和 autogrow 的
        # ref_images.ref_image_0 一个套路。写成裸键名 ComfyUI 会报
        # required_input_missing（实测踩过，manual 这条路径以前没人走过）。
        # 值必须是 4n+1（节点 tooltip：1, 5, 9, 13, …）。
        chunk_inputs["chunking_mode.frames_per_chunk"] = int(frames_per_chunk)

    # 4K 走「先超分到 2K 再拉伸」这条路时，拉伸也在 ComfyUI 里做，
    # 免得本地非得装 ffmpeg。直接超到 4K 反而更慢、细节更少，见 RESOLUTIONS 注释。
    if stretch_to:
        stretch_node = {"16": {"class_type": "ResizeImagesByShorterEdge", "inputs": {
            "images": ["13", 0], "shorter_edge": int(stretch_to)}}}
        stretch_src = "16"
    else:
        stretch_node, stretch_src = {}, "13"

    return {
        "1": {"class_type": "LoadVideo", "inputs": {"file": video_name}},
        "2": {"class_type": "GetVideoComponents", "inputs": {"video": ["1", 0]}},
        "3": {"class_type": "ResizeImagesByShorterEdge", "inputs": {
            "images": ["2", 0], "shorter_edge": int(short_edge)}},
        "4": {"class_type": "SeedVR2Preprocess", "inputs": {"resized_images": ["3", 0]}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": vae_model}},
        # VAE 必须走平铺：超分后的帧很大（2K 一帧就 2520×1440），整帧一次性
        # 编解码会把显存吃穿，而且卡在一个不可中断的循环里——24GB 卡实测会
        # 长时间无响应，连 ComfyUI 的中断都打不断。
        "6": {"class_type": "VAEEncodeTiled", "inputs": {
            "pixels": ["4", 0], "vae": ["5", 0],
            "tile_size": tile_size, "overlap": tile_overlap,
            "temporal_size": 32, "temporal_overlap": 8}},
        "7": {"class_type": "UNETLoader", "inputs": {
            "unet_name": dit_model, "weight_dtype": "default"}},
        "8": {"class_type": "SeedVR2TemporalChunk", "inputs": chunk_inputs},
        "9": {"class_type": "SeedVR2Conditioning", "inputs": {
            "model": ["7", 0], "vae_conditioning": ["8", 0]}},
        # SeedVR2 是单步扩散模型：steps=1、cfg=1，不需要多步采样
        "10": {"class_type": "KSampler", "inputs": {
            "model": ["7", 0], "seed": int(seed), "steps": 1, "cfg": 1.0,
            "sampler_name": "euler", "scheduler": "simple",
            "positive": ["9", 0], "negative": ["9", 1],
            "latent_image": ["8", 0], "denoise": 1.0}},
        "11": {"class_type": "SeedVR2TemporalMerge", "inputs": {
            "latents": ["10", 0], "temporal_overlap": ["8", 1]}},
        "12": {"class_type": "VAEDecodeTiled", "inputs": {
            "samples": ["11", 0], "vae": ["5", 0],
            "tile_size": tile_size, "overlap": tile_overlap,
            "temporal_size": 32, "temporal_overlap": 8}},
        # 拿缩放后、补边前的帧做参考，把颜色和几何对回去
        "13": {"class_type": "SeedVR2PostProcessing", "inputs": {
            "images": ["12", 0], "original_resized_images": ["3", 0],
            "color_correction_method": color_correction}},
        "14": {"class_type": "CreateVideo", "inputs": {
            "images": [stretch_src, 0], "fps": ["2", 2], "audio": ["2", 1]}},
        "15": {"class_type": "SaveVideo", "inputs": {
            "video": ["14", 0], "filename_prefix": filename_prefix,
            "format": "auto", "codec": "auto"}},
        **stretch_node,
    }


# ---------- 耗时估算（RTX 4090 实测标定） ----------

# 帧/秒。7B 只比 3B 慢约 15%，因为瓶颈在 VAE 平铺编解码这个固定开销上。
_RATES = {(1080, "3b"): 0.62, (1440, "3b"): 0.38, (2160, "3b"): 0.168,
          (1080, "7b"): 0.55, (1440, "7b"): 0.34, (2160, "7b"): 0.150}


def estimate_minutes(frames: int, short_edge: int, dit_model: str) -> float:
    """粗估耗时（分钟）。基准是 4090，其他卡按算力线性缩放着看。"""
    size = "7b" if "7b" in (dit_model or "").lower() else "3b"
    rate = _RATES.get((int(short_edge), size), 0.15)
    return frames / rate / 60
