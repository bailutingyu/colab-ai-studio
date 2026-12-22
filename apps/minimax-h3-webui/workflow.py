"""MiniMax H3 工作流构建（ComfyUI API 格式）。

三种玩法，对应官方三个模板，按连线手写成 API 格式：
  t2v  文生视频    提示词直接出片，画面 + 原生立体声（对白/音效/配乐）一次生成
  i2v  图生视频    首帧 / 尾帧 / 首尾帧控制，中间由模型补全
  r2v  参考生视频  最多 9 图 + 3 视频（可带音轨）+ 3 音频，锁角色/风格/动作/声音

规格：24fps，帧数对齐 17k+5 网格（124 帧 ≈ 5s），训练区间 124–362 帧（约 5–15 秒）。
提示词里可引用参考素材：<Picture 1>、<Video 1>、<Audio 1>；英文引号内的文字会被念出来。

模型文件名一律不写死：由调用方从 ComfyUI 实际拥有的文件里选，这样别人换了量化档
（bf16 / int8_convrot / fp8_scaled / nvfp4_awq）也能直接跑。
"""
from __future__ import annotations

import random
import re

FPS = 24
MAX_REF_IMAGES = 9
MAX_REF_VIDEOS = 3
MAX_REF_AUDIOS = 3

MIN_SECONDS = 2.0
MAX_SECONDS = 15.0
DEFAULT_SECONDS = 5.0
DEFAULT_STEPS = 25

# ---------- Turbo 加速 LoRA（官方 Comfy-Org/MiniMax-H3 的 loras/） ----------
# 官方模板 0.11.48 起带的 turbo_mode 开关：UNETLoader 的 model 先过一遍
# LoraLoaderModelOnly（强度 1.0），步数从 20 降到 8（fl2v）或 4（ref2v）。
# 蒸馏出来的少步档，速度快两三倍，代价是运动幅度与音频质量都略降 ——
# 官方自己的说法是 "slightly lower audio and motion quality"。
# 所以定位是**试稿档**：找构图、试提示词、对口型节奏用它；正片关掉重跑。
TURBO_STRENGTH = 1.0        # 官方模板的 turbo_model_strength 默认值，别乱调
SPARSE_TAU = 1.3            # 稀疏注意力的阈值（节点默认）：1.0 留 ~16% 精确块，1.5 ~7%，2.0 ~2.7%
SPARSE_START = 0.2          # 前 20% 步保持全量注意力搭结构，之后才稀疏（节点默认）
TURBO_STEPS = 8             # 兜底步数；实际按选中的 lora 档位来（见 TURBO_TIERS）

TURBO_STEP_RE = re.compile(r"(\d{1,2})\s*[-_]?steps?", re.I)

# ---------- Pika H3 Flex（Pika Labs 2026-10-29 开源，官方 Comfy-Org/MiniMax-H3 的 loras/） ----------
# H3 后训练 + 蒸馏到 6 步 + 奖励反馈精修的 LoRA，fl2va / ref2va 各一个。和 Turbo 档的区别：
# 采样器换成 lcm、sigma 由 ManualSigmas 给死（官方模板原值，7 个点 = 6 步），不走 BasicScheduler
# 和 shift。官方明令：强度固定 1.0、别再叠别的加速 LoRA、别加步数。
# 文件名里没有「N step」也没有 turbo 字样，所以单独认。
PIKA_TAG = "pika_h3_flex"
PIKA_SIGMAS = "1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0"
PIKA_STEPS = 6
# 效果预设的试稿档是拿这一档实测的（orbit360 draft 59 秒）：预设里别被默认的 Pika 档顶掉
PRESET_TURBO_LORA = "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"


def is_pika(lora_name: str) -> bool:
    return PIKA_TAG in (lora_name or "").lower().replace("-", "_")


def turbo_steps_for(lora_name: str) -> int:
    """按 lora 文件名判推荐步数，认不出就用兜底值。

    命名没标准：官方是 `..._turbo_8step_v1.0_...`，阿里 PDD 那套是 `...-Acc-8Step_comfy`。
    所以直接抓文件名里的「N step」，并卡在 1–20 —— 免得把 `1300step`
    这种训练步数当成采样步数。Pika Flex 的步数是训练死的 6 步。
    """
    if is_pika(lora_name):
        return PIKA_STEPS
    for m in TURBO_STEP_RE.finditer(lora_name or ""):
        n = int(m.group(1))
        if 1 <= n <= 20:
            return n
    return TURBO_STEPS


# ---------- 效果预设：社区效果 LoRA + 一组定死的参数，一键套用 ----------
# 预设在后端定义、normalize() 里展开，网页和 AI 代理走同一条路：
# body 里给 {"preset": "orbit360", "preset_tier": "final"|"draft", "first_frame": 图}，
# 其余参数都由预设接管（用户填的提示词 / 画幅 / 步数会被覆盖）。

ORBIT_LORA = "minimax_h3_flf2v_lora_v1.safetensors"
# 训练集每条都是这一句标注，作者要求原样使用、一字别改
ORBIT_PROMPT = (
    "One frozen instant. Only the camera moves. In a continuous 360 orbit. Preserve every person and "
    "object in exactly the same world position, orientation, shape and pose throughout the shot. "
    "Airborne objects remain suspended at the captured height and angle: no wobbling, shaking, "
    "spinning, drifting, falling or continued action. Keep faces, hands, clothing, liquids and the "
    "background motionless while retaining their natural appearance. Camera parallax is the only source "
    "of apparent movement. No cuts, zoom, morphing or added objects."
)

