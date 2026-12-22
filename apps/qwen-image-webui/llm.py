"""「AI 润色提示词」用的大模型：走 DeepSeek Harness 插件开的模型桥（external-harness-plugin）。

工坊自己不存任何模型的 API Key。插件在 Harness 里拿 `ctx.llm`，开一个带随机口令的小 HTTP 桥：

    GET  {base_url}/v1/info[?model=]  → {ok, provider, model, default_model, models:[{id,name,inputModalities}]}
    POST {base_url}/v1/chat   {system, user, model?, max_tokens?} → {text, provider, model, finish}

插件通过 POST /api/llm 把 {base_url, api_key} 写进 config.json 的 `llm`；没连插件时按钮不出现。
用哪个模型：config 的 `llm.model`（网页环境面板里选），空 = 跟桥的默认（Harness 的 deepseek-flash）。
只用标准库。
"""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from urllib.parse import urlencode, urlparse

INFO_TIMEOUT = 8
CHAT_TIMEOUT = 180

SYSTEM_PROMPT = """你是 Qwen-Image 2.1（Qwen3-VL 文本编码器 + 流匹配扩散）的提示词编辑。用户给你一段草稿，你把它改写成这个模型最吃得准的提示词，只输出改写后的提示词本身。

规则：
1. 用连贯的自然语言整句描述，不要逗号标签堆砌（tag soup），不要权重语法（如 (word:1.2)）、不要 "masterpiece, best quality" 这类空词。
2. 文生图按这个顺序组织并补全草稿没说到的要素：主体（数量、外貌、动作、情绪）→ 材质与细节 → 风格与媒介 → 环境与空间层次 → 光线与色调 → 镜头视角与景深。补的东西要贴合草稿意图，不要喧宾夺主。
3. 画面里要出现的文字一律用英文双引号 "" 包起来，引号里的内容一字不改，并写清位置、字体感觉和大小。
4. 草稿里的 <image1>、<image2>…是参考图占位符，必须原样保留、编号不变、不能新增不存在的编号。编辑类任务以动词开头说清改什么（Change / Replace / Add / Remove / Turn…），句末加保留条款，例如 "Keep everything else in <image1> unchanged."。
5. 草稿要求透明背景 / 透明底 / 抠图 / PNG 素材时，开头写 "This is an RGBA format image with transparency."，结尾写 "The image has an alpha channel and a transparent background."。
6. 语言跟草稿一致：草稿是中文就写中文，是英文就写英文；用户明确要求换语言时照办。
7. 长度适中：文生图一般 60–180 个词（中文 80–250 字），编辑指令可以更短；不要解释、不要标题、不要 markdown、不要加引号包住整段。"""


class LLMError(RuntimeError):
    pass


def _clean_url(raw: str) -> str:
    u = urlparse(str(raw or "").strip())
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password:
        raise ValueError("模型桥地址只收 http(s)://主机:端口")
    return f"{u.scheme}://{u.netloc}"


def normalize_settings(body: dict, prev: dict | None = None) -> dict:
    """POST /api/llm 的请求体 → 存进 config.json 的那份。

    带 base_url 是（重新）连接 / 断开（空字符串 = 断开），已选的模型保留；只带 model 是换模型（空 = 默认）。"""
    prev = dict(prev or {})
    if "base_url" not in body:
        if "model" not in body:
            raise ValueError("要带 base_url 或 model")
        if not prev.get("base_url"):
            raise ValueError("还没连上模型桥，先在 Harness 的 Qwen 面板里连接")
        model = str(body.get("model") or "").strip()
        if len(model) > 100 or any(c.isspace() for c in model):
            raise ValueError("模型名不对")
        prev["model"] = model
        return prev
    url = str(body.get("base_url") or "").strip()
    if not url:
        return {}
    key = str(body.get("api_key") or "").strip()
    if not key or len(key) > 256:
        raise ValueError("缺模型桥口令")
    out = {"provider": "harness", "base_url": _clean_url(url), "api_key": key}
    if prev.get("model"):
        out["model"] = prev["model"]
    return out


