"""画布 —— 节点 + 连线的自由创作面板（版式对标即梦画布）。

一个项目一张画布，存在 ``outputs/<项目>/canvas.json``。节点六种：

- ``text``     文本：剧本、便签，或连到视频节点当提示词片段（全片锚句、人物定义复用）
- ``image``    图片素材：连到视频节点当参考图 / 首帧 / 尾帧
- ``audio``    音频素材：参考音色，或配音驱动（guide_audio）
- ``video``    两种：带 ``gen`` 的是**生成节点**（一条片子的出片方案 + 历次产物），
               不带的是上传的参考视频
- ``group``    编组：一块带标题和颜色的底板，拖动时连同框里的节点一起走
- ``timeline`` 时间线：把连进来的视频节点按顺序拼成一条成片

连线 ``{from, to, role}`` 的 role 决定上游素材在下游这条片子里怎么用（见 ROLES）。
视频节点的玩法默认 ``auto``：有参考就是参考生、只有首尾帧就是图生、什么都没有就是文生。

**提示词里的 @ 引用**：写 ``@[节点标题]``，出片时按这条片子实际的参考顺序换成
``<Picture N>`` / ``<Video N>`` / ``<Audio N>``——用户不用自己数编号，连线一改编号自动跟着变。

出片走 server.Job（同一张显卡、同一套工作流），产物照常写进画廊 index.json。
排队由 CanvasRunner 负责：一次跑一条，导演页或生成页占着显卡时就等。

**字段归属**：``outputs`` / ``run`` / ``result`` 只由服务端写（出片结果、运行状态），
网页和 AI 提交的补丁里带了也会被忽略——否则一份旧页面存一下，就把刚出好的片子冲掉了。
"""
from __future__ import annotations

import json
import math
import random
import re
import shutil
import string
import subprocess
import threading
import time
from pathlib import Path

import assets as amod
import workflow as wfmod

FILE = "canvas.json"
SCHEMA = 1
NODE_TYPES = ("text", "image", "video", "audio", "group", "timeline")
SERVER_FIELDS = ("outputs", "run", "result")
TYPE_CN = {"text": "文本", "image": "图片", "video": "视频", "audio": "音频",
           "group": "编组", "timeline": "时间线"}
MODE_CN = {"auto": "自动", "t2v": "文生", "i2v": "图生", "r2v": "参考生"}

# 连线角色：上游节点在下游这条片子里扮演什么
ROLES = {
    "ref": "参考",          # 图/视频/音频 → <Picture|Video|Audio N>（参考生）
    "first": "首帧",        # 图 → 首帧（图生）
    "last": "尾帧",         # 图 → 尾帧（图生）
    "guide": "配音驱动",    # 音频 → guide_audio，从第 0 帧钉住、照它对口型
    "lastframe": "尾帧续接",  # 生成节点 → 取它选中那一版的最后一帧，当首帧（图生）或参考图（参考生）
    "chain": "接力",        # 生成节点 → 片段接力（latent 槽位），看不出拼接
    "text": "提示词片段",   # 文本 → 拼进提示词开头
    "clip": "片段",         # 视频 → 时间线
}
# 每种上游能扮演的角色，第一个是默认值
SRC_ROLES = {
    "text": ["text"],
    "image": ["ref", "first", "last"],
    "audio": ["ref", "guide"],
    "video_asset": ["ref"],
    "video_gen": ["lastframe", "ref", "chain"],
}
GROUP_COLORS = ("teal", "indigo", "violet", "orange", "yellow", "gray")
NODE_W = {"text": 280, "image": 240, "video": 300, "audio": 260, "group": 640, "timeline": 340}
NODE_H = {"text": 160, "image": 240, "video": 200, "audio": 96, "group": 420, "timeline": 220}

DEFAULT_GEN = {
    "mode": "auto", "prompt": "", "seconds": 5.0, "aspect": "16:9", "quality": "high",
    # 极速＝Turbo 少步档（文生/图生装了 Pika 6 步就用它，参考生走 8 步档）+ 稀疏注意力；
    # 关掉＝全量 25 步 + 稀疏，要大运镜的电影感正片再关
    "fast": True, "sparse": True, "seed": 0, "steps": wfmod.DEFAULT_STEPS,
}

_LOCK = threading.RLock()
_ID_CHARS = string.ascii_lowercase + string.digits


class CanvasError(RuntimeError):
    """画布层面的问题：code 是给 CLI 映射退出码用的（见 h3.py）。"""

    def __init__(self, msg: str, code: str = "bad_input", **extra):
        super().__init__(msg)
        self.code = code
        self.extra = extra


# ---------- 存取 ----------


def blank() -> dict:
    return {"schema": SCHEMA, "rev": 0, "seq": 0, "nodes": [], "edges": [], "log": [],
            "updated": ""}


def path_of(proj: Path) -> Path:
    return proj / FILE


def load(proj: Path) -> dict:
    p = path_of(proj)
    if not p.exists():
        return blank()
    try:
        doc = json.loads(p.read_text("utf-8"))
    except (ValueError, OSError):
        return blank()
    if not isinstance(doc, dict):
        return blank()
    base = blank()
    base.update({k: v for k, v in doc.items() if k in base})
    base["nodes"] = [normalize_node(n) for n in base["nodes"] if isinstance(n, dict)
                     and n.get("type") in NODE_TYPES and n.get("id")]
    ids = {n["id"] for n in base["nodes"]}
    base["edges"] = [normalize_edge(e) for e in base["edges"] if isinstance(e, dict)
                     and e.get("from") in ids and e.get("to") in ids]
    return base


def save(proj: Path, doc: dict) -> dict:
    proj.mkdir(parents=True, exist_ok=True)
    doc["rev"] = int(doc.get("rev") or 0) + 1
    doc["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    doc["log"] = (doc.get("log") or [])[-200:]
    tmp = proj / "canvas.tmp"
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=1), "utf-8")
    tmp.replace(path_of(proj))
    return doc


def mutate(proj: Path, fn, actor: str = "user", what="") -> dict:
    """读 → 改 → 写，全程持锁。fn(doc) 返回值会塞进结果的 data。

    what 记进动态流：一句话，或 what(doc, data) → (一句话, [相关节点 id])——带上 id 的那条在网页上点得动。"""
    with _LOCK:
        doc = load(proj)
        data = fn(doc)
        if callable(what):
            text, ids = what(doc, data)
            note(doc, actor, text, ids)
        elif what:
            note(doc, actor, what)
        save(proj, doc)
        return {"doc": doc, "data": data}


GEN_CN = {"prompt": "提示词", "seconds": "时长", "aspect": "画幅", "quality": "画质", "mode": "玩法",
          "fast": "极速档", "sparse": "稀疏注意力", "seed": "种子", "steps": "步数"}
FIELD_CN = {"title": "标题", "note": "说明", "text": "文字", "file": "文件", "x": "位置", "y": "位置",
            "w": "大小", "h": "大小", "pick": "选中版本", "color": "颜色"}


def describe_patch(patch: dict) -> str:
    """「提示词、时长」这样的改动摘要，给动态流用。"""
    bits = []
    for k, v in (patch or {}).items():
        if k == "gen" and isinstance(v, dict):
            bits += [GEN_CN.get(g, g) for g in v]
        elif k in FIELD_CN:
            bits.append(FIELD_CN[k])
    return "、".join(dict.fromkeys(bits))


def note(doc: dict, actor: str, text: str, ids: list[str] | None = None) -> None:
    """画布右侧「AI 协作」面板的动态流：谁在什么时候改了什么。"""
    doc.setdefault("log", []).append({
        "at": time.strftime("%Y-%m-%d %H:%M:%S"), "actor": actor or "user",
        "text": text, "ids": list(ids or [])[:20]})


def new_id(doc: dict, prefix: str = "n") -> str:
    taken = {n["id"] for n in doc.get("nodes") or []} | {e["id"] for e in doc.get("edges") or []}
    while True:
        nid = prefix + "_" + "".join(random.choice(_ID_CHARS) for _ in range(6))
        if nid not in taken:
            return nid


# ---------- 规范化 ----------


