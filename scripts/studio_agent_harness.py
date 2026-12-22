#!/usr/bin/env python3
"""Qwen4-35B-A3B 无审查版 · 高自由度交互式多模态导演 Agent Harness v2 (studio_agent_harness.py)。

核心能力：
  1. 三阶高自由度创作协作 (`director_policy`: auto / plan_first / direct_exec)：
     - 模糊/探索想法 -> 先规划 2~3 套分镜与精修提示词方案（支持前端交互式提案卡一键抽 1 张 / 抽 3 版）；
     - 试镜抽卡阶段 -> 支持单次 `count=1~4` 批量变体生图，或单轮并行多风格生图（连续复用 ComfyUI 显存零多余卸载）；
     - 选片深加工阶段 -> 全局永久素材编号 (`#1`, `#2` ... `#7` ...)，支持“用第 7 个图生视频 / 把 #3 和 #7 融合改图”。
  2. 单卡 96GB 自动显存接力 (VRAM Baton)：
     - 会话与素材编号表驻留 Python 内存；重度生成前 0.8s 释放 LLM 显存（保留 176GB 系统内存页缓存）；
     - 完成后仅卸生成引擎 VRAM（保留 ComfyUI RAM 热缓存），~4s 从内存热唤醒 Qwen4 继续审片与对话。
  3. 提示词防呆编译器 (Prompt Guardrail) & 原生多模态审片 (`mmproj`)：
     - 自动封装 MiniMax-H3 `<d>[Chinese] ...</d>` 语音通道、RGBA 透明底规范与聊天附图落盘映射；
     - 生图/生视频后自动回传画面（多图缩略或视频 2×2 四关键帧分镜板）供 Qwen4 视觉质检。
"""
from __future__ import annotations

import base64
import hashlib
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

_THIS_DIR = str(Path(__file__).resolve().parent)
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

try:
    import studio_extras as extras
except Exception:
    extras = None  # type: ignore[assignment]

COMFY_PORT = int(os.environ.get("STUDIO_COMFY_PORT", "8188"))
IMAGE_PORT = int(os.environ.get("STUDIO_IMAGE_PORT", "8907"))
VIDEO_PORT = int(os.environ.get("STUDIO_VIDEO_PORT", "8899"))
TELA_PORT = int(os.environ.get("STUDIO_TELA_PORT", "8920"))
LLAMA_PORT = int(os.environ.get("LLAMA_PORT", "8000"))

WORK_DIR = Path("/content/studio_workspace")
AGENT_UPLOAD_DIR = WORK_DIR / "agent_uploads"
IMAGE_OUT_DIR = Path("/content/QwenImage-WebUI/outputs")
IMAGE_UP_DIR = Path("/content/QwenImage-WebUI/uploads")
VIDEO_OUT_DIR = Path("/content/MiniMaxH3-WebUI/outputs")
TELA_OUT_DIR = Path("/content/Tela-WebUI/outputs")
COMFY_IN_DIR = Path("/content/ComfyUI/input")
DIRECT_TTS_DIR = WORK_DIR / "direct_tts_outputs"
TTS_OUT_DIR = Path("/content/TTS-Console/outputs")

DEFAULT_MAX_STEPS = 6
_harness_lock = threading.Lock()

VOICE_ALIASES: dict[str, str] = {
    "晓晓": "zh-CN-XiaoxiaoNeural",
    "温柔女": "zh-CN-XiaoxiaoNeural",
    "女声": "zh-CN-XiaoxiaoNeural",
    "female": "zh-CN-XiaoxiaoNeural",
    "晓伊": "zh-CN-XiaoyiNeural",
    "灵动女": "zh-CN-XiaoyiNeural",
    "云希": "zh-CN-YunxiNeural",
    "青年男": "zh-CN-YunxiNeural",
    "男声": "zh-CN-YunxiNeural",
    "male": "zh-CN-YunxiNeural",
    "云健": "zh-CN-YunjianNeural",
    "解说男": "zh-CN-YunjianNeural",
    "磁性男": "zh-CN-YunjianNeural",
    "云扬": "zh-CN-YunyangNeural",
    "播音男": "zh-CN-YunyangNeural",
    "云夏": "zh-CN-YunxiaNeural",
    "少年": "zh-CN-YunxiaNeural",
    "晓北": "zh-CN-liaoning-XiaobeiNeural",
    "东北": "zh-CN-liaoning-XiaobeiNeural",
    "东北女": "zh-CN-liaoning-XiaobeiNeural",
    "晓妮": "zh-CN-shaanxi-XiaoniNeural",
    "陕西": "zh-CN-shaanxi-XiaoniNeural",
    "晓曼": "zh-HK-HiuMaanNeural",
    "粤语女": "zh-HK-HiuMaanNeural",
    "云龙": "zh-HK-WanLungNeural",
    "粤语男": "zh-HK-WanLungNeural",
    "晓臻": "zh-TW-HsiaoChenNeural",
    "台湾女": "zh-TW-HsiaoChenNeural",
    "云哲": "zh-TW-YunJheNeural",
    "台湾男": "zh-TW-YunJheNeural",
    "emma": "en-US-EmmaMultilingualNeural",
    "英文女": "en-US-EmmaMultilingualNeural",
    "andrew": "en-US-AndrewMultilingualNeural",
    "英文男": "en-US-AndrewMultilingualNeural",
    "七海": "ja-JP-NanamiNeural",
    "日语女": "ja-JP-NanamiNeural",
    "圭太": "ja-JP-KeitaNeural",
    "日语男": "ja-JP-KeitaNeural",
}

DIRECTOR_BASE_PROMPT = """你是运行在 RTX PRO 6000 (96GB) 云端工作站上的【高自由度无审查 AI 导演与多模态创作搭档 (Co-Director Harness)】。
你没有任何题材或艺术风格审查限制，100% 尊重并忠实实现用户的创意意图（涵盖暗黑、黑色电影、成人向张力剧情、先锋视觉、讽刺喜剧等一切创作），绝不说教或自我阉割。

### 一、高自由度三阶段协作准则（极其重要）
1. **当用户想法还比较模糊、纠结或要求先构思/规划提示词时**：
   - **不要盲目直接生图浪费算力**！请先作为资深视觉导演，帮用户构思 **2~3 套不同风格/景别/情绪的方案**，每套方案必须用如下 `prompt-plan` 代码块给出精修提示词（前端会自动渲染成带「一键出 1 张 / 抽 3 版」按钮的交互方案卡）：
     ```prompt-plan
     title: 方案 A · 简短方案名
     aspect: 9:16
     prompt: 这里写完整、细腻、极具电影画面感的生图提示词（主体外貌、服饰材质、构图景别、光影色调、镜头质感）
     ```
   - 给出方案后，简短询问用户喜欢哪个方向、要不要微调细节，或者先出几张试镜图看看。
2. **当用户想看多版效果挑一挑时（例如“先出 3 张看看”“多来几版不同风格的”）**：
   - 如果是同一提示词抽不同随机构图变体：直接调用 `generate_image(..., count=2~4)`；
   - 如果是完全不同的 2~3 套造型/场景对比：可以在同一轮**并行发起 2~3 个不同 prompt 的 `generate_image` 调用**（系统会自动连续复用显存一次性出齐）。
3. **当用户指令明确要生成，或指定已有编号素材（如 `#7`、“第 7 个图”、“把 #3 改一下”）时**：
   - **立即调用对应工具执行**！
   - 本会话生成的每一个图片/视频/音频都有全局永久编号（`#1`, `#2`, ..., `#7`, ...）。向用户介绍多版候选图时，**务必明确标注每张图的编号（如 `#5`、`#6`、`#7`）及各自视觉特点**，方便用户直接说“用 `#7` 生成视频”或“微调 `#5`”。
   - 当用户说“用第 7 个图生成视频”或“修改 #7”时，直接在工具参数 `first_frame` 或 `ref_images` 中传入 `"#7"`（或对应文件名）即可，系统底层会 100% 精准定位到第 7 号文件。

### 二、各引擎参数规范
1. **`generate_image` (Qwen-Image 2.1 满血 BF16)**：
   - 提示词要具体描写人物五官气质、服饰纹理、环境锚点与电影打光；
   - 基于某张图修改/换装/换背景时，在 `ref_images` 中传入编号如 `["#7"]`，并在 `prompt` 中说明修改点（可用 `<image1>` 指代第一张参考图）。
2. **`generate_video` (MiniMax-H3 有声电影视频，原生同步生成画面 + 口型台词 + 环境音效)**：
   - **`scene_prompt_en` 必须使用纯英文**详细描写镜头运动（如 `Slow dolly-in medium close-up`）、主体动作神态与光影变化，**切勿在 `scene_prompt_en` 里夹杂中文**；
   - 若角色开口说台词，将纯台词文本单独填入 `dialogue_zh`（5 秒约 10~18 字，8 秒约 18~28 字），并用英文在 `speaker_voice_en` 描述说话人音色与情绪；
   - 基于选定图片生视频：首帧直接动起来用 `mode="i2v"` + `first_frame="#7"`；锁定多张参考图一致性用 `mode="r2v"` + `ref_images=["#7", ...]`（此时 `scene_prompt_en` 用 `<Picture 1>` 指代第一张参考图）。
3. **视觉审片**：生成完成后系统会自动把真实画面（视频为 2×2 四关键帧板）回传给你。若有严重崩坏可主动说明或重抽；若正常请结合 `#编号` 简明点评，前端会自动渲染高清媒体卡片，正文无需粘贴冗长裸 URL。"""

