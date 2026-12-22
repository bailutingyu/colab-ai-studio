#!/usr/bin/env python3
"""Google Drive 云盘文件管理器 (Drive Studio, 监听 127.0.0.1:8970)：
  - 浏览、上传（支持拖拽批量与 zip 自动解压）、预览、下载、打包下载、新建文件夹、重命名、移动、删除
  - 硬性只读保护：将 6 个网页端工坊系统目录收拢至置顶虚拟文件夹「系统自带 · 请勿删除」
    （只保留原真实路径不破坏模型缓存自动复用，前后端双重禁止删除、重命名、移动或写入）
  - 跨模块联动：云盘文件一键拷入 3D 渲染工作区，或将渲染成品一键归档进个人云盘目录
"""
from __future__ import annotations

import base64
import http.server
import io
import json
import mimetypes
import os
import re
import shutil
import socketserver
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

HOST = os.environ.get("DRIVE_STUDIO_HOST", "127.0.0.1")
PORT = int(os.environ.get("DRIVE_STUDIO_PORT", "8970"))
DRIVE_MOUNT = Path(os.environ.get("STUDIO_DRIVE_MOUNT", "/content/drive/MyDrive"))
RENDER_WORK = Path(os.environ.get("RENDER_WORK", "/content/render_work"))
GATEWAY_PORT = int(os.environ.get("STUDIO_LISTEN_PORT", "18899"))
AUTH_USER = os.environ.get("STUDIO_AUTH_USER", "admin")
AUTH_PASS = os.environ.get("STUDIO_AUTH_PASS", "")
MAX_UPLOAD_BYTES = 4 * 1024 * 1024 * 1024  # 4 GB

SYSTEM_VIRTUAL = "__system__"
SYSTEM_DISPLAY = "系统自带 · 请勿删除"
SYSTEM_DIRS: dict[str, str] = {
    "colab-qwen-image-2.1": "Qwen Image 2.1 生图模型缓存",
    "colab-minimax-h3": "MiniMax H3 与 Tela 视频模型缓存",
    "colab-qwen4-cache": "Qwen4-35B 大语言模型缓存",
    "colab-studio-audio": "TTS 克隆 / WhisperX 转录与前端包缓存",
    "colab-studio-pro": "Audio Pro / Post-Pro / LoRA 套件权重缓存",
    "colab-studio-data": "工坊对话记录、音色库、配置与作品自动备份",
}


def _is_mounted() -> bool:
    try:
        return DRIVE_MOUNT.exists() and DRIVE_MOUNT.is_dir()
    except Exception:
        return False


def _current_session_name() -> str:
    env_name = (os.environ.get("STUDIO_SESSION_NAME") or "").strip()
    if env_name:
        return env_name
    try:
        info_p = Path("/content/studio_live_info.json")
        if info_p.exists():
            d = json.loads(info_p.read_text(encoding="utf-8"))
            sn = str(d.get("session_name") or "").strip()
            if sn:
                return sn
    except Exception:
        pass
    return "g4-studio"


def _decode_pb_varints(buf: bytes, depth: int = 0) -> list[tuple[int, str, object]]:
    """极简纯标准库 protobuf 解析器，用于只读读取 DriveFS 缓存的真实 Google Drive 存储配额。"""
    i, n = 0, len(buf)
    out: list[tuple[int, str, object]] = []
    while i < n:
        key, shift = 0, 0
        while i < n:
            b = buf[i]; i += 1
            key |= (b & 0x7F) << shift
            if not (b & 0x80):
                break
            shift += 7
        fnum, wtype = key >> 3, key & 7
        if wtype == 0:
            val, shift = 0, 0
            while i < n:
                b = buf[i]; i += 1
                val |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            out.append((fnum, "varint", val))
        elif wtype == 2:
            ln, shift = 0, 0
            while i < n:
                b = buf[i]; i += 1
                ln |= (b & 0x7F) << shift
                if not (b & 0x80):
                    break
                shift += 7
            sub = buf[i : i + ln]; i += ln
            if depth < 4:
                try:
                    out.append((fnum, "msg", _decode_pb_varints(sub, depth + 1)))
                except Exception:
                    out.append((fnum, "bytes", len(sub)))
            else:
                out.append((fnum, "bytes", len(sub)))
        elif wtype == 1:
            i += 8
        elif wtype == 5:
            i += 4
        else:
            break
    return out


def _read_drivefs_quota() -> dict | None:
    """从 DriveFS 本地只读元数据中提取 Google Drive 真实总容量 / 已用 / 剩余字节。"""
    cfg_root = Path("/root/.config/Google/DriveFS")
    if not cfg_root.exists():
        return None
    for db in list(cfg_root.glob("*/metadata_sqlite_db")) + list(cfg_root.glob("*/mirror_metadata_sqlite.db")):
        try:
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1.5)
            row = con.execute("SELECT value FROM properties WHERE property='driveway_account'").fetchone()
            con.close()
            if not row or not isinstance(row[0], (bytes, bytearray)):
                continue
            parsed = _decode_pb_varints(bytes(row[0]))
            # 路径: field 2 (account) -> field 3 (metadata) -> field 1 (quota)
            acct = next((v for f, t, v in parsed if f == 2 and t == "msg"), None)
            meta = next((v for f, t, v in (acct or []) if f == 3 and t == "msg"), None)
            quota = next((v for f, t, v in (meta or []) if f == 1 and t == "msg"), None)
            if not quota:
                continue
            qmap = {f: v for f, t, v in quota if t == "varint" and isinstance(v, int)}
            total_b = qmap.get(1) or qmap.get(7) or 0
            used_b = qmap.get(3) or qmap.get(9) or qmap.get(10) or 0
            free_b = qmap.get(8) if 8 in qmap else max(0, total_b - used_b)
            if total_b > 0:
                return {
                    "drive_total_bytes": total_b,
                    "drive_used_bytes": used_b,
                    "drive_free_bytes": free_b,
                    "drive_total_gb": round(total_b / 1024**3, 1),
                    "drive_used_gb": round(used_b / 1024**3, 2),
                    "drive_free_gb": round(free_b / 1024**3, 1),
                    "drive_used_pct": round(used_b * 100.0 / total_b, 2),
                }
        except Exception:
            continue
    return None


def _fmt_bytes_human(b: int) -> str:
    if b >= 1024**4:
        return f"{b / 1024**4:.2f} TB"
    if b >= 1024**3:
        return f"{b / 1024**3:.1f} GB"
    return f"{b / 1024**2:.1f} MB"


def _drive_usage() -> dict:
    if not _is_mounted():
        return {"mounted": False, "mount_path": str(DRIVE_MOUNT)}
    out: dict = {"mounted": True, "mount_path": str(DRIVE_MOUNT)}
    # 1. Google Drive 真实云端配额（如 30 TB / 已用 404.9 GB）
    q = _read_drivefs_quota()
    if q:
        out.update(q)
        out["drive_total_text"] = _fmt_bytes_human(q["drive_total_bytes"])
        out["drive_used_text"] = _fmt_bytes_human(q["drive_used_bytes"])
        out["drive_free_text"] = _fmt_bytes_human(q["drive_free_bytes"])
        out["quota_source"] = "google-drivefs"
    else:
        out["quota_source"] = "unavailable"
    # 2. 当前云端主机本地系统盘（即 FUSE statvfs 返回的 235.7 GB 本地盘，单独标明避免误解）
    try:
        du = shutil.disk_usage("/")
        out["vm_total_gb"] = round(du.total / 1024**3, 1)
        out["vm_used_gb"] = round(du.used / 1024**3, 1)
        out["vm_free_gb"] = round(du.free / 1024**3, 1)
    except Exception:
        pass
    present_sys = [k for k in SYSTEM_DIRS if (DRIVE_MOUNT / k).exists()]
    out["system_dirs_present"] = len(present_sys)
    out["system_dirs_total"] = len(SYSTEM_DIRS)
    return out


def _clean_rel(raw: str) -> str:
    s = (raw or "").strip().replace("\\", "/").strip("/")
    parts = [p for p in s.split("/") if p and p != "."]
    if any(p == ".." for p in parts):
        raise ValueError("路径不允许包含 ..")
    return "/".join(parts)


def _safe_name(name: str, fallback: str = "unnamed") -> str:
    base = Path((name or "").replace("\\", "/")).name
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", base).strip(" .")
    return base or fallback


def _is_system_rel(rel: str) -> bool:
    c = _clean_rel(rel)
    if not c:
        return False
    first = c.split("/", 1)[0]
    return first == SYSTEM_VIRTUAL or first in SYSTEM_DIRS


def _resolve_read_path(rel: str) -> tuple[Path | None, bool, str]:
    """将前端相对路径解析为真实磁盘路径。

    返回 (real_path_or_None_for_virtual_sys_root, is_system, normalized_rel)
    """
    if not _is_mounted():
        raise PermissionError("Google Drive 尚未挂载")
    c = _clean_rel(rel)
    root = DRIVE_MOUNT.resolve()
    if not c:
        return root, False, ""
    parts = c.split("/")
    if parts[0] == SYSTEM_VIRTUAL:
        if len(parts) == 1:
            return None, True, SYSTEM_VIRTUAL
        sys_top = parts[1]
        if sys_top not in SYSTEM_DIRS:
            raise FileNotFoundError(f"系统目录不存在: {sys_top}")
        target = (root / Path(*parts[1:])).resolve()
        target.relative_to(root)
        return target, True, c
    if parts[0] in SYSTEM_DIRS:
        target = (root / Path(*parts)).resolve()
        target.relative_to(root)
        return target, True, f"{SYSTEM_VIRTUAL}/{c}"
    target = (root / Path(*parts)).resolve()
    target.relative_to(root)
    return target, False, c


