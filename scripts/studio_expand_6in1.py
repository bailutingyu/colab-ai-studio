#!/usr/bin/env python3
"""将基础双工坊 (Qwen Image 2.1 + MiniMax H3) 一键扩展为「六合一云端 AI 创作中枢」：
  + Tela Blackwell NVFP4 极速控制台 (8920)
  + WhisperX large-v3 ASR 服务与工作台 (9911)
  + Qwen4-35B-A3B 无审查版 (Q4_K_M, llama-server CUDA 12.8 + 131K 上下文 + 线上 WebUI, 8001)
  + TTS 多引擎声音克隆工作台 (F5-TTS / IndexTTS-2 / VoxCPM2 / Qwen3-TTS, 8323/8321)
  + 六合一聚合门户网关 + 全栈 VRAM 智能显存管家 (18899)
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

WORK = Path("/content/studio_workspace")
MODELS = Path("/content/ComfyUI/models")
DRIVE_H3 = Path("/content/drive/MyDrive/colab-minimax-h3")
DRIVE_Q4 = Path("/content/drive/MyDrive/colab-qwen4-cache")
DRIVE_AUDIO = Path("/content/drive/MyDrive/colab-studio-audio")
DRIVE_PRO = Path("/content/drive/MyDrive/colab-studio-pro")
TELA_BIN = WORK / "tela/bin/tela"
TELA_APP = Path("/content/Tela-WebUI")
LLAMA_DIR = WORK / "llama"
QWEN4_DIR = WORK / "qwen4"
ASR_VENV = WORK / "asr_venv"
INFO_FILE = Path("/content/studio_live_info.json")
def _resolve_llm_api_key() -> str:
    env_key = os.environ.get("STUDIO_LLM_API_KEY", "").strip()
    if env_key:
        return env_key
    if INFO_FILE.exists():
        try:
            saved = json.loads(INFO_FILE.read_text(encoding="utf-8")).get("llm_api_key", "").strip()
            if saved:
                return saved
        except Exception:
            pass
    return f"sk-studio-{secrets.token_urlsafe(18)}"


LLM_API_KEY = _resolve_llm_api_key()


def log(msg: str) -> None:
    print(f"[6in1 {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run(cmd: str, check: bool = True, env: dict | None = None) -> subprocess.CompletedProcess:
    e = os.environ.copy()
    if env:
        e.update(env)
    r = subprocess.run(cmd, shell=True, env=e, capture_output=True, text=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"cmd failed ({r.returncode}): {cmd}\n{r.stderr[-1000:]}")
    return r


def copy_from_drive(drive_src: Path, dst: Path, min_bytes: int) -> bool:
    if not (drive_src.exists() and drive_src.stat().st_size >= min_bytes):
        return False
    dst.parent.mkdir(parents=True, exist_ok=True)
    total = drive_src.stat().st_size
    tmp = dst.with_suffix(dst.suffix + ".part")
    t0 = time.time()
    log(f"命中 Google Drive 缓存，一键导入 {dst.name} ({total/1024**3:.2f} GB)...")
    with open(drive_src, "rb") as sf, open(tmp, "wb") as df:
        while True:
            buf = sf.read(32 * 1024 * 1024)
            if not buf:
                break
            df.write(buf)
    tmp.replace(dst)
    log(f"Drive 导入完成: {dst.name} ({time.time()-t0:.1f}s)")
    return True


def dl_curl(url: str, dst: Path, min_bytes: int, drive_src: Path | None = None) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists() and dst.stat().st_size >= min_bytes:
        log(f"复用已有文件: {dst.name} ({dst.stat().st_size/1024**3:.2f} GB)")
        return
    if drive_src and copy_from_drive(drive_src, dst, min_bytes):
        return
    part = dst.with_suffix(dst.suffix + ".part")
    t0 = time.time()
    log(f"拉取 {dst.name} ...")
    for attempt in range(1, 4):
        p = subprocess.run(["curl", "-fL", "-C", "-", "--retry", "5", "--retry-delay", "5", "-sS", "-o", str(part), url])
        if p.returncode == 0 and part.exists() and part.stat().st_size >= min_bytes:
            part.replace(dst)
            log(f"就绪: {dst.name} ({dst.stat().st_size/1024**3:.2f} GB, {time.time()-t0:.1f}s)")
            return
        time.sleep(3)
    raise RuntimeError(f"下载失败: {url}")


def setup_tela() -> bool:
    log("=== [1/4] 补齐 Tela 权重并启动 Tela 极速控制台 (8920) ===")
    if not TELA_BIN.exists():
        log("未检测到 tela 二进制（可能非 Blackwell/Ada GPU），跳过 Tela 控制台。")
        return False
    dl_curl(
        "https://huggingface.co/Comfy-Org/MiniMax-H3/resolve/main/vae/minimax_h3_video_vae_int8_convrot.safetensors",
        MODELS / "vae/minimax_h3_video_vae_int8_convrot.safetensors",
        int(2.4 * 1024**3),
        drive_src=DRIVE_H3 / "models/vae/minimax_h3_video_vae_int8_convrot.safetensors",
    )
    # ComfyUI 与 Tela 高规格统一共用 fl2va_int8 + ref2va_int8（不再重复下载 24GB NVFP4 副本，腾出空间给音频/后期/炼丹）
    for dup in ("minimax-h3-fl2va-nvfp4.safetensors", "minimax-h3-ref2va-nvfp4.safetensors"):
        dp = MODELS / "diffusion_models" / dup
        if dp.exists() and (MODELS / "diffusion_models/minimax_h3_fl2va_int8_convrot.safetensors").exists():
            dp.unlink()
    TELA_APP.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile("/content/Tela-WebUI-colab.zip", "r") as zf:
        zf.extractall(TELA_APP)
    # 注入全功能暗黑 Tela 创作台前端（零侵入原仓库，自动保留全部后端 API）
    srv_p = TELA_APP / "server.mjs"
    if srv_p.exists():
        srv_txt = srv_p.read_text(encoding="utf-8")
        # 兼容 Tela v0.5+ (abi v5) 的 doctor.models.text_encoders 数组格式
        old_te = "if (doc.doctor && doc.doctor.models && !doc.doctor.models.text_encoder) {"
        new_te = "if (doc.doctor && doc.doctor.models && !(doc.doctor.models.text_encoder || (Array.isArray(doc.doctor.models.text_encoders) && doc.doctor.models.text_encoders.length > 0))) {"
        if old_te in srv_txt:
            srv_txt = srv_txt.replace(old_te, new_te, 1)
        ui_src = Path("/content/tela_studio_ui.html")
        if ui_src.exists():
            shutil.copy2(ui_src, TELA_APP / "studio_ui.html")
            needle = "res.end(INDEX_HTML)"
            patch = "res.end(existsSync(join(__dirname, 'studio_ui.html')) ? readFileSync(join(__dirname, 'studio_ui.html'), 'utf8') : INDEX_HTML)"
            if needle in srv_txt and "studio_ui.html" not in srv_txt:
                srv_txt = srv_txt.replace(needle, patch, 1)
        srv_p.write_text(srv_txt, encoding="utf-8")
    vp = TELA_APP / "version.json"
    if vp.exists():
        try:
            vj = json.loads(vp.read_text(encoding="utf-8"))
            vj["tela_version"] = "v0.5.25"
            vp.write_text(json.dumps(vj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass
    local_presets = Path.home() / ".local/presets"
    local_presets.mkdir(parents=True, exist_ok=True)
    for pf in (TELA_APP / "presets").glob("*.txt"):
        shutil.copy2(pf, local_presets / pf.name)
    local_bin = Path.home() / ".local/bin"
    local_bin.mkdir(parents=True, exist_ok=True)
    if not (local_bin / "tela").exists():
        (local_bin / "tela").symlink_to(TELA_BIN)
    tela_home = Path.home() / ".tela"
    tela_home.mkdir(parents=True, exist_ok=True)
    if not (tela_home / "models").exists():
        (tela_home / "models").symlink_to(MODELS)

    (TELA_APP / "config.json").write_text(json.dumps({
        "port": 8920, "bind": "127.0.0.1", "allow_from": [],
        "models_dir": str(MODELS), "tela_bin": str(TELA_BIN),
        "comfyui_url": "http://127.0.0.1:8188", "hf_endpoint": "",
    }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    subprocess.run("pkill -f '/content/Tela-WebUI/server.mjs' || true", shell=True)
    time.sleep(0.5)
    env = os.environ.copy()
    env.update({"TELA_MODELS": str(MODELS), "COMFYUI_MODELS": str(MODELS), "PATH": f"{local_bin}:{TELA_BIN.parent}:" + env.get("PATH", "")})
    node_bin = shutil.which("node") or "/tools/node/bin/node"
    lf = open(WORK / "tela_webui.log", "w", encoding="utf-8")
    subprocess.Popen([node_bin, str(TELA_APP / "server.mjs")], cwd=str(TELA_APP), env=env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(20):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen("http://127.0.0.1:8920/api/ping", timeout=3) as r:
                if r.status == 200:
                    lf.close()
                    log("✅ Tela 控制台就绪 (8920)")
                    return True
        except Exception:
            pass
    lf.close()
    return False


def setup_asr() -> bool:
    log("=== [2/4] 部署 WhisperX large-v3 ASR (9911) ===")
    py = ASR_VENV / "bin/python"
    if not py.exists():
        run(f"uv venv {ASR_VENV} --python python3.12 --seed")
        run(f"uv pip install --python {py} torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128", env={"UV_HTTP_TIMEOUT": "300"})
        run(f"uv pip install --python {py} flask whisperx faster-whisper ctranslate2", env={"UV_HTTP_TIMEOUT": "300"})
    # 优先从 Google Drive 一键导入 WhisperX large-v3 + 对齐缓存
    asr_cache = WORK / "asr_hf_cache"
    asr_tar = DRIVE_AUDIO / "asr/whisperx-large-v3-cache.tar"
    if not (asr_cache.exists() and any(asr_cache.iterdir())) and asr_tar.exists() and asr_tar.stat().st_size > 1024**3:
        t0 = time.time()
        asr_cache.mkdir(parents=True, exist_ok=True)
        log(f"命中 Google Drive 缓存，解包 {asr_tar.name} -> {asr_cache} ...")
        with tarfile.open(asr_tar, "r") as tf:
            tf.extractall(asr_cache)
        log(f"ASR 缓存导入完成 ({time.time()-t0:.1f}s)")
    subprocess.run("pkill -f '/content/studio_asr_server.py' || true", shell=True)
    time.sleep(0.5)
    env = os.environ.copy()
    env.update({
        "ASR_HOST": "127.0.0.1", "ASR_PORT": "9911", "ASR_MODEL": "large-v3",
        "ASR_DEVICE": "cuda", "ASR_IDLE_TIMEOUT_SEC": "0", "HF_HOME": str(WORK / "asr_hf_cache"),
        "MPLBACKEND": "Agg", "HF_HUB_DISABLE_XET": "1",
    })
    lf = open(WORK / "asr_server.log", "w", encoding="utf-8")
    subprocess.Popen([str(py), "-u", "/content/studio_asr_server.py"], env=env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(25):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen("http://127.0.0.1:9911/health", timeout=3) as r:
                if r.status == 200:
                    lf.close()
                    log("✅ WhisperX ASR 就绪 (9911)")
                    return True
        except Exception:
            pass
    lf.close()
    return False


def setup_qwen4() -> bool:
    log("=== [3/4] 部署 Qwen4-35B-A3B 无审查版 + 线上 WebUI (8001) ===")
    # 若 G4 上同时下了 Qwen Image 2.1 的 INT8 备选档，优先清理腾出 15.5 GB 给 Qwen4
    for rel in ("diffusion_models/qwen_image_2.1_int8_convrot.safetensors", "text_encoders/qwen3vl_8b_int8_convrot.safetensors"):
        p = MODELS / rel
        if p.exists():
            p.unlink()

    LLAMA_DIR.mkdir(parents=True, exist_ok=True)
    QWEN4_DIR.mkdir(parents=True, exist_ok=True)
    Path("/content/qwen4_webui").mkdir(parents=True, exist_ok=True)
    if Path("/content/qwen4_webui_index.html").exists():
        shutil.copy2("/content/qwen4_webui_index.html", "/content/qwen4_webui/index.html")

    rel = "b13024"
    if not (LLAMA_DIR / "llama-server").exists():
        for name, dname, url in (
            ("llama.tar.gz", f"llama-{rel}-cuda12.8.tar.gz", f"https://github.com/ggml-org/llama.cpp/releases/download/{rel}/llama-{rel}-bin-ubuntu-cuda-12.8-x64.tar.gz"),
            ("cudart.tar.gz", f"cudart-{rel}-cuda12.8.tar.gz", f"https://github.com/ggml-org/llama.cpp/releases/download/{rel}/cudart-llama-{rel}-bin-ubuntu-cuda-12.8-x64.tar.gz"),
        ):
            tp = WORK / name
            d_tar = DRIVE_Q4 / dname
            if d_tar.exists() and d_tar.stat().st_size > 50 * 1024 * 1024:
                log(f"命中 Google Drive 缓存: {dname}")
                shutil.copy2(d_tar, tp)
            else:
                subprocess.run(["curl", "-fL", "--retry", "3", "-sS", "-o", str(tp), url], check=True)
            with tarfile.open(tp, "r:gz") as tf:
                for m in tf.getmembers():
                    if m.isfile():
                        dst = LLAMA_DIR / Path(m.name).name
                        with tf.extractfile(m) as sf, open(dst, "wb") as df:
                            shutil.copyfileobj(sf, df)
                        if dst.name.startswith("llama-"):
                            dst.chmod(0o755)
                    elif m.issym():
                        dst = LLAMA_DIR / Path(m.name).name
                        if dst.exists() or dst.is_symlink():
                            dst.unlink()
                        dst.symlink_to(m.linkname)
            tp.unlink(missing_ok=True)
        for p in LLAMA_DIR.iterdir():
            if p.is_file() and not p.is_symlink() and ".so" not in p.name and p.name not in {"llama-server", "llama-cli"}:
                p.unlink(missing_ok=True)

    gguf = QWEN4_DIR / "Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf"
    dl_curl(
        "https://huggingface.co/OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF/resolve/main/Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf",
        gguf,
        int(30 * 1024**3),
        drive_src=DRIVE_Q4 / "models/Qwen4-35B-A3B-Uncensored-Q4_K_M.gguf",
    )
    mmproj = QWEN4_DIR / "mmproj-Qwen4-35B-A3B-Uncensored-BF16.gguf"
    dl_curl(
        "https://huggingface.co/OpenUncensored/Qwen4-35B-A3B-Uncensored-GGUF/resolve/main/mmproj-Qwen4-35B-A3B-Uncensored-BF16.gguf",
        mmproj,
        int(700 * 1024**2),
        drive_src=DRIVE_Q4 / "models/mmproj-Qwen4-35B-A3B-Uncensored-BF16.gguf",
    )

    subprocess.run("pkill -f '/content/studio_llm_server.py' || true", shell=True)
    time.sleep(0.5)
    env = os.environ.copy()
    env.update({
        "LLM_HOST": "127.0.0.1", "LLM_PORT": "8001", "LLAMA_PORT": "8000",
        "LLAMA_BIN": str(LLAMA_DIR / "llama-server"), "LLAMA_LIB": str(LLAMA_DIR),
        "LLM_MODEL_PATH": str(gguf), "LLM_MMPROJ_PATH": str(mmproj),
        "LLM_MODEL_ALIAS": "OpenUncensored/Qwen4-35B-A3B-Uncensored-Q4_K_M",
        "LLM_API_KEY": LLM_API_KEY, "LLM_CTX_SIZE": "131072", "LLM_WEBUI_HTML": "/content/qwen4_webui/index.html",
    })
    lf = open(WORK / "studio_llm_mgr.log", "w", encoding="utf-8")
    subprocess.Popen(["python3", "-u", "/content/studio_llm_server.py"], env=env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    for _ in range(20):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen("http://127.0.0.1:8001/api/status", timeout=3) as r:
                if r.status == 200:
                    lf.close()
                    log("✅ Qwen4 35B 无审查版管理器就绪 (8001)")
                    return True
        except Exception:
            pass
    lf.close()
    return False


def swap_gateway() -> None:
    log("=== [4/4] 切换至六合一统一网关与优化门户 (18899) ===")
    info = json.loads(INFO_FILE.read_text(encoding="utf-8"))
    user, pw = info["webui_auth_user"], info["webui_auth_pass"]
    pub_url = info["studio_public_url"]
    gpu_name = (info.get("gpu") or {}).get("name", "NVIDIA RTX PRO 6000")

    gw_dst = WORK / "studio_gateway_v2.py"
    shutil.copy2("/content/studio_gateway_v2.py", gw_dst)
    if Path("/content/studio_extras.py").exists():
        shutil.copy2("/content/studio_extras.py", WORK / "studio_extras.py")
    if Path("/content/studio_tunnel_watchdog.py").exists():
        shutil.copy2("/content/studio_tunnel_watchdog.py", WORK / "studio_tunnel_watchdog.py")
    # 确保 edge-tts 已安装并预置内置入门声音库
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "edge-tts"], check=False)
    try:
        sys.path.insert(0, str(WORK))
        import studio_extras as _ext
        seeded = _ext.seed_builtin_voices()
        if seeded:
            log(f"已预置 {len(seeded)} 个开箱即用入门克隆声线: {seeded}")
    except Exception as e:
        log(f"预置内置声线跳过: {e}")

    subprocess.run("pkill -f 'studio_gateway' || true", shell=True)
    time.sleep(0.6)
    env = os.environ.copy()
    env.update({
        "STUDIO_LISTEN_PORT": "18899", "STUDIO_AUTH_USER": user, "STUDIO_AUTH_PASS": pw,
        "STUDIO_LLM_API_KEY": LLM_API_KEY, "STUDIO_GPU_LABEL": gpu_name,
    })
    lf = open(WORK / "gateway_v2.log", "w", encoding="utf-8")
    p = subprocess.Popen(["python3", "-u", str(gw_dst)], env=env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    auth = {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}
    for _ in range(25):
        time.sleep(0.4)
        try:
            req = urllib.request.Request("http://127.0.0.1:18899/studio/api/status", headers=auth)
            with urllib.request.urlopen(req, timeout=5) as r:
                if r.status == 200:
                    lf.close()
                    cf_url = os.environ.get("CLOUDFLARE_PUBLIC_URL", "").strip().rstrip("/")
                    eff_url = cf_url or pub_url
                    info.update({
                        "version": "studio-11in1-pro",
                        "studio_public_url": eff_url,
                        "image_public_url": f"{eff_url}/apps/image/",
                        "video_public_url": f"{eff_url}/apps/video/",
                        "tela_public_url": f"{eff_url}/apps/tela/",
                        "llm_public_url": f"{eff_url}/apps/llm/",
                        "llm_api_base": f"{eff_url}/apps/llm/v1",
                        "llm_api_key": LLM_API_KEY,
                        "llm_model": "OpenUncensored/Qwen4-35B-A3B-Uncensored-Q4_K_M",
                        "tts_public_url": f"{eff_url}/apps/tts/",
                        "asr_public_url": f"{eff_url}/apps/asr/",
                        "asr_model": "large-v3",
                        "audio_public_url": f"{eff_url}/apps/audio/",
                        "post_public_url": f"{eff_url}/apps/post/",
                        "lora_public_url": f"{eff_url}/apps/lora/",
                        "render_public_url": f"{eff_url}/apps/render/",
                        "drive_public_url": f"{eff_url}/apps/drive/",
                    })
                    info.setdefault("pids", {})["gateway"] = p.pid
                    INFO_FILE.write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                    # 启动隧道自愈看门狗（支持可选固定域名 CLOUDFLARE_TUNNEL_TOKEN）
                    wd_p = WORK / "studio_tunnel_watchdog.py"
                    if wd_p.exists():
                        subprocess.run("pkill -f 'studio_tunnel_watchdog.py' || true", shell=True)
                        time.sleep(0.3)
                        wd_log = open(WORK / "tunnel_watchdog.log", "w", encoding="utf-8")
                        subprocess.Popen(["python3", "-u", str(wd_p)], env=env, stdin=subprocess.DEVNULL, stdout=wd_log, stderr=subprocess.STDOUT, start_new_session=True)
                        wd_log.close()
                    log("✅ 六合一统一网关 + AI 协议 + 隧道自愈已就绪！")
                    return
        except Exception:
            pass
    lf.close()
    raise RuntimeError("六合一网关启动失败")


def _untar_if_drive(drive_tar: Path, dst_dir: Path, min_bytes: int) -> bool:
    if dst_dir.exists() and any(dst_dir.iterdir()):
        return True
    if drive_tar.exists() and drive_tar.stat().st_size >= min_bytes:
        t0 = time.time()
        dst_dir.mkdir(parents=True, exist_ok=True)
        log(f"命中 Google Drive Pro 缓存，解包 {drive_tar.name} -> {dst_dir} ...")
        with tarfile.open(drive_tar, "r") as tf:
            tf.extractall(dst_dir)
        log(f"解包完成: {drive_tar.name} ({time.time()-t0:.1f}s)")
        return True
    return False


def setup_pro_suites() -> None:
    """部署并拉起三大 Pro 套件：Audio Pro (8930) + Video Post-Pro (8940) + LoRA Forge (8950)。"""
    log("=== [4/5] 部署三大 Pro 套件 (Audio Pro / Video Post-Pro / LoRA Forge) ===")
    aud_venv = WORK / "audio_pro/.venv"
    py = aud_venv / "bin/python"
    if not py.exists():
        run(f"uv venv {aud_venv} --python python3.12 --seed")
        # 优先硬链 F5-TTS/.venv 的 torch==2.8.0+cu128 零额外占盘
        f5_sp = Path("/content/TTS-Engines/F5-TTS/.venv/lib/python3.12/site-packages")
        ap_sp = aud_venv / "lib/python3.12/site-packages"
        if f5_sp.exists():
            for pkg in ("torch", "torchaudio", "torio", "nvidia", "triton"):
                for p in f5_sp.glob(f"{pkg}*"):
                    dst = ap_sp / p.name
                    if not dst.exists():
                        if p.is_dir():
                            shutil.copytree(p, dst, copy_function=os.link)
                        else:
                            os.link(p, dst)
        else:
            run(f"uv pip install --python {py} torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128", env={"UV_HTTP_TIMEOUT": "300"})
        constraints = WORK / "audio_pro_constraints.txt"
        constraints.write_text("torch==2.8.0\ntorchaudio==2.8.0\ntorchvision==0.23.0\n", encoding="utf-8")
        run(
            f"uv pip install --python {py} --no-deps torchvision==0.23.0 --index-url https://download.pytorch.org/whl/cu128",
            env={"UV_HTTP_TIMEOUT": "300"},
        )
        # 完整解析全部传递依赖（绝不加 --no-deps，并用 constraints 锁定已硬链的 torch/torchaudio/torchvision）
        run(
            f"uv pip install --python {py} --extra-index-url https://download.pytorch.org/whl/cu128 -c {constraints} "
            f"numpy typing-extensions filelock fsspec jinja2 markupsafe networkx sympy setuptools packaging pyyaml "
            f"requests tqdm regex tokenizers click hf-xet httpx protobuf flatbuffers absl-py ftfy tiktoken "
            f"julius lameenc sphn antlr4-python3-runtime dora-search openunmix treetable "
            f"demucs open_clip_torch timm spandrel omegaconf einops kornia kornia-rs lpips "
            f"face-alignment mediapipe scenedetect ffmpeg-python future DeepCache insightface "
            f"onnx onnxruntime-gpu ml-dtypes bitsandbytes toml diffusers transformers accelerate "
            f"safetensors huggingface-hub soundfile librosa scipy pillow opencv-python-headless av "
            f"python-speech-features loguru matplotlib scikit-image sounddevice",
            env={"UV_HTTP_TIMEOUT": "300", "MPLBACKEND": "Agg"},
            check=False,
        )

    # 克隆代码仓（体积仅数 MB）
    for repo, dst in (
        ("https://github.com/ace-step/ACE-Step-1.5", WORK / "audio_pro/ACE-Step-1.5"),
        ("https://github.com/hkchengrex/MMAudio", WORK / "audio_pro/MMAudio"),
        ("https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler", WORK / "video_post/SeedVR2"),
        ("https://github.com/hzwer/Practical-RIFE", WORK / "video_post/Practical-RIFE"),
        ("https://github.com/bytedance/LatentSync", WORK / "video_post/LatentSync"),
    ):
        if not dst.exists():
            run(f"git clone --depth 1 {repo} {dst}", check=False)

    # 优先从 MyDrive/colab-studio-pro/ 一键导入全部 Pro 权重
    _untar_if_drive(DRIVE_PRO / "audio/acestep-1.5-checkpoints.tar", WORK / "audio_pro/ACE-Step-1.5/checkpoints", int(8.0 * 1024**3))
    _untar_if_drive(DRIVE_PRO / "audio/mmaudio-weights.tar", WORK / "audio_pro/MMAudio/weights", int(3.5 * 1024**3))
    _untar_if_drive(DRIVE_PRO / "audio/mmaudio-ext-weights.tar", WORK / "audio_pro/MMAudio/ext_weights", int(1.8 * 1024**3))
    _untar_if_drive(DRIVE_PRO / "audio/mmaudio-clip-vit-h14.tar", Path("/root/.cache/huggingface/hub/models--apple--DFN5B-CLIP-ViT-H-14-384"), int(2.5 * 1024**3))
    _untar_if_drive(DRIVE_PRO / "post/seedvr2-3b-fp8.tar", WORK / "video_post/SeedVR2/models", int(3.0 * 1024**3))
    _untar_if_drive(DRIVE_PRO / "post/latentsync-1.6.tar", WORK / "video_post/LatentSync/checkpoints", int(4.0 * 1024**3))
    _untar_if_drive(DRIVE_PRO / "post/sd-vae-ft-mse.tar", Path("/root/.cache/huggingface/hub/models--stabilityai--sd-vae-ft-mse"), int(250 * 1024**2))
    _untar_if_drive(DRIVE_PRO / "post/birefnet.tar", WORK / "video_post/birefnet_model", int(300 * 1024**2))
    _untar_if_drive(DRIVE_PRO / "post/rife-v4.25.tar", WORK / "video_post/Practical-RIFE/train_log", int(10 * 1024**2))
    _untar_if_drive(DRIVE_PRO / "post/realesrgan.tar", WORK / "video_post/realesrgan_weights", int(60 * 1024**2))

    # 启动三大 Pro 服务 (8930 / 8940 / 8950)
    env = os.environ.copy()
    env.update({"MPLBACKEND": "Agg", "HF_HUB_DISABLE_XET": "1", "STUDIO_LLM_API_KEY": LLM_API_KEY})
    for name, script, port, logf in (
        ("Audio Pro", "/content/studio_audio_server.py", 8930, WORK / "audio_pro.log"),
        ("Video Post-Pro", "/content/studio_post_server.py", 8940, WORK / "post_pro.log"),
        ("LoRA Forge", "/content/studio_lora_server.py", 8950, WORK / "lora_forge.log"),
    ):
        if not Path(script).exists():
            continue
        subprocess.run(f"pkill -f '{script}' || true", shell=True)
        time.sleep(0.3)
        lf = open(logf, "w", encoding="utf-8")
        subprocess.Popen([str(py), "-u", script], env=env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(25):
            time.sleep(0.4)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=3) as r:
                    if r.status == 200:
                        log(f"✅ {name} 就绪 ({port})")
                        break
            except Exception:
                pass
        lf.close()


def setup_render_and_drive() -> None:
    """部署并启动 3D 渲染工坊 (8960, Blender OptiX + Three.js + NVENC) 与 Google Drive 云盘管理 (8970)。"""
    log("=== [5/6] 部署 3D 渲染工坊 (8960) 与 Google Drive 云盘管理 (8970) ===")
    info = json.loads(INFO_FILE.read_text(encoding="utf-8")) if INFO_FILE.exists() else {}
    user = info.get("webui_auth_user", "admin")
    pw = info.get("webui_auth_pass") or os.environ.get("STUDIO_AUTH_PASS", "")
    env = os.environ.copy()
    env.update({
        "STUDIO_LISTEN_PORT": "18899",
        "STUDIO_AUTH_USER": user,
        "STUDIO_AUTH_PASS": pw,
        "RENDER_STUDIO_HOST": "127.0.0.1",
        "RENDER_STUDIO_PORT": "8960",
        "RENDER_ROOT": "/opt/render",
        "RENDER_WORK": "/content/render_work",
        "DRIVE_STUDIO_HOST": "127.0.0.1",
        "DRIVE_STUDIO_PORT": "8970",
    })

    # 1. 启动 Google Drive 云盘管理 (8970，纯标准库秒启)
    if Path("/content/studio_drive_server.py").exists():
        subprocess.run("pkill -f '/content/studio_drive_server.py' || true", shell=True)
        time.sleep(0.3)
        lf = open(WORK / "drive_studio.log", "w", encoding="utf-8")
        dp = subprocess.Popen(["python3", "-u", "/content/studio_drive_server.py"], env=env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(20):
            time.sleep(0.3)
            try:
                with urllib.request.urlopen("http://127.0.0.1:8970/api/status", timeout=3) as r:
                    if r.status == 200:
                        log(f"✅ Drive Studio 就绪 (8970, PID={dp.pid})")
                        break
            except Exception:
                pass
        lf.close()

    # 2. 幂等安装 3D 渲染环境并启动 3D Render Studio (8960)
    if Path("/content/setup_render_env.py").exists() and not Path("/opt/render/env_manifest.json").exists():
        log("运行 /content/setup_render_env.py 安装 Blender 5.2.1 OptiX + Three.js + Playwright + NVENC...")
        subprocess.run([sys.executable, "-u", "/content/setup_render_env.py"], check=False)

    if Path("/content/studio_render_server.py").exists():
        subprocess.run("pkill -f '/content/studio_render_server.py' || true", shell=True)
        time.sleep(0.3)
        lf = open(WORK / "render_studio.log", "w", encoding="utf-8")
        rp = subprocess.Popen(["python3", "-u", "/content/studio_render_server.py"], env=env, stdin=subprocess.DEVNULL, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
        for _ in range(25):
            time.sleep(0.4)
            try:
                with urllib.request.urlopen("http://127.0.0.1:8960/api/status", timeout=3) as r:
                    if r.status == 200:
                        log(f"✅ 3D Render Studio 就绪 (8960, PID={rp.pid})")
                        break
            except Exception:
                pass
        lf.close()


def main() -> None:
    setup_tela()
    setup_asr()
    setup_qwen4()
    log("=== 安装 TTS 克隆工作台与多引擎 ===")
    subprocess.run([sys.executable, "-u", "/content/studio_tts_setup.py"], check=False)
    setup_pro_suites()
    setup_render_and_drive()
    swap_gateway()


if __name__ == "__main__":
    main()