PRESETS = {
    "orbit360": {
        "label": "360° 环绕",
        "desc": "一张照片同时当首帧和尾帧：人物场景冻住，镜头绕主体转满一圈回到原画面（子弹时间）。"
                "首尾帧像素差不到 1%，可无缝循环、多段串接。",
        "lora": ORBIT_LORA,
        "unet": "minimax_h3_fl2va_int8_convrot.safetensors",   # 全参数档；没装就按回退档跑并提醒
        # 2026-10-13 实测：训练尺寸 768² / 73 帧；Sage、稀疏都关着测的，先照这个定
        "base": {"mode": "i2v", "width": 768, "height": 768, "seconds": 3.0, "steps": 28,
                 "prompt": ORBIT_PROMPT, "effect_lora": ORBIT_LORA, "effect_strength": 1.0,
                 "sage": False, "sparse": False, "strip_audio": True},
        "tiers": {
            "final": {"label": "正片 · 全参数 28 步", "turbo": False, "eta": "≈ 2–3 分钟（跟随原图画幅约 1.5 倍）",
                      "note": "4090 实测 138 秒。"},
            "draft": {"label": "试稿 · Turbo 8 步", "turbo": True, "eta": "≈ 1 分钟（跟随原图画幅约 1.5 倍）",
                      "note": "4090 实测 59 秒，同样转满一圈、画质接近；"
                              "转到背面时补出的背景和正片档不一样。"},
        },
        "default_tier": "final",
    },
}


def fit_canvas(img_w: int, img_h: int, short: int = 768, long_max: int = 1344) -> tuple[int, int]:
    """按原图比例算画布：短边 768、长边封顶 1344，都取 32 的倍数（「跟随原图」画幅用）。"""
    img_w, img_h = max(1, int(img_w)), max(1, int(img_h))
    s = short / min(img_w, img_h)
    if max(img_w, img_h) * s > long_max:
        s = long_max / max(img_w, img_h)
    return (max(64, round(img_w * s / 32) * 32), max(64, round(img_h * s / 32) * 32))


def apply_preset(params: dict) -> dict:
    """按 params["preset"] 把预设参数盖上去；没给预设原样返回。可重复调用（幂等）。

    preset_canvas："square"（默认，训练尺寸 768²，非方图居中裁）或 "image"
    （跟随原图比例、整张入画；调用方要同时给 width/height，可用 fit_canvas 算）。
    """
    p = dict(params or {})
    name = p.get("preset") or ""
    if not name:
        return p
    pre = PRESETS.get(name)
    if not pre:
        raise ValueError(f"未知预设「{name}」，可选：{'、'.join(PRESETS)}")
    tier = p.get("preset_tier") if p.get("preset_tier") in pre["tiers"] else pre["default_tier"]
    canvas = "image" if p.get("preset_canvas") == "image" else "square"
    want_w, want_h = int(p.get("width") or 0), int(p.get("height") or 0)
    p.update(pre["base"])
    if canvas == "image" and want_w and want_h:
        # 作者只训过方图，非方画布属于未测区；长边封顶 1344（高清档上限）
        p["width"], p["height"] = fit_canvas(want_w, want_h)
    p["preset_canvas"] = canvas
    p["turbo"] = bool(pre["tiers"][tier]["turbo"])
    p["preset"], p["preset_tier"] = name, tier
    # 首尾帧同一张图：给了哪张就两头都用它
    img = p.get("first_frame") or p.get("last_frame") or ""
    p["first_frame"] = p["last_frame"] = img
    p["same_frame"] = True   # build() 据此先居中裁成方图、首尾共用一张
    # 环绕片不接力、不配音（训练时无声，配音会和「冻住」打架）
    p.pop("chain", None)
    p["guide_audio"] = ""
    p["models"] = {**(p.get("models") or {}), "unet": pre["unet"]}
    lora = p["models"].get("lora") or ""
    if p["turbo"] and (not lora or is_pika(lora)):
        # 试稿档实测用的是官方 8 步；Pika 会换采样器和 sigma 表，和效果 LoRA 叠没测过。
        # 没装官方档时 deps.pick_models 会回退到已装的档并提示，不会卡住。
        p["models"]["lora"] = PRESET_TURBO_LORA
    return p


# ---------- 片段接力（custom_nodes/ComfyUI-H3-Motion-Context） ----------
# H3 原生只让首帧/尾帧当"永不去噪"的条件行，插件把上一段末尾的连续帧 + 尾部音频
# 一起钉住摆在新片段头部，生成后 Trim 掉 —— 下一段就是从上一段的真实运动里长出来的。
# 实测：固定机位人物口播明显受益（接缝帧间差 1.565 vs 硬切 2.345，且语流不断）；
# 布料飘动这类高频软体运动反而更差（5.322 vs 4.417）。所以按段可选，不默认开。
CHAIN_DIR = "h3_context"          # ComfyUI output 下存 latent 的目录
CHAIN_CTX = 22                    # 钉住的画面帧数，插件只接受 5/22/39/56
CHAIN_CTX_CHOICES = (5, 22, 39, 56)
CHAIN_CTX_AUDIO = 24              # 钉住的音频帧数；24=1 秒，正好落在 40Hz 音频网格
CHAIN_NODE = "MiniMaxH3MotionContext"   # 用它探测插件装没装

MODES = {
    "t2v": {
        "label": "文生视频",
        "note": "只写提示词就出片。英文引号里的台词会被角色念出来，音效与配乐一起生成。",
    },
    "i2v": {
        "label": "图生视频（首尾帧）",
        "note": "给首帧让画面动起来；也可只给尾帧、或首尾都给让模型补中间。",
    },
    "r2v": {
        "label": "参考生视频",
        "note": "最多 9 图 + 3 视频 + 3 音频：锁角色用图，锁运镜/动作用视频，锁音色用音频。",
    },
}
DEFAULT_MODE = "t2v"

