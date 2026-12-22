"""等一单 ComfyUI 跑完 —— 「生成」页和「导演」页共用的那段。

抽出来的原因：等待逻辑并不简单（ws 拿细粒度进度、history 定权威结果、
网络抖动要忍、加载 34GB 权重时的长时间静默不能判死），两处各写一份迟早跑偏。

宿主类要自带这几样：lock、stage、step、max_step、node、_stop、log()。
可选 `_soft`：为真时 wait() 不打断当前任务，只等它自己跑完（软停）。
"""
from __future__ import annotations

import json
import re
import time

import comfy_api

SAMPLER_NODE = "24"          # workflow.py 里 SamplerCustomAdvanced 固定的节点号
_STAGE_NAMES = {"24": "采样中", "25": "解码画面", "26": "解码声音",
                "27": "合成音画", "28": "写出视频", "1": "加载主模型",
                "2": "加载文本编码器", "3": "加载画面 VAE", "4": "加载声音 VAE",
                "10": "编码提示词", "60": "读上段 latent", "61": "钉住上段末尾",
                "62": "切掉接力头", "63": "存本段 latent"}


def stage_of(node_id: str) -> str:
    return _STAGE_NAMES.get(str(node_id), f"执行节点 {node_id}")


_ERR_HINTS = [
    (r"sageattention|sage_attention",
     "SageAttention 没装或与当前环境不兼容 —— 把生成参数里的「SageAttention 加速」关掉再试。"),
    (r"out of memory|CUDA out of memory|allocat",
     "显存不够。降到「标准（快）」画质、缩短时长、或换剪枝档主模型再试。"),
    (r"value not in list|not in \(",
     "选中的模型文件在 ComfyUI 里不存在 —— 去「环境自检」页看看模型是不是放错目录了。"),
    (r"MotionContext|h3_context",
     "片段接力出错。确认 ComfyUI 装了 ComfyUI-H3-Motion-Context 插件；"
     "若是读不到上一段的 latent，把那一段重跑一遍再接。"),
    (r"minimax", "MiniMax H3 节点报错，先在「环境自检」页确认 ComfyUI 版本与模型档位。"),
]


def explain_error(status: dict) -> str:
    raw = json.dumps(status.get("messages", status), ensure_ascii=False)
    detail = raw[:1200]
    for pat, hint in _ERR_HINTS:
        if re.search(pat, raw, re.I):
            return f"{detail}\n\n👉 {hint}"
    return detail


class ProgressMixin:
    """把「提交之后到拿到产物之间」的等待与进度解析包起来。"""

    def wait(self, client, ws, prompt_id: str, timeout: float = 7200) -> dict:
        """等任务结束。ws 拿细粒度进度，history 定权威结果。

        任务已经提交到 ComfyUI 了，本地的网络抖动不该把它判死：查不到状态就
        接着重试，只有 ComfyUI 明确报错、超时、或用户中断才结束。
        """
        deadline = time.monotonic() + timeout
        last_poll, poll_fails, warned, lost = 0.0, 0, False, 0
        try:
            while time.monotonic() < deadline:
                # 软停（_soft）只是"别再往下派活了"，不该把已经算了十几二十
                # 分钟的这一段扔掉——让它跑完，由外层循环在下一段开头退出。
                # 硬停才是真打断。getattr 兼容没有 _soft 的宿主（生成页的 Job）。
                if self._stop and not getattr(self, "_soft", False):
                    client.interrupt()
                    raise RuntimeError("已被用户中断。")
                if ws is not None:
                    try:
                        msg = ws.recv()
                    except TimeoutError:
                        msg = None          # 加载权重时长时间没消息，正常
                    except Exception as e:  # noqa: BLE001  通道断了就纯轮询
                        ws, msg = None, None
                        self.log(f"实时进度通道断开（{e}），改用轮询，任务不受影响。")
                    if msg:
                        self.on_ws(msg, prompt_id)
                else:
                    time.sleep(2)
                # 每 3 秒查一次 history：ws 消息可能丢，history 才是权威结果
                if time.monotonic() - last_poll > 3:
                    last_poll = time.monotonic()
                    try:
                        hist = client.history(prompt_id)
                        poll_fails = 0
                        if warned:
                            warned = False
                            self.log("与 ComfyUI 的连接已恢复。")
                    except comfy_api.ComfyError as e:
                        poll_fails += 1
                        if poll_fails >= 10 and not warned:
                            warned = True
                            self.log(f"暂时查不到任务状态（{e}），还在重试 —— "
                                     f"ComfyUI 加载大模型时会短暂无响应，属正常。")
                        continue
                    status = hist.get("status", {}) if hist else {}
                    if status.get("status_str") == "error":
                        raise RuntimeError(
                            "ComfyUI 执行出错：" + explain_error(status))
                    if hist.get("outputs"):
                        return hist["outputs"]
                    # ComfyUI 中途重启过（2026-10-20 超分把 WSL 内存撑爆、被 OOM 杀掉后
                    # systemd 拉起新进程）：新进程的 history 和队列里都没有这一单，
                    # 不查就会一直空等到超时。连续两次「history 空 + 队列里也没有」
                    # 才判丢——避开刚跑完、两次请求之间 history 才写进去的空档。
                    if not hist and client.in_queue(prompt_id) is False:
                        lost += 1
                        if lost >= 2:
                            raise RuntimeError(
                                "ComfyUI 里已经找不到这个任务——多半是 ComfyUI 中途重启了"
                                "（常见原因：内存不足被系统杀掉）。这一段作废，请重新提交。")
                    else:
                        lost = 0
            client.interrupt()
            raise RuntimeError(f"生成超时（超过 {int(timeout / 60)} 分钟），已中断。")
        finally:
            if ws is not None:
                ws.close()

    def on_ws(self, msg: dict, prompt_id: str):
        t, d = msg.get("type"), msg.get("data") or {}
        if d.get("prompt_id") and d["prompt_id"] != prompt_id:
            return
        if t == "execution_start":
            with self.lock:
                self.stage = "执行中"
        elif t == "executing" and d.get("node"):
            with self.lock:
                self.node = str(d["node"])
                self.stage = stage_of(self.node)
        elif t == "progress":
            self.on_progress(str(d.get("node") or ""), d.get("value"), d.get("max"))
        elif t == "progress_state":
            for nid, st in (d.get("nodes") or {}).items():
                if st.get("state") == "running":
                    self.on_progress(str(st.get("display_node_id") or nid),
                                     st.get("value"), st.get("max"))
        elif t == "execution_error":
            raise RuntimeError("ComfyUI 执行出错：" + explain_error(
                {"messages": [["execution_error", d]]}))

    def on_progress(self, node: str, value, maximum):
        """只有采样节点的进度值得进进度条。

        别的节点也会发 progress（多半是 0/1），照单全收会把 25 步的进度条
        瞬间改成 0/1，看着像卡住了。
        """
        with self.lock:
            if node:
                self.node = node
                self.stage = stage_of(node)
            if node == SAMPLER_NODE:
                self.step = int(value or 0)
                if maximum:
                    self.max_step = int(maximum)
