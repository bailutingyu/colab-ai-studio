#!/usr/bin/env python3
"""联系表：把一条成片按每秒 4 帧铺成一张大图，一眼查分身、复制体、闪变、乱码字。

    python3 contact_sheet.py seg01.mp4               # 输出 seg01_sheet.jpg
    python3 contact_sheet.py *.mp4 --fps 4 --cols 8

为什么是每秒 4 帧：分身（同一个人突然多出一个、主角被复制到画面另一边）常常只持续
半秒到一秒，每秒 1 帧会漏；4 帧在一张图里还看得过来。大批量时实测约 12% 的段有分身，
只看首尾帧或随手拖进度条都抓不全。需要 ffmpeg。
"""
from __future__ import annotations

import argparse
import math
import subprocess
import sys
from pathlib import Path


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                          "-of", "csv=p=0", str(path)], capture_output=True, text=True).stdout
    return float(out.strip() or 0)


def main() -> int:
    ap = argparse.ArgumentParser(description="成片联系表（查分身 / 复制体）")
    ap.add_argument("videos", nargs="+", type=Path)
    ap.add_argument("--fps", type=float, default=4.0)
    ap.add_argument("--cols", type=int, default=8)
    ap.add_argument("--width", type=int, default=240, help="每格宽度（像素）")
    args = ap.parse_args()
    for v in args.videos:
        n = max(1, math.ceil(duration(v) * args.fps))
        rows = math.ceil(n / args.cols)
        out = v.with_name(v.stem + "_sheet.jpg")
        vf = (f"fps={args.fps},scale={args.width}:-2,"
              f"drawtext=text='%{{pts\\:hms}}':x=4:y=4:fontsize=14:fontcolor=white:box=1:boxcolor=black@0.5,"
              f"tile={args.cols}x{rows}:padding=2:margin=2")
        r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(v), "-vf", vf,
                            "-frames:v", "1", "-q:v", "3", str(out)], capture_output=True, text=True)
        if r.returncode:
            # 有的 ffmpeg 没编 drawtext（缺 freetype），去掉时间戳再来一次
            vf = f"fps={args.fps},scale={args.width}:-2,tile={args.cols}x{rows}:padding=2:margin=2"
            r = subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(v), "-vf", vf,
                                "-frames:v", "1", "-q:v", "3", str(out)], capture_output=True, text=True)
        print(("✅ " if not r.returncode else "❌ ") + (str(out) if not r.returncode else f"{v.name}：{r.stderr.strip()[:200]}"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