# 画质三档 × 画幅五档（宽高都是 32 的倍数）。
# 高清 ≈ 原生 1MP（短边 768），身份细节最好但明显更慢；
# 标准 ≈ 0.4MP，对齐官方模板 ResolutionSelector 默认；
# 轻量 ≈ 0.3MP，给显卡吃力的机器（官方那张 megapixels 表往下还列到 0.2MP，
#   但实测再往下没意义：短片的整条耗时被模型加载吃住，采样省的那两秒根本显不出来）。
# rate = 每秒成片约几分钟（4090 · 25 步 · 开加速），前端拿它估耗时。
SIZES = {
    "high": {
        "label": "高清（原生 768）",
        "note": "模型原生分辨率，人脸/文字细节最好，速度慢",
        "rate": 1.2,
        "table": {"16:9": (1344, 768), "9:16": (768, 1344), "1:1": (1024, 1024),
                  "4:3": (1152, 864), "3:4": (864, 1152)},
    },
    "standard": {
        "label": "标准（480 · 快）",
        "note": "官方模板默认档，试稿/找感觉用，速度约快一半",
        "rate": 0.4,
        "table": {"16:9": (832, 480), "9:16": (480, 832), "1:1": (640, 640),
                  "4:3": (736, 544), "3:4": (544, 736)},
    },
    "light": {
        "label": "轻量（416 · 显卡吃力时用）",
        "note": "比标准档再快约三分之一。实测五官结构仍完整、不崩脸，只是细节变少；"
                "做长片（10 秒以上、带参考视频）时省得最多，5 秒短片省不了多少",
        "rate": 0.27,
        "table": {"16:9": (736, 416), "9:16": (416, 736), "1:1": (544, 544),
                  "4:3": (640, 480), "3:4": (480, 640)},
    },
}
DEFAULT_QUALITY = "high"
DEFAULT_ASPECT = "16:9"
ASPECTS = ["16:9", "9:16", "1:1", "4:3", "3:4"]


# ---------- 节点说明表（工作流查看器就靠它） ----------

CORE = "core"        # ComfyUI 核心自带
H3 = "h3"            # ComfyUI 核心里的 MiniMax H3 扩展（comfy_extras/nodes_minimax_h3.py）
KJ = "kjnodes"       # 第三方插件 ComfyUI-KJNodes（可选）
MC = "motionctx"     # 第三方插件 ComfyUI-H3-Motion-Context（可选，做片段接力）
LU = "latentup"      # 第三方插件 Comfyui_Minimax_h3_latent_Upscaler（可选，H3 重绘超分用）
RC = "recavsr"       # 第三方插件 ComfyUI-ReCaVSR（可选，ReCaVSR 超分用）

# group 决定查看器里的分层顺序
GROUPS = [
    ("load", "① 加载模型"),
    ("input", "② 输入素材"),
    ("cond", "③ 编码 / 条件"),
    ("patch", "④ 模型补丁"),
    ("sample", "⑤ 采样"),
    ("decode", "⑥ 解码"),
    ("output", "⑦ 合成输出"),
]

