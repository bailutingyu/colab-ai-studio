#!/usr/bin/env python3
"""在 Google Colab GPU (首选 96 GB RTX PRO 6000 / G4) 上一键部署「AI 创作工坊 · 统一线上版」：

一套共享 ComfyUI 后端 (127.0.0.1:8188) + 两大原版 WebUI + 统一网关外壳 (127.0.0.1:18899) + 公网 HTTPS：
1. 图像创作 · Qwen Image 2.1 (QwenImage-WebUI, 127.0.0.1:8907)
   - G4 / >=45 GB 显存自动默认「满血 BF16」三件套 (30.2 GB)，磁盘宽裕时一并备好 INT8 版方便随时切换；
   - <45 GB 显存自动选用 INT8 版 (16.1 GB)。
2. 视频创作 · MiniMax H3 (MiniMaxH3-WebUI, 127.0.0.1:8899)
   - ComfyUI + Pika 6 步 + 可选 Ref2VA 参考生 + 条件部署 `sfumato-ai/tela` v0.4.34 (Blackwell NVFP4)。
3. 统一创作工坊 WebUI 外壳 + 共享显存/内存一键切换控制 (127.0.0.1:18899 -> 单一公网 HTTPS + Basic Auth)：
   - 顶部极简导航栏一键无缝切换「图像创作 ↔ 视频创作」（双 iframe 保活，表单与画廊不丢状态）；
   - 实时显存 (VRAM) / 内存 (RAM) / GPU 利用率 / ComfyUI 队列监控；
   - 支持「切页自动清显存」与「手动一键清显存」（安全检查 ComfyUI 队列空闲后调 `/free` 卸载模型与缓存，绝不打断正在生成的任务）；
   - 流式反代完整透传 HTTP Range 与 gzip，视频拖拽播放零卡顿、原版 WebUI 源码零修改。
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

COMFY_DIR = Path("/content/ComfyUI")
H3_WEBUI_DIR = Path("/content/MiniMaxH3-WebUI")
QI_WEBUI_DIR = Path("/content/QwenImage-WebUI")
WORK_ROOT = Path("/content/studio_workspace")
TELA_DIR = WORK_ROOT / "tela"

DRIVE_H3_ROOT = Path("/content/drive/MyDrive/colab-minimax-h3")
DRIVE_QI_ROOT = Path("/content/drive/MyDrive/colab-qwen-image-2.1")
INFO_FILE = Path("/content/studio_live_info.json")

HF_COMFY_H3 = "Comfy-Org/MiniMax-H3"
HF_LIGHTX2V = "lightx2v/Minimax-h3-Turbo"
HF_TELA_NVFP4 = "sfumato-ai/MiniMax-H3-NVFP4"
HF_QWEN_IMAGE = "Comfy-Org/Qwen-Image-2.1"

TELA_VERSION = "v0.5.25"
TELA_TAR_URL_CU134 = f"https://github.com/sfumato-ai/tela/releases/download/{TELA_VERSION}/tela-linux-x86_64-cu134.tar.gz"
TELA_TAR_URL_CU128 = f"https://github.com/sfumato-ai/tela/releases/download/{TELA_VERSION}/tela-linux-x86_64-cu128.tar.gz"
TELA_TAR_URL = TELA_TAR_URL_CU134
CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64"

COMFY_PORT = 8188
H3_WEBUI_PORT = 8899
QI_WEBUI_PORT = 8907
GATEWAY_PORT = 18899


def log(msg: str) -> None:
    print(f"[studio {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run_cmd(cmd: list[str], cwd: Path | None = None, check: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, text=True, check=check)


def detect_gpu() -> dict:
    info = {
        "name": "Unknown",
        "vram_total_mib": 0,
        "driver": "",
        "compute_cap": "",
        "sm_arch": 0,
        "tela_supported": False,
        "blackwell_nvfp4": False,
    }
    if shutil.which("nvidia-smi"):
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.total,driver_version,compute_cap",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 4:
                info["name"] = parts[0]
                info["vram_total_mib"] = int(float(parts[1]))
                info["driver"] = parts[2]
                info["compute_cap"] = parts[3]
                try:
                    major, minor = parts[3].split(".")[:2]
                    sm = int(major) * 10 + int(minor)
                    info["sm_arch"] = sm
                    info["tela_supported"] = sm in (86, 89, 120, 121)
                    info["blackwell_nvfp4"] = sm in (120, 121)
                except ValueError:
                    pass
    return info


def get_public_ip() -> str:
    for url in ("https://api.ipify.org", "https://ifconfig.me/ip"):
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return r.read().decode().strip()
        except Exception:
            continue
    return "unknown"


def download_url(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.stat().st_size > 0:
        return
    t0 = time.time()
    log(f"下载 {dst.name} ...")
    run_cmd(["curl", "-fL", "--retry", "3", "-sS", "-o", str(dst), url])
    mb = dst.stat().st_size / (1024**2)
    log(f"下载完成: {dst.name} ({mb:.1f} MB, {time.time() - t0:.1f}s)")


def ensure_hf_model(
    repo_id: str,
    repo_file: str,
    target_path: Path,
    approx_gb: float = 0.5,
    drive_roots: tuple[Path, ...] = (DRIVE_H3_ROOT, DRIVE_QI_ROOT),
) -> str:
    """优先复用本地盘 -> 其次命中 Google Drive -> 否则走 HF Xet 高速拉取。"""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    min_bytes = max(int((approx_gb - 0.3) * 1024**3), 10 * 1024 * 1024)
    if target_path.exists() and target_path.stat().st_size >= min_bytes:
        log(f"复用本地模型: {target_path.name} ({target_path.stat().st_size / 1024**3:.2f} GB)")
        return "local"

    rel_sub = Path(target_path.parent.name) / target_path.name
    for droot in drive_roots:
        drive_candidate = droot / "models" / rel_sub
        if drive_candidate.exists() and drive_candidate.stat().st_size >= min_bytes:
            t0 = time.time()
            total_gb = drive_candidate.stat().st_size / (1024**3)
            log(f"命中 Google Drive 缓存，拷贝 {target_path.name} ({total_gb:.2f} GB)...")
            tmp = target_path.with_suffix(".part")
            with open(drive_candidate, "rb") as sf, open(tmp, "wb") as df:
                copied = 0
                last_beat = time.time()
                while True:
                    buf = sf.read(32 * 1024 * 1024)
                    if not buf:
                        break
                    df.write(buf)
                    copied += len(buf)
                    if time.time() - last_beat >= 20:
                        dt = time.time() - t0
                        log(f"  Drive 拷贝进度: {copied / 1024**3:.2f}/{total_gb:.2f} GB (~{(copied / 1024**2) / max(dt, 0.1):.0f} MB/s)")
                        last_beat = time.time()
            tmp.replace(target_path)
            log(f"Drive 拷贝完成: {target_path.name} ({time.time() - t0:.1f}s)")
            return "google_drive"

    os.environ["HF_XET_HIGH_PERFORMANCE"] = "1"
    from huggingface_hub import hf_hub_download

    hf_token = os.environ.get("HF_TOKEN") or False
    stage = WORK_ROOT / "hf_stage"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    log(f"从 Hugging Face 拉取 {repo_id}/{repo_file} (约 {approx_gb:.2f} GB)...")

    stop_evt = threading.Event()

    def _beat() -> None:
        while not stop_evt.wait(20):
            sz = sum(p.stat().st_size for p in stage.rglob("*") if p.is_file())
            dt = time.time() - t0
            log(f"  [{target_path.name}] 已写入 {sz / 1024**3:.2f} GB | {dt:.0f}s | ~{(sz / 1024**2) / max(dt, 0.1):.0f} MB/s")

    mon = threading.Thread(target=_beat, daemon=True)
    mon.start()
    try:
        downloaded = Path(
            hf_hub_download(
                repo_id=repo_id,
                filename=repo_file,
                local_dir=str(stage),
                token=hf_token,
            )
        )
    finally:
        stop_evt.set()
        mon.join(timeout=2)

    shutil.move(str(downloaded), str(target_path))
    shutil.rmtree(stage, ignore_errors=True)
    gb = target_path.stat().st_size / (1024**3)
    dt = time.time() - t0
    log(f"模型就绪: {target_path.name} ({gb:.2f} GB, 耗时 {dt:.1f}s, 均速 {gb * 1024 / max(dt, 0.1):.0f} MB/s)")
    return "huggingface"


def setup_comfyui() -> float:
    t0 = time.time()
    log("=== 1. 安装 / 准备最新版共享 ComfyUI 与核心插件 ===")
    WORK_ROOT.mkdir(parents=True, exist_ok=True)
    if not (COMFY_DIR / "main.py").exists():
        run_cmd(["git", "clone", "--depth", "1", "https://github.com/comfyanonymous/ComfyUI", str(COMFY_DIR)])
    else:
        log("复用已存在的 /content/ComfyUI")

    req_src = COMFY_DIR / "requirements.txt"
    req_filtered = WORK_ROOT / "comfy_reqs_no_torch.txt"
    lines = [
        ln for ln in req_src.read_text(encoding="utf-8").splitlines()
        if not re.match(r"^\s*(torch|torchvision|torchaudio)\b", ln)
    ]
    req_filtered.write_text("\n".join(lines) + "\n", encoding="utf-8")

    log("安装 ComfyUI 依赖与 huggingface_hub（保留系统 Blackwell PyTorch）...")
    run_cmd([sys.executable, "-m", "pip", "install", "-q", "-r", str(req_filtered), "huggingface_hub"])

    nodes_dir = COMFY_DIR / "custom_nodes"
    nodes_dir.mkdir(parents=True, exist_ok=True)
    plugins = [
        ("ComfyUI-H3-Motion-Context", "https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context", False),
        ("ComfyUI-KJNodes", "https://github.com/kijai/ComfyUI-KJNodes", True),
    ]
    for dirname, repo_url, has_reqs in plugins:
        pdir = nodes_dir / dirname
        if not pdir.exists():
            log(f"安装插件 {dirname} ...")
            res = subprocess.run(["git", "clone", "--depth", "1", repo_url, str(pdir)], check=False)
            if res.returncode == 0 and has_reqs and (pdir / "requirements.txt").exists():
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-q", "-r", str(pdir / "requirements.txt")],
                    check=False,
                )

    install_sageattention()
    return round(time.time() - t0, 1)


def install_sageattention() -> bool:
    """为 ComfyUI (KJNodes PathchSageAttentionKJ) 编译安装 SageAttention 2.2 (适配 PyTorch 2.14+ C++20 / SM120 Blackwell)。"""
    chk = subprocess.run([sys.executable, "-c", "import sageattention"], capture_output=True, text=True)
    if chk.returncode == 0:
        log("复用已安装的 sageattention")
        return True
    log("编译安装 SageAttention 2.2 (C++20 / 当前 GPU 架构)...")
    src_dir = WORK_ROOT / "SageAttention"
    if src_dir.exists():
        shutil.rmtree(src_dir, ignore_errors=True)
    arch = "12.0"
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"],
            capture_output=True, text=True, check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            arch = r.stdout.strip().splitlines()[0].strip()
    except Exception:
        pass
    cl = subprocess.run(["git", "clone", "--depth", "1", "https://github.com/thu-ml/SageAttention.git", str(src_dir)], check=False)
    if cl.returncode == 0 and (src_dir / "setup.py").exists():
        sp = src_dir / "setup.py"
        sp.write_text(sp.read_text(encoding="utf-8").replace("c++17", "c++20"), encoding="utf-8")
        env = os.environ.copy()
        env.update({"TORCH_CUDA_ARCH_LIST": arch, "EXT_PARALLEL": "4", "NVCC_APPEND_FLAGS": "--threads 8", "MAX_JOBS": "8"})
        bd = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--no-build-isolation", "--no-deps", "-q", str(src_dir)],
            env=env, check=False,
        )
        if bd.returncode == 0:
            log(f"✅ SageAttention 2.2 编译安装成功 (arch={arch})")
            shutil.rmtree(src_dir, ignore_errors=True)
            return True
    log("⚠️ SageAttention 2.2 编译失败，回退安装 sageattention==1.0.6 (Triton)...")
    fb = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--no-deps", "sageattention==1.0.6"], check=False)
    return fb.returncode == 0


def setup_qwen_image_models(gpu: dict, with_both_precisions: bool = True) -> tuple[dict, dict]:
    log("=== 2A. 准备 Qwen Image 2.1 图像工坊核心权重 ===")
    models_root = COMFY_DIR / "models"
    sources: dict[str, str] = {}
    high_vram = gpu.get("vram_total_mib", 0) >= 45000

    # VAE 通用 bf16 (0.63 GB)
    vae_file = "vae/qwen_image_2.1_vae_bf16.safetensors"
    sources["qwen_image_2.1_vae_bf16.safetensors"] = ensure_hf_model(
        HF_QWEN_IMAGE, vae_file, models_root / vae_file, 0.63
    )

    if high_vram:
        # 96 GB G4 / 80 GB H100/A100 优先跑满血 BF16 (13.25 + 16.33 = 29.58 GB)
        default_models = {
            "unet": "qwen_image_2.1_bf16.safetensors",
            "clip": "qwen3vl_8b_bf16.safetensors",
            "vae": "qwen_image_2.1_vae_bf16.safetensors",
        }
        primary = [
            ("diffusion_models/qwen_image_2.1_bf16.safetensors", 13.25),
            ("text_encoders/qwen3vl_8b_bf16.safetensors", 16.33),
        ]
        secondary = [
            ("diffusion_models/qwen_image_2.1_int8_convrot.safetensors", 6.76),
            ("text_encoders/qwen3vl_8b_int8_convrot.safetensors", 8.71),
        ]
    else:
        default_models = {
            "unet": "qwen_image_2.1_int8_convrot.safetensors",
            "clip": "qwen3vl_8b_int8_convrot.safetensors",
            "vae": "qwen_image_2.1_vae_bf16.safetensors",
        }
        primary = [
            ("diffusion_models/qwen_image_2.1_int8_convrot.safetensors", 6.76),
            ("text_encoders/qwen3vl_8b_int8_convrot.safetensors", 8.71),
        ]
        secondary = []

    for rf, gb in primary:
        dst = models_root / rf
        sources[dst.name] = ensure_hf_model(HF_QWEN_IMAGE, rf, dst, gb)

    if with_both_precisions and secondary:
        free_gb = shutil.disk_usage("/content").free / (1024**3)
        if free_gb >= 145:
            log(f"本地盘宽裕（剩余 {free_gb:.1f} GB），顺便准备 INT8 备选档以便在网页端自由切换精度...")
            for rf, gb in secondary:
                dst = models_root / rf
                sources[dst.name] = ensure_hf_model(HF_QWEN_IMAGE, rf, dst, gb)
        else:
            log(f"本地盘剩余 {free_gb:.1f} GB，优先留足空间给 MiniMax-H3 与成片缓存，仅保留满血 BF16 档。")

    return sources, default_models


def setup_minimax_h3_models(gpu: dict, with_ref: bool) -> dict:
    log("=== 2B. 准备 MiniMax-H3 (Pika 6 步版) 视频工坊核心权重 ===")
    models_root = COMFY_DIR / "models"
    sources: dict[str, str] = {}

    if gpu["sm_arch"] in (89, 120, 121):
        clip_file = ("text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", 14.61)
    else:
        clip_file = ("text_encoders/qwen3vl_32b_minimax_h3_int8_convrot.safetensors", 25.28)

    plan = [
        (HF_COMFY_H3, "diffusion_models/minimax_h3_fl2va_int8_convrot.safetensors", models_root / "diffusion_models/minimax_h3_fl2va_int8_convrot.safetensors", 31.70),
        (HF_COMFY_H3, clip_file[0], models_root / clip_file[0], clip_file[1]),
        (HF_COMFY_H3, "vae/minimax_h3_video_vae_fp16.safetensors", models_root / "vae/minimax_h3_video_vae_fp16.safetensors", 4.85),
        (HF_COMFY_H3, "vae/minimax_h3_audio_vae_fp32.safetensors", models_root / "vae/minimax_h3_audio_vae_fp32.safetensors", 0.56),
        (HF_COMFY_H3, "loras/pika_h3_flex_fl2va_v1_bf16.safetensors", models_root / "loras/pika_h3_flex_fl2va_v1_bf16.safetensors", 1.82),
        (HF_COMFY_H3, "loras/pika_h3_flex_ref2va_v1_bf16.safetensors", models_root / "loras/pika_h3_flex_ref2va_v1_bf16.safetensors", 1.82),
    ]
    if with_ref:
        plan += [
            (HF_COMFY_H3, "diffusion_models/minimax_h3_ref2va_int8_convrot.safetensors", models_root / "diffusion_models/minimax_h3_ref2va_int8_convrot.safetensors", 31.70),
            (HF_LIGHTX2V, "minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors", models_root / "loras/minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors", 1.82),
        ]

    for repo, rf, dst, gb in plan:
        sources[dst.name] = ensure_hf_model(repo, rf, dst, gb)
    return sources


def setup_tela_if_supported(gpu: dict) -> dict:
    log("=== 3. 检查并按 GPU 架构条件部署 tela ===")
    if not gpu["tela_supported"]:
        msg = (
            f"当前 GPU ({gpu['name']}, sm_{gpu['sm_arch']}) 不在 tela 支持列表"
            "（仅支持 RTX 30/40/50 / L4 / RTX PRO 6000 G4: sm_86/89/120/121），自动跳过。"
        )
        log(msg)
        return {"installed": False, "supported": False, "reason": msg}

    log(f"当前 GPU ({gpu['name']}, sm_{gpu['sm_arch']}) 原生适配 tela {TELA_VERSION}！开始部署...")
    TELA_DIR.mkdir(parents=True, exist_ok=True)
    tela_bin = None
    for p in TELA_DIR.rglob("tela"):
        if p.is_file() and os.access(p, os.X_OK):
            tela_bin = p
            break

    if not tela_bin:
        drv_major = 0
        try:
            drv_major = int(str(gpu.get("driver") or "0").split(".")[0])
        except ValueError:
            pass
        cuda_tag = "cu134" if drv_major >= 580 else "cu128"
        tar_url = TELA_TAR_URL_CU134 if cuda_tag == "cu134" else TELA_TAR_URL_CU128
        tar_path = WORK_ROOT / f"tela-{TELA_VERSION}-linux-x86_64-{cuda_tag}.tar.gz"
        drive_tar = DRIVE_H3_ROOT / tar_path.name
        if drive_tar.exists() and drive_tar.stat().st_size > 100 * 1024 * 1024:
            log(f"命中 Google Drive 缓存: {drive_tar.name}")
            shutil.copy2(drive_tar, tar_path)
        else:
            download_url(tar_url, tar_path)
        with tarfile.open(tar_path, "r:gz") as tf:
            try:
                tf.extractall(TELA_DIR, filter="data")
            except TypeError:
                tf.extractall(TELA_DIR)
        tar_path.unlink(missing_ok=True)
        for p in TELA_DIR.rglob("tela"):
            if p.is_file() and os.access(p, os.X_OK):
                tela_bin = p
                break

    if not tela_bin:
        return {"installed": False, "supported": True, "reason": "解压后未找到 tela 可执行文件"}

    # ComfyUI 与 Tela 高规格统一共用 fl2va_int8 + ref2va_int8（不再重复下载 NVFP4 副本省出 24 GB 空间）
    nvfp4_source = "shared_high_spec_int8"

    env = os.environ.copy()
    env["TELA_MODELS"] = str(COMFY_DIR / "models")
    env["COMFYUI_MODELS"] = str(COMFY_DIR / "models")
    doc = subprocess.run([str(tela_bin), "doctor"], env=env, capture_output=True, text=True, check=False)
    log("tela doctor 输出:\n" + (doc.stdout or doc.stderr)[-1000:])

    return {
        "installed": True,
        "supported": True,
        "version": TELA_VERSION,
        "binary": str(tela_bin),
        "models_dir": str(COMFY_DIR / "models"),
        "blackwell_nvfp4_source": nvfp4_source,
        "doctor_ok": doc.returncode == 0,
        "doctor_summary": (doc.stdout or doc.stderr)[-800:],
    }


def start_comfyui() -> int:
    log("=== 4. 启动共享 ComfyUI 后端 (127.0.0.1:8188) ===")
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{COMFY_PORT}/system_stats", timeout=2) as r:
            if r.status == 200:
                log("复用已在运行的 ComfyUI (8188)")
                return 0
    except Exception:
        pass

    log_file = WORK_ROOT / "comfyui.log"
    fh = open(log_file, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, "main.py", "--listen", "127.0.0.1", "--port", str(COMFY_PORT)],
        cwd=str(COMFY_DIR),
        stdin=subprocess.DEVNULL,
        stdout=fh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    t0 = time.time()
    while time.time() - t0 < 120:
        if proc.poll() is not None:
            fh.close()
            tail = log_file.read_text(encoding="utf-8", errors="replace")[-2500:]
            raise RuntimeError(f"ComfyUI 启动失败 (exit={proc.returncode}):\n{tail}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{COMFY_PORT}/system_stats", timeout=2) as r:
                if r.status == 200:
                    data = json.loads(r.read().decode())
                    ver = (data.get("system") or {}).get("comfyui_version", "?")
                    log(f"ComfyUI 就绪！版本 {ver}，耗时 {time.time() - t0:.1f}s")
                    fh.close()
                    return proc.pid
        except Exception:
            time.sleep(2)

    fh.close()
    raise TimeoutError("等待 ComfyUI 启动超时 (120s)")


def setup_and_start_qwen_image_webui(webui_zip: Path, default_models: dict) -> int:
    log("=== 5A. 部署并启动 QwenImage-WebUI 图像工坊 (127.0.0.1:8907) ===")
    if not webui_zip.exists():
        drive_zip = DRIVE_QI_ROOT / "QwenImage-WebUI-colab.zip"
        if drive_zip.exists():
            shutil.copy2(drive_zip, webui_zip)
        else:
            raise FileNotFoundError(f"找不到 QwenImage-WebUI 打包文件: {webui_zip}")

    QI_WEBUI_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(webui_zip, "r") as zf:
        zf.extractall(QI_WEBUI_DIR)

    cfg_path = QI_WEBUI_DIR / "config.json"
    cfg = {
        "comfyui_url": f"http://127.0.0.1:{COMFY_PORT}",
        "port": QI_WEBUI_PORT,
        "bind": "127.0.0.1",
        "allow_from": [],
        "models": default_models,
        "last_params": {},
    }
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    # 重启以应用新配置与最新代码
    subprocess.run(f"pkill -f '{QI_WEBUI_DIR}/run.py' || true", shell=True)
    time.sleep(0.5)
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{QI_WEBUI_PORT}/api/meta", timeout=2) as r:
            if r.status == 200:
                log("复用已在运行的 QwenImage-WebUI (8907)")
                return 0
    except Exception:
        pass

    log_file = WORK_ROOT / "qwen_image_webui.log"
    fh = open(log_file, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(QI_WEBUI_DIR / "run.py"), "--no-browser", "--port", str(QI_WEBUI_PORT)],
        cwd=str(QI_WEBUI_DIR),
        stdin=subprocess.DEVNULL,
        stdout=fh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    t0 = time.time()
    while time.time() - t0 < 30:
        if proc.poll() is not None:
            fh.close()
            tail = log_file.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"QwenImage-WebUI 启动失败:\n{tail}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{QI_WEBUI_PORT}/api/meta", timeout=3) as r:
                if r.status == 200:
                    meta = json.loads(r.read().decode("utf-8"))
                    log(
                        f"QwenImage-WebUI 就绪！(http://127.0.0.1:{QI_WEBUI_PORT}, {time.time() - t0:.1f}s) "
                        f"| ok={meta.get('ok')} | unet={meta.get('models', {}).get('unet', {}).get('name')} "
                        f"({meta.get('models', {}).get('unet', {}).get('present')})"
                    )
                    fh.close()
                    return proc.pid
        except Exception:
            time.sleep(1)

    fh.close()
    raise TimeoutError("等待 QwenImage-WebUI 启动超时")


def setup_and_start_h3_webui(webui_zip: Path) -> int:
    log("=== 5B. 部署并启动 MiniMaxH3-WebUI 视频工坊 (127.0.0.1:8899) ===")
    if not webui_zip.exists():
        drive_zip = DRIVE_H3_ROOT / "MiniMaxH3-WebUI-colab.zip"
        if drive_zip.exists():
            shutil.copy2(drive_zip, webui_zip)
        else:
            raise FileNotFoundError(f"找不到 MiniMaxH3-WebUI 打包文件: {webui_zip}")

    H3_WEBUI_DIR.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(webui_zip, "r") as zf:
        zf.extractall(H3_WEBUI_DIR)

    # 让画布队列自动继承 config.json 中的 sage 加速开关（默认 True 时自动启用 SageAttention 2.2）
    cv_py = H3_WEBUI_DIR / "canvas.py"
    if cv_py.exists():
        cv_txt = cv_py.read_text(encoding="utf-8")
        needle = '    p["project"] = proj.name\n    return p, cache'
        patched = '    if (cfg.get("last_params") or {}).get("sage"):\n        p["sage"] = True\n    p["project"] = proj.name\n    return p, cache'
        if needle in cv_txt and 'last_params") or {}).get("sage")' not in cv_txt:
            cv_py.write_text(cv_txt.replace(needle, patched, 1), encoding="utf-8")

    cfg_path = H3_WEBUI_DIR / "config.json"
    existing_cfg = {}
    if cfg_path.exists():
        try:
            existing_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            existing_cfg = {}
    sage_ok = subprocess.run([sys.executable, "-c", "import sageattention"], capture_output=True).returncode == 0
    last_params = dict(existing_cfg.get("last_params") or {})
    if sage_ok and "sage" not in last_params:
        last_params["sage"] = True
    cfg = {
        **existing_cfg,
        "comfyui_url": f"http://127.0.0.1:{COMFY_PORT}",
        "port": H3_WEBUI_PORT,
        "bind": "127.0.0.1",
        "allow_from": [],
        "last_params": last_params,
    }
    cfg_path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{H3_WEBUI_PORT}/api/config", timeout=2) as r:
            if r.status == 200:
                log("复用已在运行的 MiniMaxH3-WebUI (8899)")
                return 0
    except Exception:
        pass

    log_file = WORK_ROOT / "minimax_h3_webui.log"
    fh = open(log_file, "w", encoding="utf-8")
    proc = subprocess.Popen(
        [sys.executable, str(H3_WEBUI_DIR / "run.py"), "--no-browser"],
        cwd=str(H3_WEBUI_DIR),
        stdin=subprocess.DEVNULL,
        stdout=fh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    t0 = time.time()
    while time.time() - t0 < 30:
        if proc.poll() is not None:
            fh.close()
            tail = log_file.read_text(encoding="utf-8", errors="replace")[-2000:]
            raise RuntimeError(f"MiniMaxH3-WebUI 启动失败:\n{tail}")
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{H3_WEBUI_PORT}/api/config", timeout=2) as r:
                if r.status == 200:
                    log(f"MiniMaxH3-WebUI 就绪！(http://127.0.0.1:{H3_WEBUI_PORT}, {time.time() - t0:.1f}s)")
                    fh.close()
                    return proc.pid
        except Exception:
            time.sleep(1)

    fh.close()
    raise TimeoutError("等待 MiniMaxH3-WebUI 启动超时")


STUDIO_GATEWAY_TEMPLATE = r'''#!/usr/bin/env python3
"""AI 创作工坊统一网关 + 门户外壳 (Qwen Image 2.1 + MiniMax H3 + 共享显存/内存一键切换)."""

from __future__ import annotations

import base64
import http.client
import http.server
import json
import os
import re
import shutil
import socketserver
import subprocess
import time
import urllib.error
import urllib.request

COMFY_PORT = __COMFY_PORT__
IMAGE_PORT = __IMAGE_PORT__
VIDEO_PORT = __VIDEO_PORT__
LISTEN_PORT = __LISTEN_PORT__
EXPECTED_AUTH = __EXPECTED_AUTH__
GPU_LABEL_FALLBACK = __GPU_LABEL__

UPSTREAMS = {
    "image": ("127.0.0.1", IMAGE_PORT),
    "video": ("127.0.0.1", VIDEO_PORT),
}

PREFIX_SHIM_TMPL = r"""<script>
(function(){
  var P = "__PREFIX__";
  function rw(u){
    if (typeof u !== "string" || !u) return u;
    if (u.indexOf(P + "/") === 0 || u === P) return u;
    if (/^\/(api|web|outputs|uploads|thumbs)(\/|\?|$)/.test(u)) return P + u;
    return u;
  }
  var _fetch = window.fetch.bind(window);
  window.fetch = function(input, init){
    if (typeof input === "string") return _fetch(rw(input), init);
    if (input && typeof input === "object" && typeof input.url === "string") {
      try {
        var u = new URL(input.url, location.origin);
        if (u.origin === location.origin) {
          var np = rw(u.pathname + u.search);
          if (np !== u.pathname + u.search) {
            return _fetch(new Request(u.origin + np, input), init);
          }
        }
      } catch (e) {}
    }
    return _fetch(input, init);
  };
  var _setAttr = Element.prototype.setAttribute;
  Element.prototype.setAttribute = function(k, v){
    if ((k === "src" || k === "href" || k === "poster") && typeof v === "string") v = rw(v);
    return _setAttr.call(this, k, v);
  };
  function patchProp(proto, prop){
    if (!proto) return;
    var d = Object.getOwnPropertyDescriptor(proto, prop);
    if (d && d.set) {
      Object.defineProperty(proto, prop, {
        configurable: true,
        enumerable: d.enumerable,
        get: d.get,
        set: function(v){ return d.set.call(this, typeof v === "string" ? rw(v) : v); }
      });
    }
  }
  patchProp(HTMLImageElement.prototype, "src");
  patchProp(HTMLVideoElement.prototype, "src");
  patchProp(HTMLVideoElement.prototype, "poster");
  patchProp(HTMLAudioElement.prototype, "src");
  patchProp(HTMLSourceElement.prototype, "src");
  patchProp(HTMLAnchorElement.prototype, "href");
  function fixLinks(root){
    if (!root || root.nodeType !== 1) return;
    if (root.tagName === "A") {
      var h = root.getAttribute("href");
      if (h) {
        var nh = rw(h);
        if (nh !== h) _setAttr.call(root, "href", nh);
      }
    }
    if (root.querySelectorAll) {
      var list = root.querySelectorAll("a[href]");
      for (var i = 0; i < list.length; i++) {
        var el = list[i];
        var val = el.getAttribute("href");
        if (val) {
          var nv = rw(val);
          if (nv !== val) _setAttr.call(el, "href", nv);
        }
      }
    }
  }
  var mo = new MutationObserver(function(muts){
    for (var i = 0; i < muts.length; i++) {
      var m = muts[i];
      if (m.type === "attributes" && m.target) {
        fixLinks(m.target);
      } else if (m.addedNodes) {
        for (var j = 0; j < m.addedNodes.length; j++) fixLinks(m.addedNodes[j]);
      }
    }
  });
  mo.observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ["href"] });
})();
</script>"""

PORTAL_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>AI 创作工坊 · Qwen Image 2.1 × MiniMax H3</title>
<style>
  :root {
    --bar-h: 48px;
    --bg: #0e0f12;
    --bar: rgba(18, 20, 25, 0.94);
    --surface: #1b1e26;
    --surface-hover: #252a35;
    --border: rgba(255, 255, 255, 0.09);
    --text: #eceff4;
    --muted: #9aa3b2;
    --accent: #3b82f6;
    --accent-video: #a855f7;
    --ok: #22c55e;
    --warn: #f59e0b;
    --danger: #ef4444;
    --font: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", "Hiragino Sans GB", "Segoe UI", sans-serif;
    --mono: ui-monospace, "SF Mono", SFMono-Regular, Menlo, Monaco, Consolas, monospace;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0; padding: 0; width: 100%; height: 100%;
    background: var(--bg); color: var(--text);
    font-family: var(--font); overflow: hidden;
    -webkit-font-smoothing: antialiased;
  }
  .topbar {
    height: var(--bar-h);
    display: flex; align-items: center; justify-content: space-between;
    gap: 10px; padding: 0 12px;
    background: var(--bar);
    border-bottom: 1px solid var(--border);
    backdrop-filter: blur(12px);
    user-select: none;
    position: relative; z-index: 20;
  }
  .left, .center, .right { display: flex; align-items: center; gap: 8px; min-width: 0; }
  .brand {
    display: flex; align-items: center; gap: 8px;
    font-weight: 600; font-size: 13.5px; letter-spacing: 0.2px; white-space: nowrap;
  }
  .brand-dot {
    width: 8px; height: 8px; border-radius: 50%;
    background: var(--ok); box-shadow: 0 0 8px rgba(34, 197, 94, 0.7);
    flex-shrink: 0;
  }
  .brand-dot.busy { background: var(--warn); box-shadow: 0 0 8px rgba(245, 158, 11, 0.8); animation: pulse 1.3s infinite; }
  .brand-dot.err { background: var(--danger); box-shadow: 0 0 8px rgba(239, 68, 68, 0.7); }
  @keyframes pulse { 0%, 100% { opacity: 1; } 50% { opacity: 0.45; } }
  .gpu-tag {
    font-size: 11px; font-family: var(--mono); color: var(--muted);
    background: var(--surface); border: 1px solid var(--border);
    padding: 2px 7px; border-radius: 999px; white-space: nowrap;
    max-width: 210px; overflow: hidden; text-overflow: ellipsis;
  }
  .tabs {
    display: inline-flex; align-items: center;
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 9px; padding: 3px; gap: 3px;
  }
  .tab {
    appearance: none; border: 0; background: transparent; color: var(--muted);
    font-family: var(--font); font-size: 12.5px; font-weight: 500;
    padding: 5px 12px; border-radius: 7px; cursor: pointer;
    display: inline-flex; align-items: center; gap: 6px;
    transition: background 0.15s, color 0.15s; white-space: nowrap;
  }
  .tab:hover { color: var(--text); background: rgba(255, 255, 255, 0.04); }
  .tab.active[data-app="image"] { background: rgba(59, 130, 246, 0.22); color: #bfdbfe; box-shadow: inset 0 0 0 1px rgba(59, 130, 246, 0.45); }
  .tab.active[data-app="video"] { background: rgba(168, 85, 247, 0.22); color: #e9d5ff; box-shadow: inset 0 0 0 1px rgba(168, 85, 247, 0.45); }
  .mem-group { display: flex; align-items: center; gap: 10px; }
  .meter { display: flex; flex-direction: column; gap: 2px; min-width: 118px; }
  .meter-head {
    display: flex; justify-content: space-between; align-items: center;
    font-size: 10.5px; font-family: var(--mono); color: var(--muted);
  }
  .meter-head b { color: var(--text); font-weight: 600; }
  .bar-track {
    height: 4px; width: 100%; border-radius: 999px;
    background: rgba(255, 255, 255, 0.08); overflow: hidden;
  }
  .bar-fill {
    height: 100%; width: 0%; border-radius: 999px;
    background: var(--ok); transition: width 0.35s ease, background 0.25s ease;
  }
  .bar-fill.warn { background: var(--warn); }
  .bar-fill.danger { background: var(--danger); }
  .queue-pill {
    font-size: 11px; padding: 3px 8px; border-radius: 999px;
    background: var(--surface); border: 1px solid var(--border); color: var(--muted);
    white-space: nowrap;
  }
  .queue-pill.busy { color: #fde68a; border-color: rgba(245, 158, 11, 0.45); background: rgba(245, 158, 11, 0.14); }
  .auto-free {
    display: inline-flex; align-items: center; gap: 5px;
    font-size: 11.5px; color: var(--muted); cursor: pointer; white-space: nowrap;
    padding: 3px 7px; border-radius: 7px; border: 1px solid transparent;
  }
  .auto-free:hover { color: var(--text); background: var(--surface); }
  .auto-free input { accent-color: var(--accent); margin: 0; cursor: pointer; }
  .btn {
    appearance: none; border: 1px solid var(--border); background: var(--surface); color: var(--text);
    font-family: var(--font); font-size: 12px; font-weight: 500;
    padding: 5px 10px; border-radius: 7px; cursor: pointer;
    display: inline-flex; align-items: center; gap: 5px; white-space: nowrap;
    transition: background 0.15s, border-color 0.15s;
  }
  .btn:hover { background: var(--surface-hover); border-color: rgba(255, 255, 255, 0.18); }
  .btn:disabled { opacity: 0.5; cursor: not-allowed; }
  .btn-icon { padding: 5px 8px; color: var(--muted); }
  .btn-icon:hover { color: var(--text); }
  .stage {
    position: relative; width: 100%; height: calc(100vh - var(--bar-h));
    background: var(--bg);
  }
  .frame {
    position: absolute; inset: 0; width: 100%; height: 100%;
    border: 0; background: var(--bg); display: none;
  }
  .frame.active { display: block; }
  .toast {
    position: fixed; top: calc(var(--bar-h) + 12px); right: 16px; z-index: 99;
    background: rgba(22, 25, 34, 0.96); color: var(--text);
    border: 1px solid rgba(255, 255, 255, 0.14);
    border-radius: 10px; padding: 9px 14px; font-size: 12.5px;
    box-shadow: 0 10px 28px rgba(0, 0, 0, 0.45);
    opacity: 0; transform: translateY(-6px); pointer-events: none;
    transition: opacity 0.2s, transform 0.2s; max-width: 420px;
  }
  .toast.show { opacity: 1; transform: translateY(0); }
  .toast.warn { border-color: rgba(245, 158, 11, 0.5); color: #fde68a; }
  .toast.ok { border-color: rgba(34, 197, 94, 0.45); }
  @media (max-width: 1080px) {
    .gpu-tag, .meter.ram-meter, .auto-free span { display: none; }
  }
  @media (max-width: 720px) {
    .meter, .queue-pill { display: none; }
  }
</style>
</head>
<body>
<header class="topbar">
  <div class="left">
    <div class="brand">
      <span id="dot" class="brand-dot"></span>
      <span>AI 创作工坊</span>
    </div>
    <span id="gpuTag" class="gpu-tag" title="当前云端 GPU">检测显卡中...</span>
  </div>

  <nav class="center tabs" role="tablist">
    <button class="tab" data-app="image" title="切换到 Qwen Image 2.1 图像工坊 (Alt+1)">🖼️ 图像创作 · Qwen Image 2.1</button>
    <button class="tab" data-app="video" title="切换到 MiniMax H3 视频工坊 (Alt+2)">🎬 视频创作 · MiniMax H3</button>
  </nav>

  <div class="right">
    <div class="mem-group">
      <div class="meter vram-meter" title="共享 GPU 显存实时占用">
        <div class="meter-head"><span>VRAM</span><b id="vramTxt">-- / -- G</b></div>
        <div class="bar-track"><div id="vramBar" class="bar-fill"></div></div>
      </div>
      <div class="meter ram-meter" title="共享系统内存实时占用">
        <div class="meter-head"><span>RAM</span><b id="ramTxt">-- / -- G</b></div>
        <div class="bar-track"><div id="ramBar" class="bar-fill"></div></div>
      </div>
    </div>
    <span id="queuePill" class="queue-pill">空闲</span>
    <label class="auto-free" title="在图像创作与视频创作间切换时，若当前无生成任务则自动卸载共享显存与内存中的模型">
      <input type="checkbox" id="autoFreeChk" checked>
      <span>切页清显存</span>
    </label>
    <button class="btn" id="btnFree" title="立即卸载 ComfyUI 显存与内存中的模型缓存 (Alt+F)">🧹 清显存</button>
    <button class="btn btn-icon" id="btnReload" title="刷新当前子页面">↻</button>
    <button class="btn btn-icon" id="btnPopout" title="在新标签页单独打开当前工坊">↗</button>
  </div>
</header>

<main class="stage">
  <iframe id="frame-image" class="frame" title="Qwen Image 2.1 图像工坊"></iframe>
  <iframe id="frame-video" class="frame" title="MiniMax H3 视频工坊"></iframe>
</main>

<div id="toast" class="toast"></div>

<script>
(function(){
  const APPS = {
    image: { url: "/apps/image/", label: "图像创作 · Qwen Image 2.1" },
    video: { url: "/apps/video/", label: "视频创作 · MiniMax H3" },
  };
  let activeApp = (location.hash === "#video") ? "video" : "image";
  const loaded = { image: false, video: false };
  let toastTimer = null;

  const autoFreeChk = document.getElementById("autoFreeChk");
  try {
    const saved = localStorage.getItem("studio_auto_free");
    if (saved !== null) autoFreeChk.checked = (saved === "1");
  } catch (e) {}
  autoFreeChk.addEventListener("change", () => {
    try { localStorage.setItem("studio_auto_free", autoFreeChk.checked ? "1" : "0"); } catch (e) {}
  });

  function showToast(msg, kind = "") {
    const el = document.getElementById("toast");
    el.textContent = msg;
    el.className = "toast show" + (kind ? " " + kind : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = "toast"; }, 3600);
  }

  function ensureLoaded(app) {
    const f = document.getElementById("frame-" + app);
    if (!loaded[app]) {
      f.src = APPS[app].url;
      loaded[app] = true;
    }
  }

  async function switchApp(target, fromUser = false) {
    const prev = activeApp;
    activeApp = target;
    if (location.hash !== "#" + target) history.replaceState(null, "", "#" + target);

    document.querySelectorAll(".tab").forEach(b => {
      b.classList.toggle("active", b.dataset.app === target);
    });
    document.querySelectorAll(".frame").forEach(f => {
      f.classList.toggle("active", f.id === "frame-" + target);
    });
    ensureLoaded(target);

    if (fromUser && prev !== target && autoFreeChk.checked) {
      try {
        const r = await fetch("/studio/api/switch", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ from: prev, to: target }),
        });
        const d = await r.json();
        if (d.busy) {
          showToast("已切换至 " + APPS[target].label + "（后台仍有任务运行，已保留显存不中断）", "warn");
        } else if (d.ok) {
          const fv = (d.freed_vram_mib || 0) / 1024;
          const fr = (d.freed_ram_mib || 0) / 1024;
          if (fv >= 0.3 || fr >= 0.5) {
            showToast("已切换至 " + APPS[target].label + " · 自动释放显存 " + fv.toFixed(1) + " GB / 内存 " + fr.toFixed(1) + " GB", "ok");
          } else {
            showToast("已切换至 " + APPS[target].label + "（共享显存已处于空闲状态）", "ok");
          }
          pollStatus();
        }
      } catch (e) {}
    }
  }

  document.querySelectorAll(".tab").forEach(b => {
    b.addEventListener("click", () => switchApp(b.dataset.app, true));
  });

  document.getElementById("btnFree").addEventListener("click", async () => {
    const btn = document.getElementById("btnFree");
    btn.disabled = true;
    btn.textContent = "清理中...";
    try {
      const r = await fetch("/studio/api/free", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const d = await r.json();
      if (d.busy) {
        showToast(d.message || "当前有任务在运行，已拒绝清理以免中断", "warn");
      } else if (d.ok) {
        const fv = (d.freed_vram_mib || 0) / 1024;
        const fr = (d.freed_ram_mib || 0) / 1024;
        showToast("显存清理完成：释放 VRAM " + fv.toFixed(1) + " GB，RAM " + fr.toFixed(1) + " GB", "ok");
      } else {
        showToast("清理失败：" + (d.error || "未知错误"), "warn");
      }
      await pollStatus();
    } catch (e) {
      showToast("清理请求异常：" + e.message, "warn");
    } finally {
      btn.disabled = false;
      btn.textContent = "🧹 清显存";
    }
  });

  document.getElementById("btnReload").addEventListener("click", () => {
    const f = document.getElementById("frame-" + activeApp);
    if (f) f.src = APPS[activeApp].url;
  });

  document.getElementById("btnPopout").addEventListener("click", () => {
    window.open(APPS[activeApp].url, "_blank", "noopener");
  });

  window.addEventListener("keydown", (e) => {
    if (!e.altKey) return;
    if (e.key === "1") { e.preventDefault(); switchApp("image", true); }
    else if (e.key === "2") { e.preventDefault(); switchApp("video", true); }
    else if (e.key.toLowerCase() === "f") { e.preventDefault(); document.getElementById("btnFree").click(); }
  });

  function setBar(el, pct) {
    el.style.width = Math.max(0, Math.min(100, pct)).toFixed(1) + "%";
    el.classList.remove("warn", "danger");
    if (pct >= 85) el.classList.add("danger");
    else if (pct >= 65) el.classList.add("warn");
  }

  async function pollStatus() {
    try {
      const r = await fetch("/studio/api/status", { cache: "no-store" });
      if (!r.ok) return;
      const s = await r.json();
      const g = s.gpu || {};
      const rm = s.ram || {};
      const q = s.queue || {};

      const shortGpu = (g.name || "GPU").replace(/^NVIDIA\s+/i, "").replace(/\s+Server Edition/i, "");
      const extra = (g.util_pct !== undefined && g.temp_c !== undefined) ? (" · " + g.util_pct + "% · " + g.temp_c + "°C") : "";
      document.getElementById("gpuTag").textContent = shortGpu + extra;

      if (g.vram_total_mib > 0) {
        const usedG = g.vram_used_mib / 1024;
        const totG = g.vram_total_mib / 1024;
        document.getElementById("vramTxt").textContent = usedG.toFixed(1) + "/" + totG.toFixed(0) + "G";
        setBar(document.getElementById("vramBar"), (usedG / totG) * 100);
      }
      if (rm.total_mib > 0) {
        const usedR = rm.used_mib / 1024;
        const totR = rm.total_mib / 1024;
        document.getElementById("ramTxt").textContent = usedR.toFixed(1) + "/" + totR.toFixed(0) + "G";
        setBar(document.getElementById("ramBar"), (usedR / totR) * 100);
      }

      const running = q.running || 0;
      const pending = q.pending || 0;
      const dot = document.getElementById("dot");
      const qp = document.getElementById("queuePill");
      dot.classList.remove("busy", "err");
      qp.classList.remove("busy");
      if (!s.comfy_ok) {
        dot.classList.add("err");
        qp.textContent = "ComfyUI 离线";
      } else if (running > 0 || pending > 0) {
        dot.classList.add("busy");
        qp.classList.add("busy");
        qp.textContent = "生成中 " + running + (pending > 0 ? " (排" + pending + ")" : "");
      } else {
        qp.textContent = "空闲";
      }
    } catch (e) {}
  }

  switchApp(activeApp, false);
  pollStatus();
  setInterval(pollStatus, 3000);
})();
</script>
</body>
</html>
"""


