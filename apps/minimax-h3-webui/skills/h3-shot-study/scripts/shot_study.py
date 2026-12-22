#!/usr/bin/env python3
"""拉片工具：把一条成片拆成逐镜头的分析表，并把每条标注和像素/声音证据对账。

只用 Python 标准库 + ffmpeg / ffprobe，任何目录下直接跑，不装依赖。

分工是这份工具的全部前提：**能量的都由代码量，模型只判它该判的。**

    切点        ← ffmpeg 场景分数曲线（seed 一次抽全，调阈值不用重跑）
    时长        ← 切点相减，两位小数
    运动量      ← 逐帧差分曲线的区间中位数（两端剔除，避开切点尖峰）
    响度        ← 音频 RMS 曲线的区间中位数（H3 音画一体，声音也是证据）
    景别 / 类别 / 运镜 / 画面 ← 只有这四件事交给模型
    对不对      ← 15 道质量门逐条对账

子命令：seed / cuts / frames / sheet / recut / validate / render / export
`python3 shot_study.py -h` 看用法；每个子命令 `-h` 看参数。
"""
from __future__ import annotations

import argparse
import html
import json
import math
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent

# ---------- 参数 ----------

DEFAULT_PARAMS = {
    "sceneThreshold": 0.3,      # 场景分数超过它算一刀；越低切得越碎
    "minShotSeconds": 0.3,      # 短于它的碎片并进上一镜（闪帧、字幕跳变）
    "boundaryTolerance": 0.05,  # 相邻镜头首尾相接的容差（秒）
    "endTolerance": 0.25,       # 末镜收尾对片长的容差（秒）
    "cutTolerance": 0.1,        # 镜头边界对齐 seedCuts / manualCuts 的容差（秒）
    "staticMaxMotion": 1.5,     # 实测运动低于它 = 画面几乎没动
    "busyMinMotion": 12,        # 高于它 = 动得厉害（固定机位只提示不拦）
    "motionGateMinSeconds": 1,  # 短于它的镜头采样点太少，运动门不查
    "silentMaxDb": -45,         # 响度低于它（dBFS）= 这一镜基本无声
    "loudMinDb": -30,           # 高于它 = 有明显声音
    "minFrameChars": 12,        # 画面描述最少几个字
    "trackHz": 5,               # 运动 / 响度曲线的采样率
    "frameDir": "frames",
}

# 景别：depth 决定节奏带的深浅（越近越深），color 是报告里的色标
SIZES = {
    "none":          {"zh": "无景别", "en": "n/a",              "depth": 0.06, "color": "#e6e3e1"},
    "extreme-wide":  {"zh": "大远景", "en": "extreme wide",     "depth": 0.2,  "color": "#f5c9bf"},
    "wide":          {"zh": "全景",   "en": "wide",             "depth": 0.34, "color": "#f2ab9b"},
    "medium-wide":   {"zh": "中全景", "en": "medium wide",      "depth": 0.47, "color": "#ef8b75"},
    "medium":        {"zh": "中景",   "en": "medium",           "depth": 0.6,  "color": "#ec6a4e"},
    "medium-close":  {"zh": "中近景", "en": "medium close-up",  "depth": 0.72, "color": "#e14a2a"},
    "close":         {"zh": "特写",   "en": "close-up",         "depth": 0.86, "color": "#b93518"},
    "extreme-close": {"zh": "大特写", "en": "extreme close-up", "depth": 1.0,  "color": "#7d2410"},
}

# 类别：这一镜在片子里干什么活。evidence = 写这个类别必须交出的证据
CATEGORIES = {
    "establishing": {"zh": "定场",     "en": "establishing"},
    "subject":      {"zh": "主体",     "en": "subject"},
    "dialogue":     {"zh": "对话",     "en": "dialogue",     "evidence": "audio"},
    "reaction":     {"zh": "反应",     "en": "reaction",     "evidence": "subjects"},
    "insert":       {"zh": "插入特写", "en": "insert"},
    "pov":          {"zh": "主观",     "en": "POV"},
    "empty":        {"zh": "空镜",     "en": "empty",        "evidence": "no-subjects"},
    "product":      {"zh": "产品展示", "en": "product"},
    "text-card":    {"zh": "字卡",     "en": "text card",    "evidence": "onscreenText"},
    "transition":   {"zh": "转场镜头", "en": "transition"},
    "archive":      {"zh": "引用素材", "en": "archive"},
}

# 运镜：键名与 H3 官方运镜词一一对应（写提示词时直接换成英文词即可）。
# motion 是这种运镜在像素上必然留下的痕迹：
#   still  固定——没有大主体运动时帧间差接近 0
#   subtle 轻微 / 局部——不设门，实测值给人看
#   strong 整幅画面必然移动——实测接近 0 一定是判错了（运动门只拦这一向）
CAMERAS = {
    "static":        {"zh": "固定",     "en": "Static Shot",     "motion": "still"},
    "push-in":       {"zh": "推",       "en": "Push In",         "motion": "strong"},
    "pull-out":      {"zh": "拉",       "en": "Pull Out",        "motion": "strong"},
    "zoom-in":       {"zh": "变焦推",   "en": "Zoom In",         "motion": "strong"},
    "zoom-out":      {"zh": "变焦拉",   "en": "Zoom Out",        "motion": "strong"},
    "pan-left":      {"zh": "左摇",     "en": "Pan Left",        "motion": "strong"},
    "pan-right":     {"zh": "右摇",     "en": "Pan Right",       "motion": "strong"},
    "tilt-up":       {"zh": "上摇",     "en": "Tilt Up",         "motion": "strong"},
    "tilt-down":     {"zh": "下摇",     "en": "Tilt Down",       "motion": "strong"},
    "truck-left":    {"zh": "左移",     "en": "Truck Left",      "motion": "strong"},
    "truck-right":   {"zh": "右移",     "en": "Truck Right",     "motion": "strong"},
    "pedestal-up":   {"zh": "升",       "en": "Pedestal Up",     "motion": "strong"},
    "pedestal-down": {"zh": "降",       "en": "Pedestal Down",   "motion": "strong"},
    "tracking":      {"zh": "跟拍",     "en": "Tracking Shot",   "motion": "strong"},
    "arc":           {"zh": "环绕",     "en": "Arc Shot",        "motion": "strong"},
    "whip-pan":      {"zh": "甩镜",     "en": "Whip Pan",        "motion": "strong"},
    "handheld":      {"zh": "手持微晃", "en": "Shake Slightly",  "motion": "subtle"},
    "shake":         {"zh": "剧烈晃动", "en": "Shake Strongly",  "motion": "strong"},
    "rack-focus":    {"zh": "变焦点",   "en": "Rack Focus",      "motion": "subtle"},
    "micro-push":    {"zh": "微推",     "en": "Slow Push In",    "motion": "subtle"},
    "roll":          {"zh": "旋转",     "en": "Roll",            "motion": "strong"},
    "drone":         {"zh": "航拍移动", "en": "Aerial Tracking", "motion": "strong"},
}

