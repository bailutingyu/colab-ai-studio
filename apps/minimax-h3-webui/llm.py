"""LLM 适配层 —— 导演页拆分镜、梳理素材要用的那个「脑子」。

三条 provider，接口统一成一个 chat()，都不要 API key：

  claude_cli   调本机 `claude -p`，走已有订阅，中文长剧本理解最好，
               而且能**真的打开本地图片看**（梳理素材时给它文件路径即可）
  codex_cli    调本机 `codex exec`，走 ChatGPT 订阅；
               图片直接附在消息里（-i），同样能真看图
  harness      经 DeepSeek Harness 插件（external-harness-plugin）转给 Harness 里登录的 DeepSeek，
               插件开一个带口令的本机接口，工作台只拿到口令、碰不到账号；
               目前只传文字，梳理素材时按文件名和规格推断

不接裸 API：素材说明这一步要真看图，纯文本模型写出来的东西没法用；
而且 CLI 走的是已有订阅，不用另外配 key、也不会漏 key。

只用标准库的 subprocess。本工具其余部分照旧不联网，
而且不配 provider 也能用（分镜表可以手动填、也可以让在场的代理直接写）。
"""
from __future__ import annotations

import base64
import json
import mimetypes
import os
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

PROVIDERS = {
    "claude_cli": {
        "label": "本地 Claude Code",
        "kind": "cli",
        "bin": "claude",
        "note": "调本机 `claude -p`，不用 API key，走你现有的订阅。"
                "梳理素材时能真的打开图片看。要求命令行里能跑通 claude。",
        "model": "",          # 空＝用 claude 自己的默认模型
        "needs_key": False,
        "vision": True,
    },
    "codex_cli": {
        "label": "本地 Codex",
        "kind": "cli",
        "bin": "codex",
        "note": "调本机 `codex exec`，不用 API key，走你的 ChatGPT 订阅。"
                "梳理素材时图片直接附进消息、能真看图。要求命令行里能跑通 codex。",
        "model": "",          # 空＝用 codex 自己的默认模型
        "needs_key": False,
        "vision": True,
    },
    "harness": {
        "label": "DeepSeek（经 Harness）",
        "kind": "bridge",
        "note": "用 DeepSeek Harness 里登录的 DeepSeek 账号，不用 API key。"
                "要装 external-harness-plugin 插件、Harness 开着；地址和口令由插件自动填好"
                "（在 Harness 的 H3 面板点「AI 按钮走 DeepSeek」）。"
                "当 Harness 内有支持视觉的模型（如 DeepSeek-Flash）时，梳理素材可真看图。"
                "模型留空＝插件按任务自动挑选（文本走旗舰推理、看图走视觉模型）。",
        "model": "",
        "needs_key": False,
        "vision": False,
    },
}
DEFAULT_PROVIDER = "claude_cli"

# 拆一次长剧本可能要好几分钟，超时给宽一点
TIMEOUT = 900


class LLMError(RuntimeError):
    """provider 没配好、命令跑挂了、接口报错，都归这里，页面上直接显示。"""


def settings(cfg: dict) -> dict:
    """从 config.json 里取导演页的 LLM 配置，补齐默认值。"""
    raw = cfg.get("llm") or {}
    name = raw.get("provider") or DEFAULT_PROVIDER
    if name not in PROVIDERS:
        name = DEFAULT_PROVIDER
    spec = PROVIDERS[name]
    return {
        "provider": name,
        "model": (raw.get("model") or "").strip() or spec.get("model", ""),
        "base_url": (raw.get("base_url") or "").strip() or spec.get("base_url", ""),
        "api_key": (raw.get("api_key") or "").strip(),
    }


def status(cfg: dict) -> dict:
    """能不能用？页面拿这个亮红绿灯，顺带把原因写清楚。"""
    s = settings(cfg)
    spec = PROVIDERS[s["provider"]]
    s["vision"] = bool(spec.get("vision"))
    s["has_key"] = bool(s.pop("api_key"))      # 口令不回给网页
    if spec["kind"] == "bridge":
        return {**s, **_bridge_status(settings(cfg))}
    exe = shutil.which(spec["bin"])
    if not exe:
        return {**s, "ok": False,
                "reason": f"本机 PATH 里找不到 {spec['bin']} 命令。"
                          f"装好对应工具，或换另一个引擎。"}
    return {**s, "ok": True, "reason": f"已找到 {exe}"}


