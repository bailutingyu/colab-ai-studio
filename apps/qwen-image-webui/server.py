"""Qwen Image 2.1 · 图像工坊 —— 本地网页服务（只用标准库）。

职责：托管网页、收参考图、把任务排队丢给 ComfyUI、盯进度、把成品收进画廊。
ComfyUI 本身不改，所有事情都走它的 HTTP / WebSocket 接口。

安全边界：
- bind 为 127.0.0.1 时只有本机能连；开到 0.0.0.0 后 allow_from 非空就只认名单里的 IP
- 带 Origin 的请求只认回环 / 私网地址，Host 头也查一遍，挡浏览器被别的网页利用和 DNS rebinding
"""
from __future__ import annotations

import gzip
import ipaddress
import json
import os
import struct
import sys
import threading
import time
import urllib.request
import uuid
import webbrowser
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import comfy_api
import llm
import workflow

BASE = Path(__file__).resolve().parent
WEB_DIR = BASE / "web"
OUT_DIR = BASE / "outputs"
UPLOAD_DIR = BASE / "uploads"
CONFIG_PATH = BASE / "config.json"
RUNNING_PATH = BASE / ".running.json"      # pid + 端口，给 DeepSeek Harness 插件重启用
INDEX_PATH = OUT_DIR / "index.json"
# 缩略图缓存。单独放一个目录（outputs 可能挂在网络盘或外置盘上，一堆小文件留在本地盘更快）；
# 这目录丢了也无妨，缺哪张按需重做。
THUMB_DIR = BASE / "thumbs"
THUMB_PREVIEW = "webp;70"                  # 交给 ComfyUI /view?preview= 的「格式;质量」，它只转码不缩放


def _local_input(name: str) -> Path | None:
    """ComfyUI input/ 里的文件名 → 本地 uploads/ 里的原件（提交前补传用，见 comfy_api.INPUT_RESOLVER）。"""
    name = Path(name).name
    if name.startswith("qiw_"):
        name = name[4:]
    src = UPLOAD_DIR / name
    return src if src.is_file() else None


comfy_api.INPUT_RESOLVER = _local_input


DEFAULT_CONFIG = {
    "comfyui_url": "http://127.0.0.1:8188",
    "port": 8907,
    "bind": "127.0.0.1",
    "allow_from": [],
    "models": {
        "unet": "qwen_image_2.1_int8_convrot.safetensors",
        "clip": "qwen3vl_8b_int8_convrot.safetensors",
        "vae": "qwen_image_2.1_vae_bf16.safetensors",
    },
    "last_params": {},
    "llm": {},                             # 「AI 润色」的模型桥 {provider, base_url, api_key}，由 Harness 插件写入
}

LOOPBACK = ("127.0.0.1", "localhost", "::1")
CTYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
          ".webp": "image/webp", ".avif": "image/avif", ".gif": "image/gif",
          ".json": "application/json; charset=utf-8",
          ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
          ".js": "text/javascript; charset=utf-8", ".svg": "image/svg+xml"}
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".webp")
CONN_ERRORS = (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError)

_cfg_lock = threading.Lock()
_index_lock = threading.RLock()
_gallery_lock = threading.Lock()
_thumb_lock = threading.Lock()


# ---------- 配置 ----------

def load_config() -> dict:
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if CONFIG_PATH.exists():
        try:
            user = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            for k, v in user.items():
                if k == "models" and isinstance(v, dict):
                    cfg["models"].update({kk: str(vv) for kk, vv in v.items() if vv})
                else:
                    cfg[k] = v
        except (OSError, ValueError) as e:
            print(f"!! config.json 读不了（{e}），用默认配置")
    return cfg


def save_config(cfg: dict) -> None:
    with _cfg_lock:
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, CONFIG_PATH)


def normalize_comfy_url(raw: str) -> str:
    """ComfyUI 地址：补 http://、去尾斜杠，只留 scheme://host:port（不收账号密码和路径）。"""
    url = raw.strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    u = urlparse(url)
    if not u.hostname or u.username or u.password:
        raise ValueError(f"ComfyUI 地址不对：{raw}")
    return f"{u.scheme}://{u.netloc}"


def _private_ip(h: str) -> bool:
    """字面 IP 且落在私有/回环/链路本地网段才算数；域名一律不认（挡 DNS rebinding）。"""
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


# ---------- 图片工具（不装 PIL）----------

def image_size(blob: bytes) -> tuple[int, int] | None:
    """只读文件头拿宽高：PNG / JPEG / WebP。拿不到返回 None，不影响主流程。"""
    try:
        if blob[:8] == b"\x89PNG\r\n\x1a\n":
            w, h = struct.unpack(">II", blob[16:24])
            return w, h
        if blob[:2] == b"\xff\xd8":
            i = 2
            while i < len(blob) - 9:
                if blob[i] != 0xFF:
                    i += 1
                    continue
                marker = blob[i + 1]
                if marker in (0xC0, 0xC1, 0xC2):
                    h, w = struct.unpack(">HH", blob[i + 5:i + 9])
                    return w, h
                seg = struct.unpack(">H", blob[i + 2:i + 4])[0]
                i += 2 + seg
        if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
            chunk = blob[12:16]
            if chunk == b"VP8X":
                w = 1 + int.from_bytes(blob[24:27], "little")
                h = 1 + int.from_bytes(blob[27:30], "little")
                return w, h
            if chunk == b"VP8L":
                b = blob[21:25]
                w = 1 + (((b[1] & 0x3F) << 8) | b[0])
                h = 1 + (((b[3] & 0xF) << 10) | (b[2] << 2) | ((b[1] & 0xC0) >> 6))
                return w, h
            if chunk == b"VP8 ":
                w, h = struct.unpack("<HH", blob[26:30])
                return w & 0x3FFF, h & 0x3FFF
    except (struct.error, IndexError):
        pass
    return None


