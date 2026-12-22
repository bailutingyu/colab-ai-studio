"""MiniMax H3 的环境依赖清单与自检。

自检回答三个问题：
  1. 对方的 ComfyUI 版本够不够新（H3 节点在不在）
  2. 少哪些模型文件、该下哪一档、下到哪个目录
  3. 可选插件（SageAttention 加速、片段接力）装没装，没装会怎样

所有判断都基于 ComfyUI 自己的接口，不猜路径：
  /system_stats          版本、显卡、显存
  /object_info           已注册的全部节点 + 每个节点来自哪个包（python_module）
  /models/<folder>       该目录下真实存在的模型文件
"""
from __future__ import annotations

import json
import re
import shutil
import threading
import urllib.request

import recavsr
import regen
import workflow as wfmod

HF_REPO = "Comfy-Org/MiniMax-H3"
HF_URL = f"https://huggingface.co/{HF_REPO}"
KJ_REPO = "https://github.com/kijai/ComfyUI-KJNodes"
MC_REPO = "https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context"

# Kijai 的实验仓库：官方没发的档位（阿里 PDD 加速器、int8 VAE）在这儿
KJ_HF = "Kijai/MiniMax-H3-experimental"
# LightX2V（ModelTC）是 Turbo LoRA 的上游，新档先出现在这儿、官方仓库隔一阵才转；文件在仓库根目录
LX_HF = "lightx2v/Minimax-h3-Turbo"

OK, MISSING, WARN, OPT = "ok", "missing", "warn", "optional"


# 要新版 ComfyUI 才能跑的档：低于门槛就在出片前拦下来，别让用户排队三分钟
# 再收到一句看不懂的张量报错。版本在 check() 时记下；没自检过（不知道版本）就放行。
VERSION_GATED_LORAS = {
    "acc-8step": {
        "min": "0.35.0",
        "why": "阿里 PAI 的 PDD 加速器除了主干 LoRA 还带一个「并行解码头库」，"
               "ComfyUI 核心从 0.35.0 起原生支持（2026-08-28 合并的 PR #15908）——"
               "普通 LoRA 加载器就能跑，不用插件、不用换采样器；"
               "旧版本采样时会报张量尺寸不匹配（32 vs 1024）。把 ComfyUI 升到 0.35.0 以上即可。",
    },
}
COMFY_VERSION = ""      # check() 连上 ComfyUI 后写入，如 "0.35.0"