def query_gpu_stats() -> dict:
    info = {
        "name": GPU_LABEL_FALLBACK,
        "vram_used_mib": 0,
        "vram_total_mib": 0,
        "vram_free_mib": 0,
        "util_pct": 0,
        "temp_c": 0,
    }
    if shutil.which("nvidia-smi"):
        res = subprocess.run(
            [
                "nvidia-smi",
                "--query-gpu=name,memory.used,memory.total,memory.free,utilization.gpu,temperature.gpu",
                "--format=csv,noheader,nounits",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0 and res.stdout.strip():
            parts = [p.strip() for p in res.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 6:
                info["name"] = parts[0]
                info["vram_used_mib"] = int(float(parts[1]))
                info["vram_total_mib"] = int(float(parts[2]))
                info["vram_free_mib"] = int(float(parts[3]))
                info["util_pct"] = int(float(parts[4]))
                info["temp_c"] = int(float(parts[5]))
    return info


def query_ram_stats() -> dict:
    mem = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for line in f:
                if ":" in line:
                    k, v = line.split(":", 1)
                    mem[k.strip()] = int(v.strip().split()[0])
        tot = mem.get("MemTotal", 0) // 1024
        avail = mem.get("MemAvailable", mem.get("MemFree", 0)) // 1024
        return {"total_mib": tot, "free_mib": avail, "used_mib": max(0, tot - avail)}
    except Exception:
        return {"total_mib": 0, "free_mib": 0, "used_mib": 0}


def query_comfy_queue() -> tuple[bool, int, int]:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{COMFY_PORT}/queue", timeout=3) as r:
            d = json.loads(r.read().decode("utf-8"))
            return True, len(d.get("queue_running") or []), len(d.get("queue_pending") or [])
    except Exception:
        return False, 0, 0


def check_http_ok(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def free_comfy_memory(force: bool = False) -> dict:
    comfy_ok, running, pending = query_comfy_queue()
    if not comfy_ok:
        return {"ok": False, "error": "ComfyUI 未响应"}
    if not force and (running > 0 or pending > 0):
        return {
            "ok": False,
            "busy": True,
            "running": running,
            "pending": pending,
            "message": f"ComfyUI 当前有 {running} 个运行中 / {pending} 个排队中任务，已保留显存不中断。",
        }
    before_gpu = query_gpu_stats()
    before_ram = query_ram_stats()
    payload = json.dumps({"unload_models": True, "free_memory": True}).encode("utf-8")
    req = urllib.request.Request(
        f"http://127.0.0.1:{COMFY_PORT}/free",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        _ = r.read()
    time.sleep(0.6)
    after_gpu = query_gpu_stats()
    after_ram = query_ram_stats()
    return {
        "ok": True,
        "busy": False,
        "freed_vram_mib": max(0, before_gpu["vram_used_mib"] - after_gpu["vram_used_mib"]),
        "freed_ram_mib": max(0, before_ram["used_mib"] - after_ram["used_mib"]),
        "before": {"vram_used_mib": before_gpu["vram_used_mib"], "ram_used_mib": before_ram["used_mib"]},
        "after": {"vram_used_mib": after_gpu["vram_used_mib"], "ram_used_mib": after_ram["used_mib"]},
    }


def rewrite_subapp_html(raw: bytes, prefix: str) -> bytes:
    html = raw.decode("utf-8", errors="replace")
    html = html.replace('href="/web/', f'href="{prefix}/web/')
    html = html.replace("href='/web/", f"href='{prefix}/web/")
    html = html.replace('src="/web/', f'src="{prefix}/web/')
    html = html.replace("src='/web/", f"src='{prefix}/web/")
    shim = PREFIX_SHIM_TMPL.replace("__PREFIX__", prefix)
    m = re.search(r"<head[^>]*>", html, flags=re.IGNORECASE)
    if m:
        html = html[: m.end()] + "\n" + shim + "\n" + html[m.end() :]
    else:
        html = shim + "\n" + html
    return html.encode("utf-8")


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class StudioGatewayHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send_bytes(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8", extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _send_json(self, obj: dict, code: int = 200):
        self._send_bytes(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _check_auth(self) -> bool:
        if self.headers.get("Authorization") == EXPECTED_AUTH:
            return True
        body = b"Authentication required"
        self.send_response(401)
        self.send_header("WWW-Authenticate", 'Basic realm="AI Creative Studio"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        return False

    def _resolve_route(self, raw_path: str) -> tuple[str | None, str, str]:
        """Return (app_key, stripped_path, prefix) or (None, raw_path, '')."""
        if raw_path == "/apps/image" or raw_path.startswith("/apps/image/"):
            rest = raw_path[len("/apps/image"):] or "/"
            return "image", rest, "/apps/image"
        if raw_path == "/apps/video" or raw_path.startswith("/apps/video/"):
            rest = raw_path[len("/apps/video"):] or "/"
            return "video", rest, "/apps/video"

        # Referer 兜底路由：任何未带前缀的 /api /web /outputs /uploads 请求按 Referer 归位
        ref = self.headers.get("Referer") or ""
        if "/apps/image" in ref:
            return "image", raw_path, "/apps/image"
        if "/apps/video" in ref:
            return "video", raw_path, "/apps/video"
        return None, raw_path, ""

    def _handle_studio_api(self, path_only: str):
        if path_only == "/studio/api/status" and self.command in ("GET", "HEAD"):
            comfy_ok, running, pending = query_comfy_queue()
            data = {
                "ok": True,
                "comfy_ok": comfy_ok,
                "image_ok": check_http_ok(f"http://127.0.0.1:{IMAGE_PORT}/api/meta"),
                "video_ok": check_http_ok(f"http://127.0.0.1:{VIDEO_PORT}/api/config"),
                "gpu": query_gpu_stats(),
                "ram": query_ram_stats(),
                "queue": {"running": running, "pending": pending},
                "ts": time.time(),
            }
            self._send_json(data)
            return

        if path_only in ("/studio/api/free", "/studio/api/switch") and self.command == "POST":
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length > 0 else b"{}"
            try:
                req_json = json.loads(body.decode("utf-8") or "{}")
            except Exception:
                req_json = {}
            force = bool(req_json.get("force", False))
            try:
                res = free_comfy_memory(force=force)
                if path_only == "/studio/api/switch":
                    res["from"] = req_json.get("from")
                    res["to"] = req_json.get("to")
                    self._send_json(res, 200)
                else:
                    code = 409 if res.get("busy") else (200 if res.get("ok") else 500)
                    self._send_json(res, code)
            except Exception as e:
                self._send_json({"ok": False, "error": str(e)}, 500)
            return

        self._send_json({"error": "Not found"}, 404)

    def _proxy(self, app_key: str, target_path: str, prefix: str):
        host, port = UPSTREAMS[app_key]
        path_only = target_path.split("?", 1)[0]
        is_root_html = path_only in ("/", "/index.html")

        length = int(self.headers.get("Content-Length") or 0)
        req_body = self.rfile.read(length) if length > 0 else None

        fwd_headers = {}
        skip = {
            "host", "origin", "referer", "authorization", "connection",
            "proxy-connection", "keep-alive", "upgrade", "te", "trailer", "transfer-encoding",
        }
        if is_root_html:
            skip.add("accept-encoding")
        for k, v in self.headers.items():
            if k.lower() not in skip:
                fwd_headers[k] = v
        fwd_headers["Host"] = f"{host}:{port}"
        if self.headers.get("Origin"):
            fwd_headers["Origin"] = f"http://{host}:{port}"
        fwd_headers["Connection"] = "close"

        conn = http.client.HTTPConnection(host, port, timeout=600)
        try:
            conn.request(self.command, target_path, body=req_body, headers=fwd_headers)
            resp = conn.getresponse()
            ctype = resp.getheader("Content-Type") or ""
            cenc = (resp.getheader("Content-Encoding") or "").lower()

            if is_root_html and "text/html" in ctype.lower() and not cenc:
                raw = resp.read()
                rewritten = rewrite_subapp_html(raw, prefix)
                self.send_response(resp.status, resp.reason)
                hop = {"transfer-encoding", "connection", "keep-alive", "content-length"}
                for k, v in resp.getheaders():
                    if k.lower() not in hop:
                        self.send_header(k, v)
                self.send_header("Content-Length", str(len(rewritten)))
                self.send_header("Connection", "close")
                self.end_headers()
                if self.command != "HEAD":
                    self.wfile.write(rewritten)
                return

            # 流式转发（完整支持 Range、大视频播放、gzip 列表与二进制文件）
            self.send_response(resp.status, resp.reason)
            hop = {"transfer-encoding", "connection", "keep-alive"}
            has_cl = False
            for k, v in resp.getheaders():
                if k.lower() not in hop:
                    if k.lower() == "content-length":
                        has_cl = True
                    self.send_header(k, v)
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                while True:
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            err = f"Gateway upstream error ({app_key}): {e}".encode("utf-8")
            self._send_bytes(502, err, "text/plain; charset=utf-8")
        finally:
            conn.close()

    def _handle(self):
        if not self._check_auth():
            return

        raw_path = self.path
        path_only = raw_path.split("?", 1)[0]

        if path_only in ("/", "/index.html"):
            self._send_bytes(200, PORTAL_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return

        if path_only in ("/apps/image", "/apps/video"):
            self.send_response(302)
            self.send_header("Location", path_only + "/")
            self.send_header("Content-Length", "0")
            self.send_header("Connection", "close")
            self.end_headers()
            return

        if path_only.startswith("/studio/api/"):
            self._handle_studio_api(path_only)
            return

        app_key, target_path, prefix = self._resolve_route(raw_path)
        if app_key:
            self._proxy(app_key, target_path, prefix)
            return

        self._send_json({"error": f"Unknown path: {path_only}"}, 404)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = _handle


if __name__ == "__main__":
    print(f"[studio-gateway] Listening on http://127.0.0.1:{LISTEN_PORT} (image={IMAGE_PORT}, video={VIDEO_PORT}, comfy={COMFY_PORT})", flush=True)
    ThreadingHTTPServer(("127.0.0.1", LISTEN_PORT), StudioGatewayHandler).serve_forever()
'''


def start_gateway_and_tunnel(username: str, password: str, gpu_name: str) -> tuple[int, int, str]:
    log("=== 6. 启动 AI 创作工坊统一网关 (18899) 与公网 HTTPS 隧道 ===")
    expected_auth = "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()

    gw_code = (
        STUDIO_GATEWAY_TEMPLATE
        .replace("__COMFY_PORT__", str(COMFY_PORT))
        .replace("__IMAGE_PORT__", str(QI_WEBUI_PORT))
        .replace("__VIDEO_PORT__", str(H3_WEBUI_PORT))
        .replace("__LISTEN_PORT__", str(GATEWAY_PORT))
        .replace("__EXPECTED_AUTH__", repr(expected_auth))
        .replace("__GPU_LABEL__", repr(gpu_name))
    )
    gw_script = WORK_ROOT / "studio_gateway.py"
    gw_script.write_text(gw_code, encoding="utf-8")

    # 停掉旧反代与隧道，避免端口冲突
    subprocess.run("pkill -f 'studio_gateway.py' || true", shell=True)
    subprocess.run("pkill -f 'webui_proxy.py' || true", shell=True)
    subprocess.run("pkill -f 'cloudflared.*18899' || true", shell=True)
    subprocess.run("pkill -f 'tunnel_keeper.sh' || true", shell=True)
    time.sleep(1)

    gw_log = WORK_ROOT / "gateway.log"
    gfh = open(gw_log, "w", encoding="utf-8")
    gw_proc = subprocess.Popen(
        [sys.executable, "-u", str(gw_script)],
        stdin=subprocess.DEVNULL,
        stdout=gfh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )

    t0 = time.time()
    ready = False
    while time.time() - t0 < 15:
        if gw_proc.poll() is not None:
            gfh.close()
            raise RuntimeError("统一网关启动失败:\n" + gw_log.read_text(errors="replace")[-1500:])
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{GATEWAY_PORT}/studio/api/status",
                headers={"Authorization": expected_auth},
            )
            with urllib.request.urlopen(req, timeout=3) as r:
                if r.status == 200:
                    ready = True
                    break
        except Exception:
            time.sleep(0.5)
    gfh.close()
    if not ready:
        raise TimeoutError("统一网关监听超时")

    cf_bin = WORK_ROOT / "cloudflared"
    if not cf_bin.exists() or not os.access(cf_bin, os.X_OK):
        download_url(CLOUDFLARED_URL, cf_bin)
        cf_bin.chmod(0o755)

    cf_log = WORK_ROOT / "cloudflared.log"
    cfh = open(cf_log, "w", encoding="utf-8")
    cf_proc = subprocess.Popen(
        [str(cf_bin), "tunnel", "--no-autoupdate", "--protocol", "http2", "--url", f"http://127.0.0.1:{GATEWAY_PORT}"],
        stdin=subprocess.DEVNULL,
        stdout=cfh,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )

    pat = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
    public_url = ""
    t0 = time.time()
    while time.time() - t0 < 22:
        txt = cf_log.read_text(encoding="utf-8", errors="replace")
        m = pat.search(txt)
        if m:
            public_url = m.group(0)
            break
        if "429" in txt or cf_proc.poll() is not None:
            break
        time.sleep(1)
    cfh.close()

    if not public_url:
        if cf_proc.poll() is None:
            cf_proc.terminate()
        log("Cloudflare Quick Tunnel 暂不可用/限流，自动切换 localhost.run 保活 HTTPS 隧道...")
        lhr_log = WORK_ROOT / "lhr_live.log"
        keeper = WORK_ROOT / "tunnel_keeper.sh"
        keeper.write_text(
            f'''#!/usr/bin/env bash
while true; do
  (while true; do sleep 60; done) | ssh -o StrictHostKeyChecking=no -o ServerAliveInterval=20 -o ServerAliveCountMax=3 -o ExitOnForwardFailure=yes -T -R 80:127.0.0.1:{GATEWAY_PORT} nokey@localhost.run >> {lhr_log} 2>&1
  sleep 3
done
''',
            encoding="utf-8",
        )
        keeper.chmod(0o755)
        lhr_log.write_text("", encoding="utf-8")
        cf_proc = subprocess.Popen(
            ["nohup", str(keeper)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        t1 = time.time()
        while time.time() - t1 < 25:
            txt = lhr_log.read_text(encoding="utf-8", errors="replace")
            m = re.search(r"https://[a-z0-9.-]+\.lhr\.life", txt)
            if m:
                public_url = m.group(0)
                break
            time.sleep(1)

    if not public_url:
        raise TimeoutError("公网 HTTPS 隧道分配超时")
    log(f"AI 创作工坊统一公网 HTTPS 已就绪: {public_url}")
    return gw_proc.pid, cf_proc.pid, public_url


def run_dual_smoke_test(username: str, password: str) -> dict:
    log("=== 7. 执行双工坊端到端验收（Qwen Image 2.1 生图 → 一键切显存 → MiniMax H3 6 步生视频） ===")
    auth_hdr = {"Authorization": "Basic " + base64.b64encode(f"{username}:{password}".encode()).decode()}
    report: dict = {}

    # 7.1 检查统一网关聚合状态
    req = urllib.request.Request(f"http://127.0.0.1:{GATEWAY_PORT}/studio/api/status", headers=auth_hdr)
    with urllib.request.urlopen(req, timeout=15) as r:
        st = json.loads(r.read().decode("utf-8"))
    report["gateway_status"] = {"comfy_ok": st.get("comfy_ok"), "image_ok": st.get("image_ok"), "video_ok": st.get("video_ok")}
    log(f"统一网关健康度: {report['gateway_status']}")

    # 7.2 Qwen Image 2.1 快速出图验收（10 步 768x768）
    t0 = time.time()
    qi_payload = {
        "prompt": "A minimalist studio product photo of a glowing crystal glass cube on dark slate stone, dramatic rim light, ultra crisp.",
        "aspect": "1:1",
        "width": 768,
        "height": 768,
        "steps": 12,
        "cfg": 1,
        "count": 1,
    }
    qi_req = urllib.request.Request(
        f"http://127.0.0.1:{GATEWAY_PORT}/apps/image/api/generate",
        data=json.dumps(qi_payload).encode("utf-8"),
        headers={**auth_hdr, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(qi_req, timeout=30) as r:
            qi_submit = json.loads(r.read().decode("utf-8"))
        log(f"已提交 Qwen Image 2.1 冒烟生图任务: {qi_submit}")
        qi_ok = False
        qi_err = None
        while time.time() - t0 < 240:
            time.sleep(3)
            sreq = urllib.request.Request(f"http://127.0.0.1:{GATEWAY_PORT}/apps/image/api/status", headers=auth_hdr)
            with urllib.request.urlopen(sreq, timeout=15) as r:
                qs = json.loads(r.read().decode("utf-8"))
            if not qs.get("current") and not (qs.get("queue") or []):
                last_err = (qs.get("last_error") or "")
                qi_ok = not bool(last_err)
                qi_err = last_err or None
                break
        report["qwen_image_smoke"] = {"ok": qi_ok, "elapsed_sec": round(time.time() - t0, 1), "error": qi_err}
        log(f"Qwen Image 2.1 生图验收结束: {report['qwen_image_smoke']}")
    except Exception as e:
        report["qwen_image_smoke"] = {"ok": False, "error": str(e)}
        log(f"Qwen Image 2.1 生图验收异常: {e}")

    # 7.3 一键切换释放显存实测（图像 -> 视频）
    try:
        sw_req = urllib.request.Request(
            f"http://127.0.0.1:{GATEWAY_PORT}/studio/api/switch",
            data=json.dumps({"from": "image", "to": "video"}).encode("utf-8"),
            headers={**auth_hdr, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(sw_req, timeout=30) as r:
            sw_res = json.loads(r.read().decode("utf-8"))
        report["vram_switch_test"] = sw_res
        log(f"图像→视频一键切显存实测: freed_vram={sw_res.get('freed_vram_mib')} MiB, freed_ram={sw_res.get('freed_ram_mib')} MiB")
    except Exception as e:
        report["vram_switch_test"] = {"ok": False, "error": str(e)}

    # 7.4 MiniMax H3 Pika 6 步快速生视频验收（5 秒 480p）
    t1 = time.time()
    h3_payload = {
        "mode": "t2v",
        "prompt": (
            "A cinematic close-up of a cute orange tabby cat wearing tiny round glasses, "
            "sitting at a warm wooden desk typing on a miniature mechanical keyboard, "
            "soft morning sunlight streaming through a window, gentle mechanical key clicking sound."
        ),
        "duration": 5,
        "resolution": "480p",
        "aspect": "16:9",
        "turbo": True,
        "sparse": True,
        "sage": False,
        "models": {"lora": "pika_h3_flex_fl2va_v1_bf16.safetensors"},
    }
    h3_req = urllib.request.Request(
        f"http://127.0.0.1:{GATEWAY_PORT}/apps/video/api/generate",
        data=json.dumps(h3_payload).encode("utf-8"),
        headers={**auth_hdr, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(h3_req, timeout=30) as r:
            h3_submit = json.loads(r.read().decode("utf-8"))
        log(f"已提交 MiniMax H3 Pika 6 步冒烟视频任务: {h3_submit}")
        h3_res = {"ok": False, "error": "timeout"}
        while time.time() - t1 < 600:
            time.sleep(5)
            jreq = urllib.request.Request(f"http://127.0.0.1:{GATEWAY_PORT}/apps/video/api/job", headers=auth_hdr)
            with urllib.request.urlopen(jreq, timeout=15) as r:
                js = json.loads(r.read().decode("utf-8"))
            if not js.get("running"):
                h3_res = {
                    "ok": not bool(js.get("error")),
                    "elapsed_sec": round(time.time() - t1, 1),
                    "error": js.get("error"),
                    "output": js.get("output"),
                }
                break
            log(f"  MiniMax H3 生成中... ({time.time() - t1:.0f}s) {js.get('stage') or js.get('status') or ''}")
        report["minimax_h3_smoke"] = h3_res
        log(f"MiniMax H3 冒烟验收结束: {h3_res}")
    except Exception as e:
        report["minimax_h3_smoke"] = {"ok": False, "error": str(e)}
        log(f"MiniMax H3 冒烟验收异常: {e}")

    # 7.5 验收结束后清空显存待命
    try:
        fr_req = urllib.request.Request(
            f"http://127.0.0.1:{GATEWAY_PORT}/studio/api/free",
            data=b"{}",
            headers={**auth_hdr, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(fr_req, timeout=30) as r:
            report["post_smoke_free"] = json.loads(r.read().decode("utf-8"))
    except Exception:
        pass

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Colab 一键部署 AI 创作工坊统一版 (Qwen Image 2.1 + MiniMax H3 + tela)")
    parser.add_argument("--h3-zip", default="/content/MiniMaxH3-WebUI-colab.zip")
    parser.add_argument("--qi-zip", default="/content/QwenImage-WebUI-colab.zip")
    parser.add_argument("--with-ref", action="store_true", help="同时拉取 MiniMax-H3 参考生 ref2va 主模型 (+34 GB)")
    parser.add_argument("--no-qi-int8", action="store_true", help="G4 高显存上仅拉满血 BF16，不额外拉 INT8 备选")
    parser.add_argument("--smoke-test", action="store_true", help="执行生图 + 一键切显存 + 生视频全链路验收")
    parser.add_argument("--webui-user", default="admin")
    parser.add_argument("--webui-pass", default=None)
    args, _ = parser.parse_known_args()

    t_start = time.time()
    gpu = detect_gpu()
    pub_ip = get_public_ip()
    log(
        f"检测到 GPU: {gpu['name']} | 显存: {gpu['vram_total_mib']} MiB | "
        f"架构: sm_{gpu['sm_arch']} | tela 适配: {gpu['tela_supported']} | 出口 IP: {pub_ip}"
    )

    setup_comfyui()
    qi_sources, qi_default_models = setup_qwen_image_models(gpu, with_both_precisions=not args.no_qi_int8)
    h3_sources = setup_minimax_h3_models(gpu, with_ref=args.with_ref)
    tela_info = setup_tela_if_supported(gpu)
    comfy_pid = start_comfyui()
    qi_pid = setup_and_start_qwen_image_webui(Path(args.qi_zip), qi_default_models)
    h3_pid = setup_and_start_h3_webui(Path(args.h3_zip))

    webui_pass = args.webui_pass or ("studio-" + secrets.token_urlsafe(9))
    gw_pid, tunnel_pid, public_url = start_gateway_and_tunnel(args.webui_user, webui_pass, gpu["name"])

    smoke_res = run_dual_smoke_test(args.webui_user, webui_pass) if args.smoke_test else None

    info = {
        "status": "ready",
        "timestamp": time.strftime("%Y-%m-%d %H:%M:%S"),
        "gpu": gpu,
        "vm_public_ip": pub_ip,
        "studio_public_url": public_url,
        "image_public_url": f"{public_url}/apps/image/",
        "video_public_url": f"{public_url}/apps/video/",
        "webui_auth_user": args.webui_user,
        "webui_auth_pass": webui_pass,
        "comfyui_url": f"http://127.0.0.1:{COMFY_PORT}",
        "qwen_image_default_models": qi_default_models,
        "model_sources": {"qwen_image_2_1": qi_sources, "minimax_h3": h3_sources},
        "tela": tela_info,
        "smoke_test": smoke_res,
        "pids": {
            "comfyui": comfy_pid,
            "qwen_image_webui": qi_pid,
            "minimax_h3_webui": h3_pid,
            "gateway": gw_pid,
            "tunnel": tunnel_pid,
        },
        "total_setup_sec": round(time.time() - t_start, 1),
    }
    INFO_FILE.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    log("=== AI 创作工坊 (Qwen Image 2.1 + MiniMax H3 + 共享显存一键切换) 线上部署全部完成 ===")
    print("STUDIO_READY_JSON:" + json.dumps(info, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
