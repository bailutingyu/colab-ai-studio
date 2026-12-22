#!/usr/bin/env python3
"""台词验收：逐段把成片音轨转写成文字，和期望台词比——相似度 + 字数差两个指标。

    python3 check_lines.py seg01.mp4 "三百年道行毁在这一头塌毛上"
    python3 check_lines.py lines.json          # {"seg01.mp4": "台词", "seg02.mp4": "", ...}

期望台词给空串 = 这段本该没人说话，用来查多余人声。
输出每段：相似度（≥75% 过）、字数差（转写字数 − 台词字数，> 3 判「多念了」）、转写原文。
有不达标的段退出码为 1。

转写后端自动选：Apple 芯片的 Mac 用 mlx-whisper（uvx 零安装），否则用 PATH 上的 whisper
（pip install openai-whisper）。都没有就报错退出。需要 ffmpeg。
判读规则（whisper 自己的幻觉怎么认、为什么要逐段转）见 SKILL.md。
"""
from __future__ import annotations

import json
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from difflib import SequenceMatcher
from pathlib import Path

# 中性提示词。别把剧本原文塞进去：实测会让转写说完第一个分句就截断（42 段里最低 24%）。
PROMPT = "以下是普通话的句子。"
PASS_RATIO = 0.75
# 18 段标定：正常段字数差落在 −3～+1，真有多余人声的段是 +6
EXTRA_CHARS = 3


def han(s: str) -> str:
    """只留汉字：同音字、标点、阿拉伯数字都不该算成「念错」。"""
    return re.sub(r"[^一-鿿]", "", s)


def to_wav(video: Path, tmp: Path) -> Path:
    wav = tmp / (video.stem + ".wav")
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1",
                    "-ar", "16000", str(wav)], check=True)
    return wav


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    try:
        return float(out.strip())
    except ValueError:
        return 0.0


def backend() -> list[str]:
    if platform.system() == "Darwin" and platform.machine() == "arm64" and shutil.which("uvx"):
        return ["uvx", "--from", "mlx-whisper", "mlx_whisper",
                "--model", "mlx-community/whisper-large-v3-turbo"]
    if shutil.which("whisper"):
        return ["whisper", "--model", "large-v3-turbo"]
    sys.exit("没有可用的 whisper：Apple 芯片 Mac 装 uv（brew install uv），其它机器 pip install openai-whisper")


def transcribe(wav: Path, tmp: Path, cmd: list[str], limit: float) -> str:
    subprocess.run([*cmd, str(wav), "--language", "zh", "--initial-prompt", PROMPT,
                    "--output-dir", str(tmp), "--output-format", "json", "--verbose", "False"],
                   capture_output=True, text=True)
    got = tmp / (wav.stem + ".json")
    if not got.exists():
        return ""
    segs = json.loads(got.read_text("utf-8")).get("segments") or []
    # 时间戳超出片长的段是 whisper 幻觉（静音 / 纯音效段常见），不算
    return "".join(s.get("text", "") for s in segs if not limit or float(s.get("start", 0)) < limit)


def main() -> int:
    args = sys.argv[1:]
    if len(args) == 2 and not args[0].endswith(".json"):
        pairs = {args[0]: args[1]}
        root = Path.cwd()
    elif len(args) == 1 and args[0].endswith(".json"):
        root = Path(args[0]).resolve().parent
        pairs = json.loads(Path(args[0]).read_text("utf-8"))
    else:
        print(__doc__)
        return 2
    cmd = backend()
    bad = 0
    with tempfile.TemporaryDirectory() as t:
        tmp = Path(t)
        for name, expect in pairs.items():
            video = (root / name).expanduser()
            got = transcribe(to_wav(video, tmp), tmp, cmd, duration(video))
            a, b = han(expect), han(got)
            ratio = SequenceMatcher(None, a, b).ratio() if a else (1.0 if not b else 0.0)
            extra = len(b) - len(a)
            ok = ratio >= PASS_RATIO and extra <= EXTRA_CHARS
            bad += not ok
            mark = "✅" if ok else ("⚠️" if ratio >= 0.5 and extra <= EXTRA_CHARS else "❌")
            print(f"{mark} {video.name}  相似度 {ratio:.0%}  字数差 {extra:+d}")
            print(f"   期望：{expect or '（应无人声）'}")
            print(f"   转写：{got.strip() or '（空）'}")
    print("✅ 全部达标" if not bad else f"⚠️ {bad} 段要复核：先按 SKILL.md 排除 whisper 幻觉，再决定重跑")
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