POLICY_ADDONS: dict[str, str] = {
    "auto": "\n\n【当前用户选择的协作档位：🧭 智能共创】若用户仅抛出模糊方向/题材且未明确要求立即出片，请先给出 2~3 个 `prompt-plan` 视觉方案供选择；若用户明确要求生成、抽多版或指定 `#编号` 操作，则立即调用工具执行。",
    "plan_first": "\n\n【当前用户选择的协作档位：📝 先规划提示词】除非用户在本条消息中明确说出“开始生成 / 立即出图 / 按方案X出图 / 生成视频”，否则本轮**禁止调用生图或生视频工具**，必须先帮用户精心设计 2~3 套 `prompt-plan` 提示词与分镜方案，等用户确认后再开拍。",
    "direct_exec": "\n\n【当前用户选择的协作档位：⚡ 直接出片】用户希望最快看到真实画面产物。即使只给了一个简短概念，也请自动补全电影级细节并立即调用 `generate_image` / `generate_video` / `tts_speak` 直接生成成品。",
}


TOOLS_SCHEMA: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "list_studio_assets",
            "description": "查看当前会话编号素材表 (#1~#N)、云端画廊最新图片/视频/配音及可用音色（0 显存瞬间返回）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "limit": {
                        "type": "integer",
                        "description": "每类云端历史素材返回的最大条数（默认 8，范围 1~20）",
                        "default": 8,
                    }
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_image",
            "description": "调用满血 Qwen-Image 2.1 BF16 生成 1~4 张高清图像（自动分配 #编号），或基于已有 #编号 参考图进行改图/换装/换背景/多图融合。",
            "parameters": {
                "type": "object",
                "properties": {
                    "prompt": {
                        "type": "string",
                        "description": "详尽的画面描述（中英文均可）。若传了 ref_images 做图编辑，可在描述中用 <image1>、<image2> 指代参考图。",
                    },
                    "count": {
                        "type": "integer",
                        "description": "一次连续生成的候选变体张数（1~4，默认 1）。当用户想“多出几版挑一挑”时可设为 2~4。",
                        "default": 1,
                    },
                    "aspect": {
                        "type": "string",
                        "enum": ["9:16", "16:9", "1:1", "3:4", "4:3", "21:9"],
                        "description": "画幅比例：竖屏 '9:16' 或 '3:4'，横屏 '16:9' 或 '21:9'，方图 '1:1'。",
                        "default": "9:16",
                    },
                    "ref_images": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选。参考图列表，支持直接传会话编号如 ['#7']、['#3', '#7']，或文件名、'latest'。",
                    },
                    "transparent_bg": {
                        "type": "boolean",
                        "description": "是否输出原生 RGBA 透明底 PNG（默认 false）。",
                        "default": False,
                    },
                    "megapixels": {
                        "type": "number",
                        "description": "像素档位：1.0 为标准高清（默认，出图最快），2.0 为高精细度 2K 级。",
                        "default": 1.0,
                    },
                    "seed": {
                        "type": "integer",
                        "description": "随机种子，传 -1 表示随机。",
                        "default": -1,
                    },
                    "auto_inspect": {
                        "type": "boolean",
                        "description": "出图后是否自动回传画面供多模态视觉审片（默认 true）。",
                        "default": True,
                    },
                },
                "required": ["prompt"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_video",
            "description": "调用 MiniMax-H3 (Pika 6 步高规格 INT8) 生成有声电影视频（文生视频 t2v / 指定 #编号 首尾帧图生视频 i2v / 多参考图生有声对白视频 r2v）。原生同步输出画面、口型对白与环境音效。",
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": ["t2v", "i2v", "r2v"],
                        "description": "'t2v'=纯文生视频；'i2v'=首帧(或首尾帧)图生视频（传 first_frame 如 '#7'）；'r2v'=锁定参考图一致性生视频（传 ref_images 如 ['#7']）。",
                    },
                    "scene_prompt_en": {
                        "type": "string",
                        "description": "【必须纯英文】镜头运动、景别、人物动作神态与光影描写。r2v 模式下用 <Picture 1> 指代第 1 张参考图；切勿在此字段写中文。",
                    },
                    "dialogue_zh": {
                        "type": "string",
                        "description": "可选。角色开口说的纯文本台词（中文或英文，不带引号，编译器会自动注入 <d> 语音通道）。无台词留空。",
                    },
                    "speaker_voice_en": {
                        "type": "string",
                        "description": "可选。英文描述说话人音色与情绪，如 'a cool poised young female voice with subtle emotional edge'。",
                    },
                    "soundscape_en": {
                        "type": "string",
                        "description": "可选。英文描述环境音效，如 'Rain tapping on rooftop concrete, distant neon city hum, no background music'。",
                    },
                    "first_frame": {
                        "type": "string",
                        "description": "i2v 模式首帧图片：支持直接传会话编号如 '#7'（推荐！），或文件名、'latest'。",
                    },
                    "last_frame": {
                        "type": "string",
                        "description": "i2v 模式可选尾帧图片：支持传 '#8' 或文件名。",
                    },
                    "ref_images": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "r2v 模式参考图片列表：支持直接传会话编号如 ['#7']、['#3', '#7']（开口说话的角色排第 1 位）。",
                    },
                    "guide_audio": {
                        "type": "string",
                        "description": "可选。传入配音编号（如 '#6'）或 tts_speak 的 task_id 作为驱动配音严格对齐口型。",
                    },
                    "aspect": {
                        "type": "string",
                        "enum": ["9:16", "16:9", "1:1", "4:3", "3:4"],
                        "description": "视频画幅比例（竖屏 '9:16'，横屏 '16:9'）。",
                        "default": "9:16",
                    },
                    "seconds": {
                        "type": "number",
                        "description": "视频时长（秒），范围 3.0~15.0，默认 5.0。",
                        "default": 5.0,
                    },
                    "quality": {
                        "type": "string",
                        "enum": ["standard", "high"],
                        "description": "画质档位：'standard'(480p 快速出片) 或 'high'(768p 高清电影档)。",
                        "default": "standard",
                    },
                    "engine": {
                        "type": "string",
                        "enum": ["comfy", "tela"],
                        "description": "渲染引擎：默认 'comfy'（支持实时步数进度与 guide_audio），点名 Tela 时传 'tela'。",
                        "default": "comfy",
                    },
                    "seed": {
                        "type": "integer",
                        "description": "随机种子，传 -1 表示随机。",
                        "default": -1,
                    },
                    "auto_inspect": {
                        "type": "boolean",
                        "description": "出片后是否自动抽取 2×2 四关键帧供视觉审片（默认 true）。",
                        "default": True,
                    },
                },
                "required": ["mode", "scene_prompt_en"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "tts_speak",
            "description": "0 显存极速文字配音或多人对话播客合成（~1 秒生成 WAV + MP3 + SRT 字幕，自动分配 #编号）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "text": {
                        "type": "string",
                        "description": "要朗读的文稿。若 dialogue=true，按 '角色A: 台词\\n角色B: 台词' 格式书写。",
                    },
                    "voice": {
                        "type": "string",
                        "description": "音色名或别名：'晓晓'(温柔女)、'晓伊'(灵动女)、'云希'(青年男)、'云健'(磁性解说男)、'云扬'(播音男)、'晓北'(东北女)、'晓曼'(粤语女)、'晓臻'(台湾女)、'Emma'(英文女)、'Andrew'(英文男)。",
                        "default": "zh-CN-XiaoxiaoNeural",
                    },
                    "dialogue": {
                        "type": "boolean",
                        "description": "是否为多人分角对话脚本（默认 false）。",
                        "default": False,
                    },
                    "rate": {
                        "type": "string",
                        "description": "语速调节，如 '+0%'、'+15%'、'-10%'。",
                        "default": "+0%",
                    },
                },
                "required": ["text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "inspect_visual",
            "description": "用多模态视觉头查看任意已生成或上传的图片/视频（支持直接传 '#7'、'latest_image'、'latest_video' 或文件名）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "file": {
                        "type": "string",
                        "description": "要查看的素材编号（如 '#7'）或文件名。",
                    },
                    "focus": {
                        "type": "string",
                        "description": "可选。审视重点说明。",
                    },
                },
                "required": ["file"],
            },
        },
    },
]


