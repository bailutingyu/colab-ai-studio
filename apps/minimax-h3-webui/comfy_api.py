"""ComfyUI 客户端：只用 Python 标准库，不装任何第三方包。

包含一个够用的 WebSocket 客户端（约 80 行），用来实时拿采样进度；
连不上 ws 时自动降级成轮询 /history，功能不受影响、只是进度条粗一点。
"""
from __future__ import annotations

import base64
import http.client
import json
import os
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request

UA = {"User-Agent": "MiniMaxH3-WebUI/1.0"}


# 提交前补传输入文件用：name -> 本地原件 Path（或 None）。由 server.py 启动时设置。
# 参考图 / 素材只在上传那一刻传进 ComfyUI 的 input/，之后的任务只按文件名引用；
# input/ 被清理过（2026-11-26 清过一次）的话，老素材再用就会「找不到文件」，
# 所以 submit() 先检查 Load* 节点引用的文件，缺了就从本地找原件补传。
INPUT_RESOLVER = None
_LOAD_KEYS = ("image", "file", "video", "audio")


class ComfyError(RuntimeError):
    pass


# ---------- 极简 WebSocket 客户端 ----------


class WSClient:
    """只实现客户端读取所需的最小子集：握手、解帧、回 pong。"""

    def __init__(self, base_url: str, client_id: str, timeout: float = 2):
        u = urllib.parse.urlparse(base_url)
        host = u.hostname or "127.0.0.1"
        port = u.port or (443 if u.scheme == "https" else 80)
        path = f"{u.path.rstrip('/')}/ws?clientId={client_id}"
        sock = socket.create_connection((host, port), timeout=10)
        if u.scheme == "https":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=host)
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
        ).encode())
        self.sock = sock
        self.buf = b""
        head = self._read_until(b"\r\n\r\n")
        if b"101" not in head.split(b"\r\n", 1)[0]:
            sock.close()
            raise ComfyError(f"WebSocket 握手失败：{head[:120]!r}")
        # 握手完把超时收短：调用方靠 recv 超时来轮转循环（查任务状态、响应中断），
        # 而 H3 加载权重时几分钟没有任何消息是常态，超时不代表出错。
        sock.settimeout(timeout)
        self._msgq: list[dict] = []
        self._frag: list[bytes] = []
        self._frag_op = 0

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ComfyError("WebSocket 连接已关闭")
            self.buf += chunk
        head, self.buf = self.buf.split(marker, 1)
        return head + marker

    def _send(self, opcode: int, payload: bytes = b"") -> None:
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        n = len(payload)
        if n < 126:
            head = struct.pack("!BB", 0x80 | opcode, 0x80 | n)
        elif n < 1 << 16:
            head = struct.pack("!BBH", 0x80 | opcode, 0x80 | 126, n)
        else:
            head = struct.pack("!BBQ", 0x80 | opcode, 0x80 | 127, n)
        self.sock.sendall(head + mask + masked)

    def _take_frame(self):
        """从缓冲里取一个完整帧；数据还没到齐就返回 None，且不消费缓冲。

        必须整帧到齐才消费 —— 否则一次 recv 超时卡在帧中间，就会把已读的
        帧头丢掉，之后所有帧的边界全错。
        """
        b = self.buf
        if len(b) < 2:
            return None
        fin, opcode = b[0] & 0x80, b[0] & 0x0F
        masked, n, off = b[1] & 0x80, b[1] & 0x7F, 2
        if n == 126:
            if len(b) < 4:
                return None
            n, off = struct.unpack("!H", b[2:4])[0], 4
        elif n == 127:
            if len(b) < 10:
                return None
            n, off = struct.unpack("!Q", b[2:10])[0], 10
        mask = b""
        if masked:                              # 服务端本不该掩码，容错处理
            if len(b) < off + 4:
                return None
            mask, off = b[off:off + 4], off + 4
        if len(b) < off + n:
            return None
        data = b[off:off + n]
        if masked:
            data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
        self.buf = b[off + n:]
        return fin, opcode, data

    def _pump(self) -> None:
        """收一批字节，把其中所有完整消息解出来放进队列。超时原样抛给调用方。"""
        chunk = self.sock.recv(65536)
        if not chunk:
            raise ComfyError("WebSocket 连接已关闭")
        self.buf += chunk
        while True:
            frame = self._take_frame()
            if frame is None:
                return
            fin, opcode, data = frame
            if opcode == 0x8:
                raise ComfyError("WebSocket 被服务端关闭")
            if opcode == 0x9:                   # ping → pong
                self._send(0xA, data)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x0:                   # 分片续帧
                self._frag.append(data)
            else:
                self._frag, self._frag_op = [data], opcode
            if not fin:
                continue
            payload, self._frag = b"".join(self._frag), []
            if self._frag_op != 0x1:            # 二进制帧是预览图，用不上
                continue
            try:
                self._msgq.append(json.loads(payload.decode("utf-8", "replace")))
            except ValueError:
                pass

    def recv(self) -> dict | None:
        """取一条 JSON 消息。没有消息时阻塞到 socket 超时（抛 TimeoutError）。"""
        while not self._msgq:
            self._pump()
        return self._msgq.pop(0)

    def close(self) -> None:
        try:
            self._send(0x8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ---------- HTTP 客户端 ----------


class ComfyClient:
    def __init__(self, base_url: str, client_id: str = ""):
        self.base_url = (base_url or "http://127.0.0.1:8188").rstrip("/")
        self.client_id = client_id or base64.urlsafe_b64encode(
            os.urandom(12)).decode().rstrip("=")
        self._obj_cache: tuple[float, dict] | None = None

    # -- 基础请求 --

    def _url(self, path: str) -> str:
        return f"{self.base_url}{path if path.startswith('/') else '/' + path}"

    def _open(self, req: urllib.request.Request, timeout: float):
        try:
            return urllib.request.urlopen(req, timeout=timeout)
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace")[:1500]
            raise ComfyError(f"ComfyUI 返回 HTTP {e.code}：{body}") from None
        except urllib.error.URLError as e:
            raise ComfyError(f"连不上 {self.base_url}（{e.reason}）") from None
        except TimeoutError:
            raise ComfyError(f"请求 {self.base_url} 超时") from None
        # ComfyUI 加载 20GB+ 权重时 HTTP 线程会长时间没响应，SSH 隧道 / 反代
        # 也可能直接掐掉空闲连接 —— 这些都是暂时性的，统一收敛成 ComfyError，
        # 由调用方决定是重试还是放弃，绝不能让轮询里的一次抖动毁掉整个任务。
        except (http.client.HTTPException, ConnectionError, OSError) as e:
            raise ComfyError(f"与 {self.base_url} 的连接中断（{type(e).__name__}: {e}）") from None

    def get_json(self, path: str, timeout: float = 30):
        req = urllib.request.Request(self._url(path), headers=UA)
        with self._open(req, timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))

    def post_json(self, path: str, payload: dict, timeout: float = 60):
        data = json.dumps(payload).encode()
        req = urllib.request.Request(
            self._url(path), data=data,
            headers={**UA, "Content-Type": "application/json"})
        with self._open(req, timeout) as r:
            body = r.read().decode("utf-8", "replace")
        return json.loads(body) if body.strip() else {}

    # -- 环境信息 --

    def object_info(self, ttl: float = 30) -> dict:
        """全量节点表（约 2MB），带短缓存，自检和工作流查看都用它。"""
        now = time.monotonic()
        if self._obj_cache and now - self._obj_cache[0] < ttl:
            return self._obj_cache[1]
        data = self.get_json("/object_info", timeout=180)
        self._obj_cache = (now, data)
        return data

    def list_models(self, folder: str) -> list[str]:
        """列出某个 models 子目录下的文件。老版本 ComfyUI 走 /experiment 前缀。"""
        for path in (f"/models/{folder}", f"/experiment/models/{folder}"):
            try:
                data = self.get_json(path, timeout=30)
            except ComfyError:
                continue
            out = []
            for x in data:
                if isinstance(x, str):
                    out.append(x)
                elif isinstance(x, dict) and x.get("name"):
                    out.append(str(x["name"]))
            return out
        return []

    # -- 素材上传 --

    def upload(self, filename: str, blob: bytes, subfolder: str = "") -> str:
        """走 /upload/image —— 这是 ComfyUI 的通用输入上传口，图/视频/音频都收。"""
        boundary = "----h3webui" + base64.urlsafe_b64encode(os.urandom(9)).decode()
        ctype = {
            ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
            ".webp": "image/webp", ".mp4": "video/mp4", ".mov": "video/quicktime",
            ".webm": "video/webm", ".wav": "audio/wav", ".mp3": "audio/mpeg",
            ".m4a": "audio/mp4", ".flac": "audio/flac",
        }.get(os.path.splitext(filename)[1].lower(), "application/octet-stream")

        parts = [
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n".encode(),
        ]
        if subfolder:
            parts.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"subfolder\"\r\n\r\n{subfolder}\r\n".encode())
        parts += [
            (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; "
             f"filename=\"{filename}\"\r\nContent-Type: {ctype}\r\n\r\n").encode(),
            blob, b"\r\n", f"--{boundary}--\r\n".encode(),
        ]
        body = b"".join(parts)
        req = urllib.request.Request(
            self._url("/upload/image"), data=body,
            headers={**UA, "Content-Type": f"multipart/form-data; boundary={boundary}"})
        with self._open(req, 900) as r:
            info = json.loads(r.read().decode("utf-8", "replace"))
        name = info.get("name", filename)
        return f"{info['subfolder']}/{name}" if info.get("subfolder") else name

    # -- 任务 --

    def input_exists(self, name: str) -> bool:
        """input/ 里有没有这个文件。HEAD /view，只认 404 为没有；别的错误都当有，交给 /prompt 去报。"""
        sub, _, fn = name.rpartition("/")
        q = urllib.parse.urlencode({"filename": fn, "subfolder": sub, "type": "input"})
        req = urllib.request.Request(self._url(f"/view?{q}"), headers=UA, method="HEAD")
        try:
            with urllib.request.urlopen(req, timeout=30):
                return True
        except urllib.error.HTTPError as e:
            return e.code != 404
        except Exception:  # noqa: BLE001
            return True

    def ensure_inputs(self, prompt_json: dict, resolve) -> list[str]:
        """把 Load* 节点引用、但 ComfyUI input/ 里已经没有的文件从本地补传回去。返回补传了的文件名。"""
        fixed: list[str] = []
        for node in prompt_json.values():
            if not isinstance(node, dict) or not str(node.get("class_type", "")).startswith("Load"):
                continue
            inputs = node.get("inputs") or {}
            for k in _LOAD_KEYS:
                v = inputs.get(k)
                if not isinstance(v, str) or not v or v in fixed or self.input_exists(v):
                    continue
                src = resolve(v)
                if src is None or not src.is_file():
                    continue
                sub, _, fn = v.rpartition("/")
                self.upload(fn, src.read_bytes(), sub)
                fixed.append(v)
        return fixed

    def submit(self, prompt_json: dict) -> str:
        if INPUT_RESOLVER is not None:
            try:
                self.ensure_inputs(prompt_json, INPUT_RESOLVER)
            except Exception:  # noqa: BLE001  补传失败不拦提交，缺文件交给 /prompt 报错
                pass
        out = self.post_json("/prompt", {"prompt": prompt_json,
                                         "client_id": self.client_id})
        if "prompt_id" not in out:
            raise ComfyError(f"提交失败：{json.dumps(out, ensure_ascii=False)[:800]}")
        return out["prompt_id"]

    def history(self, prompt_id: str) -> dict:
        """查任务状态。连接抖动会抛 ComfyError，由调用方决定重试还是放弃。"""
        return self.get_json(f"/history/{prompt_id}", timeout=30).get(prompt_id) or {}

    def queue_remaining(self) -> int:
        try:
            return int(self.get_json("/prompt", timeout=15)
                       .get("exec_info", {}).get("queue_remaining", 0))
        except (ComfyError, ValueError, TypeError):
            return 0

    def interrupt(self) -> None:
        """中断当前任务，并清掉还没开跑的排队项。

        只发 /interrupt 是不够的：它是**异步**的，只置一个中断标志，要等当前
        节点执行完才被检查到——超分的 VAEDecodeTiled 一跑几十分钟，这期间任务
        照占显存。若此时又提交新任务，两个任务的权重会同时压在卡上（实测
        torch 自报已分配 29.1GB / 24GB 物理显存，全程 offload，慢四倍）。
        再清一次队列，至少保证 pending 里不会越堆越多。
        """
        for path, payload in (("/interrupt", {}), ("/queue", {"clear": True})):
            try:
                self.post_json(path, payload, timeout=15)
            except ComfyError:
                pass

    def busy(self) -> bool:
        """ComfyUI 那边还有没有在跑/排队的任务。提交前自查，别和自己抢卡。"""
        try:
            q = self.get_json("/queue", timeout=10)
        except ComfyError:
            return False          # 查不到就别拦，交给后面的提交去报错
        return bool(q.get("queue_running") or q.get("queue_pending"))

    def in_queue(self, prompt_id: str) -> bool | None:
        """这一单还在不在 ComfyUI 的运行/排队列表里。查不到返回 None（不下结论）。"""
        try:
            q = self.get_json("/queue", timeout=10)
        except ComfyError:
            return None
        return any(len(item) > 1 and item[1] == prompt_id
                   for key in ("queue_running", "queue_pending")
                   for item in (q.get(key) or []))

    def ws(self) -> WSClient:
        return WSClient(self.base_url, self.client_id)

    # -- 产物 --

    def download(self, item: dict, dest_path: str) -> None:
        q = urllib.parse.urlencode({
            "filename": item.get("filename", ""),
            "subfolder": item.get("subfolder", ""),
            "type": item.get("type", "output"),
        })
        req = urllib.request.Request(self._url(f"/view?{q}"), headers=UA)
        tmp = dest_path + ".part"
        with self._open(req, 1800) as r, open(tmp, "wb") as f:
            while True:
                chunk = r.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk)
        os.replace(tmp, dest_path)


def collect_videos(outputs: dict) -> list[dict]:
    """从 history 的 outputs 里挑出视频产物。"""
    items = []
    for node_out in (outputs or {}).values():
        for val in node_out.values():
            if not isinstance(val, list):
                continue
            for x in val:
                if not isinstance(x, dict):
                    continue
                # ComfyUI 0.35 起 LoadVideo 会把**输入**文件也回报进 outputs
                # （type="input"）。不过滤的话超分会把源片当第一个产物存回画廊、
                # 真正的 2K 片反倒成了 "_2" 副本——踩过。
                if x.get("type") == "input":
                    continue
                if str(x.get("filename", "")).lower().endswith(
                        (".mp4", ".webm", ".mov", ".mkv")):
                    items.append(x)
    return items