TRANSITIONS = {
    "cut":       {"zh": "硬切",     "en": "cut"},
    "dissolve":  {"zh": "叠化",     "en": "dissolve"},
    "fade-in":   {"zh": "淡入",     "en": "fade in"},
    "fade-out":  {"zh": "淡出",     "en": "fade out"},
    "whip":      {"zh": "甩切",     "en": "whip"},
    "match-cut": {"zh": "匹配剪辑", "en": "match cut"},
    "wipe":      {"zh": "划像",     "en": "wipe"},
    "morph":     {"zh": "特效转场", "en": "morph"},
}

# 画面描述里的空话：既不能核对也不能复现，等于没写
VAGUE_WORDS = ["氛围感", "高级感", "视觉冲击", "令人", "唯美", "美不胜收", "大气磅礴",
               "震撼人心", "画面感十足", "很美", "非常美", "精美绝伦", "赏心悦目", "引人入胜",
               "电影感", "质感拉满"]
FILLER_OPENERS = [re.compile(p) for p in (r"^这一?个?镜头", r"^本镜头?", r"^该镜头", r"^此镜头", r"^画面[是为]")]

GATE_LABELS = {
    "timeline": "时间轴连续", "duration": "时长自洽", "numbering": "镜号纪律",
    "size": "景别枚举", "category": "类别枚举", "camera": "运镜枚举", "transition": "转场枚举",
    "frame-text": "画面描述可核对", "dedup": "画面描述不重复", "subjects": "主体对账",
    "category-evidence": "类别要有证据", "motion": "运镜实测对账", "audio-evidence": "对话必有声",
    "boundary": "边界来自检测", "frames": "关键帧齐全",
}

I18N = {
    "zh": {
        "title": "拉片报告", "shots": "镜头数", "total": "总时长", "avg": "平均镜长", "median": "中位镜长",
        "range": "最短 / 最长", "rate": "每分钟切次", "pace": "镜头节奏带",
        "paceHint": "宽度 = 时长 · 深浅 = 景别远近 · 点击跳到该镜",
        "table": "镜头表", "gates": "质量门", "size": "景别", "category": "类别", "camera": "运镜",
        "frame": "画面", "subjects": "主体", "text": "画面文字", "audio": "声音", "motion": "实测运动",
        "loud": "实测响度", "transition": "转场", "note": "备注", "sec": "秒", "sound": "有声", "mute": "无声",
        "pass": "通过", "fail": "未通过", "skip": "跳过", "hints": "提示（不拦）",
        "gatePassed": "项通过", "gateFailed": "项未通过", "gateSkipped": "项跳过", "hintCount": "条提示",
        "player": "原片", "choose": "选本地视频", "videoMissing": "原片没加载——点右边选本地文件",
        "mismatch": "所选视频的时长和报告对不上，确认一下文件", "current": "当前镜头", "noShot": "此刻没有镜头",
        "help": "播放时同步高亮镜头 · 点镜头跳转 · 点关键帧看大图",
        "search": "搜镜号、画面、台词、人物…", "viewList": "列表", "viewCards": "卡片",
        "sortTime": "按时间", "sortLong": "时长 · 长→短", "sortShort": "时长 · 短→长",
        "all": "全部", "other": "其他", "noMatch": "没有匹配的镜头", "showing": "显示",
        "frameA": "首帧", "frameB": "尾帧", "export": "导出 JSON",
        "dist": "分布", "distHint": "占比按时长算，不按镜头数", "cast": "出场人物", "castHint": "点人物筛出他的全部镜头",
        "quality": "质量检查", "qualityHint": "时间轴、关键帧、每条标注都由脚本确定性对账",
        "lightbox": "← → 切换首尾帧 · ESC 关闭", "noscript": "报告需要 JavaScript；原始数据在同目录的 shots.json / shots.md。",
    },
    "en": {
        "title": "Shot Study", "shots": "Shots", "total": "Runtime", "avg": "Avg shot", "median": "Median shot",
        "range": "Min / Max", "rate": "Cuts per min", "pace": "Pace strip",
        "paceHint": "width = duration · shade = shot size · click to jump",
        "table": "Shot list", "gates": "Quality gates", "size": "Size", "category": "Category", "camera": "Camera",
        "frame": "Frame", "subjects": "Subjects", "text": "On-screen text", "audio": "Audio", "motion": "Measured motion",
        "loud": "Loudness", "transition": "Transition", "note": "Note", "sec": "s", "sound": "with audio", "mute": "silent",
        "pass": "pass", "fail": "fail", "skip": "skipped", "hints": "Hints (not blocking)",
        "gatePassed": "passed", "gateFailed": "failed", "gateSkipped": "skipped", "hintCount": "hints",
        "player": "Source", "choose": "Pick local file", "videoMissing": "Source not loaded — pick a local file",
        "mismatch": "Selected video does not match the report duration", "current": "Current shot", "noShot": "No shot here",
        "help": "Playback highlights the current shot · click a shot to jump · click a frame to enlarge",
        "search": "Search no., frame, dialogue, cast…", "viewList": "List", "viewCards": "Cards",
        "sortTime": "Timeline", "sortLong": "Duration · long → short", "sortShort": "Duration · short → long",
        "all": "All", "other": "Other", "noMatch": "No shots match", "showing": "Showing",
        "frameA": "first", "frameB": "last", "export": "Export JSON",
        "dist": "Distribution", "distHint": "share is by runtime, not shot count", "cast": "Cast", "castHint": "click to filter",
        "quality": "Quality", "qualityHint": "timeline, keyframes and every annotation are checked deterministically",
        "lightbox": "← → first/last frame · ESC to close", "noscript": "This report needs JavaScript; raw data is in shots.json / shots.md.",
    },
}


# ---------- 小工具 ----------

def r2(x: float) -> float:
    return round(float(x) * 100) / 100


def r1(x: float) -> float:
    return round(float(x) * 10) / 10


def shot_no(i: int) -> str:
    return f"S{i + 1:02d}"