def can_see_images(cfg: dict) -> bool:
    s = settings(cfg)
    if PROVIDERS[s["provider"]]["kind"] == "bridge":
        return bool(_bridge_status(s).get("vision"))
    return bool(PROVIDERS[s["provider"]].get("vision"))


def chat(cfg: dict, system: str, user: str, images: list[str] | None = None) -> str:
    """发一轮对话，返回模型的纯文本回复。

    images 是本地图片的绝对路径。只有能看图的 provider 会真的去读它们；
    其余 provider 直接忽略（调用方应先用 can_see_images() 调整措辞）。
    失败一律抛 LLMError。
    """
    s = settings(cfg)
    if s["provider"] == "harness":
        return _chat_harness(s, system, user, images or [])
    if s["provider"] == "codex_cli":
        return _chat_codex_cli(s, system, user, images or [])
    return _chat_claude_cli(s, system, user, images or [])


# ── harness：经 Harness 插件的本机接口 ────────────────────────────────
# 页面会频繁拉 /api/director，状态探测缓存一会儿，免得每次都去问 Harness 列模型
_BRIDGE_CACHE: dict = {}
_BRIDGE_TTL = 30


def _bridge_call(s: dict, method: str, path: str, body: dict | None = None,
                 timeout: float = TIMEOUT) -> dict:
    if not s["base_url"] or not s["api_key"]:
        raise LLMError("还没连上 Harness：装 external-harness-plugin 插件，"
                       "在 Harness 的 H3 面板点「AI 按钮走 DeepSeek」。")
    data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        s["base_url"].rstrip("/") + path, data=data, method=method,
        headers={"Authorization": "Bearer " + s["api_key"],
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error") or ""
        except Exception:  # noqa: BLE001 — 报错体不是 JSON 就用状态码
            msg = ""
        raise LLMError(msg or f"Harness 接口报错 HTTP {e.code}") from e
    except (urllib.error.URLError, OSError) as e:
        raise LLMError(f"连不上 Harness（{s['base_url']}）：Harness 开着吗？"
                       f"插件装了吗？（{getattr(e, 'reason', e)}）") from e


def _bridge_status(s: dict) -> dict:
    key = (s["base_url"], s["api_key"], s["model"])
    hit = _BRIDGE_CACHE.get(key)
    ttl = _BRIDGE_TTL if (hit and hit[1].get("ok")) else 2
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        info = _bridge_call(s, "GET", "/v1/info", timeout=4)
        vis = bool(info.get("vision"))
        vtag = "（支持看图）" if vis else ""
        got = {"ok": True, "vision": vis,
               "reason": f"经 Harness 调 {info.get('provider')} / {info.get('model')}{vtag}"}
    except LLMError as e:
        got = {"ok": False, "vision": False, "reason": str(e)}
    _BRIDGE_CACHE[key] = (time.time(), got)
    return got


_MAX_BRIDGE_IMAGE_BYTES = 15 * 1024 * 1024


def _encode_bridge_images(paths: list[str]) -> list[dict]:
    out = []
    for p in paths:
        try:
            size = os.path.getsize(p)
            if size <= 0 or size > _MAX_BRIDGE_IMAGE_BYTES:
                continue
            with open(p, "rb") as f:
                raw = f.read()
        except OSError:
            continue
        mime = mimetypes.guess_type(p)[0] or "image/jpeg"
        out.append({
            "name": os.path.basename(p),
            "media_type": mime,
            "data": base64.b64encode(raw).decode("ascii"),
        })
    return out


def _chat_harness(s: dict, system: str, user: str, images: list[str] | None = None) -> str:
    body: dict = {"system": system, "user": user}
    if s["model"]:
        body["model"] = s["model"]
    if images and _bridge_status(s).get("vision"):
        encoded = _encode_bridge_images(images)
        if encoded:
            body["images"] = encoded
    got = _bridge_call(s, "POST", "/v1/chat", body)
    text = str(got.get("text") or "")
    if not text.strip():
        raise LLMError("DeepSeek 返回了空内容。")
    return text


def _chat_claude_cli(s: dict, system: str, user: str, images: list[str]) -> str:
    exe = shutil.which("claude")
    if not exe:
        raise LLMError("本机没有 claude 命令。装 Claude Code，或换成 Codex 引擎。")
    if images:
        # CLI 没有专门的传图参数，但它有 Read 工具，给绝对路径它会自己打开看
        listed = "\n".join(f"- {p}" for p in images)
        user = (f"先用 Read 工具逐张打开下面这些图片看清楚，再回答。\n{listed}\n\n{user}")

    cmd = [exe, "-p", "--output-format", "json",
           "--append-system-prompt", system]
    if s["model"]:
        cmd += ["--model", s["model"]]
    env = {**os.environ, "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
    try:
        r = subprocess.run(cmd, input=user, capture_output=True, text=True,
                           timeout=TIMEOUT, env=env)
    except subprocess.TimeoutExpired as e:
        raise LLMError(f"claude 命令超过 {TIMEOUT} 秒还没返回，剧本太长可以拆开跑。") from e
    except OSError as e:
        raise LLMError(f"起不来 claude 命令：{e}") from e
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "").strip()[-600:]
        raise LLMError(f"claude 命令报错（退出码 {r.returncode}）：{tail or '没有输出'}")

    out = (r.stdout or "").strip()
    # --output-format json 会包一层信封；万一哪天变了，退回当纯文本用
    try:
        env_obj = json.loads(out)
    except json.JSONDecodeError:
        return out
    if isinstance(env_obj, dict):
        if env_obj.get("is_error"):
            raise LLMError(f"claude 返回错误：{str(env_obj.get('result'))[:600]}")
        got = env_obj.get("result")
        if isinstance(got, str):
            return got.strip()
    return out


def _chat_codex_cli(s: dict, system: str, user: str, images: list[str]) -> str:
    """codex exec 没有独立的 system 通道，system 拼在最前面；图片用 -i 附上。

    最终回复用 -o 落到临时文件再读回来 —— stdout 混着会话日志，不好切。
    --ephemeral 不落会话文件；沙箱 workspace-write + -C 本目录，
    这样它梳理素材时可以自己跑 ffmpeg 给视频抽帧、给音频测响度。
    """
    exe = shutil.which("codex")
    if not exe:
        raise LLMError("本机没有 codex 命令。装 Codex CLI，或改用别的引擎。")
    prompt = f"{system}\n\n{user}"
    if images:
        prompt = "本条消息附带了图片，先仔细看图再回答。\n\n" + prompt

    fd, out_path = tempfile.mkstemp(prefix="h3_codex_", suffix=".txt")
    os.close(fd)
    cmd = [exe, "exec", "--skip-git-repo-check", "--ephemeral",
           "-s", "workspace-write", "--color", "never",
           "-C", os.path.dirname(os.path.abspath(__file__)),
           "-o", out_path]
    if s["model"]:
        cmd += ["-m", s["model"]]
    for p in images:
        cmd += ["-i", p]
    cmd.append("-")               # -i 是变长选项，提示词必须走 stdin，别当位置参数
    try:
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True,
                           timeout=TIMEOUT)
        try:
            with open(out_path, encoding="utf-8") as f:
                out = f.read().strip()
        except OSError:
            out = ""
    except subprocess.TimeoutExpired as e:
        raise LLMError(f"codex 命令超过 {TIMEOUT} 秒还没返回，剧本太长可以拆开跑。") from e
    except OSError as e:
        raise LLMError(f"起不来 codex 命令：{e}") from e
    finally:
        try:
            os.unlink(out_path)
        except OSError:
            pass
    if r.returncode != 0:
        tail = (r.stderr or r.stdout or "").strip()[-600:]
        raise LLMError(f"codex 命令报错（退出码 {r.returncode}）：{tail or '没有输出'}")
    if not out:
        tail = (r.stdout or "").strip()[-600:]
        raise LLMError(f"codex 没有产出最终回复。末尾输出：{tail or '（空）'}")
    return out


def extract_json(text: str) -> dict | list:
    """LLM 爱把 JSON 裹在 ```json 围栏里、前后再说两句话，这里负责挖出来。"""
    t = (text or "").strip()
    if "```" in t:
        blocks, cur, inside = [], [], False
        for line in t.splitlines():
            if line.lstrip().startswith("```"):
                if inside:
                    blocks.append("\n".join(cur))
                    cur, inside = [], False
                else:
                    inside = True
                continue
            if inside:
                cur.append(line)
        if inside and cur:
            blocks.append("\n".join(cur))
        if blocks:
            t = max(blocks, key=len).strip()

    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    for open_c, close_c in (("{", "}"), ("[", "]")):
        i, j = t.find(open_c), t.rfind(close_c)
        if i >= 0 and j > i:
            try:
                return json.loads(t[i:j + 1])
            except json.JSONDecodeError:
                continue
    raise LLMError(f"模型没有返回可解析的 JSON。它说的是：\n{text[:800]}")
