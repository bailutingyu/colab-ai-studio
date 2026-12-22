# One-shot SenseVoiceSmall transcription. Run with C:\tts\VoxCPM venv python.
# Console output ASCII only; the Chinese transcript goes into the UTF-8 JSON file.
import argparse
import json
import os

PROJ = os.environ.get("TTS_PROJ") or r"C:\tts\VoxCPM"
os.environ.setdefault("HF_HOME", os.path.join(PROJ, "hf_cache"))
os.environ.setdefault("MODELSCOPE_CACHE", os.path.join(PROJ, "modelscope_cache"))
os.environ.setdefault("TORCH_HOME", os.path.join(PROJ, "torch_cache"))

try:
    import triton  # noqa: F401  (DLL conflict workaround, must precede funasr)
except ImportError:
    pass

ap = argparse.ArgumentParser()
ap.add_argument("--wav", required=True)
ap.add_argument("--out", required=True)
args = ap.parse_args()

from funasr import AutoModel  # noqa: E402

m = AutoModel(model="iic/SenseVoiceSmall", disable_update=True, device="cuda:0")
res = m.generate(input=args.wav, language="auto", use_itn=True)
text = res[0]["text"].split("|>")[-1]
with open(args.out, "w", encoding="utf-8") as f:
    json.dump({"text": text}, f, ensure_ascii=False)
print("ASR_DONE")