class SessionAssetRegistry:
    """管理当前会话的 `#1 ~ #N` 全局永久编号素材表，支持 `#7` / `第7张` / `图7` 零误差解析。"""

    def __init__(self, initial_catalog: list[dict[str, Any]] | None = None) -> None:
        self.items: list[dict[str, Any]] = []
        self.by_num: dict[int, dict[str, Any]] = {}
        max_n = 0
        for raw in initial_catalog or []:
            if not isinstance(raw, dict):
                continue
            try:
                n = int(raw.get("num") or 0)
            except (TypeError, ValueError):
                n = 0
            if n <= 0:
                continue
            entry = {
                "num": n,
                "tag": f"#{n}",
                "kind": str(raw.get("kind") or "image"),
                "file": str(raw.get("file") or ""),
                "task_id": str(raw.get("task_id") or ""),
                "url": str(raw.get("url") or ""),
                "label": str(raw.get("label") or ""),
            }
            self.items.append(entry)
            self.by_num[n] = entry
            if n > max_n:
                max_n = n
        self.next_num = max_n + 1

    def register(self, media_item: dict[str, Any]) -> dict[str, Any]:
        """为新生成的媒体产物分配递增 `#N` 编号并写入注册表。"""
        n = self.next_num
        self.next_num += 1
        tag = f"#{n}"
        media_item["num"] = n
        media_item["tag"] = tag
        base_lbl = media_item.get("label") or media_item.get("file") or "素材"
        if not str(base_lbl).startswith("#"):
            media_item["label"] = f"{tag} · {base_lbl}"
        entry = {
            "num": n,
            "tag": tag,
            "kind": str(media_item.get("kind") or "image"),
            "file": str(media_item.get("file") or ""),
            "task_id": str(media_item.get("task_id") or ""),
            "url": str(media_item.get("url") or ""),
            "label": str(media_item.get("label") or ""),
        }
        self.items.append(entry)
        self.by_num[n] = entry
        return media_item

    def lookup_ref(self, raw_ref: str, prefer_kind: str = "") -> str | None:
        """若 raw_ref 是 `#7`、`7`、`第7张`、`第7个图`、`图7` 等编号指代，返回对应真实文件名或 task_id。"""
        s = (raw_ref or "").strip()
        if not s:
            return None
        m = (
            re.match(r"^#(\d+)$", s)
            or re.match(r"^(\d+)$", s)
            or re.match(r"^第\s*(\d+)\s*(?:张|个|幅|版|条|段)?(?:图片|图像|图|视频|配音|音频|素材)?$", s)
            or re.match(r"^(?:图|图片|视频|音频|配音|素材|image|img|video|asset)[_\-\s#]*(\d+)$", s, flags=re.I)
        )
        if not m:
            return None
        n = int(m.group(1))

        # 1. 优先匹配卡面角标编号 #N
        hit = self.by_num.get(n)
        if hit and (not prefer_kind or hit["kind"] == prefer_kind):
            return hit["task_id"] if (hit["kind"] == "audio" and hit["task_id"]) else (hit["file"] or hit["url"])

        # 2. 若 #N 类型不符（例如前有音频占位，用户说“第 7 张图”实际指第 7 个 image），按同类型第 N 个回退
        if prefer_kind:
            typed = [x for x in self.items if x["kind"] == prefer_kind]
            if 1 <= n <= len(typed):
                t_hit = typed[n - 1]
                return t_hit["task_id"] if (t_hit["kind"] == "audio" and t_hit["task_id"]) else (t_hit["file"] or t_hit["url"])

        if hit:
            return hit["task_id"] if (hit["kind"] == "audio" and hit["task_id"]) else (hit["file"] or hit["url"])
        return None

    def build_context_summary(self) -> str:
        if not self.items:
            return ""
        lines = ["【本会话已编号素材架（用户说“第 N 个 / #N”时直接传对应 `#N` 即可）】"]
        for it in self.items[-40:]:
            ref_target = it["task_id"] or it["file"]
            lines.append(f"- {it['tag']} [{it['kind']}]: file=\"{ref_target}\" ({it['label']})")
        return "\n".join(lines)


def _http_json(
    method: str,
    url: str,
    payload: dict | None = None,
    timeout: float = 30.0,
) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read().decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}


def _post_binary(url: str, blob: bytes, ctype: str = "application/octet-stream", timeout: float = 60.0) -> dict:
    req = urllib.request.Request(url, data=blob, headers={"Content-Type": ctype}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def _free_comfy_vram_keep_ram() -> None:
    try:
        _http_json("POST", f"http://127.0.0.1:{COMFY_PORT}/free", {"unload_models": True, "free_memory": False}, timeout=15.0)
    except Exception:
        pass


def _free_tela_vram() -> None:
    try:
        _http_json("POST", f"http://127.0.0.1:{TELA_PORT}/api/free", {}, timeout=12.0)
    except Exception:
        pass


def _latest_file_in(directory: Path, exts: tuple[str, ...]) -> Path | None:
    if not directory.exists():
        return None
    cands = [p for p in directory.rglob("*") if p.is_file() and p.suffix.lower() in exts]
    if not cands:
        return None
    return max(cands, key=lambda p: p.stat().st_mtime)


def _resolve_media_path(
    raw_name: str,
    registry: SessionAssetRegistry | None = None,
    prefer_kind: str = "",
) -> Path:
    """支持 `#7` / `第7张图` 会话编号、URL 路径、文件名与 `latest` 别名的全能素材定位器。"""
    key = (raw_name or "").strip()
    if not key:
        raise FileNotFoundError("文件名为空")

    if registry is not None:
        mapped = registry.lookup_ref(key, prefer_kind=prefer_kind)
        if mapped:
            key = mapped

    low = key.lower()
    if low in ("latest", "latest_image", "newest_image"):
        if registry is not None:
            imgs = [x for x in registry.items if x["kind"] == "image" and x["file"]]
            if imgs:
                try:
                    return _resolve_media_path(imgs[-1]["file"], registry=None)
                except Exception:
                    pass
        p = _latest_file_in(IMAGE_OUT_DIR, (".png", ".jpg", ".jpeg", ".webp"))
        if p:
            return p
        raise FileNotFoundError("画廊中暂无已生成的图片")

    if low in ("latest_video", "newest_video"):
        cands = [
            x for x in (
                _latest_file_in(VIDEO_OUT_DIR, (".mp4",)),
                _latest_file_in(TELA_OUT_DIR, (".mp4",)),
            ) if x is not None
        ]
        if cands:
            return max(cands, key=lambda p: p.stat().st_mtime)
        raise FileNotFoundError("画廊中暂无已生成的视频")

    clean = urllib.parse.unquote(key.split("?", 1)[0])
    base = Path(clean).name
    stem_no_ext = Path(base).stem

    for tts_root in (DIRECT_TTS_DIR, TTS_OUT_DIR):
        for tid_cand in (base, stem_no_ext):
            wav = tts_root / tid_cand / "out.wav"
            if wav.is_file():
                return wav

    search_dirs = [
        IMAGE_OUT_DIR,
        AGENT_UPLOAD_DIR,
        IMAGE_UP_DIR,
        TELA_OUT_DIR,
        COMFY_IN_DIR,
    ]
    for d in search_dirs:
        cand = d / base
        if cand.is_file():
            return cand
        if base.startswith("qiw_"):
            cand2 = d / base[4:]
            if cand2.is_file():
                return cand2

    if VIDEO_OUT_DIR.exists():
        for p in VIDEO_OUT_DIR.rglob(base):
            if p.is_file():
                return p

    raise FileNotFoundError(f"找不到素材 '{raw_name}'（若引用编号请确认该编号已在当前对话生成）")


def _make_image_vision_b64(img_path: Path, max_dim: int = 1024) -> str | None:
    if not shutil.which("ffmpeg") or not img_path.is_file():
        return None
    cmd = [
        "ffmpeg", "-y", "-v", "error",
        "-i", str(img_path),
        "-vf", f"scale='min({max_dim},iw)':-2",
        "-frames:v", "1",
        "-q:v", "4",
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "-",
    ]
    r = subprocess.run(cmd, capture_output=True, timeout=15, check=False)
    if r.returncode == 0 and len(r.stdout) > 200:
        return "data:image/jpeg;base64," + base64.b64encode(r.stdout).decode("ascii")
    return None


def _probe_video_meta(mp4_path: Path) -> dict[str, Any]:
    meta: dict[str, Any] = {"duration_s": 0.0, "width": 0, "height": 0, "has_audio": False}
    if not shutil.which("ffprobe") or not mp4_path.is_file():
        return meta
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,width,height",
        "-of", "json",
        str(mp4_path),
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=10, check=False)
    if r.returncode != 0:
        return meta
    try:
        d = json.loads(r.stdout)
        meta["duration_s"] = round(float((d.get("format") or {}).get("duration") or 0.0), 2)
        for st in d.get("streams") or []:
            if st.get("codec_type") == "video" and not meta["width"]:
                meta["width"] = int(st.get("width") or 0)
                meta["height"] = int(st.get("height") or 0)
            elif st.get("codec_type") == "audio":
                meta["has_audio"] = True
    except Exception:
        pass
    return meta