def fmt_time(sec: float) -> str:
    s = max(0.0, float(sec or 0))
    m = int(s // 60)
    return f"{m:02d}:{s - m * 60:05.2f}"


def params_of(doc: dict) -> dict:
    p = dict(DEFAULT_PARAMS)
    p.update(doc.get("params") or {})
    return p


def label(table: dict, key: str, lang: str = "zh") -> str:
    item = table.get(key or "")
    return item[lang if lang in ("zh", "en") else "zh"] if item else (key or "—")


def median(values: list) -> float | None:
    vals = sorted(v for v in values if isinstance(v, (int, float)) and math.isfinite(v))
    if not vals:
        return None
    n = len(vals)
    return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


# ---------- ffmpeg 层：能量出来的都在这里量 ----------

def run(binary: str, args: list) -> str:
    if not shutil.which(binary):
        raise SystemExit(f"没找到 {binary}。macOS：brew install ffmpeg｜Windows：winget install Gyan.FFmpeg")
    r = subprocess.run([binary, *args], capture_output=True, text=True, errors="replace")
    if r.returncode != 0:
        raise SystemExit(f"{binary} 失败：{(r.stderr or '')[-600:]}")
    return r.stdout


def probe(video: str) -> dict:
    """ffprobe：片长、帧率、分辨率、有没有声音。"""
    out = run("ffprobe", ["-v", "error", "-print_format", "json",
                          "-show_entries", "format=duration",
                          "-show_entries", "stream=codec_type,codec_name,width,height,r_frame_rate", video])
    j = json.loads(out or "{}")
    streams = j.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    if not v:
        raise SystemExit(f"{video} 里没有视频流")
    num, _, den = str(v.get("r_frame_rate") or "0/1").partition("/")
    fps = r2(float(num) / float(den)) if den and float(den) else 0
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    g = math.gcd(w, h) or 1
    return {
        "durationSeconds": r2(float((j.get("format") or {}).get("duration") or 0)),
        "fps": fps, "width": w, "height": h,
        "aspect": f"{w // g}:{h // g}" if w and h else "",
        "codec": v.get("codec_name") or "",
        "hasAudio": any(s.get("codec_type") == "audio" for s in streams),
    }


_PTS = re.compile(r"pts_time:([0-9.]+)")
_SCENE = re.compile(r"lavfi\.scene_score=([0-9.]+)")
_YAVG = re.compile(r"signalstats\.YAVG=([0-9.]+)")
_RMS = re.compile(r"lavfi\.astats\.Overall\.RMS_level=(-?[0-9.]+|-inf|inf|nan)")


def scene_curve(video: str, keep_from: float = 0.02) -> list:
    """每一帧的场景分数（与前一帧的差异）。一次抽全，切点从这条曲线上按阈值取——
    调阈值就是本地过滤，不用再跑 ffmpeg。只存 ≥ keep_from 的点，其余视为 0。"""
    out = run("ffmpeg", ["-v", "error", "-i", video, "-an",
                         "-vf", "scale=320:-2,select='gte(scene,0)',metadata=print:file=-",
                         "-f", "null", "-"])
    pts = None
    curve = []
    for line in out.splitlines():
        m = _PTS.search(line)
        if m:
            pts = float(m.group(1))
            continue
        m = _SCENE.search(line)
        if m and pts is not None:
            score = float(m.group(1))
            if score >= keep_from:
                curve.append([r2(pts), round(score, 3)])
    return curve


def cuts_from_scene(curve: list, threshold: float) -> list:
    return [t for t, score in curve if score > threshold]


def motion_track(video: str, hz: int) -> list:
    """逐帧差分曲线：每秒 hz 个点，值越大画面变化越剧烈。"""
    out = run("ffmpeg", ["-v", "error", "-i", video, "-an",
                         "-vf", f"fps={hz},scale=64:36,tblend=all_mode=difference,signalstats,"
                                "metadata=print:file=-:key=lavfi.signalstats.YAVG",
                         "-f", "null", "-"])
    return [r1(float(m.group(1))) for m in _YAVG.finditer(out)]


def audio_track(video: str, hz: int) -> list:
    """音频响度曲线：每秒 hz 个 RMS（dBFS）。静音记 -99。"""
    n = 16000 // hz
    out = run("ffmpeg", ["-v", "error", "-i", video, "-vn",
                         "-af", f"aresample=16000,aformat=channel_layouts=mono,asetnsamples=n={n},"
                                "astats=metadata=1:reset=1,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
                         "-f", "null", "-"])
    vals = []
    for m in _RMS.finditer(out):
        v = m.group(1)
        vals.append(-99.0 if v in ("-inf", "nan", "inf") else max(-99.0, r1(float(v))))
    return vals


def window_median(values: list, hz: int, start: float, end: float) -> float | None:
    """一段区间的曲线中位数。两端各切掉一小段——切点那一帧的差分必然爆表，
    不剔掉每个镜头看起来都在动。剔除量按镜长自适应，短镜也能拿到值。"""
    if not values or not hz:
        return None
    span = end - start
    if span <= 0:
        return None
    edge = min(0.4, max(0.1, span * 0.15))
    lo = max(0, math.ceil((start + edge) * hz))
    hi = max(0, math.floor((end - edge) * hz))
    piece = values[lo:hi + 1]
    m = median(piece)
    return None if m is None else r2(m)


def measure(track: dict | None, start: float, end: float) -> tuple:
    """(实测运动, 实测响度)。track 没有对应曲线就给 None。"""
    if not track:
        return None, None
    hz = int(track.get("hz") or 0)
    mo = window_median(track.get("values") or [], hz, start, end)
    au = window_median(track.get("audio") or [], hz, start, end)
    return mo, (None if au is None else r1(au))


# ---------- seed：把视频拆成工作底稿 ----------

def blank_shot(i: int, start: float, end: float, track: dict | None) -> dict:
    mo, au = measure(track, start, end)
    return {"id": shot_no(i), "start": r2(start), "end": r2(end), "seconds": r2(end - start),
            "motion": mo, "loudness": au,
            "size": "", "category": "", "camera": "", "transitionIn": "cut",
            "subjects": [], "frame": "", "onscreenText": "", "audio": ""}


def build_seed(meta: dict, cuts: list, track: dict | None, source: str = "", title: str = "",
               params: dict | None = None) -> dict:
    p = dict(DEFAULT_PARAMS)
    p.update(params or {})
    total = float(meta["durationSeconds"])
    raw = sorted({r2(t) for t in cuts if 0 < t < total})
    # 短于 minShotSeconds 的碎片并进上一镜：闪帧、字幕跳变、转场中间帧是检测噪声不是剪辑意图。
    # 并掉的切点仍留在 seedCuts 里备查。
    bounds = [0.0]
    for t in raw:
        if t - bounds[-1] >= p["minShotSeconds"]:
            bounds.append(t)
    if len(bounds) > 1 and total - bounds[-1] < p["minShotSeconds"]:
        bounds.pop()
    bounds.append(total)
    shots = [blank_shot(i, bounds[i], bounds[i + 1], track) for i in range(len(bounds) - 1)]
    return {"source": source, "title": title, "lang": "zh", "meta": meta,
            "params": params or {}, "seedCuts": raw, "manualCuts": [], "cast": [], "shots": shots}


# ---------- recut：补刀与并刀 ----------

def recut(doc: dict, splits: list | None = None, merges: list | None = None, track: dict | None = None) -> dict:
    """场景检测不是神：暗场对暗场、叠化、同机位换人会漏刀；手持、闪光、字幕跳变会多刀。
    补刀并刀是常规操作，但绝不能手改——一次 split 要动 id、start、end、seconds、motion
    和后面所有镜头的编号，手改必漏一处。这里把它做成确定性操作。
    边界没动过的镜头标注原样保留；被拆被并的镜头标注清空并在 note 里写明出身。"""
    p = params_of(doc)
    total = float((doc.get("meta") or {}).get("durationSeconds") or 0)
    old = doc.get("shots") or []
    tol = p["cutTolerance"]
    bounds = {0.0, total}
    for s in old:
        bounds.add(r2(s["start"]))
        bounds.add(r2(s["end"]))
    for t in merges or []:
        hit = next((b for b in bounds if b not in (0.0, total) and abs(b - t) <= tol), None)
        if hit is None:
            raise SystemExit(f"--merge {t}：这个时刻上没有镜头边界（容差 {tol} 秒）")
        bounds.discard(hit)
    for t in splits or []:
        at = r2(t)
        if not 0 < at < total:
            raise SystemExit(f"--split {t}：超出片长 0–{total}")
        if any(abs(b - at) <= tol for b in bounds):
            raise SystemExit(f"--split {t}：这里已经有一刀了")
        bounds.add(at)
    order = sorted(bounds)
    shots = []
    for i in range(len(order) - 1):
        start, end = order[i], order[i + 1]
        same = next((s for s in old if abs(float(s["start"]) - start) <= 0.011 and abs(float(s["end"]) - end) <= 0.011), None)
        if same:
            kept = dict(same)
            kept["id"] = shot_no(i)
            if track:
                kept["motion"], kept["loudness"] = measure(track, start, end)
            shots.append(kept)
            continue
        origin = [s["id"] for s in old if float(s["start"]) < end - 0.011 and float(s["end"]) > start + 0.011]
        fresh = blank_shot(i, start, end, track)
        fresh["note"] = f"边界变过（原 {'+'.join(origin) or '—'}），标注已清空，重看画面再填"
        shots.append(fresh)
    manual = sorted({r2(t) for t in [*(doc.get("manualCuts") or []), *(splits or [])]
                     if any(abs(b - r2(t)) <= 0.011 for b in order)})
    out = dict(doc)
    out["manualCuts"] = manual
    out["shots"] = shots
    return out


def suggest_cuts(doc: dict, track: dict, floor_ratio: float = 0.5, per_shot: int = 2) -> list:
    """疑似漏刀：每镜内部场景分数最高的几个时刻（低于阈值但不低于阈值的 floor_ratio 倍）。
    只是候选，是不是真的一刀要回去看画面。"""
    p = params_of(doc)
    thr = float(p["sceneThreshold"])
    curve = track.get("scene") or []
    out = []
    for s in doc.get("shots") or []:
        lo, hi = float(s["start"]) + 0.15, float(s["end"]) - 0.15
        cands = [(t, sc) for t, sc in curve if lo < t < hi and thr * floor_ratio <= sc <= thr]
        cands.sort(key=lambda x: -x[1])
        for t, sc in cands[:per_shot]:
            out.append({"shot": s["id"], "at": t, "score": sc})
    return sorted(out, key=lambda x: x["at"])


# ---------- 统计 ----------

def stats(doc: dict) -> dict:
    shots = doc.get("shots") or []
    secs = [float(s.get("seconds") or 0) for s in shots]
    total = r2(sum(secs))
    ordered = sorted(secs)

    def tally(key: str, table: dict) -> list:
        acc: dict = {}
        for s in shots:
            k = s.get(key) or "—"
            cur = acc.setdefault(k, {"key": k, "zh": label(table, k), "count": 0, "seconds": 0.0})
            cur["count"] += 1
            cur["seconds"] = r2(cur["seconds"] + float(s.get("seconds") or 0))
        return sorted(acc.values(), key=lambda x: -x["seconds"])

    return {
        "count": len(shots), "totalSeconds": total,
        "avgSeconds": r2(total / len(shots)) if shots else 0,
        "medianSeconds": r2(median(secs) or 0),
        "minSeconds": r2(ordered[0]) if ordered else 0,
        "maxSeconds": r2(ordered[-1]) if ordered else 0,
        "cutsPerMinute": r1(len(shots) / total * 60) if total else 0,
        "sizes": tally("size", SIZES), "categories": tally("category", CATEGORIES), "cameras": tally("camera", CAMERAS),
    }


# ---------- validate：15 道门，全是代码 ----------

def gate(gid: str, issues: list, skipped: str | None = None) -> dict:
    return {"id": gid, "label": GATE_LABELS.get(gid, gid), "ok": bool(skipped) or not issues,
            "skipped": skipped, "issues": issues}


def validate(doc: dict, track: dict | None = None, frame_dir: str | None = None) -> dict:
    p = params_of(doc)
    shots = doc.get("shots") or []
    meta = doc.get("meta") or {}
    total = float(meta.get("durationSeconds") or 0)
    gates, hints = [], []

    # 1 时间轴连续：按序、首尾相接、从 0 到片尾
    bad = [] if shots else ["没有任何镜头"]
    for i, s in enumerate(shots):
        try:
            start, end = float(s["start"]), float(s["end"])
        except (KeyError, TypeError, ValueError):
            bad.append(f"{s.get('id')}：start/end 不是数字")
            continue
        if end <= start:
            bad.append(f"{s['id']}：end({end}) 不大于 start({start})")
        if i == 0 and abs(start) > p["boundaryTolerance"]:
            bad.append(f"{s['id']}：首镜不是从 0.00 开始（{start}）")
        if i > 0:
            d = start - float(shots[i - 1]["end"])
            if abs(d) > p["boundaryTolerance"]:
                bad.append(f"{s['id']}：与上一镜之间{'漏了' if d > 0 else '重叠'} {r2(abs(d))} 秒")
        if i == len(shots) - 1 and total and abs(end - total) > p["endTolerance"]:
            bad.append(f"{s['id']}：末镜收在 {end}，片长 {total}，差 {r2(abs(end - total))} 秒")
    gates.append(gate("timeline", bad))

    # 2 时长自洽：seconds = end − start；短镜必须带 note
    bad = []
    for s in shots:
        try:
            want = r2(float(s["end"]) - float(s["start"]))
        except (KeyError, TypeError, ValueError):
            continue
        if abs(float(s.get("seconds") or 0) - want) > 0.011:
            bad.append(f"{s['id']}：seconds={s.get('seconds')}，end−start={want}")
        if 0 < want < p["minShotSeconds"] and not str(s.get("note") or "").strip():
            bad.append(f"{s['id']}：只有 {want} 秒（短于 {p['minShotSeconds']}），note 里要说明是闪切还是检测碎片")
    gates.append(gate("duration", bad))

    # 3 镜号纪律
    bad = [f"第 {i + 1} 个镜头的 id 是 {s.get('id') or '(空)'}，应为 {shot_no(i)}"
           for i, s in enumerate(shots) if s.get("id") != shot_no(i)]
    gates.append(gate("numbering", bad))

    # 4–6 三张词表
    for gid, table in (("size", SIZES), ("category", CATEGORIES), ("camera", CAMERAS)):
        bad = []
        for s in shots:
            v = s.get(gid)
            if not v:
                bad.append(f"{s['id']}：{GATE_LABELS[gid]}还没填")
            elif v not in table:
                bad.append(f"{s['id']}：{v} 不在词表里（可选：{' / '.join(table)}）")
        gates.append(gate(gid, bad))

    # 7 转场枚举：可省略，写了就得在表里
    bad = [f"{s['id']}：transitionIn={s['transitionIn']} 不在词表里"
           for s in shots if s.get("transitionIn") and s["transitionIn"] not in TRANSITIONS]
    gates.append(gate("transition", bad))

    # 8 画面描述可核对：非空、够长、没空话、不废话开头
    bad = []
    for s in shots:
        text = str(s.get("frame") or "").strip()
        if not text:
            bad.append(f"{s['id']}：画面描述是空的")
            continue
        n = len(re.sub(r"\s+", "", text))
        if n < p["minFrameChars"]:
            bad.append(f"{s['id']}：画面描述只有 {n} 字（至少 {p['minFrameChars']}）")
        vague = [w for w in VAGUE_WORDS if w in text]
        if vague:
            bad.append(f"{s['id']}：画面描述里有空话「{'」「'.join(vague)}」——换成看得见的东西")
        if any(rx.search(text) for rx in FILLER_OPENERS):
            bad.append(f"{s['id']}：画面描述用「这个镜头…」开头——每行都是镜头，直接写画面")
    gates.append(gate("frame-text", bad))

    # 9 画面描述不重复：整句照抄 = 没看第二眼
    bad, seen = [], {}
    for s in shots:
        text = str(s.get("frame") or "").strip()
        if not text:
            continue
        if text in seen:
            bad.append(f"{s['id']}：画面描述与 {seen[text]} 一字不差——同机位也要写出差别（动作进度、景别、谁在说）")
        else:
            seen[text] = s["id"]
    gates.append(gate("dedup", bad))

    # 10 主体对账
    cast = doc.get("cast") or []
    if not cast:
        gates.append(gate("subjects", [], "没有声明 cast，跳过（视为通过）"))
    else:
        ids = {c.get("id") for c in cast}
        bad = [f"{s['id']}：主体 {sub} 不在 cast 里" for s in shots for sub in (s.get("subjects") or []) if sub not in ids]
        gates.append(gate("subjects", bad))

    # 11 类别要有证据
    bad = []
    for s in shots:
        need = (CATEGORIES.get(s.get("category") or "") or {}).get("evidence")
        if not need:
            continue
        subs = s.get("subjects") or []
        if need == "audio" and not str(s.get("audio") or "").strip():
            bad.append(f"{s['id']}：类别是「对话」却没记台词（audio 空）")
        if need == "onscreenText" and not str(s.get("onscreenText") or "").strip():
            bad.append(f"{s['id']}：类别是「字卡」却没记画面文字（onscreenText 空）")
        if need == "subjects" and not subs:
            bad.append(f"{s['id']}：类别是「反应」却没写是谁在反应（subjects 空）")
        if need == "no-subjects" and subs:
            bad.append(f"{s['id']}：类别是「空镜」却写了主体 {'、'.join(subs)}")
    gates.append(gate("category-evidence", bad))

    # 12 运镜实测对账：只拦「声称大动、实测不动」；反向只提示（主体在动也会爆差分）
    if not track or not track.get("values"):
        gates.append(gate("motion", [], "没有给 --track，跳过（视为通过）"))
    else:
        bad = []
        for s in shots:
            move = CAMERAS.get(s.get("camera") or "")
            if not move or float(s.get("seconds") or 0) < p["motionGateMinSeconds"]:
                continue
            m = window_median(track["values"], int(track.get("hz") or 0), float(s["start"]), float(s["end"]))
            if m is None:
                continue
            if move["motion"] == "strong" and m < p["staticMaxMotion"]:
                bad.append(f"{s['id']}：写的是「{move['zh']}」，实测帧间变化只有 {m}（< {p['staticMaxMotion']}）——这一镜画面没动，重看")
            if move["motion"] == "still" and m > p["busyMinMotion"]:
                hints.append(f"{s['id']}：写的是「固定」，实测帧间变化 {m} 偏高——主体在动就对，机位在动要改运镜")
        gates.append(gate("motion", bad))

    # 13 对话必有声：H3 音画一体，声音是证据。只拦「写了对话、实测静音」；
    #    反向（有明显声音但 audio 空）只提示——可能是音乐或环境音，不一定是台词
    if not track or not track.get("audio"):
        gates.append(gate("audio-evidence", [], "没有响度曲线，跳过（视为通过）"))
    elif not meta.get("hasAudio", True):
        gates.append(gate("audio-evidence", [], "原片没有音轨，跳过（视为通过）"))
    else:
        bad, unlogged = [], []
        for s in shots:
            if float(s.get("seconds") or 0) < p["motionGateMinSeconds"]:
                continue
            db = window_median(track["audio"], int(track.get("hz") or 0), float(s["start"]), float(s["end"]))
            if db is None:
                continue
            if s.get("category") == "dialogue" and db < p["silentMaxDb"]:
                bad.append(f"{s['id']}：类别是「对话」，实测响度只有 {r1(db)} dBFS（基本无声）——不是对话，或切点错了")
            if db > p["loudMinDb"] and not str(s.get("audio") or "").strip():
                unlogged.append(s["id"])
        if unlogged:
            # 有配乐的片子几乎每镜都有声，逐镜刷屏没意义——合并成一条
            hints.append(f"这 {len(unlogged)} 镜实测有明显声音（> {p['loudMinDb']} dBFS）但 audio 是空的："
                         f"{'、'.join(unlogged)}——是台词、音效还是配乐，记一笔；全片铺底的配乐在 note 里写一次就行")
        gates.append(gate("audio-evidence", bad))

    # 14 边界来自检测：每个边界要么在 seedCuts 上，要么在 manualCuts 里声明
    seed_cuts = doc.get("seedCuts")
    if not seed_cuts:
        gates.append(gate("boundary", [], "文档里没有 seedCuts，跳过（视为通过）"))
    else:
        allowed = [0.0, total, *seed_cuts, *(doc.get("manualCuts") or [])]
        bad = [f"{s['id']}：起点 {s['start']} 既不在检测切点上，也没写进 manualCuts——自己加的刀要声明"
               for i, s in enumerate(shots) if i > 0 and not any(abs(a - float(s["start"])) <= p["cutTolerance"] for a in allowed)]
        gates.append(gate("boundary", bad))

    # 15 关键帧齐全
    if not frame_dir or not Path(frame_dir).is_dir():
        gates.append(gate("frames", [], f"{frame_dir}/ 不存在，跳过（视为通过）" if frame_dir else "没有检查关键帧目录，跳过（视为通过）"))
    else:
        bad = [f"{s['id']}：缺关键帧 {s['id']}a.jpg" for s in shots if not (Path(frame_dir) / f"{s['id']}a.jpg").exists()]
        gates.append(gate("frames", bad))

    failed = [g for g in gates if not g["ok"]]
    return {"gates": gates, "hints": hints, "ok": not failed, "failed": failed}


# ---------- export：拉片表 → 导演页分镜草稿 ----------

def export_clips(doc: dict, max_shots: int = 4, max_seconds: float = 15.0, min_seconds: float = 2.0) -> list:
    """把镜头按 H3 的硬规格分组成段：一段 ≤ max_shots 个镜头、≤ max_seconds 秒；
    定场镜、淡入、叠化起新段（那是剪辑意图里的段落感）；单镜超过 max_seconds 拆成接力段。
    产物是导演页 plan.clips 的骨架：use 留空等挑素材，prompt 留空等写提示词，
    beat 里是这几镜的全部拉片信息——写提示词的原料。"""
    shots = doc.get("shots") or []
    groups: list = []
    cur: list = []

    def flush() -> None:
        if cur:
            groups.append(list(cur))
            cur.clear()

    for s in shots:
        sec = float(s.get("seconds") or 0)
        if sec > max_seconds:
            flush()
            groups.append([s])          # 单独成组，下面拆接力
            continue
        if cur:
            used = sum(float(x.get("seconds") or 0) for x in cur)
            opens = s.get("category") == "establishing" or s.get("transitionIn") in ("fade-in", "dissolve")
            if len(cur) >= max_shots or used + sec > max_seconds or opens:
                flush()
        cur.append(s)
    flush()

    # 太短的尾组并回上一组（放得下才并）
    merged: list = []
    for g in groups:
        secs = sum(float(x.get("seconds") or 0) for x in g)
        if merged and secs < min_seconds and len(g) == 1 and float(g[0].get("seconds") or 0) <= max_seconds:
            prev = merged[-1]
            if len(prev) + 1 <= max_shots and sum(float(x.get("seconds") or 0) for x in prev) + secs <= max_seconds:
                prev.extend(g)
                continue
        merged.append(g)

    def describe(s: dict) -> str:
        parts = [f"{s['id']}（{fmt_time(s['start'])}–{fmt_time(s['end'])}，{s['seconds']}s）",
                 "·".join(x for x in (label(SIZES, s.get("size")), label(CAMERAS, s.get("camera")), label(CATEGORIES, s.get("category"))) if x != "—"),
                 f"：{s.get('frame') or ''}"]
        extra = []
        if s.get("subjects"):
            extra.append(f"人物 {'、'.join(s['subjects'])}")
        if s.get("onscreenText"):
            extra.append(f"画面文字「{s['onscreenText']}」")
        if s.get("audio"):
            extra.append(f"声音：{s['audio']}")
        if s.get("transitionIn") and s["transitionIn"] != "cut":
            extra.append(f"入点 {label(TRANSITIONS, s['transitionIn'])}")
        return "".join(parts) + ("｜" + "｜".join(extra) if extra else "")

    def title_of(s: dict) -> str:
        text = re.sub(r"[，。、；：！？,.;:!?\s「」『』()（）]", "", str(s.get("frame") or ""))
        return text[:6] or label(CATEGORIES, s.get("category"))

    clips: list = []
    for g in merged:
        secs = sum(float(x.get("seconds") or 0) for x in g)
        if len(g) == 1 and secs > max_seconds:
            # 一个长镜头拆成接力段：后续段 chain=true，每段都重复写死景别（接力锁不住景别）
            s = g[0]
            n = math.ceil(secs / max_seconds)
            each = secs / n
            for k in range(n):
                a, b = float(s["start"]) + each * k, float(s["start"]) + each * (k + 1)
                clips.append({
                    "idx": len(clips) + 1, "title": title_of(s), "seconds": r1(each), "shots": 1,
                    "chain": k > 0, "use": [],
                    "beat": f"同一镜头的第 {k + 1}/{n} 段（原片 {fmt_time(a)}–{fmt_time(b)}）。\n{describe(s)}",
                    "prompt": "", "status": "pending", "file": "", "error": "", "seed": 0, "secs": 0, "slot": 0,
                    "source_shots": [s["id"]],
                })
            continue
        beat = "\n".join(describe(s) for s in g)
        if secs < min_seconds:
            beat = f"原片这几镜合计只有 {r2(secs)} 秒，H3 一段最短 {min_seconds:g} 秒——按 {min_seconds:g} 秒写，或并进相邻段。\n" + beat
        clips.append({
            "idx": len(clips) + 1, "title": title_of(g[0]),
            "seconds": max(min_seconds, min(max_seconds, r1(secs))), "shots": len(g),
            "chain": False, "use": [],
            "beat": beat,
            "prompt": "", "status": "pending", "file": "", "error": "", "seed": 0, "secs": 0, "slot": 0,
            "source_shots": [s["id"] for s in g],
        })
    return clips


# ---------- render：Markdown 与 HTML 报告 ----------

def render_md(doc: dict, track: dict | None = None, frame_dir: str | None = None, lang: str = "zh") -> str:
    t = I18N["en" if lang == "en" else "zh"]
    st = stats(doc)
    v = validate(doc, track, frame_dir)
    name = doc.get("title") or doc.get("source") or t["title"]
    out = [f"# {name} · {t['title']}", ""]
    out.append(f"- {t['total']}：{st['totalSeconds']} {t['sec']}　{t['shots']}：{st['count']}　{t['rate']}：{st['cutsPerMinute']}")
    out.append(f"- {t['avg']}：{st['avgSeconds']} {t['sec']}　{t['median']}：{st['medianSeconds']} {t['sec']}　"
               f"{t['range']}：{st['minSeconds']} / {st['maxSeconds']} {t['sec']}")
    meta = doc.get("meta") or {}
    if meta:
        out.append(f"- {meta.get('width')}×{meta.get('height')}（{meta.get('aspect')}）· {meta.get('fps')} fps · "
                   f"{t['sound'] if meta.get('hasAudio') else t['mute']}")
    out.append("")
    for head, rows, table in ((t["size"], st["sizes"], SIZES), (t["category"], st["categories"], CATEGORIES), (t["camera"], st["cameras"], CAMERAS)):
        cells = [f"{label(table, r['key'], lang)} {r['count']} · {round(r['seconds'] / st['totalSeconds'] * 100) if st['totalSeconds'] else 0}%" for r in rows]
        out.append(f"**{head}**：{'　'.join(cells)}")
    out += ["", f"## {t['table']}", "",
            f"| # | {t['total']} | {t['sec']} | {t['size']} | {t['category']} | {t['camera']} | {t['frame']} | {t['subjects']} | {t['text']} | {t['audio']} | {t['motion']} |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]

    def cell(x) -> str:
        return str(x if x is not None else "").replace("|", "\\|").replace("\n", " ")

    for s in doc.get("shots") or []:
        out.append(f"| {s['id']} | {fmt_time(s['start'])}—{fmt_time(s['end'])} | {s['seconds']} | {label(SIZES, s.get('size'), lang)} | "
                   f"{label(CATEGORIES, s.get('category'), lang)} | {label(CAMERAS, s.get('camera'), lang)} | {cell(s.get('frame'))} | "
                   f"{cell('、'.join(s.get('subjects') or []))} | {cell(s.get('onscreenText'))} | {cell(s.get('audio'))} | "
                   f"{'' if s.get('motion') is None else s['motion']} |")
    out += ["", f"## {t['gates']}", ""]
    for g in v["gates"]:
        mark = "⊘" if g["skipped"] else ("✅" if g["ok"] else "❌")
        out.append(f"- {mark} **{g['label']}**" + (f"（{g['skipped']}）" if g["skipped"] else ""))
        out += [f"  - {i}" for i in g["issues"]]
    if v["hints"]:
        out += ["", f"## {t['hints']}", ""] + [f"- {h}" for h in v["hints"]]
    return "\n".join(out) + "\n"


def frames_present(doc: dict, frame_dir: str) -> dict:
    """每镜有哪几张关键帧在磁盘上：{"S01": "ab"}。"""
    d = Path(frame_dir)
    found: dict = {}
    if d.is_dir():
        for s in doc.get("shots") or []:
            found[s["id"]] = "".join(x for x in "ab" if (d / f"{s['id']}{x}.jpg").exists())
    return found


def portrait_of(doc: dict, cast_id: str, frames: dict) -> str | None:
    """人物头像取哪一镜：优先只有他一个人的镜头，其次景别越近越好，再次出场越早。"""
    cands = [s for s in doc.get("shots") or [] if cast_id in (s.get("subjects") or []) and "a" in frames.get(s["id"], "")]
    cands.sort(key=lambda s: (len(s.get("subjects") or []), -(SIZES.get(s.get("size") or "", {}).get("depth", 0)), float(s["start"])))
    return cands[0]["id"] if cands else None


def render_html(doc: dict, track: dict | None = None, frame_dir: str | None = None, lang: str = "zh",
                video: str | None = None) -> str:
    lang = "en" if lang == "en" else "zh"
    t = I18N[lang]
    frame_dir = frame_dir or params_of(doc)["frameDir"]
    st = stats(doc)
    v = validate(doc, track, frame_dir)
    frames = frames_present(doc, frame_dir)
    name = doc.get("title") or doc.get("source") or t["title"]
    cfg = {
        "lang": lang, "frameDir": frame_dir, "frames": frames,
        "portraits": {c["id"]: portrait_of(doc, c["id"], frames) for c in doc.get("cast") or [] if c.get("id")},
        "video": video if video is not None else (doc.get("source") or ""),
        "exportName": re.sub(r"\.[^.]+$", "", str(doc.get("source") or "shots")) + "-shots.json",
        "labels": {"sizes": {k: x[lang] for k, x in SIZES.items()}, "cats": {k: x[lang] for k, x in CATEGORIES.items()},
                   "cams": {k: x[lang] for k, x in CAMERAS.items()}, "trans": {k: x[lang] for k, x in TRANSITIONS.items()}},
        "colors": {k: x["color"] for k, x in SIZES.items()},
        "depth": {k: x["depth"] for k, x in SIZES.items()},
        "stats": st, "gates": v["gates"], "hints": v["hints"], "words": t,
    }
    payload = json.dumps(doc, ensure_ascii=False).replace("<", "\\u003c")
    cfg_json = json.dumps(cfg, ensure_ascii=False).replace("<", "\\u003c")
    css = (HERE / "report.css").read_text(encoding="utf-8")
    js = (HERE / "report.js").read_text(encoding="utf-8")
    return f"""<!doctype html>
<html lang="{'en' if lang == 'en' else 'zh-CN'}">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(name)} · {html.escape(t['title'])}</title>
<style>
{css}
</style>
</head>
<body>
<noscript><p class="noscript">{html.escape(t['noscript'])}</p></noscript>
<div id="app"></div>
<script id="shots-data" type="application/json">{payload}</script>
<script id="shots-cfg" type="application/json">{cfg_json}</script>
<script>
{js}
</script>
</body>
</html>
"""


# ---------- 命令行 ----------

def read_json(path: str) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_track(path: str | None) -> dict | None:
    if not path:
        return None
    if not Path(path).exists():
        log(f"! {path} 不存在，运动 / 响度门会跳过")
        return None
    return read_json(path)


def cmd_seed(a: argparse.Namespace) -> None:
    meta = probe(a.video)
    curve = scene_curve(a.video)
    cuts = cuts_from_scene(curve, a.threshold)
    track = None
    if not a.no_track:
        hz = DEFAULT_PARAMS["trackHz"]
        track = {"hz": hz, "values": motion_track(a.video, hz), "scene": curve,
                 "audio": audio_track(a.video, hz) if meta["hasAudio"] else []}
    doc = build_seed(meta, cuts, track, source=Path(a.video).name, title=a.title or "",
                     params={"sceneThreshold": a.threshold, "minShotSeconds": a.min})
    if a.track and track:
        Path(a.track).write_text(json.dumps(track, ensure_ascii=False), encoding="utf-8")
    log(f"[seed] {meta['durationSeconds']}s / {meta['fps']}fps / {meta['width']}x{meta['height']}"
        f"{' / 有声' if meta['hasAudio'] else ' / 无声'} → 阈值 {a.threshold} 检测 {len(cuts)} 个切点，合并后 {len(doc['shots'])} 镜，"
        f"平均 {r2(meta['durationSeconds'] / max(1, len(doc['shots'])))} 秒/镜")
    if track:
        log(f"[seed] 曲线 → {a.track or '(未保存，加 --track)'}：运动 {len(track['values'])} 点、响度 {len(track['audio'])} 点 @ {track['hz']}Hz，"
            f"场景分数 {len(curve)} 点")
    for thr in (0.15, 0.2, 0.3, 0.4):
        if abs(thr - a.threshold) > 1e-9:
            n = len(build_seed(meta, cuts_from_scene(curve, thr), None, params={"minShotSeconds": a.min})["shots"])
            log(f"[seed]   若阈值 {thr} → {n} 镜（本地重算，`cuts` 子命令可细调）")
    print(json.dumps(doc, ensure_ascii=False, indent=2))


def cmd_cuts(a: argparse.Namespace) -> None:
    """不重跑 ffmpeg，直接在场景曲线上试不同阈值。"""
    track = read_json(a.track)
    curve = track.get("scene") or []
    if not curve:
        raise SystemExit("这份 track.json 没有场景分数曲线（旧版 seed 产物？重跑 seed）")
    total = a.duration or (max(t for t, _ in curve) if curve else 0)
    meta = {"durationSeconds": total}
    for thr in a.threshold:
        doc = build_seed(meta, cuts_from_scene(curve, thr), None, params={"minShotSeconds": a.min})
        n = len(doc["shots"])
        print(f"阈值 {thr:<5} → {n:>3} 镜，平均 {r2(total / max(1, n))} 秒/镜，每分钟 {r1(n / total * 60) if total else 0} 切")


def cmd_frames(a: argparse.Namespace) -> None:
    doc = read_json(a.shots)
    d = Path(a.dir or params_of(doc)["frameDir"])
    d.mkdir(parents=True, exist_ok=True)
    jobs = []
    for s in doc.get("shots") or []:
        start, end = float(s["start"]), float(s["end"])
        span = end - start
        picks = [("a", start + span * 0.15)] + ([] if a.single else [("b", start + span * 0.85)])
        for suffix, at in picks:
            jobs.append((f"{s['id']}{suffix}", r2(at)))

    def grab(job: tuple) -> bool:
        name, at = job
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", str(at), "-i", a.video, "-frames:v", "1",
                            "-vf", f"scale={a.width}:-2", "-q:v", "3", str(d / f"{name}.jpg")],
                           capture_output=True, text=True)
        if r.returncode != 0:
            log(f"[frames] {name} 抽帧失败，跳过")
        return r.returncode == 0

    with ThreadPoolExecutor(max_workers=a.jobs) as ex:
        n = sum(ex.map(grab, jobs))
    log(f"[frames] {n} 张 → {d}/")