def _ver(s: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", s or "")[:3])


def incompatible_reason(name: str, version: str | None = None) -> str:
    """这个 LoRA 在当前 ComfyUI 上跑不了的原因；能跑返回空串。"""
    v = COMFY_VERSION if version is None else version
    if not _ver(v):                      # 没连过 / 版本读不出：不拦，真跑不了会在采样时报
        return ""
    low = (name or "").lower().replace("_", "-")
    for frag, g in VERSION_GATED_LORAS.items():
        if frag in low and _ver(v) < _ver(g["min"]):
            return f"{g['why']}（当前 ComfyUI {v}）"
    return ""


def incompatible_loras_now() -> dict:
    """当前 ComfyUI 版本下确实跑不了的档 → 原因。给前端在下拉里标记用。"""
    return {frag: f"{g['why']}（当前 ComfyUI {COMFY_VERSION}）"
            for frag, g in VERSION_GATED_LORAS.items()
            if _ver(COMFY_VERSION) and _ver(COMFY_VERSION) < _ver(g["min"])}


def _match_turbo(*tags: str):
    """认少步加速 LoRA：文件名里既要有 h3 的线别（fl2v/ref2v），也要有加速标志。

    命名没有统一标准 —— 官方叫 `minimax_h3_fl2v_turbo_8step_v1.0_...`，
    阿里 PDD 那套叫 `MiniMax-H3-FL2VA-Acc-8Step_comfy`。所以按「线别 + 步数」认，
    别去匹配某一家的完整前缀。
    """
    def m(name: str) -> bool:
        low = name.lower().replace("-", "_")
        return (any(f"_{t}_" in f"_{low}_" or f"_{t}" in low for t in tags)
                and ("turbo" in low or "_acc" in low or "step" in low
                     or "pika_h3_flex" in low))      # Pika Flex：6 步蒸馏，名字里没写步数
    return m


# ---------- 模型槽位 ----------
# 同一槽位有多个量化档，装任意一个就算齐。体积取自 HF 仓库实际文件大小。

MODEL_SLOTS = [
    {
        "key": "unet_flf", "folder": "diffusion_models",
        "title": "主模型 · 文生 / 图生（fl2va）",
        "why": "跑「文生视频」和「图生视频」用的权重。只玩参考生视频可以不下。",
        "match": lambda n: "minimax_h3_fl2va" in n.lower(),
        "required_for": ["t2v", "i2v"],
        "candidates": [
            {"file": "diffusion_models/minimax_h3_fl2va_int8_convrot.safetensors",
             "gb": 34.04, "tag": "默认推荐",
             "note": "全参数 int8，细节与提示词服从度明显更好。24GB 卡靠动态 offload 也能跑，"
                     "高清档下实测只比剪枝档慢约一成，跑正片选它。"},
            {"file": "diffusion_models/minimax_h3_fl2va_pruned_int8_convrot.safetensors",
             "gb": 20.97, "tag": "省显存",
             "note": "官方模板默认档。剪枝 + int8，显存/内存吃紧或低清快速试稿时选它。"},
            {"file": "diffusion_models/minimax_h3_fl2va_pruned_fp8_scaled.safetensors",
             "gb": 20.96, "tag": "",
             "note": "剪枝 fp8。显卡不支持 int8 convrot 时的替代档。"},
            {"file": "diffusion_models/minimax_h3_fl2va_pruned_bf16.safetensors",
             "gb": 40.23, "tag": "", "note": "剪枝 bf16，无量化损失，需大显存/大内存。"},
            {"file": "diffusion_models/minimax_h3_fl2va_bf16.safetensors",
             "gb": 66.28, "tag": "", "note": "原始精度全参数，专业卡 / 多卡场景。"},
        ],
    },
    {
        "key": "unet_ref", "folder": "diffusion_models",
        "title": "主模型 · 参考生（ref2va）",
        "why": "跑「参考生视频」（锁角色 / 锁运镜 / 锁音色）用的权重。不玩参考生可以不下。",
        "match": lambda n: "minimax_h3_ref2va" in n.lower(),
        "required_for": ["r2v"],
        "candidates": [
            {"file": "diffusion_models/minimax_h3_ref2va_int8_convrot.safetensors",
             "gb": 34.04, "tag": "默认推荐",
             "note": "全参数 int8，身份还原更准。高清档下实测只比剪枝档慢约一成，跑正片选它。"},
            {"file": "diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors",
             "gb": 20.97, "tag": "省显存", "note": "官方模板默认档，显存/内存吃紧时选它。"},
            {"file": "diffusion_models/minimax_h3_ref2va_pruned_fp8_scaled.safetensors",
             "gb": 20.96, "tag": "", "note": "剪枝 fp8 替代档。"},
            {"file": "diffusion_models/minimax_h3_ref2va_pruned_bf16.safetensors",
             "gb": 40.23, "tag": "", "note": "剪枝 bf16。"},
            {"file": "diffusion_models/minimax_h3_ref2va_bf16.safetensors",
             "gb": 66.28, "tag": "", "note": "原始精度全参数。"},
        ],
    },
    {
        "key": "clip", "folder": "text_encoders",
        "title": "文本编码器 · Qwen3-VL-32B",
        "why": "把提示词（包括引号里的台词、音效描述）翻译成模型条件。三种玩法都必须有。",
        "match": lambda n: "minimax_h3" in n.lower(),
        "required_for": ["t2v", "i2v", "r2v"],
        "candidates": [
            {"file": "text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors",
             "gb": 15.69, "tag": "推荐", "note": "AWQ 4bit，体积最小、加载最快，实测理解力无明显损失。"},
            {"file": "text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors",
             "gb": 27.14, "tag": "", "note": "int8 档，显卡不吃 nvfp4 时用这个。"},
            {"file": "text_encoders/qwen3vl_32b_minimax_h3_bf16.safetensors",
             "gb": 51.51, "tag": "", "note": "原始精度。"},
        ],
    },
    {
        "key": "vae_video", "folder": "vae",
        "title": "画面 VAE",
        "why": "把采样出的画面 latent 解码成图像帧。必须有。",
        "match": lambda n: "minimax_h3_video_vae" in n.lower(),
        "required_for": ["t2v", "i2v", "r2v"],
        "candidates": [
            {"file": "vae/minimax_h3_video_vae_fp16.safetensors",
             "gb": 5.21, "tag": "默认", "note": "官方原版，最稳。"},
            {"file": "vae/minimax_h3_video_vae_int8_convrot.safetensors",
             "gb": 3.17, "tag": "省显存", "repo": KJ_HF,
             "note": "Kijai 量化的 int8 版，比原版少占 2 GB 显存，画质基本无损"
                     "（同 seed 逐像素平均差 0.8%，肉眼看不出）。作者说解码快 1.5 倍，"
                     "但本工具实测没测出提速——收益主要在显存。"
                     "**要 ComfyUI ≥ 0.31.0**，版本不够会出全黑的片子。"},
        ],
    },
    {
        "key": "vae_audio", "folder": "vae",
        "title": "声音 VAE",
        "why": "把声音 latent 解码成立体声波形 —— H3 音画一体的关键。必须有。",
        "match": lambda n: "minimax_h3_audio_vae" in n.lower(),
        "required_for": ["t2v", "i2v", "r2v"],
        "candidates": [
            {"file": "vae/minimax_h3_audio_vae_fp32.safetensors",
             "gb": 0.61, "tag": "唯一档", "note": "官方只发这一个，直接下。"},
        ],
    },
]

##########  超分（SeedVR2）——独立的 HF 仓库，不下也不影响出片  ##########

SEEDVR2_REPO = "Comfy-Org/seedvr2"

# 注意：网上还有一套第三方 CLI 用的 SeedVR2 权重（numz / AInVFX 打包，文件名带
# ema_/mixed_block35 等），那套 ComfyUI 的 UNETLoader 认不出来，会报
# "Could not detect model type"。必须用下面这个 Comfy-Org 仓库的版本。
MODEL_SLOTS += [
    {
        "key": "seedvr2_dit", "folder": "diffusion_models", "repo": SEEDVR2_REPO,
        "optional": True,
        "title": "超分主模型 · SeedVR2（可选）",
        "why": "把出好的片子放大到 2K / 4K。不做超分可以不下。",
        "match": lambda n: n.lower().startswith("seedvr2_") and "vae" not in n.lower(),
        "required_for": ["超分"],
        "candidates": [
            {"file": "diffusion_models/seedvr2_7b_fp8_e4m3fn.safetensors",
             "gb": 8.24, "tag": "推荐",
             "note": "7B。实测只比 3B 慢约 15%（瓶颈在 VAE 平铺不在主模型），"
                     "但皮肤和面部细节明显更自然。人物镜头首选。"},
            {"file": "diffusion_models/seedvr2_7b_sharp_fp8_e4m3fn.safetensors",
             "gb": 8.24, "tag": "纹理向",
             "note": "7B 锐化版。发丝、织物、树皮这类纹理更出彩；"
                     "但人脸偏硬，笑容特写的牙齿边缘不如普通 7B 自然。"},
            {"file": "diffusion_models/seedvr2_3b_fp8_e4m3fn.safetensors",
             "gb": 3.39, "tag": "小显存",
             "note": "3B。快一点、省显存，但脸颊和织物会有一层过锐的伪纹理噪点。"},
            {"file": "diffusion_models/seedvr2_7b_int8_convrot.safetensors",
             "gb": 8.33, "tag": "",
             "note": "int8 量化版，需要较新的 ComfyUI + 支持 int8 convrot 的显卡。"},
            {"file": "diffusion_models/seedvr2_7b_nvfp4.safetensors",
             "gb": 4.76, "tag": "",
             "note": "nvfp4，体积最小；老卡上走模拟算子反而更慢。"},
        ],
    },
    {
        "key": "seedvr2_vae", "folder": "vae", "repo": SEEDVR2_REPO,
        "optional": True,
        "title": "超分 VAE · SeedVR2（可选）",
        "why": "超分专用的编解码器，和上面的超分主模型配套。做超分就必须有。",
        "match": lambda n: "seedvr2" in n.lower() and "vae" in n.lower(),
        "required_for": ["超分"],
        "candidates": [
            {"file": "vae/seedvr2_ema_vae_fp16.safetensors",
             "gb": 0.5, "tag": "唯一档", "note": "官方只发这一个，直接下。"},
        ],
    },
]

##########  Turbo 加速 LoRA —— 可选，装了才能在页面上开「Turbo」  ##########

# 和主模型分档一样：同一槽位多个档位，装任意一个就能用；步数按文件名判（workflow.turbo_steps_for）。
MODEL_SLOTS += [
    {
        "key": "lora_turbo_flf", "folder": "loras", "optional": True,
        "title": "Turbo 加速 LoRA · 文生 / 图生（可选）",
        "why": "少步蒸馏 LoRA，出片步数从 25 降到 6–8 步。首推 Pika H3 Flex 6 步档："
               "4090 实测高清 15 秒竖版整条约 5 分钟，台词逐字准、表情比全量还足，"
               "配稀疏注意力可直接出短视频成片；要大运镜的电影感正片再用全量 25 步。",
        "match": _match_turbo("fl2v", "fl2va"),
        "required_for": ["t2v", "i2v"],
        "candidates": [
            {"file": "loras/pika_h3_flex_fl2va_v1_bf16.safetensors",
             "gb": 1.96, "tag": "推荐 · Pika 6 步",
             "note": "Pika Labs 2026-10-29 开源的 Pika H3 Flex：H3 后训练 + 蒸馏到 6 步 + 奖励反馈精修。"
                     "4090 实测高清 15 秒 9:16 文生：整条 302 秒（纯采样 2 分 37 秒），比官方 8 步快约 1.4 倍、"
                     "比全量 25 步快约 3.8 倍；同 seed 台词逐字正确、笑点动作都演得出。景别偏近、表情夸张、"
                     "色彩饱和，竖屏短视频很合适。采样器自动切 lcm + 官方固定 sigma 表，强度固定 1.0，"
                     "别和别的加速档叠。"},
            {"file": "loras/minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
             "gb": 1.82, "tag": "官方 8 步",
             "note": "官方 Comfy-Org 档，8 步。官方模板默认用它，最稳；同 seed 对比构图更宽、"
                     "运镜更多，但比 Pika 6 步慢约 1.4 倍，画面不更好。"},
            {"file": "loras/MiniMax-H3-FL2VA-Acc-8Step_comfy.safetensors",
             "gb": 1.72, "tag": "0.35+", "repo": KJ_HF,
             "note": "阿里 PAI 的 PDD（并行解码蒸馏）加速器，8 步。**要 ComfyUI ≥ 0.35.0**："
                     "它除了 rank-64 主干 LoRA 还带一个「并行解码头库」，核心从 0.35.0 起"
                     "（PR #15908）原生支持，普通 LoRA 加载器就能跑；旧版本会报张量尺寸不匹配"
                     "（32 vs 1024）。要求 simple 调度 + 8 步 + shift 12/3，正好是本工具默认。"},
            {"file": "loras/minimax_h3_fl2v_turbo_4step_v1.0_768p_comfyui_bf16.safetensors",
             "gb": 1.82, "tag": "更快",
             "note": "官方 4 步档，针对 768p（高清档）训练。再快一倍，但运动和音频的损失更明显。"},
            {"file": "minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors",
             "gb": 1.96, "tag": "上游新档", "repo": LX_HF,
             "note": "LightX2V 上游 2026-08-27 发的 8 步 768p 专训版（官方仓库那个 8 步档没有 768p 后缀）。"
                     "上游没写 changelog，好不好只能实测；先当试稿档用。"},
            {"file": "minimax_h3_fl2v_turbo_4step_v1.2_768p_comfyui_bf16.safetensors",
             "gb": 1.96, "tag": "上游新档", "repo": LX_HF,
             "note": "LightX2V 上游 2026-09-04 发的 4 步 768p 第三版（v1.0 → v1.1 → v1.2），"
                     "官方仓库还停在 v1.0。没有 changelog，实测后再定要不要换。"},
        ],
    },
    {
        "key": "lora_turbo_ref", "folder": "loras", "optional": True,
        "title": "Turbo 加速 LoRA · 参考生（可选）",
        "why": "参考生视频专用的少步 LoRA —— 导演页整条线走的就是参考生，"
               "试分镜时能把一段从九分钟压到三分半。2026-09-11 同 seed 实测：两个 8 步档"
               "已经接近全量 25 步，官方 4 步档快速运动区会糊——试稿也建议用 8 步。",
        "match": _match_turbo("ref2v", "ref2va"),
        "required_for": ["r2v"],
        "candidates": [
            {"file": "minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors",
             "gb": 1.96, "tag": "推荐", "repo": LX_HF,
             "note": "LightX2V 上游（Turbo 的源头）2026-09-03 发的参考生 8 步 v1.0 768p，官方仓库还没转。"
                     "4090 实测高清 5 秒片 3 分 31 秒（全量 25 步 9 分 21 秒），画面接近全量，"
                     "身份还原稳。不挑 ComfyUI 版本。"},
            {"file": "loras/MiniMax-H3-Ref2VA-Acc-8Step_comfy.safetensors",
             "gb": 1.72, "tag": "0.35+", "repo": KJ_HF,
             "note": "阿里 PAI 的 PDD 加速器，8 步。**要 ComfyUI ≥ 0.35.0**（核心 PR #15908 起"
                     "原生支持，普通 LoRA 加载器就能跑；旧版本报张量尺寸不匹配 32 vs 1024）。"
                     "4090 实测 3 分 25 秒，画面与上面那档同一水平，二选一即可。"},
            {"file": "loras/minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16.safetensors",
             "gb": 1.82, "tag": "最快",
             "note": "官方 Comfy-Org 档，4 步，版本号停在 v0.1。4090 实测 2 分 13 秒，"
                     "但快速运动的手和物件会糊成拖影、场景也偏离参考图——只适合纯找构图。"},
            {"file": "loras/pika_h3_flex_ref2va_v1_bf16.safetensors",
             "gb": 1.96, "tag": "Pika 6 步",
             "note": "Pika H3 Flex 的参考生档（最多 9 图 + 3 视频 + 3 音频）：6 步、lcm + 固定 sigma 表，"
                     "工作台自动切采样器。强度固定 1.0，别叠别的加速档。2026-11-02 实测（高清 10 秒 9:16、两张角色参考图）："
                     "185 秒 vs 8 步档 246 秒，两个角色都还原、台词逐字对，同 seed 下 8 步档反而多长出一个杯子。"
                     "只测过这一条、没测参考视频 / 接力 / 配音驱动，所以排在 8 步档后面、导演页默认不挑它；"
                     "单条参考生想更快就在高级里手选。"},
        ],
    },
]

##########  效果 LoRA —— 可选，社区训练的运镜 / 风格 LoRA，和 Turbo 可以叠  ##########


def _match_effect(name: str) -> bool:
    """认 H3 的效果 LoRA：文件名带 h3、又不是 Turbo 加速档。

    loras/ 目录是 ComfyUI 各模型族共用的（千问、FireRed 的 LoRA 也在里面），
    所以必须带 h3 字样才算；Turbo 档另有槽位，这里排除掉。
    """
    low = name.lower().replace("-", "_")
    return ("h3" in low and "regen" not in low      # 重绘超分的 LoRA 另有槽位
            and not _match_turbo("fl2v", "fl2va")(name)
            and not _match_turbo("ref2v", "ref2va")(name))


ORBIT_REPO = "pablodawson/MiniMax-H3-360-Orbit-LoRA"

MODEL_SLOTS += [
    {
        "key": "lora_effect", "folder": "loras", "optional": True,
        "title": "效果 LoRA（可选）",
        "why": "社区训练的运镜 / 效果 LoRA，挂在主模型上改变镜头行为，可与 Turbo 叠加。"
               "每个 LoRA 只认自己训练时的模式和提示词，用法看各自的说明。",
        "match": _match_effect,
        "required_for": ["i2v"],
        "candidates": [
            {"file": "minimax_h3_flf2v_lora_v1.safetensors",
             "gb": 0.16, "tag": "360° 环绕", "repo": ORBIT_REPO,
             "note": "首尾帧放同一张图，人物场景冻住、镜头绕主体转满一圈回到原画面（子弹时间）。"
                     "训练于剪枝 fl2va + 768×768 / 73 帧 / 28 步 / 固定英文提示词；"
                     "只训过以人物为主的方形片，其他题材和画幅作者未测。"},
        ],
    },
]

##########  H3 重绘超分（实验）—— 超分的第二个引擎，不装不影响 SeedVR2  ##########

# 上游 LoRA 是 Diffusers 命名，ComfyUI 认不出；候选档带 convert 的，一键下载完会自动转成
# out 那个文件名、删掉原始文件（regen.py）。ComfyUI 在别的机器上时只能手动下 + 手动转。
MODEL_SLOTS += [
    {
        "key": "regen_lora", "folder": "loras", "repo": regen.REPO, "optional": True,
        "title": "重绘超分 LoRA · Open-H3-Regenerate（可选 · 实验）",
        "why": "超分的第二个引擎：潜空间放大后用 H3 自己重画细节（NVIDIA 的 Open-H3-Regenerate-2K）。"
               "需要它、潜空间放大器和放大器节点三样，外加文生 / 图生主模型（fl2va）。不用可以不装。",
        "match": lambda n: n.split("/")[-1] == regen.LORA_OUT,
        "required_for": ["超分"],
        "candidates": [
            {"file": regen.LORA_SRC, "gb": 12.45, "tag": "唯一档",
             "convert": "regen_lora", "out": regen.LORA_OUT,
             "manual": f"python3 regen.py convert-lora ./h3_dl/{regen.LORA_SRC} "
                       f"<ComfyUI>/models/loras/{regen.LORA_OUT}",
             "note": "精修 + LightX2V Turbo 4 步 v1.2 + LMS Sharp 三合一（FP32，Diffusers 命名）。"
                     "下完自动转成 ComfyUI 命名的 bf16 版（约 8.4 GB，转换约 1 分钟、内存约 2 GB），原始文件随后删除。"
                     "ComfyUI 在别的机器上就在那台机器手动下、手动转（regen.py 只用标准库，单独拷过去就能跑）。"},
        ],
    },
    {
        "key": "regen_sharp", "folder": "loras", "repo": regen.REPO, "optional": True,
        "title": "重绘超分 Sharp 曲线分支（可选 · 实验）",
        "why": "配方里 LMS Sharp 落在 adaln 上的那部分。只能挂在剪枝档主模型（曲线形式）上；"
               "没有它或主模型是全参数档时照样能跑，只是少这一点锐化。",
        "match": lambda n: n.split("/")[-1] == regen.SHARP_OUT,
        "required_for": ["超分"],
        "candidates": [
            {"file": regen.SHARP_SRC, "gb": 1.24, "tag": "唯一档",
             "convert": "regen_sharp", "out": regen.SHARP_OUT,
             "manual": f"python3 regen.py convert-sharp ./h3_dl/{regen.SHARP_SRC} "
                       f"<ComfyUI>/models/loras/{regen.SHARP_OUT}",
             "note": "下完自动改成 ComfyUI 键名（几秒），原始文件随后删除。"},
        ],
    },
    {
        "key": "regen_upscaler", "folder": "latent_upscale_models", "repo": regen.REPO, "optional": True,
        "title": "重绘超分 · 潜空间放大器（可选 · 实验）",
        "why": "把 768p 草稿的 latent 直接放大到 2K（不经过解码再编码），布局、颜色、运动靠它搬过去。"
               "还要装它的 ComfyUI 节点（见「节点与插件」里的潜空间放大器一项）。",
        "match": lambda n: "latent_upscaler" in n.lower() and "h3" in n.lower(),
        "required_for": ["超分"],
        "candidates": [
            {"file": regen.UPSCALER_SRC, "gb": 0.69, "tag": "唯一档",
             "note": "LBH-123-AI 的 3D 卷积放大器 bf16 版（MIT），Open-H3-Regenerate 仓库里转存的那份。"},
        ],
    },
]

##########  ReCaVSR 超分 —— 超分的快引擎，要装它的 ComfyUI 节点，不装不影响 SeedVR2  ##########

# 三个文件都放 models/recavsr/（这个目录类别由节点注册，先装节点、重启 ComfyUI 才有）。
# 原版仓库的文件在根目录，int8 仓库的在 recavsr/ 子目录——一键下载按文件名落盘，两边都对。
MODEL_SLOTS += [
    {
        "key": "recavsr_dit", "folder": recavsr.FOLDER, "repo": recavsr.REPO_OFFICIAL, "optional": True,
        "title": "ReCaVSR 超分主模型（可选）",
        "why": "超分的快引擎：4090 上 10 秒片到 2K 约 1 分钟（SeedVR2 要 9 分钟多），片子再长也不爆内存，"
               "人脸不换人、比 SeedVR2 略软；画面里的字会糊，带文字 / UI 的片子仍用 SeedVR2。"
               "还要装它的节点（见「节点与插件」里的 ReCaVSR 一项）和下面两个小文件。",
        "match": lambda n: n.split("/")[-1].startswith("transformer") and n.endswith(".safetensors"),
        "required_for": ["超分"],
        "candidates": [
            {"file": "recavsr/transformer_int8_convrot.safetensors", "repo": recavsr.REPO_INT8,
             "gb": 6.27, "tag": "推荐",
             "note": "节点作者转的 int8 ConvRot 版：比 bf16 快 1.4–1.8 倍、少约 4 GB 显存，"
                     "画面差别看不出（47–48 dB）。要 RTX 20 系及以上。"},
            {"file": "transformer.safetensors", "gb": 10.6, "tag": "原版",
             "note": "官方原版 bf16。int8 用不了（老卡 / 非 NVIDIA）时用它。"},
        ],
    },
    {
        "key": "recavsr_decoder", "folder": recavsr.FOLDER, "repo": recavsr.REPO_OFFICIAL, "optional": True,
        "title": "ReCaVSR FlashDecoder（可选）",
        "why": "ReCaVSR 自带的流式解码器，和主模型放同一目录。用 ReCaVSR 就必须有。",
        "match": lambda n: n.split("/")[-1] == "flashdecoder.safetensors",
        "required_for": ["超分"],
        "candidates": [
            {"file": "flashdecoder.safetensors", "gb": 0.23, "tag": "唯一档", "note": "官方只发这一个。"},
        ],
    },
    {
        "key": "recavsr_prompt", "folder": recavsr.FOLDER, "repo": recavsr.REPO_OFFICIAL, "optional": True,
        "title": "ReCaVSR 提示嵌入（可选）",
        "why": "预先算好的文本条件（4 MB），和主模型放同一目录。用 ReCaVSR 就必须有。",
        "match": lambda n: n.split("/")[-1] == "prompt.safetensors",
        "required_for": ["超分"],
        "candidates": [
            {"file": "prompt.safetensors", "gb": 0.004, "tag": "唯一档", "note": "官方只发这一个。"},
        ],
    },
]

SLOT_BY_KEY = {s["key"]: s for s in MODEL_SLOTS}


def turbo_slot(mode: str) -> str:
    return "lora_turbo_ref" if mode == "r2v" else "lora_turbo_flf"


def hf_download_cmd(files: list[str], repo: str = HF_REPO) -> str:
    """生成一条 huggingface CLI 下载命令（下到 ComfyUI 的 models 目录）。"""
    inc = " ".join(f'--include "{f}"' for f in files)
    return (f'hf download {repo} {inc} --local-dir "<ComfyUI>/models"')


def direct_url(f: str, repo: str = HF_REPO) -> str:
    return f"https://huggingface.co/{repo}/resolve/main/{f}?download=true"


# ---------- 节点清单 ----------

NODE_REQ = {
    # class_type: 哪些模式需要它（空 = 所有模式）
    "UNETLoader": [], "CLIPLoader": [], "VAELoader": [],
    "RandomNoise": [], "KSamplerSelect": [], "BasicScheduler": [],
    "BasicGuider": [], "SamplerCustomAdvanced": [],
    "VAEDecode": [], "VAEDecodeAudio": [], "CreateVideo": [], "SaveVideo": [],
    "MiniMaxH3ImageToVideo": ["t2v", "i2v"],
    "MiniMaxH3ReferenceToVideo": ["r2v"],
    "LoadImage": ["i2v", "r2v"],
    "LoadVideo": ["r2v"], "GetVideoComponents": ["r2v"], "LoadAudio": ["r2v"],
}

NODE_OPT = {
    "MiniMaxH3SigmaShift": "调双 Sigma 调度（抑制运动崩坏）。没有就用模型内置默认，照样出片。",
    "PathchSageAttentionKJ": "SageAttention 加速，4090 实测省 36–39% 时间，装了就该开着。"
                             "没有就把加速开关关掉，不影响出片。",
    "BlockSparseAttention": "稀疏注意力加速（ComfyUI 0.35 起核心自带），训练无关、全量正片也能开：4090 实测"
                            "高清 25 步 9 分 21 秒 → 5 分 02 秒（1.86 倍）、画面无损，高清 + 参考视频也不崩。"
                            "旧版 ComfyUI 没有，升级即得。",
    "MiniMaxH3AddGuide": "配音驱动（ComfyUI 0.33 起核心自带）：给一段配音，模型照它对口型、配画面，"
                         "锁音色最稳的一条路。旧版 ComfyUI 没有，升级即得。",
    "MiniMaxH3MotionContext": "片段接力：导演页把超过 15 秒的长镜头拆成几段无缝接上（接缝看不出剪）。"
                              "没装也能出片，段与段之间是硬切。",
    recavsr.NODE: "ReCaVSR 视频超分节点：超分里「ReCaVSR」引擎要用（10 秒片到 2K 约 1 分钟）。"
                  "不用这个引擎可以不装，SeedVR2 超分不受影响。",
    regen.UPSCALER_NODE: "H3 潜空间放大器节点：超分里「H3 重绘（实验）」引擎要用。"
                         "不用这个引擎可以不装，SeedVR2 超分不受影响。",
}

# 缺节点时给什么修复指引
FIX_BY_SRC = {
    wfmod.CORE: {
        "who": "ComfyUI 核心",
        "fix": "升级 ComfyUI 到最新版（该节点属于核心，正常不会缺）。",
    },
    wfmod.H3: {
        "who": "ComfyUI 核心 · MiniMax H3 扩展",
        "fix": "这是 ComfyUI 自带的 comfy_extras/nodes_minimax_h3.py，缺失说明版本太老。"
               "桌面版点「更新」，源码版在 ComfyUI 目录执行：git pull && pip install -r requirements.txt，然后重启。",
    },
    wfmod.KJ: {
        "who": "第三方插件 ComfyUI-KJNodes",
        "fix": f"进 ComfyUI/custom_nodes 执行：git clone {KJ_REPO} "
               f"&& cd ComfyUI-KJNodes && pip install -r requirements.txt；"
               f"加速还需额外 pip install sageattention（装不上就别开加速开关）。重启 ComfyUI 生效。",
    },
    wfmod.MC: {
        "who": "第三方插件 ComfyUI-H3-Motion-Context",
        "fix": f"进 ComfyUI/custom_nodes 执行：git clone {MC_REPO}，"
               f"然后重启 ComfyUI 即可（不需要 pip 装任何依赖）。"
               f"注意：若 ComfyUI 是用 --base-directory 参数启动的，"
               f"要装进那个 base 目录下的 custom_nodes/，装错位置节点不会出现。",
    },
    wfmod.RC: {
        "who": "第三方插件 ComfyUI-ReCaVSR",
        "fix": f"要 ComfyUI ≥ {recavsr.MIN_COMFY}。进 ComfyUI/custom_nodes 执行：git clone {recavsr.NODE_REPO}"
               f" && pip install -r ComfyUI-ReCaVSR/requirements.txt（triton + opencv，装不上也能跑、只是慢），"
               f"然后重启 ComfyUI。模型放 models/recavsr/，在下面「模型文件」里一键下载。",
    },
    wfmod.LU: {
        "who": "第三方插件 Comfyui_Minimax_h3_latent_Upscaler",
        "fix": f"进 ComfyUI/custom_nodes 执行：git clone {regen.UPSCALER_NODE_REPO}，"
               f"然后重启 ComfyUI（不需要 pip 装依赖）。权重放 models/latent_upscale_models/，"
               f"在下面「模型文件」里一键下载。",
    },
}


# ---------- 自检 ----------


def _item(name, status, detail="", fix="", extra=None):
    d = {"name": name, "status": status, "detail": detail, "fix": fix}
    if extra:
        d.update(extra)
    return d


# 连不上时挨个试的本机端口：源码版默认 8188，桌面版常见 8000
PROBE_PORTS = [8188, 8000, 8189, 8888, 7860]


def probe(timeout: float = 1.5) -> list[dict]:
    """本机扫一圈，找正在跑的 ComfyUI。

    只扫 127.0.0.1：跨机器的地址得用户自己填，扫网段既慢又容易
    被安全软件当成端口扫描。五个端口并发试，总共就一两秒。
    """
    found: list[dict] = []
    lock = threading.Lock()

    def one(port: int) -> None:
        url = f"http://127.0.0.1:{port}"
        try:
            with urllib.request.urlopen(f"{url}/system_stats", timeout=timeout) as r:
                data = json.loads(r.read().decode("utf-8", "replace"))
        except Exception:  # noqa: BLE001  没开/不是 HTTP/超时，都算没找到
            return
        sysinfo = (data or {}).get("system") or {}
        if not sysinfo.get("comfyui_version"):
            return  # 端口是开着，但对面不是 ComfyUI
        dev = (data.get("devices") or [{}])[0]
        with lock:
            found.append({"url": url,
                          "version": sysinfo.get("comfyui_version", "?"),
                          "device": dev.get("name", "")})

    threads = [threading.Thread(target=one, args=(p,), daemon=True)
               for p in PROBE_PORTS]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout + 0.5)
    return sorted(found,
                  key=lambda d: PROBE_PORTS.index(int(d["url"].rsplit(":", 1)[1])))



