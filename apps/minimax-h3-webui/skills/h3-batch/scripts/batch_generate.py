#!/usr/bin/env python3
"""按队列文件批量出片：逐条调工作台 HTTP API，断点续跑、僵死看门狗、逐条记耗时。

    python3 batch_generate.py queue.json                      # 跑（已出的跳过）
    python3 batch_generate.py queue.json --url http://IP:8899 # 工作台在别的机器
    python3 batch_generate.py queue.json --dry                # 只校验队列和素材，不出片
    python3 batch_generate.py queue.json --on-stall "ssh gpu 'systemctl restart comfyui'"

队列文件（JSON）：

    {
      "project": "猫咪小剧场",                       // 工作台里的项目名，不存在会自动建
      "out": "成片",                                 // 下载到哪（相对队列文件），默认 <队列名>_out
      "defaults": {"mode": "t2v", "aspect": "9:16", "quality": "high",
                   "seconds": 15, "turbo": true, "sparse": true},
      "items": [
        {"name": "01_偷鱼", "prompt": "…"},
        {"name": "02_被抓", "mode": "i2v", "first_frame": "frames/02.png", "prompt": "…"},
        {"name": "03_道歉", "guide_audio": "voice/03.wav", "prompt": "…"}
      ]
    }

每条可写工作台 /api/generate 认的任何参数（见 workflow.normalize）。其中这几个写本地路径，
脚本会先上传：first_frame / last_frame / guide_audio / ref_images[] / ref_audios[]。

只依赖标准库。状态存在队列旁边的 <队列名>.state.json：删掉某条的记录就会重跑那一条。
"""
from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

POLL_SECS = 5
# 第一条还没有耗时基准时的僵死判定线。高清 15 秒 Pika 6 步正常约 5 分钟，
# 全量 25 步约 10 分钟；给到 25 分钟，过了还不出就当卡死。
FIRST_STALL_SECS = 25 * 60
# 有基准后：超过已完成条目中位耗时的这个倍数就判卡死（实测 GPU 通道劣化时先变慢一倍多再卡死）
STALL_FACTOR = 2.0
UPLOAD_KINDS = {"first_frame": "image", "last_frame": "image", "guide_audio": "audio"}
UPLOAD_LISTS = {"ref_images": "image", "ref_audios": "audio"}


def log(msg: str) -> None:
    print(time.strftime("[%H:%M:%S] ") + msg, flush=True)


class Workbench:
    def __init__(self, base: str):
        self.base = base.rstrip("/")

    def call(self, method: str, path: str, body=None, raw: bytes | None = None,
             timeout: float = 60) -> dict:
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode() or "{}")
        except urllib.error.HTTPError as e:
            try:
                msg = json.loads(e.read().decode()).get("error") or ""
            except Exception:  # noqa: BLE001 — 报错体不是 JSON 就用状态码
                msg = ""
            raise RuntimeError(f"{method} {path} → HTTP {e.code} {msg}") from e

    def upload(self, path: Path, kind: str) -> str:
        q = urllib.parse.urlencode({"filename": path.name, "kind": kind})
        got = self.call("POST", f"/api/upload?{q}", raw=path.read_bytes(), timeout=600)
        return got["name"]

    def download(self, project: str, file: str, dest: Path) -> None:
        url = f"{self.base}/outputs/{urllib.parse.quote(project)}/{urllib.parse.quote(file)}"
        dest.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(url, timeout=600) as r, open(dest, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)


def load_state(path: Path) -> dict:
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def local_assets(item: dict, root: Path) -> list[tuple[str, int | None, Path, str]]:
    """列出这一条要上传的本地素材：(字段, 列表下标或 None, 路径, 类型)。"""
    out = []
    for key, kind in UPLOAD_KINDS.items():
        if item.get(key):
            out.append((key, None, (root / item[key]).expanduser(), kind))
    for key, kind in UPLOAD_LISTS.items():
        for i, v in enumerate(item.get(key) or []):
            out.append((key, i, (root / v).expanduser(), kind))
    return out


def build_params(item: dict, defaults: dict, project: str, wb: Workbench, root: Path,
                 cache: dict) -> dict:
    p = {**defaults, **{k: v for k, v in item.items() if k != "name"}, "project": project}
    for key, idx, path, kind in local_assets(item, root):
        ck = f"{path.resolve()}|{path.stat().st_mtime_ns}"
        if ck not in cache:
            log(f"  上传 {path.name} …")
            cache[ck] = wb.upload(path, kind)
        if idx is None:
            p[key] = cache[ck]
        else:
            p[key] = list(p[key])
            p[key][idx] = cache[ck]
    return p


def stall_limit(state: dict) -> float:
    done = [v["secs"] for v in state.values()
            if isinstance(v, dict) and v.get("status") == "done" and v.get("secs")]
    return FIRST_STALL_SECS if not done else max(300.0, STALL_FACTOR * statistics.median(done))