def cmd_sheet(a: argparse.Namespace) -> None:
    doc = read_json(a.shots)
    d = Path(a.dir or params_of(doc)["frameDir"])
    out_dir = Path(a.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    per = a.cols * a.rows
    ids = [s["id"] for s in doc.get("shots") or [] if (d / f"{s['id']}{a.pick}.jpg").exists()]
    if not ids:
        log(f"[sheet] 没有可用的 {a.pick} 帧，先跑 frames")
        return
    for i in range(0, len(ids), per):
        batch = ids[i:i + per]
        lst = out_dir / f".sheet-{i}.txt"
        lst.write_text("\n".join(f"file '{(d / f'{x}{a.pick}.jpg').resolve()}'" for x in batch), encoding="utf-8")
        out = out_dir / f"sheet-{a.pick}{i // per + 1:02d}.jpg"
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                            "-vf", f"scale=320:-2,tile={a.cols}x{a.rows}:padding=4:margin=4:color=white",
                            "-frames:v", "1", "-q:v", "3", str(out)], capture_output=True, text=True)
        lst.unlink(missing_ok=True)
        if r.returncode:
            log(f"[sheet] {out} 生成失败：{r.stderr[-200:]}")
        else:
            log(f"[sheet] {out}（{batch[0]}–{batch[-1]}，行优先，每行 {a.cols} 格）")