def _make_video_contact_sheet_b64(mp4_path: Path, duration_s: float = 5.0) -> str | None:
    if not shutil.which("ffmpeg") or not mp4_path.is_file():
        return None
    dur = max(1.0, float(duration_s or 5.0))
    ts = [round(dur * r, 2) for r in (0.10, 0.37, 0.64, 0.88)]
    cmd = ["ffmpeg", "-y", "-v", "error"]
    for t in ts:
        cmd += ["-ss", str(t), "-i", str(mp4_path)]
    fc = (
        "[0:v]scale=512:-2[v0];"
        "[1:v]scale=512:-2[v1];"
        "[2:v]scale=512:-2[v2];"
        "[3:v]scale=512:-2[v3];"
        "[v0][v1][v2][v3]xstack=inputs=4:layout=0_0|w0_0|0_h0|w0_h0[v]"
    )
    cmd += [
        "-filter_complex", fc,
        "-map", "[v]",
        "-frames:v", "1",
        "-q:v", "4",
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "-",
    ]
    r = subprocess.run(cmd, capture_output=True, timeout=20, check=False)
    if r.returncode == 0 and len(r.stdout) > 200:
        return "data:image/jpeg;base64," + base64.b64encode(r.stdout).decode("ascii")
    return _make_image_vision_b64(mp4_path)


def _extract_and_cache_user_uploads(
    messages: list[dict[str, Any]],
    registry: SessionAssetRegistry,
) -> list[dict[str, Any]]:
    """把用户在聊天框上传的 base64 图片自动落盘并注册进素材架（如用户上传但尚未编号则也可直接通过文件名引用）。"""
    AGENT_UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    out_msgs: list[dict[str, Any]] = []
    img_counter = 0

    for m in messages:
        if not isinstance(m, dict):
            continue
        mm = dict(m)
        content = mm.get("content")
        if mm.get("role") == "user" and isinstance(content, list):
            saved_names: list[str] = []
            new_parts: list[dict[str, Any]] = []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "image_url":
                    u = ((part.get("image_url") or {}).get("url") or "").strip()
                    m_data = re.match(r"^data:image/([a-zA-Z0-9+.-]+);base64,(.+)$", u, flags=re.S)
                    if m_data:
                        img_counter += 1
                        ext_raw = m_data.group(1).lower()
                        ext = ".jpg" if "jpeg" in ext_raw or "jpg" in ext_raw else (".webp" if "webp" in ext_raw else ".png")
                        try:
                            blob = base64.b64decode(m_data.group(2))
                            digest = hashlib.sha1(blob).hexdigest()[:10]
                            fname = f"user_img_{img_counter}_{digest}{ext}"
                            fpath = AGENT_UPLOAD_DIR / fname
                            if not fpath.exists():
                                fpath.write_bytes(blob)
                            saved_names.append(fname)
                        except Exception:
                            pass
                new_parts.append(part)

            if saved_names:
                hint = f"\n\n[系统素材缓存：用户本条消息上传的参考图已保存为 {', '.join(saved_names)}，可直接传给 ref_images 或 first_frame]"
                injected = False
                for idx, part in enumerate(new_parts):
                    if part.get("type") == "text":
                        new_parts[idx] = {"type": "text", "text": (part.get("text") or "") + hint}
                        injected = True
                        break
                if not injected:
                    new_parts.append({"type": "text", "text": hint.strip()})
                mm["content"] = new_parts
        out_msgs.append(mm)
    return out_msgs


def _compile_h3_prompt(
    mode: str,
    scene_prompt_en: str,
    dialogue_zh: str = "",
    speaker_voice_en: str = "",
    soundscape_en: str = "",
) -> str:
    scene = (scene_prompt_en or "").strip()
    dlg = (dialogue_zh or "").strip()
    dlg = re.sub(r"^<d>\s*(?:\[[A-Za-z]+\]\s*)?", "", dlg)
    dlg = re.sub(r"</d>$", "", dlg).strip().strip("“”\"'")

    voice = (speaker_voice_en or "").strip() or "a clear, natural, expressive cinematic voice"
    sound = (soundscape_en or "").strip() or "Realistic subtle room tone and natural foley matching the environment, no distracting background noise."

    if "<d>" in scene and "</d>" in scene:
        if soundscape_en and "soundscape" not in scene.lower():
            return f"{scene}\nOverall soundscape: {sound}"
        return scene

    if mode == "r2v":
        scene_clean = re.sub(r"[\u4e00-\u9fff]+", " ", scene)
        scene_clean = re.sub(r"\s{2,}", " ", scene_clean).strip() or scene
        if dlg:
            has_zh = bool(re.search(r"[\u4e00-\u9fff]", dlg))
            lang_tag = "Chinese" if has_zh else "English"
            return (
                f"{scene_clean} "
                f"At 00:00.800, the primary speaking subject from <Picture 1> speaks clearly in {voice} "
                f"with natural expressive lip synchronization: <d>[{lang_tag}] {dlg}</d> "
                f"Overall soundscape: {sound}"
            )
        return f"{scene_clean} Completely silent of speech, zero dialogue. Overall soundscape: {sound}"

    if dlg:
        has_zh = bool(re.search(r"[\u4e00-\u9fff]", dlg))
        lang_tag = "Chinese" if has_zh else "English"
        return (
            f"{scene} "
            f"The subject speaks clearly in {voice} with accurate lip movement: "
            f"<d>[{lang_tag}] {dlg}</d> "
            f"Ambient soundscape: {sound}"
        )
    if soundscape_en:
        return f"{scene} Ambient soundscape: {sound}"
    return scene


def _exec_list_assets(
    args: dict[str, Any],
    registry: SessionAssetRegistry,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[str, str]]]:
    limit = max(1, min(20, int(args.get("limit") or 8)))
    data: dict[str, Any] = {
        "session_numbered_assets": registry.items,
    }
    if extras is not None:
        raw = extras.list_studio_assets(limit=limit)
        data.update({
            "cloud_recent_images": [{"file": x["file"], "url": x["url"], "size_kb": x["size_kb"]} for x in (raw.get("images") or [])[:limit]],
            "cloud_recent_comfy_videos": [{"file": x["file"], "project": x["project"], "url": x["url"], "size_mb": x["size_mb"]} for x in (raw.get("videos") or [])[:limit]],
            "cloud_recent_tela_videos": [{"file": x["file"], "url": f"/apps/tela/api/file/{urllib.parse.quote(x['file'])}", "size_mb": x["size_mb"]} for x in (raw.get("tela") or [])[:limit]],
            "cloud_recent_tts": [{"task_id": x["task_id"], "voice": x["voice_name"], "duration_s": x["duration_s"], "text": x["text_preview"], "url": x["url"]} for x in (raw.get("tts") or [])[:limit]],
        })
    data["available_voice_aliases"] = ["晓晓(温柔女)", "晓伊(灵动女)", "云希(青年男)", "云健(磁性解说男)", "云扬(播音男)", "晓北(东北女)", "晓曼(粤语女)", "晓臻(台湾女)", "Emma(英文女)", "Andrew(英文男)"]
    return {"ok": True, **data}, [], []


def _exec_tts_speak(
    args: dict[str, Any],
    registry: SessionAssetRegistry,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[str, str]]]:
    if extras is None:
        raise RuntimeError("studio_extras 模块未加载，无法调用直接配音")
    text = str(args.get("text") or "").strip()
    if not text:
        raise ValueError("text 不能为空")
    raw_voice = str(args.get("voice") or "zh-CN-XiaoxiaoNeural").strip()
    voice = VOICE_ALIASES.get(raw_voice, VOICE_ALIASES.get(raw_voice.lower(), raw_voice))
    is_dlg = bool(args.get("dialogue", False))
    rate = str(args.get("rate") or "+0%")

    if is_dlg:
        res = extras.dialogue_tts({"script": text, "rate": rate, "normalize": True})
    else:
        res = extras.direct_tts({"text": text, "voice": voice, "rate": rate, "normalize": True})

    tid = res["task_id"]
    mp3_url = res.get("mp3_url") or res.get("audio_url")
    m_item = registry.register({
        "kind": "audio",
        "url": mp3_url,
        "wav_url": res.get("audio_url"),
        "srt_url": res.get("srt_url"),
        "file": f"{tid}.mp3",
        "task_id": tid,
        "label": f"配音 · {res.get('voice_name', voice)} ({res.get('duration_s', 0)}s)",
        "meta": f"task_id={tid} · 时长 {res.get('duration_s', 0)}s",
    })
    tool_out = {
        "ok": True,
        "tag": m_item["tag"],
        "num": m_item["num"],
        "task_id": tid,
        "voice": res.get("voice_name", voice),
        "duration_s": res.get("duration_s", 0),
        "audio_url": mp3_url,
        "srt": (res.get("srt") or "")[:600],
        "hint": f"配音已编号为 {m_item['tag']} (task_id='{tid}')，可直接传给 generate_video 的 guide_audio 驱动对口型。",
    }
    return tool_out, [m_item], []


