#!/usr/bin/env python3
"""将「六合一云端 AI 创作中枢」相对旧版云盘缓存新增的 ~35.9 GB 资产补齐存入 Google Drive。

已存在于 MyDrive 的资产（自动校验跳过）：
  - MyDrive/colab-qwen-image-2.1/   (45.7 GB)
  - MyDrive/colab-minimax-h3/       (126.7 GB)
  - MyDrive/colab-qwen4-cache/      (137.1 GB)

本脚本补齐以下增量资产（若本机 /content 已有则直接流式写入 Drive，否则从 HF 拉取）：
  1. Tela 新增权重（写入 MyDrive/colab-minimax-h3/models/）：
     - vae/minimax_h3_video_vae_int8_convrot.safetensors (~2.62 GB)
     - diffusion_models/minimax-h3-ref2va-nvfp4.safetensors (~11.95 GB)
  2. TTS 4 大主力引擎权重包（无压缩 .tar，写入 MyDrive/colab-studio-audio/tts/）：
     - f5-tts-cache.tar (~1.4 GB)
     - Qwen3-TTS-12Hz-1.7B-Base.tar (~4.3 GB)
     - VoxCPM2.tar (~4.7 GB)
     - IndexTTS-2.tar (~5.5 GB)
  3. WhisperX large-v3 + 中文对齐缓存（写入 MyDrive/colab-studio-audio/asr/）：
     - whisperx-large-v3-cache.tar (~5.3 GB)
  4. 前端包（MyDrive/colab-studio-audio/webuis/）：
     - Tela-WebUI-colab.zip / TTS-WebUI-colab.zip / tela_studio_ui.html
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
import time
from pathlib import Path

DRIVE_MOUNT = Path("/content/drive/MyDrive")
DRIVE_H3 = DRIVE_MOUNT / "colab-minimax-h3"
DRIVE_AUDIO = DRIVE_MOUNT / "colab-studio-audio"
DRIVE_PRO = DRIVE_MOUNT / "colab-studio-pro"
STAGE = Path("/dev/shm/drive_sync_6in1_stage")


def log(msg: str) -> None:
    print(f"[6in1-drive {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def stream_copy(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    total = src.stat().st_size
    tmp = dst.with_suffix(dst.suffix + ".part")
    t0 = time.time()
    last = t0
    copied = 0
    with open(src, "rb") as sf, open(tmp, "wb") as df:
        while True:
            buf = sf.read(32 * 1024 * 1024)
            if not buf:
                break
            df.write(buf)
            copied += len(buf)
            if time.time() - last >= 15:
                dt = time.time() - t0
                log(f"  写入 Drive: {copied/1024**3:.2f}/{total/1024**3:.2f} GB (~{(copied/1024**2)/max(dt,0.1):.0f} MB/s)")
                last = time.time()
    tmp.replace(dst)
    log(f"已存入 Drive: {dst} ({total/1024**3:.2f} GB, {time.time()-t0:.1f}s)")


def sync_single_file(url: str, local_existing: Path, drive_dst: Path, min_bytes: int) -> None:
    if drive_dst.exists() and drive_dst.stat().st_size >= min_bytes:
        log(f"Drive 已有 {drive_dst.name} ({drive_dst.stat().st_size/1024**3:.2f} GB)，跳过")
        return
    if local_existing.exists() and local_existing.stat().st_size >= min_bytes:
        log(f"复用本机现成文件 {local_existing} -> Drive...")
        stream_copy(local_existing, drive_dst)
        return
    STAGE.mkdir(parents=True, exist_ok=True)
    tmp = STAGE / drive_dst.name
    t0 = time.time()
    log(f"从 HF 拉取 {drive_dst.name} ...")
    subprocess.run(["curl", "-fL", "-C", "-", "--retry", "5", "--retry-delay", "5", "-sS", "-o", str(tmp), url], check=True)
    log(f"下载完成 ({tmp.stat().st_size/1024**3:.2f} GB, {time.time()-t0:.1f}s)，写入 Drive...")
    stream_copy(tmp, drive_dst)
    tmp.unlink(missing_ok=True)


def tar_dir_to_drive(src_dir: Path, drive_tar: Path, min_bytes: int) -> None:
    if drive_tar.exists() and drive_tar.stat().st_size >= min_bytes:
        log(f"Drive 已有 {drive_tar.name} ({drive_tar.stat().st_size/1024**3:.2f} GB)，跳过")
        return
    if not src_dir.exists():
        raise FileNotFoundError(f"源目录不存在: {src_dir}")
    drive_tar.parent.mkdir(parents=True, exist_ok=True)
    tmp = drive_tar.with_suffix(".tar.part")
    t0 = time.time()
    log(f"流式归档 {src_dir} -> {drive_tar.name} ...")
    # 直接写无压缩 tar 到 Drive，零本地额外磁盘占用、顺序大块写极快
    with tarfile.open(tmp, "w") as tf:
        for p in sorted(src_dir.rglob("*")):
            if p.name.endswith(".lock") or ".locks" in p.parts:
                continue
            tf.add(p, arcname=p.relative_to(src_dir).as_posix(), recursive=False)
    tmp.replace(drive_tar)
    log(f"已归档至 Drive: {drive_tar} ({drive_tar.stat().st_size/1024**3:.2f} GB, {time.time()-t0:.1f}s)")


def ensure_hf_dir_and_tar(repo_id: str, local_existing: Path, drive_tar: Path, min_bytes: int, allow_patterns: list[str] | None = None) -> None:
    if drive_tar.exists() and drive_tar.stat().st_size >= min_bytes:
        log(f"Drive 已有 {drive_tar.name} ({drive_tar.stat().st_size/1024**3:.2f} GB)，跳过")
        return
    if local_existing.exists() and any(local_existing.iterdir()):
        tar_dir_to_drive(local_existing, drive_tar, min_bytes)
        return
    os.environ["HF_HUB_DISABLE_XET"] = "1"
    from huggingface_hub import snapshot_download
    tmp_dir = STAGE / drive_tar.stem
    shutil.rmtree(tmp_dir, ignore_errors=True)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    log(f"从 HF 拉取仓库 {repo_id} ...")
    snapshot_download(repo_id=repo_id, local_dir=str(tmp_dir), allow_patterns=allow_patterns, max_workers=4, token=False)
    tar_dir_to_drive(tmp_dir, drive_tar, min_bytes)
    shutil.rmtree(tmp_dir, ignore_errors=True)


def main() -> None:
    if not DRIVE_MOUNT.exists():
        raise RuntimeError("Google Drive 未挂载 (/content/drive/MyDrive 不存在)，请先执行 colab drivemount")

    d_free = shutil.disk_usage(DRIVE_MOUNT).free / (1024**3)
    log(f"Google Drive 剩余空间: {d_free:.1f} GB")

    # 1. Tela 新增 2 权重
    sync_single_file(
        "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/vae/minimax_h3_video_vae_int8_convrot.safetensors",
        Path("/content/ComfyUI/models/vae/minimax_h3_video_vae_int8_convrot.safetensors"),
        DRIVE_H3 / "models/vae/minimax_h3_video_vae_int8_convrot.safetensors",
        int(2.4 * 1024**3),
    )
    sync_single_file(
        "https://huggingface.co/sfumato-ai/MiniMax-H3-NVFP4/resolve/main/dit/minimax-h3-ref2va-nvfp4.safetensors",
        Path("/content/ComfyUI/models/diffusion_models/minimax-h3-ref2va-nvfp4.safetensors"),
        DRIVE_H3 / "models/diffusion_models/minimax-h3-ref2va-nvfp4.safetensors",
        int(11.0 * 1024**3),
    )

    # 1.2 校验补齐 Qwen Image 2.1 满血 BF16 编码器 (~16.33 GB)
    DRIVE_QI = DRIVE_MOUNT / "colab-qwen-image-2.1"
    sync_single_file(
        "https://huggingface.co/Comfy-Org/Qwen-Image-2.1/resolve/main/text_encoders/qwen3vl_8b_bf16.safetensors",
        Path("/content/ComfyUI/models/text_encoders/qwen3vl_8b_bf16.safetensors"),
        DRIVE_QI / "models/text_encoders/qwen3vl_8b_bf16.safetensors",
        int(15.0 * 1024**3),
    )

    # 1.5 Qwen4 多模态视觉投影器 mmproj (~861 MB)
    DRIVE_Q4 = DRIVE_MOUNT / "colab-qwen4-cache"
    sync_single_file(
        "https://huggingface.co/OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF/resolve/main/mmproj-Qwen4-35B-A3B-Uncensored-BF16.gguf",
        Path("/content/studio_workspace/qwen4/mmproj-Qwen4-35B-A3B-Uncensored-BF16.gguf"),
        DRIVE_Q4 / "models/mmproj-Qwen4-35B-A3B-Uncensored-BF16.gguf",
        int(700 * 1024**2),
    )

    # 2. TTS 5 大主力引擎权重归档（含 VibeVoice-1.5B 多人对话）
    tts_drive = DRIVE_AUDIO / "tts"
    ensure_hf_dir_and_tar(
        "SWivid/F5-TTS",
        Path("/content/TTS-Engines/F5-TTS/.hf_cache"),
        tts_drive / "f5-tts-cache.tar",
        int(1.0 * 1024**3),
        allow_patterns=["F5TTS_v1_Base/*"],
    )
    ensure_hf_dir_and_tar(
        "Qwen/Qwen3-TTS-12Hz-1.7B-Base",
        Path("/content/TTS-Engines/Qwen3-TTS/Qwen3-TTS-12Hz-1.7B-Base"),
        tts_drive / "Qwen3-TTS-12Hz-1.7B-Base.tar",
        int(3.5 * 1024**3),
    )
    ensure_hf_dir_and_tar(
        "openbmb/VoxCPM2",
        Path("/content/TTS-Engines/VoxCPM/pretrained_models/VoxCPM2"),
        tts_drive / "VoxCPM2.tar",
        int(2.5 * 1024**3),
    )
    ensure_hf_dir_and_tar(
        "IndexTeam/IndexTTS-2",
        Path("/content/TTS-Engines/index-tts/checkpoints"),
        tts_drive / "IndexTTS-2.tar",
        int(4.5 * 1024**3),
    )
    ensure_hf_dir_and_tar(
        "vibevoice/VibeVoice-1.5B",
        Path("/content/TTS-Engines/VibeVoice/models/VibeVoice-1.5B"),
        tts_drive / "VibeVoice-1.5B.tar",
        int(4.0 * 1024**3),
    )

    # 3. WhisperX large-v3 + 中文对齐缓存归档
    asr_local = Path("/content/studio_workspace/asr_hf_cache")
    asr_tar = DRIVE_AUDIO / "asr/whisperx-large-v3-cache.tar"
    if asr_tar.exists() and asr_tar.stat().st_size >= int(3.0 * 1024**3):
        log(f"Drive 已有 {asr_tar.name} ({asr_tar.stat().st_size/1024**3:.2f} GB)，跳过")
    elif asr_local.exists() and any(asr_local.iterdir()):
        tar_dir_to_drive(asr_local, asr_tar, int(3.0 * 1024**3))
    else:
        os.environ["HF_HUB_DISABLE_XET"] = "1"
        from huggingface_hub import snapshot_download
        tmp_asr = STAGE / "asr_hf_cache/hub"
        shutil.rmtree(STAGE / "asr_hf_cache", ignore_errors=True)
        for repo in ("Systran/faster-whisper-large-v3", "jonatasgrosman/wav2vec2-large-xlsr-53-chinese-zh-cn"):
            log(f"拉取 ASR 权重 {repo} ...")
            snapshot_download(repo_id=repo, cache_dir=str(tmp_asr), max_workers=4, token=False)
        tar_dir_to_drive(STAGE / "asr_hf_cache", asr_tar, int(3.0 * 1024**3))
        shutil.rmtree(STAGE / "asr_hf_cache", ignore_errors=True)

    # 4. WebUI 打包同步
    wb_dir = DRIVE_AUDIO / "webuis"
    wb_dir.mkdir(parents=True, exist_ok=True)
    for fn in (
        "Tela-WebUI-colab.zip", "TTS-WebUI-colab.zip", "tela_studio_ui.html",
        "studio_audio_server.py", "studio_post_server.py", "studio_lora_server.py", "qwen21_lora_trainer.py",
    ):
        src = Path("/content") / fn
        if src.exists():
            shutil.copy2(src, wb_dir / fn)
            log(f"已同步前端/后端脚本: {wb_dir / fn}")

    # 5. 九合一新增三大 Pro 套件模型归档（MyDrive/colab-studio-pro/，总计约 24.8 GB）
    log("=== [5] 增量归档九合一 Pro 套件权重至 MyDrive/colab-studio-pro/ ===")
    WORK = Path("/content/studio_workspace")
    pro_tars = [
        (WORK / "audio_pro/ACE-Step-1.5/checkpoints", DRIVE_PRO / "audio/acestep-1.5-checkpoints.tar", int(8.5 * 1024**3)),
        (WORK / "audio_pro/MMAudio/weights", DRIVE_PRO / "audio/mmaudio-weights.tar", int(3.5 * 1024**3)),
        (WORK / "audio_pro/MMAudio/ext_weights", DRIVE_PRO / "audio/mmaudio-ext-weights.tar", int(1.8 * 1024**3)),
        (Path("/root/.cache/huggingface/hub/models--apple--DFN5B-CLIP-ViT-H-14-384"), DRIVE_PRO / "audio/mmaudio-clip-vit-h14.tar", int(3.0 * 1024**3)),
        (WORK / "video_post/SeedVR2/models", DRIVE_PRO / "post/seedvr2-3b-fp8.tar", int(3.2 * 1024**3)),
        (WORK / "video_post/LatentSync/checkpoints", DRIVE_PRO / "post/latentsync-1.6.tar", int(4.4 * 1024**3)),
        (Path("/root/.cache/huggingface/hub/models--stabilityai--sd-vae-ft-mse"), DRIVE_PRO / "post/sd-vae-ft-mse.tar", int(280 * 1024**2)),
        (WORK / "video_post/birefnet_model", DRIVE_PRO / "post/birefnet.tar", int(350 * 1024**2)),
        (WORK / "video_post/Practical-RIFE/train_log", DRIVE_PRO / "post/rife-v4.25.tar", int(15 * 1024**2)),
        (WORK / "video_post/realesrgan_weights", DRIVE_PRO / "post/realesrgan.tar", int(70 * 1024**2)),
    ]
    for src_dir, dst_tar, min_b in pro_tars:
        if dst_tar.exists() and dst_tar.stat().st_size >= min_b:
            log(f"Drive 已有 {dst_tar.name} ({dst_tar.stat().st_size/1024**3:.2f} GB)，跳过")
        elif src_dir.exists() and any(src_dir.iterdir()):
            tar_dir_to_drive(src_dir, dst_tar, min_b)
        else:
            log(f"本机未找到 {src_dir}，跳过 {dst_tar.name}")

    shutil.rmtree(STAGE, ignore_errors=True)
    log("=== 九合一全栈 Google Drive 资产补齐完成！ ===")


if __name__ == "__main__":
    main()
