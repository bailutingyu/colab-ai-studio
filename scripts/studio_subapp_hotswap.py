#!/usr/bin/env python3
"""在线热更新子应用页面（音频 / 后期 / LoRA / ASR 四个 Python 服务 + Tela 页面），不碰网关、隧道和其他引擎。

用法（本地）：把要更新的文件先传到暂存目录，再执行本脚本；暂存目录里有哪个就更新哪个。
    colab upload -s g4-studio scripts/studio_audio_server.py /content/_ui_stage/studio_audio_server.py
    colab upload -s g4-studio scripts/tela_studio_ui.html    /content/_ui_stage/tela_studio_ui.html
    colab exec   -s g4-studio -f scripts/studio_subapp_hotswap.py

做法：
  - Python 服务：沿用原进程的命令行、环境变量、工作目录和日志文件重启；正在跑任务的服务跳过不动；
    新版起不来（端口无响应或首页不对）就自动换回旧文件并重新拉起。
  - Tela：Node 服务每次请求都会重新读 studio_ui.html，替换文件即可，不用重启。
"""
import json
import os
import py_compile
import shutil
import signal
import subprocess
import time
import urllib.request
from pathlib import Path

STAGE = Path("/content/_ui_stage")
WORK = Path("/content/studio_workspace")
BACKUP = WORK / "ui_prev"
MARKER = 'id="toasts"'  # 新版页面都有的提示条容器

# 文件名 -> (线上路径, 端口, 忙碌检查地址)
PY_TARGETS = {
    "studio_audio_server.py": (Path("/content/studio_audio_server.py"), 8930, "/api/status"),
    "studio_post_server.py": (Path("/content/studio_post_server.py"), 8940, "/api/status"),
    "studio_lora_server.py": (Path("/content/studio_lora_server.py"), 8950, "/api/status"),
    "studio_asr_server.py": (Path("/content/studio_asr_server.py"), 9911, "/health"),
}
TELA_FILE = "tela_studio_ui.html"
TELA_DSTS = [Path("/content/tela_studio_ui.html"), Path("/content/Tela-WebUI/studio_ui.html")]
TELA_PORT = 8920


def http_get(port: int, path: str, timeout: float = 4.0) -> tuple[int, str]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=timeout) as r:
        return r.status, r.read().decode("utf-8", errors="replace")


def is_busy(port: int, path: str) -> bool:
    try:
        _, body = http_get(port, path)
        d = json.loads(body)
        job = d.get("job") or {}
        return bool(d.get("busy") or job.get("running"))
    except Exception:
        return False


def find_proc(script: Path) -> dict | None:
    r = subprocess.run(["pgrep", "-f", str(script)], capture_output=True, text=True)
    for pid in r.stdout.split():
        try:
            argv = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            argv = [a.decode() for a in argv if a]
            if str(script) not in argv:
                continue
            raw = Path(f"/proc/{pid}/environ").read_bytes().decode("utf-8", errors="replace")
            env = dict(kv.split("=", 1) for kv in raw.split("\0") if "=" in kv)
            cwd = os.readlink(f"/proc/{pid}/cwd")
            log = os.readlink(f"/proc/{pid}/fd/1")
            if not log.startswith("/"):
                log = str(WORK / (script.stem + ".log"))
            return {"pid": int(pid), "argv": argv, "env": env, "cwd": cwd, "log": log}
        except Exception:
            continue
    return None


