"""模型一键下载：直接落到 ComfyUI 自己的 models 目录。

ComfyUI 的 `/experiment/models` 接口会把每类模型的**绝对路径**报出来，
所以只要工作台和 ComfyUI 在同一台机器（或那个目录本机能访问到），
就能替用户把文件下到正确位置，不用他自己找目录。

ComfyUI 核心没有下载模型的接口（model_manager 只提供 GET），
所以下载这件事只能由本工具做。远程 ComfyUI 的磁盘我们写不了，
这种情况会明确报出来让用户手动下，而不是假装成功。
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

UA = {"User-Agent": "MiniMaxH3-WebUI/1.0"}
CHUNK = 1 << 20          # 1MB


class DownloadError(RuntimeError):
    pass


# ---------- 目标目录 ----------

def model_dirs(client) -> dict[str, list[str]]:
    """问 ComfyUI 要各类模型的绝对路径。{folder: [路径, ...]}"""
    try:
        data = client.get_json("/experiment/models", timeout=20)
    except Exception as e:  # noqa: BLE001
        raise DownloadError(f"拿不到 ComfyUI 的模型目录：{e}") from e
    out = {}
    for row in data or []:
        if isinstance(row, dict) and row.get("name"):
            out[row["name"]] = [str(p) for p in (row.get("folders") or [])]
    return out


def pick_writable(paths: list[str]) -> str:
    """挑一个本机存在且可写的目录。都不行就抛错。"""
    for p in paths:
        if os.path.isdir(p) and os.access(p, os.W_OK):
            return p
    for p in paths:                    # 目录不存在但父目录可写时，建出来
        parent = os.path.dirname(p.rstrip("/\\"))
        if parent and os.path.isdir(parent) and os.access(parent, os.W_OK):
            try:
                os.makedirs(p, exist_ok=True)
                return p
            except OSError:
                continue
    raise DownloadError(
        "ComfyUI 报的模型目录在这台机器上访问不到"
        + (f"（比如 {paths[0]}）" if paths else "")
        + "。多半是 ComfyUI 跑在另一台机器上——这种情况请在那台机器上下载，"
          "或者用页面给的下载命令 / 直链自己放进去。")


# ---------- 下载任务 ----------

class Download:
    """一次只下一个文件，进度给前端轮询。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.running = False
        self.file = ""
        self.dest = ""
        self.done = 0
        self.total = 0
        self.error = ""
        self.finished = False
        self.started = 0.0
        self.stage = ""          # 下完还有后处理（如 LoRA 转换）时给前端显示
        self._stop = False

    def snapshot(self) -> dict:
        with self.lock:
            pct = (self.done / self.total * 100) if self.total else 0
            speed = (self.done / (time.monotonic() - self.started)
                     if self.started and self.done else 0)
            left = ((self.total - self.done) / speed) if speed and self.total else 0
            return {
                "running": self.running, "file": self.file, "dest": self.dest,
                "done": self.done, "total": self.total, "pct": round(pct, 1),
                "speed": round(speed / 1e6, 2),          # MB/s
                "eta": int(left), "error": self.error, "finished": self.finished,
                "stage": self.stage,
            }

    def request_stop(self):
        self._stop = True

    def start(self, url: str, dest_dir: str, filename: str, after=None) -> None:
        """after(下好的文件路径) -> 最终文件路径：下完在同一线程里做的后处理（如格式转换）。"""
        with self.lock:
            if self.running:
                raise DownloadError("已经在下一个文件了，等它下完或先取消。")
            self.reset()
            self.running = True
            self.file = filename
            self.dest = str(Path(dest_dir) / filename)
            self.started = time.monotonic()
        threading.Thread(target=self._run, args=(url, dest_dir, filename, after),
                         daemon=True).start()

    def _run(self, url: str, dest_dir: str, filename: str, after=None):
        target = Path(dest_dir) / filename
        part = target.with_suffix(target.suffix + ".part")
        try:
            if after and target.exists():
                # 上回下完了、后处理却失败（如转换时磁盘满）：原始文件还在，直接重做后处理
                self._after(after, target)
                return
            # 断点续传：.part 还在就接着下
            have = part.stat().st_size if part.exists() else 0
            headers = dict(UA)
            if have:
                headers["Range"] = f"bytes={have}-"
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=60) as r:
                total = int(r.headers.get("Content-Length") or 0) + have
                with self.lock:
                    self.total, self.done = total, have
                mode = "ab" if (have and r.status == 206) else "wb"
                if mode == "wb":
                    have = 0
                    with self.lock:
                        self.done = 0
                with open(part, mode) as f:
                    while True:
                        if self._stop:
                            raise DownloadError("已取消")
                        buf = r.read(CHUNK)
                        if not buf:
                            break
                        f.write(buf)
                        with self.lock:
                            self.done += len(buf)
            # 服务端半路断连时 read() 只是返回空、不抛错，循环会静静结束。
            # 踩过：8.2 GB 只下到 30% 就被改名成正式文件、报「完成」，ComfyUI 加载才炸。
            # 所以对着 Content-Length 校验一遍，不够就留着 .part，再点一次会续传。
            got = part.stat().st_size
            if total and got < total:
                raise DownloadError(
                    f"连接中断，只下到 {got / 1e9:.2f} / {total / 1e9:.2f} GB，"
                    "已保留断点，再点一次「下载」会从这里续传。")
            part.replace(target)
            if after:
                self._after(after, target)
                return
            with self.lock:
                self.finished = True
        except DownloadError as e:
            with self.lock:
                self.error = str(e)
        except (urllib.error.URLError, OSError, ValueError) as e:
            with self.lock:
                self.error = f"{'转换' if self.stage else '下载'}失败：{e}"
        except Exception as e:  # noqa: BLE001  后处理（转换）抛的什么都得报给前端，别让线程静默死掉
            with self.lock:
                self.error = f"转换失败：{e}（原始文件已保留，再点一次「下载」会直接重做转换）"
        finally:
            with self.lock:
                self.running = False

    def _after(self, after, target: Path):
        with self.lock:
            self.stage = "转换格式中（几十秒到一两分钟）"
        final = Path(after(str(target)))
        with self.lock:
            self.dest = str(final)
            self.stage = ""
            self.finished = True


def hf_url(repo: str, path_in_repo: str) -> str:
    return f"https://huggingface.co/{repo}/resolve/main/{path_in_repo}?download=true"
