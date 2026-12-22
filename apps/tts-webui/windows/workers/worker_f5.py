# F5-TTS worker (F5TTS_v1_Base, 24kHz). Run with C:\tts\F5-TTS venv python.
# Hard rule: reference audio must be <= 12s AND ref_text must exactly match it,
# otherwise F5 silently clips the ref and duration prediction breaks (garbage out).
import os
import sys

PROJ = os.environ.get("TTS_PROJ") or r"C:\tts\F5-TTS"
os.environ["HF_HOME"] = os.path.join(PROJ, ".hf_cache")
os.environ["HF_HUB_CACHE"] = os.path.join(PROJ, ".hf_cache", "hub")
os.environ.setdefault("TORCH_HOME", os.path.join(PROJ, ".torch_cache"))
ffbin = os.path.join(PROJ, ".tools", "ffmpeg-n7.1-latest-win64-gpl-shared-7.1", "bin")
if os.path.isdir(ffbin):
    os.environ["PATH"] = ffbin + os.pathsep + os.environ.get("PATH", "")
    try:
        os.add_dll_directory(ffbin)
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from worker_common import run_worker  # noqa: E402

_model = {}


def load():
    from f5_tts.api import F5TTS
    _model["m"] = F5TTS(model="F5TTS_v1_Base", device="cuda")
    return {"sr": 24000, "model": "F5TTS_v1_Base"}


def gen_one(text, ref_path, ref_text, options):
    kwargs = {}
    if options.get("nfe_step"):
        kwargs["nfe_step"] = int(options["nfe_step"])
    if options.get("speed"):
        kwargs["speed"] = float(options["speed"])
    wav, sr, _ = _model["m"].infer(
        ref_file=ref_path, ref_text=ref_text, gen_text=text,
        show_info=lambda *a, **k: None, **kwargs)
    return wav, sr


if __name__ == "__main__":
    run_worker("f5", load, gen_one)
