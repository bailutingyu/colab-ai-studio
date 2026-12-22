#!/usr/bin/env python3
"""首帧预处理：居中裁到目标画幅比例，再缩放到 H3 的原生尺寸。

    python3 prep_frames.py 原图目录 输出目录                 # 默认竖版 768×1344
    python3 prep_frames.py 原图目录 输出目录 --size 1344x768 # 横版
    python3 prep_frames.py a.png b.png -o 输出目录

为什么要它：生图工具给的「9:16」往往不是精确比例（常见 941×1672、887×1774），
直接喂给图生会被工作台再缩放一次、画面轻微变形；居中裁掉多出来的一点再缩，比拉伸更保真。
图生的首帧分辨率和出片分辨率逐像素一致时最稳。需要 Pillow（pip install pillow）。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

try:
    from PIL import Image
except ImportError:
    sys.exit("需要 Pillow：pip install pillow")

EXTS = {".png", ".jpg", ".jpeg", ".webp"}


def fit(im: Image.Image, w: int, h: int) -> Image.Image:
    sw, sh = im.size
    want = w / h
    if sw / sh > want:                     # 太宽 → 裁两边
        nw = round(sh * want)
        box = ((sw - nw) // 2, 0, (sw - nw) // 2 + nw, sh)
    else:                                  # 太高 → 裁上下
        nh = round(sw / want)
        box = (0, (sh - nh) // 2, sw, (sh - nh) // 2 + nh)
    return im.crop(box).resize((w, h), Image.LANCZOS)


def main() -> int:
    ap = argparse.ArgumentParser(description="首帧居中裁切 + 缩放到 H3 原生尺寸")
    ap.add_argument("inputs", nargs="+", type=Path, help="图片或目录；最后一个是输出目录（除非给了 -o）")
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("--size", default="768x1344", help="宽x高，默认 768x1344（竖）；横版 1344x768")
    args = ap.parse_args()
    w, h = (int(x) for x in args.size.lower().split("x"))
    srcs, out = list(args.inputs), args.out
    if out is None:
        if len(srcs) < 2:
            ap.error("要给输出目录：最后一个参数，或 -o")
        out = srcs.pop()
    files = []
    for s in srcs:
        files += sorted(p for p in s.iterdir() if p.suffix.lower() in EXTS) if s.is_dir() else [s]
    if not files:
        print("没有找到图片", file=sys.stderr)
        return 1
    out.mkdir(parents=True, exist_ok=True)
    for f in files:
        im = Image.open(f).convert("RGB")
        dest = out / (f.stem + ".png")
        fit(im, w, h).save(dest)
        print(f"✅ {f.name} {im.size[0]}×{im.size[1]} → {dest} ({w}×{h})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