# 「透明底」的判定：alpha < 128 的像素至少占千分之一。模型出的「不透明」图 alpha 并不是干净的 255：
# 大面积是 254/255 的量化噪声，偶尔还有零星几个 200 左右的点，所以既要看值也要看数量。
ALPHA_CLEAR = 128
ALPHA_MIN_FRACTION = 0.001
_ALPHA_CLEAR_TABLE = bytes(1 if i < ALPHA_CLEAR else 0 for i in range(256))


def _unfilter_alpha(f: int, a: bytes, prev: bytes) -> bytes:
    """还原一行的 alpha。PNG 的行滤波逐字节只看同一通道的左 / 上 / 左上邻居，所以 alpha 能单独解。"""
    if f == 0:
        return bytes(a)
    if f == 2:                                            # Up
        return bytes([(x + y) & 255 for x, y in zip(a, prev)])
    out, left, ul = bytearray(len(a)), 0, 0
    if f == 1:                                            # Sub
        for i, x in enumerate(a):
            left = (x + left) & 255
            out[i] = left
    elif f == 3:                                          # Average
        for i, x in enumerate(a):
            left = (x + ((left + prev[i]) >> 1)) & 255
            out[i] = left
    else:                                                 # Paeth
        for i, x in enumerate(a):
            up = prev[i]
            p = left + up - ul
            pa, pb, pc = abs(p - left), abs(p - up), abs(p - ul)
            left = (x + (left if pa <= pb and pa <= pc else (up if pb <= pc else ul))) & 255
            out[i] = left
            ul = up
    return bytes(out)


def png_has_alpha(path) -> bool | None:
    """PNG 是不是透明底。模型出的图一律是 RGBA，所以不能只看有没有 alpha 通道，得把 alpha 解出来数：
    逐行还原，alpha < ALPHA_CLEAR 的像素攒够 ALPHA_MIN_FRACTION 就返回 True。
    纯 Python 解 1K 图约 0.1 秒、2K 图约 0.5 秒，只在存图和启动补旧记录时跑。看不懂的（隔行、非 8 位）返回 None。"""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    if data[:8] != b"\x89PNG\r\n\x1a\n" or len(data) < 33:
        return False
    w, h = struct.unpack(">II", data[16:24])
    depth, ctype, interlace = data[24], data[25], data[28]
    if ctype not in (4, 6):
        return False                       # 没 alpha 通道（调色板 + tRNS 那种 ComfyUI 不出）
    if depth != 8 or interlace or not w or not h:
        return None
    bpp = 4 if ctype == 6 else 2
    idat, i = bytearray(), 8
    while i + 8 <= len(data):
        ln = struct.unpack(">I", data[i:i + 4])[0]
        tp = data[i + 4:i + 8]
        if tp == b"IDAT":
            idat += data[i + 8:i + 8 + ln]
        elif tp == b"IEND":
            break
        i += 12 + ln
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    stride = 1 + w * bpp
    if len(raw) < stride * h:
        return None
    prev, clear, need = bytes(w), 0, max(1, int(w * h * ALPHA_MIN_FRACTION))
    for y in range(h):
        row = raw[y * stride:(y + 1) * stride]
        if row[0] > 4:
            return None
        prev = _unfilter_alpha(row[0], row[bpp::bpp], prev)
        clear += prev.translate(_ALPHA_CLEAR_TABLE).count(1)
        if clear >= need:
            return True
    return False


def sniff_ext(blob: bytes, fallback: str) -> str:
    if blob[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if blob[:2] == b"\xff\xd8":
        return ".jpg"
    if blob[:4] == b"RIFF" and blob[8:12] == b"WEBP":
        return ".webp"
    return fallback if fallback in IMAGE_EXTS else ".png"


# ---------- 画廊索引 ----------

# index.json 一千多张时有 3 MB，每个请求都读 + 解析太亏（缩略图接口每张都要查一次），
# 按文件的 (mtime_ns, size) 做一层内存缓存；save_index 写完顺手更新，别人直接改了文件也能靠 stat 发现。
_index_cache: tuple[tuple[int, int] | None, list[dict]] = (None, [])


def index_version() -> tuple[int, int] | None:
    try:
        st = INDEX_PATH.stat()
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size)


def load_index() -> list[dict]:
    """返回索引列表的浅拷贝：各条记录 dict 是共享的，改了字段要经 save_index 落盘。"""
    global _index_cache
    with _index_lock:
        key = index_version()
        if key is None:
            _index_cache = (None, [])
            return []
        if key == _index_cache[0]:
            return list(_index_cache[1])
        try:
            data = json.loads(INDEX_PATH.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        items = data if isinstance(data, list) else []
        _index_cache = (key, items)
        return list(items)


def save_index(items: list[dict]) -> None:
    global _index_cache
    with _index_lock:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        tmp = INDEX_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, INDEX_PATH)
        _index_cache = (index_version(), list(items))


def append_index(item: dict) -> None:
    items = load_index()
    items.insert(0, item)
    save_index(items)


def gallery_items() -> list[dict]:
    """索引里但文件已经没了的条目过滤掉（用户可能直接在文件夹里删）。
    用一次 listdir 代替逐条 is_file：outputs 在慢盘/网络盘上时逐条 stat 一千多张要 2 秒，listdir 只要几毫秒。"""
    items = load_index()
    try:
        present = set(os.listdir(OUT_DIR))
    except OSError:
        return items
    alive = [x for x in items if str(x.get("file", "")) in present]
    if len(alive) != len(items):
        save_index(alive)
    return alive