def run_one(wb: Workbench, params: dict, limit: float, on_stall: str | None) -> tuple[list[dict], float]:
    if wb.call("GET", "/api/job").get("running"):
        raise RuntimeError("工作台上已经有任务在跑（网页或别的脚本），等它跑完再开批量。")
    wb.call("POST", "/api/generate", params)
    t0 = time.monotonic()
    while True:
        time.sleep(POLL_SECS)
        job = wb.call("GET", "/api/job")
        elapsed = time.monotonic() - t0
        if not job.get("running"):
            if job.get("error"):
                raise RuntimeError(job["error"])
            return list(job.get("result") or []), elapsed
        if elapsed > limit:
            log(f"  ⏰ 已跑 {elapsed / 60:.1f} 分钟，超过僵死线 {limit / 60:.1f} 分钟，中断")
            wb.call("POST", "/api/cancel")
            if on_stall:
                log(f"  执行 --on-stall：{on_stall}")
                subprocess.run(on_stall, shell=True, check=False)
            raise RuntimeError(f"僵死（{elapsed / 60:.1f} 分钟未完成）")


def main() -> int:
    ap = argparse.ArgumentParser(description="按队列文件批量出片（MiniMax H3 工作台）")
    ap.add_argument("queue", type=Path)
    ap.add_argument("--url", default="http://127.0.0.1:8899", help="工作台地址")
    ap.add_argument("--retries", type=int, default=1, help="失败 / 僵死后重试几次（每次新随机种子）")
    ap.add_argument("--on-stall", help="判定僵死后执行的命令（比如重启 ComfyUI），执行完再重试")
    ap.add_argument("--dry", action="store_true", help="只检查队列和素材，不出片")
    args = ap.parse_args()

    qpath = args.queue.resolve()
    queue = json.loads(qpath.read_text("utf-8"))
    root = qpath.parent
    project = str(queue.get("project") or qpath.stem)
    out_dir = root / (queue.get("out") or f"{qpath.stem}_out")
    defaults = dict(queue.get("defaults") or {})
    items = list(queue.get("items") or [])
    names = [str(it.get("name") or "") for it in items]
    if not items or any(not n for n in names) or len(set(names)) != len(names):
        print("队列里每条都要有不重复的 name。", file=sys.stderr)
        return 2
    missing = [str(p) for it in items for _, _, p, _ in local_assets(it, root) if not p.is_file()]
    if missing:
        print("这些素材文件不存在：\n  " + "\n  ".join(missing), file=sys.stderr)
        return 2
    if args.dry:
        print(f"队列没问题：{len(items)} 条，项目「{project}」，下载到 {out_dir}")
        return 0

    wb = Workbench(args.url)
    current = wb.call("GET", "/api/config").get("project")
    try:
        # 建项目会顺带把工作台的「当前项目」切过去，网页上正在看别的项目的人会被打断。
        # 出片本身按 params["project"] 归档，不依赖当前项目，所以建完切回原来那个。
        wb.call("POST", "/api/project", {"action": "create", "name": project})
        if current and current != project:
            wb.call("POST", "/api/project", {"action": "switch", "name": current})
    except RuntimeError:
        pass  # 已存在

    spath = qpath.with_name(qpath.stem + ".state.json")
    state = load_state(spath)
    cache = state.setdefault("_uploads", {})
    failed = []
    for it in items:
        name = it["name"]
        rec = state.get(name) or {}
        if rec.get("status") == "done":
            continue
        for attempt in range(args.retries + 1):
            log(f"▶ {name}（第 {attempt + 1} 次）")
            try:
                params = build_params(it, defaults, project, wb, root, cache)
                save_state(spath, state)
                if attempt:
                    params.pop("seed", None)  # 重试换种子：同种子多半同样翻车
                results, secs = run_one(wb, params, stall_limit(state), args.on_stall)
                files = []
                for i, r in enumerate(results):
                    ext = Path(r["file"]).suffix or ".mp4"
                    dest = out_dir / (f"{name}{ext}" if len(results) == 1 else f"{name}_{i + 1}{ext}")
                    wb.download(project, r["file"], dest)
                    files.append(dest.name)
                state[name] = {"status": "done", "secs": round(secs, 1), "files": files,
                               "seed": results[0].get("seed") if results else None}
                save_state(spath, state)
                log(f"✅ {name} {secs:.0f} 秒 → {', '.join(files)}")
                break
            except Exception as e:  # noqa: BLE001 — 单条失败不中断整批
                state[name] = {"status": "failed", "error": str(e)[:500], "attempts": attempt + 1}
                save_state(spath, state)
                log(f"❌ {name}：{e}")
        else:
            failed.append(name)

    done = [n for n in names if (state.get(n) or {}).get("status") == "done"]
    log(f"全部结束：成功 {len(done)}/{len(items)}" + (f"，失败 {', '.join(failed)}" if failed else ""))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