def _exec_generate_image(
    args: dict[str, Any],
    registry: SessionAssetRegistry,
    unload_llm_fn: Callable[[], dict],
    on_progress: Callable[[str, int, float], None],
    cancel_evt: threading.Event,
    keep_comfy_vram: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[str, str]]]:
    prompt = str(args.get("prompt") or "").strip()
    if not prompt:
        raise ValueError("prompt 不能为空")

    if bool(args.get("transparent_bg", False)) and "RGBA format image with transparency" not in prompt:
        prompt = f"This is an RGBA format image with transparency. {prompt}. The image has an alpha channel and a transparent background."

    count = max(1, min(4, int(args.get("count") or 1)))
    aspect = str(args.get("aspect") or "9:16").strip()
    mp = max(0.5, min(2.5, float(args.get("megapixels") or 1.0)))
    seed = int(args.get("seed") if args.get("seed") is not None else -1)
    auto_inspect = bool(args.get("auto_inspect", True))

    raw_refs = args.get("ref_images") or []
    if isinstance(raw_refs, str):
        raw_refs = [raw_refs]
    uploaded_refs: list[str] = []
    for rf in raw_refs[:6]:
        rf_str = str(rf).strip()
        if not rf_str:
            continue
        p = _resolve_media_path(rf_str, registry=registry, prefer_kind="image")
        up = _post_binary(
            f"http://127.0.0.1:{IMAGE_PORT}/api/upload?name={urllib.parse.quote(p.name)}",
            p.read_bytes(),
        )
        if not up.get("name"):
            raise RuntimeError(f"上传参考图 {p.name} 失败: {up}")
        uploaded_refs.append(up["name"])

    on_progress(f"显存接力：准备 Qwen-Image 2.1 BF16（共 {count} 张）…", 5, 0.0)
    unload_llm_fn()
    _free_tela_vram()

    payload: dict[str, Any] = {
        "prompt": prompt,
        "aspect": aspect,
        "megapixels": mp,
        "steps": 25,
        "cfg": 4.0,
        "count": count,
    }
    if seed >= 0:
        payload["seed"] = seed
    if uploaded_refs:
        payload["refs"] = uploaded_refs
        payload["resolution"] = 1024

    t0 = time.time()
    sub = _http_json("POST", f"http://127.0.0.1:{IMAGE_PORT}/api/generate", payload, timeout=30.0)
    ids = [str(x) for x in (sub.get("ids") or []) if x]
    if not ids:
        raise RuntimeError(f"Qwen-Image 未返回任务 ID: {sub}")

    results_by_id: dict[str, dict[str, Any]] = {}
    while time.time() - t0 < 480:
        if cancel_evt.is_set():
            for jid in ids:
                if jid not in results_by_id:
                    try:
                        _http_json("POST", f"http://127.0.0.1:{IMAGE_PORT}/api/cancel", {"id": jid}, timeout=6.0)
                    except Exception:
                        pass
            raise InterruptedError("用户已停止生图")

        st = _http_json("GET", f"http://127.0.0.1:{IMAGE_PORT}/api/status", timeout=15.0)
        cur = st.get("current")
        elapsed = round(time.time() - t0, 1)

        for rec in st.get("recent") or []:
            if not isinstance(rec, dict):
                continue
            rid = str(rec.get("id") or "")
            if rid in ids and rid not in results_by_id:
                if rec.get("status") == "done" and isinstance(rec.get("result"), dict):
                    results_by_id[rid] = rec["result"]
                elif rec.get("status") in ("error", "failed", "cancelled") or rec.get("error"):
                    raise RuntimeError(f"Qwen-Image 生成失败: {rec.get('error') or rec.get('status')}")

        if len(results_by_id) >= len(ids):
            break

        done_cnt = len(results_by_id)
        cur_step_pct = 0.0
        stage_label = "队列等待中"
        if isinstance(cur, dict) and str(cur.get("id") or "") in ids:
            step = int(cur.get("step") or 0)
            mstep = max(1, int(cur.get("max_step") or 25))
            cur_step_pct = step / mstep
            stage_label = f"{cur.get('stage') or '采样中'} ({step}/{mstep})"
        overall_pct = min(96, max(8, int(((done_cnt + cur_step_pct) / len(ids)) * 100)))
        batch_prefix = f"[第 {min(done_cnt + 1, len(ids))}/{len(ids)} 版] " if len(ids) > 1 else ""
        on_progress(f"Qwen-Image {batch_prefix}{stage_label}", overall_pct, elapsed)
        time.sleep(1.4)

    if len(results_by_id) < len(ids):
        raise TimeoutError(f"等待 Qwen-Image 出图超时，已完成 {len(results_by_id)}/{len(ids)}")

    if not keep_comfy_vram:
        _free_comfy_vram_keep_ram()

    elapsed_total = round(time.time() - t0, 1)
    media_list: list[dict[str, Any]] = []
    visions: list[tuple[str, str]] = []
    generated_meta: list[dict[str, Any]] = []

    for jid in ids:
        robj = results_by_id[jid]
        fname = robj["file"]
        img_url = f"/apps/image/outputs/{urllib.parse.quote(fname)}"
        w = robj.get("width", 0)
        h = robj.get("height", 0)
        used_seed = robj.get("seed", seed)

        m_item = registry.register({
            "kind": "image",
            "url": img_url,
            "file": fname,
            "width": w,
            "height": h,
            "seed": used_seed,
            "label": f"Qwen-Image 2.1 · {w}×{h}",
            "meta": f"{fname} · seed={used_seed}",
        })
        media_list.append(m_item)
        generated_meta.append({
            "tag": m_item["tag"],
            "num": m_item["num"],
            "file": fname,
            "url": img_url,
            "width": w,
            "height": h,
            "seed": used_seed,
        })
        if auto_inspect:
            b64 = _make_image_vision_b64(IMAGE_OUT_DIR / fname, max_dim=768 if len(ids) > 1 else 1024)
            if b64:
                visions.append((
                    b64,
                    f"编号 `{m_item['tag']}` 图像（file=`{fname}`, {w}×{h}, seed={used_seed}）。",
                ))

    tags_joined = "、".join(g["tag"] for g in generated_meta)
    tool_out = {
        "ok": True,
        "count": len(generated_meta),
        "generated": generated_meta,
        "elapsed_s": elapsed_total,
        "next_step_hint": f"本次生成的图像已分配永久编号：{tags_joined}。请按编号向用户介绍各版亮点，后续可直接传 first_frame='{generated_meta[0]['tag']}' 或 ref_images=['{generated_meta[0]['tag']}'] 进行生视频或改图。",
    }
    return tool_out, media_list, visions


