"""素材池 —— 导演页的参考素材从哪来、怎么解析、怎么上传。

和「生成」页的临时参考素材不同，导演页要维护一个**素材库**：
可以放 15 张图、5 段视频、5 段音频，远超单次生成的 9/3/3 上限——
因为那三个上限是**单个片段**的，不是库的。每段各自挑不超限的子集用，
挑哪些由 LLM 在拆分镜时决定，也能在方案里手动改。

支持直接指一个本地文件夹整包导入，逐个 ffprobe 解析出规格，
再让用户（或 AI）给每份素材写说明——说明是后面写提示词的原料。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import comfy_api
import workflow as wfmod

IMAGE_EXT = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm", ".avi", ".m4v"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".flac", ".aac", ".ogg", ".opus"}

KIND_LABEL = {"image": "图", "video": "视频", "audio": "音频"}
# 单个片段能带的上限（模型硬约束，见 ComfyUI 节点定义的 autogrow max）
PER_CLIP_MAX = {"image": wfmod.MAX_REF_IMAGES,
                "video": wfmod.MAX_REF_VIDEOS,
                "audio": wfmod.MAX_REF_AUDIOS}


class AssetError(RuntimeError):
    """素材层面的问题，页面上直接显示。"""


def kind_of(path: str | Path) -> str:
    ext = Path(path).suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in VIDEO_EXT:
        return "video"
    if ext in AUDIO_EXT:
        return "audio"
    return ""


# ---------- 解析 ----------


def probe(path: Path) -> dict:
    """用 ffprobe 读规格。没装 ffprobe 就返回空表，不影响使用。"""
    if not shutil.which("ffprobe"):
        return {}
    cmd = ["ffprobe", "-v", "quiet", "-print_format", "json",
           "-show_format", "-show_streams", str(path)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return {}
        d = json.loads(r.stdout or "{}")
    except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError):
        return {}

    streams = d.get("streams") or []
    v = next((s for s in streams if s.get("codec_type") == "video"), None)
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    dur = 0.0
    try:
        dur = float((d.get("format") or {}).get("duration") or 0)
    except (TypeError, ValueError):
        pass
    out: dict = {"dur": round(dur, 2), "has_audio": bool(a)}
    if v:
        out["w"], out["h"] = int(v.get("width") or 0), int(v.get("height") or 0)
        fr = str(v.get("r_frame_rate") or "")
        if "/" in fr:
            try:
                num, den = fr.split("/")
                if float(den):
                    out["fps"] = round(float(num) / float(den), 2)
            except ValueError:
                pass
    return out


def describe_meta(kind: str, meta: dict) -> str:
    """把规格写成一行人话，给页面和 LLM 看。"""
    if not meta:
        return ""
    bits = []
    if meta.get("w"):
        bits.append(f"{meta['w']}×{meta['h']}")
    if meta.get("dur"):
        bits.append(f"{meta['dur']:g}s")
    if kind == "video":
        if meta.get("fps"):
            bits.append(f"{meta['fps']:g}fps")
        bits.append("有音轨" if meta.get("has_audio") else "无音轨")
    return "｜".join(bits)


def check_source(kind: str, meta: dict) -> str:
    """素材本身有没有会导致出片失败/变差的问题。返回提示，空＝没问题。"""
    if kind == "video" and meta.get("dur"):
        if meta["dur"] > 15:
            return "超过 15 秒，上传时会自动截到 15 秒"
        if meta["dur"] < 2:
            return "短于 2 秒，模型要求参考视频 2–15 秒"
    if kind == "image" and meta.get("w") and max(meta["w"], meta["h"]) < 512:
        return "分辨率偏低，锁人物长相的效果会打折"
    return ""


# ---------- 扫描本地文件夹 ----------


def _quick_count(d: Path, cap: int = 400) -> int:
    """粗数一个目录里有多少可用素材。给选择器做导航提示用，数到 cap 就停。"""
    n = 0
    try:
        with os.scandir(d) as it:
            for i, e in enumerate(it):
                if i >= cap:
                    break
                if e.name.startswith("."):
                    continue
                try:
                    if e.is_file(follow_symlinks=False) and kind_of(Path(e.name)):
                        n += 1
                except OSError:
                    continue
    except OSError:
        return 0
    return n


def browse_dir(folder: str = "") -> dict:
    """列出一个目录下的子目录，顺便数一数素材数量。

    网页端选文件夹绕不开这一步：浏览器出于安全不给本地绝对路径，
    而 scan/import 要的就是绝对路径，所以只能由服务端来列目录。
    """
    home = Path.home()
    d = Path(os.path.expanduser(str(folder or ""))).resolve() if folder else home
    if not d.exists() or not d.is_dir():
        d = home
    try:
        entries = sorted(d.iterdir(), key=lambda x: x.name.lower())
    except PermissionError:
        raise AssetError(f"没有权限读这个文件夹：{d}")

    dirs, here = [], {"image": 0, "video": 0, "audio": 0}
    for p in entries:
        if p.name.startswith("."):
            continue
        try:
            if p.is_dir():
                dirs.append({"name": p.name, "path": str(p)})
            elif p.is_file():
                k = kind_of(p)
                if k:
                    here[k] += 1
        except OSError:
            continue
    # 子目录多的时候别挨个数，纯属浪费
    if len(dirs) <= 80:
        for it in dirs:
            it["count"] = _quick_count(Path(it["path"]))

    shortcuts = [{"name": n, "path": str(home / n)}
                 for n in ("Desktop", "Downloads", "Documents", "Movies", "Pictures")
                 if (home / n).is_dir()]
    return {"path": str(d), "name": d.name or str(d),
            "parent": str(d.parent) if d.parent != d else None,
            "dirs": dirs, "counts": here, "total": sum(here.values()),
            "home": str(home), "shortcuts": shortcuts}


def scan_folder(folder: str) -> dict:
    """列出文件夹里能用的素材（只看一层，不递归；递归容易把无关图片卷进来）。"""
    d = Path(os.path.expanduser(str(folder or ""))).resolve()
    if not d.exists():
        raise AssetError(f"找不到这个文件夹：{d}")
    if not d.is_dir():
        raise AssetError(f"这是个文件不是文件夹：{d}")

    found = []
    for p in sorted(d.iterdir(), key=lambda x: x.name.lower()):
        if not p.is_file() or p.name.startswith("."):
            continue
        k = kind_of(p)
        if not k:
            continue
        meta = probe(p)
        found.append({
            "src": str(p), "name": p.name, "kind": k, "meta": meta,
            "spec": describe_meta(k, meta), "warn": check_source(k, meta),
            "size_mb": round(p.stat().st_size / 1e6, 1),
        })
    if not found:
        raise AssetError(
            f"{d} 里没有可用素材。支持的格式："
            f"图 {' '.join(sorted(IMAGE_EXT))}；"
            f"视频 {' '.join(sorted(VIDEO_EXT))}；"
            f"音频 {' '.join(sorted(AUDIO_EXT))}")
    return {"folder": str(d), "items": found}


# ---------- 上传 ----------


def _prep_video(local: Path) -> tuple[Path, str]:
    """参考视频要 24fps、2–15 秒。有 ffmpeg 就先规整，没有就原样传。"""
    if not shutil.which("ffmpeg"):
        return local, "本机没有 ffmpeg，按原样上传（模型要求 24fps、2–15 秒）"
    fixed = local.with_name(local.stem + "_24fps.mp4")
    cmd = ["ffmpeg", "-y", "-i", str(local), "-t", "15", "-r", str(wfmod.FPS),
           "-c:v", "libx264", "-crf", "18", "-preset", "veryfast",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(fixed)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
        ok = r.returncode == 0 and fixed.exists()
    except (subprocess.TimeoutExpired, OSError):
        ok = False
    if ok:
        return fixed, "已转成 24fps / ≤15s"
    return local, "ffmpeg 转码失败，按原样上传（模型要求 24fps、2–15 秒）"


def stage_bytes(upload_dir: Path, filename: str, blob: bytes) -> Path:
    """把上传上来的字节先落一份本地副本（页面预览要用）。"""
    upload_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.\-]+", "_", os.path.basename(filename)) or "file"
    local = upload_dir / f"{int(time.time() * 1000)}_{safe}"
    local.write_bytes(blob)
    return local


def stage_local(upload_dir: Path, src: Path) -> Path:
    """从本地文件夹导入：复制一份进 uploads/，原文件不动。"""
    upload_dir.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^\w.\-]+", "_", src.name) or "file"
    local = upload_dir / f"{int(time.time() * 1000)}_{safe}"
    shutil.copy2(src, local)
    return local


def push(cfg: dict, local: Path, kind: str) -> dict:
    """把已经落地的本地副本送去 ComfyUI，返回它在那边的文件名。"""
    send, note = (_prep_video(local) if kind == "video" else (local, ""))
    client = comfy_api.ComfyClient(cfg["comfyui_url"])
    name = client.upload(send.name, send.read_bytes())
    return {"comfy": name, "preview": f"/uploads/{local.name}",
            "local": local.name, "note": note}


def new_id(pool: list[dict], kind: str) -> str:
    """素材 id 要短、稳定、人也看得懂，提示词里当占位符用。"""
    n = sum(1 for a in pool if a.get("kind") == kind) + 1
    used = {a.get("id") for a in pool}
    prefix = {"image": "P", "video": "V", "audio": "A"}[kind]
    while f"{prefix}{n}" in used:
        n += 1
    return f"{prefix}{n}"


def add(cfg: dict, pool: list[dict], upload_dir: Path, *,
        src: Path | None = None, filename: str = "", blob: bytes | None = None,
        label: str = "", note: str = "", shown_name: str = "") -> dict:
    """把一份素材加进池子：落本地副本 → 传 ComfyUI → 解析规格 → 生成条目。

    shown_name 用于「网页里单个上传」那条路：文件已经落成带时间戳的副本了，
    但展示名要保留用户原来的文件名。
    """
    if src is not None:
        src = Path(src)
        if not src.exists():
            raise AssetError(f"文件不在了：{src}")
        kind = kind_of(src)
        local = stage_local(upload_dir, src)
        origin = str(src)
        shown = shown_name or src.name
    else:
        if blob is None:
            raise AssetError("上传内容为空。")
        kind = kind_of(filename)
        local = stage_bytes(upload_dir, filename, blob)
        origin = ""
        shown = os.path.basename(filename)
    if not kind:
        raise AssetError(f"不认识这个格式：{shown}")

    meta = probe(local)
    # 连不上 ComfyUI 也让导入成功：本地副本已经落好了，规格也解析得出来，
    # 拆分镜 / 写提示词这几步纯文本，根本用不到 ComfyUI。差的只是那份远端
    # 副本，出片前用 ensure_uploaded() 统一补传即可（见 director._do_render）。
    try:
        up = push(cfg, local, kind)
    except Exception as e:  # noqa: BLE001  上传失败不该挡住导入
        up = {"comfy": "", "preview": f"/uploads/{local.name}", "local": local.name,
              "note": f"还没传给 ComfyUI（{e}），出片前会自动补传"}
    item = {
        "id": new_id(pool, kind), "kind": kind, "name": shown, "src": origin,
        "comfy": up["comfy"], "preview": up["preview"], "local": up["local"],
        "label": label or Path(shown).stem, "note": note,
        "meta": meta, "spec": describe_meta(kind, meta),
        "warn": up["note"] or check_source(kind, meta),
        "use_audio": kind == "video" and bool(meta.get("has_audio")),
    }
    pool.append(item)
    return item


def ensure_uploaded(cfg: dict, pool: list[dict], upload_dir: Path) -> list[str]:
    """把导入时没传上去的素材补传给 ComfyUI，返回这次补传的 id 列表。

    出片前调一次。导入时连不上 ComfyUI 只记 pending 不报错（见 add()），
    真正非有远端副本不可的只有出片这一步。
    """
    fixed = []
    for a in pool:
        if a.get("comfy"):
            continue
        local = upload_dir / str(a.get("local") or "")
        if not local.exists():
            raise AssetError(
                f"{a.get('id')} {a.get('name')} 的本地副本不见了（{local}），"
                f"从素材库里删掉重新导入。")
        up = push(cfg, local, a["kind"])          # 传不上去就抛，出片本来也跑不了
        a["comfy"] = up["comfy"]
        if up["note"]:
            a["warn"] = up["note"]
        elif "还没传给 ComfyUI" in str(a.get("warn") or ""):
            a["warn"] = ""                         # 补传成功，把那句提示撤掉
        fixed.append(str(a.get("id")))
    return fixed


# ---------- 单段的素材编号 ----------


def manifest(pool: list[dict], use_ids: list[str] | None = None) -> dict:
    """把选中的素材摊平成这一段的 <Picture N> / <Video N> / <Audio N> 编号。

    **编号是按段算的**，不是全片固定：一段最多带 9 图 + 3 视频 + 3 音频，
    库里素材更多时每段只挑用得上的。所以写提示词时必须把这张表一起给 LLM，
    执行时也用同一张表装配工作流——两边同源，不会错位。
    """
    chosen = [a for a in pool if use_ids is None or a.get("id") in set(use_ids)]
    if use_ids:                       # 保持用户/LLM 给的顺序，编号才可预期
        order = {aid: i for i, aid in enumerate(use_ids)}
        chosen.sort(key=lambda a: order.get(a["id"], 999))

    images, videos, audios, lines, over = [], [], [], [], []
    for a in chosen:
        k = a["kind"]
        if k == "image":
            if len(images) >= PER_CLIP_MAX["image"]:
                over.append(a["id"])
                continue
            images.append(a["comfy"])
            tag = f"<Picture {len(images)}>"
        elif k == "video":
            if len(videos) >= PER_CLIP_MAX["video"]:
                over.append(a["id"])
                continue
            videos.append({"file": a["comfy"], "audio": bool(a.get("use_audio"))})
            tag = f"<Video {len(videos)}>"
        else:
            if len(audios) >= PER_CLIP_MAX["audio"]:
                over.append(a["id"])
                continue
            audios.append(a["comfy"])
            tag = f"<Audio {len(audios)}>"
        desc = (a.get("note") or "").strip()
        lines.append(f"{tag} = 「{a.get('label') or a['id']}」"
                     + (f"：{desc}" if desc else "")
                     + ("（含音轨）" if k == "video" and a.get("use_audio") else ""))

    return {"images": images, "videos": videos, "audios": audios,
            "text": "\n".join(lines) or "（这一段不带任何参考素材）",
            "ids": [a["id"] for a in chosen], "over": over}


def check_use(pool: list[dict], use_ids: list[str]) -> list[str]:
    """这一段挑的素材有没有超出单段上限。返回问题清单。"""
    by = {a["id"]: a for a in pool}
    cnt: dict[str, int] = {}
    bad = []
    for aid in use_ids or []:
        a = by.get(aid)
        if not a:
            bad.append(f"素材 {aid} 已经不在库里了")
            continue
        cnt[a["kind"]] = cnt.get(a["kind"], 0) + 1
    for k, n in cnt.items():
        if n > PER_CLIP_MAX[k]:
            bad.append(f"这一段用了 {n} 个{KIND_LABEL[k]}，"
                       f"单段上限 {PER_CLIP_MAX[k]} 个")
    return bad


def pool_digest(pool: list[dict]) -> str:
    """整个素材库的清单，喂给 LLM 让它决定每段挑哪些。"""
    if not pool:
        return "（素材库是空的）"
    rows = []
    for a in pool:
        bits = [f"{a['id']}（{KIND_LABEL[a['kind']]}）", f"名称：{a.get('label') or a['name']}"]
        if a.get("spec"):
            bits.append(a["spec"])
        note = (a.get("note") or "").strip()
        bits.append(f"说明：{note}" if note else "说明：（未填）")
        rows.append("- " + "｜".join(bits))
    return "\n".join(rows)