# ---------- 缩略图 ----------
# WebUI 只用标准库、没有 PIL，缩略图是借 ComfyUI 的 /view?preview= 转成 webp（它不缩放，只是重编码，
# 1.5 MB 的 PNG 变成 50–150 KB）。以前每次请求都现转，而 ComfyUI 在它的事件循环里同步跑 PIL，
# 几十张一起来就排成长队、采样时更慢；现在每张只转一次，落盘到 THUMB_DIR，之后直接发文件。

THUMB_SRC_NAME = "qiw_thumbsrc"         # ComfyUI 手里那份没了时，把本地文件借道它的 input 目录转一次（固定名，反复覆盖）


def thumb_path(kind: str, key: str) -> Path:
    """kind='out' 是成品（key=记录 id），'up' 是参考图（key=uploads 里的文件名）。"""
    return THUMB_DIR / (f"{key}.webp" if kind == "out" else f"up_{key}.webp")


def _comfy_preview(cfg: dict, filename: str, subfolder: str = "", ftype: str = "output") -> bytes | None:
    q = urlencode({"filename": filename, "subfolder": subfolder, "type": ftype, "preview": THUMB_PREVIEW})
    url = f"{cfg['comfyui_url'].rstrip('/')}/view?{q}"
    try:
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
    except (OSError, ValueError):
        return None
    return data if data[:4] == b"RIFF" else None          # 不是 webp 就当没做成


def make_thumb(cfg: dict, kind: str, key: str, comfy: dict | None, local: Path) -> Path | None:
    """缺就做，做好落盘；返回缩略图路径，做不出来返回 None。
    先试 ComfyUI 手里那份（成品在 output、参考图在 input），没有就把本地文件上传成固定名再转。
    转码全程串行：ComfyUI 那头本来就是一个个做，串起来还省得同一张被并发请求重做几遍。"""
    dest = thumb_path(kind, key)
    if dest.is_file():
        return dest
    with _thumb_lock:
        if dest.is_file():
            return dest
        data = None
        if comfy and comfy.get("filename"):
            data = _comfy_preview(cfg, comfy["filename"], comfy.get("subfolder", ""), comfy.get("type", "output"))
        if data is None and local.is_file():
            try:
                client = comfy_api.ComfyClient(cfg["comfyui_url"])
                name = client.upload(THUMB_SRC_NAME + local.suffix.lower(), local.read_bytes())
                data = _comfy_preview(cfg, name, "", "input")
            except Exception:  # noqa: BLE001
                data = None
        if not data:
            return None
        THUMB_DIR.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, dest)
        return dest


def backfill_thumbs(state: dict, worker: "Worker") -> None:
    """老成品没缩略图的，启动后在后台慢慢补（新的在前）。转码占的是 ComfyUI 的主线程，
    所以自己在生成、或 ComfyUI 上别人有任务在跑，都先让路。"""
    time.sleep(3)
    client = comfy_api.ComfyClient(state["cfg"]["comfyui_url"])
    for x in load_index():
        jid, fname = str(x.get("id") or ""), str(x.get("file") or "")
        if not jid or thumb_path("out", jid).is_file():
            continue
        while worker.busy() or client.busy():
            time.sleep(5)
        make_thumb(state["cfg"], "out", jid, x.get("comfy"), OUT_DIR / fname)
        time.sleep(0.05)


def backfill_alpha() -> None:
    """老记录没有 alpha 字段：启动后在后台补上，画廊的「透明底」筛选靠它。"""
    todo = [x for x in load_index() if "alpha" not in x]
    if not todo:
        return
    found = {}
    for x in todo:
        p = OUT_DIR / str(x.get("file", ""))
        if p.is_file():
            found[x["id"]] = png_has_alpha(p)
    with _index_lock:                      # 读-改-写一口气做完，别把中途新加的记录冲掉
        items = load_index()
        for x in items:
            if x.get("id") in found:
                x["alpha"] = found[x["id"]]
        save_index(items)


# ---------- 任务 ----------

class Job:
    """一张图的一次生成。状态机：queued → running → done / failed / cancelled。"""

    def __init__(self, params: dict):
        self.id = uuid.uuid4().hex[:10]
        self.params = params               # 已 normalize
        self.status = "queued"
        self.stage = "排队中"
        self.step = 0
        self.max_step = int(params.get("steps") or 0)
        self.error = ""
        self.created = time.time()
        self.started = 0.0
        self.finished = 0.0
        self.prompt_id = ""
        self.result: dict | None = None
        self.logs: list[str] = []
        self._stop = False
        self.lock = threading.Lock()

    def log(self, msg: str):
        with self.lock:
            self.logs.append(f"[{time.strftime('%H:%M:%S')}] {msg}")
            self.logs = self.logs[-60:]

    def snapshot(self) -> dict:
        with self.lock:
            now = time.time()
            elapsed = (self.finished or now) - self.started if self.started else 0.0
            eta = 0.0
            if self.status == "running" and self.step > 0 and self.max_step:
                # 只按采样阶段估：进入采样前的加载时间不计入每步均值
                per = (now - (self._sample_t0 or now)) / max(1, self.step)
                eta = per * (self.max_step - self.step)
            return {
                "id": self.id, "status": self.status, "stage": self.stage,
                "step": self.step, "max_step": self.max_step,
                "error": self.error, "elapsed": round(elapsed, 1), "eta": round(eta, 1),
                "created": self.created, "finished": self.finished, "params": self.params,
                "result": self.result, "logs": self.logs[-8:],
            }

    _sample_t0 = 0.0

    def request_stop(self):
        self._stop = True


