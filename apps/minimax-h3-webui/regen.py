"""H3 重绘超分（实验）：Open-H3-Regenerate-2K 的 LoRA 转换、档位表与工作流构造。

上游：NVIDIA Sana 团队的 Efficient-Large-Model/Open-H3-Regenerate-2K（MiniMax 闭源
H3-Regenerate-2K 接口的开源替代）。做法：
  草稿 latent → 潜空间放大器（LBH-123-AI 的 3D 卷积放大器）→ 重新加噪到 σ₀
  → 挂「精修 + LightX2V Turbo 4 步 v1.2 + LMS Sharp」三合一 LoRA 的 H3 去噪 2–3 步
  → 解码。音频流是干净的编码静音（只当条件、不去噪），出片后铺回原片音轨。
官方跑法要 B200 级 150 GB 显存；这里把同一套权重搭成 ComfyUI 工作流，4090 就能跑。

和 SeedVR2 的取舍（2026-10-29 4090 实测，r2v 正片段、皇帝近景）：
  - 官方起点 σ0.909：构图 / 站位 / 运动保留，但**中尺度内容被重写**——人物换脸、人群
    变士兵、城墙变楼阁、冒出带字匾额。改提示词、换静音都压不住，是方法本身（放大器只
    搬布局、颜色、运动，细节交给扩散重画）。锁人物的片子别用。
  - σ0.7（官方的 2 步档）：同一张脸、同一个场景，但和 SeedVR2 2K 1:1 比，脸没有
    SeedVR2 锐利忠实，浅色皮肤偶尔偏白；只在布料 / 铠甲 / 墙面纹理上多一点细节。
  所以 SeedVR2 仍是默认；这个引擎留给「不锁人」的空镜 / 远景 / 物件，或想要纹理的场合。

**本文件只用标准库，且顶层不 import 本项目的其他模块**：ComfyUI 和工作台不在同一台
机器时，把这一个文件拷到 ComfyUI 那台机器上就能手动转换：
    python3 regen.py convert-lora  open_h3_regenerate_2k_lora.safetensors  <ComfyUI>/models/loras/open_h3_regenerate_2k_comfy_bf16.safetensors
    python3 regen.py convert-sharp sharp_curve_branches.safetensors        <ComfyUI>/models/loras/open_h3_regen_sharp_curve_comfy.safetensors
"""
from __future__ import annotations

import io
import json
import os
import re
import struct
import sys
import wave

REPO = "Efficient-Large-Model/Open-H3-Regenerate-2K"
LORA_SRC = "lora/open_h3_regenerate_2k_lora.safetensors"            # Diffusers 命名，FP32，12.45 GB
LORA_OUT = "open_h3_regenerate_2k_comfy_bf16.safetensors"           # 转换后，约 8.4 GB
SHARP_SRC = "lora/sharp_curve_branches.safetensors"                 # 曲线形式 adaln 的 Sharp 分支，1.24 GB
SHARP_OUT = "open_h3_regen_sharp_curve_comfy.safetensors"
UPSCALER_SRC = "latent_upsampler/minimax_h3_latent_upscaler_3d_conv_v1_bf16.safetensors"
UPSCALER_NODE_REPO = "https://github.com/LBH-123-AI/Comfyui_Minimax_h3_latent_Upscaler"
UPSCALER_NODE = "MinimaxH3LatentUpscaler3D"

# ---------- 档位 ----------

# σ 序列照抄官方 open_h3/sigmas.py：3 步是发布默认；2 步按同一条 shift-6 规则从 0.7 起。
TIERS = [
    {"key": "faithful", "label": "忠实 · 起点 0.7 两步（推荐）", "steps": 2,
     "sigmas": "0.7, 0.494118, 0",
     "hint": "人物和场景基本不变，补一些布料 / 墙面纹理。锐度和 SeedVR2 相当或略软。"},
    {"key": "redraw", "label": "重画 · 起点 0.909 三步（官方默认）", "steps": 3,
     "sigmas": "0.909375, 0.857143, 0.666667, 0",
     "hint": "纹理最丰富，但会重画中尺度内容：人物会换脸、背景元素会变。只用于不锁人的空镜 / 远景。"},
]
DEFAULT_TIER = "faithful"
TIER_BY_KEY = {t["key"]: t for t in TIERS}