def check(client) -> dict:
    """跑一遍完整自检。client 是 comfy_api.ComfyClient。"""
    report = {"ok": False, "connected": False, "error": "",
              "system": {}, "sections": [], "models": {}, "installed_packs": [],
              "suggest": []}

    try:
        stats = client.get_json("/system_stats")
    except Exception as e:  # noqa: BLE001  连不上是最常见的情况，要说人话
        report["error"] = str(e)
        report["blocking_count"] = 1
        # 连不上最常见的原因就是端口填错，所以顺手在本机扫一圈再下结论
        report["suggest"] = probe()
        if report["suggest"]:
            hit = "、".join(f"{c['url']}（{c['version']}）" for c in report["suggest"])
            report["headline"] = (
                f"当前地址连不上，但本机 {hit} 上有正在跑的 ComfyUI"
                " —— 点上方红条里的按钮切过去就行。")
            fix = (f"地址填错了而已：点红条里的「切到 {report['suggest'][0]['url']}」，"
                   "或者自己在右上角改。")
        else:
            report["headline"] = ("还没连上 ComfyUI —— 先在右上角把地址填对再点「连接」，"
                                  "其余检查连上之后才能做。")
            fix = ("① 确认 ComfyUI 已经启动；② 核对右上角地址栏里的端口"
                   "（桌面版常见 8000，源码版默认 8188）；"
                   "③ 若 ComfyUI 在另一台机器上，启动时要加 --listen 参数，"
                   "并把地址改成那台机器的 IP。")
        report["sections"] = [{
            "key": "conn", "title": "连接 ComfyUI",
            "items": [_item("连不上 ComfyUI", MISSING, str(e), fix)],
        }]
        return report

    report["connected"] = True
    sysinfo = stats.get("system", {}) or {}
    global COMFY_VERSION
    COMFY_VERSION = str(sysinfo.get("comfyui_version") or "")
    dev = (stats.get("devices") or [{}])[0]
    report["system"] = {
        "comfyui_version": sysinfo.get("comfyui_version", "?"),
        "os": sysinfo.get("os", "?"),
        "python": sysinfo.get("python_version", "").split()[0] if sysinfo.get("python_version") else "",
        "device": dev.get("name", "?"),
        "vram_total": dev.get("vram_total", 0),
        "vram_free": dev.get("vram_free", 0),
        "ram_total": sysinfo.get("ram_total", 0),
    }

    # ---- ① ComfyUI 本体 ----
    vram_gb = (dev.get("vram_total") or 0) / 1e9
    ram_gb = (sysinfo.get("ram_total") or 0) / 1e9
    comfy_items = [
        _item(f"ComfyUI {report['system']['comfyui_version']}", OK,
              f"{report['system']['os']}｜{dev.get('name', '?')}"),
    ]
    if vram_gb:
        if vram_gb >= 23:
            comfy_items.append(_item(f"显存 {vram_gb:.0f} GB", OK, "满足 H3 运行要求"))
        elif vram_gb >= 15:
            comfy_items.append(_item(f"显存 {vram_gb:.0f} GB", WARN,
                                     "H3 是 20GB+ 的大模型，这个显存要靠内存 offload，会慢很多",
                                     "建议：主模型选剪枝档，画质选「标准（快）」，时长压到 5 秒内。"))
        else:
            comfy_items.append(_item(f"显存 {vram_gb:.0f} GB", MISSING,
                                     "显存偏小，H3 大概率跑不动",
                                     "H3 官方建议 24GB 及以上显存。"))
    if ram_gb and ram_gb < 31:
        comfy_items.append(_item(f"内存 {ram_gb:.0f} GB", WARN,
                                 "H3 权重要在内存与显存间来回搬，内存小容易卡死或爆",
                                 "建议内存 ≥ 32GB，并把系统虚拟内存调大。"))
    report["sections"].append({"key": "comfyui", "title": "ComfyUI 本体", "items": comfy_items})

    # ---- ② 节点 ----
    try:
        objs = client.object_info()
    except Exception as e:  # noqa: BLE001
        report["sections"].append({"key": "nodes", "title": "节点与插件", "items": [
            _item("读不到节点清单", MISSING, str(e), "确认 ComfyUI 正常启动、没有报错退出。")]})
        objs = {}

    packs = sorted({m.split(".", 1)[1] for m in
                    (str(v.get("python_module", "")) for v in objs.values())
                    if m.startswith("custom_nodes.")})
    report["installed_packs"] = packs

    node_items = []
    for ct, modes in NODE_REQ.items():
        info = wfmod.node_info(ct)
        fix = FIX_BY_SRC.get(info["src"], FIX_BY_SRC[wfmod.CORE])
        scope = "所有玩法" if not modes else " / ".join(
            wfmod.MODES[m]["label"] for m in modes)
        if ct in objs:
            node_items.append(_item(
                f"{info['cn']}（{ct}）", OK,
                f"{fix['who']}｜用于 {scope}",
                extra={"src": info["src"]}))
        else:
            node_items.append(_item(
                f"{info['cn']}（{ct}）", MISSING,
                f"缺失 · 来自 {fix['who']}｜{scope} 会跑不起来",
                fix["fix"], extra={"src": info["src"]}))
    for ct, why in NODE_OPT.items():
        info = wfmod.node_info(ct)
        fix = FIX_BY_SRC.get(info["src"], FIX_BY_SRC[wfmod.CORE])
        if ct in objs:
            node_items.append(_item(f"{info['cn']}（{ct}）", OK,
                                    f"可选 · 已就绪｜{why}", extra={"src": info["src"]}))
        else:
            node_items.append(_item(f"{info['cn']}（{ct}）", OPT,
                                    f"可选 · 未安装｜{why}", fix["fix"],
                                    extra={"src": info["src"]}))
    # 文本编码器 type 是否支持 minimax（老版本核心没有这个选项）
    clip_types = []
    try:
        clip_types = objs.get("CLIPLoader", {}).get("input", {}).get(
            "required", {}).get("type", [[]])[0] or []
    except Exception:  # noqa: BLE001
        pass
    if clip_types:
        if "minimax" in clip_types:
            node_items.append(_item("文本编码器支持 minimax 类型", OK,
                                    "CLIPLoader 的 type 下拉里有 minimax"))
        else:
            node_items.append(_item("文本编码器不支持 minimax 类型", MISSING,
                                    "CLIPLoader 的 type 下拉里没有 minimax，核心版本太老",
                                    FIX_BY_SRC[wfmod.H3]["fix"]))
    report["sections"].append({"key": "nodes", "title": "节点与插件", "items": node_items})

    # ---- ③ 模型文件 ----
    folders = {}
    for slot in MODEL_SLOTS:
        f = slot["folder"]
        if f not in folders:
            folders[f] = client.list_models(f)

    model_items, found = [], {}
    for slot in MODEL_SLOTS:
        have = [n for n in folders.get(slot["folder"], []) if slot["match"](n)]
        found[slot["key"]] = have
        # 超分档位的 required_for 用的是 MODES 之外的键（如 upscale），容错取原名
        modes = " / ".join(wfmod.MODES[m]["label"] if m in wfmod.MODES else m
                           for m in slot["required_for"])
        repo = slot.get("repo", HF_REPO)
        # 已装的也把「还没装的档位」列出来：想从 3B 换成 7B 之类，直接点一键下载
        installed = {n.split("/")[-1] for n in have}
        rest = [c for c in slot["candidates"]
                if c["file"].split("/")[-1] not in installed]
        if have:
            model_items.append(_item(
                slot["title"], OK,
                f"已装 {len(have)} 个档位：{'、'.join(have)}",
                extra={"slot": slot["key"], "folder": slot["folder"], "files": have,
                       "repo": repo,
                       "candidates": [dict(c, url=direct_url(c["file"],
                                                             c.get("repo") or repo))
                                      for c in rest]}))
        else:
            first = slot["candidates"][0]
            cmd = hf_download_cmd([first["file"]], first.get("repo") or repo)
            if first["file"].split("/")[0] != slot["folder"]:
                # 仓库里的目录名和 ComfyUI 的 models 子目录对不上（如 lora/ vs loras/），
                # 直接 --local-dir models 会落错地方：先下到别处，再放进去或转换
                cmd = (f'hf download {first.get("repo") or repo} {first["file"]} --local-dir ./h3_dl\n'
                       + (f"然后转换：{first['manual']}" if first.get("manual") else
                          f"然后把 ./h3_dl/{first['file']} 挪到 ComfyUI/models/{slot['folder']}/"))
            status = OPT if slot.get("optional") else MISSING
            model_items.append(_item(
                slot["title"], status,
                f"{slot['folder']}/ 下没找到｜{slot['why']}（{modes} 需要）",
                f"从下面挑一档下载，放到 ComfyUI/models/{slot['folder']}/ 目录：\n{cmd}",
                extra={"slot": slot["key"], "folder": slot["folder"], "files": [],
                       "repo": repo,
                       "candidates": [dict(c, url=direct_url(c["file"],
                                                             c.get("repo") or repo))
                                      for c in slot["candidates"]]}))
    report["models"] = found
    report["sections"].append({"key": "models", "title": "模型文件", "items": model_items})

    # ---- ④ 本机工具（只影响参考视频预处理） ----
    ff = shutil.which("ffmpeg")
    report["sections"].append({"key": "local", "title": "本机工具（可选）", "items": [
        _item("ffmpeg", OK if ff else OPT,
              (f"已安装：{ff}" if ff else
               "未安装。只有「参考生视频」用到参考视频时才需要它，用来把素材转成 24fps / ≤15s。"),
              "" if ff else "macOS：brew install ffmpeg｜Windows：winget install Gyan.FFmpeg"),
    ]})

    blocking = [it for sec in report["sections"] for it in sec["items"]
                if it["status"] == MISSING]
    report["ok"] = not blocking
    report["blocking_count"] = len(blocking)
    report["headline"] = _headline(report, blocking, objs, found)
    return report


