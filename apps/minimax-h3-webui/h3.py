#!/usr/bin/env python3
"""h3 —— 给 AI 代理用的工作台命令行（纯标准库，Python 3.9+）。

设计照即梦 dreamina-canvas CLI 的几条经验：
- **一次拿全上下文**：``h3 briefing`` 一条命令返回服务、ComfyUI、显卡占用、能力、当前项目、
  画布与导演页摘要、硬规则和建议的下一步——开工先跑它，不用东一个西一个探活。
- **契约机读**：``h3 schema [命令]`` 返回参数、退出码、返回字段；不确定写法就查它，别猜。
- **结果永远是 JSON 信封、永远打在 stdout**：``{"ok": true, "data": …, "meta": …}`` 或
  ``{"ok": false, "error": {"code", "reason", "message", "suggestion"}}``。
  （即梦的坑：报错打在 stderr，``> file`` 存下来是空的。这里不会。）进度提示走 stderr。
- **退出码分类**：0 成功 / 1 失败 / 2 参数或请求有误 / 10 需要确认 / 11 连不上工作台 /
  13 被拦下（体检没过、显卡被占）/ 20 还没完成（等待超时，任务仍在跑）。
- **幂等提交**：``node run`` / ``--run`` 都带 submit_id（不给就自动生成并打印），
  同一个 submit_id 重复提交不会再排一次；断线后用 ``h3 op wait <submit_id>`` 接着等，**别重新 run**。
- **删除要确认**：删有产物的节点先返回退出码 10 和要删的清单，带 ``--yes`` 才真删。
- **先最小图**：一条片子＝一个视频节点 + 连进来的素材。不给坐标就自动排版。

用法速览::

    python3 h3.py briefing
    python3 h3.py upload ./主角.png --note "二十多岁女生，黑长直"           # 建图片节点
    python3 h3.py node create video --title 开场 --ref node:n_abc123 \\
        --prompt "@[主角] 站在雨夜街头 …" --seconds 8 --aspect 9:16 --run
    python3 h3.py op wait s_18c…                                          # 等它出片
    python3 h3.py fetch --node-id n_def456 --output ./开场.mp4

工作台地址：``--server`` > 环境变量 ``H3_SERVER`` > 同目录 config.json 的端口 > http://127.0.0.1:8899。
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

SCHEMA_VERSION = 1
HERE = Path(__file__).resolve().parent

EXIT = {"ok": 0, "failed": 1, "bad_input": 2, "not_found": 2, "needs_confirmation": 10,
        "unreachable": 11, "blocked": 13, "busy": 13, "pending": 20, "env": 1}
EXIT_DOC = {
    0: "成功",
    1: "失败（服务端报错、出片失败）——读 error.message，别盲目重试写操作",
    2: "参数或请求有误（含节点 / 连线不存在）——改参数再来",
    10: "需要确认（例如删除有产物的节点）——把 data 里的清单给用户看，同意后带 --yes 重跑",
    11: "连不上工作台——先确认服务起了、地址对（--server / H3_SERVER）",
    13: "被拦下：体检没过（提示词空、缺素材）或显卡被占——按 error.message 修",
    20: "还没完成（等待超时）——任务仍在跑，用同一个 submit_id 继续 op wait，不要重新 run",
}

ROLE_DOC = {
    "ref": "参考（参考生 <Picture|Video|Audio N>）", "first": "首帧（图生）", "last": "尾帧（图生）",
    "guide": "配音驱动（音频钉在第 0 帧、照它对口型）",
    "lastframe": "尾帧续接（上游片子的最后一帧当首帧 / 参考图）",
    "chain": "接力（latent 槽位续接，看不出拼接）", "text": "提示词片段（拼在提示词开头）",
    "clip": "时间线片段",
}

# 命令契约：argparse 和 `h3 schema` 都从这里出（服务端 /api/schema 也读它）
GEN_FLAGS = {
    "--title": "节点标题（同画布内唯一，重名自动加序号）",
    "--note": "说明：人物外貌 / 音色 / 这段要拍什么——AI 写提示词的原料",
    "--prompt": "提示词。写 @[节点标题] 引用连进来的素材，出片时自动换成 <Picture N> 等编号",
    "--prompt-file": "从文件读提示词（长提示词用它，免得转义）",
    "--mode": "auto（默认，按连线推断）/ t2v 文生 / i2v 图生 / r2v 参考生",
    "--seconds": "时长 2–15 秒",
    "--aspect": "16:9 / 9:16 / 1:1 / 4:3 / 3:4",
    "--quality": "high 高清 768（默认）/ standard 480 / light 416",
    "--fast / --no-fast": "极速档（默认开：文生图生 Pika 6 步、参考生 8 步 Turbo）/ 关＝全量 25 步",
    "--sparse / --no-sparse": "稀疏注意力（默认开，只对高清生效）",
    "--seed": "种子，0＝随机",
    "--ref": "连一个上游进来，可重复：node:<id>[:<role>]，role 见 schema roles",
    "--text / --text-file": "文本节点的内容",
    "--file": "素材节点的本地文件（会上传到工作台）",
    "--x / --y": "坐标；不给就自动排版",
    "--run": "建完 / 改完立刻排队出片",
    "--submit-id": "幂等提交 id；不给自动生成",
    "--wait": "提交后等到出片完成（默认最多 30 分钟，--timeout 改）",
}
COMMANDS = {
    "briefing": {"summary": "开工第一条：服务、ComfyUI、显卡占用、能力、当前项目、画布 / 导演摘要、硬规则、建议下一步",
                 "returns": "data.{service,comfyui,busy,capabilities,project,canvas,director,llm,rules,next}"},
    "schema": {"summary": "命令契约（参数、退出码、连线角色）。h3 schema 'node create' 只看一条",
               "args": {"[command…]": "命令名，可省"}},
    "env": {"summary": "环境自检全量报告（缺什么模型 / 节点、怎么修）"},
    "project ls": {"summary": "列出项目（一个项目＝outputs/ 下一个文件夹＝一部片子）"},
    "project use": {"summary": "切换默认项目（只影响没带 --project 的请求）", "args": {"name": "项目名"}},
    "project create": {"summary": "新建项目", "args": {"name": "项目名"}},
    "canvas show": {"summary": "画布摘要 + 全部节点精简视图（含每个视频节点的体检结果和预计耗时）",
                    "returns": "data.{summary,nodes[],queue,url}"},
    "canvas import-director": {"summary": "把导演页的素材库 + 分镜表铺到画布上（素材一列、片段一行、接一条时间线）"},
    "canvas layout": {"summary": "排版（和网页「布局」下拉同一套）：smart 按连线从左到右 / grid 宫格 / row 一行 / col 一列。"
                                 "建完一批节点、图乱了时用；不给 --node-id 排整张图",
                      "args": {"--kind": "smart（默认）/ grid / row / col", "--node-id": "只排这几个，可重复"},
                      "returns": "data.{kind,moved[],overlaps?}——只排一部分时，overlaps 列出排完压到的其他节点"},
    "node ls": {"summary": "列节点", "args": {"--type": "按类型筛", "--query": "按标题 / 说明 / 提示词搜",
                                            "--state": "idle / queued / running / done / failed"}},
    "node show": {"summary": "看一个或几个节点的完整内容", "args": {"--node-id": "可重复或逗号分隔"}},
    "node create": {"summary": "建节点：text / image / audio / video（不带 --file 的 video＝生成节点）/ timeline / group",
                    "args": dict({"type": "节点类型"}, **GEN_FLAGS),
                    "returns": "data.node，带 --run 时还有 data.ops[]（每条一个 submit_id）"},
    "node edit": {"summary": "改节点；--ref 追加连线（已连的改角色）。改提示词 / 时长 / 画幅等都在这",
                  "args": dict({"--node-id": "要改的节点"}, **GEN_FLAGS)},
    "node delete": {"summary": "删节点（连同它的连线）。有产物的要 --yes，否则退出码 10 + 清单",
                    "args": {"--node-id": "可重复", "--yes": "确认删除"}},
    "node run": {"summary": "排队出片（视频节点）或拼片（时间线节点）。幂等：同一 submit_id 不重复排",
                 "args": {"--node-id": "可重复，按依赖顺序跑", "--submit-id": "可重复，和 --node-id 按位置对应",
                          "--wait": "等完成", "--timeout": "等多久，如 30m / 90s"},
                 "returns": "data.ops[{submit_id,node,state,eta}]"},
    "node cancel": {"summary": "取消排队；正在跑的那条会被中断", "args": {"--node-id": "可省＝本项目全部"}},
    "node pick": {"summary": "选用某一版产物（下游的尾帧续接 / 时间线都认选中的那版）",
                  "args": {"--node-id": "", "--index": "第几版，从 0 起"}},
    "node lastframe": {"summary": "把视频节点选中那版的最后一帧抽成新的图片节点（接到右边）",
                       "args": {"--node-id": ""}},
    "node prompt-ai": {"summary": "让工作台内置的分镜引擎按连进来的素材写六段式提示词（你在场时更推荐自己写）",
                       "args": {"--node-id": "", "--idea": "这段要拍什么，可省（用节点说明）"}},
    "edge add": {"summary": "连线 上游 → 下游（视频生成节点或时间线）",
                 "args": {"--from": "", "--to": "", "--role": "见 schema roles；省略按类型取默认", "--audio": "参考视频带音轨"}},
    "edge rm": {"summary": "删连线", "args": {"--edge-id": "", "--from / --to": "或按两头删"}},
    "quote": {"summary": "预计耗时（本地显卡不花钱，花的是时间）+ 体检结果", "args": {"--node-id": "可重复"}},
    "op wait": {"summary": "等提交完成，可一次给多个 submit_id（全部结束才返回）。超时退出码 20，任务照跑",
                "args": {"submit_id": "一个或多个", "--timeout": "默认 30m，可写 600 / 10m / 1h"},
                "returns": "一个 id 时 data＝该提交；多个时 data.ops[]。有失败的退出码 1，data 里带全部结果"},
    "op show": {"summary": "看一个提交的状态（含排第几、采样进度）", "args": {"submit_id": ""}},
    "fetch": {"summary": "把节点的产物下载到本地（工作台在别的机器上时用）",
              "args": {"--node-id": "", "--index": "默认选中那版", "--output": "本地路径"}},
    "upload": {"summary": "上传本地文件并建素材节点（按扩展名判断图片 / 音频 / 视频）",
               "args": {"path": "", "--title": "", "--note": "", "--x / --y": ""}},
    "gallery ls": {"summary": "当前项目的出片画廊（生成页、导演页、画布出的都在）"},
}


# ---------- 输出 ----------


class Fail(Exception):
    def __init__(self, reason: str, message: str, suggestion: str = "", data=None):
        super().__init__(message)
        self.reason, self.message, self.suggestion, self.data = reason, message, suggestion, data


def emit(args, ok: bool, data=None, error: Fail | None = None, nxt=None) -> int:
    meta = {"schemaVersion": SCHEMA_VERSION, "server": getattr(args, "server_url", ""),
            "project": getattr(args, "project", "") or ""}
    if nxt:
        meta["next"] = nxt
    if ok:
        env = {"ok": True, "data": data, "meta": meta}
        code = 0
    else:
        code = EXIT.get(error.reason, 1)
        env = {"ok": False, "error": {"code": code, "reason": error.reason,
                                      "message": error.message,
                                      **({"suggestion": error.suggestion} if error.suggestion else {})},
               "meta": meta}
        if error.data is not None:
            env["data"] = error.data
    if getattr(args, "format", "json") == "table":
        _table(env)
    else:
        print(json.dumps(env, ensure_ascii=False, indent=1))
    return code


def _table(env: dict) -> None:
    if not env["ok"]:
        e = env["error"]
        print(f"✗ [{e['code']} {e['reason']}] {e['message']}")
        if e.get("suggestion"):
            print(f"  → {e['suggestion']}")
        if env.get("data"):
            print(json.dumps(env["data"], ensure_ascii=False, indent=1))
        return
    d = env["data"]
    if isinstance(d, dict) and isinstance(d.get("nodes"), list):
        sm = d.get("summary") or {}
        if sm:
            v = sm.get("videos") or {}
            q = d.get("queue") or {}
            print(f"画布「{d.get('project', '')}」rev {sm.get('rev')} · {sm.get('nodes')} 个节点 · {sm.get('edges')} 条连线 · "
                  f"视频 {v.get('done', 0)}/{v.get('total', 0)} 已出片"
                  + (f" · 跑着 {q['current'].get('title', '')}" if q.get("current") else "")
                  + (f" · 排队 {len(q.get('queue') or [])}" if q.get("queue") else ""))
        for n in d["nodes"]:
            st = (n.get("run") or {}).get("state") or ("done" if n.get("outputs") else "")
            ins = ",".join(f"{i.get('from')}:{i.get('role')}" for i in n.get("inputs") or [])
            print(f"{n['id']:<10} {n['type']:<8} {st:<11} {n['title']}" + (f"  ← {ins}" if ins else ""))
        rest = {k: v for k, v in d.items() if k not in ("nodes", "summary", "queue", "url", "workdir", "project", "rev", "next")}
        if rest:
            print(json.dumps(rest, ensure_ascii=False, indent=1))
        for x in d.get("next") or []:
            if x not in (env["meta"].get("next") or []):
                print(f"→ {x}")
    else:
        print(json.dumps(d, ensure_ascii=False, indent=1))
    for x in env["meta"].get("next") or []:
        print(f"→ {x}")


def progress(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------- HTTP ----------


def server_url(arg: str) -> str:
    if arg:
        return arg.rstrip("/")
    if os.environ.get("H3_SERVER"):
        return os.environ["H3_SERVER"].rstrip("/")
    for name in (".running.json", "config.json"):
        try:
            port = json.loads((HERE / name).read_text("utf-8")).get("port")
            if port:
                return f"http://127.0.0.1:{int(port)}"
        except (OSError, ValueError):
            continue
    return "http://127.0.0.1:8899"


def call(args, method: str, path: str, body=None, query=None, raw: bytes | None = None,
         timeout: float = 120):
    q = dict(query or {})
    if args.project and "project" not in q:
        q["project"] = args.project
    url = args.server_url + path + ("?" + urllib.parse.urlencode(q) if q else "")
    if raw is not None:
        data, ctype = raw, "application/octet-stream"
    elif body is not None:
        b = dict(body)
        if args.project and "project" not in b:
            b["project"] = args.project
        b.setdefault("actor", args.actor)
        data, ctype = json.dumps(b, ensure_ascii=False).encode(), "application/json"
    else:
        data, ctype = None, ""
    req = urllib.request.Request(url, data=data, method=method)
    if ctype:
        req.add_header("Content-Type", ctype)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            txt = r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        txt = e.read().decode("utf-8", "replace")
        try:
            j = json.loads(txt)
        except ValueError:
            raise Fail("failed", f"HTTP {e.code}：{txt[:300]}")
        reason = j.get("code") or {400: "bad_input", 404: "not_found", 409: "blocked"}.get(e.code, "failed")
        raise Fail(reason, j.get("error") or txt[:300], j.get("suggestion") or "",
                   data={k: v for k, v in j.items() if k not in ("error", "code", "suggestion")} or None)
    except (urllib.error.URLError, OSError) as e:
        raise Fail("unreachable", f"连不上工作台 {args.server_url}：{e}",
                   "先起服务：python3 run.py --no-browser；或用 --server / 环境变量 H3_SERVER 指定地址")
    j = json.loads(txt) if txt.strip() else {}
    if isinstance(j, dict) and j.get("error"):
        raise Fail(j.get("code") or "failed", j["error"], j.get("suggestion") or "")
    return j


def canvas_post(args, action: str, **body):
    return call(args, "POST", "/api/canvas", dict(body, action=action))


# ---------- 参数解析 ----------


def parse_ref(s: str) -> dict:
    """node:<id>[:<role>]，也接受裸 id。"""
    parts = s.split(":")
    if parts[0] == "node":
        parts = parts[1:]
    if not parts or not parts[0]:
        raise Fail("bad_input", f"--ref 写法不对：{s}", "写成 node:<节点id>[:<角色>]，如 node:n_ab12cd:first")
    return {"node": parts[0], "role": parts[1] if len(parts) > 1 and parts[1] else None}


def ids_of(vals) -> list[str]:
    out = []
    for v in vals or []:
        out.extend(x.strip() for x in str(v).split(",") if x.strip())
    return out


def gen_patch(a) -> dict:
    g = {}
    prompt = a.prompt
    if a.prompt_file:
        prompt = Path(a.prompt_file).read_text("utf-8")
    if prompt is not None:
        g["prompt"] = prompt
    for k in ("mode", "seconds", "aspect", "quality", "seed"):
        v = getattr(a, k)
        if v is not None:
            g[k] = v
    if a.fast is not None:
        g["fast"] = a.fast
    if a.sparse is not None:
        g["sparse"] = a.sparse
    return g


def node_fields(a, t: str | None) -> dict:
    n = {}
    if a.title:
        n["title"] = a.title
    if a.note is not None:
        n["note"] = a.note
    text = a.text
    if a.text_file:
        text = Path(a.text_file).read_text("utf-8")
    if text is not None:
        n["text"] = text
    if a.x is not None and a.y is not None:
        n["x"], n["y"] = a.x, a.y
    g = gen_patch(a)
    if g and (t in (None, "video")):
        n["gen"] = g
    return n


def parse_timeout(s: str) -> float:
    s = str(s or "30m").strip().lower()
    mul = {"s": 1, "m": 60, "h": 3600}.get(s[-1:], 1)
    return float(s[:-1] if s[-1:] in "smh" else s) * mul


def upload_file(args, path: str) -> tuple[str, dict]:
    p = Path(path).expanduser()
    if not p.is_file():
        raise Fail("bad_input", f"文件不存在：{p}")
    ext = p.suffix.lower()
    kind = ("image" if ext in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"} else
            "audio" if ext in {".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg", ".opus"} else
            "video" if ext in {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"} else "")
    if not kind:
        raise Fail("bad_input", f"不认识的格式：{p.name}", "支持图片 / 音频 / 视频")
    progress(f"上传 {p.name} …")
    j = call(args, "POST", "/api/upload", query={"filename": p.name, "kind": kind},
             raw=p.read_bytes(), timeout=600)
    return kind, {"name": j.get("name"), "preview": j.get("preview"), "local": j.get("local")}


def wait_ops(args, sids: list[str], timeout: float) -> dict:
    """等一批提交全部结束。返回 {submit_id: op}。超时抛 pending（退出码 20）。"""
    end = time.monotonic() + timeout
    last_note = 0.0
    final = {}
    while True:
        for sid in sids:
            if sid in final:
                continue
            op = call(args, "GET", "/api/canvas/op", query={"submit_id": sid})
            if op.get("state") in ("done", "failed", "canceled", "interrupted"):
                final[sid] = op
                progress(f"[{op.get('state')}] {op.get('title')} {op.get('error') or ''}".rstrip())
            elif time.monotonic() - last_note > 30:
                pr = op.get("progress") or {}
                bits = [op.get("title", sid), op.get("state", "")]
                if pr:
                    bits.append(f"{pr.get('stage')} {pr.get('step')}/{pr.get('max_step')} · {int(pr.get('elapsed') or 0)}s")
                elif op.get("waiting"):
                    bits.append(op["waiting"])
                progress("… " + " ".join(str(b) for b in bits if b))
                last_note = time.monotonic()
        if len(final) == len(sids):
            return final
        if time.monotonic() > end:
            raise Fail("pending", f"等了 {int(timeout)} 秒还没跑完（{len(sids) - len(final)} 条在跑 / 排队）",
                       "任务照常在跑。用同一个 submit_id 继续：h3 op wait <submit_id>，不要重新 run",
                       data={"done": final, "pending": [s for s in sids if s not in final]})
        time.sleep(5)


# ---------- 命令 ----------


def cmd(args) -> int:
    c, sub = args.cmd, getattr(args, "sub", None)
    key = f"{c} {sub}" if sub else c
    if key == "schema":
        want = " ".join(args.names or [])
        if want:
            if want not in COMMANDS:
                raise Fail("bad_input", f"没有这个命令：{want}", "h3 schema 看全部")
            return emit(args, True, {"command": want, **COMMANDS[want], "exit_codes": EXIT_DOC})
        return emit(args, True, {"commands": COMMANDS, "exit_codes": EXIT_DOC, "roles": ROLE_DOC,
                                 "envelope": {"ok": "bool", "data": "命令结果",
                                              "error": "{code,reason,message,suggestion}",
                                              "meta": "{schemaVersion,server,project,next[]}"}})
    if key == "briefing":
        d = call(args, "GET", "/api/briefing", timeout=30)
        return emit(args, True, d, nxt=d.get("next"))
    if key == "env":
        return emit(args, True, call(args, "GET", "/api/env", timeout=60))
    if key == "project ls":
        g = call(args, "GET", "/api/gallery")
        return emit(args, True, {"projects": g.get("projects"), "current": g.get("project")})
    if key in ("project use", "project create"):
        action = "switch" if sub == "use" else "create"
        return emit(args, True, call(args, "POST", "/api/project", {"action": action, "name": args.name}))
    if key == "gallery ls":
        g = call(args, "GET", "/api/gallery")
        return emit(args, True, {"project": g.get("project"),
                                 "items": [{k: x.get(k) for k in ("file", "mode", "seconds", "size", "at", "seed", "prompt")}
                                           for x in g.get("items") or []]})
    if key == "canvas show":
        d = call(args, "GET", "/api/canvas", query={"view": "brief"})
        return emit(args, True, d, nxt=d.get("next"))
    if key == "canvas import-director":
        d = canvas_post(args, "import_director")
        return emit(args, True, d.get("data"), nxt=["h3 canvas show 看铺好的节点"])
    if key == "canvas layout":
        d = canvas_post(args, "layout", kind=args.kind, node_ids=ids_of(args.node_id))
        return emit(args, True, d.get("data"))
    if key == "node ls":
        d = call(args, "GET", "/api/canvas", query={"view": "brief"})
        nodes = d.get("nodes") or []
        if args.type:
            nodes = [n for n in nodes if n["type"] == args.type]
        if args.query:
            q = args.query.lower()
            nodes = [n for n in nodes if q in json.dumps(n, ensure_ascii=False).lower()]
        if args.state:
            st = lambda n: (n.get("run") or {}).get("state") or ("done" if n.get("outputs") else "idle")  # noqa: E731
            nodes = [n for n in nodes if st(n) == args.state]
        return emit(args, True, {"nodes": nodes})
    if key == "node show":
        want = set(ids_of(args.node_id))
        d = call(args, "GET", "/api/canvas", query={"view": "full"})
        nodes = [n for n in d.get("canvas", {}).get("nodes") or [] if n["id"] in want]
        if not nodes:
            raise Fail("not_found", "没有这些节点：" + "、".join(want), "h3 node ls 看现有节点")
        rv = d.get("review") or {}
        return emit(args, True, {"nodes": [dict(n, review=rv.get(n["id"])) for n in nodes]})
    if key == "node create":
        t = args.type
        spec = dict(node_fields(args, t), type=t)
        if args.file:
            kind, f = upload_file(args, args.file)
            if t not in (kind,):
                raise Fail("bad_input", f"--file 是{kind}，和节点类型 {t} 对不上")
            spec["file"] = f
        if args.ref:
            spec["refs"] = [parse_ref(r) for r in args.ref]
        d = canvas_post(args, "node_create", node=spec, run=bool(args.run),
                        submit_id=(args.submit_id or [None])[0])
        return finish_run(args, d)
    if key == "node edit":
        nid = ids_of(args.node_id)[0]
        patch = node_fields(args, None)
        d = canvas_post(args, "node_edit", node_id=nid, patch=patch,
                        refs=[parse_ref(r) for r in args.ref or []], run=bool(args.run),
                        submit_id=(args.submit_id or [None])[0])
        return finish_run(args, d)
    if key == "node delete":
        d = canvas_post(args, "node_delete", node_ids=ids_of(args.node_id), confirm=bool(args.yes))
        return emit(args, True, d.get("data"))
    if key == "node run":
        d = canvas_post(args, "run", node_ids=ids_of(args.node_id), submit_ids=ids_of(args.submit_id))
        return finish_run(args, d)
    if key == "node cancel":
        d = canvas_post(args, "cancel", node_ids=ids_of(args.node_id))
        return emit(args, True, d.get("data"))
    if key == "node pick":
        d = canvas_post(args, "pick", node_id=ids_of(args.node_id)[0], index=args.index)
        return emit(args, True, d.get("data"))
    if key == "node lastframe":
        d = canvas_post(args, "lastframe", node_id=ids_of(args.node_id)[0])
        return emit(args, True, d.get("data"))
    if key == "node prompt-ai":
        progress("让分镜引擎写提示词，通常要几十秒 …")
        d = canvas_post(args, "ai_prompt", node_id=ids_of(args.node_id)[0], idea=args.idea or "")
        return emit(args, True, d.get("data"))
    if key == "edge add":
        d = canvas_post(args, "edge_add", **{"from": args.src, "to": args.dst, "role": args.role,
                                             "audio": bool(args.audio)})
        return emit(args, True, d.get("data"))
    if key == "edge rm":
        d = canvas_post(args, "edge_delete", edge_ids=ids_of(args.edge_id),
                        **({"from": args.src, "to": args.dst} if args.src and args.dst else {}))
        return emit(args, True, d.get("data"))
    if key == "quote":
        d = canvas_post(args, "quote", node_ids=ids_of(args.node_id))
        return emit(args, True, d.get("data"))
    if key == "op wait":
        sids = list(dict.fromkeys(args.submit_id))
        res = wait_ops(args, sids, parse_timeout(args.timeout))
        ops = [res[s] for s in sids]
        bad = [o for o in ops if o.get("state") != "done"]
        data = ops[0] if len(ops) == 1 else {"ops": ops}
        if bad:
            raise Fail("failed", "；".join(f"{o.get('title')}：{o.get('state')} {o.get('error') or ''}".strip() for o in bad),
                       "看 error 改提示词 / 素材后 h3 node run 重跑（会拿新的 submit_id）", data=data)
        return emit(args, True, data, nxt=[f"h3 fetch --node-id {o.get('node')} --output <本地路径>  下载成片" for o in ops])
    if key == "op show":
        return emit(args, True, call(args, "GET", "/api/canvas/op", query={"submit_id": args.submit_id}))
    if key == "fetch":
        d = call(args, "GET", "/api/canvas", query={"view": "full"})
        n = next((x for x in d.get("canvas", {}).get("nodes") or [] if x["id"] == args.node_id), None)
        if not n:
            raise Fail("not_found", f"没有这个节点：{args.node_id}")
        outs = n.get("outputs") or []
        if not outs:
            raise Fail("bad_input", f"「{n['title']}」还没有产物")
        i = args.index if args.index is not None else int(n.get("pick") or 0)
        o = outs[max(0, min(i, len(outs) - 1))]
        proj = d.get("project") or ""
        url = f"{args.server_url}/outputs/{urllib.parse.quote(proj)}/{urllib.parse.quote(o['file'])}"
        dest = Path(args.output).expanduser()
        if dest.is_dir():
            dest = dest / o["file"]
        progress(f"下载 {o['file']} …")
        try:
            with urllib.request.urlopen(url, timeout=600) as r, open(dest, "wb") as f:
                while True:
                    buf = r.read(1 << 20)
                    if not buf:
                        break
                    f.write(buf)
        except (urllib.error.URLError, OSError) as e:
            raise Fail("failed", f"下载失败：{e}")
        return emit(args, True, {"file": o["file"], "saved": str(dest.resolve()),
                                 "bytes": dest.stat().st_size})
    if key == "upload":
        kind, f = upload_file(args, args.path)
        spec = {"type": kind, "file": f, "title": args.title or Path(args.path).stem}
        if args.note:
            spec["note"] = args.note
        if args.x is not None and args.y is not None:
            spec["x"], spec["y"] = args.x, args.y
        d = canvas_post(args, "node_create", node=spec)
        return emit(args, True, d.get("data"),
                    nxt=[f"连进视频节点：h3 node create video --ref node:{d['data']['node']['id']} --prompt …"])
    raise Fail("bad_input", f"不认识的命令：{key}", "h3 schema 看全部命令")


def finish_run(args, d: dict) -> int:
    data = d.get("data") or {}
    ops = data.get("ops") or []
    if ops and getattr(args, "wait", False):
        res = wait_ops(args, [o["submit_id"] for o in ops], parse_timeout(args.timeout))
        data["ops"] = list(res.values())
        bad = [o for o in data["ops"] if o.get("state") != "done"]
        if bad:
            raise Fail("failed", "；".join(f"{o.get('title')}：{o.get('state')} {o.get('error') or ''}" for o in bad),
                       data=data)
    nxt = []
    if ops and not getattr(args, "wait", False):
        nxt = [f"h3 op wait {o['submit_id']}" for o in ops if not o.get("duplicate")] or \
              [f"h3 op show {o['submit_id']}  （这个 submit_id 之前已经提交过，没有重复排队）" for o in ops]
    return emit(args, True, data, nxt=nxt or None)


# ---------- argparse ----------


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="h3", description="MiniMax H3 工作台命令行（给 AI 代理用，输出 JSON）")
    ap.add_argument("--server", default="", help="工作台地址，默认读 H3_SERVER 或同目录 config.json")
    ap.add_argument("--project", default="", help="项目名；省略＝工作台的当前项目")
    ap.add_argument("--format", choices=("json", "table"), default="json")
    ap.add_argument("--actor", default="agent", help="写进画布动态流的署名（默认 agent）")
    sp = ap.add_subparsers(dest="cmd", required=True)

    sp.add_parser("briefing")
    p = sp.add_parser("schema")
    p.add_argument("names", nargs="*")
    sp.add_parser("env")

    p = sp.add_parser("project").add_subparsers(dest="sub", required=True)
    p.add_parser("ls")
    for s in ("use", "create"):
        x = p.add_parser(s)
        x.add_argument("name")

    p = sp.add_parser("canvas").add_subparsers(dest="sub", required=True)
    p.add_parser("show")
    p.add_parser("import-director")
    x = p.add_parser("layout")
    x.add_argument("--kind", default="smart", choices=("smart", "grid", "row", "col"))
    x.add_argument("--node-id", action="append")

    p = sp.add_parser("gallery").add_subparsers(dest="sub", required=True)
    p.add_parser("ls")

    def gen_flags(x):
        x.add_argument("--title")
        x.add_argument("--note")
        x.add_argument("--prompt")
        x.add_argument("--prompt-file")
        x.add_argument("--text")
        x.add_argument("--text-file")
        x.add_argument("--mode", choices=("auto", "t2v", "i2v", "r2v"))
        x.add_argument("--seconds", type=float)
        x.add_argument("--aspect", choices=("16:9", "9:16", "1:1", "4:3", "3:4"))
        x.add_argument("--quality", choices=("high", "standard", "light"))
        x.add_argument("--fast", dest="fast", action="store_true", default=None)
        x.add_argument("--no-fast", dest="fast", action="store_false")
        x.add_argument("--sparse", dest="sparse", action="store_true", default=None)
        x.add_argument("--no-sparse", dest="sparse", action="store_false")
        x.add_argument("--seed", type=int)
        x.add_argument("--ref", action="append")
        x.add_argument("--x", type=float)
        x.add_argument("--y", type=float)
        x.add_argument("--run", action="store_true")
        x.add_argument("--submit-id", action="append")
        x.add_argument("--wait", action="store_true")
        x.add_argument("--timeout", default="30m")

    n = sp.add_parser("node").add_subparsers(dest="sub", required=True)
    x = n.add_parser("ls")
    x.add_argument("--type")
    x.add_argument("--query")
    x.add_argument("--state")
    x = n.add_parser("show")
    x.add_argument("--node-id", action="append", required=True)
    x = n.add_parser("create")
    x.add_argument("type", choices=("text", "image", "audio", "video", "timeline", "group"))
    x.add_argument("--file")
    gen_flags(x)
    x = n.add_parser("edit")
    x.add_argument("--node-id", action="append", required=True)
    gen_flags(x)
    x = n.add_parser("delete")
    x.add_argument("--node-id", action="append", required=True)
    x.add_argument("--yes", action="store_true")
    x = n.add_parser("run")
    x.add_argument("--node-id", action="append", required=True)
    x.add_argument("--submit-id", action="append")
    x.add_argument("--wait", action="store_true")
    x.add_argument("--timeout", default="30m")
    x = n.add_parser("cancel")
    x.add_argument("--node-id", action="append")
    x = n.add_parser("pick")
    x.add_argument("--node-id", action="append", required=True)
    x.add_argument("--index", type=int, required=True)
    x = n.add_parser("lastframe")
    x.add_argument("--node-id", action="append", required=True)
    x = n.add_parser("prompt-ai")
    x.add_argument("--node-id", action="append", required=True)
    x.add_argument("--idea")

    e = sp.add_parser("edge").add_subparsers(dest="sub", required=True)
    x = e.add_parser("add")
    x.add_argument("--from", dest="src", required=True)
    x.add_argument("--to", dest="dst", required=True)
    x.add_argument("--role", choices=tuple(ROLE_DOC))
    x.add_argument("--audio", action="store_true")
    x = e.add_parser("rm")
    x.add_argument("--edge-id", action="append")
    x.add_argument("--from", dest="src")
    x.add_argument("--to", dest="dst")

    x = sp.add_parser("quote")
    x.add_argument("--node-id", action="append", required=True)

    o = sp.add_parser("op").add_subparsers(dest="sub", required=True)
    x = o.add_parser("wait")
    x.add_argument("submit_id", nargs="+")
    x.add_argument("--timeout", default="30m")
    x = o.add_parser("show")
    x.add_argument("submit_id")

    x = sp.add_parser("fetch")
    x.add_argument("--node-id", required=True)
    x.add_argument("--index", type=int)
    x.add_argument("--output", required=True)

    x = sp.add_parser("upload")
    x.add_argument("path")
    x.add_argument("--title")
    x.add_argument("--note")
    x.add_argument("--x", type=float)
    x.add_argument("--y", type=float)
    return ap


GLOBAL_FLAGS = ("--server", "--project", "--format", "--actor")


def hoist_globals(argv: list[str]) -> list[str]:
    """全局参数写在子命令后面也认（AI 很爱写 `h3 canvas show --format table`）：挪到最前面再交给 argparse。"""
    front, rest, i = [], [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            rest += argv[i:]
            break
        flag = a.split("=", 1)[0]
        if flag in GLOBAL_FLAGS:
            if "=" in a:
                front.append(a)
            else:
                front += argv[i:i + 2]
                i += 1
        else:
            rest.append(a)
        i += 1
    return front + rest


def main(argv=None) -> int:
    ap = build_parser()
    try:
        args = ap.parse_args(hoist_globals(list(sys.argv[1:] if argv is None else argv)))
    except SystemExit as e:              # argparse 自己报错时也给 JSON 信封
        if e.code in (0, None):
            return 0
        a = argparse.Namespace(server_url="", project="", format="json")
        return emit(a, False, error=Fail("bad_input", "命令参数不对（见上面 argparse 的提示）",
                                         "h3 schema 看命令契约；h3 <命令> --help 看参数"))
    args.server_url = server_url(args.server)
    try:
        return cmd(args)
    except Fail as f:
        return emit(args, False, error=f)
    except KeyboardInterrupt:
        return emit(args, False, error=Fail("pending", "被中断了（任务若已提交仍在跑）",
                                            "用 h3 op wait <submit_id> 接着等"))


if __name__ == "__main__":
    sys.exit(main())
