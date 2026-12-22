# VibeVoice-1.5B worker (24kHz) -- multi-speaker dialogue (up to 4) in ONE pass.
# Run with the VibeVoice venv python (vibevoice-community fork, torch 2.8.0).
# Needs NO reference text: the voice sample alone conditions each speaker.
# Script layout follows the repo's demo: "Speaker N: text" lines, voice samples
# in the same order (the processor maps Speaker 1 -> sample 0).
import os
import re
import sys

PROJ = os.environ.get("TTS_PROJ") or os.path.expanduser("~/tts/engines/VibeVoice")
os.environ.setdefault("HF_HOME", os.path.join(PROJ, ".hf-cache"))
sys.path.insert(0, PROJ)
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from worker_common import run_worker  # noqa: E402

MODEL_DIR = os.path.join(PROJ, "models", "VibeVoice-1.5B")
_m = {}


def load():
    import torch
    from vibevoice.modular.modeling_vibevoice_inference import \
        VibeVoiceForConditionalGenerationInference
    from vibevoice.processor.vibevoice_processor import VibeVoiceProcessor

    proc = VibeVoiceProcessor.from_pretrained(MODEL_DIR)
    model = None
    for attn in ("flash_attention_2", "sdpa"):
        try:
            model = VibeVoiceForConditionalGenerationInference.from_pretrained(
                MODEL_DIR, torch_dtype=torch.bfloat16, device_map="cuda",
                attn_implementation=attn)
            break
        except Exception as e:
            print("[vibevoice] attn=%s unavailable: %s" % (attn, type(e).__name__))
    if model is None:
        raise RuntimeError("VibeVoice failed to load with any attention implementation")
    model.eval()
    _m.update(proc=proc, model=model, steps=None)
    return {"sr": 24000, "model": "VibeVoice-1.5B (%s)" % attn}


def gen_dialog(turns, speakers, options):
    import torch
    proc, model = _m["proc"], _m["model"]
    steps = int(options.get("diffusion_steps") or 10)
    if _m["steps"] != steps:
        model.set_ddpm_inference_steps(num_steps=steps)
        _m["steps"] = steps
    if options.get("seed") not in (None, ""):
        torch.manual_seed(int(options["seed"]))
        torch.cuda.manual_seed_all(int(options["seed"]))
    # one line per turn, no stray newlines inside a turn (the parser is line based)
    script = "\n".join("Speaker %d: %s" % (int(i) + 1, re.sub(r"\s+", " ", t).strip())
                       for i, t in turns).replace("’", "'")
    inputs = proc(text=[script], voice_samples=[[sp["ref_path"] for sp in speakers]],
                  padding=True, return_tensors="pt", return_attention_mask=True)
    for k, v in inputs.items():
        if torch.is_tensor(v):
            inputs[k] = v.to("cuda")
    try:
        with torch.inference_mode():
            out = model.generate(**inputs, max_new_tokens=None,
                                 cfg_scale=float(options.get("cfg_scale") or 1.3),
                                 tokenizer=proc.tokenizer,
                                 generation_config={"do_sample": False},
                                 verbose=False, is_prefill=True)
        wav = out.speech_outputs[0] if out.speech_outputs else None
        if wav is None:
            raise RuntimeError("VibeVoice returned no audio")
        return wav.detach().float().cpu().numpy().reshape(-1), 24000
    finally:
        torch.cuda.empty_cache()


def gen_one(text, ref_path, ref_text, options):
    return gen_dialog([[0, text]], [{"ref_path": ref_path, "ref_text": ref_text}], options)


if __name__ == "__main__":
    run_worker("vibevoice", load, gen_one, gen_dialog)