class Worker:
    """单线程顺序跑队列 —— 一张卡就别并发，两个任务的权重同时压上去只会更慢。"""

    def __init__(self, state: dict):
        self.state = state
        self.queue: list[Job] = []
        self.current: Job | None = None
        self.recent: list[Job] = []
        self.lock = threading.Lock()
        self.wake = threading.Event()
        threading.Thread(target=self._loop, daemon=True, name="qiw-worker").start()

    # -- 对外 --

    def enqueue(self, params: dict) -> Job:
        job = Job(params)
        with self.lock:
            self.queue.append(job)
        self.wake.set()
        return job

    def cancel(self, job_id: str) -> bool:
        with self.lock:
            for j in list(self.queue):
                if j.id == job_id:
                    self.queue.remove(j)
                    j.status, j.stage, j.finished = "cancelled", "已取消", time.time()
                    self.recent.insert(0, j)
                    return True
            if self.current and self.current.id == job_id:
                self.current.request_stop()
                return True
        return False

    def busy(self) -> bool:
        with self.lock:
            return self.current is not None or bool(self.queue)

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "pid": os.getpid(),
                "current": self.current.snapshot() if self.current else None,
                "queue": [j.snapshot() for j in self.queue],
                "recent": [j.snapshot() for j in self.recent[:12]],
            }

    # -- 内部 --

    def _loop(self):
        while True:
            self.wake.wait(timeout=1.0)
            self.wake.clear()
            while True:
                with self.lock:
                    if not self.queue:
                        break
                    job = self.queue.pop(0)
                    self.current = job
                try:
                    self._run(job)
                finally:
                    with self.lock:
                        self.current = None
                        self.recent.insert(0, job)
                        self.recent = self.recent[:30]

    def _run(self, job: Job):
        cfg = self.state["cfg"]
        job.status, job.stage, job.started = "running", "连接 ComfyUI", time.time()
        client = comfy_api.ComfyClient(cfg["comfyui_url"])
        try:
            graph = workflow.build(job.params, cfg["models"])
            # 别人（比如 ComfyUI 网页）正在用卡就等，不硬挤
            waited = 0
            while client.busy() and not job._stop:
                if waited == 0:
                    job.log("ComfyUI 正在跑别的任务，等它空出来……")
                job.stage = "等待 ComfyUI 空闲"
                time.sleep(2)
                waited += 2
            if job._stop:
                raise RuntimeError("已取消")
            ws = None
            try:
                ws = client.ws()
            except Exception as e:  # noqa: BLE001
                job.log(f"实时进度通道打不开（{e}），改用轮询")
            job.prompt_id = client.submit(graph)
            job.stage = "已提交，等待执行"
            job.log(f"已提交 {job.prompt_id[:8]}（{'图像编辑' if job.params['mode'] == 'edit' else '文生图'}，"
                    f"{job.params['steps']} 步，seed {job.params['seed']}）")
            outputs = self._wait(client, ws, job)
            job.stage = "收取成品"
            imgs = comfy_api.collect_images(outputs)
            if not imgs:
                raise RuntimeError("ComfyUI 跑完了但没有图片产物")
            job.result = self._store(client, job, imgs[0])
            job.status, job.stage = "done", "完成"
            job.log(f"完成，用时 {time.time() - job.started:.0f} 秒")
        except Exception as e:  # noqa: BLE001
            job.status = "cancelled" if "取消" in str(e) or "中断" in str(e) else "failed"
            job.stage = "已取消" if job.status == "cancelled" else "失败"
            job.error = str(e)
            job.log(str(e))
        finally:
            job.finished = time.time()

    def _wait(self, client, ws, job: Job, timeout: float = 3600) -> dict:
        deadline = time.monotonic() + timeout
        last_poll, fails = 0.0, 0
        try:
            while time.monotonic() < deadline:
                if job._stop:
                    client.interrupt()
                    raise RuntimeError("已被用户中断")
                if ws is not None:
                    try:
                        msg = ws.recv()
                    except TimeoutError:
                        msg = None
                    except Exception as e:  # noqa: BLE001
                        ws, msg = None, None
                        job.log(f"实时进度通道断开（{e}），改用轮询")
                    if msg:
                        self._on_ws(job, msg)
                else:
                    time.sleep(1.5)
                if time.monotonic() - last_poll > 2.5:
                    last_poll = time.monotonic()
                    try:
                        hist = client.history(job.prompt_id)
                        fails = 0
                    except comfy_api.ComfyError as e:
                        fails += 1
                        if fails == 8:
                            job.log(f"暂时查不到任务状态（{e}），继续重试")
                        continue
                    status = hist.get("status", {}) if hist else {}
                    if status.get("status_str") == "error":
                        raise RuntimeError("ComfyUI 执行出错：" + explain_error(status))
                    if hist.get("outputs"):
                        return hist["outputs"]
            client.interrupt()
            raise RuntimeError("生成超时，已中断")
        finally:
            if ws is not None:
                ws.close()

    def _on_ws(self, job: Job, msg: dict):
        t, d = msg.get("type"), msg.get("data") or {}
        if d.get("prompt_id") and d["prompt_id"] != job.prompt_id:
            return
        if t == "executing" and d.get("node"):
            with job.lock:
                job.stage = workflow.stage_of(d["node"])
                if str(d["node"]) == workflow.SAMPLER_NODE and not job._sample_t0:
                    job._sample_t0 = time.time()
        elif t == "progress":
            self._progress(job, str(d.get("node") or ""), d.get("value"), d.get("max"))
        elif t == "progress_state":
            for nid, st in (d.get("nodes") or {}).items():
                if st.get("state") == "running":
                    self._progress(job, str(st.get("display_node_id") or nid),
                                   st.get("value"), st.get("max"))
        elif t == "execution_error":
            raise RuntimeError("ComfyUI 执行出错：" + explain_error(
                {"messages": [["execution_error", d]]}))

    @staticmethod
    def _progress(job: Job, node: str, value, maximum):
        # 只有采样节点的进度值得进进度条，别的节点报 0/1 会把条子打回原形
        if node != workflow.SAMPLER_NODE:
            return
        with job.lock:
            job.stage = "采样中"
            if not job._sample_t0:
                job._sample_t0 = time.time()
            job.step = int(value or 0)
            if maximum:
                job.max_step = int(maximum)

    def _store(self, client, job: Job, item: dict) -> dict:
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        ext = os.path.splitext(item.get("filename", ""))[1].lower() or ".png"
        fname = f"{time.strftime('%Y%m%d-%H%M%S')}-{job.id}{ext}"
        dest = OUT_DIR / fname
        client.download(item, str(dest))
        size = None
        try:
            with open(dest, "rb") as f:
                size = image_size(f.read(64 * 1024))
        except OSError:
            pass
        p = job.params
        rec = {
            "id": job.id, "file": fname, "url": f"/outputs/{fname}",
            "comfy": {"filename": item.get("filename"), "subfolder": item.get("subfolder", ""),
                      "type": item.get("type", "output")},
            "width": size[0] if size else p["width"], "height": size[1] if size else p["height"],
            "mode": p["mode"], "prompt": p["prompt"], "negative": p["negative"],
            "refs": [self._ref_record(n) for n in p["refs"]],
            "seed": p["seed"], "steps": p["steps"], "cfg": p["cfg"],
            "sampler": p["sampler"], "scheduler": p["scheduler"],
            "resolution": p["resolution"], "custom_size": p["custom_size"],
            "aspect": p["aspect"], "megapixels": p["megapixels"],
            "created": time.time(), "elapsed": round(time.time() - job.started, 1),
            "bytes": dest.stat().st_size,
            "alpha": png_has_alpha(dest),                     # 真有透明像素才算「透明底」
            "models": dict(self.state["cfg"]["models"]),      # 当时用的三件套，详情弹窗要显示
        }
        append_index(rec)
        # 趁 ComfyUI 手里那份还在、GPU 正空着，立刻把缩略图做好，画廊刷新出来就是现成的
        make_thumb(self.state["cfg"], "out", job.id, rec["comfy"], dest)
        return rec

    def _ref_record(self, comfy_name: str) -> dict:
        """参考图在 ComfyUI 里叫 qiw_<id>.<ext>，本地 uploads/ 里是 <id>.<ext>。"""
        local = comfy_name[4:] if comfy_name.startswith("qiw_") else comfy_name
        return {"name": comfy_name, "url": f"/uploads/{local}", "thumb": f"/api/thumb?up={local}"}


