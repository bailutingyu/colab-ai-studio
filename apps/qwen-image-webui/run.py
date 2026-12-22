#!/usr/bin/env python3
"""Qwen Image 2.1 · 图像工坊 —— 启动入口。

用法：
    python3 run.py                       # 起服务并自动开浏览器
    python3 run.py --port 9000           # 换端口
    python3 run.py --comfy http://127.0.0.1:8188   # 顺手改 ComfyUI 地址
    python3 run.py --no-browser          # 不自动开浏览器（systemd 用）

只依赖 Python 3.9+ 标准库，不用 pip 装任何东西。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import server  # noqa: E402


def main() -> int:
    if sys.version_info < (3, 9):
        print(f"需要 Python 3.9 或更高版本，当前是 {sys.version.split()[0]}")
        return 1
    ap = argparse.ArgumentParser(description="Qwen Image 2.1 · 图像工坊")
    ap.add_argument("--port", type=int, default=None, help="网页端口（默认 8907）")
    ap.add_argument("--comfy", default="", help="ComfyUI 地址，如 http://127.0.0.1:8188")
    ap.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    args = ap.parse_args()

    if args.comfy:
        cfg = server.load_config()
        url = args.comfy.strip().rstrip("/")
        cfg["comfyui_url"] = url if url.startswith(("http://", "https://")) else "http://" + url
        server.save_config(cfg)

    server.serve(port=args.port, open_browser=not args.no_browser)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
