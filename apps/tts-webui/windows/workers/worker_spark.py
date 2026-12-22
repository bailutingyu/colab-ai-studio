# Spark-TTS worker (0.5B, 16kHz). Run with C:\tts\Spark-TTS venv python.
# Hard rule: reference audio > 10s is unstable (20s can produce 60s of garbage,
# 30s crashes conv1d). Gateway/Mac side must enforce ref <= 10s.
# Long text: prefer split mode (whole mode is slower AND less accurate on 0.5B).
import os
import sys

PROJ = os.environ.get("TTS_PROJ") or r"C:\tts\Spark-TTS"
os.environ.setdefault("HF_HOME", os.path.join(PROJ, ".hf_cache"))
os.environ.setdefault("MODELSCOPE_CACHE", os.path.join(PROJ, "modelscope_cache"))
os.environ.setdefault("TORCH_HOME", os.path.join(PROJ, ".torch_cache"))
sys.path.insert(0, PROJ)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from worker_common import run_worker  # noqa: E402

_model = {}


def load():
    import torch
    from cli.SparkTTS import SparkTTS
    _model["m"] = SparkTTS(os.path.join(PROJ, "pretrained_models", "Spark-TTS-0.5B"),
                           torch.device("cuda:0"))
    _model["torch"] = torch
    return {"sr": 16000, "model": "Spark-TTS-0.5B"}


def gen_one(text, ref_path, ref_text, options):
    import numpy as np
    torch = _model["torch"]
    with torch.no_grad():
        wav = _model["m"].inference(text, prompt_speech_path=ref_path,
                                    prompt_text=ref_text)
    return np.asarray(wav, dtype=np.float32).reshape(-1), 16000


if __name__ == "__main__":
    run_worker("spark", load, gen_one)