_ERR_HINTS = [
    ("out of memory", "显存不够：把参考图分辨率预算降到 1024、输出降到 1MP，或减少参考图张数。"),
    ("value not in list", "选中的模型文件在 ComfyUI 里不存在——看右上角「环境」里三个模型是否都已下载到位。"),
    ("Required input is missing", "缺输入：多半是参考图在 ComfyUI 的 input 目录里没了，重新上传一次。"),
    ("does not exist", "ComfyUI 找不到某个节点类型——请先把 ComfyUI 更新到 v0.37.0 以上。"),
]


def explain_error(status: dict) -> str:
    raw = json.dumps(status.get("messages", status), ensure_ascii=False)
    # 把 execution_error 里最有用的两段抠出来
    detail = raw
    try:
        for m in status.get("messages", []):
            if isinstance(m, list) and len(m) == 2 and m[0] == "execution_error":
                d = m[1]
                detail = f"{d.get('node_type', '')}：{d.get('exception_message', '')}".strip("：")
                break
    except (TypeError, AttributeError):
        pass
    detail = detail[:1200]
    low = raw.lower()
    for key, hint in _ERR_HINTS:
        if key.lower() in low:
            return f"{detail}\n\n👉 {hint}"
    return detail


# ---------- 环境信息 ----------

def mem_stats(client) -> dict:
    """显存 / 系统内存的空闲量（GB），给「腾出显存」前后对比用；取不到就返回空，别拖垮调用方。"""
    try:
        st = client.get_json("/system_stats", timeout=15)
    except comfy_api.ComfyError:
        return {}
    dev = (st.get("devices") or [{}])[0]
    sysinfo = st.get("system") or {}
    gb = 1 << 30
    return {"vram_free": round(dev.get("vram_free", 0) / gb, 1), "vram_total": round(dev.get("vram_total", 0) / gb, 1),
            "ram_free": round(sysinfo.get("ram_free", 0) / gb, 1), "ram_total": round(sysinfo.get("ram_total", 0) / gb, 1)}


def meta_payload(cfg: dict) -> dict:
    client = comfy_api.ComfyClient(cfg["comfyui_url"])
    out = {"comfyui_url": cfg["comfyui_url"], "ok": False, "version": "", "queue": 0,
           "vram": {}, "models": {}, "available": {}, "error": ""}
    try:
        st = client.get_json("/system_stats", timeout=8)
        sysinfo = st.get("system", {})
        out["ok"] = True
        out["version"] = sysinfo.get("comfyui_version", "")
        dev = (st.get("devices") or [{}])[0]
        out["vram"] = {"name": dev.get("name", ""), "total": dev.get("vram_total", 0),
                       "free": dev.get("vram_free", 0)}
        out["ram"] = {"total": sysinfo.get("ram_total", 0), "free": sysinfo.get("ram_free", 0)}
        out["queue"] = client.queue_remaining()
        for key, folder in (("unet", "diffusion_models"), ("clip", "text_encoders"), ("vae", "vae")):
            files = client.list_models(folder)
            want = cfg["models"].get(key, "")
            out["available"][key] = [f for f in files if "qwen" in f.lower()] or files[:50]
            out["models"][key] = {"name": want, "present": want in files, "folder": folder}
    except comfy_api.ComfyError as e:
        out["error"] = str(e)
    out["defaults"] = {"samplers": workflow.SAMPLERS, "schedulers": workflow.SCHEDULERS,
                       "aspects": list(workflow.ASPECTS.keys()), "max_refs": workflow.MAX_REFS}
    out["last_params"] = cfg.get("last_params") or {}
    out["llm_linked"] = bool((cfg.get("llm") or {}).get("base_url"))   # 真能不能用要问 /api/llm（会连模型桥）
    return out