def stop(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    for _ in range(40):
        if not Path(f"/proc/{pid}").exists():
            return
        time.sleep(0.2)
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    time.sleep(0.5)


def start(info: dict, note: str) -> subprocess.Popen:
    lf = open(info["log"], "a", encoding="utf-8")
    lf.write(f"\n===== ui hot swap ({note}) {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
    lf.flush()
    return subprocess.Popen(info["argv"], env=info["env"], cwd=info["cwd"], stdin=subprocess.DEVNULL,
                            stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)


def page_ok(port: int, need_marker: bool, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.7)
        try:
            code, body = http_get(port, "/")
            if code == 200 and (MARKER in body or not need_marker):
                return True
        except Exception:
            pass
    return False


def dump_asr_history(port: int) -> str:
    """ASR 的转写记录只在内存里，重启前把完整记录导出成 JSON 备份。"""
    _, body = http_get(port, "/api/history", timeout=10)
    items = json.loads(body).get("items") or []
    full = []
    for it in items:
        try:
            _, b = http_get(port, "/api/history/" + urllib.request.quote(str(it.get("id", ""))), timeout=10)
            full.append(json.loads(b))
        except Exception:
            full.append(it)
    out = WORK / f"asr_history_backup_{time.strftime('%Y%m%d_%H%M%S')}.json"
    out.write_text(json.dumps(full, ensure_ascii=False, indent=1), encoding="utf-8")
    return f"{len(full)} 条 -> {out}"


def swap_py(name: str) -> str:
    dst, port, busy_path = PY_TARGETS[name]
    new = STAGE / name
    py_compile.compile(str(new), doraise=True)
    if is_busy(port, busy_path):
        return f"{name}: 正在跑任务，跳过（等任务结束再执行一次即可）"
    info = find_proc(dst)
    if info is None:
        return f"{name}: 没找到正在运行的进程，跳过（请用 ./studio.sh 拉起）"
    if name == "studio_asr_server.py":
        try:
            print("[ui-hotswap] ASR 转写记录已备份：" + dump_asr_history(port), flush=True)
        except Exception as e:  # noqa: BLE001
            return f"{name}: 转写记录备份失败（{e}），为免丢数据跳过 ASR"
    BACKUP.mkdir(parents=True, exist_ok=True)
    prev = BACKUP / name
    shutil.copy2(dst, prev)
    shutil.copy2(new, dst)
    t0 = time.time()
    stop(info["pid"])
    p = start(info, "new")
    if page_ok(port, True, 60):
        new.unlink()
        return f"{name}: 已上线 pid={p.pid}，端口 {port} 中断约 {time.time() - t0:.1f}s"
    stop(p.pid)
    shutil.copy2(prev, dst)
    p = start(info, "rollback")
    ok = page_ok(port, False, 60)
    return f"{name}: 新版没起来，已回滚{'成功' if ok else '但仍无响应'} pid={p.pid}；查看 {info['log']}"


def swap_tela() -> str:
    new = STAGE / TELA_FILE
    BACKUP.mkdir(parents=True, exist_ok=True)
    for dst in TELA_DSTS:
        if dst.exists():
            shutil.copy2(dst, BACKUP / (dst.parent.name + "__" + dst.name))
        shutil.copy2(new, dst)
    if page_ok(TELA_PORT, True, 10):
        new.unlink()
        return f"{TELA_FILE}: 已替换（Tela 服务不用重启）"
    return f"{TELA_FILE}: 已替换，但 {TELA_PORT} 首页没读到新版标记，请检查 Tela-WebUI/server.mjs"


def main() -> None:
    if not STAGE.exists():
        raise SystemExit(f"暂存目录 {STAGE} 不存在，先 colab upload 要更新的文件")
    staged = sorted(p.name for p in STAGE.iterdir() if p.is_file())
    if not staged:
        raise SystemExit(f"{STAGE} 是空的，没有要更新的文件")
    print("[ui-hotswap] 待更新：" + "、".join(staged))
    failed = False
    for name in staged:
        try:
            if name in PY_TARGETS:
                msg = swap_py(name)
            elif name == TELA_FILE:
                msg = swap_tela()
            else:
                msg = f"{name}: 不认识的文件，跳过"
        except Exception as e:  # noqa: BLE001
            msg = f"{name}: 出错 {type(e).__name__}: {e}"
        failed = failed or ("回滚" in msg or "出错" in msg)
        print("[ui-hotswap] " + msg, flush=True)
    if failed:
        raise SystemExit(1)


main()