def _num(v, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def normalize_gen(g: dict | None) -> dict:
    g = dict(DEFAULT_GEN, **(g or {}))
    mode = str(g.get("mode") or "auto")
    g["mode"] = mode if mode in MODE_CN else "auto"
    g["prompt"] = str(g.get("prompt") or "")
    g["seconds"] = round(max(wfmod.MIN_SECONDS, min(wfmod.MAX_SECONDS,
                                                    _num(g.get("seconds"), 5.0))), 2)
    g["aspect"] = g["aspect"] if g.get("aspect") in wfmod.ASPECTS else wfmod.DEFAULT_ASPECT
    g["quality"] = g["quality"] if g.get("quality") in wfmod.SIZES else wfmod.DEFAULT_QUALITY
    g["fast"] = bool(g.get("fast"))
    g["sparse"] = bool(g.get("sparse"))
    try:
        g["seed"] = max(0, int(str(g.get("seed") or 0).strip() or 0))
    except ValueError:
        g["seed"] = 0
    g["steps"] = int(max(4, min(60, _num(g.get("steps"), wfmod.DEFAULT_STEPS))))
    return {k: g[k] for k in DEFAULT_GEN}


def normalize_node(n: dict) -> dict:
    t = n.get("type")
    out = {
        "id": str(n["id"]), "type": t,
        "x": round(_num(n.get("x")), 1), "y": round(_num(n.get("y")), 1),
        "w": round(max(120.0, _num(n.get("w"), NODE_W.get(t, 240))), 1),
        "h": round(max(60.0, _num(n.get("h"), NODE_H.get(t, 200))), 1),
        "title": str(n.get("title") or TYPE_CN.get(t, "节点"))[:60],
        "note": str(n.get("note") or "")[:4000],
        "by": str(n.get("by") or "user")[:20],
        "created": str(n.get("created") or ""), "updated": str(n.get("updated") or ""),
    }
    if t == "group":
        c = str(n.get("color") or "teal")
        out["color"] = c if c in GROUP_COLORS else "teal"
    if t == "text":
        out["text"] = str(n.get("text") or "")
    if t in ("image", "audio", "video") and isinstance(n.get("file"), dict):
        f = n["file"]
        out["file"] = {k: f.get(k) for k in ("name", "preview", "local", "w", "h", "dur", "spec")
                       if f.get(k) not in (None, "")}
    if t == "video" and (n.get("gen") is not None):
        out["gen"] = normalize_gen(n.get("gen"))
        out["pick"] = int(_num(n.get("pick"), 0))
    if t in ("video", "timeline"):
        out["outputs"] = [o for o in (n.get("outputs") or []) if isinstance(o, dict) and o.get("file")]
    if isinstance(n.get("run"), dict):
        out["run"] = n["run"]
    if t == "timeline" and isinstance(n.get("result"), dict):
        out["result"] = n["result"]
    return out


def normalize_edge(e: dict) -> dict:
    return {"id": str(e.get("id") or ""), "from": str(e["from"]), "to": str(e["to"]),
            "role": str(e.get("role") or "ref"), "audio": bool(e.get("audio"))}


def kind_of(node: dict) -> str:
    """连线角色表用的「上游类别」。"""
    if node["type"] == "video":
        return "video_gen" if node.get("gen") is not None else "video_asset"
    return node["type"]


def is_gen(node: dict | None) -> bool:
    return bool(node) and node["type"] == "video" and node.get("gen") is not None


def by_id(doc: dict) -> dict[str, dict]:
    return {n["id"]: n for n in doc.get("nodes") or []}


def inputs_of(doc: dict, nid: str) -> list[tuple[dict, dict]]:
    """连进这个节点的 (连线, 上游节点)，按连线顺序（＝编号顺序）。"""
    nodes = by_id(doc)
    return [(e, nodes[e["from"]]) for e in doc.get("edges") or []
            if e["to"] == nid and e["from"] in nodes]


def picked(node: dict) -> dict | None:
    outs = node.get("outputs") or []
    if not outs:
        return None
    i = int(node.get("pick") or 0)
    return outs[i] if 0 <= i < len(outs) else outs[-1]


def unique_title(doc: dict, want: str, skip: str = "") -> str:
    taken = {n["title"] for n in doc.get("nodes") or [] if n["id"] != skip}
    if want not in taken:
        return want
    base = re.sub(r"\s*\d+$", "", want) or want
    i = 2
    while f"{base} {i}" in taken:
        i += 1
    return f"{base} {i}"


def next_title(doc: dict, t: str) -> str:
    """新节点默认名：图片 1、图片 2……（按类型数，删掉的号不复用也没关系）"""
    cn = TYPE_CN.get(t, "节点")
    n = sum(1 for x in doc.get("nodes") or [] if x["type"] == t) + 1
    return unique_title(doc, f"{cn} {n}")


# ---------- 节点 / 连线操作（网页、HTTP API、h3 命令行共用） ----------


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _overlaps(doc: dict, x: float, y: float, w: float, h: float, gap: float = 24) -> bool:
    for n in doc.get("nodes") or []:
        if n["type"] == "group":
            continue
        if (x < n["x"] + n["w"] + gap and x + w + gap > n["x"]
                and y < n["y"] + n["h"] + 40 + gap and y + h + 40 + gap > n["y"]):
            return True
    return False


UPLOADS: Path | None = None        # CanvasRunner 起来时填上，建图片节点时读原图宽高用


def gen_size(aspect: str) -> tuple[float, float]:
    """生成节点按画幅定宽高，面积大致不变（和网页那边同一个算法）。"""
    try:
        a, b = (float(x) for x in str(aspect).split(":"))
    except ValueError:
        a, b = 16.0, 9.0
    w = round((56000 * a / b) ** 0.5)
    return float(w), float(round(w * b / a))


def image_dims(path: Path) -> tuple[int, int] | None:
    """只读文件头拿 PNG / JPEG / WebP / GIF 的宽高，不依赖第三方库。"""
    try:
        with open(path, "rb") as f:
            head = f.read(64)
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            if head[:6] in (b"GIF87a", b"GIF89a"):
                return int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                kind = head[12:16]
                if kind == b"VP8X":
                    return 1 + int.from_bytes(head[24:27], "little"), 1 + int.from_bytes(head[27:30], "little")
                if kind == b"VP8 ":
                    return int.from_bytes(head[26:28], "little") & 0x3FFF, int.from_bytes(head[28:30], "little") & 0x3FFF
                if kind == b"VP8L":
                    b = int.from_bytes(head[21:25], "little")
                    return (b & 0x3FFF) + 1, ((b >> 14) & 0x3FFF) + 1
            if head[:2] == b"\xff\xd8":
                f.seek(2)
                while True:
                    m = f.read(2)
                    if len(m) < 2 or m[0] != 0xFF:
                        return None
                    if m[1] in (0xD8, 0x01) or 0xD0 <= m[1] <= 0xD7:
                        continue
                    ln = int.from_bytes(f.read(2), "big")
                    if m[1] in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                        d = f.read(5)
                        return int.from_bytes(d[3:5], "big"), int.from_bytes(d[1:3], "big")
                    f.seek(ln - 2, 1)
    except (OSError, ValueError):
        return None
    return None


def default_size(spec: dict) -> tuple[float, float]:
    """没给宽高时按内容定：生成节点看画幅，图片看原图比例，其余用默认。"""
    t = spec.get("type")
    if t == "video" and spec.get("gen") is not None:
        return gen_size((spec.get("gen") or {}).get("aspect") or DEFAULT_GEN["aspect"])
    f = spec.get("file") if isinstance(spec.get("file"), dict) else {}
    w0, h0 = f.get("w"), f.get("h")
    if t == "image" and not (w0 and h0) and UPLOADS and f.get("local"):
        d = image_dims(UPLOADS / Path(str(f["local"])).name)
        if d and d[0] and d[1]:
            w0, h0 = d
            f["w"], f["h"] = d
    if t == "image" and w0 and h0:
        return 240.0, float(min(430, max(110, round(240 * float(h0) / float(w0)))))
    if t == "video" and w0 and h0:
        k = (52000 / (float(w0) * float(h0))) ** 0.5
        return float(round(float(w0) * k)), float(round(float(h0) * k))
    return float(NODE_W.get(t, 240)), float(NODE_H.get(t, 200))


SOURCE_TYPES = ("image", "audio", "text")


def auto_place(doc: dict, t: str, after: list[str] | None = None,
               size: tuple[float, float] | None = None, gen: bool = False) -> tuple[float, float]:
    """没给坐标时自动找位置，撞了就往下挪：
    素材（图 / 音 / 文本 / 现成视频）竖着摞在最左边一列；生成节点摆在它的上游右边；
    其余摆在整张图的右侧。"""
    nodes = by_id(doc)
    w, h = size or (NODE_W.get(t, 240), NODE_H.get(t, 200))
    ups = [nodes[i] for i in (after or []) if i in nodes]
    real = [n for n in doc.get("nodes") or [] if n["type"] != "group"]
    is_src = t in SOURCE_TYPES or (t == "video" and not gen)
    if ups:
        x = max(u["x"] + u["w"] for u in ups) + 140
        y = min(u["y"] for u in ups)
    elif is_src and real:
        srcs = [n for n in real if n["type"] in SOURCE_TYPES or (n["type"] == "video" and not is_gen(n))]
        x = min(n["x"] for n in (srcs or real))
        y = (max(n["y"] + n["h"] for n in srcs) + 70) if srcs else min(n["y"] for n in real)
        if not srcs:
            x -= w + 140
    elif real:
        x = max(n["x"] + n["w"] for n in real) + 140
        y = min(n["y"] for n in real)
    else:
        x, y = 0.0, 0.0
    for _ in range(200):
        if not _overlaps(doc, x, y, w, h):
            break
        y += 70 if is_src else h + 80
    return round(x, 1), round(y, 1)


def create_node(doc: dict, spec: dict, actor: str = "user") -> dict:
    t = spec.get("type")
    if t not in NODE_TYPES:
        raise CanvasError(f"不认识的节点类型：{t}（可选 {'/'.join(NODE_TYPES)}）")
    refs = [r for r in (spec.get("refs") or []) if isinstance(r, (str, dict))]
    ref_ids = [(r if isinstance(r, str) else r.get("node") or "") for r in refs]
    n = dict(spec)
    n["id"] = str(spec.get("id") or "") or new_id(doc)
    if n["id"] in by_id(doc):
        raise CanvasError(f"节点 id 已存在：{n['id']}")
    n["title"] = unique_title(doc, str(spec.get("title") or "").strip() or next_title(doc, t))
    if t == "video" and spec.get("gen") is None and not spec.get("file"):
        n["gen"] = {}            # 没给文件的视频节点就是生成节点
    if n.get("gen") is not None:
        # 从上一条片子接下来的：画幅 / 画质 / 极速档没写就跟上游走，免得续接时画幅对不上
        up = next((by_id(doc)[i] for i in ref_ids if is_gen(by_id(doc).get(i))), None)
        if up:
            n["gen"] = dict(n["gen"])
            for k in ("aspect", "quality", "fast"):
                n["gen"].setdefault(k, up["gen"][k])
    if isinstance(n.get("file"), dict):
        n["file"] = dict(n["file"])
    if "w" not in spec or "h" not in spec:
        dw, dh = default_size(n)
        n.setdefault("w", dw)
        n.setdefault("h", dh)
    if "x" not in spec or "y" not in spec:
        n["x"], n["y"] = auto_place(doc, t, ref_ids, (n["w"], n["h"]), n.get("gen") is not None)
    n["by"] = actor
    n["created"] = n["updated"] = _now()
    for k in SERVER_FIELDS:
        n.pop(k, None)
    node = normalize_node(n)
    doc["nodes"].append(node)
    for r in refs:
        rid = r if isinstance(r, str) else r.get("node")
        role = None if isinstance(r, str) else r.get("role")
        add_edge(doc, rid, node["id"], role)
    return node


def edit_node(doc: dict, nid: str, patch: dict, actor: str = "user") -> dict:
    nodes = by_id(doc)
    if nid not in nodes:
        raise CanvasError(f"没有这个节点：{nid}", "not_found")
    n = nodes[nid]
    patch = {k: v for k, v in (patch or {}).items() if k not in SERVER_FIELDS + ("id", "type")}
    if "gen" in patch and isinstance(patch["gen"], dict):
        patch["gen"] = dict(n.get("gen") or {}, **patch["gen"])
    if "title" in patch:
        patch["title"] = unique_title(doc, str(patch["title"]).strip() or n["title"], skip=nid)
    merged = dict(n, **patch, updated=_now(), by=actor)
    if (is_gen(n) and "w" not in patch and "h" not in patch
            and (merged.get("gen") or {}).get("aspect") != (n.get("gen") or {}).get("aspect")):
        merged["w"], merged["h"] = gen_size(merged["gen"].get("aspect") or "16:9")   # 换画幅跟着换形状
    new = normalize_node(merged)
    doc["nodes"][doc["nodes"].index(n)] = new
    return new


def delete_nodes(doc: dict, ids: list[str]) -> list[str]:
    ids = set(ids)
    gone = [n["id"] for n in doc["nodes"] if n["id"] in ids]
    doc["nodes"] = [n for n in doc["nodes"] if n["id"] not in ids]
    doc["edges"] = [e for e in doc["edges"] if e["from"] not in ids and e["to"] not in ids]
    return gone


# ---------- 排版（和网页「布局」下拉同一套算法） ----------

HEAD = 26                       # 卡片上方标题行的高度，排版时算进外框，标题不会压到上一行
LAYOUTS = {"smart": "智能布局", "grid": "排成宫格", "row": "排成一行", "col": "排成一列"}


def _center_in(n: dict, g: dict) -> bool:
    cx, cy = n["x"] + n["w"] / 2, n["y"] + n["h"] / 2
    return g["x"] < cx < g["x"] + g["w"] and g["y"] < cy < g["y"] + g["h"]


def group_members(doc: dict, g: dict) -> list[dict]:
    """编组框里的节点（中心点落在框内就算），和网页拖编组时一起走的是同一批。"""
    return [n for n in doc["nodes"] if n["type"] != "group" and n["id"] != g["id"] and _center_in(n, g)]


def layout(doc: dict, ids: list[str] | None = None, kind: str = "smart") -> dict:
    """把节点排整齐。``ids`` 为空就排整张图（智能布局只排不在编组里的节点）。

    - ``smart`` 按连线从左到右：没有上游的在第一列，每往下游一层右移一列，同列按原来的上下顺序摞
    - ``grid`` / ``row`` / ``col`` 宫格 / 一行 / 一列，按阅读顺序（先上后下、同行从左到右）

    选中的编组连同框里的节点一起挪（宫格 / 行 / 列）；返回 ``{"kind", "moved": [挪过的 id]}``。"""
    if kind not in LAYOUTS:
        raise CanvasError(f"不认识的排法：{kind}（可选 {'/'.join(LAYOUTS)}）")
    nodes = by_id(doc)
    miss = [i for i in ids or [] if i not in nodes]
    if miss:
        raise CanvasError("没有这些节点：" + "、".join(miss), "not_found")
    groups = [n for n in doc["nodes"] if n["type"] == "group"]
    moved: list[str] = []

    if kind == "smart":
        if ids:
            pool = [nodes[i] for i in ids if nodes[i]["type"] != "group"]
        else:
            pool = [n for n in doc["nodes"] if n["type"] != "group" and not any(_center_in(n, g) for g in groups)]
        if len(pool) < 2:
            raise CanvasError("至少要两个节点才用得着排（编组里的节点不参与整张图的智能布局）")
        inside = {n["id"] for n in pool}
        depth: dict[str, int] = {}

        def dep(i: str, trail: frozenset = frozenset()) -> int:
            if i in depth:
                return depth[i]
            ups = [e["from"] for e in doc["edges"] if e["to"] == i and e["from"] in inside and e["from"] not in trail]
            depth[i] = max((dep(u, trail | {i}) + 1 for u in ups), default=0)
            return depth[i]
        for n in pool:
            dep(n["id"])
        x = min(n["x"] for n in pool)
        y0 = min(n["y"] - HEAD for n in pool)
        for k in sorted(set(depth.values())):
            col = sorted((n for n in pool if depth[n["id"]] == k), key=lambda n: n["y"])
            y = y0 + HEAD
            for n in col:
                if (n["x"], n["y"]) != (round(x), round(y)):
                    moved.append(n["id"])
                n["x"], n["y"] = float(round(x)), float(round(y))
                y += n["h"] + HEAD + 44
            x += max(n["w"] for n in col) + 140
        return {"kind": kind, "moved": moved, **(_overlap_note(doc, pool) if ids else {})}

    picked_nodes = [nodes[i] for i in ids] if ids else [n for n in doc["nodes"]
                                                       if not any(_center_in(n, g) for g in groups if g is not n)]
    owned = {g["id"]: group_members(doc, g) for g in picked_nodes if g["type"] == "group"}
    kid_ids = {c["id"] for kids in owned.values() for c in kids}
    units = []
    for n in picked_nodes:
        if n["id"] in kid_ids:
            continue
        t = 30 if n["type"] == "group" else HEAD
        units.append({"n": n, "kids": owned.get(n["id"], []), "x": n["x"], "y": n["y"] - t, "w": n["w"], "h": n["h"] + t})
    if len(units) < 2:
        raise CanvasError("至少要两个节点才用得着排")
    X1, Y1 = min(u["x"] for u in units), min(u["y"] for u in units)
    GX, GY = 60, 44
    to: list[tuple[dict, float, float]] = []
    if kind == "row":
        p = X1
        for u in sorted(units, key=lambda u: (u["x"], u["y"])):
            to.append((u, p, Y1))
            p += u["w"] + GX
    elif kind == "col":
        p = Y1
        for u in sorted(units, key=lambda u: (u["y"], u["x"])):
            to.append((u, X1, p))
            p += u["h"] + GY
    else:                                       # grid
        rows: list[list[dict]] = []
        for u in sorted(units, key=lambda u: u["y"] + u["h"] / 2):
            r = rows[-1] if rows else None
            if r and (u["y"] + u["h"] / 2) - (r[0]["y"] + r[0]["h"] / 2) < r[0]["h"] / 2:
                r.append(u)
            else:
                rows.append([u])
        seq = [u for r in rows for u in sorted(r, key=lambda u: u["x"])]
        cols = math.ceil(math.sqrt(len(seq)))
        cw: dict[int, float] = {}
        rh: dict[int, float] = {}
        for i, u in enumerate(seq):
            c, r = i % cols, i // cols
            cw[c] = max(cw.get(c, 0), u["w"])
            rh[r] = max(rh.get(r, 0), u["h"])
        for i, u in enumerate(seq):
            c, r = i % cols, i // cols
            to.append((u, X1 + sum(cw[k] for k in range(c)) + c * GX, Y1 + sum(rh[k] for k in range(r)) + r * GY))
    for u, x, y in to:
        dx, dy = round(x - u["x"]), round(y - u["y"])
        if not dx and not dy:
            continue
        for m in [u["n"], *u["kids"]]:
            m["x"], m["y"] = float(m["x"] + dx), float(m["y"] + dy)
            moved.append(m["id"])
    return {"kind": kind, "moved": moved, **_overlap_note(doc, [u["n"] for u in units] + [k for u in units for k in u["kids"]])}


def _overlap_note(doc: dict, mine: list[dict]) -> dict:
    """只排了一部分节点时，排完可能压到没参与的节点上：列出来，让调用方知道要不要再排整张图。"""
    ids = {n["id"] for n in mine}
    hit = []
    for a in mine:
        if a["type"] == "group":
            continue
        for b in doc["nodes"]:
            if b["id"] in ids or b["type"] == "group":
                continue
            if (a["x"] < b["x"] + b["w"] and a["x"] + a["w"] > b["x"]
                    and a["y"] - HEAD < b["y"] + b["h"] and a["y"] + a["h"] > b["y"] - HEAD):
                hit.append(f"{a['title']} ↔ {b['title']}")
    return {"overlaps": hit[:20], "hint": "排完和没参与排版的节点叠在一起了，可以不带 node_ids 再排一次整张图"} if hit else {}


def default_role(doc: dict, src: dict, dst: dict) -> str:
    if dst["type"] == "timeline":
        return "clip"
    roles = SRC_ROLES[kind_of(src)]
    if src["type"] == "image" and is_gen(dst) and dst["gen"]["mode"] == "i2v":
        have = {e["role"] for e, _ in inputs_of(doc, dst["id"])}
        return "last" if "first" in have else "first"
    return roles[0]


def add_edge(doc: dict, src_id: str, dst_id: str, role: str | None = None,
             audio: bool = False) -> dict:
    nodes = by_id(doc)
    if src_id not in nodes or dst_id not in nodes:
        raise CanvasError(f"连线两头的节点不存在：{src_id} → {dst_id}", "not_found")
    if src_id == dst_id:
        raise CanvasError("不能自己连自己。")
    src, dst = nodes[src_id], nodes[dst_id]
    if src["type"] in ("group", "timeline"):
        raise CanvasError(f"「{TYPE_CN[src['type']]}」不能当上游。")
    if dst["type"] == "timeline":
        if src["type"] != "video":
            raise CanvasError("时间线只收视频节点。")
    elif not is_gen(dst):
        raise CanvasError("只能连进「视频生成节点」或「时间线」——素材节点不接收输入。")
    if _reaches(doc, dst_id, src_id):
        raise CanvasError("这样连会成环：下游的片子反过来成了上游的素材。")
    role = role or default_role(doc, src, dst)
    allowed = ["clip"] if dst["type"] == "timeline" else SRC_ROLES[kind_of(src)]
    if role not in allowed:
        raise CanvasError(f"「{src['title']}」连进来只能当：" + "、".join(ROLES[r] for r in allowed)
                          + f"（{'/'.join(allowed)}）")
    for e in doc["edges"]:
        if e["from"] == src_id and e["to"] == dst_id:
            e["role"] = role
            return e
    e = normalize_edge({"id": new_id(doc, "e"), "from": src_id, "to": dst_id,
                        "role": role, "audio": audio})
    doc["edges"].append(e)
    return e


def _reaches(doc: dict, a: str, b: str) -> bool:
    """从 a 顺着连线往下游能不能走到 b。"""
    seen, stack = set(), [a]
    while stack:
        cur = stack.pop()
        if cur == b:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        stack.extend(e["to"] for e in doc["edges"] if e["from"] == cur)
    return False


def apply_patch(doc: dict, body: dict, actor: str = "user") -> dict:
    """网页的增量保存：改过的节点整份发上来、删掉的只发 id。服务端字段一律保留服务端的。"""
    nodes = by_id(doc)
    changed = []
    for raw in body.get("upsert_nodes") or []:
        if not isinstance(raw, dict) or raw.get("type") not in NODE_TYPES or not raw.get("id"):
            continue
        old = nodes.get(raw["id"])
        n = dict(raw)
        for k in SERVER_FIELDS:
            n.pop(k, None)
            if old and k in old:
                n[k] = old[k]
        n["updated"] = _now()
        n["by"] = actor                     # 谁最后动过它：页面上 AI 改过的节点会亮一下
        if not old:
            n["created"] = n["updated"]
            doc["nodes"].append(normalize_node(n))
        else:
            doc["nodes"][doc["nodes"].index(old)] = normalize_node(n)
        changed.append(raw["id"])
    gone = delete_nodes(doc, [str(x) for x in body.get("delete_nodes") or []])
    ids = {n["id"] for n in doc["nodes"]}
    eids = {e["id"]: e for e in doc["edges"]}
    for raw in body.get("upsert_edges") or []:
        if not isinstance(raw, dict) or raw.get("from") not in ids or raw.get("to") not in ids:
            continue
        e = normalize_edge(raw)
        if not e["id"]:
            e["id"] = new_id(doc, "e")
        if e["id"] in eids:
            doc["edges"][doc["edges"].index(eids[e["id"]])] = e
        else:
            doc["edges"].append(e)
    dels = {str(x) for x in body.get("delete_edges") or []}
    doc["edges"] = [e for e in doc["edges"] if e["id"] not in dels]
    if isinstance(body.get("edge_order"), list):          # 时间线里调了片段顺序
        order = {eid: i for i, eid in enumerate(body["edge_order"])}
        doc["edges"].sort(key=lambda e: order.get(e["id"], 10 ** 6))
    return {"changed": changed, "deleted": gone}


# ---------- 编译：节点 → 出片参数 ----------

_AT_RE = re.compile(r"@\[([^\]\n]{1,60})\]")


def effective_mode(doc: dict, node: dict) -> str:
    m = node["gen"]["mode"]
    if m != "auto":
        return m
    roles = [(e["role"], kind_of(src)) for e, src in inputs_of(doc, node["id"])]
    if any(r == "ref" for r, _ in roles):
        return "r2v"
    if any(r in ("first", "last", "lastframe") for r, _ in roles):
        return "i2v"
    return "t2v"


def compile_node(doc: dict, nid: str) -> dict:
    """纯函数：不传文件、不抽帧。返回这条片子会怎么出 + 拦截 / 提醒。

    返回 {mode, inputs:[{edge, node, role, tag, use}], prompt, params, problems, warnings, eta}。
    params 里生成节点当上游的那几项（尾帧 / 参考视频 / 接力）先留占位，materialize() 时再落实。
    """
    nodes = by_id(doc)
    node = nodes.get(nid)
    if not is_gen(node):
        raise CanvasError("这个节点不是视频生成节点。", "bad_input")
    g = node["gen"]
    mode = effective_mode(doc, node)
    problems, warnings = [], []
    cnt = {"image": 0, "video": 0, "audio": 0}
    tags: dict[str, str] = {}
    texts, ins = [], []
    first = last = guide = chain = None
    for e, src in inputs_of(doc, nid):
        role, k = e["role"], kind_of(src)
        item = {"edge": e["id"], "node": src["id"], "title": src["title"], "role": role,
                "kind": k, "tag": "", "use": True}
        if role == "text":
            if (src.get("text") or "").strip():
                texts.append(src["text"].strip())
            else:
                item["use"] = False
                warnings.append(f"文本「{src['title']}」是空的")
        elif role in ("ref", "lastframe") and mode == "r2v":
            kind = "image" if (src["type"] == "image" or role == "lastframe") else src["type"]
            if kind not in cnt:
                kind = "video"
            cnt[kind] += 1
            cap = amod.PER_CLIP_MAX[kind]
            if cnt[kind] > cap:
                item["use"] = False
                problems.append(f"参考{amod.KIND_LABEL[kind]}超过单段上限 {cap} 个（「{src['title']}」）")
            else:
                item["tag"] = {"image": "Picture", "video": "Video", "audio": "Audio"}[kind] \
                    + f" {cnt[kind]}"
                tags[src["title"]] = f"<{item['tag']}>"
        elif role == "ref":
            item["use"] = False
            warnings.append(f"「{src['title']}」是参考素材，{MODE_CN[mode]}模式用不上——"
                            f"要用就把玩法切到「参考生」或「自动」")
        elif role in ("first", "lastframe"):
            if mode != "i2v":
                item["use"] = False
                warnings.append(f"「{src['title']}」当首帧只在图生模式生效")
            elif first:
                item["use"] = False
                warnings.append(f"首帧只能有一张，「{src['title']}」被忽略")
            else:
                first = item
        elif role == "last":
            if mode != "i2v":
                item["use"] = False
                warnings.append(f"「{src['title']}」当尾帧只在图生模式生效")
            elif last:
                item["use"] = False
                warnings.append(f"尾帧只能有一张，「{src['title']}」被忽略")
            else:
                last = item
        elif role == "guide":
            if guide:
                item["use"] = False
                warnings.append("配音驱动只能有一条，多的被忽略")
            else:
                guide = item
        elif role == "chain":
            if chain:
                item["use"] = False
                warnings.append("只能接力一条上游")
            else:
                chain = item
        # 上游是生成节点：要等它出片
        if item["use"] and k == "video_gen" and role != "text":
            pk = picked(src)
            if not pk:
                item["pending"] = True
                warnings.append(f"上游「{src['title']}」还没出片，会等它出完再跑")
            elif role == "chain" and not int(pk.get("slot") or 0):
                problems.append(f"「{src['title']}」选中的那版没存接力槽位（没装接力插件时出的），"
                                f"改成「尾帧续接」或重抽一版")
        if item["use"] and k in ("image", "audio", "video_asset") and not (src.get("file") or {}).get("name"):
            problems.append(f"「{src['title']}」还没有文件，先上传")
        ins.append(item)

    def sub(m):
        t = m.group(1).strip()
        if t in tags:
            return tags[t]
        if t in {i["title"] for i in ins}:
            return t                         # 首帧 / 配音这类没有编号的，留个名字
        warnings.append(f"提示词里的 @[{t}] 不是这条片子的参考（先把它连进来）")
        return t

    body = _AT_RE.sub(sub, g["prompt"]).strip()
    prompt = "\n\n".join(texts + ([body] if body else [])).strip()
    if not prompt:
        problems.append("提示词是空的 —— H3 靠它决定画面、台词和声音")
    if mode == "i2v" and not (first or last):
        problems.append("图生模式至少要连一张首帧或尾帧（或连一条上游片子当「尾帧续接」）")
    if mode == "r2v" and not any(cnt.values()):
        problems.append("参考生至少要连 1 份参考素材（图 / 视频 / 音频）")
    dense = sum(len(re.sub(r"\s", "", d)) for d in re.findall(r"<d>(?:\[[^\]]*\])?(.*?)</d>", prompt, re.S))
    if dense and dense / max(1.0, g["seconds"]) > 6:
        warnings.append(f"台词 {dense} 字 / {g['seconds']:g} 秒，超过 6 字/秒会念不完——拉长时长或删台词")
    if re.search(r"\b(logo|sign|subtitle|caption)s?\b|字幕|招牌", prompt, re.I):
        warnings.append("提示词里有字幕 / 招牌 / logo —— H3 画面文字必崩，能删就删")

    params = {
        "mode": mode, "prompt": prompt, "seconds": g["seconds"], "aspect": g["aspect"],
        "quality": g["quality"], "seed": g["seed"],
        "turbo": g["fast"], "sparse": g["sparse"], "sage": False,
        "steps": g["steps"], "ref_image_size": "match",
        "ref_images": [], "ref_videos": [], "ref_audios": [],
    }
    return {"mode": mode, "inputs": ins, "prompt": prompt, "params": params,
            "problems": problems, "warnings": warnings, "tags": tags,
            "eta": eta_seconds(params)}


def eta_seconds(p: dict) -> int:
    """预计耗时（4090 实测换算，和生成页同一套系数）。"""
    rate = (wfmod.SIZES.get(p.get("quality")) or wfmod.SIZES["high"])["rate"]
    fast = bool(p.get("turbo"))
    steps = (6 if p.get("mode") in ("t2v", "i2v") else 8) if fast else int(p.get("steps") or 25)
    accel = (1 if p.get("sage") else 1.5) * (0.54 if p.get("sparse") and p.get("quality") == "high" else 1)
    mins = float(p.get("seconds") or 5) * rate * (steps / 25) * accel + (1.5 if fast else 0.6)
    return int(round(max(1.0, mins) * 60))


def review(doc: dict) -> dict:
    """整张画布的体检：每个生成节点能不能跑、要提醒什么。"""
    out = {}
    for n in doc.get("nodes") or []:
        if is_gen(n):
            try:
                c = compile_node(doc, n["id"])
                out[n["id"]] = {"mode": c["mode"], "problems": c["problems"],
                                "warnings": c["warnings"], "eta": c["eta"],
                                "tags": {i["node"]: i["tag"] for i in c["inputs"] if i["tag"]},
                                "prompt": c["prompt"]}
            except CanvasError as e:
                out[n["id"]] = {"problems": [str(e)], "warnings": []}
    return out


# ---------- 落实：上传、抽帧（出片前在后台线程里做） ----------


def last_frame(video: Path, dest: Path) -> bool:
    ff = shutil.which("ffmpeg")
    if not ff:
        return False
    try:
        r = subprocess.run([ff, "-v", "error", "-sseof", "-0.08", "-i", str(video),
                            "-frames:v", "1", "-q:v", "2", "-y", str(dest)],
                           capture_output=True, timeout=60)
        if r.returncode != 0 or not dest.exists() or dest.stat().st_size == 0:
            r = subprocess.run([ff, "-v", "error", "-i", str(video), "-vf", "reverse",
                                "-frames:v", "1", "-q:v", "2", "-y", str(dest)],
                               capture_output=True, timeout=120)
        return dest.exists() and dest.stat().st_size > 0
    except (subprocess.SubprocessError, OSError):
        return False


def frame_asset(cfg: dict, proj: Path, upload_dir: Path, file: str) -> dict:
    """取一条成片的最后一帧，落进 uploads/ 并传给 ComfyUI（传不上也先留本地，出片时补传）。"""
    src = (proj / file).resolve()
    if not str(src).startswith(str(proj.resolve())) or not src.exists():
        raise CanvasError(f"成片不在了：{file}", "not_found")
    upload_dir.mkdir(parents=True, exist_ok=True)
    dest = upload_dir / f"{int(time.time() * 1000)}_lastframe_{Path(file).stem}.png"
    if not last_frame(src, dest):
        raise CanvasError("抽尾帧失败：本机要装 ffmpeg。", "env")
    try:
        up = amod.push(cfg, dest, "image")
        name, warn = up["comfy"], ""
    except Exception as e:  # noqa: BLE001  ComfyUI 暂时不在也能先放上画布
        name, warn = dest.name, f"还没传给 ComfyUI（{e}），出片时自动补传"
    return {"name": name, "preview": f"/uploads/{dest.name}", "local": dest.name, "warn": warn}


def video_asset(cfg: dict, proj: Path, upload_dir: Path, file: str) -> str:
    """一条成片当参考视频：复制进 uploads/、按参考视频规格转好、传给 ComfyUI，返回那边的文件名。"""
    src = proj / file
    if not src.exists():
        raise CanvasError(f"成片不在了：{file}", "not_found")
    local = amod.stage_local(upload_dir, src)
    try:
        return amod.push(cfg, local, "video")["comfy"]
    except Exception:  # noqa: BLE001
        return local.name


def materialize(cfg: dict, proj: Path, upload_dir: Path, doc: dict, nid: str,
                log=print) -> tuple[dict, dict]:
    """compile + 把上游成片变成 ComfyUI 认得的输入。返回 (params, 需要回写到上游产物上的缓存)。"""
    c = compile_node(doc, nid)
    if c["problems"]:
        raise CanvasError("；".join(c["problems"]), "blocked")
    nodes = by_id(doc)
    p = dict(c["params"])
    cache: dict = {}
    for it in c["inputs"]:
        if not it["use"] or it["role"] == "text":
            continue
        src = nodes[it["node"]]
        f = src.get("file") or {}
        role = it["role"]
        if it["kind"] == "video_gen":
            pk = picked(src)
            if not pk:
                raise CanvasError(f"上游「{src['title']}」还没出片", "pending")
            if role == "lastframe":
                fa = pk.get("lastframe") or {}
                if not fa.get("name"):
                    log(f"抽「{src['title']}」的尾帧 …")
                    fa = frame_asset(cfg, proj, upload_dir, pk["file"])
                    cache.setdefault(src["id"], {})[pk["file"]] = {"lastframe": fa}
                if c["mode"] == "i2v":
                    p["first_frame"] = fa["name"]
                else:
                    p["ref_images"].append(fa["name"])
            elif role == "ref":
                name = pk.get("ref_video") or ""
                if not name:
                    log(f"把「{src['title']}」传给 ComfyUI 当参考视频 …")
                    name = video_asset(cfg, proj, upload_dir, pk["file"])
                    cache.setdefault(src["id"], {})[pk["file"]] = {"ref_video": name}
                edge = next(e for e in doc["edges"] if e["id"] == it["edge"])
                p["ref_videos"].append({"file": name, "audio": bool(edge.get("audio"))})
            elif role == "chain":
                p["chain"] = {"slot": int(pk.get("slot") or 0), "ctx": wfmod.CHAIN_CTX}
            continue
        name = f.get("name") or ""
        if role == "ref":
            if src["type"] == "image":
                p["ref_images"].append(name)
            elif src["type"] == "audio":
                p["ref_audios"].append(name)
            else:
                edge = next(e for e in doc["edges"] if e["id"] == it["edge"])
                p["ref_videos"].append({"file": name, "audio": bool(edge.get("audio"))})
        elif role == "first":
            p["first_frame"] = name
        elif role == "last":
            p["last_frame"] = name
        elif role == "guide":
            p["guide_audio"] = name
    p["project"] = proj.name
    return p, cache


# ---------- 时间线拼片 ----------


def timeline_clips(doc: dict, nid: str, proj: Path, upload_dir: Path) -> tuple[list[dict], list[str]]:
    files, missing = [], []
    for e, src in inputs_of(doc, nid):
        if is_gen(src):
            pk = picked(src)
            if pk and (proj / pk["file"]).exists():
                files.append({"path": proj / pk["file"], "title": src["title"],
                              "seconds": pk.get("seconds") or 0, "file": pk["file"]})
            else:
                missing.append(src["title"])
        elif (src.get("file") or {}).get("local") and (upload_dir / src["file"]["local"]).exists():
            files.append({"path": upload_dir / src["file"]["local"], "title": src["title"],
                          "seconds": src["file"].get("dur") or 0, "file": src["file"]["local"]})
        else:
            missing.append(src["title"])
    return files, missing


def stitch(proj: Path, files: list[dict]) -> str:
    if not shutil.which("ffmpeg"):
        raise CanvasError("拼接需要 ffmpeg，本机没装。", "env")
    if len(files) < 2:
        raise CanvasError("时间线上至少要有两段出好的片子才能拼。")
    lst = proj / "_canvas_concat.txt"
    lst.write_text("".join(f"file '{str(f['path']).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n"
                           for f in files), "utf-8")
    name = f"成片_画布_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
    dest = proj / name
    base = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst)]
    r = None
    for tail in (["-c", "copy", str(dest)],
                 ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p",
                  "-c:a", "aac", "-b:a", "192k", str(dest)]):
        r = subprocess.run(base + tail, capture_output=True, text=True, timeout=3600)
        if r.returncode == 0 and dest.exists() and dest.stat().st_size > 0:
            lst.unlink(missing_ok=True)
            return name
    lst.unlink(missing_ok=True)
    raise CanvasError(f"ffmpeg 拼接失败：{(r.stderr if r else '')[-400:]}", "failed")


