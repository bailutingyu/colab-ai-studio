#!/usr/bin/env python3
"""在线热更新统一网关 / 门户（只重启 studio_gateway_v2.py，不碰 ComfyUI、各引擎后端和 cloudflared 隧道）。

用法（本地）：
    colab upload -s g4-studio scripts/studio_gateway.py /content/studio_gateway_v2.py
    colab upload -s g4-studio scripts/studio_extras.py  /content/studio_extras.py   # 可选，改过 extras 时
    colab exec   -s g4-studio -f scripts/studio_gateway_hotswap.py

做法：沿用线上网关进程原有的环境变量（账号密码、端口、API Key 等）重启；
新版 15 秒内没起来就自动回滚到旧版并重新拉起。
"""
import base64
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

WORK = Path("/content/studio_workspace")
NEW_GW = Path("/content/studio_gateway_v2.py")
NEW_EXTRAS = Path("/content/studio_extras.py")
DST_GW = WORK / "studio_gateway_v2.py"
DST_EXTRAS = WORK / "studio_extras.py"
PATTERN = "studio_gateway_v2.py"


def running_pids() -> list[str]:
    r = subprocess.run(["pgrep", "-f", PATTERN], capture_output=True, text=True)
    return [p for p in r.stdout.split() if p.strip()]


def read_env(pid: str) -> dict | None:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes().decode("utf-8", errors="replace")
        return dict(kv.split("=", 1) for kv in raw.split("\0") if "=" in kv)
    except Exception:
        return None


def start(env: dict) -> subprocess.Popen:
    lf = open(WORK / "gateway_v2.log", "a", encoding="utf-8")
    lf.write(f"\n===== hot swap {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
    lf.flush()
    return subprocess.Popen(
        ["python3", "-u", str(DST_GW)], env=env, stdin=subprocess.DEVNULL,
        stdout=lf, stderr=subprocess.STDOUT, start_new_session=True,
    )


def healthy(env: dict, timeout: float = 15.0) -> bool:
    port = env.get("STUDIO_LISTEN_PORT", "18899")
    user, pw = env.get("STUDIO_AUTH_USER", "admin"), env.get("STUDIO_AUTH_PASS", "")
    if not pw:
        raise SystemExit("缺少 STUDIO_AUTH_PASS 环境变量，拒绝以空口令重启网关")
    auth = {"Authorization": "Basic " + base64.b64encode(f"{user}:{pw}".encode()).decode()}
    deadline = time.time() + timeout
    while time.time() < deadline:
        time.sleep(0.5)
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{port}/studio/api/status", headers=auth)
            with urllib.request.urlopen(req, timeout=4) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
    return False


def stop_all() -> None:
    subprocess.run(["pkill", "-f", PATTERN], capture_output=True)
    for _ in range(20):
        if not running_pids():
            return
        time.sleep(0.2)
    subprocess.run(["pkill", "-9", "-f", PATTERN], capture_output=True)
    time.sleep(0.5)


def main() -> None:
    if not NEW_GW.exists():
        raise SystemExit(f"找不到 {NEW_GW}，请先 colab upload 新版 studio_gateway.py")
    pids = running_pids()
    env = next((e for e in (read_env(p) for p in pids) if e), None)
    if env is None:
        raise SystemExit("没有找到正在运行的网关进程，无法沿用原环境变量；请改用 ./studio.sh 完整部署")
    print(f"[hotswap] 当前网关 pid={','.join(pids)}，端口 {env.get('STUDIO_LISTEN_PORT', '18899')}")

    subprocess.run([sys.executable, "-m", "py_compile", str(NEW_GW)], check=True)
    backup = WORK / "studio_gateway_v2.prev.py"
    shutil.copy2(DST_GW, backup)
    extras_backup = None
    if NEW_EXTRAS.exists() and DST_EXTRAS.exists() and NEW_EXTRAS.read_bytes() != DST_EXTRAS.read_bytes():
        extras_backup = WORK / "studio_extras.prev.py"
        shutil.copy2(DST_EXTRAS, extras_backup)
        shutil.copy2(NEW_EXTRAS, DST_EXTRAS)
        print("[hotswap] 同步更新 studio_extras.py")
    shutil.copy2(NEW_GW, DST_GW)

    t0 = time.time()
    stop_all()
    p = start(env)
    if healthy(env):
        print(f"[hotswap] 新网关已上线 pid={p.pid}，中断约 {time.time() - t0:.1f}s")
        return

    print("[hotswap] 新网关 15 秒内没有响应，回滚旧版…")
    stop_all()
    shutil.copy2(backup, DST_GW)
    if extras_backup:
        shutil.copy2(extras_backup, DST_EXTRAS)
    p = start(env)
    ok = healthy(env)
    print(f"[hotswap] 回滚{'成功' if ok else '后仍不可用'} pid={p.pid}；请查看 {WORK / 'gateway_v2.log'}")
    raise SystemExit(1)


main()
