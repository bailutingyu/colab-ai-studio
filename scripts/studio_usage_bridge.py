#!/usr/bin/env python3
"""Colab 实时算力同步桥（运行在本地 Mac，零凭证上云）。

工作机制：
1. 仅在本地使用本机 Keychain 里的 google-colab-cli 凭据向 Google Colab 查询
   `GET /tun/m/ccu-info`（返回精确剩余算力、当前每小时消耗速率、活跃实例数）。
   Google OAuth 凭据永远不离开本机。
2. 复用线上统一工坊现有的 HTTPS + Basic Auth 通道：
   - 启动时立即推送一次实时算力到 `POST /studio/api/compute-usage`；
   - 通过长轮询 `GET /studio/api/compute-usage/poll?after_seq=<N>&timeout=45` 监听面板刷新请求；
   - 一旦用户在网页点击「刷新算力」，本桥 ~0.5s 内向 Google 实时查最新余额并推回云端；
   - 无人点击时也每 5 分钟自动同步一次，保持数据常新。
3. 自动监听 `outputs/studio_live.json`，隧道自愈换地址时无缝切换；
   自动把用户在面板上设定的「总算力额度」持久化到 `outputs/studio_usage_meta.json`，
   下次重新开机部署时自动恢复。

用法：
    python3 scripts/studio_usage_bridge.py              # 常驻运行
    python3 scripts/studio_usage_bridge.py --once       # 仅推送一次并退出
"""
from __future__ import annotations

import argparse
import base64
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

PROJECT_DIR = Path(__file__).resolve().parent.parent
OUTPUT_DIR = PROJECT_DIR / "outputs"
LIVE_INFO_PATH = OUTPUT_DIR / "studio_live.json"
META_PATH = OUTPUT_DIR / "studio_usage_meta.json"
LOCK_PATH = OUTPUT_DIR / "studio_usage_bridge.lock"

PERIODIC_PUSH_SEC = 300  # 无人点击刷新时，每 5 分钟自动同步一次
POLL_TIMEOUT_SEC = 45    # 单次长轮询挂起秒数（远小于 Cloudflare 100s 限制）

_STOP = False


def _handle_sig(signum, _frame):
    global _STOP
    _STOP = True
    _log(f"received signal {signum}, stopping...")


def _log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    print(f"[usage-bridge {ts}] {msg}", flush=True)


def _find_colab_python() -> str | None:
    colab_bin = shutil.which("colab")
    if colab_bin:
        try:
            first = Path(colab_bin).read_text(encoding="utf-8", errors="ignore").splitlines()[0]
            if first.startswith("#!"):
                cand = first[2:].strip().split()[0]
                if Path(cand).exists():
                    return cand
        except Exception:
            pass
    default_uv = Path.home() / ".local/share/uv/tools/google-colab-cli/bin/python"
    if default_uv.exists():
        return str(default_uv)
    return None


def _ensure_colab_cli_importable() -> bool:
    """若当前运行在普通 python3，尝试把 google-colab-cli 的 site-packages 注入或重用其解释器。"""
    try:
        import colab_cli  # noqa: F401
        return True
    except Exception:
        return False


def _fetch_ccu_direct() -> dict:
    """直接调用 google-colab-cli 内部 client 请求 /tun/m/ccu-info，单次耗时约 0.3-0.6s。"""
    from colab_cli.common import state  # type: ignore

    # 强制使用最新 client；若 token 刚过期失败则重置后重试一次
    last_err: Exception | None = None
    for attempt in range(2):
        try:
            client = state.client
            url = client.colab_domain.rstrip("/") + "/tun/m/ccu-info"
            raw = client._issue_request(url, schema=dict, timeout=15.0)
            if not isinstance(raw, dict) or "currentBalance" not in raw:
                raise RuntimeError(f"Unexpected ccu-info payload: {raw!r}")
            return {
                "balance": float(raw["currentBalance"]),
                "rate_hourly": float(raw.get("consumptionRateHourly", 0.0)),
                "assignments": int(raw.get("assignmentsCount", 0)),
                "eligible_gpus": list(raw.get("eligibleGpus") or []),
                "eligible_tpus": list(raw.get("eligibleTpus") or []),
                "fetched_at": time.time(),
                "source": "google-colab-live",
            }
        except (Exception, SystemExit) as e:
            if _STOP:
                raise
            last_err = e if isinstance(e, Exception) else RuntimeError(f"SystemExit({e})")
            if attempt == 0:
                try:
                    # 清除缓存的 client/creds 让下一次重新加载或刷新 token
                    for attr in ("_client", "_credentials", "client"):
                        if hasattr(state, attr):
                            try:
                                setattr(state, attr, None)
                            except Exception:
                                pass
                except Exception:
                    pass
    raise RuntimeError(f"ccu-info query failed: {last_err}")


