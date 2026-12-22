# TTS 克隆工作台 · Mac 侧本地服务（零第三方依赖，纯标准库）。
# 浏览器和 AI 代理走同一套 HTTP API；生成任务经 SSH 隧道转发给
# Windows 4090 上的 TTS-Station 网关（windows/gateway.py）。
#
# 数据布局：
#   voices/<voice_id>/ref.wav + meta.json     参考声音库（一个目录=一个声音）
#   outputs/<task_id>/out.wav + task.json     生成成果（一个目录=一个任务）
import hashlib
import ipaddress
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import wave
import webbrowser
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from bridge import Bridge, GatewayError

VERSION = "1.1"
ROOT = os.path.dirname(os.path.abspath(__file__))
WEB = os.path.join(ROOT, "web")
VOICES = os.path.join(ROOT, "voices")
OUTPUTS = os.path.join(ROOT, "outputs")
LOGS = os.path.join(ROOT, "logs")
RUNNING = os.path.join(ROOT, ".running.json")

# 切分逻辑与 Windows worker 共用同一份实现（deploy.sh 会把它一起送过去），
# 免得两侧各切各的、同一段稿子在预览和实际生成里被切成不同的段。
sys.path.insert(0, os.path.join(ROOT, "windows", "workers"))
from textsplit import split_sentences        # noqa: E402
import textnorm                              # noqa: E402

_log_lock = threading.Lock()


def log(msg):
    """终端 + logs/server.log。用「启动.command」跑的时候终端一关就什么都不剩了，
    事后排障全靠这个文件。"""
    line = "[%s] %s" % (time.strftime("%m-%d %H:%M:%S"), msg)
    print(line, flush=True)
    with _log_lock:
        try:
            os.makedirs(LOGS, exist_ok=True)
            path = os.path.join(LOGS, "server.log")
            if os.path.exists(path) and os.path.getsize(path) > 2_000_000:
                with open(path, "rb") as f:          # 粗暴轮转：只留后半截
                    f.seek(-1_000_000, os.SEEK_END)
                    tail = f.read()
                with open(path, "wb") as f:
                    f.write(b"...(truncated)\n" + tail)
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


def load_config():
    with open(os.path.join(ROOT, "config.json"), "r", encoding="utf-8") as f:
        return json.load(f)


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def read_json(path, default=None):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def slugify(name):
    s = re.sub(r"[^\w\-]+", "-", name, flags=re.UNICODE).strip("-").lower()
    return s or "voice"


# ---------------- 声音库 ----------------

def wav_duration(path):
    with wave.open(path, "rb") as w:
        return w.getnframes() / float(w.getframerate())


def _transcode_cmd(src, tmp):
    """挑一个能把任意音频转成单声道 16-bit PCM wav 的命令。
    ffmpeg 优先（Mac / Linux 都有），afconvert 是 macOS 自带的回退——
    控制台既可能跑在 Mac 上，也可能跑在 WSL 里，不能写死任何一个。"""
    if shutil.which("ffmpeg"):
        # -vn 丢掉视频轨（有人会拖个 mp4 进来），-ac 1 单声道，s16le 16-bit PCM
        return ["ffmpeg", "-y", "-v", "error", "-i", src,
                "-vn", "-ac", "1", "-c:a", "pcm_s16le", tmp]
    if shutil.which("afconvert"):
        return ["afconvert", "-f", "WAVE", "-d", "LEI16", "-c", "1", src, tmp]
    raise RuntimeError("没有可用的转码工具：装 ffmpeg（Linux: apt install ffmpeg）")


def import_audio(src, dst, start_s=None, dur_s=None):
    """任意音频 → 单声道 16-bit PCM wav（采样率保持原样），可选掐头取段。"""
    tmp = dst + ".conv.wav"
    cmd = _transcode_cmd(src, tmp)
    p = subprocess.run(cmd, capture_output=True, text=True)
    if p.returncode != 0 or not os.path.isfile(tmp):
        raise RuntimeError("%s 转码失败: %s" % (cmd[0], (p.stderr or p.stdout)[-300:]))
    if start_s or dur_s:
        with wave.open(tmp, "rb") as w:
            fr = w.getframerate()
            w.setpos(min(int((start_s or 0) * fr), w.getnframes()))
            n = w.getnframes() - w.tell()
            if dur_s:
                n = min(n, int(dur_s * fr))
            frames = w.readframes(n)
            params = w.getparams()
        with wave.open(dst, "wb") as w:
            w.setparams(params)
            w.writeframes(frames)
        os.remove(tmp)
    else:
        os.replace(tmp, dst)
    return wav_duration(dst)


class VoiceLib:
    def __init__(self):
        self.lock = threading.Lock()

    def list(self):
        out = []
        for vid in sorted(os.listdir(VOICES)):
            meta = read_json(os.path.join(VOICES, vid, "meta.json"))
            if meta:
                out.append(meta)
        # 置顶的排最前，最近置顶的在最上面；其余保持按 id 排。工作台的声音选择器也吃这个顺序。
        pinned = sorted((m for m in out if m.get("pinned_at")),
                        key=lambda m: m["pinned_at"], reverse=True)
        return pinned + [m for m in out if not m.get("pinned_at")]

    def get(self, vid):
        return read_json(os.path.join(VOICES, vid, "meta.json"))

    def wav_path(self, vid):
        return os.path.join(VOICES, vid, "ref.wav")

    def create(self, src_path, name, vid=None, transcript="", source="",
               start_s=None, dur_s=None):
        with self.lock:
            vid = vid or slugify(name)
            base, i = vid, 2
            while os.path.exists(os.path.join(VOICES, vid)):
                vid = "%s-%d" % (base, i)
                i += 1
            vdir = os.path.join(VOICES, vid)
            os.makedirs(vdir)
            try:
                dur = import_audio(src_path, os.path.join(vdir, "ref.wav"),
                                   start_s, dur_s)
            except Exception:
                shutil.rmtree(vdir, ignore_errors=True)
                raise
            meta = {"id": vid, "name": name, "duration_s": round(dur, 2),
                    "transcript": transcript, "source": source or src_path,
                    "created": now_str()}
            write_json(os.path.join(vdir, "meta.json"), meta)
            return meta

    def update(self, vid, fields):
        with self.lock:
            meta = self.get(vid)
            if not meta:
                return None
            for k in ("name", "transcript"):
                if k in fields:
                    meta[k] = fields[k]
            if "pinned" in fields:
                if fields["pinned"]:
                    meta["pinned_at"] = now_str()
                else:
                    meta.pop("pinned_at", None)
            write_json(os.path.join(VOICES, vid, "meta.json"), meta)
            return meta

    def delete(self, vid):
        with self.lock:
            shutil.rmtree(os.path.join(VOICES, vid), ignore_errors=True)


# ---------------- 任务 ----------------

def clean_text_for_diff(s):
    return re.sub(r"[\s。，、！？：；「」『』（）,.!?:;()\"'…—-]+", "", s or "")


_ROLE_RE = re.compile(r"^([^:：]{1,24}?)\s*[:：]\s*(.*)$")


