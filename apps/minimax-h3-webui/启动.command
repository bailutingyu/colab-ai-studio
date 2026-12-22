#!/bin/bash
cd "$(dirname "$0")"
# 优先用系统自带的 /usr/bin/python3。
# 坑：Homebrew 的 python3 3.14.7 在这台机器上，urllib 连任何非回环地址都会抛
# OSError [Errno 57] Socket is not connected（连公网则是 Bad file descriptor），
# 而本机回环正常、裸 socket 连同一地址也正常 —— 问题出在 http.client 层。
# 后果就是网页能开，但一律「连不上 ComfyUI」。系统 3.9.6 没这毛病，
# 项目本身只要求 3.9+，所以把它排在最前面。
for PY in /usr/bin/python3 python3 python; do
  if command -v "$PY" >/dev/null 2>&1; then exec "$PY" run.py "$@"; fi
done
echo "找不到 Python 3"; read -r; exit 1
