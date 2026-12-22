# IndexTTS-2 worker (22.05kHz). Run with C:\tts\index-tts venv python.
# The only engine that needs NO reference text. Robust to 3~30s refs.
import os
import sys
import tempfile

PROJ = os.environ.get("TTS_PROJ") or r"C:\tts\index-tts"
os.environ["HF_HOME"] = os.path.join(PROJ, "hf_cache")
os.environ["HF_HUB_CACHE"] = os.path.join(PROJ, "hf_cache", "hub")
os.environ.setdefault("MODELSCOPE_CACHE", os.path.join(PROJ, "modelscope_cache"))
os.environ.setdefault("TORCH_HOME", os.path.join(PROJ, ".torch_cache"))
sys.path.insert(0, PROJ)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from worker_common import run_worker  # noqa: E402

_model = {}


def load():
    from indextts.infer_v2 import IndexTTS2
    _model["m"] = IndexTTS2(
        cfg_path=os.path.join(PROJ, "checkpoints", "config.yaml"),
        model_dir=os.path.join(PROJ, "checkpoints"),
        use_fp16=True, use_cuda_kernel=False, use_deepspeed=False)
    return {"sr": 22050, "model": "IndexTTS-2"}


def gen_one(text, ref_path, ref_text, options):
    import soundfile as sf
    tmp = os.path.join(tempfile.gettempdir(), "idx_%d.wav" % os.getpid())
    kwargs = {}
    # Optional emotion controls (IndexTTS-2 specialty)
    if options.get("emo_text"):
        kwargs["emo_text"] = options["emo_text"]
        kwargs["use_emo_text"] = True
    if options.get("emo_alpha") is not None:
        kwargs["emo_alpha"] = float(options["emo_alpha"])
    try:
        _model["m"].infer(spk_audio_prompt=ref_path, text=text,
                          output_path=tmp, verbose=False, **kwargs)
    except TypeError:
        # older API without emotion kwargs
        _model["m"].infer(spk_audio_prompt=ref_path, text=text,
                          output_path=tmp, verbose=False)
    w, sr = sf.read(tmp)
    return w, sr


if __name__ == "__main__":
    run_worker("index", load, gen_one)