def _resolve_write_path(rel: str, allow_root: bool = False) -> Path:
    """严格写操作解析：任何命中系统目录或越界的路径一律抛出 PermissionError (403)。"""
    if not _is_mounted():
        raise PermissionError("Google Drive 尚未挂载")
    c = _clean_rel(rel)
    if not c:
        if allow_root:
            return DRIVE_MOUNT.resolve()
        raise PermissionError("不允许直接修改云盘根目录")
    if _is_system_rel(c):
        raise PermissionError("「系统自带 · 请勿删除」目录受只读保护，禁止写入、修改或删除")
    root = DRIVE_MOUNT.resolve()
    target = (root / Path(*c.split("/"))).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise PermissionError("路径越界")
    # 二次兜底校验真实相对首段
    real_rel = target.relative_to(root).parts
    if real_rel and (real_rel[0] in SYSTEM_DIRS or real_rel[0] == SYSTEM_VIRTUAL):
        raise PermissionError("「系统自带 · 请勿删除」目录受只读保护，禁止写入、修改或删除")
    return target


def _list_dir(rel: str) -> dict:
    if not _is_mounted():
        return {"ok": True, "mounted": False, "path": "", "readonly": True, "items": [], "usage": _drive_usage()}

    real_path, is_sys, norm = _resolve_read_path(rel)
    items: list[dict] = []

    # 1. 虚拟总文件夹：__system__
    if real_path is None and norm == SYSTEM_VIRTUAL:
        for dname, desc in SYSTEM_DIRS.items():
            dp = DRIVE_MOUNT / dname
            exists = dp.exists()
            try:
                mtime = dp.stat().st_mtime if exists else 0.0
                child_cnt = sum(1 for _ in dp.iterdir()) if exists and dp.is_dir() else 0
            except Exception:
                mtime, child_cnt = 0.0, 0
            items.append({
                "name": dname,
                "display_name": dname,
                "path": f"{SYSTEM_VIRTUAL}/{dname}",
                "is_dir": True,
                "size": 0,
                "mtime": mtime,
                "ext": "",
                "is_system": True,
                "readonly": True,
                "exists": exists,
                "note": f"{desc}" + (f" · {child_cnt} 项" if exists else " · 尚未生成"),
            })
        return {
            "ok": True,
            "mounted": True,
            "path": SYSTEM_VIRTUAL,
            "is_system": True,
            "readonly": True,
            "breadcrumbs": [
                {"name": "我的云盘", "path": ""},
                {"name": SYSTEM_DISPLAY, "path": SYSTEM_VIRTUAL},
            ],
            "items": items,
            "usage": _drive_usage(),
        }

    assert real_path is not None
    if not real_path.exists() or not real_path.is_dir():
        raise FileNotFoundError(f"目录不存在: {norm or '/'}")

    # 2. 根目录置顶虚拟「系统自带 · 请勿删除」总文件夹
    if norm == "":
        present = [k for k in SYSTEM_DIRS if (DRIVE_MOUNT / k).exists()]
        items.append({
            "name": SYSTEM_VIRTUAL,
            "display_name": SYSTEM_DISPLAY,
            "path": SYSTEM_VIRTUAL,
            "is_dir": True,
            "size": 0,
            "mtime": 0.0,
            "ext": "",
            "is_system": True,
            "readonly": True,
            "virtual_root": True,
            "note": f"包含 {len(present)}/{len(SYSTEM_DIRS)} 个工坊模型与数据目录 · 仅允许浏览与下载",
        })

    # 3. 列出真实目录内容（根目录跳过 6 个系统目录，已收拢到虚拟文件夹）
    entries = []
    try:
        for p in real_path.iterdir():
            if norm == "" and p.name in SYSTEM_DIRS:
                continue
            if p.name.startswith("."):
                continue
            try:
                st = p.stat()
                is_dir = p.is_dir()
                rel_item = f"{norm}/{p.name}" if norm else p.name
                entries.append({
                    "name": p.name,
                    "display_name": p.name,
                    "path": rel_item,
                    "is_dir": is_dir,
                    "size": 0 if is_dir else st.st_size,
                    "mtime": st.st_mtime,
                    "ext": "" if is_dir else p.suffix.lower(),
                    "is_system": is_sys,
                    "readonly": is_sys,
                    "note": "",
                })
            except Exception:
                continue
    except PermissionError as e:
        raise PermissionError(f"无法读取目录: {e}")

    entries.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
    items.extend(entries)

    crumbs = [{"name": "我的云盘", "path": ""}]
    if norm:
        acc = []
        for idx, part in enumerate(norm.split("/")):
            acc.append(part)
            label = SYSTEM_DISPLAY if (idx == 0 and part == SYSTEM_VIRTUAL) else part
            crumbs.append({"name": label, "path": "/".join(acc)})

    return {
        "ok": True,
        "mounted": True,
        "path": norm,
        "is_system": is_sys,
        "readonly": is_sys,
        "breadcrumbs": crumbs,
        "items": items,
        "usage": _drive_usage(),
    }


def _list_personal_dirs(max_depth: int = 3) -> list[str]:
    if not _is_mounted():
        return []
    out = [""]
    root = DRIVE_MOUNT.resolve()

    def walk(cur: Path, depth: int) -> None:
        if depth > max_depth or len(out) >= 120:
            return
        try:
            for p in sorted(cur.iterdir(), key=lambda x: x.name.lower()):
                if not p.is_dir() or p.name.startswith("."):
                    continue
                if depth == 1 and p.name in SYSTEM_DIRS:
                    continue
                out.append(p.relative_to(root).as_posix())
                walk(p, depth + 1)
        except Exception:
            pass

    walk(root, 1)
    return out


def _list_render_outputs() -> list[dict]:
    out_root = (RENDER_WORK.resolve() / "outputs") if (RENDER_WORK.exists() or RENDER_WORK.is_symlink()) else None
    if not out_root or not out_root.exists():
        return []
    items = []
    for p in sorted(out_root.iterdir(), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True)[:40]:
        if p.name.startswith("."):
            continue
        try:
            st = p.stat()
            items.append({
                "name": p.name,
                "is_dir": p.is_dir(),
                "size": 0 if p.is_dir() else st.st_size,
                "mtime": st.st_mtime,
            })
        except Exception:
            continue
    return items