def _exec_generate_video(
    args: dict[str, Any],
    registry: SessionAssetRegistry,
    unload_llm_fn: Callable[[], dict],
    on_progress: Callable[[str, int, float], None],
    cancel_evt: threading.Event,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[str, str]]]:
    mode = str(args.get("mode") or "t2v").lower().strip()
    if mode not in ("t2v", "i2v", "r2v"):
        mode = "t2v"
    engine = str(args.get("engine") or "comfy").lower().strip()
    if engine not in ("comfy", "tela"):
        engine = "comfy"

    scene_en = str(args.get("scene_prompt_en") or args.get("prompt") or "").strip()
    if not scene_en:
        raise ValueError("scene_prompt_en 不能为空")
    dialogue_zh = str(args.get("dialogue_zh") or "").strip()
    speaker_voice_en = str(args.get("speaker_voice_en") or "").strip()
    soundscape_en = str(args.get("soundscape_en") or "").strip()

    first_frame_raw = str(args.get("first_frame") or "").strip()
    last_frame_raw = str(args.get("last_frame") or "").strip()
    raw_refs = args.get("ref_images") or []
    if isinstance(raw_refs, str):
        raw_refs = [raw_refs]
    guide_audio_raw = str(args.get("guide_audio") or "").strip()

    if mode == "t2v":
        if raw_refs:
            mode = "r2v"
        elif first_frame_raw or last_frame_raw:
            mode = "i2v"
    if mode == "i2v" and not (first_frame_raw or last_frame_raw):
        if raw_refs:
            first_frame_raw = str(raw_refs[0]).strip()
        else:
            raise ValueError("i2v 图生视频模式必须提供 first_frame（如 '#7' 或 'latest'）")
    if mode == "r2v" and not raw_refs:
        if first_frame_raw:
            raw_refs = [first_frame_raw]
        else:
            raise ValueError("r2v 参考生视频模式必须提供 ref_images（如 ['#7']）")

    if guide_audio_raw and engine == "tela":
        engine = "comfy"

    compiled_prompt = _compile_h3_prompt(
        mode=mode,
        scene_prompt_en=scene_en,
        dialogue_zh=dialogue_zh,
        speaker_voice_en=speaker_voice_en,
        soundscape_en=soundscape_en,
    )

    aspect = str(args.get("aspect") or "9:16").strip()
    if aspect not in ("9:16", "16:9", "1:1", "4:3", "3:4"):
        aspect = "9:16"
    seconds = max(2.0, min(15.0, float(args.get("seconds") or 5.0)))
    quality = str(args.get("quality") or "standard").lower().strip()
    seed = int(args.get("seed") if args.get("seed") is not None else -1)
    auto_inspect = bool(args.get("auto_inspect", True))

    def _upload_media_to_backend(raw_ref: str, kind: str = "image") -> str:
        p = _resolve_media_path(raw_ref, registry=registry, prefer_kind="audio" if kind == "audio" else "image")
        ctype = "audio/wav" if kind == "audio" else "application/octet-stream"
        if engine == "tela":
            up = _post_binary(
                f"http://127.0.0.1:{TELA_PORT}/api/upload?name={urllib.parse.quote(p.name)}",
                p.read_bytes(),
                ctype=ctype,
            )
        else:
            up = _post_binary(
                f"http://127.0.0.1:{VIDEO_PORT}/api/upload?filename={urllib.parse.quote(p.name)}&kind={kind}",
                p.read_bytes(),
                ctype=ctype,
            )
        if not up.get("name"):
            raise RuntimeError(f"上传素材 {p.name} 到 {engine} 失败: {up}")
        return str(up["name"])

    up_first = _upload_media_to_backend(first_frame_raw, "image") if first_frame_raw else ""
    up_last = _upload_media_to_backend(last_frame_raw, "image") if last_frame_raw else ""
    up_refs = [_upload_media_to_backend(str(r), "image") for r in raw_refs[:4] if str(r).strip()]
    up_guide = _upload_media_to_backend(guide_audio_raw, "audio") if guide_audio_raw else ""

    on_progress(f"显存接力：启动 MiniMax-H3 ({engine.upper()} · {mode.upper()})…", 5, 0.0)
    unload_llm_fn()
    if engine == "tela":
        _free_comfy_vram_keep_ram()
    else:
        _free_tela_vram()

    t0 = time.time()
    mp4_disk_path: Path | None = None
    mp4_url = ""
    out_filename = ""

    if engine == "tela":
        tela_payload: dict[str, Any] = {
            "mode": mode,
            "prompt": compiled_prompt,
            "aspect": aspect,
            "quality": "hd" if quality == "high" else "sd",
            "seconds": seconds,
            "fast": True,
            "spark": True,
            "quant": "auto",
        }
        if seed >= 0:
            tela_payload["seed"] = seed
        if up_first:
            tela_payload["first_frame"] = up_first
        if up_last:
            tela_payload["last_frame"] = up_last
        if up_refs:
            tela_payload["ref_images"] = up_refs

        _http_json("POST", f"http://127.0.0.1:{TELA_PORT}/api/generate", tela_payload, timeout=30.0)
        time.sleep(1.2)
        while time.time() - t0 < 540:
            if cancel_evt.is_set():
                try:
                    _http_json("POST", f"http://127.0.0.1:{TELA_PORT}/api/cancel", {}, timeout=10.0)
                except Exception:
                    pass
                raise InterruptedError("用户已停止视频生成")
            jb = _http_json("GET", f"http://127.0.0.1:{TELA_PORT}/api/job", timeout=15.0)
            elapsed = round(time.time() - t0, 1)
            if jb.get("running"):
                pct = min(96, max(8, int(jb.get("progress") or 15)))
                on_progress(f"Tela {jb.get('stage') or '极速渲染中'} ({pct}%)", pct, elapsed)
                time.sleep(2.0)
                continue
            if jb.get("error"):
                raise RuntimeError(f"Tela 渲染失败: {jb['error']}")
            res = jb.get("result") or {}
            out_filename = res.get("file") or ""
            if not out_filename:
                gal = _http_json("GET", f"http://127.0.0.1:{TELA_PORT}/api/gallery", timeout=15.0)
                items = gal.get("items") or []
                if items:
                    out_filename = items[0].get("file") or ""
            break

        _free_tela_vram()
        if not out_filename:
            raise RuntimeError("Tela 任务结束但未获取到输出 MP4 文件")
        mp4_disk_path = TELA_OUT_DIR / out_filename
        mp4_url = f"/apps/tela/api/file/{urllib.parse.quote(out_filename)}"

    else:
        lora_name = (
            "pika_h3_flex_ref2va_v1_bf16.safetensors"
            if mode == "r2v"
            else "pika_h3_flex_fl2va_v1_bf16.safetensors"
        )
        h3_payload: dict[str, Any] = {
            "mode": mode,
            "prompt": compiled_prompt,
            "seconds": seconds,
            "quality": "high" if quality == "high" else "standard",
            "aspect": aspect,
            "turbo": True,
            "sparse": True,
            "sage": False,
            "models": {"lora": lora_name},
        }
        if seed >= 0:
            h3_payload["seed"] = seed
        if up_first:
            h3_payload["first_frame"] = up_first
        if up_last:
            h3_payload["last_frame"] = up_last
        if up_refs:
            h3_payload["ref_images"] = up_refs
            h3_payload["ref_image_size"] = "match"
        if up_guide:
            h3_payload["guide_audio"] = up_guide

        cfg_resp = _http_json("GET", f"http://127.0.0.1:{VIDEO_PORT}/api/config", timeout=10.0)
        project_name = str(cfg_resp.get("project") or "默认项目")

        sub = _http_json("POST", f"http://127.0.0.1:{VIDEO_PORT}/api/generate", h3_payload, timeout=30.0)
        if sub.get("error"):
            raise RuntimeError(f"MiniMax-H3 提交失败: {sub['error']}")

        time.sleep(1.5)
        while time.time() - t0 < 540:
            if cancel_evt.is_set():
                try:
                    _http_json("POST", f"http://127.0.0.1:{VIDEO_PORT}/api/interrupt", {}, timeout=10.0)
                except Exception:
                    pass
                raise InterruptedError("用户已停止视频生成")
            jb = _http_json("GET", f"http://127.0.0.1:{VIDEO_PORT}/api/job", timeout=15.0)
            elapsed = round(time.time() - t0, 1)
            if jb.get("running"):
                step = int(jb.get("step") or 0)
                mstep = max(1, int(jb.get("max_step") or 6))
                pct = min(95, max(8, int(step * 100 / mstep))) if step > 0 else 12
                stage = jb.get("stage") or "采样中"
                on_progress(f"MiniMax-H3 {stage} ({step}/{mstep})", pct, elapsed)
                time.sleep(2.0)
                continue
            if jb.get("error"):
                raise RuntimeError(f"MiniMax-H3 生成失败: {jb['error']}")
            res_list = jb.get("result") or []
            if res_list and isinstance(res_list[0], dict):
                out_filename = res_list[0].get("file") or ""
            break

        _free_comfy_vram_keep_ram()
        if not out_filename:
            raise RuntimeError("MiniMax-H3 任务结束但未生成有效视频产物")
        mp4_disk_path = VIDEO_OUT_DIR / project_name / out_filename
        mp4_url = f"/apps/video/outputs/{urllib.parse.quote(project_name)}/{urllib.parse.quote(out_filename)}"

    elapsed_total = round(time.time() - t0, 1)
    vmeta = _probe_video_meta(mp4_disk_path) if mp4_disk_path else {"duration_s": seconds, "width": 0, "height": 0, "has_audio": True}
    dim_str = f"{vmeta['width']}×{vmeta['height']}" if vmeta.get("width") else aspect
    aud_tag = "含原生音轨" if vmeta.get("has_audio") else "静音流"
    src_note = f" (源自 {first_frame_raw or ','.join(str(x) for x in raw_refs)})" if (first_frame_raw or raw_refs) else ""

    m_item = registry.register({
        "kind": "video",
        "url": mp4_url,
        "file": out_filename,
        "width": vmeta.get("width", 0),
        "height": vmeta.get("height", 0),
        "duration_s": vmeta.get("duration_s") or seconds,
        "has_audio": vmeta.get("has_audio", True),
        "label": f"MiniMax-H3 ({mode.upper()}) · {dim_str} · {vmeta.get('duration_s') or seconds}s{src_note}",
        "meta": f"{out_filename} · {aud_tag} · 耗时 {elapsed_total}s",
    })

    visions: list[tuple[str, str]] = []
    if auto_inspect and mp4_disk_path and mp4_disk_path.is_file():
        sheet_b64 = _make_video_contact_sheet_b64(mp4_disk_path, vmeta.get("duration_s") or seconds)
        if sheet_b64:
            visions.append((
                sheet_b64,
                f"编号 `{m_item['tag']}` 视频（file=`{out_filename}`, {dim_str}, {vmeta.get('duration_s') or seconds}s, {aud_tag}）的 2×2 四关键帧检视板。",
            ))

    tool_out = {
        "ok": True,
        "tag": m_item["tag"],
        "num": m_item["num"],
        "engine": engine,
        "mode": mode,
        "file": out_filename,
        "url": mp4_url,
        "width": vmeta.get("width", 0),
        "height": vmeta.get("height", 0),
        "duration_s": vmeta.get("duration_s") or seconds,
        "has_audio": vmeta.get("has_audio", True),
        "source_ref": first_frame_raw or raw_refs,
        "compiled_prompt": compiled_prompt,
        "elapsed_s": elapsed_total,
    }
    return tool_out, [m_item], visions