def cmd_recut(a: argparse.Namespace) -> None:
    doc = read_json(a.shots)
    track = load_track(a.track)
    if a.suggest:
        if not track:
            raise SystemExit("--suggest 需要 --track（场景分数曲线在里面）")
        for c in suggest_cuts(doc, track):
            print(f"{c['shot']}  {fmt_time(c['at'])}（{c['at']}s）  场景分数 {c['score']}  → 看画面，是刀就 --split {c['at']}")
        return
    if not a.split and not a.merge:
        raise SystemExit("recut 要 --split 和/或 --merge（或 --suggest 列候选）")
    out = recut(doc, splits=a.split, merges=a.merge, track=track)
    log(f"[recut] 补 {len(a.split)} 刀、并 {len(a.merge)} 刀 → {len(out['shots'])} 镜；"
        f"清空标注的镜头：{', '.join(s['id'] for s in out['shots'] if s.get('note', '').startswith('边界变过')) or '无'}")
    print(json.dumps(out, ensure_ascii=False, indent=2))


def cmd_validate(a: argparse.Namespace) -> None:
    doc = read_json(a.shots)
    v = validate(doc, load_track(a.track), a.frames or params_of(doc)["frameDir"])
    for g in v["gates"]:
        mark = "⊘" if g["skipped"] else ("✅" if g["ok"] else "❌")
        print(f"{mark} {g['label']}" + (f"　（{g['skipped']}）" if g["skipped"] else ""))
        for i in g["issues"]:
            print(f"   · {i}")
    if v["hints"]:
        print("\n提示（不拦）：")
        for h in v["hints"]:
            print(f"   · {h}")
    st = stats(doc)
    print(f"\n{st['count']} 镜 / {st['totalSeconds']} 秒 / 平均 {st['avgSeconds']} 秒 / 每分钟 {st['cutsPerMinute']} 切")
    if not v["ok"]:
        raise SystemExit(1)