# ---------- 从导演方案铺到画布 ----------


def import_director(doc: dict, plan: dict, actor: str = "user") -> dict:
    """把导演页的素材库 + 分镜表铺成节点图：素材一列、片段一行、最后接一条时间线。

    片段节点照搬导演页的提示词，<Picture N> 这类编号换回 @[素材标题]（连线顺序＝原 use 顺序，
    出片时编回去的号和原来一样）。
    """
    pool = plan.get("pool") or []
    clips = plan.get("clips") or []
    if not pool and not clips:
        raise CanvasError("导演页还没有素材和分镜，没东西可铺。")
    x0 = max([n["x"] + n["w"] for n in doc["nodes"]] or [-120]) + 120
    y = 0.0
    made, aid = [], {}
    if (plan.get("script") or "").strip():
        t = create_node(doc, {"type": "text", "title": "剧本", "text": plan["script"],
                              "x": x0, "y": y, "h": 220}, actor)
        made.append(t["id"])
        y += 300
    for a in pool:
        t = a.get("kind")
        if t not in ("image", "audio", "video"):
            continue
        n = create_node(doc, {
            "type": t, "title": a.get("label") or a.get("id"), "note": a.get("note") or "",
            "x": x0, "y": y,
            "file": {"name": a.get("comfy") or a.get("local"), "preview": a.get("preview"),
                     "local": a.get("local"), "spec": a.get("spec")}}, actor)
        aid[a["id"]] = n["id"]
        made.append(n["id"])
        y += n["h"] + 70
    col_w = max([n["w"] for n in doc["nodes"] if n["id"] in made] or [280])
    cx0 = x0 + col_w + 160
    cx, cy, row_h = cx0, 0.0, 0.0
    prev = None
    clip_nodes = []
    titles = {n["id"]: n["title"] for n in doc["nodes"]}
    kinds = {a["id"]: a.get("kind") for a in pool}
    for c in clips:
        takes = c.get("takes") or ([{"file": c["file"], "seed": c.get("seed"), "slot": c.get("slot"),
                                     "seconds": c.get("seconds")}] if c.get("file") else [])
        # 导演页的 <Picture N> 按本段 use 里同类素材的顺序编号 —— 换回 @[标题]，画布上改名、增删参考都不会错号
        tagmap, cnt = {}, {"image": 0, "video": 0, "audio": 0}
        for uid in c.get("use") or []:
            k = kinds.get(uid)
            if k in cnt and uid in aid:
                cnt[k] += 1
                tagmap[f"<{ {'image': 'Picture', 'video': 'Video', 'audio': 'Audio'}[k]} {cnt[k]}>"] = \
                    f"@[{titles[aid[uid]]}]"
        prompt = re.sub(r"<(Picture|Video|Audio) (\d+)>", lambda m: tagmap.get(m.group(0), m.group(0)),
                        c.get("prompt") or "")
        n = create_node(doc, {
            "type": "video", "title": f"{int(c.get('idx') or 0):02d} {c.get('title') or ''}".strip(),
            "note": c.get("beat") or "", "x": cx, "y": cy,
            "gen": {"mode": "r2v", "prompt": prompt, "seconds": c.get("seconds") or 8,
                    "aspect": plan.get("aspect") or "16:9", "quality": plan.get("quality") or "high",
                    "fast": bool(plan.get("turbo")), "sparse": bool(plan.get("sparse")),
                    "steps": plan.get("steps") or wfmod.DEFAULT_STEPS, "seed": 0}}, actor)
        n["outputs"] = [dict(t, at=t.get("at") or "") for t in takes if t.get("file")]
        n["pick"] = int(c.get("take") or 0) if n["outputs"] else 0
        for uid in c.get("use") or []:
            if uid in aid:
                add_edge(doc, aid[uid], n["id"], "ref",
                         audio=bool(next((a.get("use_audio") for a in pool if a["id"] == uid), False)))
        if c.get("chain") and prev:
            try:
                add_edge(doc, prev, n["id"], "chain")
            except CanvasError:
                pass
        prev = n["id"]
        clip_nodes.append(n["id"])
        made.append(n["id"])
        cx += n["w"] + 130
        row_h = max(row_h, n["h"])
        if len(clip_nodes) % 4 == 0:
            cx, cy, row_h = cx0, cy + row_h + 110, 0.0
    if len(clip_nodes) >= 2:
        cn = [n for n in doc["nodes"] if n["id"] in clip_nodes]      # 时间线摆在片段的右边，连线一路向右
        tl = create_node(doc, {"type": "timeline", "title": "时间线",
                               "x": max(n["x"] + n["w"] for n in cn) + 160, "y": 0.0}, actor)
        for cid in clip_nodes:
            add_edge(doc, cid, tl["id"], "clip")
        made.append(tl["id"])
    return {"created": made, "assets": len(aid), "clips": len(clip_nodes)}