NODE_INFO = {
    "UNETLoader": {
        "cn": "扩散模型加载器",
        "src": CORE, "group": "load",
        "desc": "载入 MiniMax H3 主模型权重（34GB 级）。fl2va 档负责 文生/图生，"
                "ref2va 档负责 参考生，两者不能混用。",
    },
    "LoraLoaderModelOnly": {
        "cn": "Turbo 加速 LoRA",
        "src": CORE, "group": "load",
        "desc": "把官方蒸馏的少步 LoRA 挂到主模型上（强度 1.0），出片步数从 20+ 降到 "
                "8 或 4 步。只改 model 那一路、不动文本编码器。"
                "快两三倍，代价是运动幅度和音频质量略降，适合试稿。",
    },
    "CLIPLoader": {
        "cn": "文本编码器加载器",
        "src": CORE, "group": "load",
        "desc": "载入 Qwen3-VL-32B 文本编码器，type 必须选 minimax。"
                "它负责把提示词（含台词、音效描述）理解成模型能用的条件。",
    },
    "VAELoader": {
        "cn": "VAE 加载器",
        "src": CORE, "group": "load",
        "desc": "H3 要两个 VAE：video VAE 解码画面，audio VAE 解码声音。两个都得加载。",
    },
    "LoadImage": {
        "cn": "载入图片",
        "src": CORE, "group": "input",
        "desc": "从 ComfyUI 的 input 目录读图，用作首帧 / 尾帧 / 参考图。",
    },
    "LoadVideo": {
        "cn": "载入视频",
        "src": CORE, "group": "input",
        "desc": "读参考视频。模型要求 24fps、2–15 秒片段，本工具会先用 ffmpeg 转好再传。",
    },
    "LoadAudio": {
        "cn": "载入音频",
        "src": CORE, "group": "input",
        "desc": "读参考音频，用来锁定音色 / 说话风格。",
    },
    "GetVideoComponents": {
        "cn": "拆解视频",
        "src": CORE, "group": "input",
        "desc": "把参考视频拆成「画面帧序列」和「音轨」两路，分别喂给参考节点。",
    },
    "MiniMaxH3ImageToVideo": {
        "cn": "H3 文生 / 图生 条件",
        "src": H3, "group": "cond",
        "desc": "H3 的核心条件节点：编码提示词、按宽高与帧数开出空 latent；"
                "接上 first_frame / last_frame 就变成图生视频，都不接就是纯文生视频。",
    },
    "MiniMaxH3ReferenceToVideo": {
        "cn": "H3 参考生 条件",
        "src": H3, "group": "cond",
        "desc": "参考生视频专用条件节点。参考素材在提示词里用 <Picture 1> / <Video 1> / "
                "<Audio 1> 引用。ref_image_size=max 身份最像但慢好几倍。",
    },
    "MiniMaxH3MotionContextLoadLatent": {
        "cn": "接力 · 读上一段 latent",
        "src": MC, "group": "cond",
        "desc": "从 ComfyUI output 的 h3_context 目录里按槽位号读回上一段的采样 latent。"
                "存的是 latent 不是像素，省一次编解码往返，接缝更干净。",
    },
    "MiniMaxH3MotionContext": {
        "cn": "接力 · 钉住上段末尾",
        "src": MC, "group": "cond",
        "desc": "把上一段末尾的 22 帧画面 + 1 秒音频钉成「永不去噪」的条件行摆在本段头部，"
                "本段就从上一段的真实运动里长出来，而不是重新起势。"
                "插在 conditioning 之后，所以文生/图生/参考生都能用。",
    },
    "MiniMaxH3MotionContextTrim": {
        "cn": "接力 · 切掉钉住的头",
        "src": MC, "group": "decode",
        "desc": "钉住的那 22 帧是给模型看的、不是给观众看的，交付前切掉。"
                "match_tail 修正音画长度差（H3 音频网格向上取整，每条多约 8ms，会逐段累积）。",
    },
    "MiniMaxH3MotionContextSaveLatent": {
        "cn": "接力 · 存本段 latent",
        "src": MC, "group": "output",
        "desc": "把本段采样出的 AV latent 存进槽位，供后面的段接续。不接力就不会出现这个节点。",
    },
    "MiniMaxH3AddGuide": {
        "cn": "配音驱动 · 锚定音轨（可选）",
        "src": H3, "group": "cond",
        "desc": "ComfyUI 0.33 起核心自带：把一张图、一段短片或一段音频钉在视频的任意一帧上当条件。"
                "本工具用它做「配音驱动」——把用户给的配音（TTS / 自录台词 / 一段歌）从第 0 帧起"
                "钉住，模型照这条音轨对口型、配画面，声音就是给定的那条，不再靠音色描述去赌。"
                "音频超出片长的部分节点自己裁掉。图生 / 文生 / 参考生都能接。",
    },
    "MiniMaxH3SigmaShift": {
        "cn": "H3 双 Sigma 调度（可选）",
        "src": H3, "group": "patch",
        "desc": "H3 是画面/声音双整流流采样，两路各有独立 shift（官方默认 12 / 3）。"
                "调高画面 shift 让模型在高噪声阶段多花步数搭结构，可抑制运动崩坏，代价是细节略减。",
    },
    "PathchSageAttentionKJ": {
        "cn": "SageAttention 加速（可选）",
        "src": KJ, "group": "patch",
        "desc": "KJNodes 提供的 INT8 量化 attention 补丁，只换注意力算子、不动模型和采样逻辑。"
                "4090 实测省 36–39%（高清 5 秒片：文生 164→104 秒、参考生 114→69 秒），"
                "基本是纯赚，建议开着。需要额外 pip 安装 sageattention 库；"
                "没装就把开关关掉，不影响出片。"
                "唯一已知的坑：**高清档 + 参考视频**开着必崩 CUDA（整个 ComfyUI 进程退出，"
                "不是单条任务失败）。触发条件是分辨率不是段长——同样 243 帧带参考视频，"
                "1344×768 崩、832×480 不崩；4 步和 25 步一样崩，与步数无关。"
                "只带参考图的高清片实测安全。",
    },
    "MinimaxH3LatentUpscaler3D": {
        "cn": "H3 潜空间放大器",
        "src": LU, "group": "cond",
        "desc": "超分「H3 重绘」引擎的第一步：用 3D 卷积网络直接把 latent 放大到目标尺寸，"
                "不经过解码再编码。只搬布局、颜色和运动，细节由后面 2–3 步 H3 去噪重画。",
    },
    "ReCaVSRUpscale": {
        "cn": "ReCaVSR 视频超分",
        "src": RC, "group": "sample",
        "desc": "超分「ReCaVSR」引擎：单步流式扩散超分（底座 Wan2.2 5B），21 帧起、之后 8 帧一块，"
                "每块一步去噪，解完一块就编码进视频，片子多长都不多占内存。4090 上 10 秒片到 2K 约 1 分钟。",
    },
    "ReCaVSRLoader": {
        "cn": "ReCaVSR 模型加载器",
        "src": RC, "group": "load",
        "desc": "从 models/recavsr/ 读主模型（int8 或 bf16），prompt 和 FlashDecoder 从同一目录读。",
    },
    "Video Slice": {
        "cn": "按时间裁视频",
        "src": CORE, "group": "input",
        "desc": "只给视频打一个时间窗口、不解码。ReCaVSR 超分按切点把片子分成镜头各自超，用它切。",
    },
    "ConcatenateVideo": {
        "cn": "拼接视频",
        "src": CORE, "group": "output",
        "desc": "把几段视频按顺序拼起来；已编码的片段直接转封装、不重新编码。",
    },
    "BlockSparseAttention": {
        "cn": "稀疏注意力加速（可选）",
        "src": CORE, "group": "patch",
        "desc": "ComfyUI 0.35 起核心自带的 Sol-Attention 块稀疏注意力：每个查询块只精确算"
                "它真正相关的那一小撮键块，其余合并成一项，仍在 softmax 里——训练无关，"
                "不换模型、不像 Turbo 那样牺牲运动幅度和音质。官方在 H3 上实测 23.4 → 13.0 s/it。"
                "只对长序列生效（min_tokens 12288 以下保持全量），所以 480p 小片看不到差别，"
                "高清长片才吃到。前 20% 步保持全量搭结构；H3 专用的 sink_conditioning 让"
                "文本 / 音频 / 参考 token 始终精确、生成音频那几行也保持全量。",
    },
    "RandomNoise": {
        "cn": "随机噪声（种子）",
        "src": CORE, "group": "sample",
        "desc": "seed 决定初始噪声。同参数同 seed 结果可复现，换 seed 就是换一版。",
    },
    "KSamplerSelect": {
        "cn": "采样器选择",
        "src": CORE, "group": "sample",
        "desc": "H3 官方模板用 res_multistep，别乱换，换了容易糊或运动异常。"
                "唯一例外是 Pika H3 Flex 档：它的蒸馏目标就是 lcm，工作台会自动切过去。",
    },
    "BasicScheduler": {
        "cn": "步数调度",
        "src": CORE, "group": "sample",
        "desc": "生成 sigma 序列。scheduler 用 simple，steps 就是去噪步数（官方 25 步）。",
    },
    "ManualSigmas": {
        "cn": "固定 sigma 表",
        "src": CORE, "group": "sample",
        "desc": "直接给一串 sigma 值，替代「步数调度」。Pika H3 Flex 是蒸馏到 6 步的档，"
                "官方模板给死 7 个点（1.0 → 0），配 lcm 采样器；别改值、别加步数，"
                "少于 7 个点会破坏训练好的调度。",
    },
    "BasicGuider": {
        "cn": "引导器（CFG=1）",
        "src": CORE, "group": "sample",
        "desc": "H3 是蒸馏式模型，只走正向条件、不需要负向提示词，所以用 BasicGuider "
                "而不是 CFGGuider —— 这也是 H3 没有「负面词」输入的原因。",
    },
    "SamplerCustomAdvanced": {
        "cn": "执行采样",
        "src": CORE, "group": "sample",
        "desc": "真正跑去噪的节点，整条流程 95% 的时间都花在这里。"
                "它一次输出画面与声音两路 latent。",
    },
    "VAEDecode": {
        "cn": "解码画面",
        "src": CORE, "group": "decode",
        "desc": "用 video VAE 把 latent 还原成图像帧序列。",
    },
    "VAEDecodeAudio": {
        "cn": "解码声音",
        "src": CORE, "group": "decode",
        "desc": "用 audio VAE 把 latent 还原成立体声波形。H3 的声音是和画面同时生成的，"
                "所以口型、脚步声、环境音天然对齐。",
    },
    "CreateVideo": {
        "cn": "画面 + 声音合成",
        "src": CORE, "group": "output",
        "desc": "把帧序列与音轨按 24fps 封成一段视频对象。",
    },
    "SaveVideo": {
        "cn": "保存视频",
        "src": CORE, "group": "output",
        "desc": "写入 ComfyUI 的 output 目录，本工具随后通过 /view 取回到本地 outputs/。",
    },
}