def _fetch_ccu_via_subprocess() -> dict:
    """兜底路径：通过 colab CLI 的 Python 或 `colab usage` 抓取最新余额。"""
    colab_py = _find_colab_python()
    if colab_py:
        code = (
            "import json, time; from colab_cli.common import state; "
            "c = state.client; "
            "r = c._issue_request(c.colab_domain.rstrip('/') + '/tun/m/ccu-info', schema=dict); "
            "print(json.dumps({'balance': float(r['currentBalance']), "
            "'rate_hourly': float(r.get('consumptionRateHourly', 0.0)), "
            "'assignments': int(r.get('assignmentsCount', 0)), "
            "'eligible_gpus': list(r.get('eligibleGpus') or []), "
            "'eligible_tpus': list(r.get('eligibleTpus') or []), "
            "'fetched_at': time.time(), 'source': 'google-colab-live'}))"
        )
        proc = subprocess.run(
            [colab_py, "-c", code],
            capture_output=True, text=True, timeout=25, check=False,
        )
        if proc.returncode == 0:
            for line in reversed(proc.stdout.splitlines()):
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    return json.loads(line)
        raise RuntimeError((proc.stderr or proc.stdout).strip()[:300] or f"rc={proc.returncode}")

    proc = subprocess.run(
        ["colab", "usage"], capture_output=True, text=True, timeout=25, check=False
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout).strip()[:300] or f"rc={proc.returncode}")
    txt = proc.stdout
    m_bal = re.search(r"Current balance:\s*([0-9.]+)", txt)
    m_rate = re.search(r"Usage rate:\s*([0-9.]+)", txt)
    m_cnt = re.search(r"Active assignments:\s*(\d+)", txt)
    if not m_bal:
        raise RuntimeError(f"Cannot parse colab usage output: {txt[:200]}")
    return {
        "balance": float(m_bal.group(1)),
        "rate_hourly": float(m_rate.group(1)) if m_rate else 0.0,
        "assignments": int(m_cnt.group(1)) if m_cnt else 0,
        "eligible_gpus": [],
        "eligible_tpus": [],
        "fetched_at": time.time(),
        "source": "google-colab-cli",
    }


def fetch_ccu() -> dict:
    if _ensure_colab_cli_importable():
        try:
            return _fetch_ccu_direct()
        except Exception as e:
            _log(f"direct ccu query failed ({e}), falling back to subprocess...")
    return _fetch_ccu_via_subprocess()


