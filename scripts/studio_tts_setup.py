#!/usr/bin/env python3
"""在 Colab RTX PRO 6000 (G4) 上部署原版 TTS 克隆工作台 + 云端多引擎算力站。

部署结构：
  - /content/TTS-Console  (控制台 WebUI，监听 127.0.0.1:8323)
  - /content/TTS-Station  (网关 gateway.py，监听 127.0.0.1:8321 + workers/ + 对接本机 WhisperX 的 asr_once.py)
  - /content/TTS-Engines  (隔离 Python 3.12 + PyTorch 2.8 cu128 引擎虚拟环境与权重)
      * f5        : F5-TTS (F5TTS_v1_Base, 24kHz, 极速唯一超实时)
      * qwen      : Qwen3-TTS-12Hz-1.7B-Base (24kHz, 风格迁移最像本人)
      * voxcpm    : VoxCPM2 (48kHz 音质上限)
      * index     : IndexTTS-2 (22kHz, 免参考文本, 情感可控) [磁盘充裕时自动装]
      * vibevoice : VibeVoice-1.5B (24kHz, 多人对话轻量免转写) [磁盘充裕时自动装]
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile
from pathlib import Path

TTS_ZIP = Path("/content/TTS-WebUI-colab.zip")
CONSOLE_DIR = Path("/content/TTS-Console")
STATION_DIR = Path("/content/TTS-Station")
ENGINES_DIR = Path("/content/TTS-Engines")
WORK_ROOT = Path("/content/studio_workspace")
DRIVE_TTS = Path("/content/drive/MyDrive/colab-studio-audio/tts")


def log(msg: str) -> None:
    print(f"[tts-setup {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def free_gb() -> float:
    return shutil.disk_usage("/content").free / (1024**3)


def run(cmd: str, check: bool = True, env: dict | None = None, cwd: str | None = None) -> subprocess.CompletedProcess:
    log(f">>> {cmd}")
    e = os.environ.copy()
    if env:
        e.update(env)
    r = subprocess.run(cmd, shell=True, env=e, cwd=cwd, capture_output=True, text=True)
    if r.stdout:
        print(r.stdout[-1000:], flush=True)
    if r.stderr:
        print(r.stderr[-1000:], flush=True)
    if check and r.returncode != 0:
        raise RuntimeError(f"Command failed (rc={r.returncode}): {cmd}")
    return r


ASR_ONCE_CLOUD = r'''#!/usr/bin/env python3
"""云端版 asr_once.py：直接调用本机 WhisperX large-v3 服务 (127.0.0.1:9911/transcribe)。"""
import argparse
import json
import os
import uuid
import urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("--wav", required=True)
ap.add_argument("--out", required=True)
args = ap.parse_args()

boundary = "----TTSAsr" + uuid.uuid4().hex
parts = []

def add_field(name, value):
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n".encode("utf-8"))

add_field("sequential", "1")
add_field("beam_size", "3")

with open(args.wav, "rb") as f:
    audio_bytes = f.read()
fname = os.path.basename(args.wav) or "audio.wav"
parts.append(
    f"--{boundary}\r\nContent-Disposition: form-data; name=\"audio\"; filename=\"{fname}\"\r\n"
    f"Content-Type: audio/wav\r\n\r\n".encode("utf-8") + audio_bytes + b"\r\n"
)
parts.append(f"--{boundary}--\r\n".encode("utf-8"))
body = b"".join(parts)

req = urllib.request.Request(
    "http://127.0.0.1:9911/transcribe",
    data=body,
    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    method="POST",
)
with urllib.request.urlopen(req, timeout=300) as r:
    res = json.loads(r.read().decode("utf-8"))

text = (res.get("text") or "").strip()
if not text and res.get("segments_punctuated"):
    text = " ".join(s.get("text", "").strip() for s in res["segments_punctuated"]).strip()
elif not text and res.get("segments"):
    text = " ".join(s.get("text", "").strip() for s in res["segments"]).strip()

with open(args.out, "w", encoding="utf-8") as f:
    json.dump({"text": text, "language": res.get("language", "")}, f, ensure_ascii=False)
print("ASR_DONE")
'''


def ensure_py312_torch_venv(venv_dir: Path) -> Path:
    py = venv_dir / "bin/python"
    if not py.exists():
        run(f"uv venv {venv_dir} --python python3.12 --seed")
        run(
            f"uv pip install --python {py} torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128",
            env={"UV_HTTP_TIMEOUT": "300"},
        )
    return py


def extract_drive_tar(tar_name: str, dst_dir: Path) -> bool:
    tar_path = DRIVE_TTS / tar_name
    if not (tar_path.exists() and tar_path.stat().st_size > 100 * 1024 * 1024):
        return False
    dst_dir.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    log(f"命中 Google Drive 缓存，解包 {tar_name} ({tar_path.stat().st_size/1024**3:.2f} GB) -> {dst_dir} ...")
    with tarfile.open(tar_path, "r") as tf:
        tf.extractall(dst_dir)
    log(f"Drive 导入完成: {tar_name} ({time.time()-t0:.1f}s)")
    return True


def hf_snapshot_no_xet(repo_id: str, local_dir: Path, allow_patterns: list[str] | None = None, drive_tar: str | None = None) -> None:
    if drive_tar and extract_drive_tar(drive_tar, local_dir):
        return
    os.environ["HF_HUB_DISABLE_XET"] = "1"
    from huggingface_hub import snapshot_download
    local_dir.mkdir(parents=True, exist_ok=True)
    log(f"拉取 HF 仓库 {repo_id} -> {local_dir} ...")
    t0 = time.time()
    snapshot_download(
        repo_id=repo_id,
        local_dir=str(local_dir),
        allow_patterns=allow_patterns,
        max_workers=4,
        token=False,
    )
    log(f"仓库就绪: {repo_id} ({time.time() - t0:.1f}s)")


def setup_f5() -> dict:
    proj = ENGINES_DIR / "F5-TTS"
    proj.mkdir(parents=True, exist_ok=True)
    py = ensure_py312_torch_venv(proj / ".venv")
    run(f"uv pip install --python {py} f5-tts soundfile", env={"UV_HTTP_TIMEOUT": "300"})
    if not (proj / ".hf_cache").exists():
        extract_drive_tar("f5-tts-cache.tar", proj / ".hf_cache")
    # 预热校验 import + 下载 F5TTS_v1_Base 权重
    env = {
        "HF_HOME": str(proj / ".hf_cache"),
        "HF_HUB_CACHE": str(proj / ".hf_cache/hub"),
        "HF_HUB_DISABLE_XET": "1",
        "MPLBACKEND": "Agg",
    }
    run(f'{py} -c "import f5_tts; from f5_tts.api import F5TTS; print(\'f5_ok\')"', env=env)
    return {"python": str(py), "worker": "worker_f5.py", "port": 8331, "cwd": str(proj)}


def setup_qwen_tts() -> dict:
    if not shutil.which("sox"):
        run("DEBIAN_FRONTEND=noninteractive apt-get update -qq && apt-get install -y -qq sox libsox-fmt-all", check=False)
    proj = ENGINES_DIR / "Qwen3-TTS"
    proj.mkdir(parents=True, exist_ok=True)
    py = ensure_py312_torch_venv(proj / ".venv")
    run(f"uv pip install --python {py} qwen-tts soundfile", env={"UV_HTTP_TIMEOUT": "300"})
    model_dir = proj / "Qwen3-TTS-12Hz-1.7B-Base"
    if not (model_dir / "config.json").exists():
        hf_snapshot_no_xet("Qwen/Qwen3-TTS-12Hz-1.7B-Base", model_dir, drive_tar="Qwen3-TTS-12Hz-1.7B-Base.tar")
    run(f'{py} -c "from qwen_tts import Qwen3TTSModel; print(\'qwen_tts_ok\')"')
    return {"python": str(py), "worker": "worker_qwen.py", "port": 8335, "cwd": str(proj)}


def setup_voxcpm() -> dict:
    proj = ENGINES_DIR / "VoxCPM"
    proj.mkdir(parents=True, exist_ok=True)
    py = ensure_py312_torch_venv(proj / ".venv")
    run(f"uv pip install --python {py} voxcpm soundfile", env={"UV_HTTP_TIMEOUT": "300"})
    model_dir = proj / "pretrained_models/VoxCPM2"
    if not (model_dir / "config.json").exists():
        hf_snapshot_no_xet("openbmb/VoxCPM2", model_dir, drive_tar="VoxCPM2.tar")
    run(f'{py} -c "import voxcpm; print(\'voxcpm_ok\')"')
    return {"python": str(py), "worker": "worker_voxcpm.py", "port": 8333, "cwd": str(proj)}


def setup_index_tts() -> dict:
    proj = ENGINES_DIR / "index-tts"
    if not (proj / "indextts").exists():
        run(f"git clone --depth 1 https://github.com/index-tts/index-tts {proj}")
    py = ensure_py312_torch_venv(proj / ".venv")
    constraints = proj / ".constraints.txt"
    constraints.write_text("torch==2.8.0\ntorchaudio==2.8.0\ntransformers==4.52.1\n", encoding="utf-8")
    run(
        f"uv pip install --python {py} -e {proj} --no-deps && "
        f"uv pip install --python {py} --extra-index-url https://download.pytorch.org/whl/cu128 -c {constraints} "
        f"soundfile librosa transformers==4.52.1 einops omegaconf sentencepiece descript-audio-codec descript-audiotools "
        f"openai-whisper WeTextProcessing json5 textstat fugashi unidic-lite pandas ffmpeg-python "
        f"munch g2p-en jieba cn2an pypinyin modelscope accelerate safetensors scipy matplotlib numba tqdm pyyaml",
        env={"UV_HTTP_TIMEOUT": "300", "MPLBACKEND": "Agg"},
        check=False,
    )
    ckpt = proj / "checkpoints"
    if not (ckpt / "config.yaml").exists():
        hf_snapshot_no_xet("IndexTeam/IndexTTS-2", ckpt, drive_tar="IndexTTS-2.tar")
    run(
        f'{py} -c "import sys; sys.path.insert(0, \'{proj}\'); from indextts.infer_v2 import IndexTTS2; '
        f'from tn.chinese.normalizer import Normalizer; print(\'index_ok\')"',
        env={"MPLBACKEND": "Agg"},
    )
    return {"python": str(py), "worker": "worker_index.py", "port": 8332, "cwd": str(proj)}


def setup_vibevoice() -> dict:
    proj = ENGINES_DIR / "VibeVoice"
    proj.mkdir(parents=True, exist_ok=True)
    if not (proj / "vibevoice").exists():
        run(f"git clone --depth 1 https://github.com/vibevoice-community/VibeVoice {proj}")
    vv_venv = proj / ".venv"
    py = vv_venv / "bin/python"
    if not py.exists():
        f5_sp = ENGINES_DIR / "F5-TTS/.venv/lib/python3.12/site-packages"
        run(f"uv venv {vv_venv} --python python3.12 --seed")
        vv_sp = vv_venv / "lib/python3.12/site-packages"
        if f5_sp.exists():
            for entry in f5_sp.iterdir():
                if any(entry.name.startswith(p) for p in ("torch", "nvidia", "triton", "functorch", "filelock", "sympy", "mpmath", "networkx", "jinja2", "markupsafe", "numpy")):
                    dst = vv_sp / entry.name
                    if not dst.exists():
                        subprocess.run(["cp", "-al", str(entry), str(dst)], check=True)
        else:
            run(f"uv pip install --python {py} torch==2.8.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128", env={"UV_HTTP_TIMEOUT": "300"})
        run(
            f"uv pip install --python {py} transformers==4.51.3 diffusers accelerate ml-collections absl-py einops scipy soundfile librosa av pydub tqdm numba pillow protobuf sentencepiece",
            env={"UV_HTTP_TIMEOUT": "300", "MPLBACKEND": "Agg"},
        )
    model_dir = proj / "models/VibeVoice-1.5B"
    if not (model_dir / "config.json").exists():
        hf_snapshot_no_xet("vibevoice/VibeVoice-1.5B", model_dir, drive_tar="VibeVoice-1.5B.tar")
    run(
        f'{py} -c "import sys; sys.path.insert(0, \'{proj}\'); from vibevoice.modular.modeling_vibevoice_inference import VibeVoiceForConditionalGenerationInference; print(\'vibevoice_ok\')"',
        env={"MPLBACKEND": "Agg"},
    )
    return {"python": str(py), "worker": "worker_vibevoice.py", "port": 8337, "cwd": str(proj)}


def main() -> None:
    assert TTS_ZIP.exists(), f"找不到 {TTS_ZIP}"
    CONSOLE_DIR.mkdir(parents=True, exist_ok=True)
    STATION_DIR.mkdir(parents=True, exist_ok=True)
    ENGINES_DIR.mkdir(parents=True, exist_ok=True)
    (CONSOLE_DIR / "voices").mkdir(parents=True, exist_ok=True)
    (CONSOLE_DIR / "outputs").mkdir(parents=True, exist_ok=True)
    (CONSOLE_DIR / "logs").mkdir(parents=True, exist_ok=True)
    for sub in ("refs", "out", "logs", "workers"):
        (STATION_DIR / sub).mkdir(parents=True, exist_ok=True)

    log("1. 解压原版 TTS-Console 并同步 TTS-Station 网关与 workers...")
    with zipfile.ZipFile(TTS_ZIP, "r") as zf:
        zf.extractall(CONSOLE_DIR)

    win_dir = CONSOLE_DIR / "windows"
    shutil.copy2(win_dir / "gateway.py", STATION_DIR / "gateway.py")
    for wf in (win_dir / "workers").glob("*.py"):
        shutil.copy2(wf, STATION_DIR / "workers" / wf.name)
    # 用本机 WhisperX 版替换 asr_once.py
    (STATION_DIR / "asr_once.py").write_text(ASR_ONCE_CLOUD, encoding="utf-8")

    # 优化云端文案：把前端里硬编码的 4090 改为 RTX PRO 6000（不改本地源码）
    app_js = CONSOLE_DIR / "web/app.js"
    if app_js.exists():
        txt = app_js.read_text(encoding="utf-8")
        txt = txt.replace("4090 在线", "RTX PRO 6000 在线").replace("4090 未连接", "TTS 算力站未连接")
        app_js.write_text(txt, encoding="utf-8")

    log(f"2. 开始安装云端 TTS 引擎（当前剩余磁盘 {free_gb():.1f} GB）...")
    installed: dict[str, dict] = {}
    errors: dict[str, str] = {}

    for key, min_free, fn in (
        ("f5", 10.0, setup_f5),
        ("qwen", 15.0, setup_qwen_tts),
        ("voxcpm", 18.0, setup_voxcpm),
        ("index", 20.0, setup_index_tts),
        ("vibevoice", 10.0, setup_vibevoice),
    ):
        cur_free = free_gb()
        if cur_free < min_free:
            log(f"跳过 {key}（剩余盘 {cur_free:.1f} GB < 安全阈值 {min_free:.0f} GB）")
            errors[key] = f"disk_low({cur_free:.1f}GB)"
            continue
        try:
            log(f"--- 安装引擎: {key} (当前剩余盘 {cur_free:.1f} GB) ---")
            installed[key] = fn()
            log(f"✅ 引擎 {key} 安装并验证通过！")
        except Exception as e:
            log(f"⚠️ 引擎 {key} 安装失败（不影响其它引擎）: {e}")
            errors[key] = str(e)[:300]

    # 3. 写入云端 config.json 与 station.json
    cfg = json.loads((CONSOLE_DIR / "config.json").read_text(encoding="utf-8"))
    cfg["port"] = 8323
    cfg["bind"] = "127.0.0.1"
    cfg["allow_from"] = []
    win_cfg = cfg.setdefault("windows", {})
    win_cfg["aliases"] = []
    win_cfg["gateway_port"] = 8321
    win_cfg["gateway_host"] = "127.0.0.1"
    win_cfg["gateway_direct"] = "127.0.0.1"
    win_cfg["allow_from"] = []
    win_cfg["station"] = str(STATION_DIR)
    win_cfg["asr_python"] = "/usr/bin/python3"

    # 保留已安装引擎的真实路径；未安装的保留原占位路径避免前端报错
    win_engines = win_cfg.setdefault("engines", {})
    for ek, ev in installed.items():
        win_engines[ek] = ev
    (CONSOLE_DIR / "config.json").write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    station_conf = {
        "station": str(STATION_DIR),
        "asr_python": "/usr/bin/python3",
        "gateway_port": 8321,
        "gateway_host": "127.0.0.1",
        "allow_from": [],
        "engines": win_engines,
        "gc": win_cfg.get("gc") or {"out_keep_days": 7, "out_keep_files": 200, "refs_stale_days": 1},
    }
    (STATION_DIR / "station.json").write_text(json.dumps(station_conf, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 4. 启动 TTS Gateway (8321) 与 TTS Console (8323)
    subprocess.run("pkill -f '/content/TTS-Station/gateway.py' || true", shell=True)
    subprocess.run("pkill -f '/content/TTS-Console/run.py' || true", shell=True)
    time.sleep(0.8)

    clean_env = os.environ.copy()
    clean_env["MPLBACKEND"] = "Agg"
    clean_env["HF_HUB_DISABLE_XET"] = "1"
    gw_log = open(WORK_ROOT / "tts_gateway.log", "w", encoding="utf-8")
    gw_proc = subprocess.Popen(
        ["python3", "-u", str(STATION_DIR / "gateway.py")],
        cwd=str(STATION_DIR),
        env=clean_env,
        stdin=subprocess.DEVNULL,
        stdout=gw_log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    for _ in range(20):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen("http://127.0.0.1:8321/api/ping", timeout=2) as r:
                if r.status == 200:
                    log(f"✅ TTS Gateway 就绪 (127.0.0.1:8321, pid={gw_proc.pid})")
                    break
        except Exception:
            pass
    else:
        raise RuntimeError("TTS Gateway 启动失败:\n" + (WORK_ROOT / "tts_gateway.log").read_text())
    gw_log.close()

    ui_log = open(WORK_ROOT / "tts_console.log", "w", encoding="utf-8")
    ui_proc = subprocess.Popen(
        ["python3", "-u", str(CONSOLE_DIR / "run.py"), "--no-browser"],
        cwd=str(CONSOLE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=ui_log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    for _ in range(25):
        time.sleep(0.5)
        try:
            with urllib.request.urlopen("http://127.0.0.1:8323/api/state", timeout=3) as r:
                st = json.loads(r.read().decode("utf-8"))
                if st.get("bridge", {}).get("ok"):
                    log(f"✅ TTS Console 就绪 (127.0.0.1:8323, pid={ui_proc.pid}, bridge_mode={st['bridge'].get('mode')})")
                    break
        except Exception:
            pass
    else:
        log("⚠️ TTS Console 已启动，检查连接状态中...")
    ui_log.close()

    subprocess.run("uv cache clean >/dev/null 2>&1 || true", shell=True)
    summary = {
        "installed_engines": list(installed.keys()),
        "errors": errors,
        "free_gb": round(free_gb(), 1),
    }
    log("=== TTS 云端部署摘要 ===\n" + json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