# 放大器用「百万像素」模式按源片比例算目标尺寸（对齐 32），横竖版都不用特判。
# 1344×768 源片 → 2K 档出 2528×1440、1080p 档出 1920×1088。
RESOLUTIONS = [
    {"key": "1440", "short": 1440, "mp": round(2560 * 1440 / 2 ** 20, 4),
     "label": "2K（推荐）", "eta": "4090 约 4 分钟（含载入模型）"},
    {"key": "1080", "short": 1088, "mp": round(1920 * 1088 / 2 ** 20, 4),
     "label": "1080p", "eta": "4090 约 3 分钟（含载入模型）"},
]
DEFAULT_RESOLUTION = "1440"
RES_BY_KEY = {r["key"]: r for r in RESOLUTIONS}

DEFAULT_PROMPT = "Photorealistic cinematic film, natural lighting, fine detailed textures, sharp focus."
SILENCE_FILE = "h3regen_silence_16s.wav"    # 上传到 ComfyUI input/ 的静音（够 15 秒片用，节点会按片长裁）


def is_curve_form(unet_name: str) -> bool:
    """剪枝档（*_pruned_*）是曲线形式 adaln（blocks.N.adaln_proj.linear 输入 8 维），Sharp 分支只能挂它。"""
    return "pruned" in (unet_name or "").lower()