def load_meta() -> dict:
    try:
        if META_PATH.exists():
            d = json.loads(META_PATH.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        pass
    return {}


def save_meta(meta: dict) -> None:
    try:
        META_PATH.parent.mkdir(parents=True, exist_ok=True)
        META_PATH.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def load_live_target(live_path: Path) -> tuple[str, str] | None:
    try:
        if not live_path.exists():
            return None
        d = json.loads(live_path.read_text(encoding="utf-8"))
        url = (d.get("studio_public_url") or "").rstrip("/")
        user = d.get("webui_auth_user") or "admin"
        pw = d.get("webui_auth_pass") or ""
        if not url or not pw:
            return None
        auth = "Basic " + base64.b64encode(f"{user}:{pw}".encode("utf-8")).decode("ascii")
        return url, auth
    except Exception:
        return None


def http_json(method: str, url: str, auth: str, payload: dict | None = None, timeout: float = 20.0) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Authorization": auth, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def push_once(base_url: str, auth: str, reason: str = "sync") -> dict:
    meta = load_meta()
    data = fetch_ccu()
    bal = float(data["balance"])
    peak = float(meta.get("peak_balance") or 0.0)
    if bal > peak:
        meta["peak_balance"] = round(bal, 2)
        save_meta(meta)

    payload = dict(data)
    payload["reason"] = reason
    if meta.get("total_cu") and float(meta["total_cu"]) > 0:
        payload["hint_total_cu"] = float(meta["total_cu"])
    if meta.get("peak_balance"):
        payload["peak_balance"] = float(meta["peak_balance"])

    res = http_json("POST", f"{base_url}/studio/api/compute-usage", auth, payload=payload, timeout=15.0)
    # 若用户在面板上修改了总算力额度，同步记回本地 meta
    srv_total = (res.get("usage") or {}).get("custom_total_cu")
    if isinstance(srv_total, (int, float)) and srv_total >= 0:
        cur_local = float(meta.get("total_cu") or 0.0)
        if abs(float(srv_total) - cur_local) > 1e-4:
            meta["total_cu"] = round(float(srv_total), 2)
            save_meta(meta)
    _log(
        f"pushed ({reason}) bal={bal:.2f} CU rate={data['rate_hourly']:.2f}/hr "
        f"assign={data['assignments']}"
    )
    return res


def run_daemon(live_path: Path) -> int:
    # 若当前不是 google-colab-cli 的 venv python，自动切到该解释器以获得 0.3s 级极速直连查询
    if not _ensure_colab_cli_importable():
        colab_py = _find_colab_python()
        if colab_py and os.path.realpath(colab_py) != os.path.realpath(sys.executable):
            os.execv(colab_py, [colab_py, str(Path(__file__).resolve()), *sys.argv[1:]])

    signal.signal(signal.SIGTERM, _handle_sig)
    signal.signal(signal.SIGINT, _handle_sig)
    if hasattr(signal, "SIGHUP"):
        signal.signal(signal.SIGHUP, signal.SIG_IGN)
    if hasattr(signal, "SIGPIPE"):
        signal.signal(signal.SIGPIPE, signal.SIG_IGN)

    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    lock_fh = open(LOCK_PATH, "w", encoding="utf-8")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        _log("another studio_usage_bridge daemon is already holding the lock, exiting")
        return 0
    lock_fh.write(f"{os.getpid()}\n")
    lock_fh.flush()

    _log(f"started (pid={os.getpid()}, live={live_path}, direct_cli={_ensure_colab_cli_importable()})")
    after_seq = 0
    boot_id = ""
    last_push_ts = 0.0
    last_url = ""
    backoff = 2.0

    while not _STOP:
        target = load_live_target(live_path)
        if not target:
            time.sleep(5.0)
            continue
        base_url, auth = target
        if base_url != last_url:
            _log(f"target studio url -> {base_url}")
            last_url = base_url
            after_seq = 0
            boot_id = ""
            last_push_ts = 0.0

        now = time.time()
        if now - last_push_ts >= PERIODIC_PUSH_SEC:
            try:
                res = push_once(base_url, auth, reason="startup" if last_push_ts == 0 else "periodic")
                last_push_ts = time.time()
                boot_id = str(res.get("boot_id") or boot_id)
                after_seq = int(res.get("refresh_seq") or 0)
                backoff = 2.0
            except BaseException as e:
                if _STOP or isinstance(e, KeyboardInterrupt):
                    break
                _log(f"push error: {e!r}")
                time.sleep(min(backoff, 15.0))
                backoff = min(backoff * 1.6, 15.0)
                continue

        # 长轮询等待面板上的「实时刷新」按钮信号
        try:
            poll_url = (
                f"{base_url}/studio/api/compute-usage/poll"
                f"?after_seq={after_seq}&timeout={POLL_TIMEOUT_SEC}&boot_id={boot_id}"
            )
            pr = http_json("GET", poll_url, auth, timeout=POLL_TIMEOUT_SEC + 15.0)
            backoff = 2.0
            srv_boot = str(pr.get("boot_id") or "")
            if srv_boot and srv_boot != boot_id:
                boot_id = srv_boot
                after_seq = 0
            srv_seq = int(pr.get("seq") or 0)
            # 若用户在云端修改了 custom_total_cu，也顺手记回本地
            if "custom_total_cu" in pr and isinstance(pr["custom_total_cu"], (int, float)):
                meta = load_meta()
                if abs(float(pr["custom_total_cu"]) - float(meta.get("total_cu") or 0.0)) > 1e-4:
                    meta["total_cu"] = round(float(pr["custom_total_cu"]), 2)
                    save_meta(meta)
            if pr.get("need_refresh") or srv_seq > after_seq:
                after_seq = srv_seq
                try:
                    push_once(base_url, auth, reason="manual-refresh")
                    last_push_ts = time.time()
                except BaseException as e:
                    if _STOP or isinstance(e, KeyboardInterrupt):
                        break
                    _log(f"manual refresh failed: {e!r}")
                    try:
                        http_json(
                            "POST",
                            f"{base_url}/studio/api/compute-usage",
                            auth,
                            payload={"error": str(e), "reason": "manual-refresh-error"},
                            timeout=10.0,
                        )
                    except Exception:
                        pass
        except urllib.error.HTTPError as e:
            if e.code in (401, 403, 404):
                _log(f"poll HTTP {e.code} (网关可能刚重启或未升级)，{backoff:.0f}s 后重试")
            else:
                _log(f"poll HTTP {e.code}: {e.reason}")
            time.sleep(min(backoff, 15.0))
            backoff = min(backoff * 1.5, 15.0)
        except BaseException as e:
            if _STOP or isinstance(e, KeyboardInterrupt):
                break
            _log(f"poll error: {e!r}")
            time.sleep(min(backoff, 15.0))
            backoff = min(backoff * 1.5, 15.0)

    _log("stopped cleanly")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Colab 实时算力同步桥")
    ap.add_argument("--live-info", default=str(LIVE_INFO_PATH), help="studio_live.json 路径")
    ap.add_argument("--once", action="store_true", help="仅查一次并推送给云端后退出")
    args = ap.parse_args()

    live_path = Path(args.live_info)
    if args.once:
        target = load_live_target(live_path)
        if not target:
            raise SystemExit(f"找不到有效的 {live_path}")
        res = push_once(target[0], target[1], reason="cli-once")
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    return run_daemon(live_path)


if __name__ == "__main__":
    raise SystemExit(main())