def node_info(class_type: str) -> dict:
    return NODE_INFO.get(class_type, {
        "cn": class_type, "src": CORE, "group": "sample", "desc": "",
    })


# ---------- 规格换算 ----------


def frames_for(seconds: float) -> int:
    """秒 → 帧数，对齐 17k+5 网格（与官方模板的 MathExpression 完全一致）。"""
    f = max(5, round(float(seconds) * FPS))
    return f + (5 - (f % 17)) % 17


def chain_length(seconds: float, ctx: int = CHAIN_CTX) -> tuple[int, int]:
    """接力段的「采样帧数, 实际交付帧数」。

    钉住的 ctx 帧摆在头部、交付前被 Trim 掉，所以要多采样 ctx 帧；但采样帧数
    必须落在 17k+5 网格上，于是交付时长只能取 (17k+5-ctx) 这些离散值 ——
    ctx=22 时是 119(4.96s) / 136(5.67s) / 153(6.38s)…… 取最接近要求的那个。
    """
    want = max(5, round(float(seconds) * FPS))
    best: tuple[int, int] | None = None
    for k in range(1, 40):
        total = 17 * k + 5
        deliver = total - ctx
        if deliver < 5:
            continue
        gap = abs(deliver - want)
        if best is None or gap < best[0]:
            best = (gap, total)
        if deliver > want:
            break
    total = best[1] if best else frames_for(seconds) + 17
    return total, total - ctx


