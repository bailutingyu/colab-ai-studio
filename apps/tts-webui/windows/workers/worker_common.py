# Shared worker skeleton for TTS engines. Stdlib only; console output ASCII only.
# One worker process = one loaded model. Process exit = VRAM fully released.
#
# Single-threaded HTTPServer on purpose: every request (including /generate)
# runs in the main thread. VoxCPM's CUDA Graph binds thread-local state, so
# generation MUST always happen on the same thread -- this design satisfies
# that for free, and serializes generation for everyone else.
#
# Because of that single thread, the worker cannot answer a progress query
# while it is generating. So progress is written to <out_path>.progress as a
# small JSON file; the gateway reads that file instead of bothering the worker.
import argparse
import json
import os
import sys
import time
import traceback
from http.server import BaseHTTPRequestHandler, HTTPServer

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from textsplit import split_sentences  # noqa: E402  (same dir)

class Progress:
    """Generation progress, published as <out_path>.progress (JSON).

    Written by the worker mid-generation, read by the gateway. Never raises:
    losing progress must never break a generation."""

    def __init__(self):
        self.path = None
        self.data = {}
        self._last = 0.0

    def begin(self, out_path, **kw):
        self.path = out_path + ".progress"
        self.data = dict(kw)
        self.data["t0"] = time.time()
        self._flush(force=True)

    def update(self, force=False, **kw):
        if not self.path:
            return
        self.data.update(kw)
        self._flush(force)

    def end(self):
        if self.path:
            try:
                os.remove(self.path)
            except OSError:
                pass
        self.path = None
        self.data = {}

    def _flush(self, force=False):
        now = time.time()
        if not force and now - self._last < 0.4:   # cap the write rate
            return
        self._last = now
        d = dict(self.data)
        d["at"] = now
        d["elapsed_s"] = round(now - d.get("t0", now), 1)
        try:
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(d, f)
            os.replace(tmp, self.path)
        except Exception:
            pass


PROGRESS = Progress()


def run_worker(engine_id, load_fn, gen_one_fn, gen_dialog_fn=None):
    """load_fn() -> {"sr": int, "model": str}
    gen_one_fn(text, ref_path, ref_text, options) -> (np.float32 1-D wav, sr)
    gen_dialog_fn(turns, speakers, options) -> (wav, sr), dialogue engines only:
      turns = [[speaker_index, text], ...], speakers = [{"ref_path", "ref_text"}, ...]
      The whole conversation goes to the model in one pass -- that is the point:
      stitching single lines loses the back-and-forth prosody.
    """
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, required=True)
    args = ap.parse_args()

    print("[%s] loading model ..." % engine_id)
    t0 = time.perf_counter()
    info = load_fn()
    load_s = round(time.perf_counter() - t0, 2)
    print("[%s] model loaded in %.1fs" % (engine_id, load_s))

    state = {"stop": False}

    def do_generate(payload):
        import soundfile as sf
        text = payload["text"]
        ref_path = payload.get("ref_path")
        ref_text = payload.get("ref_text") or ""
        speakers = payload.get("speakers")
        mode = "dialog" if speakers else (payload.get("mode") or "whole")
        silence_ms = int(payload.get("silence_ms") or 200)
        options = payload.get("options") or {}
        out_path = payload["out_path"]
        seg_max_chars = int(payload.get("seg_max_chars") or 80)

        t0 = time.perf_counter()
        per = []
        PROGRESS.begin(out_path, engine=engine_id, mode=mode, chars=len(text),
                       task_id=payload.get("task_id"))
        try:
            if mode == "dialog":
                if gen_dialog_fn is None:
                    raise ValueError("engine %s cannot do multi-speaker dialogue" % engine_id)
                turns = payload.get("turns") or []
                PROGRESS.update(force=True, segments=1, seg_done=0, turns=len(turns),
                                speakers=len(speakers))
                wav, sr = gen_dialog_fn(turns, speakers, options)
                wav = np.asarray(wav, dtype=np.float32).reshape(-1)
                segments = len(turns)
            elif mode == "split":
                sents = split_sentences(text, seg_max_chars)
                parts = []
                sr = info["sr"]
                gap = np.zeros(int(sr * silence_ms / 1000.0), dtype=np.float32)
                PROGRESS.update(force=True, segments=len(sents), seg_done=0)
                done_samples = 0
                for i, s in enumerate(sents):
                    ts = time.perf_counter()
                    w, sr = gen_one_fn(s, ref_path, ref_text, options)
                    per.append(round(time.perf_counter() - ts, 2))
                    arr = np.asarray(w, dtype=np.float32).reshape(-1)
                    parts.append(arr)
                    done_samples += len(arr)
                    if i < len(sents) - 1 and silence_ms > 0:
                        parts.append(gap)
                        done_samples += len(gap)
                    PROGRESS.update(force=True, segments=len(sents), seg_done=i + 1,
                                    audio_s=round(done_samples / float(sr), 1),
                                    per_segment_s=per)
                wav = np.concatenate(parts) if parts else np.zeros(0, dtype=np.float32)
                segments = len(sents)
            else:
                PROGRESS.update(force=True, segments=1, seg_done=0)
                wav, sr = gen_one_fn(text, ref_path, ref_text, options)
                wav = np.asarray(wav, dtype=np.float32).reshape(-1)
                segments = 1
            gen_s = round(time.perf_counter() - t0, 2)

            os.makedirs(os.path.dirname(out_path), exist_ok=True)
            sf.write(out_path, wav, sr)
            audio_s = round(len(wav) / float(sr), 2)
            return {
                "ok": True, "engine": engine_id, "out_path": out_path,
                "sr": sr, "gen_s": gen_s, "audio_s": audio_s,
                "rtf": round(gen_s / audio_s, 3) if audio_s > 0 else None,
                "chars": len(text), "mode": mode, "segments": segments,
                "per_segment_s": per or None,
            }
        finally:
            PROGRESS.end()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep console clean
            pass

        def _json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/health":
                self._json(200, {"ok": True, "engine": engine_id, "ready": True,
                                 "load_s": load_s, "sr": info["sr"],
                                 "model": info.get("model", ""), "pid": os.getpid()})
            else:
                self._json(404, {"error": "not found"})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b"{}"
            try:
                payload = json.loads(raw.decode("utf-8"))
            except Exception:
                self._json(400, {"error": "bad json"})
                return
            if self.path == "/generate":
                try:
                    self._json(200, do_generate(payload))
                except Exception as e:
                    traceback.print_exc()
                    self._json(500, {"ok": False, "error": "%s: %s" % (type(e).__name__, e)})
            elif self.path == "/shutdown":
                self._json(200, {"ok": True})
                state["stop"] = True
            else:
                self._json(404, {"error": "not found"})

    httpd = HTTPServer(("127.0.0.1", args.port), Handler)
    httpd.timeout = 1.0
    print("[%s] serving on 127.0.0.1:%d" % (engine_id, args.port))
    sys.stdout.flush()
    while not state["stop"]:
        httpd.handle_request()
    print("[%s] shutdown" % engine_id)