# ---------- 排队执行 ----------


class CanvasRunner:
    """画布的出片队列：一次一条，等显卡空了就跑下一条。

    显卡被生成页（job）或导演页（run）占着时只等不抢；排在后面的片子要是依赖前面那条的
    成片（尾帧续接 / 接力 / 参考视频），会等前面那条出完再跑。
    每个提交有一个 submit_id：同一个 id 重复提交不会再排一次（AI 断线重试不重复花显卡）。
    """

    def __init__(self, job, run, state: dict, output_dir: Path, upload_dir: Path):
        self.job, self.run, self.state = job, run, state
        self.output_dir, self.upload_dir = output_dir, upload_dir
        global UPLOADS
        UPLOADS = upload_dir
        self.lock = threading.Condition()
        self.queue: list[dict] = []
        self.ops: dict[str, dict] = {}
        self.cur: dict | None = None
        self.wait_note = ""
        self._thread: threading.Thread | None = None

    # -- 对外 --

    def enqueue(self, proj: Path, ids: list[str], submit_ids: list[str] | None = None,
                actor: str = "user") -> list[dict]:
        doc = load(proj)
        nodes = by_id(doc)
        recs = []
        for i, nid in enumerate(ids):
            node = nodes.get(nid)
            if not node:
                raise CanvasError(f"没有这个节点：{nid}", "not_found")
            sid = (submit_ids[i] if submit_ids and i < len(submit_ids) and submit_ids[i] else "") \
                or f"s_{int(time.time() * 1000):x}{random.randint(0, 0xfff):03x}"
            with self.lock:
                if sid in self.ops:                    # 幂等：同一个 submit_id 只排一次
                    recs.append(dict(self.ops[sid], duplicate=True))
                    continue
                busy = next((r for r in self.queue + ([self.cur] if self.cur else [])
                             if r["node"] == nid and r["project"] == proj.name), None)
                if busy:
                    recs.append(dict(busy, duplicate=True))
                    continue
            if node["type"] == "timeline":
                kind = "stitch"
            elif is_gen(node):
                kind = "gen"
                c = compile_node(doc, nid)
                if c["problems"]:
                    raise CanvasError(f"「{node['title']}」还不能跑：" + "；".join(c["problems"]),
                                      "blocked", node=nid)
            else:
                raise CanvasError(f"「{node['title']}」是素材节点，没什么可跑的。")
            rec = {"submit_id": sid, "project": proj.name, "node": nid, "title": node["title"],
                   "kind": kind, "state": "queued", "error": "", "queued_at": _now(),
                   "started_at": "", "ended_at": "", "outputs": [], "actor": actor,
                   "eta": compile_node(doc, nid)["eta"] if kind == "gen" else 30}
            with self.lock:
                self.ops[sid] = rec
                self.queue.append(rec)
                self.lock.notify_all()
            self._set_run(proj, nid, rec)
            recs.append(dict(rec))
        mutate(proj, lambda d: None, actor,
               f"排队出片：{'、'.join(r['title'] for r in recs if not r.get('duplicate'))}"
               if any(not r.get("duplicate") for r in recs) else "")
        self._ensure_thread()
        return recs

    def cancel(self, proj: Path, ids: list[str] | None = None, actor: str = "user") -> dict:
        dropped, stopping = [], ""
        with self.lock:
            keep = []
            for r in self.queue:
                if r["project"] == proj.name and (not ids or r["node"] in ids):
                    r["state"], r["ended_at"] = "canceled", _now()
                    dropped.append(r)
                else:
                    keep.append(r)
            self.queue = keep
            cur = self.cur
        for r in dropped:
            self._set_run(proj, r["node"], r)
        if cur and cur["project"] == proj.name and (not ids or cur["node"] in ids):
            stopping = cur["node"]
            if cur["kind"] == "gen":
                self.job.request_stop()
        mutate(proj, lambda d: None, actor,
               f"取消排队 {len(dropped)} 条" + ("，并中断正在跑的那条" if stopping else ""))
        return {"canceled": [r["node"] for r in dropped], "stopping": stopping}

    def op(self, submit_id: str, proj: Path | None = None) -> dict | None:
        with self.lock:
            r = self.ops.get(submit_id)
            if r:
                out = dict(r)
                if self.cur is r and r["kind"] == "gen":
                    s = self.job.snapshot()
                    out["progress"] = {"stage": s["stage"], "step": s["step"],
                                       "max_step": s["max_step"], "elapsed": s["elapsed"]}
                elif r["state"] == "queued":
                    out["ahead"] = self.queue.index(r) if r in self.queue else 0
                    out["waiting"] = self.wait_note
                return out
        # 服务重启过：内存里没有，去画布文件里找
        roots = [proj] if proj else [d for d in self.output_dir.iterdir() if d.is_dir()]
        for d in roots:
            for n in load(d).get("nodes") or []:
                run = n.get("run") or {}
                if run.get("submit_id") == submit_id:
                    out = dict(run, node=n["id"], project=d.name, title=n["title"])
                    if out.get("state") == "done" and not out.get("outputs") and n.get("outputs"):
                        out["outputs"] = [n["outputs"][-1]["file"]]   # 老记录没存产物名：run 只记最近一次提交，对应最新那版
                    return out
        return None

    def snapshot(self, proj: Path | None = None) -> dict:
        with self.lock:
            q = [dict(r) for r in self.queue if not proj or r["project"] == proj.name]
            cur = dict(self.cur) if self.cur else None
            note_ = self.wait_note
        live = None
        if cur and cur["kind"] == "gen":
            s = self.job.snapshot()
            live = {"node": cur["node"], "project": cur["project"], "stage": s["stage"],
                    "step": s["step"], "max_step": s["max_step"], "elapsed": s["elapsed"],
                    "eta": cur.get("eta", 0)}
        elif cur:
            live = {"node": cur["node"], "project": cur["project"], "stage": "拼接中",
                    "step": 0, "max_step": 0, "elapsed": 0, "eta": 30}
        return {"queue": q, "current": cur, "live": live, "waiting": note_,
                "busy": bool(cur or q)}

    def reconcile(self, proj: Path, doc: dict) -> dict:
        """服务重启后，画布上还标着「排队 / 运行中」的节点其实已经没人管了：标成中断。"""
        with self.lock:
            alive = set(self.ops)
        stale = [n for n in doc.get("nodes") or []
                 if (n.get("run") or {}).get("state") in ("queued", "running")
                 and (n["run"].get("submit_id") not in alive)]
        if not stale:
            return doc

        def fix(d):
            for n in d["nodes"]:
                r = n.get("run") or {}
                if r.get("state") in ("queued", "running") and r.get("submit_id") not in alive:
                    r.update(state="interrupted", ended_at=_now(),
                             error="工作台重启过，这条没跑完（ComfyUI 那边可能还在跑，"
                                   "跑完的片子会在画廊里；这里重新生成一次即可）")
        return mutate(proj, fix)["doc"]

    # -- 内部 --

    def _ensure_thread(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="canvas-runner")
        self._thread.start()

    def _set_run(self, proj: Path, nid: str, rec: dict, extra=None):
        keep = ("submit_id", "state", "error", "queued_at", "started_at", "ended_at", "eta", "kind", "outputs")

        def fn(d):
            for n in d["nodes"]:
                if n["id"] == nid:
                    n["run"] = {k: rec.get(k) for k in keep}
                    if extra:
                        extra(d, n)
        try:
            mutate(proj, fn)
        except OSError:
            pass

    def _gpu_busy(self) -> str:
        if self.run.running:
            return "导演页在批量出片，等它跑完"
        if self.job.snapshot().get("running"):
            return "生成页有一条在跑，等它跑完"
        return ""

    def _ready(self, rec: dict) -> str:
        """这一条的上游成片齐了没有：齐了返回 ''，在等返回 'wait'，上游失败返回原因。"""
        proj = self.output_dir / rec["project"]
        doc = load(proj)
        nodes = by_id(doc)
        if rec["node"] not in nodes:
            return "节点已被删除"
        for e, src in inputs_of(doc, rec["node"]):
            if not is_gen(src) or e["role"] == "text":
                continue
            if picked(src):
                continue
            pend = next((r for r in self.queue + ([self.cur] if self.cur else [])
                         if r["node"] == src["id"] and r["project"] == rec["project"]), None)
            if pend:
                return "wait"
            if rec["kind"] == "stitch":
                continue                 # 时间线缺段只提醒、照拼
            return f"上游「{src['title']}」没有成片"
        return ""

    def _loop(self):
        while True:
            with self.lock:
                while not self.queue:
                    self.wait_note = ""
                    self.lock.wait()
            busy = self._gpu_busy()
            with self.lock:
                self.wait_note = busy
            if busy:
                time.sleep(2)
                continue
            rec, fail = None, ""
            with self.lock:
                for r in list(self.queue):
                    why = self._ready(r)
                    if why == "wait":
                        continue
                    rec, fail = r, why
                    self.queue.remove(r)
                    self.cur = r
                    break
                if rec is None:
                    self.wait_note = "在等上游出片"
            if rec is None:
                time.sleep(2)
                continue
            proj = self.output_dir / rec["project"]
            try:
                if fail:
                    raise CanvasError(fail, "pending")
                rec.update(state="running", started_at=_now())
                self._set_run(proj, rec["node"], rec)
                if rec["kind"] == "stitch":
                    self._do_stitch(proj, rec)
                else:
                    self._do_gen(proj, rec)
            except Exception as e:  # noqa: BLE001  失败写回节点，页面上看得到原因
                rec.update(state="failed", error=str(e), ended_at=_now())
                self._set_run(proj, rec["node"], rec)
                mutate(proj, lambda d: None, "system", f"「{rec['title']}」失败：{str(e)[:120]}")
            finally:
                with self.lock:
                    self.cur = None

    def _do_gen(self, proj: Path, rec: dict):
        cfg = self.state["cfg"]
        doc = load(proj)
        params, cache = materialize(cfg, proj, self.upload_dir, doc, rec["node"],
                                    log=self.job.log)
        if cache:
            def keep_cache(d):
                for n in d["nodes"]:
                    for o in n.get("outputs") or []:
                        o.update((cache.get(n["id"]) or {}).get(o.get("file"), {}))
            mutate(proj, keep_cache)
        done = threading.Event()
        box: dict = {}

        def on_done(result, error):
            box["result"], box["error"] = result, error
            done.set()

        for _ in range(30):              # 刚好撞上别人抢到显卡：等一下再试
            try:
                self.job.start(cfg, params, on_done=on_done)
                break
            except RuntimeError:
                time.sleep(2)
        else:
            raise CanvasError("显卡一直被占着，没能开跑。", "busy")
        done.wait()
        if box.get("error"):
            raise CanvasError(box["error"], "failed")
        entries = box.get("result") or []
        if not entries:
            raise CanvasError("任务结束但没有产物（可能被中断了）", "failed")
        outs = [{"file": x["file"], "at": x.get("at"), "seed": x.get("seed"), "secs": x.get("secs"),
                 "slot": x.get("slot"), "seconds": x.get("seconds"), "size": x.get("size"),
                 "mode": x.get("mode")} for x in entries]
        rec.update(state="done", ended_at=_now(), outputs=[o["file"] for o in outs])

        def attach(d, n):
            n.setdefault("outputs", []).extend(outs)
            n["pick"] = len(n["outputs"]) - 1
        self._set_run(proj, rec["node"], rec, extra=attach)
        mutate(proj, lambda d: None, "system",
               f"「{rec['title']}」出片完成（{outs[-1]['file']}，{int(outs[-1].get('secs') or 0)} 秒）")

    def _do_stitch(self, proj: Path, rec: dict):
        doc = load(proj)
        files, missing = timeline_clips(doc, rec["node"], proj, self.upload_dir)
        name = stitch(proj, files)
        total = round(sum(float(f.get("seconds") or 0) for f in files), 1)
        result = {"file": name, "at": _now(), "seconds": total, "missing": missing,
                  "clips": [{"title": f["title"], "file": f["file"]} for f in files]}
        (proj / name).with_suffix(".json").write_text(
            json.dumps(result, ensure_ascii=False, indent=2), "utf-8")
        rec.update(state="done", ended_at=_now(), outputs=[name])

        def attach(d, n):
            n["result"] = result
            n.setdefault("outputs", []).append({"file": name, "at": result["at"], "seconds": total})
        self._set_run(proj, rec["node"], rec, extra=attach)
        mutate(proj, lambda d: None, "system",
               f"「{rec['title']}」拼好了：{name}（{total:g} 秒"
               + (f"，缺 {'、'.join(missing)}" if missing else "") + "）")


