#!/usr/bin/env python3
"""逐窗口响度：每 0.4 秒算一个 dBFS，定位「哪一秒有声音」。

    python3 loudness_windows.py seg01.mp4                 # 打印全部窗口
    python3 loudness_windows.py seg01.mp4 --from 11 --to 15

用来给转写结果定性：转写里有剧本外的话、且那几秒 dBFS 高（说话约 -8～-20），才是真·多余人声；
转写有字但那段很安静（-50 以下是安静室内底噪），多半是 whisper 幻觉。只依赖标准库 + ffmpeg。
"""
from __future__ import annotations

import argparse
import array
import math
import subprocess
import sys
from pathlib import Path

RATE = 16000


def main() -> int:
    ap = argparse.ArgumentParser(description="每 0.4 秒一格的 dBFS")
    ap.add_argument("video", type=Path)
    ap.add_argument("--win", type=float, default=0.4)
    ap.add_argument("--from", dest="t0", type=float, default=0.0)
    ap.add_argument("--to", dest="t1", type=float, default=1e9)
    args = ap.parse_args()
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(args.video), "-vn", "-ac", "1",
                          "-ar", str(RATE), "-f", "s16le", "-"], capture_output=True, check=True).stdout
    pcm = array.array("h", raw)
    if sys.byteorder == "big":
        pcm.byteswap()
    step = int(RATE * args.win)
    for i in range(0, len(pcm), step):
        t = i / RATE
        if t < args.t0 or t > args.t1:
            continue
        chunk = pcm[i:i + step]
        rms = math.sqrt(sum(x * x for x in chunk) / max(1, len(chunk)))
        db = 20 * math.log10(rms / 32768) if rms else -120.0
        bar = "█" * max(0, int((db + 60) / 2))
        print(f"{t:6.1f}s  {db:6.1f} dBFS  {bar}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
