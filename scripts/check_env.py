#!/usr/bin/env python3
"""Colab 远端运行时环境与硬件自检脚本。

推荐用法（即用即毁，跑完自动停机释放算力）：
    colab run scripts/check_env.py
    colab run --gpu T4 scripts/check_env.py
    colab run --gpu L4 scripts/check_env.py
    colab run --gpu A100 --high-mem scripts/check_env.py
"""

import os
import platform
import shutil
import subprocess
import sys


def get_memory_gb() -> str:
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    kb = int(line.split()[1])
                    return f"{kb / (1024 ** 2):.2f} GB"
    except OSError:
        pass
    return "未知"


def check_gpu() -> None:
    print("\n=== GPU 检测 ===")
    nvidia_smi = shutil.which("nvidia-smi")
    if nvidia_smi:
        result = subprocess.run(
            [
                nvidia_smi,
                "--query-gpu=name,memory.total,driver_version",
                "--format=csv,noheader",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            print("nvidia-smi:", result.stdout.strip())
        else:
            print("nvidia-smi 调用失败:", result.stderr.strip() or "无 GPU")
    else:
        print("未检测到 nvidia-smi（当前可能是 CPU 或 TPU 运行时）")

    try:
        import torch

        print(f"PyTorch: {torch.__version__} | CUDA 可用: {torch.cuda.is_available()}")
        if torch.cuda.is_available():
            for idx in range(torch.cuda.device_count()):
                props = torch.cuda.get_device_properties(idx)
                print(
                    f"  GPU {idx}: {props.name} | 显存: {props.total_memory / (1024 ** 3):.2f} GB"
                )
    except ImportError:
        print("PyTorch: 未安装")


def check_tpu() -> None:
    tpu_env = {
        k: v
        for k, v in os.environ.items()
        if any(tag in k.upper() for tag in ("TPU", "XRT_TPU", "PJRT_DEVICE"))
    }
    if tpu_env:
        print("\n=== TPU 环境变量 ===")
        for k, v in sorted(tpu_env.items()):
            print(f"  {k}={v}")


def main() -> None:
    print("=== Colab 运行时基础信息 ===")
    print(f"主机名: {platform.node()}")
    print(f"系统: {platform.system()} {platform.release()} ({platform.machine()})")
    print(f"Python: {sys.version.split()[0]}")
    print(f"工作目录: {os.getcwd()}")
    print(f"CPU 核心数: {os.cpu_count()}")
    print(f"系统内存: {get_memory_gb()}")

    disk = shutil.disk_usage("/content" if os.path.exists("/content") else ".")
    print(
        f"磁盘空间: 可用 {disk.free / (1024 ** 3):.2f} GB / 总计 {disk.total / (1024 ** 3):.2f} GB"
    )

    check_gpu()
    check_tpu()
    print("\n自检完成。")


if __name__ == "__main__":
    main()