def silence_wav(seconds: float = 16.0, rate: int = 48000) -> bytes:
    """一段立体声 16-bit 静音 wav。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00\x00\x00" * int(seconds * rate))
    return buf.getvalue()


# ---------- 工作流 ----------

def build(video_name: str, *, unet: str, clip: str, vae_video: str, vae_audio: str,
          lora: str, upscaler: str, silence_name: str, prompt: str = "",
          tier: str = DEFAULT_TIER, resolution: str = DEFAULT_RESOLUTION,
          sharp: str = "", sparse: bool = False, seed: int = 42,
          filename_prefix: str = "upscale/h3regen") -> dict:
    """拼一份 API 格式的重绘超分工作流。

    帧数不用工作台探测，全在 ComfyUI 里算：H3 的 VAE 只认 17k+5 帧（73、107、124…），
    直接编码 119 帧会被截到 107、丢掉片尾半秒，所以先用最后一帧补齐，解码后再裁回原帧数。
    补的帧数取 (4 - n % 17) % 17 + 1（1–17 帧，RepeatImageBatch 不收 0）。
    """
    from workflow import SPARSE_START, SPARSE_TAU     # 懒导入：转换 CLI 单独拷走时用不到

    t = TIER_BY_KEY.get(tier) or TIER_BY_KEY[DEFAULT_TIER]
    r = RES_BY_KEY.get(str(resolution)) or RES_BY_KEY[DEFAULT_RESOLUTION]

    def math(expr: str, src: list) -> dict:
        # values 是 Autogrow 输入，API 格式里平铺成 values.a
        return {"class_type": "ComfyMathExpression", "inputs": {"expression": expr, "values.a": src}}

    wf = {
        "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet, "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip, "type": "minimax", "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": vae_video}},
        "4": {"class_type": "VAELoader", "inputs": {"vae_name": vae_audio}},
        # 源片：帧 / 音轨 / 帧率
        "40": {"class_type": "LoadVideo", "inputs": {"file": video_name}},
        "41": {"class_type": "GetVideoComponents", "inputs": {"video": ["40", 0]}},
        "42": {"class_type": "GetImageSize", "inputs": {"image": ["41", 0]}},
        "43": math("(4 - a % 17) % 17 + 1", ["42", 2]),            # 要补几帧
        "44": math("a - 1", ["42", 2]),                             # 最后一帧下标
        "45": math("a + (4 - a % 17) % 17 + 1", ["42", 2]),         # 补齐后的帧数
        "46": {"class_type": "ImageFromBatch", "inputs": {"image": ["41", 0], "batch_index": ["44", 1], "length": 1}},
        "47": {"class_type": "RepeatImageBatch", "inputs": {"image": ["46", 0], "amount": ["43", 1]}},
        "48": {"class_type": "ImageBatch", "inputs": {"image1": ["41", 0], "image2": ["47", 0]}},
        "49": {"class_type": "VAEEncode", "inputs": {"pixels": ["48", 0], "vae": ["3", 0]}},
        "50": {"class_type": UPSCALER_NODE,
               "inputs": {"latent": ["49", 0], "model_name": upscaler,
                          "mode": "megapixels", "mode.megapixels": r["mp"],
                          "align": 32, "enable_temporal_chunking": True, "force_unload": True,
                          "device": "cuda", "precision": "bf16"}},
        # 文本条件：不给首尾帧就只有文本。它的 latent 只借来定音频长度，画面那路不用（尺寸随便给个小的）
        "10": {"class_type": "MiniMaxH3ImageToVideo",
               "inputs": {"clip": ["2", 0], "vae": ["3", 0], "prompt": prompt or DEFAULT_PROMPT,
                          "width": 512, "height": 288, "length": ["45", 1]}},
        # 音频流：干净的编码静音（官方做法）。先拼进空 AV latent 让节点按片长裁齐，
        # 再拆出来打 noise_mask=0 —— 采样时按 token 标成已知条件，不加噪、不去噪
        "60": {"class_type": "LoadAudio", "inputs": {"audio": silence_name}},
        "61": {"class_type": "VAEEncodeAudio", "inputs": {"audio": ["60", 0], "vae": ["4", 0]}},
        "62": {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": ["10", 1], "audio_latent": ["61", 0]}},
        "63": {"class_type": "LTXVSeparateAVLatent", "inputs": {"av_latent": ["62", 0]}},
        "64": {"class_type": "SolidMask", "inputs": {"value": 0.0, "width": 1, "height": 1}},
        "65": {"class_type": "SetLatentNoiseMask", "inputs": {"samples": ["63", 1], "mask": ["64", 0]}},
        "66": {"class_type": "LTXVConcatAVLatent", "inputs": {"video_latent": ["50", 0], "audio_latent": ["65", 0]}},
        # 采样：Euler、CFG 1、手写 σ 序列（初始状态 = (1-σ₀)·放大 latent + σ₀·噪声）
        "20": {"class_type": "RandomNoise", "inputs": {"noise_seed": int(seed)}},
        "21": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
        "22": {"class_type": "ManualSigmas", "inputs": {"sigmas": t["sigmas"]}},
        "24": {"class_type": "SamplerCustomAdvanced",
               "inputs": {"noise": ["20", 0], "guider": ["23", 0], "sampler": ["21", 0],
                          "sigmas": ["22", 0], "latent_image": ["66", 0]}},
        "25": {"class_type": "VAEDecode", "inputs": {"samples": ["24", 0], "vae": ["3", 0]}},
        "26": {"class_type": "ImageFromBatch", "inputs": {"image": ["25", 0], "batch_index": 0, "length": ["42", 2]}},
        # 音轨用源片原声：重绘出来的音频流是静音条件，没有意义
        "27": {"class_type": "CreateVideo", "inputs": {"images": ["26", 0], "fps": ["41", 2], "audio": ["41", 1]}},
        "28": {"class_type": "SaveVideo", "inputs": {"video": ["27", 0], "filename_prefix": filename_prefix,
                                                     "format": "auto", "codec": "auto"}},
    }
    src = ["1", 0]
    wf["7"] = {"class_type": "LoraLoaderModelOnly",
               "inputs": {"model": src, "lora_name": lora, "strength_model": 1.0}}
    src = ["7", 0]
    if sharp and is_curve_form(unet):
        wf["9"] = {"class_type": "LoraLoaderModelOnly",
                   "inputs": {"model": src, "lora_name": sharp, "strength_model": 1.0}}
        src = ["9", 0]
    if sparse:
        # 和出片同一套参数（workflow._model_src）。2K 序列远超 min_tokens，稀疏阶段收益最大
        wf["8"] = {"class_type": "BlockSparseAttention",
                   "inputs": {"model": src, "selection": "sol-attn", "selection.tau": SPARSE_TAU,
                              "start_percent": SPARSE_START, "end_percent": 1.0,
                              "dense_blocks": "", "min_tokens": 12288, "extra_tokens": 256,
                              "sink_conditioning": "exact_kv_and_rows", "verbose": False}}
        src = ["8", 0]
    wf["23"] = {"class_type": "BasicGuider", "inputs": {"model": src, "conditioning": ["10", 0]}}
    return wf


# ---------- LoRA 转换（纯标准库） ----------
#
# 上游 LoRA 是 Diffusers 命名，ComfyUI 的 H3 只认原生名（comfy/lora.py 里 H3 的键映射把
# diffusion_model. 前缀剥掉就完事），直接挂会静默不生效。映射是 diffusers 0.40
# `_convert_non_diffusers_minimax_h3_lora_to_diffusers` 的逆：
#   transformer_blocks.N.attn.to_q/k/v → blocks.N.attn.qkv_proj（三份拼成一份，见下）
#   transformer_blocks.N.attn.to_out.0 → blocks.N.attn.out_proj
#   transformer_blocks.N.ff.net.0.proj → blocks.N.mlp.fc1（B 的两半对调：Diffusers [value; gate] → 原生 [gate; value]）
#   transformer_blocks.N.ff.net.2      → blocks.N.mlp.fc2
#   token_refiner.refiner_blocks.N.*   → token_refiner.blocks.N.*
# q/k/v 合并：A 逐行比较，三份相同的行（合并前来自同一个 Comfy 原生 LoRA 的部分，如 Sharp）
# 共享一行、B 竖拼；不同的行（精修、Turbo）三份各占一行、B 块对角。上游这份合并后 rank 1600。
# 只做字节重排，不做矩阵乘法，所以不需要 torch；FP32 → BF16 四舍五入也是整段大整数加法。
# 实测（WSL）：12.45 GB 转完不到一分钟、内存峰值约 2 GB，和 torch 版逐模块增量一致到 bf16 舍入级。

_DT_SIZE = {"F32": 4, "BF16": 2, "F16": 2}


class _Reader:
    def __init__(self, path: str):
        self.f = open(path, "rb")
        n = struct.unpack("<Q", self.f.read(8))[0]
        hdr = json.loads(self.f.read(n))
        self.meta = hdr.pop("__metadata__", None) or {}
        self.hdr = hdr
        self.base = 8 + n

    def close(self):
        self.f.close()

    def raw(self, key: str) -> bytes:
        a, b = self.hdr[key]["data_offsets"]
        self.f.seek(self.base + a)
        return self.f.read(b - a)

    def shape(self, key: str) -> list[int]:
        return list(self.hdr[key]["shape"])

    def dtype(self, key: str) -> str:
        return self.hdr[key]["dtype"]


def _bf16(buf: bytes, dtype: str) -> bytes:
    if dtype == "BF16":
        return buf
    if dtype == "F32":
        if sys.byteorder != "little":
            raise RuntimeError("只支持小端机器（x86 / ARM 都是）")
        # 四舍五入：整段当一个大整数，每个 32 位加 0x8000 再取高 16 位。低半进位只会进到
        # 同一个数的高半；高半本身溢出要求它是 0xFFFF（NaN），权重里没有
        n = len(buf)
        v = int.from_bytes(buf, "little") + int.from_bytes(b"\x00\x80\x00\x00" * (n // 4), "little")
        return memoryview(v.to_bytes(n + 1, "little")[:n]).cast("H")[1::2].tobytes()
    raise ValueError(f"不支持的权重精度 {dtype}（只认 F32 / BF16）")


def _write(path: str, tensors: list[tuple[str, str, list[int], object]], metadata: dict) -> None:
    """按顺序写 safetensors。tensors: (键, dtype, shape, 字节或返回字节的函数)，惰性生成省内存。"""
    hdr, off = {}, 0
    for key, dt, shape, _ in tensors:
        size = _DT_SIZE[dt]
        for d in shape:
            size *= d
        hdr[key] = {"dtype": dt, "shape": shape, "data_offsets": [off, off + size]}
        off += size
    hdr["__metadata__"] = {k: str(v) for k, v in metadata.items()}
    blob = json.dumps(hdr, separators=(",", ":")).encode()
    blob += b" " * (-len(blob) % 8)
    tmp = path + ".converting"
    with open(tmp, "wb") as f:
        f.write(struct.pack("<Q", len(blob)))
        f.write(blob)
        for key, _, _, data in tensors:
            buf = data() if callable(data) else data
            if len(buf) != hdr[key]["data_offsets"][1] - hdr[key]["data_offsets"][0]:
                raise RuntimeError(f"{key} 长度不对：{len(buf)}")
            f.write(buf)
    os.replace(tmp, path)


def _runs(idx: list[int]) -> list[tuple[int, int]]:
    """把有序下标压成连续区间 [(起, 止)]，按区间切片比逐元素快几个数量级。"""
    out: list[tuple[int, int]] = []
    for i in idx:
        if out and out[-1][1] == i:
            out[-1] = (out[-1][0], i + 1)
        else:
            out.append((i, i + 1))
    return out


def _pick_cols(row: bytes, runs: list[tuple[int, int]], el: int) -> bytes:
    return b"".join(row[a * el:b * el] for a, b in runs)


def convert_lora(src: str, dst: str, log=print) -> dict:
    """上游合并 LoRA（Diffusers 命名）→ ComfyUI 原生命名的 BF16 LoRA。返回统计。"""
    rd = _Reader(src)
    keys = set(rd.hdr)
    if any(k.endswith(".alpha") for k in keys):
        raise RuntimeError("这份 LoRA 带 alpha，转换器没处理这种情况（上游当前版本不带）")

    def find(mod: str) -> tuple[str, str]:
        for pre in ("transformer.", "", "diffusion_model."):
            if f"{pre}{mod}.lora_A.weight" in keys:
                return f"{pre}{mod}.lora_A.weight", f"{pre}{mod}.lora_B.weight"
        raise KeyError(f"LoRA 里找不到 {mod}，不是 Open-H3-Regenerate 的那份文件？")

    blocks = sorted({m.group(1) for k in keys
                     if (m := re.match(r"(?:transformer\.)?((?:token_refiner\.refiner_blocks|transformer_blocks)\.\d+)\.", k))},
                    key=lambda s: (s.startswith("transformer_blocks"), int(s.rsplit(".", 1)[1])))
    if not blocks:
        raise RuntimeError("没认出任何 H3 block，文件不对")

    def target(blk: str) -> str:
        kind, n = blk.rsplit(".", 1)
        return f"diffusion_model.{'blocks' if kind == 'transformer_blocks' else 'token_refiner.blocks'}.{n}"

    plan: list[tuple[str, str, list[int], object]] = []
    shared_rows = split_rows = 0
    for blk in blocks:
        tgt = target(blk)
        qkv = [find(f"{blk}.attn.to_{c}") for c in "qkv"]
        a_raw = [rd.raw(a) for a, _ in qkv]
        rank, cols = rd.shape(qkv[0][0])
        inner = rd.shape(qkv[0][1])[0]
        el = _DT_SIZE[rd.dtype(qkv[0][0])]
        stride = cols * el
        rows = [[ar[i * stride:(i + 1) * stride] for i in range(rank)] for ar in a_raw]
        shared = [i for i in range(rank) if rows[0][i] == rows[1][i] == rows[2][i]]
        split = [i for i in range(rank) if not (rows[0][i] == rows[1][i] == rows[2][i])]
        shared_rows += len(shared)
        split_rows += len(split)
        r_out = qkv_rank = len(shared) + 3 * len(split)
        a_dt = rd.dtype(qkv[0][0])

        def qkv_a(rows=rows, shared=shared, split=split, a_dt=a_dt):
            parts = [rows[0][i] for i in shared]
            for c in range(3):
                parts += [rows[c][i] for i in split]
            return _bf16(b"".join(parts), a_dt)

        def qkv_b(qkv=qkv, shared=shared, split=split, inner=inner, rank=rank):
            s_runs, p_runs = _runs(shared), _runs(split)
            zeros = b"\x00\x00" * len(split)
            out = bytearray()
            for c, (_, bk) in enumerate(qkv):
                b16 = _bf16(rd.raw(bk), rd.dtype(bk))
                rs = rank * 2
                for o in range(inner):
                    row = b16[o * rs:(o + 1) * rs]
                    out += _pick_cols(row, s_runs, 2)
                    for cc in range(3):
                        out += _pick_cols(row, p_runs, 2) if cc == c else zeros
            return bytes(out)

        plan.append((f"{tgt}.attn.qkv_proj.lora_A.weight", "BF16", [r_out, cols], qkv_a))
        plan.append((f"{tgt}.attn.qkv_proj.lora_B.weight", "BF16", [3 * inner, r_out], qkv_b))

        for src_mod, dst_mod, swap in ((f"{blk}.attn.to_out.0", "attn.out_proj", False),
                                       (f"{blk}.ff.net.0.proj", "mlp.fc1", True),
                                       (f"{blk}.ff.net.2", "mlp.fc2", False)):
            ka, kb = find(src_mod)
            plan.append((f"{tgt}.{dst_mod}.lora_A.weight", "BF16", rd.shape(ka),
                         lambda ka=ka: _bf16(rd.raw(ka), rd.dtype(ka))))

            def b_data(kb=kb, swap=swap):
                b16 = _bf16(rd.raw(kb), rd.dtype(kb))
                if swap:   # [value; gate] → [gate; value]
                    half = len(b16) // 2
                    b16 = b16[half:] + b16[:half]
                return b16
            plan.append((f"{tgt}.{dst_mod}.lora_B.weight", "BF16", rd.shape(kb), b_data))

    log(f"转换 {len(blocks)} 个 block → {len(plan)} 个张量（q/k/v 共享 {shared_rows} 行、分开 {split_rows} 行）")
    try:
        _write(dst, plan, {"source": f"{REPO}/{LORA_SRC}", "converted_by": "MiniMaxH3-WebUI regen.py"})
    finally:
        rd.close()
    return {"blocks": len(blocks), "tensors": len(plan),
            "qkv_rank": qkv_rank, "bytes": os.path.getsize(dst)}


def convert_sharp(src: str, dst: str, log=print) -> dict:
    """sharp_curve_branches → ComfyUI LoRA 键名（blocks.N.adaln_proj.linear）。精度原样保留。

    只对曲线形式的主模型（剪枝档）有效：它们的 adaln_proj.linear 输入是 8 维曲线坐标，
    和分支的 curve_A [64, 8] 对得上；全参数档的输入是 2688 维，挂上去会形状不符。
    """
    rd = _Reader(src)
    plan = []
    try:
        for k in sorted(rd.hdr):
            m = re.fullmatch(r"(?:transformer\.)?transformer_blocks\.(\d+)\.adaln_proj\.linear\.curve_([AB])\.weight", k)
            if not m:
                raise RuntimeError(f"认不出的键 {k}，不是 sharp_curve_branches？")
            plan.append((f"diffusion_model.blocks.{m.group(1)}.adaln_proj.linear.lora_{m.group(2)}.weight",
                         rd.dtype(k), rd.shape(k), lambda k=k: rd.raw(k)))
        log(f"转换 Sharp 曲线分支 {len(plan) // 2} 个 block")
        _write(dst, plan, {"source": f"{REPO}/{SHARP_SRC}", "converted_by": "MiniMaxH3-WebUI regen.py"})
    finally:
        rd.close()
    return {"tensors": len(plan), "bytes": os.path.getsize(dst)}


CONVERTERS = {"regen_lora": (convert_lora, LORA_OUT), "regen_sharp": (convert_sharp, SHARP_OUT)}


if __name__ == "__main__":
    cmds = {"convert-lora": convert_lora, "convert-sharp": convert_sharp}
    if len(sys.argv) != 4 or sys.argv[1] not in cmds:
        print(__doc__)
        sys.exit(2)
    print(cmds[sys.argv[1]](sys.argv[2], sys.argv[3]))