def _request(cfg: dict, method: str, path: str, payload: dict | None, timeout: float) -> dict:
    llm = cfg.get("llm") or {}
    if not llm.get("base_url"):
        raise LLMError("还没连上 DeepSeek Harness 的模型（在 Harness 的 Qwen 面板里点「AI 润色走 DeepSeek」）")
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(llm["base_url"].rstrip("/") + path, data=data, method=method, headers={
        "Authorization": f"Bearer {llm.get('api_key', '')}",
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error") or ""
        except (ValueError, OSError):
            msg = ""
        raise LLMError(msg or f"模型桥返回 HTTP {e.code}") from None
    except (OSError, ValueError) as e:
        raise LLMError(f"连不上模型桥（Harness 没开着，或插件没装好）：{e}") from None


def status(cfg: dict) -> dict:
    """给网页看的状态：连没连、能不能用、用的哪个模型。不回传口令。"""
    llm = cfg.get("llm") or {}
    if not llm.get("base_url"):
        return {"provider": "", "linked": False, "ok": False, "reason": "未连接"}
    chosen = str(llm.get("model") or "")
    out = {"provider": "harness", "linked": True, "ok": False, "base_url": llm["base_url"], "chosen": chosen}
    try:
        q = "?" + urlencode({"model": chosen}) if chosen else ""
        info = _request(cfg, "GET", "/v1/info" + q, None, INFO_TIMEOUT)
        models = [{"id": str(m.get("id")), "name": str(m.get("name") or m.get("id")),
                   "vision": "image" in (m.get("inputModalities") or [])}
                  for m in (info.get("models") or []) if isinstance(m, dict) and m.get("id")]
        out.update(ok=bool(info.get("ok")), model=info.get("model", ""), via=info.get("provider", ""),
                   default_model=info.get("default_model", ""), models=models)
    except LLMError as e:
        out["reason"] = str(e)
    return out


def _strip(text: str) -> str:
    t = text.strip()
    t = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", t).strip()          # 偶尔包一层代码块
    if len(t) > 1 and t[0] == t[-1] and t[0] in "\"'“”「」":
        t = t[1:-1].strip()
    return t


def enhance(cfg: dict, prompt: str, refs: int = 0, hint: str = "") -> dict:
    """按 Qwen-Image 2.1 的写法改写提示词。refs = 当前参考图张数（决定能用哪些 <imageN>）。"""
    draft = str(prompt or "").strip()
    if not draft:
        raise ValueError("先写一句草稿再润色")
    refs = max(0, min(16, int(refs or 0)))
    task = (f"图像编辑：有 {refs} 张参考图，可用占位符 " + "、".join(f"<image{i}>" for i in range(1, refs + 1))
            + "；<image1> 是被编辑的目标。") if refs else "文生图：没有参考图，不要出现 <imageN>。"
    user = f"任务类型：{task}\n"
    if hint.strip():
        user += f"用户的额外要求：{hint.strip()}\n"
    user += f"\n草稿：\n{draft}"
    payload = {"system": SYSTEM_PROMPT, "user": user, "max_tokens": 2000}
    if (cfg.get("llm") or {}).get("model"):
        payload["model"] = cfg["llm"]["model"]
    r = _request(cfg, "POST", "/v1/chat", payload, CHAT_TIMEOUT)
    text = _strip(str(r.get("text") or ""))
    if not text:
        raise LLMError("模型返回了空内容")
    # 模型编出了不存在的参考图编号：去掉，别让提交时冒出一个找不到图的 <imageN>
    text = re.sub(r"<image(\d+)>", lambda m: m.group(0) if 1 <= int(m.group(1)) <= refs else "", text)
    text = re.sub(r"[ \t]{2,}", " ", text).strip()
    return {"prompt": text, "model": r.get("model", ""), "provider": r.get("provider", "")}