def parse_dialog(text):
    """剧本 → [(角色, 台词)]。每行「角色: 台词」（中英文冒号都认），# 开头是注释；
    不带角色前缀的行算上一句的续行。冒号前带句读的不当角色名——
    「注意，时间是 10:30」这种句子不该被拆成一个叫「注意，时间是 10」的人。"""
    turns = []
    for n, raw in enumerate((text or "").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = _ROLE_RE.match(line)
        if m and m.group(2).strip() and not re.search(r"[。！？，、.!?,]", m.group(1)):
            turns.append([m.group(1).strip(), m.group(2).strip()])
        elif turns:
            turns[-1][1] += (" " if line[:1].isascii() else "") + line
        else:
            raise ValueError("第 %d 行没有「角色: 台词」：%s" % (n, line[:40]))
    if not turns:
        raise ValueError("剧本是空的——每行写成「角色: 台词」")
    return [tuple(t) for t in turns]


class TaskCancelled(Exception):
    """用户按了取消。不是故障，不进 error。"""


class TaskManager:
    def __init__(self, cfg, bridge, voices):
        self.cfg = cfg
        self.bridge = bridge
        self.voices = voices
        self.engines = cfg["engines"]
        self.lock = threading.Lock()
        self.tasks = {}       # id -> task dict
        self.order = []       # 新的在前
        self.q = queue.Queue()
        self._load_existing()
        threading.Thread(target=self._worker, daemon=True).start()

    def _load_existing(self):
        pending = []
        for tid in sorted(os.listdir(OUTPUTS), reverse=True):
            t = read_json(os.path.join(OUTPUTS, tid, "task.json"))
            if t:
                if t.get("status") not in ("done", "error", "cancelled"):
                    # 服务重启不等于任务作废：worker 多半还在 4090 上跑，
                    # 跑完的成品网关会留着。先标成「找回中」，后台去认领。
                    t["status"] = "recovering"
                    t["stage_note"] = "服务重启，正在找回 Windows 上的结果…"
                    t["error"] = None
                    pending.append(t)
                self.tasks[t["id"]] = t
                self.order.append(t["id"])
        if pending:
            threading.Thread(target=self._recover_pending, args=(pending,),
                             daemon=True).start()

    def _recover_pending(self, pending):
        for t in pending:
            try:
                self._persist(t)
                if not self.bridge.ensure():
                    raise GatewayError(self.bridge.last_error or "连不上 Windows")
                self._await_result(t, timeout=1800, first_missing_fatal=True)
            except TaskCancelled:
                self._cancelled(t, "已取消")
            except Exception as e:
                log("任务 %s 没能找回: %s" % (t["id"], e))
                self._set(t, status="error", finished=now_str(),
                          stage_note="",
                          error="服务重启时中断，没能找回结果（%s）" % e)

    def _persist(self, t):
        d = os.path.join(OUTPUTS, t["id"])
        os.makedirs(d, exist_ok=True)
        write_json(os.path.join(d, "task.json"), t)

    def _set(self, t, **kw):
        with self.lock:
            t.update(kw)
        self._persist(t)

    def _check_voice(self, engine, voice_id):
        """参考声音能不能喂给这个引擎；不能就抛出带修复指引的 ValueError。"""
        voice = self.voices.get(voice_id)
        if not voice:
            raise ValueError("声音不存在: %s" % voice_id)
        eng = self.engines[engine]
        dur = voice.get("duration_s") or 0
        if dur > eng["ref_max_s"]:
            raise ValueError("声音「%s」时长 %.1fs 超过 %s 的参考上限 %ds——%s"
                             % (voice["name"], dur, eng["label"], eng["ref_max_s"],
                                "会出废品，请截短参考音频" if engine == "f5" else "会失控/崩溃，请截短参考音频"))
        if eng["needs_ref_text"] and not (voice.get("transcript") or "").strip():
            raise ValueError("%s 需要参考文本，声音「%s」还没有转写——先在声音库点「ASR 转写」，"
                             "或改用免参考文本的 IndexTTS-2 / VibeVoice" % (eng["label"], voice["name"]))
        return voice

    def _new_id(self, engine):
        base = time.strftime("%Y%m%d_%H%M%S") + "_" + engine
        tid, n = base, 2
        with self.lock:
            while tid in self.tasks:      # 批量提交同一秒会撞，往后顺延
                tid = "%s-%d" % (base, n)
                n += 1
        return tid

    def _enqueue(self, t):
        with self.lock:
            self.tasks[t["id"]] = t
            self.order.insert(0, t["id"])
        self._persist(t)
        self.q.put(t["id"])
        return t

    def submit(self, engine, voice_id, text, mode="auto", options=None,
               silence_ms=200, title="", project="", seq=None, normalize=False):
        if engine not in self.engines:
            raise ValueError("未知引擎: %s" % engine)
        voice = self._check_voice(engine, voice_id)
        if not (text or "").strip():
            raise ValueError("文本为空")
        eng = self.engines[engine]
        if mode == "auto" or not mode:
            mode = eng["default_mode"]

        text_raw, norm_changes = text, []
        if normalize:
            text, norm_changes = textnorm.normalize(text)
            if not text.strip():
                raise ValueError("文本预处理后为空")

        # 整段模式下的长度闸门：f5/index 内部会自己分块，长文没事；
        # qwen 是直接把整段灌进模型的，几千字要么跑到天荒地老要么后半段崩掉。
        tmax = eng.get("text_max_chars") or 0
        if mode == "whole" and tmax and len(text) > tmax:
            raise ValueError("这段 %d 字，超过 %s 整段模式的上限 %d 字（%s）——"
                             "改用逐句模式、把稿子拆成几条，或换 %s"
                             % (len(text), eng["label"], tmax,
                                eng.get("text_note") or "", 
                                "F5-TTS / IndexTTS-2" if engine not in ("f5", "index") else "更适合长文的引擎"))

        tid = self._new_id(engine)
        t = {"id": tid, "status": "queued", "stage_note": "排队中",
             "engine": engine, "engine_label": eng["label"], "model": eng["model"],
             "voice_id": voice_id, "voice_name": voice["name"],
             "voice_duration_s": voice.get("duration_s"),
             "ref_text": voice.get("transcript") or "",
             "text": text, "chars": len(text), "mode": mode,
             "text_raw": text_raw if normalize else None,
             "normalized": bool(normalize), "norm_changes": norm_changes or None,
             "project": (project or "").strip(), "seq": seq, "kind": "tts",
             "options": options or {}, "silence_ms": silence_ms,
             "title": title or (text.strip()[:24] + ("…" if len(text.strip()) > 24 else "")),
             "created": now_str(), "result": None, "error": None, "asr": None}
        return self._enqueue(t)

    def submit_dialog(self, engine, text, cast, title="", project="", options=None,
                      gap_ms=380, normalize=False):
        """多角色剧本。对话引擎（config 里带 dialog 的）整段一次生成——接话的语气
        全靠模型看得到上下文；其它引擎只能逐句各出一条，跑完自动拼成一条。"""
        eng = self.engines.get(engine)
        if not eng:
            raise ValueError("未知引擎: %s" % engine)
        turns = parse_dialog(text)
        if normalize:
            turns = [(r, textnorm.normalize(x)[0]) for r, x in turns]
        cmap = {str(k).strip().lower(): v for k, v in (cast or {}).items() if v}
        roles = []                     # 按出场顺序，大小写不敏感
        for role, _ in turns:
            if role.lower() not in cmap:
                raise ValueError("角色「%s」还没指定声音" % role)
            if role.lower() not in [r.lower() for r in roles]:
                roles.append(role)
        voices = {r.lower(): self._check_voice(engine, cmap[r.lower()]) for r in roles}
        chars = sum(len(x) for _, x in turns)
        cps = eng.get("chars_per_s") or 3.0
        title = (title or "").strip()

        if not eng.get("dialog"):
            project = (project or "").strip() or ("对话 " + time.strftime("%m-%d %H:%M"))
            base = title or project
            ids = [self.submit(engine, cmap[r.lower()], x, "auto", options,
                               title="%s · %02d %s" % (base, i, r), project=project,
                               seq=i)["id"] for i, (r, x) in enumerate(turns, 1)]
            threading.Thread(target=self._merge_when_done,
                             args=(ids, base + " · 整段", gap_ms, project), daemon=True).start()
            log("对话逐句提交 %d 句（%s，项目「%s」）" % (len(ids), eng["label"], project))
            return {"mode": "stitched", "task_ids": ids, "project": project,
                    "count": len(ids), "chars": chars, "estimate_s": round(chars / cps, 1)}

        mx = eng["dialog"].get("max_speakers") or 4
        if len(roles) > mx:
            raise ValueError("%s 最多 %d 个说话人，这份剧本有 %d 个（%s）"
                             % (eng["label"], mx, len(roles), "、".join(roles)))
        tmax = eng.get("text_max_chars") or 0
        if tmax and chars > tmax:
            raise ValueError("这份剧本 %d 字，超过 %s 一次生成的上限 %d 字（%s）——拆成几场分别生成"
                             % (chars, eng["label"], tmax, eng.get("text_note") or ""))
        speakers = [{"role": r, "voice_id": cmap[r.lower()], "voice_name": voices[r.lower()]["name"],
                     "voice_duration_s": voices[r.lower()].get("duration_s"),
                     "ref_text": voices[r.lower()].get("transcript") or ""} for r in roles]
        idx = {r.lower(): i for i, r in enumerate(roles)}
        body = "\n".join("%s: %s" % (r, x) for r, x in turns)
        tid = self._new_id(engine)
        t = {"id": tid, "status": "queued", "stage_note": "排队中",
             "engine": engine, "engine_label": eng["label"], "model": eng["model"],
             "voice_id": speakers[0]["voice_id"],
             "voice_ids": [s["voice_id"] for s in speakers],
             "voice_name": " / ".join(s["voice_name"] for s in speakers),
             "speakers": speakers, "turns": [[idx[r.lower()], x] for r, x in turns],
             "ref_text": "\n".join("%s: %s" % (s["role"], s["ref_text"]) for s in speakers),
             "text": body, "chars": chars, "mode": "dialog", "kind": "dialog",
             "normalized": bool(normalize), "project": (project or "").strip(), "seq": None,
             "options": options or {}, "silence_ms": 0,
             "title": title or ("对话 · " + turns[0][1][:20]),
             "created": now_str(), "result": None, "error": None, "asr": None}
        self._enqueue(t)
        log("对话整段提交 %s（%s，%d 人 %d 句）" % (tid, eng["label"], len(roles), len(turns)))
        return {"mode": "dialog", "task_id": tid, "task_ids": [tid], "count": 1,
                "chars": chars, "estimate_s": round(chars / cps, 1)}

    def _merge_when_done(self, ids, title, gap_ms, project):
        """逐句拼的对话：等这一串全部收摊，句句都成了才拼——缺一句的对话没法听。"""
        while True:
            time.sleep(3)
            sts = [(self.tasks.get(i) or {}).get("status") for i in ids]
            if not any(s in self.LIVE for s in sts):
                break
        if all(s == "done" for s in sts):
            try:
                self.merge(ids, title, gap_ms, project)
            except Exception as e:
                log("对话自动拼接失败（%s）: %s" % (title, e))
        else:
            log("对话「%s」有 %d 句没成功，没有自动拼接"
                % (title, sum(1 for s in sts if s != "done")))

    # ---- 队列消费（一次一个任务，独占显卡） ----

    def _worker(self):
        while True:
            tid = self.q.get()
            t = self.tasks.get(tid)
            if not t or t.get("cancel"):     # 排队时被撤掉了，轮到它直接跳过
                continue
            try:
                self._run(t)
            except TaskCancelled:
                self._cancelled(t, "已取消")
            except GatewayError as e:
                # 取消是靠杀 worker 进程实现的，网关必然报错——那不是故障
                if t.get("cancel"):
                    self._cancelled(t, "已取消（生成被中断）")
                else:
                    self._set(t, status="error", error="网关: %s" % e, finished=now_str())
            except Exception as e:
                if t.get("cancel"):
                    self._cancelled(t, "已取消")
                    continue
                traceback.print_exc()
                self._set(t, status="error", error="%s: %s" % (type(e).__name__, e),
                          finished=now_str())

    def _cancelled(self, t, note):
        # 排队时被抹掉的任务已经不在册了，别让收尾的 _persist 把目录写回来
        with self.lock:
            gone = t["id"] not in self.tasks
        if gone:
            shutil.rmtree(os.path.join(OUTPUTS, t["id"]), ignore_errors=True)
            return
        self._set(t, status="cancelled", stage_note=note, error=None,
                  finished=now_str())

    def _ck(self, t):
        """取消检查点：能立刻停的地方就立刻停。"""
        if t is not None and t.get("cancel"):
            raise TaskCancelled()

    def ensure_engine_ready(self, engine, t=None, timeout=900):
        """确保引擎已加载；返回等待秒数。t 给了就同步更新任务状态。"""
        st = self.bridge.call("/api/status", timeout=8)
        est = st["engines"].get(engine, {})
        if est.get("state") == "ready":
            return 0.0
        if est.get("state") != "loading":
            self._make_room(engine, st, t)
            self.bridge.call("/api/engines/%s/load" % engine, payload={}, timeout=15)
        t0 = time.time()
        while time.time() - t0 < timeout:
            time.sleep(2)
            self._ck(t)          # 等模型的这段是能干净退出的
            st = self.bridge.call("/api/status", timeout=8)
            est = st["engines"].get(engine, {})
            if est.get("state") == "ready":
                return round(time.time() - t0, 1)
            if est.get("state") == "error":
                raise GatewayError("引擎 %s 加载失败: %s" % (engine, est.get("error")))
            if t:
                self._set(t, stage_note="加载模型中 %.0fs（预计 %ds）"
                          % (time.time() - t0, self.engines[engine]["load_est_s"]))
        raise GatewayError("引擎 %s 加载超时" % engine)

    def _make_room(self, engine, st, t=None):
        """要加载的引擎放不下，就先卸掉别的空闲引擎（占得多的先卸）。
        MOSS-TTSD 一个就要整张卡，不让路的话它和 qwen 们只能轮流 OOM。
        只动本项目的 worker：ComfyUI 这类别人的进程哪怕占着显存也不碰。"""
        need = self.engines[engine].get("vram_est_mb") or 0
        gpu = st.get("gpu") or {}
        total, used = gpu.get("vram_total_mb"), gpu.get("vram_used_mb")
        if not need or not total or used is None:
            return
        free = total - used - 800             # 留点余量给 CUDA 上下文
        if free >= need:
            return
        idle = [(k, v) for k, v in (st.get("engines") or {}).items()
                if k != engine and v.get("state") == "ready" and not v.get("busy_task")]
        idle.sort(key=lambda kv: -(kv[1].get("vram_mb") or
                                   (self.engines.get(kv[0]) or {}).get("vram_est_mb") or 0))
        for k, v in idle:
            if free >= need:
                break
            label = (self.engines.get(k) or {}).get("label", k)
            if t:
                self._set(t, stage_note="显存不够，先卸载 %s…" % label)
            self.bridge.call("/api/engines/%s/unload" % k, payload={}, timeout=60)
            free += v.get("vram_mb") or (self.engines.get(k) or {}).get("vram_est_mb") or 0
            log("为加载 %s 腾显存：卸载 %s" % (engine, label))
        if free < need:
            log("加载 %s 前显存可能不够（约空闲 %d MB，需要 %d MB）——可能有本项目以外的进程占着"
                % (engine, free, need))

    def ensure_ref_uploaded(self, voice_id):
        """参考音频同步到 Windows，文件名带内容指纹。

        以前按「名字+字节数」判重传：同一个 id 重新导入一段长度巧合相同的音频时，
        Windows 上留的还是旧参考，克隆出来的却是另一个人的声音——按 hash 命名后
        内容一变名字就变，旧文件由网关的 GC 收走。"""
        wav = self.voices.wav_path(voice_id)
        with open(wav, "rb") as f:
            data = f.read()
        h = hashlib.sha1(data).hexdigest()[:10]
        # 文件名要进网关的 URL 路径，只能是 ASCII：中文 id 直接拼会 UnicodeEncodeError
        stem = re.sub(r"[^A-Za-z0-9_\-]+", "-", voice_id).strip("-")
        if stem != voice_id:
            stem = (stem + "-" if stem else "") + hashlib.sha1(voice_id.encode()).hexdigest()[:6]
        name = "%s__%s.wav" % (stem, h)
        refs = self.bridge.call("/api/refs", timeout=10).get("refs", [])
        for r in refs:
            if r["name"] == name and r["size"] == len(data):
                return name
        self.bridge.call("/api/refs/" + name, raw_body=data, timeout=120)
        return name

    def _run(self, t):
        eng = self.engines[t["engine"]]
        self._ck(t)
        self._set(t, status="preparing", stage_note="连接 Windows…", started=now_str())
        if not self.bridge.ensure():
            raise GatewayError(self.bridge.last_error or "连不上 Windows 网关")

        self._set(t, stage_note="检查引擎状态…")
        t0 = time.time()
        load_wait = self.ensure_engine_ready(t["engine"], t)

        self._ck(t)
        self._set(t, stage_note="同步参考音频…")
        extra = {}
        if t.get("speakers"):          # 对话：每个角色一份参考，台词按 turns 走
            extra["speakers"] = [{"ref_name": self.ensure_ref_uploaded(s["voice_id"]),
                                  "ref_text": s.get("ref_text") or ""} for s in t["speakers"]]
            extra["turns"] = t["turns"]
            ref_name = extra["speakers"][0]["ref_name"]
        else:
            ref_name = self.ensure_ref_uploaded(t["voice_id"])

        self._ck(t)
        est = t["chars"] / eng["chars_per_s"]
        self._set(t, status="generating",
                  stage_note="生成中（%d 字，预计 %.0f 秒）" % (t["chars"], est))
        stop = threading.Event()
        threading.Thread(target=self._watch_progress, args=(t, stop),
                         daemon=True).start()
        try:
            res = self.bridge.call("/api/generate", payload=dict({
                "engine": t["engine"], "task_id": t["id"], "text": t["text"],
                "ref_name": ref_name, "ref_text": t["ref_text"],
                "mode": t["mode"], "silence_ms": t["silence_ms"],
                "seg_max_chars": eng.get("seg_max_chars") or 80,
                "options": t["options"],
            }, **extra), timeout=3600)
        except GatewayError as e:
            stop.set()           # 先停掉进度监视，免得两个线程抢着写 stage_note
            self._ck(t)          # 取消导致的断线不走找回，直接按取消处理
            # 这条 HTTP 断了不代表活没干完——worker 还在卡上跑，成品和结果
            # 网关都会落盘。去按 task_id 认领，认不到才算失败。
            self._await_result(t, timeout=1800, cause=str(e))
            return
        finally:
            stop.set()
        self._ck(t)              # 杀 worker 后网关会回错，这里也兜一道
        if not res.get("ok"):
            err = res.get("error") or "生成失败"
            if "busy with task" in err:
                err += "——上一条任务在 Windows 侧没退干净；在右侧引擎栏点「管理 → 卸载」再重新生成即可"
            raise GatewayError(err)
        self._finish_from_result(t, res, load_wait=load_wait, t0=t0)

    # ---- 进度 / 结果认领 ----

    def _progress_note(self, p, elapsed=None, est=None):
        """把「worker 写的进度 + 本地掐的表」拼成一句人话。

        逐句模式能报到第几段，VoxCPM 流式能报出了多少秒音频；其余引擎整段
        推理时对外就是一个黑盒——那至少要让人看到表在走、还要等多久。"""
        bits = []
        if p:
            segs, done = p.get("segments") or 0, p.get("seg_done") or 0
            if segs > 1:
                bits.append("第 %d/%d 段" % (min(done + 1, segs), segs))
            if p.get("audio_s"):
                bits.append("已出 %.1f 秒音频" % p["audio_s"])
        if elapsed is not None:
            bits.append("已用 %.0f 秒" % elapsed)
        if est:
            bits.append("预计 %.0f 秒" % est)
        return "生成中 · " + "，".join(bits) if bits else None

    def _watch_progress(self, t, stop):
        """生成期间每 2 秒刷新一次进度。worker 是单线程、推理时根本不接请求，
        所以细节是它写在磁盘上的、由网关代读——不打扰推理；拿不到就退回本地计时。"""
        eng = self.engines.get(t["engine"]) or {}
        est = t["chars"] / (eng.get("chars_per_s") or 3.0)
        t0 = time.time()
        while not stop.wait(2.0):
            if t.get("status") != "generating":
                continue
            prog = None
            try:
                prog = (self.bridge.call("/api/task/" + t["id"], timeout=6)
                        or {}).get("progress")
            except Exception:
                pass
            note = self._progress_note(prog, time.time() - t0, est)
            if note and t.get("status") == "generating":
                self._set(t, stage_note=note, progress=prog)

    def _await_result(self, t, timeout=1800, cause="", first_missing_fatal=False):
        """按 task_id 去网关认领结果：done 就收下，running 就继续等。
        用在两处——生成中途断线，以及服务重启后接管遗留任务。"""
        if cause:
            log("任务 %s 的连接中断（%s），尝试找回" % (t["id"], cause))
        self._set(t, status="generating",
                  stage_note="连接中断，正在找回 Windows 上的结果…")
        deadline = time.time() + timeout
        used_grace = first_missing_fatal      # 重启接管时不给宽限：没记录就是没了
        while time.time() < deadline:
            self._ck(t)
            try:
                if not self.bridge.ensure():
                    raise GatewayError(self.bridge.last_error or "连不上网关")
                info = self.bridge.call("/api/task/" + t["id"], timeout=10)
            except Exception:
                time.sleep(5)
                continue
            state = info.get("state")
            if state == "done":
                log("任务 %s 已从 Windows 找回" % t["id"])
                self._finish_from_result(t, info.get("result") or {})
                return True
            if state == "running":
                used_grace = True            # 确认过它真的在跑，之后 missing 即出局
                note = self._progress_note(info.get("progress"))
                self._set(t, stage_note=(note or "生成中") + "（连接已恢复）",
                          progress=info.get("progress"))
                time.sleep(3)
                continue
            # missing：worker 也没了。刚断线的一瞬间网关可能还没记上，宽限一轮
            if used_grace:
                raise GatewayError("Windows 侧已经没有这条任务了%s"
                                   % ("（%s）" % cause if cause else ""))
            used_grace = True
            time.sleep(5)
        raise GatewayError("等了 %d 分钟仍没等到结果%s"
                           % (timeout // 60, "（%s）" % cause if cause else ""))

    def _finish_from_result(self, t, res, load_wait=0.0, t0=None):
        """把网关给的一份 result 落地成成果：取回音频、算账、置 done。"""
        eng = self.engines[t["engine"]]
        self._set(t, status="downloading", stage_note="取回音频…")
        t1 = time.time()
        wav_name = res.get("wav_name") or (t["id"] + ".wav")
        data = self.bridge.fetch_bytes("/api/audio/" + wav_name, timeout=300)
        out = os.path.join(OUTPUTS, t["id"], "out.wav")
        os.makedirs(os.path.dirname(out), exist_ok=True)
        with open(out, "wb") as f:
            f.write(data)

        result = {"audio_s": res.get("audio_s"), "gen_s": res.get("gen_s"),
                  "rtf": res.get("rtf"), "sr": res.get("sr"),
                  "segments": res.get("segments"),
                  "per_segment_s": res.get("per_segment_s"),
                  "mode": res.get("mode"), "chars": res.get("chars"),
                  "load_wait_s": load_wait,
                  "model": (res.get("worker") or {}).get("model") or eng["model"],
                  "model_load_s": (res.get("worker") or {}).get("load_s"),
                  "vram_mb": (res.get("worker") or {}).get("vram_mb"),
                  "download_s": round(time.time() - t1, 1),
                  "total_s": round(time.time() - (t0 or t1), 1),
                  "size_bytes": len(data)}
        self._set(t, status="done", stage_note="完成", result=result,
                  progress=None, finished=now_str())

    # ---- 长稿：切段、批量、合并 ----

    def plan(self, engine, text, seg_chars=None, normalize=False):
        """把一篇稿子切成段并算账，不提交任何东西——先看后发。"""
        if engine not in self.engines:
            raise ValueError("未知引擎: %s" % engine)
        eng = self.engines[engine]
        changes = []
        if normalize:
            text, changes = textnorm.normalize(text or "")
        n = int(seg_chars or eng.get("batch_seg_chars") or 300)
        segs = split_sentences(text or "", n)
        cps = eng.get("chars_per_s") or 3.0
        return {"engine": engine, "engine_label": eng["label"],
                "seg_chars": n, "count": len(segs),
                "chars": sum(len(x) for x in segs),
                "estimate_s": round(sum(len(x) for x in segs) / cps, 1),
                "segments": [{"seq": i + 1, "chars": len(x), "text": x}
                             for i, x in enumerate(segs)],
                "norm_changes": changes or None}

    def submit_batch(self, engine, voice_id, text="", segments=None, project="",
                     mode="auto", options=None, silence_ms=200, title="",
                     normalize=False, seg_chars=None):
        """一篇稿子 → 一串排好队的任务。切分用的是和 Windows worker 同一份
        split_sentences，所以 plan 看到的段就是实际生成的段。"""
        eng = self.engines.get(engine)
        if not eng:
            raise ValueError("未知引擎: %s" % engine)
        if segments is None:
            if normalize:
                text, _ = textnorm.normalize(text or "")
                normalize = False        # 已经归一化过，别在 submit 里再来一遍
            segments = split_sentences(text or "",
                                       int(seg_chars or eng.get("batch_seg_chars") or 300))
        segments = [x for x in (segments or []) if (x or "").strip()]
        if not segments:
            raise ValueError("没有可提交的段落")
        project = (project or "").strip() or ("批量 " + time.strftime("%m-%d %H:%M"))
        base = title or project
        ids = []
        for i, seg in enumerate(segments):
            t = self.submit(engine, voice_id, seg, mode, options, silence_ms,
                            title="%s · %02d" % (base, i + 1),
                            project=project, seq=i + 1, normalize=normalize)
            ids.append(t["id"])
        cps = eng.get("chars_per_s") or 3.0
        est = round(sum(len(x) for x in segments) / cps, 1)
        log("批量提交 %d 条（项目「%s」，%s，预计 %.0f 秒）"
            % (len(ids), project, eng["label"], est))
        return {"task_ids": ids, "project": project, "count": len(ids),
                "chars": sum(len(x) for x in segments), "estimate_s": est}

    def merge(self, task_ids, title="", gap_ms=350, project=""):
        """把几条成果按给定顺序拼成一条完整音频，并作为一条成果记录存档。

        采样率/声道必须一致——也就是说得是同一个引擎出的片段，混着拼没意义。"""
        picked = []
        for tid in task_ids or []:
            t = self.tasks.get(tid)
            if not t:
                raise ValueError("任务不存在: %s" % tid)
            if t.get("status") != "done":
                raise ValueError("「%s」还没生成完，不能合并" % t.get("title") or tid)
            wav = os.path.join(OUTPUTS, tid, "out.wav")
            if not os.path.isfile(wav):
                raise ValueError("「%s」的音频文件不见了" % (t.get("title") or tid))
            picked.append((t, wav))
        if len(picked) < 2:
            raise ValueError("至少选两条成果才谈得上合并")

        params, frames = None, []
        for t, wav in picked:
            with wave.open(wav, "rb") as w:
                pr = w.getparams()
                if params is None:
                    params = pr
                elif (pr.nchannels, pr.sampwidth, pr.framerate) != \
                        (params.nchannels, params.sampwidth, params.framerate):
                    raise ValueError("采样率对不上（%d Hz vs %d Hz）——同一次合并"
                                     "请用同一个引擎生成的片段"
                                     % (params.framerate, pr.framerate))
                frames.append(w.readframes(w.getnframes()))
        gap = b"\x00" * int(params.framerate * params.sampwidth *
                            params.nchannels * (max(0, gap_ms) / 1000.0))
        first = picked[0][0]
        mid = base_id = time.strftime("%Y%m%d_%H%M%S") + "_merge"
        with self.lock:
            n = 2
            while mid in self.tasks:
                mid = "%s-%d" % (base_id, n)
                n += 1
        out_dir = os.path.join(OUTPUTS, mid)
        os.makedirs(out_dir, exist_ok=True)
        out = os.path.join(out_dir, "out.wav")
        with wave.open(out, "wb") as w:
            w.setnchannels(params.nchannels)
            w.setsampwidth(params.sampwidth)
            w.setframerate(params.framerate)
            for i, fr in enumerate(frames):
                w.writeframes(fr)
                if i < len(frames) - 1:
                    w.writeframes(gap)
        audio_s = round(wav_duration(out), 2)
        text = "\n".join((t.get("text") or "") for t, _ in picked)
        # 逐句拼的对话有好几个声音：都记上，成果库按声音筛选时谁都能找到它
        vids, vnames = [], []
        for x, _ in picked:
            for vid, vn in zip(x.get("voice_ids") or [x.get("voice_id")],
                               (x.get("voice_name") or "").split(" / ")):
                if vid not in vids:
                    vids.append(vid)
                    vnames.append(vn)
        t = {"id": mid, "status": "done", "kind": "merged", "stage_note": "完成",
             "engine": first["engine"], "engine_label": first["engine_label"],
             "model": first.get("model"),
             "voice_id": first.get("voice_id"), "voice_ids": vids,
             "voice_name": " / ".join(vnames),
             "ref_text": "", "text": text, "chars": len(text),
             "mode": "merged", "options": {}, "silence_ms": gap_ms,
             "project": (project or first.get("project") or "").strip(),
             "seq": None, "parts": [x["id"] for x, _ in picked],
             "title": title or ("%s · 合并稿" % (project or first.get("project")
                                                or first.get("title") or "成果")),
             "created": now_str(), "finished": now_str(), "error": None, "asr": None,
             "result": {"audio_s": audio_s, "sr": params.framerate,
                        "segments": len(picked), "mode": "merged",
                        "chars": len(text), "size_bytes": os.path.getsize(out),
                        "gen_s": round(sum((x.get("result") or {}).get("gen_s") or 0
                                           for x, _ in picked), 1),
                        "model": first.get("model"), "gap_ms": gap_ms}}
        with self.lock:
            self.tasks[mid] = t
            self.order.insert(0, mid)
        self._persist(t)
        log("合并 %d 条 → %s（%.1f 秒音频）" % (len(picked), mid, audio_s))
        return t

    def projects(self):
        """项目 = 一次批量/一期节目。用来在成果库里把碎片归堆。"""
        agg = {}
        with self.lock:
            ids = list(self.order)
        for tid in ids:
            t = self.tasks.get(tid) or {}
            name = (t.get("project") or "").strip()
            if not name:
                continue
            a = agg.setdefault(name, {"name": name, "count": 0, "done": 0,
                                      "merged": 0, "chars": 0, "latest": ""})
            a["count"] += 1
            a["chars"] += t.get("chars") or 0
            if t.get("status") == "done":
                a["done"] += 1
            if t.get("kind") == "merged":
                a["merged"] += 1
            a["latest"] = max(a["latest"], t.get("created") or "")
        return sorted(agg.values(), key=lambda x: x["latest"], reverse=True)

    # ---- 其它操作 ----

    def asr_check(self, tid):
        t = self.tasks.get(tid)
        if not t or t.get("status") != "done":
            raise ValueError("任务不存在或未完成")
        if not self.bridge.ensure():
            raise GatewayError(self.bridge.last_error)
        if t.get("kind") == "merged":
            # 拼出来的成品只在本地，网关的 out/ 里没有——借参考音频的通道传过去。
            # 统一叫 asrtmp__*，网关 GC 按「同组只留最新一份」会自己收拾
            with open(os.path.join(OUTPUTS, tid, "out.wav"), "rb") as f:
                name = "asrtmp__%s.wav" % re.sub(r"[^A-Za-z0-9_\-]", "-", tid)
                self.bridge.call("/api/refs/" + name, raw_body=f.read(), timeout=120)
            target = {"kind": "ref", "name": name}
        else:
            target = {"kind": "out", "name": t["id"] + ".wav"}
        res = self.bridge.call("/api/asr", payload=target, timeout=600)
        if not res.get("ok"):
            raise GatewayError(res.get("error") or "ASR 失败")
        # 对话稿里的「角色:」前缀不会被念出来，比对时只拿台词
        said = "".join(x for _, x in t["turns"]) if t.get("turns") else t["text"]
        a, b = clean_text_for_diff(said), clean_text_for_diff(res["text"])
        sim = round(SequenceMatcher(None, a, b).ratio(), 3)
        self._set(t, asr={"text": res["text"], "similarity": sim, "at": now_str()})
        return t["asr"]

    def cancel(self, tid, force=False):
        """取消一条任务。能有多干净取决于它跑到哪一步了：
           排队中 → 直接抹掉，跟没提交过一样；
           连线/等模型 → 下一个检查点（≤2 秒）干净退出；
           已经在推理/取回 → 只能杀掉那个引擎的 worker 进程（worker 是单线程，
           推理中不理会 /shutdown，网关会强杀）——显存随之释放，模型需要重新加载。

           最后这种有代价，所以要 force=True 才动手：前端拿到的状态可能是几秒前的，
           它以为在撤一条还没开跑的任务，实际那条可能已经上卡了。裁决权在这里，不在前端。"""
        t = self.tasks.get(tid)
        if not t:
            raise ValueError("任务不存在")
        st = t.get("status")
        if st in ("done", "error", "cancelled"):
            raise ValueError("这条已经结束了，取消不了")
        if st == "cancelling":
            return {"mode": "already", "note": "正在中断中"}
        if st in ("generating", "downloading") and not force:
            eng = self.engines.get(t["engine"], {})
            return {"mode": "needs_confirm", "engine_label": t["engine_label"],
                    "note": "「%s」已经在 4090 上推理了。要停下它，只能杀掉 %s 的 worker 进程："
                            "显存会释放，但中断本身要 30~60 秒（等 CUDA 退干净），"
                            "而且下一条用同一引擎的任务得重新加载模型（约 %s 秒）。"
                            % (t["title"], t["engine_label"], eng.get("load_est_s", "?"))}
        t["cancel"] = True
        if st == "queued":
            self.delete(tid)
            return {"mode": "dropped", "note": "已从队列移除"}
        if st in ("generating", "downloading"):
            # unload 要等 worker 超时才强杀（约 10 秒），别把 HTTP 请求挂在这儿
            self._set(t, status="cancelling",
                      stage_note="正在中断（杀 worker 进程，约半分钟）")
            threading.Thread(target=self._kill_worker, args=(t,), daemon=True).start()
            return {"mode": "killed",
                    "note": "正在中断：%s 的 worker 已被杀，CUDA 退干净通常要 30~60 秒，"
                            "之后队列自动往下走" % t["engine_label"]}
        self._set(t, status="cancelling", stage_note="正在中断…")
        return {"mode": "aborting", "note": "已取消，几秒内停下"}

    def _kill_worker(self, t):
        try:
            self.bridge.call("/api/engines/%s/unload" % t["engine"],
                             payload={}, timeout=120)
        except Exception as e:
            log("取消任务时卸载 %s 失败: %s" % (t["engine"], e))

    def delete(self, tid):
        with self.lock:
            self.tasks.pop(tid, None)
            if tid in self.order:
                self.order.remove(tid)
        shutil.rmtree(os.path.join(OUTPUTS, tid), ignore_errors=True)

    LIVE = ("queued", "preparing", "generating", "downloading",
            "cancelling", "recovering")

    def _brief(self, t):
        b = {k: t.get(k) for k in
             ("id", "status", "stage_note", "engine", "engine_label", "model",
              "voice_id", "voice_name", "mode", "chars", "title", "created",
              "started", "finished", "error", "result", "project", "seq",
              "kind", "parts", "progress", "normalized")}
        b["voice_ids"] = t.get("voice_ids")
        b["cast"] = [{"role": s["role"], "voice_name": s["voice_name"]}
                     for s in (t.get("speakers") or [])] or None
        b["asr"] = t.get("asr")          # 成果库直接展示回检结果，不必点开详情
        b["asr_done"] = bool(t.get("asr"))
        b["text_excerpt"] = (t.get("text") or "")[:100]
        return b

    def brief_list(self, limit=60):
        """给 /api/state 用：所有在跑的 + 最近若干条。
        成果库那边走 /api/tasks 分页，不再靠这个列表——以前它只给最近 200 条，
        再往前的成果在网页上就凭空消失了。"""
        with self.lock:
            ids = list(self.order)
        live, recent = [], []
        for tid in ids:
            t = self.tasks.get(tid)
            if not t:
                continue
            if t.get("status") in self.LIVE:
                live.append(self._brief(t))
            elif len(recent) < limit:
                recent.append(self._brief(t))
        return live + recent

    def query(self, offset=0, limit=40, status=None, engine=None, voice=None,
              project=None, q=None, kind=None):
        """成果库的服务端分页 + 筛选 + 全文搜索（搜的是完整正文，不是摘要）。"""
        with self.lock:
            ids = list(self.order)
        q = (q or "").strip()
        hit = []
        for tid in ids:
            t = self.tasks.get(tid)
            if not t:
                continue
            if status and t.get("status") != status:
                continue
            if engine and t.get("engine") != engine:
                continue
            if voice and voice not in (t.get("voice_ids") or [t.get("voice_id")]):
                continue
            if project and (t.get("project") or "") != project:
                continue
            if kind and (t.get("kind") or "tts") != kind:
                continue
            if q and q not in (t.get("text") or "") and q not in (t.get("title") or ""):
                continue
            hit.append(t)
        offset, limit = max(0, int(offset)), max(1, min(200, int(limit)))
        return {"total": len(hit), "offset": offset, "limit": limit,
                "items": [self._brief(t) for t in hit[offset:offset + limit]]}


# ---------------- 网关状态缓存 ----------------

class StatusPoller:
    def __init__(self, bridge):
        self.bridge = bridge
        self.cache = {}
        self.at = 0
        self._last_reconnect = 0
        threading.Thread(target=self._loop, daemon=True).start()

    def _loop(self):
        while True:
            try:
                self.cache = self.bridge.call("/api/status", timeout=5)
                self.at = time.time()
            except Exception:
                # 网关够不着：最多每 30 秒自动重连一次（含隧道重建）
                if time.time() - self._last_reconnect > 30:
                    self._last_reconnect = time.time()
                    try:
                        self.bridge.ensure()
                    except Exception:
                        pass
            time.sleep(4)

    def fresh(self):
        return self.cache if time.time() - self.at < 15 else {}


# ---------------- HTTP ----------------

MIME = {".html": "text/html; charset=utf-8", ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8", ".wav": "audio/wav",
        ".svg": "image/svg+xml", ".png": "image/png", ".json": "application/json"}


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _private_ip(h):
    """字面 IP 且落在私有/回环/链路本地网段才算数。
    只认 IP、不认域名是有意的：DNS rebinding 的攻击面正是「恶意域名解析到
    192.168.x.x」，Host 头里带的是那个域名，到这里就被拒了。"""
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


# utun=VPN/Clash TUN，awdl/llw=AirDrop，bridge=虚拟机，都不是局域网出口
_FAKE_IF = ("lo", "utun", "gif", "stf", "awdl", "llw", "bridge", "anpi", "ap")


def lan_ip():
    """本机在局域网里的地址，拿不到就空字符串（只用于打印链接）。
    刻意不用 connect() 探测出口网卡：Clash 一类的 TUN 会把探测路由劫走，
    结果是 28.0.0.1 这种虚拟网卡地址（踩过）。改成直接问系统要网卡列表，
    跳过虚拟网卡后只认私有网段。"""
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True,
                             timeout=5).stdout
    except Exception:
        return ""
    cur = ""
    for line in out.splitlines():
        if line[:1] not in ("", " ", "\t"):
            cur = line.split(":", 1)[0]
        elif "inet " in line and cur and not cur.startswith(_FAKE_IF):
            addr = line.split("inet ", 1)[1].split()[0]
            if _private_ip(addr):
                return addr
    return ""


def make_handler(cfg, bridge, voices, tasks, poller):
    # bind 非回环 ＝ 用户显式把控制台开给局域网（config.json 的 "bind"）。
    lan_open = str(cfg.get("bind") or "127.0.0.1") not in LOOPBACK
    # 开给局域网时，allow_from 再圈定具体是哪几台机器（空 = 不限，谁都能进）。
    allow_from = [str(x) for x in (cfg.get("allow_from") or [])]
    # 可选反向代理公网主机名白名单（用于 Host/Origin 校验）
    public_hosts = {str(x).lower() for x in (cfg.get("public_hosts") or [])}
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _allowed(self):
            """按来源 IP 放行。回环永远可以（就是这台机器自己）；开给局域网后，
            allow_from 非空就只认名单里的机器——想加第二台电脑，往里加个 IP
            就行，不必改代码。"""
            ip = self.client_address[0]
            if ip in ("127.0.0.1", "::1") or ip.startswith("::ffff:127."):
                return True
            if not allow_from:
                return True
            return ip in allow_from or ip.replace("::ffff:", "") in allow_from

        def _ok_host(self, h):
            """允许的来源主机名。默认只有回环；bind 开到局域网后再加上私有网段
            的字面 IP（手机/iPad 用 http://192.168.x.x:8323 打开时的 Host）。"""
            if h in LOOPBACK or h in public_hosts:
                return True
            return lan_open and _private_ip(h)

        def _guard(self):
            """本地服务没有登录态，而浏览器里任何一个网页都能往它发请求（跨源读不到
            响应，但删声音、删成果、下任务这种副作用照样发生）。所以：带 Origin 的
            （＝网页发来的）只认可信来源，Host 同样要过一遍以挡住 DNS rebinding。
            CLI 和脚本不带 Origin，照常放行。"""
            o = self.headers.get("Origin")
            if o:
                try:
                    h = (urllib.parse.urlparse(o).hostname or "").lower()
                except Exception:
                    return False
                if not self._ok_host(h):
                    return False
            host = (self.headers.get("Host") or "").lower()
            if host:
                host = host.rsplit(":", 1)[0].strip("[]")
                if host and not self._ok_host(host):
                    return False
            return True

        def _json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json_etag(self, obj, volatile=()):
            """带 ETag 的 JSON：闲着的时候轮询就只是一个 304，
            既不搬运几十 KB，前端也不用整页重画。
            volatile 里的字段不参与指纹（时间戳、GPU 温度这种每秒都在跳的）。"""
            stripped = {k: v for k, v in obj.items() if k not in volatile}
            tag = '"%s"' % hashlib.md5(
                json.dumps(stripped, ensure_ascii=False, sort_keys=True,
                           default=str).encode("utf-8")).hexdigest()[:16]
            if self.headers.get("If-None-Match") == tag:
                self.send_response(304)
                self.send_header("ETag", tag)
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("ETag", tag)
            self.end_headers()
            self.wfile.write(body)

        def _err(self, e):
            code = 400 if isinstance(e, ValueError) else 502 if isinstance(e, GatewayError) else 500
            self._json(code, {"error": str(e)})

        def _file(self, path, download_name=None):
            # 带 Range 支持（拖音频进度条需要 206）
            if not os.path.isfile(path):
                self._json(404, {"error": "not found"})
                return
            # voices/ outputs/ 在 WSL 上是指向 /mnt/d 的符号链接，realpath 会落到 ROOT 之外，
            # 所以按三个根各自的真实路径放行；比较带分隔符，免得 /x/tts-console-evil 蹭过前缀
            real = os.path.realpath(path)
            roots = {os.path.realpath(d) for d in (ROOT, VOICES, OUTPUTS)}
            if not any(real == r or real.startswith(r + os.sep) for r in roots):
                self._json(403, {"error": "forbidden"})
                return
            size = os.path.getsize(path)
            ext = os.path.splitext(path)[1].lower()
            ctype = MIME.get(ext, "application/octet-stream")
            rng = self.headers.get("Range")
            start, end = 0, size - 1
            if rng and rng.startswith("bytes="):
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                if m:
                    if m.group(1):
                        start = int(m.group(1))
                    if m.group(2):
                        end = min(int(m.group(2)), size - 1)
                    if not m.group(1) and m.group(2):
                        start = max(0, size - int(m.group(2)))
                        end = size - 1
                self.send_response(206)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, size))
            else:
                self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            if ext in (".html", ".js", ".css"):
                self.send_header("Cache-Control", "no-cache")
            if download_name:
                self.send_header("Content-Disposition",
                                 "attachment; filename*=UTF-8''" +
                                 urllib.parse.quote(download_name))
            self.end_headers()
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    chunk = f.read(min(256 * 1024, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)

        def _body_json(self):
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            return json.loads(raw.decode("utf-8")) if raw else {}

        # ---------- GET ----------

        def do_GET(self):
            if not self._allowed():
                self._json(403, {"error": "来源不在 allow_from 名单里"})
                return
            try:
                path, _, query = self.path.partition("?")
                # 浏览器会把中文声音 id 转成 %E5%A5%B3…，不解码就对不上 voices/ 下的目录
                path = urllib.parse.unquote(path)
                if not self._guard():
                    self._json(403, {"error": "跨源请求被拒绝"})
                    return
                qs = urllib.parse.parse_qs(query)
                if path in ("/", "/index.html"):
                    self._file(os.path.join(WEB, "index.html"))
                elif path.startswith("/web/"):
                    # 允许子目录（web/fonts/…），但把 . 和 .. 段剔掉；
                    # _file 里还有一道 realpath 必须在 ROOT 内的检查
                    parts = [c for c in path[len("/web/"):].split("/")
                             if c not in ("", ".", "..")]
                    self._file(os.path.join(WEB, *parts) if parts else WEB)
                elif path == "/api/state":
                    gst = poller.fresh()
                    engines = {}
                    for eid, e in cfg["engines"].items():
                        d = dict(e)
                        d["runtime"] = (gst.get("engines") or {}).get(eid, {"state": "unknown"})
                        engines[eid] = d
                    # 先拿快照再统计：取消任务会在别的线程里删 key，
                    # 直接遍历 tasks.tasks 会撞 "dict changed size during iteration"
                    tlist = tasks.brief_list()
                    with tasks.lock:
                        total = len(tasks.order)
                    self._json_etag({
                        "version": VERSION, "time": now_str(),
                        "bridge": bridge.status(),
                        "gpu": gst.get("gpu") or {},
                        "gateway_time": gst.get("time"),
                        "engines": engines,
                        "voices": voices.list(),
                        "tasks": tlist,
                        "tasks_total": total,
                        "projects": tasks.projects(),
                        # 按状态数，不按 Queue 长度——取消掉的还留在 Queue 里，会虚高
                        "queue": sum(1 for t in tlist if t.get("status") == "queued"),
                        "deploy": bridge.deploy,
                    }, volatile=("time", "gateway_time", "gpu"))
                elif path == "/api/tasks":
                    self._json(200, tasks.query(
                        offset=int((qs.get("offset") or [0])[0]),
                        limit=int((qs.get("limit") or [40])[0]),
                        status=(qs.get("status") or [None])[0],
                        engine=(qs.get("engine") or [None])[0],
                        voice=(qs.get("voice") or [None])[0],
                        project=(qs.get("project") or [None])[0],
                        kind=(qs.get("kind") or [None])[0],
                        q=(qs.get("q") or [None])[0]))
                elif path.startswith("/api/tasks/"):
                    tid = path.rsplit("/", 1)[-1]
                    t = tasks.tasks.get(tid)
                    self._json(200, t) if t else self._json(404, {"error": "no task"})
                elif path.startswith("/audio/voice/"):
                    vid = os.path.basename(path)[:-4]
                    name = None
                    if "dl" in query:
                        meta = voices.get(vid) or {}
                        raw = (meta.get("name") or vid).strip() or vid
                        safe = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', "_", raw).strip(" .") or vid
                        name = safe if safe.lower().endswith(".wav") else safe + ".wav"
                    self._file(voices.wav_path(vid), name)
                elif path.startswith("/audio/out/"):
                    tid = os.path.basename(path)[:-4]
                    t = tasks.tasks.get(tid) or {}
                    name = None
                    if "dl" in query:
                        name = "%s_%s_%s.wav" % (t.get("engine", ""),
                                                 t.get("voice_id", ""), tid)
                    self._file(os.path.join(OUTPUTS, tid, "out.wav"), name)
                else:
                    self._json(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                traceback.print_exc()
                try:
                    self._err(e)
                except Exception:
                    pass

        # ---------- POST ----------

        def do_POST(self):
            if not self._allowed():
                self._json(403, {"error": "来源不在 allow_from 名单里"})
                return
            try:
                path, _, query = self.path.partition("?")
                # 浏览器会把中文声音 id 转成 %E5%A5%B3…，不解码就对不上 voices/ 下的目录
                path = urllib.parse.unquote(path)
                qs = urllib.parse.parse_qs(query)
                if not self._guard():
                    self._json(403, {"error": "跨源请求被拒绝"})
                    return
                if path == "/api/generate":
                    p = self._body_json()
                    t = tasks.submit(p.get("engine"), p.get("voice"), p.get("text"),
                                     p.get("mode", "auto"), p.get("options"),
                                     int(p.get("silence_ms", 200)), p.get("title", ""),
                                     project=p.get("project", ""), seq=p.get("seq"),
                                     normalize=bool(p.get("normalize")))
                    self._json(200, {"ok": True, "task_id": t["id"]})
                elif path == "/api/generate_dialog":
                    p = self._body_json()
                    self._json(200, dict(tasks.submit_dialog(
                        p.get("engine"), p.get("text", ""), p.get("cast") or {},
                        p.get("title", ""), p.get("project", ""), p.get("options"),
                        int(p.get("gap_ms", 380)), bool(p.get("normalize"))), ok=True))
                elif path == "/api/generate_batch":
                    p = self._body_json()
                    self._json(200, dict(tasks.submit_batch(
                        p.get("engine"), p.get("voice"), p.get("text", ""),
                        p.get("segments"), p.get("project", ""),
                        p.get("mode", "auto"), p.get("options"),
                        int(p.get("silence_ms", 200)), p.get("title", ""),
                        bool(p.get("normalize")), p.get("seg_chars")), ok=True))
                elif path == "/api/plan":
                    p = self._body_json()
                    self._json(200, dict(tasks.plan(
                        p.get("engine"), p.get("text", ""), p.get("seg_chars"),
                        bool(p.get("normalize"))), ok=True))
                elif path == "/api/merge":
                    p = self._body_json()
                    t = tasks.merge(p.get("task_ids"), p.get("title", ""),
                                    int(p.get("gap_ms", 350)), p.get("project", ""))
                    self._json(200, {"ok": True, "task_id": t["id"], "task": t})
                elif path == "/api/normalize":
                    p = self._body_json()
                    text, changes = textnorm.normalize(
                        p.get("text", ""), p.get("numbers", True), p.get("clean", True))
                    self._json(200, {"ok": True, "text": text, "changes": changes})
                elif path == "/api/gc":
                    if not bridge.ensure():
                        raise GatewayError(bridge.last_error)
                    self._json(200, bridge.call("/api/gc", payload={}, timeout=120))
                elif path == "/api/connect":
                    threading.Thread(target=bridge.reselect, daemon=True).start()
                    self._json(200, {"ok": True})
                elif path == "/api/deploy":
                    self._json(200, {"ok": bridge.run_deploy()})
                elif re.match(r"^/api/engines/\w+/(load|unload)$", path):
                    _, _, _, eid, action = path.split("/")
                    if not bridge.ensure():
                        raise GatewayError(bridge.last_error)
                    if action == "load":
                        r = bridge.call("/api/engines/%s/load" % eid, payload={}, timeout=15)
                    else:
                        r = bridge.call("/api/engines/%s/unload" % eid, payload={}, timeout=60)
                    self._json(200, r)
                elif path == "/api/voices/from_path":
                    p = self._body_json()
                    src = os.path.expanduser(p.get("path") or "")
                    if not os.path.isfile(src):
                        raise ValueError("文件不存在: %s" % src)
                    meta = voices.create(src, p.get("name") or os.path.basename(src),
                                         p.get("id"), p.get("transcript", ""),
                                         src, p.get("start_s"), p.get("dur_s"))
                    self._json(200, {"ok": True, "voice": meta})
                elif path == "/api/voices/upload":
                    name = (qs.get("name") or ["新声音"])[0]
                    fname = (qs.get("filename") or ["upload.wav"])[0]
                    n = int(self.headers.get("Content-Length") or 0)
                    data = self.rfile.read(n)
                    tmp = os.path.join(VOICES, ".upload_" + re.sub(r"[^\w.]", "_", fname))
                    with open(tmp, "wb") as f:
                        f.write(data)
                    try:
                        meta = voices.create(tmp, name, None, "", "上传:" + fname)
                    finally:
                        try:
                            os.remove(tmp)
                        except OSError:
                            pass
                    self._json(200, {"ok": True, "voice": meta})
                elif re.match(r"^/api/voices/[^/]+/asr$", path):
                    vid = path.split("/")[3]
                    if not voices.get(vid):
                        raise ValueError("声音不存在")
                    if not bridge.ensure():
                        raise GatewayError(bridge.last_error)
                    name = tasks.ensure_ref_uploaded(vid)
                    r = bridge.call("/api/asr", payload={"kind": "ref", "name": name},
                                    timeout=600)
                    if not r.get("ok"):
                        raise GatewayError(r.get("error") or "ASR 失败")
                    meta = voices.update(vid, {"transcript": r["text"]})
                    self._json(200, {"ok": True, "voice": meta})
                elif re.match(r"^/api/voices/[^/]+/update$", path):
                    vid = path.split("/")[3]
                    meta = voices.update(vid, self._body_json())
                    self._json(200, {"ok": True, "voice": meta})
                elif re.match(r"^/api/voices/[^/]+/delete$", path):
                    voices.delete(path.split("/")[3])
                    self._json(200, {"ok": True})
                elif re.match(r"^/api/tasks/[^/]+/asr$", path):
                    self._json(200, {"ok": True, "asr": tasks.asr_check(path.split("/")[3])})
                elif re.match(r"^/api/tasks/[^/]+/cancel$", path):
                    r = tasks.cancel(path.split("/")[3],
                                     force=bool(self._body_json().get("force")))
                    self._json(200, dict(r, ok=True))
                elif re.match(r"^/api/tasks/[^/]+/delete$", path):
                    tasks.delete(path.split("/")[3])
                    self._json(200, {"ok": True})
                elif path == "/api/reveal":
                    p = self._body_json()
                    if p.get("kind") == "voice":
                        target = voices.wav_path(p.get("id", ""))
                    else:
                        target = os.path.join(OUTPUTS, os.path.basename(p.get("id", "")), "out.wav")
                    if not os.path.exists(target):
                        self._json(404, {"error": "文件不在了"})
                    elif sys.platform == "darwin":
                        subprocess.Popen(["open", "-R", target])
                        self._json(200, {"ok": True})
                    else:
                        # 跑在 WSL 里时没有 Finder 可开，把路径回给前端让用户自己取
                        self._json(200, {"ok": False, "path": target,
                                         "note": "服务不在本机，用网页里的下载按钮取文件"})
                else:
                    self._json(404, {"error": "not found"})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as e:
                if not isinstance(e, (ValueError, GatewayError)):
                    traceback.print_exc()
                try:
                    self._err(e)
                except Exception:
                    pass

    return H


# ---------------- 启动 ----------------

def note_instance(port):
    prev = read_json(RUNNING)
    if prev and prev.get("pid"):
        try:
            os.kill(prev["pid"], 0)
            log("⚠️ 已有实例在跑 (pid=%s port=%s)，两边共用数据目录"
                % (prev["pid"], prev["port"]))
        except OSError:
            pass
    write_json(RUNNING, {"pid": os.getpid(), "port": port})


def serve(port=None, open_browser=True):
    cfg = load_config()
    os.makedirs(VOICES, exist_ok=True)
    os.makedirs(OUTPUTS, exist_ok=True)
    port = port or cfg.get("port", 8323)
    bridge = Bridge(cfg)
    voices = VoiceLib()
    tasks = TaskManager(cfg, bridge, voices)
    poller = StatusPoller(bridge)
    handler = make_handler(cfg, bridge, voices, tasks, poller)

    bind = str(cfg.get("bind") or "127.0.0.1")
    httpd = None
    for p in range(port, port + 20):
        try:
            httpd = ThreadingHTTPServer((bind, p), handler)
            port = p
            break
        except OSError:
            continue
    if httpd is None:
        log("端口 %d~%d 全被占用" % (port, port + 19))
        sys.exit(1)

    note_instance(port)
    url = "http://127.0.0.1:%d" % port          # 本机自己开，永远走回环
    log("TTS 克隆工作台 · %s（日志 logs/server.log）" % url)
    if bind not in LOOPBACK:
        ip = lan_ip()
        allow = [str(x) for x in (cfg.get("allow_from") or [])]
        log("局域网可访问 · http://%s:%d（%s）"
            % (ip or bind, port,
               "仅限 " + "、".join(allow) if allow else "无密码、无白名单，谁都能进"))
    threading.Thread(target=bridge.ensure, daemon=True).start()
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        cur = read_json(RUNNING)
        if cur and cur.get("pid") == os.getpid():
            try:
                os.remove(RUNNING)
            except OSError:
                pass


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    serve(a.port, not a.no_browser)
