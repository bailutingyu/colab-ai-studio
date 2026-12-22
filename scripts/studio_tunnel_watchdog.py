#!/usr/bin/env python3
"""Cloudflare 隧道自愈看门狗 (studio_tunnel_watchdog.py)：
  - 模式 A（固定域名 Named Tunnel）：当设置 CLOUDFLARE_TUNNEL_TOKEN 时，常驻运行
    `cloudflared tunnel --no-autoupdate run --token <token>`，异常退出自动拉起。
  - 模式 B（Quick Tunnel 自愈）：默认自动接管当前存活的 cloudflared 进程；每 45 秒
    通过公开端点 `GET <public_url>/llms.txt` 探活，连续 3 次不可达或进程异常退出时
    自动重建隧道并原子更新 `/content/studio_live_info.json` 里的全部公网地址。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
import urllib.request
from pathlib import Path

WORK = Path("/content/studio_workspace")
CF_BIN = WORK / "cloudflared"
CF_LOG = WORK / "cloudflared.log"
INFO_FILE = Path("/content/studio_live_info.json")
LOCAL_PORT = int(os.environ.get("STUDIO_LISTEN_PORT", "18899"))
CF_TOKEN = os.environ.get("CLOUDFLARE_TUNNEL_TOKEN", "").strip()
CF_PUBLIC_URL = os.environ.get("CLOUDFLARE_PUBLIC_URL", "").strip().rstrip("/")
CHECK_INTERVAL = int(os.environ.get("TUNNEL_CHECK_INTERVAL", "45"))
URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")


def log(msg: str) -> None:
    print(f"[tunnel-wd {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def update_live_info(new_url: str, pid: int | None = None, mode: str = "quick") -> None:
    if not INFO_FILE.exists():
        return
    try:
        info = json.loads(INFO_FILE.read_text(encoding="utf-8"))
        u = new_url.rstrip("/")
        info["studio_public_url"] = u
        info["image_public_url"] = f"{u}/apps/image/"
        info["video_public_url"] = f"{u}/apps/video/"
        info["tela_public_url"] = f"{u}/apps/tela/"
        info["llm_public_url"] = f"{u}/apps/llm/"
        info["llm_api_base"] = f"{u}/apps/llm/v1"
        info["tts_public_url"] = f"{u}/apps/tts/"
        info["asr_public_url"] = f"{u}/apps/asr/"
        info["tunnel_mode"] = mode
        info["tunnel_updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        if pid:
            info.setdefault("pids", {})["cloudflared"] = pid
        tmp = INFO_FILE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(info, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(INFO_FILE)
        log(f"已更新 studio_live_info.json -> {u} (mode={mode})")
    except Exception as e:
        log(f"更新 studio_live_info.json 失败: {e}")


def current_public_url() -> str:
    if CF_PUBLIC_URL:
        return CF_PUBLIC_URL
    if INFO_FILE.exists():
        try:
            return str(json.loads(INFO_FILE.read_text(encoding="utf-8")).get("studio_public_url") or "").rstrip("/")
        except Exception:
            pass
    return ""


def probe_url(url: str) -> bool:
    if not url:
        return False
    try:
        req = urllib.request.Request(f"{url}/llms.txt", method="GET")
        with urllib.request.urlopen(req, timeout=12) as r:
            return r.status == 200
    except Exception:
        return False


def local_gateway_ok() -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{LOCAL_PORT}/llms.txt", timeout=5) as r:
            return r.status == 200
    except Exception:
        return False


def cf_running() -> bool:
    r = subprocess.run("pgrep -f 'cloudflared.*tunnel'", shell=True, capture_output=True, text=True)
    return r.returncode == 0 and bool(r.stdout.strip())


def restart_quick_tunnel() -> str | None:
    log("正在重建 Cloudflare Quick Tunnel ...")
    subprocess.run("pkill -f 'cloudflared.*tunnel' || true", shell=True)
    time.sleep(1.0)
    if not CF_BIN.exists():
        log(f"找不到 cloudflared: {CF_BIN}")
        return None
    CF_LOG.write_text("", encoding="utf-8")
    lf = open(CF_LOG, "w", encoding="utf-8")
    p = subprocess.Popen(
        [str(CF_BIN), "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{LOCAL_PORT}"],
        stdin=subprocess.DEVNULL,
        stdout=lf,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    new_url = None
    for _ in range(45):
        time.sleep(1.0)
        if p.poll() is not None:
            log(f"cloudflared 提前退出 (rc={p.returncode})")
            break
        txt = CF_LOG.read_text(encoding="utf-8", errors="replace")
        m = URL_RE.search(txt)
        if m:
            new_url = m.group(0)
            break
    lf.close()
    if new_url:
        update_live_info(new_url, pid=p.pid, mode="quick")
        log(f"✅ 新隧道已上线: {new_url} (pid={p.pid})")
        return new_url
    log("⚠️ 未捕获到新隧道 URL，下一轮继续重试")
    return None


def run_named_tunnel_loop() -> None:
    log(f"进入固定域名 Named Tunnel 守护模式 (public_url={CF_PUBLIC_URL or '由 CF Zero Trust 路由定义'})")
    if CF_PUBLIC_URL:
        update_live_info(CF_PUBLIC_URL, mode="named")
    subprocess.run("pkill -f 'cloudflared.*tunnel' || true", shell=True)
    time.sleep(0.8)
    while True:
        lf = open(CF_LOG, "a", encoding="utf-8")
        p = subprocess.Popen(
            [str(CF_BIN), "tunnel", "--no-autoupdate", "run", "--token", CF_TOKEN],
            stdin=subprocess.DEVNULL,
            stdout=lf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        if CF_PUBLIC_URL:
            update_live_info(CF_PUBLIC_URL, pid=p.pid, mode="named")
        log(f"Named Tunnel 已启动 (pid={p.pid})")
        rc = p.wait()
        lf.close()
        log(f"Named Tunnel 退出 (rc={rc})，5 秒后自动拉起...")
        time.sleep(5)


def run_quick_tunnel_loop() -> None:
    log(f"进入 Quick Tunnel 自愈守护模式 (检查间隔 {CHECK_INTERVAL}s)")
    fails = 0
    while True:
        time.sleep(CHECK_INTERVAL)
        if not local_gateway_ok():
            log("本地网关暂不可达，跳过本次隧道重启判断")
            continue
        url = current_public_url()
        alive = cf_running()
        ok = alive and probe_url(url)
        if ok:
            if fails > 0:
                log(f"隧道恢复健康: {url}")
            fails = 0
        else:
            fails += 1
            log(f"隧道探活异常 ({fails}/3, alive={alive}, url={url})")
            if not alive or fails >= 3:
                restart_quick_tunnel()
                fails = 0


if __name__ == "__main__":
    if CF_TOKEN:
        run_named_tunnel_loop()
    else:
        run_quick_tunnel_loop()