UI_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>云盘管理 · Google Drive</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Hanken+Grotesk:wght@400;500;600;700&family=Martian+Mono:wght@400;500;600&display=swap" rel="stylesheet">
<style>
:root {
  color-scheme: dark;
  --bg: #100F0E; --bg-sunk: #0B0A09; --panel: #171614; --surface: #1F1D1B; --surface-hi: #292623;
  --line: rgba(241,239,234,.09); --line-hi: rgba(241,239,234,.18);
  --text: #F1EFEA; --text-2: #CFCBC2; --muted: #8F8A80; --faint: #67625A;
  --acc: #E2A441; --acc-ink: #F2C779; --acc-bg: rgba(226,164,65,.11); --acc-bg-hi: rgba(226,164,65,.19); --acc-bd: rgba(226,164,65,.34); --on-acc: #1B1306;
  --ok: #58B87D; --danger: #E06A5A;
  --font: "Hanken Grotesk","PingFang SC","Hiragino Sans GB",system-ui,sans-serif;
  --num: "Martian Mono",ui-monospace,SFMono-Regular,Menlo,monospace;
}
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }
body { margin: 0; background: var(--bg); color: var(--text); font: 400 13.5px/1.55 var(--font); -webkit-font-smoothing: antialiased; }
.ico { width: 15px; height: 15px; fill: none; stroke: currentColor; stroke-width: 1.8; stroke-linecap: round; stroke-linejoin: round; flex-shrink: 0; }
.wrap { max-width: 1320px; margin: 0 auto; padding: 24px 24px 64px; display: grid; gap: 18px; }
.top { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 16px; padding-bottom: 16px; border-bottom: 1px solid var(--line); }
.eyebrow { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 11.5px; color: var(--muted); }
.chip { font: 500 10.5px var(--num); color: var(--acc-ink); padding: 2px 9px; border-radius: 99px; background: var(--acc-bg); border: 1px solid var(--acc-bd); }
.chip.ok { color: #9AE0B4; background: rgba(88,184,125,.12); border-color: rgba(88,184,125,.3); }
.chip.off { color: #F2A296; background: rgba(224,106,90,.12); border-color: rgba(224,106,90,.35); }
.top h1 { margin: 6px 0 0; font-size: 24px; font-weight: 700; letter-spacing: -.015em; }
.sub { margin: 4px 0 0; font-size: 13px; color: var(--muted); }
.top-acts { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }

.btn {
  appearance: none; display: inline-flex; align-items: center; justify-content: center; gap: 6px; height: 34px; padding: 0 13px;
  border-radius: 8px; border: 1px solid var(--line-hi); background: var(--surface); color: var(--text); font: 500 12.5px var(--font); cursor: pointer; text-decoration: none;
}
.btn:hover:not(:disabled) { background: var(--surface-hi); }
.btn:disabled { opacity: .45; cursor: not-allowed; }
.btn-p { background: var(--acc); border-color: var(--acc); color: var(--on-acc); font-weight: 650; }
.btn-p:hover:not(:disabled) { background: #EDB24E; }
.btn-d { border-color: rgba(224,106,90,.42); color: #F2A296; background: rgba(224,106,90,.1); }
.btn-d.armed { background: var(--danger); border-color: var(--danger); color: #190B09; font-weight: 650; }
.btn-sm { height: 27px; padding: 0 9px; font-size: 11.5px; }

/* 未挂载引导 */
.guide {
  border-radius: 14px; background: linear-gradient(180deg, rgba(226,164,65,.07), transparent 55%), var(--panel);
  border: 1px solid var(--acc-bd); padding: 26px 26px 24px; display: grid; gap: 14px; max-width: 780px;
}
.guide h2 { margin: 0; font-size: 18px; }
.guide p { margin: 0; font-size: 13px; color: var(--text-2); line-height: 1.7; }
.cmd-row { display: flex; align-items: center; gap: 10px; padding: 11px 14px; border-radius: 10px; background: var(--bg-sunk); border: 1px solid var(--line-hi); }
.cmd-row code { flex: 1; font: 500 13px var(--num); color: var(--acc-ink); overflow-x: auto; }

/* 主内容区 */
.grid { display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(300px, 0.65fr); gap: 18px; align-items: start; }
@media (max-width: 980px) { .grid { grid-template-columns: 1fr; } }
.card { border-radius: 12px; background: var(--panel); border: 1px solid var(--line); overflow: hidden; }
.toolbar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
  padding: 12px 14px; border-bottom: 1px solid var(--line); background: rgba(241,239,234,.015);
}
.crumbs { display: flex; align-items: center; gap: 4px; flex-wrap: wrap; min-width: 0; }
.crumb {
  appearance: none; border: 0; padding: 4px 8px; border-radius: 6px; background: transparent; color: var(--text-2);
  font: 500 12.5px var(--font); cursor: pointer;
}
.crumb:hover { background: var(--surface); color: var(--text); }
.crumb.cur { color: var(--acc-ink); background: var(--acc-bg); }
.crumb-sep { color: var(--faint); font-size: 12px; }
.tools-r { display: flex; gap: 7px; flex-wrap: wrap; align-items: center; }
input[type="text"], select {
  height: 32px; border-radius: 8px; border: 1px solid var(--line-hi); background: var(--bg-sunk); color: var(--text);
  padding: 0 10px; font: 400 12.5px var(--font); outline: none;
}
input:focus, select:focus { border-color: var(--acc); }

.sys-banner {
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 11px 16px; background: rgba(226,164,65,.11); border-bottom: 1px solid var(--acc-bd);
  color: var(--acc-ink); font-size: 12.5px;
}
.drop-zone {
  margin: 12px 14px 4px; padding: 14px 16px; border-radius: 10px; border: 1px dashed var(--acc-bd);
  background: rgba(226,164,65,.04); display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
  cursor: pointer; transition: background .15s, border-color .15s;
}
.drop-zone.over, .drop-zone:hover { background: var(--acc-bg); border-color: var(--acc); }
.drop-zone p { margin: 0; font-size: 12.5px; color: var(--text-2); }
.drop-zone small { display: block; font-size: 11.5px; color: var(--muted); }
.chk { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--text-2); cursor: pointer; }
.up-bar { margin: 8px 14px 0; display: grid; gap: 5px; font-size: 11.5px; color: var(--acc-ink); font-family: var(--num); }
.up-track { height: 5px; border-radius: 99px; background: rgba(241,239,234,.08); overflow: hidden; }
.up-track i { display: block; height: 100%; width: 0%; background: var(--acc); transition: width .15s linear; }

.inline-bar {
  margin: 10px 14px 0; padding: 9px 11px; border-radius: 9px; background: var(--bg-sunk); border: 1px solid var(--acc-bd);
  display: flex; gap: 7px; align-items: center; flex-wrap: wrap;
}
.inline-bar input, .inline-bar select { flex: 1; min-width: 160px; }

.list { padding: 8px 10px 14px; display: grid; gap: 4px; }
.item {
  display: grid; grid-template-columns: 28px minmax(0,1fr) auto auto auto; align-items: center; gap: 10px;
  padding: 9px 11px; border-radius: 9px; border: 1px solid transparent; background: transparent;
  cursor: pointer; user-select: none; -webkit-user-select: none; transition: background .12s, border-color .12s;
}
.item:hover { background: var(--surface); border-color: var(--line); }
.item.sel { background: var(--acc-bg); border-color: var(--acc-bd); }
.item.sys { background: linear-gradient(90deg, rgba(226,164,65,.09), rgba(226,164,65,.02)); border-color: var(--acc-bd); }
.item.sys:hover { background: var(--acc-bg-hi); }
.item-ico { width: 28px; height: 28px; border-radius: 7px; display: grid; place-items: center; background: var(--bg-sunk); color: var(--muted); }
.item.sys .item-ico { background: var(--acc-bg-hi); color: var(--acc-ink); }
.item.dir .item-ico { color: var(--acc-ink); }
.item-main { min-width: 0; display: grid; gap: 2px; }
.item-name { display: flex; align-items: center; gap: 7px; min-width: 0; font-size: 13px; font-weight: 500; }
.item-name span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sys-tag { font: 500 10px var(--num); color: var(--acc-ink); padding: 1px 6px; border-radius: 5px; background: var(--acc-bg-hi); border: 1px solid var(--acc-bd); white-space: nowrap; flex-shrink: 0; }
.item-note { font-size: 11.5px; color: var(--muted); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.item-size { font: 400 11.5px var(--num); color: var(--muted); white-space: nowrap; min-width: 68px; text-align: right; }
.item-time { font: 400 11px var(--num); color: var(--faint); white-space: nowrap; min-width: 116px; text-align: right; }
.item-acts { display: inline-flex; gap: 4px; }
@media (max-width: 720px) { .item-time { display: none; } }

/* 右侧详情预览栏 */
.side-card { position: sticky; top: 18px; }
.side-b { padding: 15px; display: grid; gap: 13px; }
.pv-box { position: relative; border-radius: 10px; background: var(--bg-sunk); border: 1px solid var(--line); overflow: hidden; min-height: 140px; display: grid; place-items: center; padding: 10px; }
.pv-box img { width: 100%; max-height: 520px; object-fit: contain; border-radius: 6px; cursor: zoom-in; transition: transform .18s ease; }
.pv-box img:hover { opacity: .95; }
.pv-box video { width: 100%; max-height: 460px; object-fit: contain; border-radius: 6px; }
.pv-box audio { width: 100%; }
.pv-box pre { margin: 0; width: 100%; max-height: 360px; overflow: auto; font: 400 11px/1.55 var(--num); color: #DDD8CC; white-space: pre-wrap; word-break: break-all; }
.pv-tools { position: absolute; right: 10px; top: 10px; display: flex; gap: 6px; }
.pv-tools .btn { background: rgba(16,15,14,.82); color: var(--text); backdrop-filter: blur(8px); border-color: rgba(241,239,234,.24); }
.pv-tools .btn:hover { background: rgba(36,33,30,.96); color: var(--acc-ink); border-color: var(--acc-bd); }
.kv { display: grid; gap: 6px; font-size: 12px; }
.kv div { display: flex; justify-content: space-between; gap: 12px; color: var(--muted); }
.kv span { white-space: nowrap; flex-shrink: 0; }
.kv b { color: var(--text-2); font-family: var(--num); font-weight: 500; text-align: right; word-break: break-all; }
.act-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 7px; }
.empty { padding: 30px 16px; text-align: center; color: var(--muted); font-size: 13px; }

/* 全屏高清看图灯箱 */
.lb {
  position: fixed; inset: 0; z-index: 120; background: rgba(8,7,6,.92); backdrop-filter: blur(10px);
  display: grid; grid-template-rows: auto minmax(0,1fr); padding: 14px 20px 18px; gap: 12px;
  overflow: hidden;
}
.lb-bar {
  display: flex; align-items: center; justify-content: space-between; gap: 12px; flex-wrap: wrap;
  padding: 8px 12px; border-radius: 10px; background: rgba(23,22,20,.94); border: 1px solid var(--line-hi);
}
.lb-info { display: flex; align-items: baseline; gap: 10px; min-width: 0; }
.lb-info b { font-size: 13.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 44vw; }
.lb-info span { font: 400 11.5px var(--num); color: var(--muted); white-space: nowrap; }
.lb-acts { display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
.lb-stage {
  position: relative; min-width: 0; min-height: 0; width: 100%; height: 100%;
  display: flex; align-items: center; justify-content: center; overflow: hidden;
  border-radius: 12px; background: rgba(11,10,9,.65); border: 1px solid var(--line); padding: 14px;
}
.lb-stage img {
  display: block; width: auto; height: auto;
  max-width: calc(100vw - 132px); max-height: calc(100vh - 124px);
  object-fit: contain; border-radius: 6px; cursor: zoom-in;
  box-shadow: 0 12px 40px rgba(0,0,0,.55);
}
.lb-stage.zoomed {
  display: block; overflow: auto; padding: 20px; text-align: center; cursor: grab;
}
.lb-stage.zoomed.dragging { cursor: grabbing; user-select: none; }
.lb-stage.zoomed img {
  display: inline-block; max-width: none; max-height: none; cursor: zoom-out;
}
.lb-nav {
  position: fixed; top: 52%; transform: translateY(-50%); width: 42px; height: 42px; border-radius: 50%;
  border: 1px solid var(--line-hi); background: rgba(23,22,20,.85); color: var(--text); font-size: 20px;
  display: grid; place-items: center; cursor: pointer; z-index: 125;
}
.lb-nav:hover { background: var(--surface-hi); border-color: var(--acc-bd); color: var(--acc-ink); }
.lb-nav.prev { left: 26px; }
.lb-nav.next { right: 26px; }
.toasts { position: fixed; right: 16px; bottom: 16px; z-index: 99; display: grid; gap: 8px; }
.toast { padding: 10px 14px; border-radius: 9px; background: #23211F; border: 1px solid var(--line-hi); font-size: 12.5px; box-shadow: 0 12px 30px rgba(0,0,0,.45); }
.toast.ok { border-color: rgba(88,184,125,.4); }
.toast.err { border-color: rgba(224,106,90,.5); }
</style>
</head>
<body>
<svg width="0" height="0" style="position:absolute" aria-hidden="true">
  <symbol id="i-folder" viewBox="0 0 24 24"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></symbol>
  <symbol id="i-lock" viewBox="0 0 24 24"><rect x="4" y="11" width="16" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/></symbol>
  <symbol id="i-file" viewBox="0 0 24 24"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/></symbol>
  <symbol id="i-up" viewBox="0 0 24 24"><path d="M12 16V4M7 9l5-5 5 5M4 20h16"/></symbol>
  <symbol id="i-down" viewBox="0 0 24 24"><path d="M12 4v12M7 11l5 5 5-5M4 20h16"/></symbol>
  <symbol id="i-ref" viewBox="0 0 24 24"><path d="M21 12a9 9 0 1 1-2.6-6.4"/><path d="M21 3v6h-6"/></symbol>
  <symbol id="i-plus" viewBox="0 0 24 24"><path d="M12 5v14M5 12h14"/></symbol>
  <symbol id="i-trash" viewBox="0 0 24 24"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/></symbol>
  <symbol id="i-cloud" viewBox="0 0 24 24"><path d="M17.5 19a4.5 4.5 0 1 0-1.4-8.8A6 6 0 0 0 4.6 12.6 3.5 3.5 0 0 0 6 19z"/></symbol>
</svg>

<div class="wrap">
  <header class="top">
    <div>
      <div class="eyebrow">
        <span>Google Drive 实时直连</span>
        <span class="chip" id="chipMount">检测挂载状态…</span>
        <span class="chip" id="chipSpace" hidden>--</span>
        <span class="chip" id="chipVmSpace" style="color:var(--muted);background:var(--panel);border-color:var(--line);" hidden>--</span>
      </div>
      <h1>云盘文件管理</h1>
      <p class="sub">自由上传、下载、预览、整理你的 Google Drive；工坊自带模型与数据已收拢至只读保护区，防止误删。</p>
    </div>
    <div class="top-acts">
      <button class="btn" id="btnBackupNow" type="button" hidden><svg class="ico"><use href="#i-cloud"/></svg>备份工坊数据</button>
      <button class="btn" id="btnImportRender" type="button" hidden>从 3D 渲染导入成品</button>
      <button class="btn" id="btnRefresh" type="button"><svg class="ico"><use href="#i-ref"/></svg>刷新</button>
    </div>
  </header>

  <!-- 未挂载引导卡 -->
  <section class="guide" id="unmountedCard" hidden>
    <h2>Google Drive 尚未挂载到当前云端实例</h2>
    <p>Google 安全策略要求挂载个人云盘时由你本人在浏览器点击一次授权确认。只需在你的 Mac 终端执行下面这行命令（约 10 秒），授权完成后本页面会<b>自动检测并直接显示你的云盘内容</b>：</p>
    <div class="cmd-row">
      <code id="mountCmdText">colab drivemount -s g4-studio</code>
      <button class="btn btn-p btn-sm" id="btnCopyMount" type="button">复制命令</button>
    </div>
    <p style="font-size:12px;color:var(--muted);">提示：挂载不会影响正在运行的 ComfyUI / Tela / 3D 渲染任务；挂载成功后，云盘内的 6 个工坊模型与备份目录会自动收进「系统自带 · 请勿删除」只读保护文件夹。</p>
    <div><button class="btn" id="btnRecheckMount" type="button"><svg class="ico"><use href="#i-ref"/></svg>我已授权，重新检测</button></div>
  </section>

  <!-- 已挂载主面板 -->
  <div class="grid" id="mainGrid" hidden>
    <section class="card">
      <div class="toolbar">
        <nav class="crumbs" id="crumbs"></nav>
        <div class="tools-r">
          <input type="text" id="searchInput" placeholder="搜索当前目录…" style="width:155px;">
          <button class="btn btn-sm" id="btnNewFolder" type="button"><svg class="ico"><use href="#i-plus"/></svg>新建文件夹</button>
        </div>
      </div>

      <div class="sys-banner" id="sysBanner" hidden>
        <span><b>系统自带只读保护区</b>：这里存放网页端工坊的模型缓存与备份数据，仅支持查看与下载，已禁止修改或删除。</span>
        <button class="btn btn-sm" id="btnBackRoot" type="button">返回个人云盘</button>
      </div>

      <div class="drop-zone" id="dropZone">
        <div>
          <p><b>拖拽文件到这里上传</b>，或点击选择本地文件（支持多选、大文件直传）</p>
          <small id="dropHint">将上传到：我的云盘根目录</small>
        </div>
        <div style="display:flex;align-items:center;gap:10px;">
          <label class="chk" onclick="event.stopPropagation()"><input type="checkbox" id="upUnzip">自动解压 .zip</label>
          <span class="btn btn-sm btn-p"><svg class="ico"><use href="#i-up"/></svg>选择文件</span>
        </div>
        <input type="file" id="fileInput" hidden multiple>
      </div>

      <div class="up-bar" id="upBar" hidden>
        <span id="upText">正在上传…</span>
        <div class="up-track"><i id="upFill"></i></div>
      </div>

      <!-- 内联新建文件夹 / 导入渲染成品条 -->
      <div class="inline-bar" id="mkdirBar" hidden>
        <input type="text" id="mkdirInput" placeholder="输入新文件夹名称">
        <button class="btn btn-sm btn-p" id="btnMkdirOk" type="button">创建</button>
        <button class="btn btn-sm" id="btnMkdirCancel" type="button">取消</button>
      </div>

      <div class="inline-bar" id="renderImportBar" hidden>
        <select id="renderOutSel"></select>
        <button class="btn btn-sm btn-p" id="btnRenderImportOk" type="button">归档到当前云盘目录</button>
        <button class="btn btn-sm" id="btnRenderImportCancel" type="button">取消</button>
      </div>

      <div class="list" id="fileList"></div>
    </section>

    <!-- 右侧预览与操作栏 -->
    <aside class="card side-card">
      <div class="toolbar">
        <strong style="font-size:13.5px;" id="sideTitle">文件详情与预览</strong>
      </div>
      <div class="side-b" id="sideBody">
        <div class="empty">点击左侧任意文件查看预览、下载或管理；双击文件夹进入下一级，双击图片弹出高清大图。</div>
      </div>
    </aside>
  </div>
</div>

<!-- 全屏高清看图灯箱 -->
<div class="lb" id="lightbox" hidden>
  <div class="lb-bar">
    <div class="lb-info"><b id="lbName">--</b><span id="lbMeta">--</span></div>
    <div class="lb-acts">
      <button class="btn btn-sm" id="lbZoomBtn" type="button">1:1 原图</button>
      <a class="btn btn-sm btn-p" id="lbDlBtn" href="#" download><svg class="ico"><use href="#i-down"/></svg>下载原图</a>
      <button class="btn btn-sm" id="lbCloseBtn" type="button">关闭 (Esc)</button>
    </div>
  </div>
  <div class="lb-stage" id="lbStage"><img id="lbImg" alt=""></div>
  <button class="lb-nav prev" id="lbPrev" type="button" title="上一张 (←)">‹</button>
  <button class="lb-nav next" id="lbNext" type="button" title="下一张 (→)">›</button>
</div>
<div class="toasts" id="toasts"></div>

<script>
(() => {
  const $ = (s) => document.querySelector(s);
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const fmtSize = (b) => !b ? "—" : b < 1024 ? (b + " B") : b < 1048576 ? ((b/1024).toFixed(1) + " KB") : b < 1073741824 ? ((b/1048576).toFixed(1) + " MB") : ((b/1073741824).toFixed(2) + " GB");
  const fmtTime = (t) => {
    if (!t) return "—";
    const d = new Date(t * 1000);
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${p(d.getMonth()+1)}-${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };
  function toast(msg, kind) {
    const el = document.createElement("div");
    el.className = "toast " + (kind || "");
    el.textContent = msg;
    $("#toasts").appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  let curPath = "", curData = null, selItem = null, armedDelete = "", mounted = false;
  let lastClickPath = "", lastClickTs = 0;
  const IMG_EXTS = new Set([".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp"]);
  const isImageItem = (it) => !!(it && !it.is_dir && IMG_EXTS.has((it.ext || "").toLowerCase()));

  // ── 全屏高清看图灯箱 ──
  let lbList = [], lbIdx = -1;
  function openLightbox(item) {
    if (!isImageItem(item)) return;
    lbList = (curData && curData.items ? curData.items : []).filter(isImageItem);
    lbIdx = lbList.findIndex((x) => x.path === item.path);
    if (lbIdx < 0) { lbList = [item]; lbIdx = 0; }
    showLightboxAt(lbIdx);
    $("#lightbox").hidden = false;
  }
  function showLightboxAt(idx) {
    if (!lbList.length) return;
    lbIdx = (idx + lbList.length) % lbList.length;
    const it = lbList[lbIdx];
    const viewUrl = "api/download?inline=1&path=" + encodeURIComponent(it.path);
    const dlUrl = "api/download?path=" + encodeURIComponent(it.path);
    const img = $("#lbImg"), stg = $("#lbStage");
    stg.classList.remove("zoomed");
    $("#lbZoomBtn").textContent = "1:1 原图";
    $("#lbName").textContent = it.name;
    $("#lbMeta").textContent = `${fmtSize(it.size)} · ${lbIdx + 1}/${lbList.length}`;
    $("#lbDlBtn").href = dlUrl;
    $("#lbDlBtn").setAttribute("download", it.name);
    $("#lbPrev").hidden = lbList.length <= 1;
    $("#lbNext").hidden = lbList.length <= 1;
    img.onload = () => {
      if (img.naturalWidth) $("#lbMeta").textContent = `${img.naturalWidth}×${img.naturalHeight} · ${fmtSize(it.size)} · ${lbIdx + 1}/${lbList.length}`;
    };
    img.src = viewUrl;
    selItem = it;
    syncSelectionClass();
    renderSide();
  }
  function closeLightbox() { $("#lightbox").hidden = true; $("#lbImg").src = ""; }
  $("#lbCloseBtn").onclick = closeLightbox;
  $("#lbPrev").onclick = () => showLightboxAt(lbIdx - 1);
  $("#lbNext").onclick = () => showLightboxAt(lbIdx + 1);
  function toggleLbZoom() {
    const stg = $("#lbStage");
    const z = stg.classList.toggle("zoomed");
    $("#lbZoomBtn").textContent = z ? "适应屏幕" : "1:1 原图";
    if (z) {
      requestAnimationFrame(() => {
        stg.scrollLeft = Math.max(0, (stg.scrollWidth - stg.clientWidth) / 2);
        stg.scrollTop = Math.max(0, (stg.scrollHeight - stg.clientHeight) / 2);
      });
    } else {
      stg.scrollLeft = 0;
      stg.scrollTop = 0;
    }
  }
  $("#lbZoomBtn").onclick = toggleLbZoom;
  // 1:1 放大状态下支持鼠标按住拖拽看图；轻点切换缩放
  let dragSt = null, dragMoved = false;
  $("#lbStage").addEventListener("mousedown", (e) => {
    const stg = $("#lbStage");
    if (!stg.classList.contains("zoomed")) return;
    dragMoved = false;
    dragSt = { x: e.clientX, y: e.clientY, sl: stg.scrollLeft, st: stg.scrollTop };
    stg.classList.add("dragging");
  });
  window.addEventListener("mousemove", (e) => {
    if (!dragSt) return;
    const dx = e.clientX - dragSt.x, dy = e.clientY - dragSt.y;
    if (Math.abs(dx) > 4 || Math.abs(dy) > 4) dragMoved = true;
    const stg = $("#lbStage");
    stg.scrollLeft = dragSt.sl - dx;
    stg.scrollTop = dragSt.st - dy;
  });
  window.addEventListener("mouseup", () => {
    if (!dragSt) return;
    dragSt = null;
    $("#lbStage").classList.remove("dragging");
  });
  $("#lbImg").onclick = (e) => {
    e.stopPropagation();
    if (dragMoved) { dragMoved = false; return; }
    toggleLbZoom();
  };
  $("#lbStage").onclick = (e) => {
    if (dragMoved) { dragMoved = false; return; }
    if (e.target === $("#lbStage")) closeLightbox();
  };
  window.addEventListener("keydown", (e) => {
    if ($("#lightbox").hidden) return;
    if (e.key === "Escape") { e.preventDefault(); closeLightbox(); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); showLightboxAt(lbIdx - 1); }
    else if (e.key === "ArrowRight") { e.preventDefault(); showLightboxAt(lbIdx + 1); }
  });

  function syncSelectionClass() {
    document.querySelectorAll("#fileList .item").forEach((el) => {
      el.classList.toggle("sel", !!(selItem && el.dataset.path === selItem.path));
    });
  }

  function enterDir(path) {
    selItem = null;
    lastClickPath = "";
    lastClickTs = 0;
    loadDir(path);
    renderSide();
  }

  async function loadDir(path, silent) {
    try {
      const r = await fetch("/api/list?path=" + encodeURIComponent(path || ""), { cache: "no-store" });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.error || ("HTTP " + r.status));
      mounted = !!d.mounted;
      updateMountUI(d.usage || {});
      if (!mounted) return;
      curPath = d.path || "";
      curData = d;
      armedDelete = "";
      renderList();
      if (selItem && !(d.items || []).some((x) => x.path === selItem.path)) {
        selItem = null;
        renderSide();
      }
    } catch (e) {
      if (!silent) toast("读取目录失败：" + e.message, "err");
    }
  }

  function updateMountUI(u) {
    const cm = $("#chipMount"), cs = $("#chipSpace"), cv = $("#chipVmSpace");
    if (u.mounted) {
      cm.textContent = "Google Drive 已挂载";
      cm.className = "chip ok";
      if (u.drive_total_text) {
        cs.hidden = false;
        cs.textContent = `云端硬盘：已用 ${u.drive_used_text} / 共 ${u.drive_total_text}（剩 ${u.drive_free_text} · ${u.drive_used_pct}%）`;
      } else {
        cs.hidden = true;
      }
      if (typeof u.vm_free_gb === "number") {
        cv.hidden = false;
        cv.textContent = `主机盘剩 ${u.vm_free_gb} / ${u.vm_total_gb} GB`;
      } else {
        cv.hidden = true;
      }
      $("#unmountedCard").hidden = true;
      $("#mainGrid").hidden = false;
      $("#btnBackupNow").hidden = false;
      $("#btnImportRender").hidden = false;
    } else {
      cm.textContent = "未挂载";
      cm.className = "chip off";
      cs.hidden = true;
      cv.hidden = true;
      $("#unmountedCard").hidden = false;
      $("#mainGrid").hidden = true;
      $("#btnBackupNow").hidden = true;
      $("#btnImportRender").hidden = true;
    }
  }

  function renderList() {
    if (!curData) return;
    const ro = !!curData.readonly;
    $("#sysBanner").hidden = !ro;
    $("#dropZone").hidden = ro;
    $("#btnNewFolder").hidden = ro;
    $("#mkdirBar").hidden = true;
    $("#dropHint").textContent = "将上传到：" + (curPath ? ("我的云盘 / " + curPath) : "我的云盘根目录");

    $("#crumbs").innerHTML = (curData.breadcrumbs || []).map((c, i, arr) =>
      (i > 0 ? '<span class="crumb-sep">/</span>' : "") +
      `<button class="crumb${i === arr.length - 1 ? " cur" : ""}" data-nav="${esc(c.path)}">${esc(c.name)}</button>`
    ).join("");

    const kw = ($("#searchInput").value || "").trim().toLowerCase();
    const items = (curData.items || []).filter((it) => !kw || (it.display_name || it.name).toLowerCase().includes(kw) || (it.note || "").toLowerCase().includes(kw));
    const parentPath = curPath.includes("/") ? curPath.slice(0, curPath.lastIndexOf("/")) : "";
    const backRow = curPath && !kw ? `
      <div class="item dir" data-back="${esc(parentPath)}">
        <span class="item-ico"><svg class="ico"><use href="#i-folder"/></svg></span>
        <div class="item-main"><div class="item-name"><span>.. 返回上一级</span></div></div>
        <span class="item-size"></span><span class="item-time"></span><span class="item-acts"></span>
      </div>` : "";
    if (!items.length) {
      $("#fileList").innerHTML = backRow + `<div class="empty">${kw ? "没有匹配的文件或文件夹" : (ro ? "此系统目录目前为空" : "当前目录为空，直接把本地文件拖到上方区域即可上传。")}</div>`;
      return;
    }

    $("#fileList").innerHTML = backRow + items.map((it) => {
      const ico = it.is_system ? "i-lock" : (it.is_dir ? "i-folder" : "i-file");
      const cls = "item" + (it.is_system ? " sys" : "") + (it.is_dir ? " dir" : "") + (selItem && selItem.path === it.path ? " sel" : "");
      const dlHref = it.is_dir
        ? ("api/zip?path=" + encodeURIComponent(it.path))
        : ("api/download?path=" + encodeURIComponent(it.path));
      const canDel = !it.readonly && !it.is_system;
      const isArmed = armedDelete === it.path;
      return `
        <div class="${cls}" data-path="${esc(it.path)}">
          <span class="item-ico"><svg class="ico"><use href="#${ico}"/></svg></span>
          <div class="item-main">
            <div class="item-name">
              <span>${esc(it.display_name || it.name)}</span>
              ${it.virtual_root ? '<span class="sys-tag">只读保护</span>' : (it.is_system ? '<span class="sys-tag">系统自带</span>' : '')}
            </div>
            ${it.note ? `<div class="item-note">${esc(it.note)}</div>` : ""}
          </div>
          <span class="item-size">${it.is_dir ? "文件夹" : fmtSize(it.size)}</span>
          <span class="item-time">${fmtTime(it.mtime)}</span>
          <span class="item-acts">
            ${isImageItem(it) ? `<button class="btn btn-sm" type="button" data-preview="${esc(it.path)}">大图</button>` : ""}
            ${it.virtual_root ? `<button class="btn btn-sm" type="button" data-open-dir="${esc(it.path)}">查看</button>` : `<a class="btn btn-sm" href="${dlHref}" ${it.is_dir ? 'target="_blank"' : `download="${esc(it.name)}"`}>${it.is_dir ? "打包" : "下载"}</a>`}
            ${canDel ? `<button class="btn btn-sm btn-d${isArmed ? " armed" : ""}" type="button" data-del="${esc(it.path)}">${isArmed ? "确认删" : "删"}</button>` : ""}
          </span>
        </div>`;
    }).join("");
  }

  async function renderSide() {
    const body = $("#sideBody");
    if (!selItem) {
      $("#sideTitle").textContent = "文件详情与预览";
      body.innerHTML = '<div class="empty">点击左侧任意文件查看预览、下载或管理；双击文件夹进入下一级。</div>';
      return;
    }
    const it = selItem;
    $("#sideTitle").textContent = it.display_name || it.name;
    const dlUrl = it.is_dir
      ? ("api/zip?path=" + encodeURIComponent(it.path))
      : ("api/download?path=" + encodeURIComponent(it.path));
    const viewUrl = "api/download?inline=1&path=" + encodeURIComponent(it.path);

    let pv = "";
    if (it.is_dir) {
      pv = `<div class="pv-box"><div style="text-align:center;color:var(--muted);font-size:12.5px;">${it.is_system ? "系统只读保护目录（禁止删除或修改）" : "个人文件夹"}<br><br><button class="btn btn-sm btn-p" id="btnSideEnter">打开此文件夹</button></div></div>`;
    } else if (isImageItem(it)) {
      pv = `<div class="pv-box">
        <img id="sidePvImg" src="${viewUrl}" alt="${esc(it.name)}" title="点击放大查看高清原图">
        <div class="pv-tools">
          <button class="btn btn-sm" id="btnSideZoom" type="button">大图预览</button>
          <a class="btn btn-sm" href="${dlUrl}" download="${esc(it.name)}"><svg class="ico"><use href="#i-down"/></svg>下载</a>
        </div>
      </div>`;
    } else if ([".mp4",".webm",".mov"].includes(it.ext)) {
      pv = `<div class="pv-box"><video controls src="${viewUrl}"></video></div>`;
    } else if ([".mp3",".wav",".m4a",".ogg",".flac"].includes(it.ext)) {
      pv = `<div class="pv-box"><audio controls src="${viewUrl}"></audio></div>`;
    } else if ([".txt",".md",".json",".py",".js",".mjs",".srt",".csv",".log",".yaml",".yml"].includes(it.ext) && it.size < 300000) {
      pv = `<div class="pv-box"><pre id="textPreview">加载预览中…</pre></div>`;
    } else {
      pv = `<div class="pv-box"><div style="color:var(--muted);font-size:12px;">${esc(it.ext || "文件")} · 支持直接下载</div></div>`;
    }

    const canEdit = !it.readonly && !it.is_system;
    body.innerHTML = `
      ${pv}
      <div class="kv">
        <div><span>路径</span><b>${esc(it.path)}</b></div>
        <div><span>大小</span><b>${it.is_dir ? "文件夹" : fmtSize(it.size)}</b></div>
        <div><span>修改时间</span><b>${fmtTime(it.mtime)}</b></div>
        <div><span>权限</span><b>${it.is_system ? "系统只读保护" : "个人可读写"}</b></div>
      </div>
      <div class="act-grid">
        ${it.virtual_root ? `<button class="btn btn-p" id="btnSideEnter2">进入查看</button>` : `<a class="btn btn-p" href="${dlUrl}" ${it.is_dir ? 'target="_blank"' : `download="${esc(it.name)}"`}><svg class="ico"><use href="#i-down"/></svg>${it.is_dir ? "打包 ZIP 下载" : "下载到本地"}</a>`}
        ${!it.virtual_root ? `<button class="btn" id="btnSendRender">拷到 3D 渲染</button>` : ""}
        ${canEdit ? `<button class="btn" id="btnRenameShow">重命名</button>` : ""}
        ${canEdit ? `<button class="btn" id="btnMoveShow">移动到…</button>` : ""}
      </div>
      <div class="inline-bar" id="renameBar" hidden style="margin:0;">
        <input type="text" id="renameInput" value="${esc(it.name)}">
        <button class="btn btn-sm btn-p" id="btnRenameOk">确定</button>
      </div>
      <div class="inline-bar" id="moveBar" hidden style="margin:0;">
        <select id="moveSelect"></select>
        <button class="btn btn-sm btn-p" id="btnMoveOk">移动</button>
      </div>
      ${canEdit ? `<button class="btn btn-d" id="btnSideDel"><svg class="ico"><use href="#i-trash"/></svg>删除此${it.is_dir ? "文件夹" : "文件"}</button>` : ""}
    `;

    const tp = $("#textPreview");
    if (tp) {
      fetch(viewUrl).then((r) => r.text()).then((t) => { tp.textContent = t.slice(0, 12000); }).catch(() => { tp.textContent = "无法预览文本"; });
    }
    const enterFn = () => { selItem = null; loadDir(it.path); renderSide(); };
    if ($("#btnSideEnter")) $("#btnSideEnter").onclick = enterFn;
    if ($("#btnSideEnter2")) $("#btnSideEnter2").onclick = enterFn;
    if ($("#sidePvImg")) $("#sidePvImg").onclick = () => openLightbox(it);
    if ($("#btnSideZoom")) $("#btnSideZoom").onclick = () => openLightbox(it);
    if ($("#btnSendRender")) $("#btnSendRender").onclick = async () => {
      try {
        const r = await fetch("/api/copy-to-render", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: it.path }) });
        const d = await r.json();
        if (!r.ok || !d.ok) throw new Error(d.error || ("HTTP " + r.status));
        toast("已复制到 3D 渲染工作区：" + d.dest, "ok");
      } catch (e) { toast("复制失败：" + e.message, "err"); }
    };
    if ($("#btnRenameShow")) $("#btnRenameShow").onclick = () => { $("#renameBar").hidden = !$("#renameBar").hidden; $("#moveBar").hidden = true; $("#renameInput").focus(); };
    if ($("#btnRenameOk")) $("#btnRenameOk").onclick = async () => {
      const nn = $("#renameInput").value.trim();
      if (!nn || nn === it.name) return;
      const r = await fetch("/api/rename", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: it.path, new_name: nn }) });
      const d = await r.json();
      if (r.ok && d.ok) { toast("已重命名为 " + nn, "ok"); selItem = null; loadDir(curPath); renderSide(); }
      else toast(d.error || "重命名失败", "err");
    };
    if ($("#btnMoveShow")) $("#btnMoveShow").onclick = async () => {
      const bar = $("#moveBar");
      bar.hidden = !bar.hidden; $("#renameBar").hidden = true;
      if (!bar.hidden) {
        const d = await fetch("/api/dirs").then((r) => r.json());
        $("#moveSelect").innerHTML = (d.dirs || [""]).map((p) => `<option value="${esc(p)}">${esc(p ? ("我的云盘 / " + p) : "我的云盘根目录")}</option>`).join("");
      }
    };
    if ($("#btnMoveOk")) $("#btnMoveOk").onclick = async () => {
      const dst = $("#moveSelect").value;
      const r = await fetch("/api/move", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: it.path, target_dir: dst }) });
      const d = await r.json();
      if (r.ok && d.ok) { toast("已移动完成", "ok"); selItem = null; loadDir(curPath); renderSide(); }
      else toast(d.error || "移动失败", "err");
    };
    if ($("#btnSideDel")) $("#btnSideDel").onclick = async () => {
      const b = $("#btnSideDel");
      if (!b.classList.contains("armed")) {
        b.classList.add("armed");
        b.textContent = "再点一次确认永久删除";
        return;
      }
      await doDelete(it.path);
    };
  }

  async function doDelete(path) {
    const r = await fetch("/api/item?path=" + encodeURIComponent(path), { method: "DELETE" });
    const d = await r.json();
    if (r.ok && d.ok) {
      toast("已删除：" + path, "ok");
      if (selItem && selItem.path === path) { selItem = null; renderSide(); }
      loadDir(curPath);
    } else {
      toast(d.error || "删除失败", "err");
    }
  }

  // 事件绑定
  $("#crumbs").addEventListener("click", (e) => {
    const b = e.target.closest("[data-nav]");
    if (b) { selItem = null; loadDir(b.dataset.nav); renderSide(); }
  });
  $("#btnBackRoot").onclick = () => { selItem = null; loadDir(""); renderSide(); };
  $("#searchInput").addEventListener("input", renderList);

  $("#fileList").addEventListener("click", (e) => {
    const od = e.target.closest("[data-open-dir]");
    if (od) { enterDir(od.dataset.openDir); return; }
    const pv = e.target.closest("[data-preview]");
    if (pv && curData) {
      const target = (curData.items || []).find((x) => x.path === pv.dataset.preview);
      if (target) openLightbox(target);
      return;
    }
    const bd = e.target.closest("[data-del]");
    if (bd) {
      const p = bd.dataset.del;
      if (armedDelete === p) { armedDelete = ""; doDelete(p); }
      else { armedDelete = p; renderList(); }
      return;
    }
    if (e.target.closest(".item-acts a")) return;
    const back = e.target.closest("[data-back]");
    if (back) { enterDir(back.dataset.back); return; }
    const row = e.target.closest(".item");
    if (!row || !curData) return;
    const it = (curData.items || []).find((x) => x.path === row.dataset.path);
    if (!it) return;
    const now = Date.now();
    // 原生双击或 450ms 内连点同一项：文件夹直接进入，图片直接弹高清大图
    if (lastClickPath === it.path && (now - lastClickTs) < 450) {
      if (it.is_dir) { enterDir(it.path); return; }
      if (isImageItem(it)) { openLightbox(it); return; }
    }
    lastClickPath = it.path;
    lastClickTs = now;
    if (it.virtual_root) { enterDir(it.path); return; }
    selItem = it;
    if (armedDelete) { armedDelete = ""; renderList(); }
    else syncSelectionClass();
    renderSide();
  });
  $("#fileList").addEventListener("dblclick", (e) => {
    if (e.target.closest(".item-acts")) return;
    const row = e.target.closest(".item");
    if (!row || !curData) return;
    const it = (curData.items || []).find((x) => x.path === row.dataset.path);
    if (!it) return;
    if (it.is_dir) enterDir(it.path);
    else if (isImageItem(it)) openLightbox(it);
  });

  // 上传（带 XHR 实时进度）
  const dz = $("#dropZone"), fi = $("#fileInput");
  dz.addEventListener("click", () => fi.click());
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("over"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("over"));
  dz.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("over"); if (e.dataTransfer.files.length) uploadBatch(e.dataTransfer.files); });
  fi.addEventListener("change", () => { if (fi.files.length) uploadBatch(fi.files); fi.value = ""; });

  async function uploadBatch(files) {
    const unzip = $("#upUnzip").checked ? "1" : "0";
    $("#upBar").hidden = false;
    let okN = 0;
    for (let i = 0; i < files.length; i++) {
      const f = files[i];
      $("#upText").textContent = `上传 (${i+1}/${files.length}): ${f.name} (${fmtSize(f.size)})…`;
      $("#upFill").style.width = "0%";
      try {
        await new Promise((resolve, reject) => {
          const xhr = new XMLHttpRequest();
          const qs = new URLSearchParams({ dir: curPath, unzip });
          xhr.open("POST", "/api/upload?" + qs.toString());
          xhr.setRequestHeader("X-Filename", encodeURIComponent(f.name));
          xhr.upload.onprogress = (ev) => {
            if (ev.lengthComputable) {
              const pct = Math.round(ev.loaded * 100 / ev.total);
              $("#upFill").style.width = pct + "%";
              $("#upText").textContent = `上传 (${i+1}/${files.length}): ${f.name} · ${pct}%`;
            }
          };
          xhr.onload = () => {
            try {
              const d = JSON.parse(xhr.responseText || "{}");
              if (xhr.status >= 200 && xhr.status < 300 && d.ok) resolve(d);
              else reject(new Error(d.error || ("HTTP " + xhr.status)));
            } catch (e) { reject(e); }
          };
          xhr.onerror = () => reject(new Error("网络错误"));
          xhr.send(f);
        });
        okN += 1;
      } catch (e) {
        toast(`上传 ${f.name} 失败：${e.message}`, "err");
      }
    }
    $("#upBar").hidden = true;
    if (okN) { toast(`成功上传 ${okN} 个文件到云盘`, "ok"); loadDir(curPath); }
  }

  // 新建文件夹
  $("#btnNewFolder").onclick = () => { $("#mkdirBar").hidden = !$("#mkdirBar").hidden; $("#renderImportBar").hidden = true; $("#mkdirInput").value = ""; $("#mkdirInput").focus(); };
  $("#btnMkdirCancel").onclick = () => { $("#mkdirBar").hidden = true; };
  async function doMkdir() {
    const name = $("#mkdirInput").value.trim();
    if (!name) return;
    const r = await fetch("/api/mkdir", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ dir: curPath, name }) });
    const d = await r.json();
    if (r.ok && d.ok) { $("#mkdirBar").hidden = true; toast("已新建文件夹：" + name, "ok"); loadDir(curPath); }
    else toast(d.error || "创建失败", "err");
  }
  $("#btnMkdirOk").onclick = doMkdir;
  $("#mkdirInput").addEventListener("keydown", (e) => { if (e.key === "Enter") doMkdir(); });

  // 从 3D 渲染导入成品到当前云盘目录
  $("#btnImportRender").onclick = async () => {
    const bar = $("#renderImportBar");
    bar.hidden = !bar.hidden; $("#mkdirBar").hidden = true;
    if (!bar.hidden) {
      const d = await fetch("/api/render-outputs").then((r) => r.json());
      const items = d.items || [];
      $("#renderOutSel").innerHTML = items.length
        ? items.map((x) => `<option value="${esc(x.name)}">${esc(x.name)} (${x.is_dir ? "目录" : fmtSize(x.size)})</option>`).join("")
        : '<option value="">3D 渲染工作区暂无输出</option>';
    }
  };
  $("#btnRenderImportCancel").onclick = () => { $("#renderImportBar").hidden = true; };
  $("#btnRenderImportOk").onclick = async () => {
    const name = $("#renderOutSel").value;
    if (!name) return;
    const r = await fetch("/api/import-from-render", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ render_output: name, target_dir: curPath }) });
    const d = await r.json();
    if (r.ok && d.ok) { $("#renderImportBar").hidden = true; toast("已归档到云盘：" + d.dest, "ok"); loadDir(curPath); }
    else toast(d.error || "归档失败", "err");
  };

  // 备份工坊数据
  $("#btnBackupNow").onclick = async () => {
    const b = $("#btnBackupNow");
    b.disabled = true;
    try {
      const r = await fetch("/api/backup-studio", { method: "POST" });
      const d = await r.json();
      if (r.ok && d.ok) toast(`已增量备份 ${d.copied_files} 个文件 (${d.copied_mb} MB) 至系统保护区`, "ok");
      else toast(d.error || "备份失败", "err");
    } catch (e) { toast("备份出错：" + e.message, "err"); }
    finally { b.disabled = false; }
  };

  $("#btnCopyMount").onclick = async () => {
    try { await navigator.clipboard.writeText($("#mountCmdText").textContent); toast("已复制挂载命令，请在本地终端粘贴运行", "ok"); }
    catch (e) { toast("复制失败，请手动选中复制", "err"); }
  };
  $("#btnRefresh").onclick = () => loadDir(curPath);
  $("#btnRecheckMount").onclick = () => loadDir("");

  loadDir("");
  // 未挂载时每 4 秒自动静默检测一次，用户终端授权完立刻秒切进云盘
  setInterval(() => { if (!mounted && !document.hidden) loadDir("", true); }, 4000);
})();
</script>
</body>
</html>
"""


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class DriveStudioHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8", extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj: dict, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _read_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n > 0 else b"{}"
        try:
            d = json.loads(raw.decode("utf-8") or "{}")
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _serve_file(self, path: Path, inline: bool = False) -> None:
        ctype, _ = mimetypes.guess_type(str(path))
        ctype = ctype or "application/octet-stream"
        size = path.stat().st_size
        disp = "inline" if inline else "attachment"
        encoded = urllib.parse.quote(path.name)
        disp_hdr = f"{disp}; filename*=UTF-8''{encoded}"

        rng = self.headers.get("Range") or ""
        m = re.match(r"bytes=(\d*)-(\d*)", rng)
        if m and (m.group(1) or m.group(2)):
            start = int(m.group(1)) if m.group(1) else 0
            end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
            if start > end or start >= size:
                self._send(416, b"", ctype)
                return
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Disposition", disp_hdr)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(end - start + 1))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                with open(path, "rb") as f:
                    f.seek(start)
                    left = end - start + 1
                    while left > 0:
                        chunk = f.read(min(131072, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Disposition", disp_hdr)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(131072)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

    def _handle_upload(self, qs: dict) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            self._json({"ok": False, "error": "空文件"}, 400)
            return
        if length > MAX_UPLOAD_BYTES:
            self._json({"ok": False, "error": "单个文件超过 4 GB 上限"}, 413)
            return

        rel_dir = (qs.get("dir") or [""])[0]
        target_dir = _resolve_write_path(rel_dir, allow_root=True)
        target_dir.mkdir(parents=True, exist_ok=True)

        raw_name = urllib.parse.unquote(self.headers.get("X-Filename") or (qs.get("filename") or ["upload.bin"])[0])
        safe_fn = _safe_name(raw_name, "upload.bin")
        # 禁止在根目录覆盖系统目录名
        if target_dir.resolve() == DRIVE_MOUNT.resolve() and (safe_fn in SYSTEM_DIRS or safe_fn == SYSTEM_VIRTUAL):
            raise PermissionError("文件名与系统自带保护目录冲突，请换个名字")

        dst = target_dir / safe_fn
        rem = length
        with open(dst, "wb") as f:
            while rem > 0:
                chunk = self.rfile.read(min(262144, rem))
                if not chunk:
                    break
                f.write(chunk)
                rem -= len(chunk)

        unzip_flag = (qs.get("unzip") or ["0"])[0] in ("1", "true", "True", "yes")
        extracted = 0
        if unzip_flag and dst.suffix.lower() == ".zip":
            ex_name = _safe_name(dst.stem, "extracted")
            if target_dir.resolve() == DRIVE_MOUNT.resolve() and ex_name in SYSTEM_DIRS:
                ex_name += "_user"
            ex_dir = target_dir / ex_name
            ex_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(dst, "r") as zf:
                for m in zf.infolist():
                    if m.is_dir():
                        continue
                    mp = Path(m.filename)
                    if mp.is_absolute() or ".." in mp.parts or any(p.startswith("__MACOSX") for p in mp.parts):
                        continue
                    out_p = (ex_dir / mp).resolve()
                    try:
                        out_p.relative_to(ex_dir.resolve())
                    except ValueError:
                        continue
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(m, "r") as sf, open(out_p, "wb") as df:
                        shutil.copyfileobj(sf, df)
                    extracted += 1

        rel_saved = dst.resolve().relative_to(DRIVE_MOUNT.resolve()).as_posix()
        self._json({"ok": True, "path": rel_saved, "size": dst.stat().st_size, "extracted": extracted})

    def _handle_zip(self, rel: str) -> None:
        real_p, _, norm = _resolve_read_path(rel)
        if real_p is None:
            raise PermissionError("不支持打包整个虚拟系统根目录，请进入具体子目录后再打包")
        if not real_p.exists():
            raise FileNotFoundError(f"找不到路径: {norm}")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=2) as zf:
            if real_p.is_file():
                zf.write(real_p, real_p.name)
            else:
                for f in sorted(real_p.rglob("*")):
                    if f.is_file() and not f.name.startswith("."):
                        zf.write(f, f.relative_to(real_p).as_posix())
        data = buf.getvalue()
        zname = urllib.parse.quote(_safe_name(real_p.name, "drive_files") + ".zip")
        self._send(200, data, "application/zip", extra={"Content-Disposition": f"attachment; filename*=UTF-8''{zname}"})

    def _handle(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        try:
            if path in ("/", "/index.html") and self.command in ("GET", "HEAD"):
                sess_name = _current_session_name()
                html = UI_HTML.replace("colab drivemount -s g4-studio", f"colab drivemount -s {sess_name}")
                self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")
                return

            if path == "/api/status" and self.command in ("GET", "HEAD"):
                u = _drive_usage()
                self._json({"ok": True, "busy": False, "mounted": u["mounted"], "session_name": _current_session_name(), "usage": u, "system_dirs": list(SYSTEM_DIRS.keys())})
                return

            if path == "/api/list" and self.command in ("GET", "HEAD"):
                rel = (qs.get("path") or [""])[0]
                self._json(_list_dir(rel))
                return

            if path == "/api/dirs" and self.command in ("GET", "HEAD"):
                self._json({"ok": True, "dirs": _list_personal_dirs()})
                return

            if path == "/api/render-outputs" and self.command in ("GET", "HEAD"):
                self._json({"ok": True, "items": _list_render_outputs()})
                return

            if path == "/api/download" and self.command in ("GET", "HEAD"):
                rel = (qs.get("path") or [""])[0]
                inline = (qs.get("inline") or ["0"])[0] in ("1", "true")
                real_p, _, _ = _resolve_read_path(rel)
                if real_p is None or not real_p.exists() or real_p.is_dir():
                    self._json({"ok": False, "error": "文件不存在或目标是目录"}, 404)
                    return
                self._serve_file(real_p, inline=inline)
                return

            if path == "/api/zip" and self.command in ("GET", "HEAD"):
                rel = (qs.get("path") or [""])[0]
                self._handle_zip(rel)
                return

            if path == "/api/upload" and self.command == "POST":
                self._handle_upload(qs)
                return

            if path == "/api/mkdir" and self.command == "POST":
                body = self._read_json()
                parent = _resolve_write_path(str(body.get("dir") or ""), allow_root=True)
                name = _safe_name(str(body.get("name") or ""), "")
                if not name:
                    self._json({"ok": False, "error": "文件夹名称不能为空"}, 400)
                    return
                if parent.resolve() == DRIVE_MOUNT.resolve() and (name in SYSTEM_DIRS or name == SYSTEM_VIRTUAL):
                    raise PermissionError("名称与系统自带保护目录冲突，请换个名称")
                dst = parent / name
                dst.mkdir(parents=True, exist_ok=True)
                self._json({"ok": True, "path": dst.resolve().relative_to(DRIVE_MOUNT.resolve()).as_posix()})
                return

            if path == "/api/rename" and self.command == "POST":
                body = self._read_json()
                src = _resolve_write_path(str(body.get("path") or ""))
                if not src.exists():
                    raise FileNotFoundError("找不到要重命名的项")
                new_name = _safe_name(str(body.get("new_name") or ""), "")
                if not new_name:
                    self._json({"ok": False, "error": "新名称不能为空"}, 400)
                    return
                if src.parent.resolve() == DRIVE_MOUNT.resolve() and (new_name in SYSTEM_DIRS or new_name == SYSTEM_VIRTUAL):
                    raise PermissionError("不能重命名为系统自带目录名")
                dst = src.parent / new_name
                if dst.exists():
                    self._json({"ok": False, "error": "目标名称已存在"}, 409)
                    return
                src.rename(dst)
                self._json({"ok": True, "path": dst.resolve().relative_to(DRIVE_MOUNT.resolve()).as_posix()})
                return

            if path == "/api/move" and self.command == "POST":
                body = self._read_json()
                src = _resolve_write_path(str(body.get("path") or ""))
                if not src.exists():
                    raise FileNotFoundError("找不到要移动的项")
                dst_dir = _resolve_write_path(str(body.get("target_dir") or ""), allow_root=True)
                if not dst_dir.is_dir():
                    raise FileNotFoundError("目标目录不存在")
                if dst_dir.resolve() == DRIVE_MOUNT.resolve() and (src.name in SYSTEM_DIRS or src.name == SYSTEM_VIRTUAL):
                    raise PermissionError("目标名称与系统保护目录冲突")
                dst = dst_dir / src.name
                if dst.resolve() == src.resolve():
                    self._json({"ok": True, "path": dst.resolve().relative_to(DRIVE_MOUNT.resolve()).as_posix()})
                    return
                if dst.exists():
                    self._json({"ok": False, "error": "目标目录已有同名文件或文件夹"}, 409)
                    return
                shutil.move(str(src), str(dst))
                self._json({"ok": True, "path": dst.resolve().relative_to(DRIVE_MOUNT.resolve()).as_posix()})
                return

            if path == "/api/item" and self.command == "DELETE":
                rel = (qs.get("path") or [""])[0]
                target = _resolve_write_path(rel)
                if not target.exists():
                    raise FileNotFoundError("找不到要删除的项")
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
                self._json({"ok": True, "deleted": rel})
                return

            if path == "/api/copy-to-render" and self.command == "POST":
                body = self._read_json()
                src, _, _ = _resolve_read_path(str(body.get("path") or ""))
                if src is None or not src.exists():
                    raise FileNotFoundError("源文件不存在")
                dst_root = (RENDER_WORK.resolve() / "projects" / "from_drive")
                dst_root.mkdir(parents=True, exist_ok=True)
                dst = dst_root / src.name
                if src.is_dir():
                    if dst.exists():
                        shutil.rmtree(dst)
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)
                self._json({"ok": True, "dest": f"projects/from_drive/{src.name}"})
                return

            if path == "/api/import-from-render" and self.command == "POST":
                body = self._read_json()
                name = _safe_name(str(body.get("render_output") or ""), "")
                if not name:
                    self._json({"ok": False, "error": "请选择要归档的渲染输出"}, 400)
                    return
                src = (RENDER_WORK.resolve() / "outputs" / name).resolve()
                if not src.exists():
                    raise FileNotFoundError("找不到渲染输出")
                dst_dir = _resolve_write_path(str(body.get("target_dir") or ""), allow_root=True)
                dst = dst_dir / src.name
                if src.is_dir():
                    if dst.exists():
                        dst = dst_dir / f"{src.name}_{time.strftime('%H%M%S')}"
                    shutil.copytree(src, dst)
                else:
                    shutil.copy2(src, dst)
                self._json({"ok": True, "dest": dst.resolve().relative_to(DRIVE_MOUNT.resolve()).as_posix()})
                return

            if path == "/api/backup-studio" and self.command == "POST":
                auth = "Basic " + base64.b64encode(f"{AUTH_USER}:{AUTH_PASS}".encode()).decode()
                req = urllib.request.Request(
                    f"http://127.0.0.1:{GATEWAY_PORT}/studio/api/backup-data",
                    data=b"{}",
                    headers={"Authorization": auth, "Content-Type": "application/json"},
                    method="POST",
                )
                try:
                    with urllib.request.urlopen(req, timeout=120) as r:
                        self._send(r.status, r.read())
                except urllib.error.HTTPError as e:
                    self._send(e.code, e.read())
                return

            self._json({"ok": False, "error": f"Unknown path: {path}"}, 404)
        except PermissionError as e:
            self._json({"ok": False, "error": str(e)}, 403)
        except FileNotFoundError as e:
            self._json({"ok": False, "error": str(e)}, 404)
        except ValueError as e:
            self._json({"ok": False, "error": str(e)}, 400)
        except Exception as e:
            self._json({"ok": False, "error": str(e)}, 500)

    do_GET = do_POST = do_DELETE = do_HEAD = _handle


if __name__ == "__main__":
    print(f"[drive-studio] Listening on http://{HOST}:{PORT} (mount={DRIVE_MOUNT})", flush=True)
    ThreadingHTTPServer((HOST, PORT), DriveStudioHandler).serve_forever()