def cmd_render(a: argparse.Namespace) -> None:
    doc = read_json(a.shots)
    track = load_track(a.track)
    frames = a.frames or params_of(doc)["frameDir"]
    if a.html:
        print(render_html(doc, track, frames, lang=a.lang, video=a.video), end="")
    else:
        print(render_md(doc, track, frames, lang=a.lang), end="")


def cmd_export(a: argparse.Namespace) -> None:
    doc = read_json(a.shots)
    clips = export_clips(doc, max_shots=a.max_shots, max_seconds=a.max_seconds)
    total = r1(sum(c["seconds"] for c in clips))
    chained = sum(1 for c in clips if c["chain"])
    log(f"[export] {len(doc.get('shots') or [])} 镜 → {len(clips)} 段，合计 {total} 秒，其中接力段 {chained} 个。"
        f"下一步：挑素材填 use，按 beat 写 prompt，`action=save` 写进 plan.clips")
    print(json.dumps({"clips": clips, "total_seconds": total}, ensure_ascii=False, indent=2))


def main(argv: list | None = None) -> None:
    ap = argparse.ArgumentParser(prog="shot_study.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("seed", help="量出切点与曲线，出工作底稿（stdout = shots.json）")
    s.add_argument("video")
    s.add_argument("--threshold", type=float, default=DEFAULT_PARAMS["sceneThreshold"], help="场景分数阈值，默认 0.3；暗戏、慢片调到 0.15")
    s.add_argument("--min", type=float, default=DEFAULT_PARAMS["minShotSeconds"], help="短于它的碎片并进上一镜，默认 0.3 秒")
    s.add_argument("--track", help="曲线存到这个文件（运动 / 响度 / 场景分数），validate 与 recut 都要它")
    s.add_argument("--title", default="")
    s.add_argument("--no-track", action="store_true", help="只要切点，不量曲线")
    s.set_defaults(fn=cmd_seed)

    s = sub.add_parser("cuts", help="在已有曲线上试阈值，不重跑 ffmpeg")
    s.add_argument("track")
    s.add_argument("--threshold", type=float, nargs="+", default=[0.1, 0.15, 0.2, 0.25, 0.3, 0.4])
    s.add_argument("--min", type=float, default=DEFAULT_PARAMS["minShotSeconds"])
    s.add_argument("--duration", type=float, default=0, help="片长（秒）；不给就取曲线最后一点")
    s.set_defaults(fn=cmd_cuts)

    s = sub.add_parser("frames", help="每镜抽首尾两张关键帧（起手 15%% / 收尾 85%% 处）")
    s.add_argument("shots")
    s.add_argument("--video", required=True)
    s.add_argument("--dir", help="输出目录，默认 frames/")
    s.add_argument("--width", type=int, default=480)
    s.add_argument("--single", action="store_true", help="只抽首帧")
    s.add_argument("--jobs", type=int, default=4, help="并发数")
    s.set_defaults(fn=cmd_frames)

    s = sub.add_parser("sheet", help="把关键帧拼成联系表（一张图看二十几个镜头）")
    s.add_argument("shots")
    s.add_argument("--dir", help="关键帧目录，默认 frames/")
    s.add_argument("--out", default="sheets")
    s.add_argument("--cols", type=int, default=4)
    s.add_argument("--rows", type=int, default=6)
    s.add_argument("--pick", choices=["a", "b"], default="a", help="a = 起手帧表看内容，b = 收尾帧表看运镜")
    s.set_defaults(fn=cmd_sheet)

    s = sub.add_parser("recut", help="补刀 / 并刀，自动重编号重算（stdout = 新 shots.json）")
    s.add_argument("shots")
    s.add_argument("--track")
    s.add_argument("--split", type=float, action="append", default=[], help="在这个时刻加一刀（可重复）")
    s.add_argument("--merge", type=float, action="append", default=[], help="去掉这个时刻的那一刀（可重复）")
    s.add_argument("--suggest", action="store_true", help="只列疑似漏刀的候选时刻，不改文件")
    s.set_defaults(fn=cmd_recut)

    s = sub.add_parser("validate", help="15 道质量门")
    s.add_argument("shots")
    s.add_argument("--track")
    s.add_argument("--frames", help="关键帧目录，默认 frames/")
    s.set_defaults(fn=cmd_validate)

    s = sub.add_parser("render", help="出 Markdown 镜头表或单页 HTML 报告（stdout）")
    s.add_argument("shots")
    s.add_argument("--html", action="store_true")
    s.add_argument("--md", action="store_true")
    s.add_argument("--track")
    s.add_argument("--frames")
    s.add_argument("--video", help="报告里播放器指向的原片路径（相对报告文件）")
    s.add_argument("--lang", choices=["zh", "en"], default="zh")
    s.set_defaults(fn=cmd_render)

    s = sub.add_parser("export", help="把拉片表转成导演页的分镜草稿（plan.clips 骨架）")
    s.add_argument("shots")
    s.add_argument("--max-shots", type=int, default=4, help="一段最多几个镜头（H3 硬规则 4）")
    s.add_argument("--max-seconds", type=float, default=15.0, help="一段最长几秒（H3 硬规则 15）")
    s.set_defaults(fn=cmd_export)

    a = ap.parse_args(argv)
    a.fn(a)


if __name__ == "__main__":
    main()