# ---------- 摘要（给 briefing / AI 看） ----------


def summary(doc: dict) -> dict:
    nodes = doc.get("nodes") or []
    gens = [n for n in nodes if is_gen(n)]
    st = lambda n: (n.get("run") or {}).get("state") or ("done" if n.get("outputs") else "idle")  # noqa: E731
    return {
        "rev": doc.get("rev", 0), "nodes": len(nodes), "edges": len(doc.get("edges") or []),
        "by_type": {t: sum(1 for n in nodes if n["type"] == t) for t in NODE_TYPES
                    if any(n["type"] == t for n in nodes)},
        "videos": {"total": len(gens), "done": sum(1 for n in gens if n.get("outputs")),
                   "running": sum(1 for n in gens if st(n) == "running"),
                   "queued": sum(1 for n in gens if st(n) == "queued"),
                   "failed": sum(1 for n in gens if st(n) in ("failed", "interrupted"))},
        "updated": doc.get("updated", ""),
    }


def node_brief(doc: dict, n: dict, rv: dict | None = None) -> dict:
    """node ls / show 的精简视图：AI 选节点、核对状态够用，不带整段提示词以外的杂项。"""
    out = {"id": n["id"], "type": n["type"], "title": n["title"],
           "x": n["x"], "y": n["y"]}
    if n.get("note"):
        out["note"] = n["note"][:200]
    if n.get("file"):
        out["file"] = n["file"].get("name")
    if n["type"] == "text":
        out["text"] = (n.get("text") or "")[:200]
    if is_gen(n):
        g = n["gen"]
        out["gen"] = {k: g[k] for k in ("mode", "seconds", "aspect", "quality", "fast", "sparse")}
        out["prompt"] = g["prompt"][:400]
        out["outputs"] = [o["file"] for o in n.get("outputs") or []]
        out["pick"] = n.get("pick", 0)
        if rv:
            out["effective_mode"] = rv.get("mode")
            out["problems"] = rv.get("problems") or []
            out["warnings"] = rv.get("warnings") or []
            out["eta_seconds"] = rv.get("eta")
    if n["type"] == "timeline":
        out["result"] = (n.get("result") or {}).get("file", "")
    if n.get("run"):
        out["run"] = {k: n["run"].get(k) for k in ("submit_id", "state", "error", "ended_at")}
    out["inputs"] = [{"from": e["from"], "role": e["role"], "edge": e["id"]}
                     for e in doc.get("edges") or [] if e["to"] == n["id"]]
    return out