# ---------- HTTP ----------

def make_handler(state: dict, worker: Worker):
    _cfg0 = state["cfg"]
    lan_open = str(_cfg0.get("bind") or "127.0.0.1") not in LOOPBACK
    allow_from = [str(x) for x in (_cfg0.get("allow_from") or [])]
    # 公网入口（config.json 的 public_hosts）：前置反向代理做完登录鉴权后再转发到这里，
    # 这里只让 Host / Origin 校验放行名单里的域名。
    public_hosts = {str(x).lower() for x in (_cfg0.get("public_hosts") or [])}

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "QwenImageWebUI"

        def log_message(self, fmt, *args):
            pass

        def handle_one_request(self):
            try:
                super().handle_one_request()
            except CONN_ERRORS:
                self.close_connection = True

        # -- 工具 --

        def _allowed(self) -> bool:
            ip = self.client_address[0]
            if ip in ("127.0.0.1", "::1") or ip.startswith("::ffff:127."):
                return True
            if not allow_from:
                return True
            return ip in allow_from or ip.replace("::ffff:", "") in allow_from

        def _ok_host(self, h: str) -> bool:
            if h in LOOPBACK or h in public_hosts:
                return True
            return lan_open and _private_ip(h)

        def _guard(self) -> bool:
            o = self.headers.get("Origin")
            if o:
                try:
                    h = (urlparse(o).hostname or "").lower()
                except Exception:  # noqa: BLE001
                    return False
                if not self._ok_host(h):
                    return False
            host = (self.headers.get("Host") or "").lower()
            if host:
                host = host.rsplit(":", 1)[0].strip("[]")
                if host and not self._ok_host(host):
                    return False
            return True

        def _send(self, code, body: bytes, ctype="application/json; charset=utf-8",
                  extra: dict | None = None):
            extra = dict(extra or {})
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            if "Cache-Control" not in extra:            # 两个 Cache-Control 并存时浏览器按最严的办，别叠
                self.send_header("Cache-Control", "no-store")
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

        def _err(self, msg: str, code=400):
            self._json({"error": msg}, code)

        def _file(self, path: Path, cache: bool = False):
            if not path.is_file():
                return self._err("不存在", 404)
            ctype = CTYPES.get(path.suffix.lower(), "application/octet-stream")
            data = path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=31536000, immutable" if cache else "no-cache")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def _body(self, limit: int = 64 << 20) -> bytes:
            n = int(self.headers.get("Content-Length") or 0)
            if n > limit:
                raise ValueError(f"请求体太大（{n / 1e6:.0f} MB）")
            return self.rfile.read(n) if n else b""

        def _body_json(self) -> dict:
            raw = self._body(4 << 20)
            if not raw:
                return {}
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}

        @staticmethod
        def _safe_name(name: str) -> str:
            base = os.path.basename(name or "")
            if not base or base in (".", "..") or "/" in base or "\\" in base:
                raise ValueError("文件名不合法")
            return base

        # -- 路由 --

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            if not self._allowed():
                return self._err("来源不在 allow_from 名单里", 403)
            if not self._guard():
                return self._err("请求来源不可信", 403)
            u = urlparse(self.path)
            path, qs = u.path, parse_qs(u.query)
            try:
                if path in ("/", "/index.html"):
                    return self._file(WEB_DIR / "index.html")
                if path == "/favicon.ico":             # 有些浏览器不看 <link>，直接要根目录的图标
                    return self._file(WEB_DIR / "favicon-32.png")
                if path.startswith("/web/"):
                    return self._file(WEB_DIR / self._safe_name(path[5:]))
                if path.startswith("/outputs/"):
                    return self._file(OUT_DIR / self._safe_name(path[9:]), cache=True)
                if path.startswith("/uploads/"):
                    return self._file(UPLOAD_DIR / self._safe_name(path[9:]), cache=True)
                if path == "/api/meta":
                    return self._json(meta_payload(state["cfg"]))
                if path == "/api/status":
                    return self._json(worker.snapshot())
                if path == "/api/gallery":
                    return self._gallery(qs)
                if path == "/api/thumb":
                    return self._thumb(qs)
                if path == "/api/llm":
                    return self._json(llm.status(state["cfg"]))
                return self._err("没有这个路径", 404)
            except ValueError as e:
                return self._err(str(e))

        def do_POST(self):
            if not self._allowed():
                return self._err("来源不在 allow_from 名单里", 403)
            if not self._guard():
                return self._err("请求来源不可信", 403)
            u = urlparse(self.path)
            path, qs = u.path, parse_qs(u.query)
            try:
                if path == "/api/upload":
                    return self._upload(qs)
                if path == "/api/generate":
                    return self._generate(self._body_json())
                if path == "/api/cancel":
                    body = self._body_json()
                    return self._json({"ok": worker.cancel(str(body.get("id") or ""))})
                if path == "/api/delete":
                    return self._delete(self._body_json())
                if path == "/api/fav":
                    return self._flag(self._body_json(), "fav")
                if path == "/api/private":
                    return self._flag(self._body_json(), "private")
                if path == "/api/config":
                    return self._config(self._body_json())
                if path == "/api/free":
                    return self._free()
                if path == "/api/llm":
                    return self._llm(self._body_json())
                if path == "/api/enhance":
                    body = self._body_json()
                    return self._json(llm.enhance(state["cfg"], str(body.get("prompt") or ""),
                                                  int(body.get("refs") or 0), str(body.get("hint") or "")))
                return self._err("没有这个路径", 404)
            except ValueError as e:
                return self._err(str(e))
            except (comfy_api.ComfyError, llm.LLMError) as e:
                return self._err(str(e), 502)

        # -- 各接口 --

        def _upload(self, qs: dict):
            """参考图：原样存一份到 uploads/，再推给 ComfyUI 的 input 目录。

            请求体就是文件字节（不走 multipart），文件名放 ?name=。
            同一张图（内容 hash 相同）只存一份，反复用作参考不占地方。
            """
            import hashlib
            blob = self._body(48 << 20)
            if not blob:
                raise ValueError("空文件")
            orig = (qs.get("name") or ["image.png"])[0]
            ext = sniff_ext(blob, os.path.splitext(orig)[1].lower())
            if ext not in IMAGE_EXTS:
                raise ValueError("只收 PNG / JPG / WebP")
            digest = hashlib.sha1(blob).hexdigest()[:16]
            local = f"{digest}{ext}"
            UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
            dest = UPLOAD_DIR / local
            if not dest.exists():
                tmp = dest.with_suffix(dest.suffix + ".part")
                tmp.write_bytes(blob)
                os.replace(tmp, dest)
            comfy_name = f"qiw_{local}"
            client = comfy_api.ComfyClient(state["cfg"]["comfyui_url"])
            uploaded = client.upload(comfy_name, blob)
            size = image_size(blob)
            return self._json({"name": uploaded, "url": f"/uploads/{local}",
                               "thumb": f"/api/thumb?up={local}",
                               "width": size[0] if size else None,
                               "height": size[1] if size else None,
                               "orig": orig})

        def _generate(self, body: dict):
            cfg = state["cfg"]
            params = workflow.normalize(body)
            if not params["prompt"]:
                raise ValueError("提示词不能为空")
            try:
                count = max(1, min(8, int(body.get("count") or 1)))
            except (TypeError, ValueError):
                count = 1
            jobs = []
            for i in range(count):
                p = dict(params)
                if i > 0:
                    # 同一批后续几张换种子；用户指定了固定种子就顺延，随机的照样随机
                    p["seed"] = (params["seed"] + i) % (2**53)
                jobs.append(worker.enqueue(p).id)
            # 记住这次的参数（去掉参考图名，下次打开只回填文字与数值）
            remember = {k: v for k, v in body.items() if k not in ("refs", "count")}
            cfg["last_params"] = remember
            save_config(cfg)
            return self._json({"ids": jobs, "params": params})

        def _delete(self, body: dict):
            jid = str(body.get("id") or "")
            items = load_index()
            keep, gone = [], None
            for x in items:
                if x.get("id") == jid:
                    gone = x
                else:
                    keep.append(x)
            if gone is None:
                return self._err("画廊里没有这一项", 404)
            save_index(keep)
            try:
                (OUT_DIR / self._safe_name(gone.get("file", ""))).unlink(missing_ok=True)
                thumb_path("out", jid).unlink(missing_ok=True)
            except (OSError, ValueError):
                pass
            return self._json({"ok": True})

        def _flag(self, body: dict, key: str):
            """收藏（fav）/ 隐私（private）这类开关：记在索引那条记录的同名字段上，画廊的「收藏」「隐私」分组按它筛。
            隐私只是前端打码（毛玻璃），原图不动。读-改-写在一把锁里做完，免得和刚落盘的新图互相覆盖。"""
            jid = str(body.get("id") or "")
            on = bool(body.get(key))
            with _index_lock:
                items = [dict(x) for x in load_index()]      # 缓存里那份不能原地改
                hit = next((x for x in items if x.get("id") == jid), None)
                if hit is None:
                    return self._err("画廊里没有这一项", 404)
                if bool(hit.get(key)) != on:
                    if on:
                        hit[key] = True
                    else:
                        hit.pop(key, None)
                    save_index(items)
            return self._json({"ok": True, "id": jid, key: on})

        def _free(self):
            """腾出显存：让 ComfyUI 卸掉常驻的三件套、连同 offload 在系统内存里的权重一起放掉。
            不杀进程，下一次生成会自动重新加载（多花十几秒）。不用这个项目、想把卡腾给别的模型时用。
            ComfyUI 的 /free 只是给队列线程打个旗子，真正卸载和 GC 在它下一轮循环里做，所以等 3 秒再读一次数。"""
            self._body()                    # 没参数也得把请求体读掉：留在 keep-alive 连接里会被当成下一个请求的起始行
            if worker.busy():
                return self._err("有任务在跑或排队，腾显存会把它打断——先中断再来。")
            client = comfy_api.ComfyClient(state["cfg"]["comfyui_url"])
            if client.busy():
                return self._err("ComfyUI 上有别的任务在跑，等它结束再来。")
            before = mem_stats(client)
            client.post_json("/free", {"unload_models": True, "free_memory": True}, timeout=120)
            time.sleep(3)
            return self._json({"before": before, "after": mem_stats(client)})

        def _config(self, body: dict):
            """开放模型三件套和 ComfyUI 地址的切换；本服务的监听地址 / 端口 / 白名单是启动时定死的安全边界，网页改不了。
            ComfyUI 地址要能改：插件在 Mac 上装的本机工坊得连显卡机器上的 ComfyUI。"""
            cfg = state["cfg"]
            models = body.get("models") or {}
            for k in ("unet", "clip", "vae"):
                v = models.get(k)
                if v:
                    cfg["models"][k] = self._safe_name(str(v))
            if body.get("comfyui_url"):
                cfg["comfyui_url"] = normalize_comfy_url(str(body["comfyui_url"]))
            save_config(cfg)
            return self._json({"ok": True, "models": cfg["models"], "comfyui_url": cfg["comfyui_url"]})

        def _llm(self, body: dict):
            """连 / 断「AI 润色」用的模型桥（DeepSeek Harness 插件调用），或只换模型（网页环境面板）。返回的状态不带口令。"""
            cfg = state["cfg"]
            cfg["llm"] = llm.normalize_settings(body, cfg.get("llm"))
            save_config(cfg)
            return self._json(llm.status(cfg))

        def _gallery(self, qs: dict):
            """画廊一页。筛选和搜索也在这儿做，前端只拿当前这一页，翻到底再要下一页——
            一千多条整包是 3 MB，前端一次建一千多张卡会把页面拖死。
            筛完的列表按「索引版本 + 筛选条件」缓存，同一条件翻页不重复过滤；一页几十条，序列化很便宜。
            ETag 带上分页参数，前端刷新时没变化就 304。索引和版本号在同一把锁里取，免得夹缝里刚好有新图落盘。"""
            def one(k: str, default: str = "") -> str:
                return (qs.get(k) or [default])[0]

            mode = one("filter", "all")
            q = one("q").strip().lower()
            try:
                offset = max(0, int(one("offset", "0")))
            except ValueError:
                offset = 0
            try:
                limit = min(200, max(1, int(one("limit", "60"))))
            except ValueError:
                limit = 60

            with _index_lock:
                items = gallery_items()
                key = index_version()
            cond = (key, mode, q)
            etag = ('"%s-%s-%s-%s-%d-%d"' % (key[0], key[1], mode, zlib.crc32(q.encode()), offset, limit)
                    if key else '"empty"')
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                return
            with _gallery_lock:
                cached = state.get("gallery_cache")
                if not cached or cached[0] != cond:
                    sel = items
                    if mode in ("t2i", "edit"):
                        sel = [x for x in sel if x.get("mode") == mode]
                    elif mode == "alpha":
                        sel = [x for x in sel if x.get("alpha") is True]
                    elif mode in ("fav", "private"):
                        sel = [x for x in sel if x.get(mode)]
                    if q:
                        sel = [x for x in sel
                               if q in str(x.get("prompt", "")).lower() or str(x.get("seed")) == q]
                    cached = (cond, sel)
                    state["gallery_cache"] = cached
            sel = cached[1]
            body = json.dumps({"items": sel[offset:offset + limit], "total": len(sel),
                               "offset": offset, "limit": limit}, ensure_ascii=False).encode("utf-8")
            extra = {"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
            if "gzip" in (self.headers.get("Accept-Encoding") or ""):
                extra["Content-Encoding"] = "gzip"
                body = gzip.compress(body, 4)
            return self._send(200, body, extra=extra)

        def _thumb(self, qs: dict):
            """缩略图：成品 ?id=<记录 id>，参考图 ?up=<uploads 里的文件名>。
            有缓存直接发文件；没有就现做一张（见 make_thumb）；实在做不出来退回原图。"""
            cfg = state["cfg"]
            jid = (qs.get("id") or [""])[0]
            up = (qs.get("up") or [""])[0]
            if jid:
                p = thumb_path("out", self._safe_name(jid))
                if not p.is_file():
                    rec = next((x for x in load_index() if x.get("id") == jid), None)
                    if not rec:
                        return self._err("不存在", 404)
                    local = OUT_DIR / self._safe_name(rec.get("file", ""))
                    p = make_thumb(cfg, "out", jid, rec.get("comfy"), local) or local
                return self._file(p, cache=True)
            if up:
                name = self._safe_name(up)
                local = UPLOAD_DIR / name
                p = make_thumb(cfg, "up", name, {"filename": f"qiw_{name}", "type": "input"}, local) or local
                return self._file(p, cache=True)
            return self._err("要带 id 或 up 参数")

    return Handler


def serve(port: int | None = None, open_browser: bool = True) -> None:
    cfg = load_config()
    if port:
        cfg["port"] = int(port)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    THUMB_DIR.mkdir(parents=True, exist_ok=True)
    state = {"cfg": cfg}
    worker = Worker(state)
    threading.Thread(target=backfill_alpha, daemon=True, name="qiw-alpha").start()
    threading.Thread(target=backfill_thumbs, args=(state, worker), daemon=True, name="qiw-thumbs").start()
    bind = str(cfg.get("bind") or "127.0.0.1")
    httpd = ThreadingHTTPServer((bind, int(cfg["port"])), make_handler(state, worker))
    httpd.daemon_threads = True
    who = ("仅限 " + "、".join(str(x) for x in cfg["allow_from"])) if cfg.get("allow_from") \
        else ("无白名单，本网段谁都能进" if bind not in LOOPBACK else "仅本机")
    url = f"http://{'127.0.0.1' if bind in ('0.0.0.0', '::') else bind}:{cfg['port']}"
    print(f"Qwen Image 2.1 · 图像工坊  {url}  （监听 {bind}，{who}）")
    print(f"ComfyUI: {cfg['comfyui_url']}   模型: {cfg['models']}")
    try:
        RUNNING_PATH.write_text(json.dumps({"pid": os.getpid(), "port": int(cfg["port"])}), encoding="utf-8")
    except OSError:
        pass
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")


if __name__ == "__main__":
    serve(open_browser="--no-browser" not in sys.argv)