def _headline(report: dict, blocking: list, objs: dict, found: dict) -> str:
    """一句话说清「现在最该干什么」。

    版本太老会一次性带出十几条缺失，逐条读没意义 —— 直接点出根因。
    """
    if not blocking:
        return "环境齐全，去「生成」页写提示词就能出片。"
    node_missing = [it for it in blocking if it.get("src")]
    if objs and any(it.get("src") == wfmod.H3 for it in node_missing):
        return (f"根因只有一个：ComfyUI 版本太老，没有 MiniMax H3 节点。"
                f"升级到最新版并重启，下面 {len(node_missing)} 条节点缺失会一起消失。")
    if node_missing:
        return (f"{len(node_missing)} 个必需节点缺失，先按下面的指引把 ComfyUI 和插件补齐。")
    need_gb = 0.0
    need_n = 0
    for slot in MODEL_SLOTS:
        if found.get(slot["key"]):
            continue
        # 只统计「所有玩法都要」的槽位，参考生的权重按需再下
        if len(slot["required_for"]) == 3:
            need_gb += slot["candidates"][0]["gb"]
            need_n += 1
    if need_n:
        return (f"节点都在，还差模型文件：最少再下 {need_n} 个文件、约 {need_gb:.0f} GB "
                f"（文生/图生还要额外一个主模型）。下面每一档都有命令可以直接复制。")
    return "按下面的红色条目逐项处理即可。"