def resolve_size(quality: str = DEFAULT_QUALITY, aspect: str = DEFAULT_ASPECT,
                 width: int = 0, height: int = 0) -> tuple[int, int]:
    if width and height:
        w, h = int(width), int(height)
    else:
        table = (SIZES.get(quality) or SIZES[DEFAULT_QUALITY])["table"]
        w, h = table.get(aspect) or table[DEFAULT_ASPECT]
    return max(64, (w // 32) * 32), max(64, (h // 32) * 32)


def normalize(params: dict) -> dict:
    """把前端传来的参数收敛到合法范围，返回规范化后的副本。"""
    p = apply_preset(params)
    mode = p.get("mode") or DEFAULT_MODE
    if mode not in MODES:
        mode = DEFAULT_MODE
    seconds = float(p.get("seconds") or DEFAULT_SECONDS)
    seconds = max(MIN_SECONDS, min(MAX_SECONDS, seconds))
    steps = int(p.get("steps") or DEFAULT_STEPS)
    # turbo 开着就由 turbo_steps 决定步数：蒸馏档跑常规 20+ 步不是更好，是过曝糊掉。
    # 两条步数线互不干扰，关掉 turbo 时原来的步数原样还在（和官方模板的双 switch 一致）。
    turbo = bool(p.get("turbo"))
    turbo_steps = int(p.get("turbo_steps") or 0) or TURBO_STEPS
    turbo_steps = max(1, min(20, turbo_steps))
    if turbo:
        steps = turbo_steps
    steps = max(1 if turbo else 4, min(60, steps))
    seed = int(p.get("seed") or 0) or random.randint(1, 2 ** 62)
    w, h = resolve_size(p.get("quality") or DEFAULT_QUALITY,
                        p.get("aspect") or DEFAULT_ASPECT,
                        int(p.get("width") or 0), int(p.get("height") or 0))
    # 接力段要多采样 ctx 帧再 Trim 掉，帧数走另一套换算；交付秒数随之落到离散值
    chain = p.get("chain") or None
    if chain:
        total, deliver = chain_length(seconds, int(chain.get("ctx") or CHAIN_CTX))
        length, seconds = total, round(deliver / FPS, 2)
    else:
        length = frames_for(seconds)
    p.update({
        "mode": mode, "seconds": seconds, "steps": steps, "seed": seed,
        "width": w, "height": h, "length": length,
        "prompt": str(p.get("prompt") or "").strip(),
        "sage": bool(p.get("sage")),
        "sparse": bool(p.get("sparse")),
        "sparse_tau": round(max(0.0, min(4.0, float(p.get("sparse_tau") or 0) or SPARSE_TAU)), 2),
        "turbo": turbo, "turbo_steps": turbo_steps,
        "turbo_strength": round(float(p.get("turbo_strength") or 0)
                                or TURBO_STRENGTH, 3),
        "shift_video": float(p.get("shift_video") or 0),
        "shift_audio": float(p.get("shift_audio") or 0),
        "ref_image_size": (p.get("ref_image_size")
                           if p.get("ref_image_size") in ("match", "max") else "match"),
        # 配音驱动：一段音频锚在第 0 帧，模型照它对口型、配画面（三种模式都能用）
        "guide_audio": str(p.get("guide_audio") or "").strip(),
        # 效果 LoRA（社区运镜 / 风格档）：文件名 + 强度，挑文件在 deps.pick_models
        "effect_lora": str(p.get("effect_lora") or "").strip(),
        "effect_strength": round(max(0.0, min(2.0, float(p.get("effect_strength") or 0) or 1.0)), 3),
        # 出片后去掉音轨（效果 LoRA 训练时无声，留着的多半是噪声或含糊人声）
        "strip_audio": bool(p.get("strip_audio")),
    })
    return p


# ---------- 工作流构建 ----------


def _sampler_tail(wf: dict, model_src: list, cond_src: list, latent_src: list,
                  vae_v: list, vae_a: list, seed: int, steps: int,
                  prefix: str, chain: dict | None = None,
                  save_slot: int = 0, chain_prefix: str = "",
                  sampler: str = "res_multistep", manual_sigmas: str = "") -> None:
    """公共的 采样 → 解码 → 合成 链条，三种模式完全一致。

    chain 非空＝这是一条接力段：在 conditioning 与 guider 之间插 Motion Context
    （把上一段末尾的画面帧连同尾部音频钉成"永不去噪"的条件行摆在头部），
    解码后再 Trim 掉这段头。因为插在 conditioning 之后，**与 t2v/i2v/r2v 哪种
    模式无关**——参考生也能接力，插件会把钉住的音频追加进参考列表而不是覆盖。
    save_slot 非 0＝把本次采样 latent 存进该槽位，供后面的段接续。
    键位 60+ 是接力专用，避开 r2v 参考素材占用的 30–52。
    manual_sigmas 非空＝蒸馏档自带的死 sigma 表（Pika Flex），换掉 BasicScheduler。
    """
    guider_cond, trim_src = cond_src, None
    if chain:
        wf["60"] = {"class_type": "MiniMaxH3MotionContextLoadLatent",
                    "inputs": {"latent_path": chain["dir"],
                               "clip_index": int(chain["slot"])}}
        wf["61"] = {"class_type": "MiniMaxH3MotionContext",
                    "inputs": {"conditioning": cond_src, "vae": vae_v,
                               "latent": latent_src,
                               "context_length": str(chain.get("ctx", CHAIN_CTX)),
                               "audio_context_length":
                                   int(chain.get("audio_ctx", CHAIN_CTX_AUDIO)),
                               "context_latent": ["60", 0]}}
        guider_cond, trim_src = ["61", 0], ["61", 1]
    wf.update({
        "20": {"class_type": "RandomNoise", "inputs": {"noise_seed": seed}},
        "21": {"class_type": "KSamplerSelect",
               "inputs": {"sampler_name": sampler}},
        "22": ({"class_type": "ManualSigmas", "inputs": {"sigmas": manual_sigmas}}
               if manual_sigmas else
               {"class_type": "BasicScheduler",
                "inputs": {"model": model_src, "scheduler": "simple",
                           "steps": steps, "denoise": 1.0}}),
        "23": {"class_type": "BasicGuider",
               "inputs": {"model": model_src, "conditioning": guider_cond}},
        "24": {"class_type": "SamplerCustomAdvanced",
               "inputs": {"noise": ["20", 0], "guider": ["23", 0],
                          "sampler": ["21", 0], "sigmas": ["22", 0],
                          "latent_image": latent_src}},
        "25": {"class_type": "VAEDecode",
               "inputs": {"samples": ["24", 0], "vae": vae_v}},
        "26": {"class_type": "VAEDecodeAudio",
               "inputs": {"samples": ["24", 0], "vae": vae_a}},
    })
    img_src, aud_src = ["25", 0], ["26", 0]
    if trim_src:
        # match_tail：H3 的音频网格向上取整，每条比画面多约 8ms，不修正会逐段累积
        wf["62"] = {"class_type": "MiniMaxH3MotionContextTrim",
                    "inputs": {"images": ["25", 0], "trim_frames": trim_src,
                               "audio": ["26", 0], "fps": float(FPS),
                               "match_tail": True}}
        img_src, aud_src = ["62", 0], ["62", 1]
    wf.update({
        "27": {"class_type": "CreateVideo",
               "inputs": {"images": img_src, "audio": aud_src, "fps": FPS}},
        "28": {"class_type": "SaveVideo",
               "inputs": {"video": ["27", 0], "filename_prefix": prefix,
                          "format": "auto", "codec": "auto"}},
    })
    if save_slot:
        # 存采样输出的 AV latent（画面+声音），后续段直接从里面切钉住的行，
        # 不必解码回像素再编码回去 —— 省一次有损往返，接缝也更干净
        wf["63"] = {"class_type": "MiniMaxH3MotionContextSaveLatent",
                    "inputs": {"latent": ["24", 0],
                               "filename_prefix": chain_prefix,
                               "clip_index": int(save_slot)}}


def _model_src(wf: dict, sage: bool, shift_video: float, shift_audio: float,
               lora: str = "", lora_strength: float = TURBO_STRENGTH,
               sparse: bool = False, sparse_tau: float = SPARSE_TAU,
               effect: str = "", effect_strength: float = 1.0) -> list:
    """model 出口链：UNETLoader →（Turbo LoRA）→（效果 LoRA）→（SigmaShift）→（SageAttention）→（稀疏注意力）。

    LoRA 紧贴 UNETLoader，和官方模板一样只改 model 那一路（不动 CLIP）；
    后面的 shift / sage / sparse 都是补丁，接在哪一级都作用于同一个 model 对象。
    """
    src = ["1", 0]
    if lora:
        # 键位 7：1–4 是加载器、5 是 sage、6 是 shift，别撞上
        wf["7"] = {"class_type": "LoraLoaderModelOnly",
                   "inputs": {"model": src, "lora_name": lora,
                              "strength_model": float(lora_strength)}}
        src = ["7", 0]
    if effect:
        # 键位 9：社区效果 LoRA（运镜 / 风格），和 Turbo 串着挂，两者可叠
        wf["9"] = {"class_type": "LoraLoaderModelOnly",
                   "inputs": {"model": src, "lora_name": effect,
                              "strength_model": float(effect_strength)}}
        src = ["9", 0]
    if shift_video or shift_audio:
        # 键位 1–4 已被 UNET / CLIP / 双 VAE 占用，SigmaShift 用 6
        wf["6"] = {"class_type": "MiniMaxH3SigmaShift",
                   "inputs": {"model": src,
                              "shift_video": float(shift_video or 12.0),
                              "shift_audio": float(shift_audio or 3.0)}}
        src = ["6", 0]
    if sage:
        wf["5"] = {"class_type": "PathchSageAttentionKJ",  # KJ 官方拼写自带 typo
                   "inputs": {"model": src, "sage_attention": "auto"}}
        src = ["5", 0]
    if sparse:
        # 键位 8。DynamicCombo 在 API 格式里是「父键 = 选项名，子键 = 父键.子名」
        wf["8"] = {"class_type": "BlockSparseAttention",
                   "inputs": {"model": src, "selection": "sol-attn", "selection.tau": float(sparse_tau),
                              "start_percent": SPARSE_START, "end_percent": 1.0,
                              "dense_blocks": "", "min_tokens": 12288, "extra_tokens": 256,
                              "sink_conditioning": "exact_kv_and_rows", "verbose": False}}
        src = ["8", 0]
    return src


def _loaders(models: dict) -> dict:
    return {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": models["unet"], "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": models["clip"], "type": "minimax",
                         "device": "default"}},
        "3": {"class_type": "VAELoader",
              "inputs": {"vae_name": models["vae_video"]}},
        "4": {"class_type": "VAELoader",
              "inputs": {"vae_name": models["vae_audio"]}},
    }