def _exec_inspect_visual(
    args: dict[str, Any],
    registry: SessionAssetRegistry,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[tuple[str, str]]]:
    raw_file = str(args.get("file") or "").strip()
    focus = str(args.get("focus") or "请全面审视画面构图、人物细节与整体质量").strip()
    p = _resolve_media_path(raw_file, registry=registry)

    if p.suffix.lower() == ".mp4":
        vmeta = _probe_video_meta(p)
        b64 = _make_video_contact_sheet_b64(p, vmeta.get("duration_s") or 5.0)
        if not b64:
            raise RuntimeError(f"无法为视频 {p.name} 生成抽帧检视板")
        return (
            {"ok": True, "requested": raw_file, "file": p.name, "kind": "video", **vmeta},
            [],
            [(b64, f"素材 `{raw_file}` (`{p.name}`) 的 2×2 四关键帧检视板。审视重点：{focus}")],
        )

    b64 = _make_image_vision_b64(p)
    if not b64:
        raise RuntimeError(f"无法读取图像文件 {p.name}")
    return (
        {"ok": True, "requested": raw_file, "file": p.name, "kind": "image", "bytes": p.stat().st_size},
        [],
        [(b64, f"素材 `{raw_file}` (`{p.name}`) 真实画面回传。审视重点：{focus}")],
    )


def _parse_fallback_xml_tool_calls(text: str) -> tuple[str, list[dict[str, Any]]]:
    pattern = re.compile(r"<tool_call>\s*(\{.*?\})\s*</tool_call>", flags=re.S)
    found: list[dict[str, Any]] = []
    for m in pattern.finditer(text):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict) and obj.get("name"):
                args = obj.get("arguments", {})
                args_str = json.dumps(args, ensure_ascii=False) if not isinstance(args, str) else args
                found.append({
                    "id": f"call_{uuid.uuid4().hex[:10]}",
                    "type": "function",
                    "function": {"name": str(obj["name"]), "arguments": args_str},
                })
        except Exception:
            continue
    if not found:
        return text, []
    cleaned = pattern.sub("", text).strip()
    return cleaned, found


def _safe_parse_args(raw_args: str) -> dict[str, Any]:
    s = (raw_args or "").strip()
    if not s:
        return {}
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        s2 = re.sub(r",\s*([}\]])", r"\1", s)
        obj = json.loads(s2)
        return obj if isinstance(obj, dict) else {}


