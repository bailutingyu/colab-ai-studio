# Mac ↔ 算力机 桥：局域网直连优先 + SSH 隧道兜底 + 网关 HTTP 客户端 + 一键部署。
# 两条路，ensure() 自动挑：
#   1. 直连 http://<gateway_direct>:8321——网关 gateway_host 设成 0.0.0.0 时可用。
#      同一局域网内最省事：没有 ssh 进程要守，Mac 睡醒也不用重连。
#   2. 隧道 ssh -N -L 18321:127.0.0.1:8321 <alias>——不在同一网段（在外面）时的
#      退路，也是网关仍绑回环时的唯一走法。别名按顺序试，哪个通用哪个。
import json
import os
import subprocess
import threading
import time
import urllib.request
import urllib.error

ROOT = os.path.dirname(os.path.abspath(__file__))


class GatewayError(Exception):
    pass


class Bridge:
    def __init__(self, cfg):
        self.aliases = cfg["windows"]["aliases"]
        self.gport = cfg["windows"]["gateway_port"]
        self.lport = cfg["windows"]["tunnel_local_port"]
        direct = (cfg["windows"].get("gateway_direct") or "").strip()
        self.direct = direct
        self.direct_base = "http://%s:%d" % (direct, self.gport) if direct else ""
        self.tunnel_base = "http://127.0.0.1:%d" % self.lport
        self.base = self.tunnel_base
        self.mode = ""            # "direct" / "tunnel"，ensure() 定
        self.proc = None          # ssh 隧道进程
        self.alias = None         # 当前用的别名
        self.last_error = ""
        self.lock = threading.Lock()
        self.deploy = {"running": False, "ok": None, "log": ""}

    # ---------- HTTP ----------

    def call(self, path, payload=None, timeout=15, raw_body=None):
        """请求网关；raw_body 用于上传音频字节。"""
        url = self.base + path
        if raw_body is not None:
            req = urllib.request.Request(url, data=raw_body,
                                         headers={"Content-Type": "application/octet-stream"})
        elif payload is not None:
            req = urllib.request.Request(
                url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"})
        else:
            req = urllib.request.Request(url)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8"))
            except Exception:
                detail = {"error": "HTTP %d" % e.code}
            raise GatewayError(detail.get("error") or str(detail)) from None

    def fetch_bytes(self, path, timeout=120):
        with urllib.request.urlopen(self.base + path, timeout=timeout) as r:
            return r.read()

    def ping(self, timeout=4):
        try:
            return bool(self.call("/api/ping", timeout=timeout).get("ok"))
        except Exception:
            return False

    def _ping_base(self, base, timeout=2):
        """探一条候选线路，不动 self.base。"""
        try:
            with urllib.request.urlopen(base + "/api/ping", timeout=timeout) as r:
                return bool(json.loads(r.read().decode("utf-8")).get("ok"))
        except Exception:
            return False

    # ---------- 隧道 ----------

    def _tunnel_alive(self):
        return self.proc is not None and self.proc.poll() is None

    def _start_tunnel(self, alias):
        # ControlMaster=no 是必须的：用户 ssh config 里配了 ControlMaster auto +
        # ControlPersist 4h，不禁用的话这条 -N -L 会变成 mux client——把转发挂到
        # 共享 master 名下然后自己退出，进程存活就不再等于隧道存活（踩过）。
        self._stop_tunnel()
        cmd = ["ssh", "-N", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
               "-o", "ControlMaster=no", "-o", "ControlPath=none",
               "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
               "-o", "ServerAliveCountMax=3",
               "-L", "%d:127.0.0.1:%d" % (self.lport, self.gport), alias]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
        self.alias = alias

    def _stop_tunnel(self):
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.proc = None

    def _ssh(self, alias, remote_cmd, timeout=30):
        return subprocess.run(["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                               alias, remote_cmd],
                              capture_output=True, text=True, timeout=timeout)

    def ensure(self, try_start_gateway=True):
        """确保 隧道+网关 可用；返回 True/False，失败原因在 last_error。
        判活以 ping 为准（转发可能由残留的 ssh mux master 提供，不看进程）。
        串行化：同一时刻只允许一个线程做重连逻辑。"""
        with self.lock:
            # mode 为空 ＝ 本进程还没定过线路。这时不要因为捡到一条残留的 ssh
            # 转发就将就用它——先往下探直连，那条路更快，也不怕 Mac 睡一觉
            # 醒来隧道已经死了。线路定过之后，这里就是稳态复用的快速路径。
            if self.mode and self.ping():
                self.alias = self.alias or ("局域网直连 %s" % self.direct
                                            if self.mode == "direct" else "复用已有转发")
                return True
            # 先试局域网直连：通了就不用 ssh，顺手把没用的隧道收掉。
            if self.direct_base and self._ping_base(self.direct_base):
                self._stop_tunnel()
                self.base, self.mode = self.direct_base, "direct"
                self.alias = "局域网直连 %s" % self.direct
                self.last_error = ""
                return True
            self.base, self.mode = self.tunnel_base, "tunnel"
            for alias in self.aliases:
                self._start_tunnel(alias)
                # 隧道起来最多等 8 秒
                for _ in range(16):
                    time.sleep(0.5)
                    if self.ping():
                        self.last_error = ""
                        return True
                    if not self._tunnel_alive():
                        break
                if not self._tunnel_alive():
                    self.last_error = "ssh 隧道 %s 建不起来" % alias
                    continue
                # 隧道通但网关没起 → 试着远程拉起计划任务
                if try_start_gateway:
                    try:
                        self._ssh(alias, "schtasks /run /tn TTSStation", timeout=20)
                    except Exception:
                        pass
                    for _ in range(20):
                        time.sleep(1)
                        if self.ping():
                            self.last_error = ""
                            return True
                self.last_error = ("%s 隧道通，但网关没响应——" "先在 Web UI 点「部署网关」或跑 windows/deploy.sh") % alias
                return False
            if not self.last_error:
                self.last_error = "局域网直连和 ssh 别名都连不上算力机"
            return False

    def reselect(self):
        """忘掉当前线路，下次 ensure 重新协商。用户点「重连」时用：直连断过一次
        （比如被白名单挡住）会退到隧道，之后即使直连恢复了也不会自己切回来——
        稳态复用是故意的，但得留个手动升级回直连的口子。"""
        with self.lock:
            self.mode = ""
            self.alias = None
        return self.ensure()

    def status(self):
        gw = self.ping(timeout=2)
        return {"tunnel": gw or self._tunnel_alive(), "alias": self.alias,
                "gateway": gw, "mode": self.mode,
                "error": "" if gw else self.last_error}

    # ---------- 部署 ----------

    def run_deploy(self):
        if self.deploy["running"]:
            return False
        self.deploy = {"running": True, "ok": None, "log": ""}

        def work():
            try:
                p = subprocess.Popen(["bash", os.path.join(ROOT, "windows", "deploy.sh")],
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                     text=True)
                for line in p.stdout:
                    self.deploy["log"] += line
                p.wait()
                self.deploy["ok"] = (p.returncode == 0)
            except Exception as e:
                self.deploy["log"] += "\n部署异常: %s" % e
                self.deploy["ok"] = False
            finally:
                self.deploy["running"] = False

        threading.Thread(target=work, daemon=True).start()
        return True