def build(params: dict, models: dict, prefix: str = "MiniMaxH3/h3") -> dict:
    """按参数生成一张 ComfyUI API 格式工作流。

    params  经 normalize() 规范化过的参数
    models  {"unet","clip","vae_video","vae_audio"}，文件名来自 ComfyUI 实际清单；
            开了 turbo 还要多一个 "lora"（加速 LoRA 的文件名）
    """
    p = params
    mode, w, h = p["mode"], p["width"], p["height"]
    length, seed, steps = p["length"], p["seed"], p["steps"]
    wf: dict = _loaders(models)

    if mode == "r2v":
        node: dict = {"clip": ["2", 0], "vae": ["3", 0], "audio_vae": ["4", 0],
                      "prompt": p["prompt"], "width": w, "height": h,
                      "length": length, "ref_image_size": p["ref_image_size"]}
        wf["10"] = {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": node}
        # Autogrow 动态输入在 API 格式里是点号平铺键（ref_images.ref_image_0），
        # 与执行引擎 comfy_api/latest/_io.py 的 finalize_prefix 一致
        for i, name in enumerate((p.get("ref_images") or [])[:MAX_REF_IMAGES]):
            nid = str(30 + i)
            wf[nid] = {"class_type": "LoadImage", "inputs": {"image": name}}
            node[f"ref_images.ref_image_{i}"] = [nid, 0]
        for i, rv in enumerate((p.get("ref_videos") or [])[:MAX_REF_VIDEOS]):
            vid, comp = str(40 + i * 2), str(41 + i * 2)
            wf[vid] = {"class_type": "LoadVideo", "inputs": {"file": rv["file"]}}
            wf[comp] = {"class_type": "GetVideoComponents",
                        "inputs": {"video": [vid, 0]}}
            node[f"ref_videos.ref_video_{i}"] = [comp, 0]
            if rv.get("audio"):
                node[f"ref_video_audios.ref_video_audio_{i}"] = [comp, 1]
        for i, name in enumerate((p.get("ref_audios") or [])[:MAX_REF_AUDIOS]):
            nid = str(50 + i)
            wf[nid] = {"class_type": "LoadAudio", "inputs": {"audio": name}}
            node[f"ref_audios.ref_audio_{i}"] = [nid, 0]
    else:
        wf["10"] = {"class_type": "MiniMaxH3ImageToVideo",
                    "inputs": {"clip": ["2", 0], "vae": ["3", 0],
                               "prompt": p["prompt"], "width": w, "height": h,
                               "length": length}}
        # 接力段不接首帧：钉住的那段头已经决定了开头，再压一张首帧会和它打架
        # （插件会丢弃并告警）。尾帧仍可用，插件会与钉住的头一起保留。
        if p.get("same_frame") and p.get("first_frame"):
            # 首尾同一张（环绕预设）：H3 节点对首帧是拉伸、对尾帧是保比例居中裁，
            # 非方图两头就对不上（首帧变形、首尾不一致）。这里先居中裁成画布比例，
            # 同一张裁好的图同时喂给首尾两头。键位 13。
            wf["11"] = {"class_type": "LoadImage", "inputs": {"image": p["first_frame"]}}
            wf["13"] = {"class_type": "ImageScale",
                        "inputs": {"image": ["11", 0], "upscale_method": "lanczos",
                                   "width": w, "height": h, "crop": "center"}}
            wf["10"]["inputs"]["first_frame"] = ["13", 0]
            wf["10"]["inputs"]["last_frame"] = ["13", 0]
        elif p.get("first_frame") and not p.get("chain"):
            wf["11"] = {"class_type": "LoadImage",
                        "inputs": {"image": p["first_frame"]}}
            wf["10"]["inputs"]["first_frame"] = ["11", 0]
        if p.get("last_frame") and not p.get("same_frame"):
            wf["12"] = {"class_type": "LoadImage",
                        "inputs": {"image": p["last_frame"]}}
            wf["10"]["inputs"]["last_frame"] = ["12", 0]

    # 配音驱动：AddGuide 把整段音频钉成条件（从第 0 帧起，超出片长的部分节点自己裁掉），
    # 接在 conditioning 之后、采样之前，所以文生 / 图生 / 参考生都能用。键位 70/71。
    cond_src = ["10", 0]
    if p.get("guide_audio"):
        wf["70"] = {"class_type": "LoadAudio", "inputs": {"audio": p["guide_audio"]}}
        wf["71"] = {"class_type": "MiniMaxH3AddGuide",
                    "inputs": {"positive": cond_src, "latent": ["10", 1], "audio_vae": ["4", 0],
                               "audio": ["70", 0], "frame_idx": 0}}
        cond_src = ["71", 0]

    lora = str(models.get("lora") or "") if p.get("turbo") else ""
    pika = is_pika(lora)
    _sampler_tail(wf, _model_src(wf, p["sage"],
                                 # Pika 的 sigma 表已经是成品，shift 补丁不该再叠
                                 0 if pika else p["shift_video"], 0 if pika else p["shift_audio"],
                                 lora, p.get("turbo_strength") or TURBO_STRENGTH,
                                 sparse=bool(p.get("sparse")),
                                 sparse_tau=float(p.get("sparse_tau") or SPARSE_TAU),
                                 effect=str(models.get("effect_lora") or ""),
                                 effect_strength=float(p.get("effect_strength") or 1.0)),
                  cond_src, ["10", 1], ["3", 0], ["4", 0], seed, steps, prefix,
                  chain=p.get("chain"), save_slot=int(p.get("save_slot") or 0),
                  chain_prefix=p.get("chain_prefix") or "",
                  sampler="lcm" if pika else "res_multistep",
                  manual_sigmas=PIKA_SIGMAS if pika else "")
    return wf


def asset_record(p: dict) -> dict:
    """出片参数里的素材清单与画幅，落进画廊索引供「复用」整套还原。

    生成页（server.Job）和导演页（director.Run）两条写索引的路径都用它，
    字段保持一致，前端才能用同一套还原逻辑。
    """
    return {
        "aspect": p.get("aspect") or "",
        "ref_image_size": p.get("ref_image_size") or "",
        "ref_images": list(p.get("ref_images") or []),
        "ref_videos": [{"file": str(v.get("file") or ""),
                        "audio": bool(v.get("audio"))}
                       for v in (p.get("ref_videos") or [])
                       if isinstance(v, dict)],
        "ref_audios": list(p.get("ref_audios") or []),
        "guide_audio": str(p.get("guide_audio") or ""),
        "first_frame": str(p.get("first_frame") or ""),
        "last_frame": str(p.get("last_frame") or ""),
    }


def used_classes(wf: dict) -> list[str]:
    """工作流里用到的全部节点类型（去重，保持出现顺序）。"""
    seen, out = set(), []
    for node in wf.values():
        ct = node.get("class_type", "")
        if ct and ct not in seen:
            seen.add(ct)
            out.append(ct)
    return out


def explain(wf: dict) -> list[dict]:
    """把工作流翻译成查看器要的结构：每个节点带中文名、作用、上游、分组层级。"""
    order = {g: i for i, (g, _) in enumerate(GROUPS)}
    out = []
    for nid, node in wf.items():
        ct = node.get("class_type", "")
        info = node_info(ct)
        if nid == "9":   # 同是 LoraLoaderModelOnly，键位 9 挂的是效果 LoRA 而不是 Turbo
            info = dict(info, cn="效果 LoRA",
                        desc="社区训练的运镜 / 效果 LoRA（如 360° 环绕），接在 Turbo 之后，"
                             "改的是镜头行为而不是速度。用法跟着各自的预设走。")
        ins, upstream = {}, []
        for k, v in (node.get("inputs") or {}).items():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[1], int):
                upstream.append({"key": k, "node": str(v[0]), "slot": v[1]})
            else:
                ins[k] = v
        out.append({
            "id": nid, "class_type": ct, "cn": info["cn"], "desc": info["desc"],
            "src": info["src"], "group": info["group"],
            "layer": order.get(info["group"], 0),
            "values": ins, "upstream": upstream,
        })
    out.sort(key=lambda x: (x["layer"], int(x["id"]) if x["id"].isdigit() else 0))
    return out
