# VoxCPM2 worker (48kHz, torch.compile + CUDA Graph). Run with C:\tts\VoxCPM venv python.
# Windows iron rules (from the project's app_local.py, all previously bitten):
#   1. inductor env vars BEFORE importing torch (WinError 183 workaround)
#   2. import triton BEFORE anything that may pull funasr/gradio (DLL conflict)
#   3. all generate calls on ONE thread -- guaranteed by worker_common's
#      single-threaded HTTPServer; use generate_streaming and collect chunks.
import os
import sys

PROJ = os.environ.get("TTS_PROJ") or r"C:\tts\VoxCPM"
os.environ.setdefault("HF_HOME", os.path.join(PROJ, "hf_cache"))
os.environ.setdefault("HF_HUB_CACHE", os.path.join(PROJ, "hf_cache", "hub"))
os.environ.setdefault("TRANSFORMERS_CACHE", os.path.join(PROJ, "hf_cache", "transformers"))
os.environ.setdefault("MODELSCOPE_CACHE", os.path.join(PROJ, "modelscope_cache"))
os.environ.setdefault("TORCH_HOME", os.path.join(PROJ, "torch_cache"))
os.environ.setdefault("TMPDIR", os.path.join(PROJ, "tmp"))
os.environ.setdefault("TORCHINDUCTOR_SHAPE_PADDING", "0")
os.environ.setdefault("TORCHINDUCTOR_FORCE_DISABLE_CACHES", "1")

try:
    import triton  # noqa: F401
except ImportError:
    pass

try:
    import torch._inductor.config as _ind
    _ind.shape_padding = False
    _ind.force_disable_caches = True
    try:
        _ind.fx_graph_cache = False
    except Exception:
        pass
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from worker_common import run_worker, PROGRESS  # noqa: E402

_model = {}


def load():
    import voxcpm
    m = voxcpm.VoxCPM.from_pretrained(
        os.path.join(PROJ, "pretrained_models", "VoxCPM2"), optimize=True, device="cuda:0")
    _model["m"] = m
    _model["sr"] = m.tts_model.sample_rate
    return {"sr": _model["sr"], "model": "VoxCPM2"}


def gen_one(text, ref_path, ref_text, options):
    import numpy as np
    parts = []
    done = 0
    sr = _model["sr"]
    for c in _model["m"].generate_streaming(
            text=text,
            reference_wav_path=ref_path,
            prompt_wav_path=ref_path,
            prompt_text=ref_text,
            cfg_value=float(options.get("cfg_value") or 2.0),
            inference_timesteps=int(options.get("inference_timesteps") or 10),
            normalize=True,
            denoise=bool(options.get("denoise") or False)):
        arr = np.asarray(c, dtype=np.float32).reshape(-1)
        parts.append(arr)
        # This engine is the only streaming one -- report seconds of audio as
        # they land so a long whole-text run is not a black box (throttled
        # inside Progress, so this costs nothing per chunk).
        done += len(arr)
        PROGRESS.update(streaming=True, audio_s=round(done / float(sr), 1))
    wav = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
    return wav, sr


if __name__ == "__main__":
    run_worker("voxcpm", load, gen_one)