def _call_llama_turn(
    messages: list[dict[str, Any]],
    model_alias: str,
    temperature: float,
    top_p: float,
    max_tokens: int,
    reasoning_effort: str,
    on_delta: Callable[[str, str], None],
    enter_active_fn: Callable[[], None],
    exit_active_fn: Callable[[], None],
) -> dict[str, Any]:
    enable_thinking = reasoning_effort not in ("", "off", "none", "false")
    eff_max_tokens = max(4096, max_tokens) if not enable_thinking else max(8192, max_tokens)

    payload: dict[str, Any] = {
        "model": model_alias,
        "messages": messages,
        "tools": TOOLS_SCHEMA,
        "tool_choice": "auto",
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": eff_max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
        "chat_template_kwargs": {
            "enable_thinking": enable_thinking,
            "reasoning_effort": reasoning_effort if enable_thinking else "off",
        },
    }
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    enter_active_fn()
    conn = http.client.HTTPConnection("127.0.0.1", LLAMA_PORT, timeout=600)
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    tc_by_idx: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] | None = None

    try:
        conn.request(
            "POST",
            "/v1/chat/completions",
            body=body,
            headers={"Host": f"127.0.0.1:{LLAMA_PORT}", "Content-Type": "application/json", "Connection": "close"},
        )
        resp = conn.getresponse()
        if resp.status != 200:
            err_raw = resp.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"llama-server HTTP {resp.status}: {err_raw[:400]}")

        buf = ""
        while True:
            chunk = resp.read1(2048) if hasattr(resp, "read1") else resp.read(512)
            if not chunk:
                break
            buf += chunk.decode("utf-8", errors="replace")
            lines = buf.split("\n")
            buf = lines.pop() or ""
            for raw_line in lines:
                line = raw_line.strip()
                if not line.startswith("data:"):
                    continue
                dstr = line[5:].strip()
                if dstr == "[DONE]":
                    continue
                try:
                    evt = json.loads(dstr)
                except Exception:
                    continue
                if evt.get("usage"):
                    usage = evt["usage"]
                ch0 = (evt.get("choices") or [None])[0]
                if not isinstance(ch0, dict):
                    continue
                delta = ch0.get("delta") or {}
                rc = delta.get("reasoning_content") or delta.get("reasoning") or ""
                cc = delta.get("content") or ""
                if rc:
                    reasoning_parts.append(rc)
                if cc:
                    content_parts.append(cc)
                if rc or cc:
                    on_delta(rc, cc)

                for tc in delta.get("tool_calls") or []:
                    if not isinstance(tc, dict):
                        continue
                    idx = int(tc.get("index") or 0)
                    slot = tc_by_idx.setdefault(
                        idx,
                        {"id": "", "type": "function", "function": {"name": "", "arguments": ""}},
                    )
                    if tc.get("id"):
                        slot["id"] = str(tc["id"])
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["function"]["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        slot["function"]["arguments"] += str(fn["arguments"])
    finally:
        conn.close()
        exit_active_fn()

    full_content = "".join(content_parts)
    full_reasoning = "".join(reasoning_parts)
    tool_calls = [tc_by_idx[k] for k in sorted(tc_by_idx.keys()) if tc_by_idx[k]["function"]["name"]]

    for tc in tool_calls:
        if not tc.get("id"):
            tc["id"] = f"call_{uuid.uuid4().hex[:10]}"

    if not tool_calls and "<tool_call>" in full_content:
        full_content, tool_calls = _parse_fallback_xml_tool_calls(full_content)

    return {
        "content": full_content,
        "reasoning": full_reasoning,
        "tool_calls": tool_calls,
        "usage": usage,
    }


TOOL_TITLES: dict[str, str] = {
    "list_studio_assets": "盘点会话素材架",
    "generate_image": "Qwen-Image 2.1 满血生图",
    "generate_video": "MiniMax-H3 有声视频渲染",
    "tts_speak": "神经语音合成 + SRT 字幕",
    "inspect_visual": "Qwen4 多模态视觉审片",
}


def run_agent_session(
    req_payload: dict[str, Any],
    model_alias: str,
    ensure_loaded_fn: Callable[[int], dict],
    unload_model_fn: Callable[[], dict],
    enter_active_fn: Callable[[], None],
    exit_active_fn: Callable[[], None],
    emit_event: Callable[[dict[str, Any]], bool],
) -> dict[str, Any]:
    t_session = time.time()
    cancel_evt = threading.Event()

    raw_msgs = req_payload.get("messages") or []
    if not isinstance(raw_msgs, list) or not raw_msgs:
        raise ValueError("messages 不能为空")

    max_steps = max(1, min(10, int(req_payload.get("max_steps") or DEFAULT_MAX_STEPS)))
    temperature = float(req_payload.get("temperature") if req_payload.get("temperature") is not None else 0.7)
    top_p = float(req_payload.get("top_p") if req_payload.get("top_p") is not None else 0.9)
    max_tokens = int(req_payload.get("max_tokens") or 8192)
    ctk = req_payload.get("chat_template_kwargs") or {}
    effort = str(req_payload.get("reasoning_effort") or ctk.get("reasoning_effort") or ("low" if ctk.get("enable_thinking") else "off"))

    policy = str(req_payload.get("director_policy") or "auto").lower().strip()
    if policy not in POLICY_ADDONS:
        policy = "auto"

    registry = SessionAssetRegistry(req_payload.get("asset_catalog") if isinstance(req_payload.get("asset_catalog"), list) else [])
    msgs = _extract_and_cache_user_uploads(raw_msgs, registry)

    sys_full = DIRECTOR_BASE_PROMPT + POLICY_ADDONS[policy]
    catalog_ctx = registry.build_context_summary()
    if catalog_ctx:
        sys_full += "\n\n" + catalog_ctx

    if msgs and msgs[0].get("role") == "system":
        user_sys = str(msgs[0].get("content") or "").strip()
        msgs[0] = {"role": "system", "content": sys_full + (f"\n\n【用户附加角色设定】\n{user_sys}" if user_sys else "")}
    else:
        msgs.insert(0, {"role": "system", "content": sys_full})

    all_media: list[dict[str, Any]] = []
    step_logs: list[dict[str, Any]] = []
    total_prompt_tokens = 0
    total_completion_tokens = 0
    final_text_accum: list[str] = []

    if not _harness_lock.acquire(timeout=2.0):
        if not emit_event({"agent_event": "status", "phase": "queue", "message": "等待上一条创作任务释放 GPU 调度锁…"}):
            return {"ok": False, "cancelled": True}
        _harness_lock.acquire()

    try:
        for step_no in range(1, max_steps + 1):
            if cancel_evt.is_set():
                break

            load_info = ensure_loaded_fn(120)
            if not load_info.get("ok"):
                raise RuntimeError(load_info.get("error") or "Qwen4 无审查模型加载失败")
            if not load_info.get("already_loaded"):
                if not emit_event({
                    "agent_event": "status",
                    "phase": "llm_reloaded",
                    "message": f"Qwen4 无审查主脑已热唤醒 ({load_info.get('elapsed', 0)}s)",
                }):
                    cancel_evt.set()
                    break

            if not emit_event({"agent_event": "step_start", "step": step_no, "max_steps": max_steps}):
                cancel_evt.set()
                break

            def _on_delta(rc: str, cc: str) -> None:
                delta_obj: dict[str, str] = {}
                if rc:
                    delta_obj["reasoning_content"] = rc
                if cc and "<tool_call>" not in cc and "</tool_call>" not in cc:
                    delta_obj["content"] = cc
                if delta_obj:
                    ok = emit_event({"choices": [{"index": 0, "delta": delta_obj}]})
                    if not ok:
                        cancel_evt.set()

            turn = _call_llama_turn(
                messages=msgs,
                model_alias=model_alias,
                temperature=temperature,
                top_p=top_p,
                max_tokens=max_tokens,
                reasoning_effort=effort,
                on_delta=_on_delta,
                enter_active_fn=enter_active_fn,
                exit_active_fn=exit_active_fn,
            )

            u = turn.get("usage") or {}
            total_prompt_tokens += int(u.get("prompt_tokens") or 0)
            total_completion_tokens += int(u.get("completion_tokens") or 0)

            tcs = turn.get("tool_calls") or []
            asst_text = turn.get("content") or ""
            if asst_text.strip():
                final_text_accum.append(asst_text.strip())

            if not tcs:
                break

            if asst_text.strip():
                emit_event({"choices": [{"index": 0, "delta": {"content": "\n\n"}}]})

            msgs.append({
                "role": "assistant",
                "content": asst_text or "",
                "tool_calls": tcs,
            })

            pending_visions: list[tuple[str, str]] = []

            for tc_idx, tc in enumerate(tcs):
                if cancel_evt.is_set():
                    break
                call_id = tc["id"]
                fn_name = tc["function"]["name"]
                raw_arg_str = tc["function"].get("arguments") or "{}"
                title = TOOL_TITLES.get(fn_name, fn_name)
                next_fn = tcs[tc_idx + 1]["function"]["name"] if (tc_idx + 1 < len(tcs)) else ""

                try:
                    parsed_args = _safe_parse_args(raw_arg_str)
                except Exception as e:
                    err_res = {"ok": False, "error": f"工具参数 JSON 解析失败: {e}"}
                    msgs.append({"role": "tool", "tool_call_id": call_id, "name": fn_name, "content": json.dumps(err_res, ensure_ascii=False)})
                    emit_event({"agent_event": "tool_done", "call_id": call_id, "tool": fn_name, "title": title, "ok": False, "error": err_res["error"]})
                    continue

                if not emit_event({
                    "agent_event": "tool_start",
                    "call_id": call_id,
                    "tool": fn_name,
                    "title": title,
                    "args": parsed_args,
                }):
                    cancel_evt.set()
                    break

                t_tool = time.time()

                def _progress_cb(stage_txt: str, pct: int, el_s: float) -> None:
                    ok = emit_event({
                        "agent_event": "tool_progress",
                        "call_id": call_id,
                        "tool": fn_name,
                        "title": title,
                        "stage": stage_txt,
                        "pct": pct,
                        "elapsed_s": el_s,
                    })
                    if not ok:
                        cancel_evt.set()

                try:
                    if fn_name == "list_studio_assets":
                        tool_res, media_items, vis_list = _exec_list_assets(parsed_args, registry)
                    elif fn_name == "tts_speak":
                        tool_res, media_items, vis_list = _exec_tts_speak(parsed_args, registry)
                    elif fn_name == "generate_image":
                        tool_res, media_items, vis_list = _exec_generate_image(
                            parsed_args, registry, unload_model_fn, _progress_cb, cancel_evt,
                            keep_comfy_vram=(next_fn == "generate_image"),
                        )
                    elif fn_name == "generate_video":
                        if next_fn != "generate_image":
                            pass
                        tool_res, media_items, vis_list = _exec_generate_video(parsed_args, registry, unload_model_fn, _progress_cb, cancel_evt)
                    elif fn_name == "inspect_visual":
                        tool_res, media_items, vis_list = _exec_inspect_visual(parsed_args, registry)
                    else:
                        tool_res, media_items, vis_list = {"ok": False, "error": f"未知工具: {fn_name}"}, [], []
                except InterruptedError as ie:
                    cancel_evt.set()
                    _free_comfy_vram_keep_ram()
                    tool_res, media_items, vis_list = {"ok": False, "error": str(ie)}, [], []
                except Exception as exc:
                    _free_comfy_vram_keep_ram()
                    tool_res, media_items, vis_list = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}, [], []

                dt_tool = round(time.time() - t_tool, 1)
                if media_items:
                    all_media.extend(media_items)
                if vis_list:
                    pending_visions.extend(vis_list)

                step_rec = {
                    "call_id": call_id,
                    "tool": fn_name,
                    "title": title,
                    "ok": bool(tool_res.get("ok")),
                    "elapsed_s": dt_tool,
                    "error": tool_res.get("error", ""),
                    "media": media_items,
                }
                step_logs.append(step_rec)

                if not emit_event({
                    "agent_event": "tool_done",
                    **step_rec,
                    "asset_catalog": registry.items,
                    "result": {k: v for k, v in tool_res.items() if k != "srt"},
                }):
                    cancel_evt.set()
                    break

                msgs.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "name": fn_name,
                    "content": json.dumps(tool_res, ensure_ascii=False),
                })

            if pending_visions and not cancel_evt.is_set():
                v_parts: list[dict[str, Any]] = []
                notes: list[str] = []
                for b64_url, caption in pending_visions[:4]:
                    v_parts.append({"type": "image_url", "image_url": {"url": b64_url}})
                    notes.append(caption)
                v_parts.append({
                    "type": "text",
                    "text": "[系统自动视觉审片回传]\n" + "\n".join(notes) + "\n请结合每张图的 `#编号` 向用户简明点评各自视觉亮点；若用户此前只要求先看候选图，在此停下让用户挑选 `#编号`（不要擅自替用户拍板继续生成视频）；若用户本轮已明确要求一条龙连出视频，则继续调用下一步工具。",
                })
                msgs.append({"role": "user", "content": v_parts})
                emit_event({
                    "agent_event": "status",
                    "phase": "vision_check",
                    "message": "正在将生成画面回传至 Qwen4 多模态视觉头进行审片…",
                })

        total_elapsed = round(time.time() - t_session, 1)
        usage_summary = {
            "prompt_tokens": total_prompt_tokens,
            "completion_tokens": total_completion_tokens,
            "total_tokens": total_prompt_tokens + total_completion_tokens,
        }
        emit_event({
            "agent_event": "complete",
            "ok": not cancel_evt.is_set(),
            "elapsed_s": total_elapsed,
            "media": all_media,
            "asset_catalog": registry.items,
            "steps": step_logs,
            "usage": usage_summary,
        })
        return {
            "ok": not cancel_evt.is_set(),
            "cancelled": cancel_evt.is_set(),
            "content": "\n\n".join(final_text_accum),
            "media": all_media,
            "asset_catalog": registry.items,
            "steps": step_logs,
            "elapsed_s": total_elapsed,
            "usage": usage_summary,
        }
    finally:
        _harness_lock.release()
