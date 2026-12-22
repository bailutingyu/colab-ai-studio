# MOSS-TTSD v1.0 worker (8B, bf16, 24kHz) -- multi-speaker dialogue in ONE pass.
# Run with the MOSS-TTSD venv python (torch 2.9.1, transformers 5.0).
# Reuses the repo's own generation_utils (prompt layout, text normalisation),
# mode voice_clone_and_continuation as the README recommends for cloning.
# VRAM: weights ~17G, generation peaks at ~24G with SDPA -- it wants the whole
# card, the console unloads other engines before loading this one.
import os
import sys

PROJ = os.environ.get("TTS_PROJ") or os.path.expanduser("~/tts/engines/MOSS-TTSD")
os.environ.setdefault("HF_HOME", os.path.join(PROJ, ".hf-cache"))
sys.path.insert(0, PROJ)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from worker_common import run_worker  # noqa: E402

MODEL_DIR = os.path.join(PROJ, "models", "MOSS-TTSD-v1.0")
CODEC_DIR = os.path.join(PROJ, "models", "MOSS-Audio-Tokenizer")
_m = {}


def load():
    import torch
    from transformers import AutoModel, AutoProcessor
    from generation_utils import _load_generation_config

    proc = AutoProcessor.from_pretrained(MODEL_DIR, trust_remote_code=True, codec_path=CODEC_DIR)
    proc.audio_tokenizer = proc.audio_tokenizer.to("cuda").eval()
    model = None
    for attn in ("flash_attention_2", "sdpa"):
        try:
            model = AutoModel.from_pretrained(MODEL_DIR, trust_remote_code=True,
                                              attn_implementation=attn,
                                              dtype=torch.bfloat16).to("cuda").eval()
            break
        except Exception as e:
            print("[moss] attn=%s unavailable: %s" % (attn, type(e).__name__))
    if model is None:
        raise RuntimeError("MOSS-TTSD failed to load with any attention implementation")
    gen = {"max_new_tokens": 8192, "temperature": 1.1, "top_p": 0.9,
           "top_k": 50, "repetition_penalty": 1.1}
    for k, v in (_load_generation_config(MODEL_DIR) or {}).items():
        if k in gen:
            gen[k] = type(gen[k])(v)
    _m.update(proc=proc, model=model, gen=gen, attn=attn,
              sr=int(proc.model_config.sampling_rate))
    return {"sr": _m["sr"], "model": "MOSS-TTSD-v1.0 (%s)" % attn}


def gen_dialog(turns, speakers, options):
    import torch
    from generation_utils import prepare_sample

    sample = {"text": "".join("[S%d] %s" % (int(i) + 1, t) for i, t in turns)}
    for n, sp in enumerate(speakers, 1):
        sample["prompt_audio_speaker%d" % n] = sp["ref_path"]
        sample["prompt_text_speaker%d" % n] = "[S%d] %s" % (n, sp.get("ref_text") or "")
    proc, model, gen = _m["proc"], _m["model"], _m["gen"]
    if options.get("seed") not in (None, ""):
        torch.manual_seed(int(options["seed"]))
    _, _, conv = prepare_sample(1, sample, "voice_clone_and_continuation", proc, _m["sr"],
                                text_normalize_enabled=True,
                                sample_rate_normalize_enabled=len(speakers) > 1)
    batch = proc([conv], mode="continuation")
    try:
        with torch.inference_mode():
            out = model.generate(
                input_ids=batch["input_ids"].to("cuda"),
                attention_mask=batch["attention_mask"].to("cuda"),
                max_new_tokens=gen["max_new_tokens"],
                audio_temperature=float(options.get("temperature") or gen["temperature"]),
                audio_top_p=gen["top_p"], audio_top_k=gen["top_k"],
                audio_repetition_penalty=gen["repetition_penalty"])
        msg = proc.decode(out)[0]
        parts = [w.detach().float().cpu().reshape(-1) for w in (msg.audio_codes_list if msg else [])
                 if isinstance(w, torch.Tensor)]
        if not parts:
            raise RuntimeError("MOSS-TTSD returned no audio")
        return torch.cat(parts).numpy(), _m["sr"]
    finally:
        # Give the ~7G generation peak back, otherwise another engine cannot load
        # next to this one even though the weights alone would fit.
        torch.cuda.empty_cache()


def gen_one(text, ref_path, ref_text, options):
    return gen_dialog([[0, text]], [{"ref_path": ref_path, "ref_text": ref_text}], options)


if __name__ == "__main__":
    run_worker("moss", load, gen_one, gen_dialog)