def pick_models(found: dict, mode: str, prefer: dict | None = None,
                turbo: bool = False, effect: str = "") -> dict:
    """按模式挑一组可用的模型文件名。prefer 是用户在界面上选的，优先用它。

    turbo=True 时多挑一个加速 LoRA（fl2v / ref2v 两个槽位按模式二选一）；
    没装就直接报错而不是静默退回全步数 —— 用户点了「快」却按慢的跑，比报错更糟。
    effect 是点名要挂的效果 LoRA 文件名，查到就放进 out["effect_lora"]。
    """
    prefer = prefer or {}
    fell_back: list[tuple[str, str]] = []
    slot_unet = "unet_ref" if mode == "r2v" else "unet_flf"
    need = [("unet", slot_unet), ("clip", "clip"),
            ("vae_video", "vae_video"), ("vae_audio", "vae_audio")]
    if turbo:
        need.append(("lora", turbo_slot(mode)))
    out = {}
    for key, name in need:
        have = found.get(name) or []
        want = prefer.get(key)
        if want and want in have:
            if key == "lora" and (why := incompatible_reason(want)):
                raise RuntimeError(f"「{want}」用不了：{why}")
            out[key] = want
            continue
        if not have:
            slot = SLOT_BY_KEY[name]
            tail = ("（约 1.8 GB，一键下载很快）" if key == "lora" else "")
            raise RuntimeError(
                f"缺少「{slot['title']}」：ComfyUI 的 models/{slot['folder']}/ 里"
                f"没有对应文件{tail}。去「环境自检」页按提示下载"
                + ("，或把 Turbo 关掉照常出片。" if key == "lora" else "。"))
        if want:
            # 选了但 ComfyUI 上没有：静默换一档跑，用户会拿着不是自己选的结果找原因
            fell_back.append((key, want))
        # 没指定就挑推荐档：候选表里越靠前越推荐
        order = [c["file"].split("/")[-1] for c in SLOT_BY_KEY[name]["candidates"]]
        have_sorted = sorted(have, key=lambda n: (
            order.index(n.split("/")[-1]) if n.split("/")[-1] in order else 99))
        if key == "lora":
            usable = [n for n in have_sorted if not incompatible_reason(n)]
            if not usable:
                raise RuntimeError(
                    f"ComfyUI 上的加速 LoRA 都跑不了：{incompatible_reason(have_sorted[0])}")
            have_sorted = usable
        out[key] = have_sorted[0]
    if effect:
        # 效果 LoRA 是用户点名要的，找不到就报错：静默不挂等于出一条普通片
        have = found.get("lora_effect") or []
        hit = [n for n in have if n == effect or n.split("/")[-1] == effect.split("/")[-1]]
        if not hit:
            raise RuntimeError(f"效果 LoRA「{effect}」在 ComfyUI 的 models/loras/ 里找不到"
                               f"（已装：{'、'.join(have) or '无'}）。去「环境自检」页下载。")
        out["effect_lora"] = hit[0]
    out["_fallbacks"] = fell_back      # 调用方拿去提醒用户，下划线开头不当模型名用
    return out


def pop_fallbacks(models: dict) -> list[str]:
    """取出并清掉 pick_models 塞的回退记录，返回给用户看的中文提醒。"""
    return [f"⚠ 你选的 {k} = {v} 在 ComfyUI 上找不到，改用了 {models.get(k)}"
            for k, v in (models.pop("_fallbacks", None) or [])]
