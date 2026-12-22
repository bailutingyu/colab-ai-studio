# Qwen3-TTS worker (12Hz-1.7B-Base, bf16, 24kHz). Run with C:\tts\Qwen3-TTS venv python.
# Always the 1.7B model: benchmarked 2026-08-19, 0.6B is SLOWER on the 4090
# (bottleneck is per-token overhead, not FLOPs) -- never use 0.6B here.
import os
import sys

ROOT = os.environ.get("TTS_PROJ") or r"C:\tts\Qwen3-TTS"
os.environ.setdefault("HF_HOME", os.path.join(ROOT, ".hf-cache"))
os.environ.setdefault("HF_HUB_CACHE", os.path.join(ROOT, ".hf-cache", "hub"))
os.environ.setdefault("TRANSFORMERS_CACHE", os.path.join(ROOT, ".hf-cache"))
os.environ.setdefault("TORCH_HOME", os.path.join(ROOT, ".torch-cache"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from worker_common import run_worker  # noqa: E402

_model = {}
_ref_cache = {}


def load():
    import torch
    from qwen_tts import Qwen3TTSModel
    _model["m"] = Qwen3TTSModel.from_pretrained(
        os.path.join(ROOT, "Qwen3-TTS-12Hz-1.7B-Base"),
        device_map="cuda:0", dtype=torch.bfloat16, attn_implementation=None)
    return {"sr": 24000, "model": "Qwen3-TTS-12Hz-1.7B-Base"}


def _load_ref(path):
    import numpy as np
    import soundfile as sf
    key = (path, os.path.getmtime(path))
    if _ref_cache.get("key") != key:
        x, sr = sf.read(path)
        x = np.asarray(x)
        if np.issubdtype(x.dtype, np.integer):
            info = np.iinfo(x.dtype)
            x = x.astype(np.float32) / max(abs(info.min), info.max)
        else:
            x = x.astype(np.float32)
        x = np.clip(x, -1.0, 1.0)
        if x.ndim > 1:
            x = np.mean(x, axis=-1).astype(np.float32)
        _ref_cache.update({"key": key, "wav": x, "sr": sr})
    return _ref_cache["wav"], _ref_cache["sr"]


def gen_one(text, ref_path, ref_text, options):
    import numpy as np
    ref_wav, ref_sr = _load_ref(ref_path)
    wavs, sr = _model["m"].generate_voice_clone(
        text=text, language=options.get("language") or "Auto",
        ref_audio=(ref_wav, ref_sr), ref_text=ref_text)
    return np.asarray(wavs[0], dtype=np.float32).reshape(-1), sr


if __name__ == "__main__":
    run_worker("qwen", load, gen_one)
