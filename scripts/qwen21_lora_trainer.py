#!/usr/bin/env python3
"""ComfyUI 原生 Qwen-Image 2.1 BF16 单卡 LoRA 炼丹脚本 (零重复权重，100% 兼容 ComfyUI LoraLoader)。

直接复用 /content/ComfyUI 官方模型加载器与 comfy_extras/nodes_train.py 训练管线：
  - DiT : /content/ComfyUI/models/diffusion_models/qwen_image_2.1_bf16.safetensors
  - TE  : /content/ComfyUI/models/text_encoders/qwen3vl_8b_bf16.safetensors (Qwen3-VL-8B)
  - VAE : /content/ComfyUI/models/vae/qwen_image_2.1_vae_bf16.safetensors
支持 lora / lokr / oft 算法、BF16 满血训练、梯度检查点与实时 step/loss 日志输出。
"""
from __future__ import annotations

import argparse
import gc
import math
import os
import sys
import time
from pathlib import Path

COMFY_DIR = Path("/content/ComfyUI")
if str(COMFY_DIR) not in sys.path:
    sys.path.insert(0, str(COMFY_DIR))

import numpy as np
import torch
from PIL import Image, ImageOps
import safetensors.torch


def log(msg: str) -> None:
    print(f"[qwen21-train {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def load_image_tensor(path: Path, max_res: int) -> torch.Tensor:
    """读取图片并等比缩放至 16 的倍数，返回 ComfyUI 格式 [1, H, W, 3] float32 in [0, 1]。"""
    im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    w, h = im.size
    # 保持宽高比，面积对齐 max_res * max_res（或不超过 max_res），且宽高为 32 的倍数（VAE 16x + patch 安全）
    scale = math.sqrt((max_res * max_res) / max(w * h, 1))
    nw = max(256, int(round((w * scale) / 32.0)) * 32)
    nh = max(256, int(round((h * scale) / 32.0)) * 32)
    # 限制极端长宽比不超过 1.5*max_res
    cap = int(round((max_res * 1.5) / 32.0)) * 32
    if nw > cap:
        nh = max(256, int(round((nh * cap / nw) / 32.0)) * 32)
        nw = cap
    if nh > cap:
        nw = max(256, int(round((nw * cap / nh) / 32.0)) * 32)
        nh = cap
    im = im.resize((nw, nh), Image.Resampling.LANCZOS)
    arr = np.asarray(im, dtype=np.float32) / 255.0
    return torch.from_numpy(arr).unsqueeze(0)


def main() -> None:
    ap = argparse.ArgumentParser(description="Native ComfyUI Qwen-Image 2.1 BF16 LoRA Trainer")
    ap.add_argument("--dataset-dir", required=True)
    ap.add_argument("--output-path", required=True)
    ap.add_argument("--dit", default="/content/ComfyUI/models/diffusion_models/qwen_image_2.1_bf16.safetensors")
    ap.add_argument("--vae", default="/content/ComfyUI/models/vae/qwen_image_2.1_vae_bf16.safetensors")
    ap.add_argument("--text-encoder", default="/content/ComfyUI/models/text_encoders/qwen3vl_8b_bf16.safetensors")
    ap.add_argument("--resolution", type=int, default=1024)
    ap.add_argument("--rank", type=int, default=16)
    ap.add_argument("--steps", type=int, default=300)
    ap.add_argument("--batch-size", type=int, default=1)
    ap.add_argument("--grad-acc", type=int, default=1)
    ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--optimizer", default="AdamW", choices=["AdamW", "Adam", "SGD", "RMSprop"])
    ap.add_argument("--algorithm", default="lora", choices=["lora", "lokr", "oft"])
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--default-caption", default="custom style")
    args = ap.parse_args()

    ds_dir = Path(args.dataset_dir)
    imgs = [p for p in sorted(ds_dir.iterdir()) if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp")]
    if not imgs:
        raise RuntimeError(f"数据集目录无图片: {ds_dir}")

    captions = []
    for p in imgs:
        tp = p.with_suffix(".txt")
        cap = tp.read_text(encoding="utf-8", errors="replace").strip() if tp.exists() else ""
        captions.append(cap or args.default_caption)

    log(f"加载 ComfyUI 原生 Qwen-Image 2.1 训练管线 ({len(imgs)} 图, res={args.resolution}, rank={args.rank}, steps={args.steps}, lr={args.lr}, algo={args.algorithm})")

    # 初始化 ComfyUI 核心与内置训练模块
    import folder_paths
    import comfy.model_management as mm
    import comfy.sd
    import comfy.utils
    import comfy_extras.nodes_train as nt

    t0 = time.time()

    # ── Phase 1: 用官方 Qwen-Image 2.1 VAE 预编码所有图片 ──
    log(f"[1/3] 加载 Qwen-Image 2.1 VAE 编码 {len(imgs)} 张训练图...")
    vae_sd = comfy.utils.load_torch_file(args.vae)
    vae = comfy.sd.VAE(sd=vae_sd)
    del vae_sd
    latents_list = []
    with torch.inference_mode():
        for idx, p in enumerate(imgs, 1):
            px = load_image_tensor(p, args.resolution)
            lat = vae.encode(px[:, :, :, :3]).cpu()
            latents_list.append({"samples": lat})
            if idx <= 3 or idx == len(imgs) or idx % 10 == 0:
                log(f"  VAE 编码 [{idx}/{len(imgs)}] {p.name} -> latent {tuple(lat.shape)}")
    del vae
    mm.unload_all_models()
    gc.collect()
    torch.cuda.empty_cache()

    # ── Phase 2: 用官方 Qwen3-VL-8B 文本编码器预编码全部提示词 ──
    log(f"[2/3] 加载 Qwen3-VL-8B 编码 {len(captions)} 条打标文本...")
    clip = comfy.sd.load_clip(
        ckpt_paths=[args.text_encoder],
        embedding_directory=folder_paths.get_folder_paths("embeddings"),
        clip_type=comfy.sd.CLIPType.QWEN_IMAGE,
    )
    positive_list = []
    with torch.inference_mode():
        for idx, cap in enumerate(captions, 1):
            tokens = clip.tokenize(cap)
            cond = clip.encode_from_tokens_scheduled(tokens)
            # 将 conditioning 移至 CPU 释放显存
            cpu_cond = []
            for t_emb, c_dict in cond:
                nd = {}
                for k, v in c_dict.items():
                    nd[k] = v.cpu() if torch.is_tensor(v) else v
                cpu_cond.append([t_emb.cpu() if torch.is_tensor(t_emb) else t_emb, nd])
            positive_list.append(cpu_cond)
            if idx <= 3 or idx == len(captions) or idx % 10 == 0:
                log(f"  TE 编码 [{idx}/{len(captions)}] -> {cap[:60]}")
    del clip
    mm.unload_all_models()
    gc.collect()
    torch.cuda.empty_cache()

    # ── Phase 3: 加载 Qwen-Image 2.1 BF16 DiT 并执行 ComfyUI 原生 LoRA 训练 ──
    log("[3/3] 加载 Qwen-Image 2.1 满血 BF16 DiT 并注入 LoRA 适配器...")
    model_patcher = comfy.sd.load_diffusion_model(args.dit)

    total_steps = max(1, int(args.steps))
    grad_acc = max(1, int(args.grad_acc))
    batch_size = max(1, min(len(imgs), int(args.batch_size)))
    dtype = torch.bfloat16
    lora_dtype = torch.bfloat16

    with torch.inference_mode(False):
        mp = model_patcher.clone(force_deepcopy=True)
        mp.set_model_compute_dtype(dtype)
        latents = nt._process_latents_standard_mode(latents_list)
        latents, num_images, multi_res = nt._prepare_latents_and_count(latents, dtype, bucket_mode=False)
        positive = nt._process_conditioning(positive_list)
        positive = nt._validate_and_expand_conditioning(positive, num_images, bucket_mode=False)

        mp.model.requires_grad_(False).train()
        algo_key = {k.lower(): k for k in nt.adapter_maps.keys()}.get(args.algorithm.lower(), "LoRA")
        lora_sd, _adapters = nt._setup_lora_adapters(mp, {}, algo_key, lora_dtype, args.rank)
        log(f"已注入 {len(lora_sd)} 个 LoRA 张量 (algorithm={algo_key}, rank={args.rank}, multi_res={multi_res})")

        optimizer = nt._create_optimizer(args.optimizer, lora_sd.values(), args.lr)
        criterion = nt._create_loss_function("MSE")

        # 训练期关闭推理用前缀 KV 缓存，避免梯度检查点重算前后分支不一致
        if hasattr(mp.model.diffusion_model, "can_cache_prefix"):
            mp.model.diffusion_model.can_cache_prefix = lambda *a, **kw: False
        if hasattr(mp.model.diffusion_model, "reset_prefix_cache"):
            mp.model.diffusion_model.reset_prefix_cache(False)

        modules_to_patch = list(getattr(mp.model.diffusion_model, "transformer_blocks", []))
        if not modules_to_patch:
            modules_to_patch = nt.find_modules_at_depth(mp.model.diffusion_model, depth=2)
        log(f"启用逐块梯度检查点: {len(modules_to_patch)} 个 Transformer Block")
        for m in modules_to_patch:
            nt.patch(m, offloading=False)

        torch.cuda.empty_cache()
        mm.load_models_gpu([mp], memory_required=1e20, force_full_load=True)
        torch.cuda.empty_cache()

        step_counter = [0]
        train_t0 = time.time()

        def loss_callback(loss_val: float) -> None:
            step_counter[0] += 1
            st = step_counter[0]
            dt = max(time.time() - train_t0, 0.01)
            spd = st / dt
            if st == 1 or st == total_steps or st % max(1, min(10, total_steps // 10)) == 0:
                log(f"step {st}/{total_steps} loss={float(loss_val):.5f} ({spd:.2f} it/s)")

        train_sampler = nt.TrainSampler(
            criterion,
            optimizer,
            loss_callback=loss_callback,
            batch_size=batch_size,
            grad_acc=grad_acc,
            total_steps=total_steps * grad_acc,
            seed=args.seed,
            training_dtype=dtype,
            real_dataset=latents if multi_res else None,
            use_grad_scaler=False,
        )
        guider = nt.TrainGuider(mp, offloading=False)
        guider.set_conds(positive)

        try:
            mm.in_training = True
            nt._run_training_loop(guider, train_sampler, latents, num_images, args.seed, bucket_mode=False, multi_res=multi_res)
        finally:
            mm.in_training = False
            for m in mp.model.modules():
                nt.unpatch(m)

        del train_sampler, optimizer

        save_sd = {}
        for k, v in lora_sd.items():
            save_sd[k] = v.detach().to("cpu").contiguous()

        out_path = Path(args.output_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        safetensors.torch.save_file(save_sd, str(out_path))
        size_mb = out_path.stat().st_size / 1048576.0
        log(f"✅ 训练完成！已保存 {out_path} ({size_mb:.1f} MB, {len(save_sd)} tensors, 总耗时 {time.time()-t0:.1f}s)")


if __name__ == "__main__":
    main()
