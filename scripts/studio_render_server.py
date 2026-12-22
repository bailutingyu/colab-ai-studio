#!/usr/bin/env python3
"""3D 渲染工坊 (3D Render Studio, 监听 127.0.0.1:8960)：
  1. Blender 5.2.1 LTS 无头渲染（Cycles NVIDIA OptiX + GPU 降噪 / EEVEE / bpy 脚本 / 动画帧序列 + NVENC 自动合成）
  2. Three.js / WebGL 2 GPU 离屏渲染（Node 26 + Playwright Chromium NVIDIA 硬件加速 + esbuild + fflate）
  3. FFmpeg NVENC 硬件视频制作（h264_nvenc / hevc_nvenc / av1_nvenc / libx264rgb / libvmaf）
  4. 统一工作区文件上传/解压/预览/打包下载 + Codex / AI Agent 自描述远程渲染接口

所有路径严格限制在 RENDER_WORK（优先 /dev/shm/render_work 68GB+ 高速内存盘，软链 /content/render_work）内。
"""
from __future__ import annotations

import base64
import http.server
import io
import json
import mimetypes
import os
import re
import shlex
import shutil
import signal
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from pathlib import Path

HOST = os.environ.get("RENDER_STUDIO_HOST", "127.0.0.1")
PORT = int(os.environ.get("RENDER_STUDIO_PORT", "8960"))
RENDER_ROOT = Path(os.environ.get("RENDER_ROOT", "/opt/render"))
WORK_DIR = Path(os.environ.get("RENDER_WORK", "/content/render_work"))
GATEWAY_PORT = int(os.environ.get("STUDIO_LISTEN_PORT", "18899"))
AUTH_USER = os.environ.get("STUDIO_AUTH_USER", "admin")
AUTH_PASS = os.environ.get("STUDIO_AUTH_PASS", "")
MANIFEST_FILE = RENDER_ROOT / "env_manifest.json"
RENDER_ENV_MD = Path("/content/RENDER_ENV.md")
HISTORY_FILE = Path("/content/studio_workspace/render_jobs_history.json")

ALLOWED_ROOTS = ("projects", "assets", "outputs", "cache", "logs")
MAX_UPLOAD_BYTES = 2 * 1024 * 1024 * 1024  # 2 GB


def _ensure_work_dirs() -> Path:
    real = WORK_DIR.resolve() if WORK_DIR.exists() or WORK_DIR.is_symlink() else WORK_DIR
    for sub in ALLOWED_ROOTS:
        (real / sub).mkdir(parents=True, exist_ok=True)
    return real


_ensure_work_dirs()

_lock = threading.Lock()
_subproc: subprocess.Popen | None = None
_jobs: dict[str, dict] = {}
_job_order: list[str] = []
_active_job_id: str = ""


def _load_history() -> None:
    global _jobs, _job_order
    try:
        if HISTORY_FILE.exists():
            data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                for item in data[-50:]:
                    if isinstance(item, dict) and item.get("id"):
                        if item.get("status") == "running":
                            item["status"] = "interrupted"
                            item["stage"] = "服务重启中断"
                        _jobs[item["id"]] = item
                        _job_order.append(item["id"])
    except Exception:
        pass


def _save_history() -> None:
    try:
        HISTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
        items = [_jobs[jid] for jid in _job_order[-50:] if jid in _jobs]
        HISTORY_FILE.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


_load_history()


def _render_env() -> dict:
    env = os.environ.copy()
    node_bin = str(RENDER_ROOT / "node26/bin")
    venv_bin = str(RENDER_ROOT / "venv/bin")
    env["RENDER_ROOT"] = str(RENDER_ROOT)
    env["RENDER_WORK"] = str(WORK_DIR)
    env["BLENDER_BIN"] = "/usr/local/bin/blender"
    env["RENDER_PYTHON"] = str(RENDER_ROOT / "venv/bin/python")
    env["NODE_PATH"] = str(RENDER_ROOT / "three/node_modules")
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(RENDER_ROOT / "pw-browsers")
    env["__EGL_VENDOR_LIBRARY_FILENAMES"] = "/usr/share/glvnd/egl_vendor.d/10_nvidia.json:/usr/share/glvnd/egl_vendor.d/50_mesa.json"
    env["LD_LIBRARY_PATH"] = f"/usr/lib64-nvidia:{env.get('LD_LIBRARY_PATH', '')}"
    env["PATH"] = f"/usr/local/bin:{node_bin}:{venv_bin}:{env.get('PATH', '')}"
    return env


def _query_gpu() -> dict:
    info = {"name": "NVIDIA GPU", "vram_used_mib": 0, "vram_total_mib": 0, "util_pct": 0, "temp_c": 0}
    if shutil.which("nvidia-smi"):
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.used,memory.total,utilization.gpu,temperature.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, check=False,
        )
        if r.returncode == 0 and r.stdout.strip():
            parts = [p.strip() for p in r.stdout.strip().splitlines()[0].split(",")]
            if len(parts) >= 5:
                info["name"] = parts[0]
                info["vram_used_mib"] = int(float(parts[1]))
                info["vram_total_mib"] = int(float(parts[2]))
                info["util_pct"] = int(float(parts[3]))
                info["temp_c"] = int(float(parts[4]))
    return info


def _query_storage() -> dict:
    real = _ensure_work_dirs()
    wu = shutil.disk_usage(real)
    ru = shutil.disk_usage("/")
    return {
        "work_dir": str(WORK_DIR),
        "real_work_dir": str(real),
        "work_total_gb": round(wu.total / 1024**3, 1),
        "work_free_gb": round(wu.free / 1024**3, 1),
        "work_used_gb": round(wu.used / 1024**3, 1),
        "root_total_gb": round(ru.total / 1024**3, 1),
        "root_free_gb": round(ru.free / 1024**3, 1),
    }


def _env_summary() -> dict:
    manifest = {}
    if MANIFEST_FILE.exists():
        try:
            manifest = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    blender_ok = Path("/usr/local/bin/blender").exists() or bool(shutil.which("blender"))
    node_ok = (RENDER_ROOT / "node26/bin/node").exists()
    three_ok = (RENDER_ROOT / "three/node_modules/three").exists()
    pw_ok = bool(list((RENDER_ROOT / "pw-browsers").glob("chromium-*"))) if (RENDER_ROOT / "pw-browsers").exists() else False
    ffmpeg_ok = bool(shutil.which("ffmpeg"))
    venv_ok = (RENDER_ROOT / "venv/bin/python").exists()
    optix_ok = Path("/usr/lib64-nvidia/libnvoptix.so.1").exists()
    return {
        "ready": blender_ok and ffmpeg_ok,
        "blender_ok": blender_ok,
        "blender_version": (manifest.get("blender") or {}).get("version") or ("5.2.1" if blender_ok else ""),
        "optix_ok": optix_ok,
        "node_ok": node_ok,
        "node_version": (manifest.get("node_three") or {}).get("node_version") or "",
        "three_ok": three_ok,
        "playwright_ok": pw_ok,
        "ffmpeg_ok": ffmpeg_ok,
        "ffmpeg_libvmaf": bool((manifest.get("ffmpeg") or {}).get("libvmaf")),
        "venv_ok": venv_ok,
        "has_render_env_md": RENDER_ENV_MD.exists(),
    }


def _safe_work_path(rel: str, must_exist: bool = False) -> Path:
    real_root = _ensure_work_dirs().resolve()
    cleaned = (rel or "").strip().lstrip("/")
    if not cleaned:
        raise ValueError("路径不能为空")
    if ".." in Path(cleaned).parts:
        raise ValueError("路径不允许包含 ..")
    target = (real_root / cleaned).resolve()
    try:
        target.relative_to(real_root)
    except ValueError:
        raise ValueError("路径越界，必须在工作目录内")
    if must_exist and not target.exists():
        raise FileNotFoundError(f"找不到文件或目录: {cleaned}")
    return target


def _safe_name(name: str, fallback: str = "item") -> str:
    base = Path(name or "").name
    base = re.sub(r"[^\w\-. \u4e00-\u9fff]+", "_", base).strip(" ._")
    return base or fallback


def _rel_str(p: Path) -> str:
    real_root = _ensure_work_dirs().resolve()
    return p.resolve().relative_to(real_root).as_posix()


def _list_files(root_sub: str = "", limit: int = 300) -> list[dict]:
    real_root = _ensure_work_dirs().resolve()
    if root_sub:
        if root_sub not in ALLOWED_ROOTS:
            base = _safe_work_path(root_sub, must_exist=False)
        else:
            base = real_root / root_sub
    else:
        base = real_root
    if not base.exists():
        return []
    out = []
    for p in sorted(base.rglob("*"), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
        if p.is_dir():
            continue
        try:
            st = p.stat()
            rel = p.relative_to(real_root).as_posix()
            out.append({
                "path": rel,
                "name": p.name,
                "top": rel.split("/", 1)[0],
                "size": st.st_size,
                "mtime": st.st_mtime,
                "ext": p.suffix.lower(),
            })
        except Exception:
            continue
        if len(out) >= limit:
            break
    return out


def _maybe_free_ai_vram() -> str:
    gpu = _query_gpu()
    if gpu["vram_used_mib"] < 12000:
        return ""
    try:
        auth = "Basic " + base64.b64encode(f"{AUTH_USER}:{AUTH_PASS}".encode()).decode()
        req = urllib.request.Request(
            f"http://127.0.0.1:{GATEWAY_PORT}/studio/api/free",
            data=json.dumps({"clear_vram": True, "clear_ram": False}).encode("utf-8"),
            headers={"Authorization": auth, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            d = json.loads(r.read().decode("utf-8", errors="replace"))
        freed = int(d.get("freed_vram_mib") or 0)
        return f"开渲前已自动释放闲置 AI 显存 {freed / 1024:.1f} GB" if freed > 0 else ""
    except Exception:
        return ""


def _parse_blender_progress(line: str, frame_start: int | None, frame_end: int | None) -> tuple[int | None, str | None]:
    # Fra:1 Mem:120.5M ... | Sample 64/128
    m_fra = re.search(r"Fra:(\d+)", line)
    m_smp = re.search(r"Sample\s+(\d+)/(\d+)", line)
    if m_fra and m_smp:
        f = int(m_fra.group(1))
        s_cur, s_tot = int(m_smp.group(1)), max(1, int(m_smp.group(2)))
        if frame_start is not None and frame_end is not None and frame_end > frame_start:
            total_f = frame_end - frame_start + 1
            f_idx = max(0, min(total_f - 1, f - frame_start))
            pct = int(((f_idx + s_cur / s_tot) / total_f) * 95)
        else:
            pct = int((s_cur / s_tot) * 95)
        return max(1, min(99, pct)), f"帧 {f} · 采样 {s_cur}/{s_tot}"
    if "Saved:" in line:
        return None, line.split("Saved:", 1)[1].strip()
    if "Denoising" in line:
        return None, "OptiX GPU 降噪中"
    if "Updating" in line or "Synchronizing" in line:
        return None, "构建场景与 BVH 加速结构"
    return None, None


def _run_job_thread(job_id: str, cmd: list[str], cwd: Path, out_dir: Path | None, meta: dict) -> None:
    global _subproc, _active_job_id
    env = _render_env()
    for k, v in (meta.get("extra_env") or {}).items():
        if isinstance(k, str) and isinstance(v, (str, int, float)):
            env[k] = str(v)

    def append_log(msg: str) -> None:
        with _lock:
            j = _jobs.get(job_id)
            if not j:
                return
            j["logs"].append(msg)
            j["logs"] = j["logs"][-200:]

    log_file = _ensure_work_dirs() / "logs" / f"{job_id}.log"
    t0 = time.time()
    peak_vram = 0
    peak_util = 0
    stop_mon = threading.Event()

    def gpu_monitor() -> None:
        nonlocal peak_vram, peak_util
        while not stop_mon.is_set():
            g = _query_gpu()
            peak_vram = max(peak_vram, g["vram_used_mib"])
            peak_util = max(peak_util, g["util_pct"])
            with _lock:
                j = _jobs.get(job_id)
                if j and j["status"] == "running":
                    j["gpu_peak_vram_mib"] = peak_vram
                    j["gpu_peak_util_pct"] = peak_util
                    j["elapsed_s"] = round(time.time() - t0, 1)
            stop_mon.wait(1.0)

    try:
        if meta.get("free_ai_vram", True):
            note = _maybe_free_ai_vram()
            if note:
                append_log(f"[render] {note}")

        append_log(f"[render] cwd={cwd}")
        append_log(f"[render] cmd={' '.join(shlex.quote(x) for x in cmd)}")
        mon = threading.Thread(target=gpu_monitor, daemon=True)
        mon.start()

        with open(log_file, "w", encoding="utf-8") as lf:
            lf.write(f"# job={job_id}\n# cmd={' '.join(shlex.quote(x) for x in cmd)}\n\n")
            lf.flush()
            p = subprocess.Popen(
                cmd,
                cwd=str(cwd),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
            with _lock:
                _subproc = p
                _jobs[job_id]["pid"] = p.pid

            assert p.stdout is not None
            for raw_line in p.stdout:
                line = raw_line.rstrip("\r\n")
                lf.write(line + "\n")
                lf.flush()
                if line:
                    append_log(line)
                    if meta.get("kind") == "blender":
                        pct, stg = _parse_blender_progress(line, meta.get("frame_start"), meta.get("frame_end"))
                        with _lock:
                            j = _jobs.get(job_id)
                            if j:
                                if pct is not None:
                                    j["progress"] = pct
                                if stg:
                                    j["stage"] = stg
            rc = p.wait()

        # 可选：动画序列帧渲染后自动用 FFmpeg NVENC 合成 MP4
        if rc == 0 and meta.get("encode_mp4") and out_dir and out_dir.exists():
            frames = sorted(out_dir.glob("frame_*.png")) or sorted(out_dir.glob("*.png"))
            if len(frames) >= 2:
                with _lock:
                    _jobs[job_id]["stage"] = "FFmpeg NVENC 合成 MP4 中"
                    _jobs[job_id]["progress"] = 96
                fps = int(meta.get("fps") or 24)
                mp4_out = out_dir / "render_output.mp4"
                list_txt = out_dir / "_frames.txt"
                dur = 1.0 / max(1, fps)
                list_txt.write_text(
                    "".join(f"file '{f.name}'\nduration {dur:.6f}\n" for f in frames) + f"file '{frames[-1].name}'\n",
                    encoding="utf-8",
                )
                ff_cmd = [
                    shutil.which("ffmpeg") or "/usr/bin/ffmpeg", "-y",
                    "-f", "concat", "-safe", "0", "-i", str(list_txt),
                    "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2",
                    "-c:v", "h264_nvenc", "-preset", "p5", "-cq", "18",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(mp4_out),
                ]
                r_ff = subprocess.run(ff_cmd, cwd=str(out_dir), env=env, capture_output=True, text=True)
                if r_ff.returncode != 0:
                    # 回退 libx264
                    ff_cmd[ff_cmd.index("h264_nvenc")] = "libx264"
                    ff_cmd[ff_cmd.index("-preset") + 1] = "medium"
                    ff_cmd[ff_cmd.index("-cq")] = "-crf"
                    r_ff = subprocess.run(ff_cmd, cwd=str(out_dir), env=env, capture_output=True, text=True)
                list_txt.unlink(missing_ok=True)
                append_log(f"[ffmpeg] 合成 MP4 rc={r_ff.returncode} -> {mp4_out.name}")

        stop_mon.set()
        outputs = []
        if out_dir and out_dir.exists():
            for f in sorted(out_dir.rglob("*"), key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True):
                if f.is_file() and not f.name.startswith("_"):
                    outputs.append({
                        "path": _rel_str(f),
                        "name": f.name,
                        "size": f.stat().st_size,
                        "ext": f.suffix.lower(),
                    })
        elif meta.get("output_file"):
            of = Path(meta["output_file"])
            if of.exists() and of.is_file():
                outputs.append({
                    "path": _rel_str(of),
                    "name": of.name,
                    "size": of.stat().st_size,
                    "ext": of.suffix.lower(),
                })

        with _lock:
            j = _jobs[job_id]
            was_canceled = j.get("status") == "canceled"
            if was_canceled:
                j["stage"] = "已手动取消"
            elif rc == 0:
                j["status"] = "done"
                j["progress"] = 100
                j["stage"] = f"渲染完成 ({len(outputs)} 个输出文件)"
            else:
                j["status"] = "failed"
                j["stage"] = f"执行失败 (exit={rc})"
                j["error"] = f"命令退出码 {rc}，请查看日志"
            j["returncode"] = rc
            j["elapsed_s"] = round(time.time() - t0, 1)
            j["finished_at"] = time.time()
            j["outputs"] = outputs[:200]
            j["output_dir"] = _rel_str(out_dir) if out_dir and out_dir.exists() else ""
            j["log_file"] = _rel_str(log_file)
            j["gpu_peak_vram_mib"] = peak_vram
            j["gpu_peak_util_pct"] = peak_util
            _save_history()
    except Exception as e:
        stop_mon.set()
        with _lock:
            j = _jobs.get(job_id)
            if j:
                j["status"] = "failed"
                j["stage"] = "启动异常"
                j["error"] = str(e)
                j["elapsed_s"] = round(time.time() - t0, 1)
                j["finished_at"] = time.time()
                _save_history()
    finally:
        with _lock:
            _subproc = None
            if _active_job_id == job_id:
                _active_job_id = ""


def _submit_job(kind: str, label: str, cmd: list[str], cwd: Path, out_dir: Path | None, meta: dict) -> dict:
    global _active_job_id
    with _lock:
        if _active_job_id and _active_job_id in _jobs and _jobs[_active_job_id]["status"] == "running":
            raise RuntimeError(f"当前已有渲染任务运行中 ({_active_job_id})，请等待完成或先取消")
        job_id = f"{kind}_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}"
        rec = {
            "id": job_id,
            "kind": kind,
            "label": label,
            "status": "running",
            "stage": "准备环境与 GPU 中…",
            "progress": 2,
            "started_at": time.time(),
            "finished_at": 0.0,
            "elapsed_s": 0.0,
            "pid": 0,
            "returncode": None,
            "error": "",
            "outputs": [],
            "output_dir": _rel_str(out_dir) if out_dir and out_dir.exists() else "",
            "log_file": "",
            "gpu_peak_vram_mib": 0,
            "gpu_peak_util_pct": 0,
            "logs": [],
            "params": meta.get("public_params") or {},
        }
        _jobs[job_id] = rec
        _job_order.append(job_id)
        _active_job_id = job_id
        _save_history()

    t = threading.Thread(target=_run_job_thread, args=(job_id, cmd, cwd, out_dir, meta), daemon=True)
    t.start()
    return rec


def _start_blender_job(body: dict) -> dict:
    blender_bin = "/usr/local/bin/blender" if Path("/usr/local/bin/blender").exists() else shutil.which("blender")
    if not blender_bin:
        raise RuntimeError("Blender 尚未安装，请先运行 /content/setup_render_env.py")

    blend_rel = (body.get("blend_file") or "").strip()
    py_rel = (body.get("python_script") or "").strip()
    py_expr = (body.get("python_expr") or "").strip()
    if not blend_rel and not py_rel and not py_expr:
        raise ValueError("请至少提供 blend_file、python_script 或 python_expr 之一")

    engine = (body.get("engine") or "CYCLES_OPTIX").upper()
    mode = (body.get("mode") or ("script_only" if (not blend_rel and (py_rel or py_expr)) else "frame")).lower()
    frame = int(body.get("frame") or 1)
    f_start = int(body.get("frame_start") or frame)
    f_end = int(body.get("frame_end") or frame)
    f_step = max(1, int(body.get("frame_step") or 1))
    width = int(body.get("width") or 0)
    height = int(body.get("height") or 0)
    samples = int(body.get("samples") or 0)
    out_fmt = (body.get("output_format") or "PNG").upper()
    if out_fmt not in ("PNG", "OPEN_EXR", "JPEG"):
        out_fmt = "PNG"
    encode_mp4 = bool(body.get("encode_mp4", mode == "animation"))
    fps = int(body.get("fps") or 24)
    out_name = _safe_name(body.get("output_name") or f"blender_{time.strftime('%m%d_%H%M%S')}", "blender_out")
    out_dir = _ensure_work_dirs() / "outputs" / out_name
    out_dir.mkdir(parents=True, exist_ok=True)

    # 写入本次任务的动态 GPU & 渲染参数配置脚本
    cfg_py = out_dir / "_studio_cfg.py"
    cfg_lines = [
        "import bpy",
        "scene = bpy.context.scene",
    ]
    if engine in ("CYCLES_OPTIX", "CYCLES_CUDA", "CYCLES"):
        backend = "CUDA" if engine == "CYCLES_CUDA" else "OPTIX"
        cfg_lines += [
            'scene.render.engine = "CYCLES"',
            'prefs = bpy.context.preferences.addons["cycles"].preferences',
            f'for bk in ("{backend}", "CUDA"):',
            '    try:',
            '        prefs.compute_device_type = bk',
            '        prefs.get_devices()',
            '        gpus = [d for d in prefs.devices if d.type == bk]',
            '        if gpus:',
            '            for d in prefs.devices: d.use = (d.type == bk)',
            '            print(f"[studio-blender] backend={bk} devices={[d.name for d in gpus]}", flush=True)',
            '            break',
            '    except Exception as e:',
            '        print(f"[studio-blender] backend {bk} skip: {e}", flush=True)',
            'scene.cycles.device = "GPU"',
            'scene.cycles.use_denoising = True',
            'scene.cycles.denoiser = "OPENIMAGEDENOISE"',
            'if hasattr(scene.cycles, "denoising_use_gpu"): scene.cycles.denoising_use_gpu = True',
        ]
        if samples > 0:
            cfg_lines.append(f"scene.cycles.samples = {samples}")
    elif engine in ("EEVEE", "BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):
        cfg_lines += [
            'for eng in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT"):',
            '    try: scene.render.engine = eng; break',
            '    except Exception: pass',
        ]

    if width > 0 and height > 0:
        cfg_lines += [
            f"scene.render.resolution_x = {width}",
            f"scene.render.resolution_y = {height}",
            "scene.render.resolution_percentage = 100",
        ]
    cfg_lines += [
        f'scene.render.image_settings.file_format = "{out_fmt}"',
        f'scene.render.filepath = "{(out_dir / "frame_").as_posix()}"',
    ]
    cfg_py.write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")

    cmd = [blender_bin, "-b"]
    cwd = _ensure_work_dirs() / "projects"
    if blend_rel:
        bf = _safe_work_path(blend_rel, must_exist=True)
        cmd.append(str(bf))
        cwd = bf.parent
    else:
        cmd.append("--factory-startup")

    cmd += ["--python-exit-code", "1"]
    if mode == "script_only":
        cmd += ["--python", str(cfg_py)]
    if py_rel:
        pf = _safe_work_path(py_rel, must_exist=True)
        cmd += ["--python", str(pf)]
        if not blend_rel:
            cwd = pf.parent
    if py_expr:
        cmd += ["--python-expr", py_expr]
    if mode != "script_only":
        # 放在用户建场景脚本之后、-f/-a 之前，避免 read_factory_settings 重置引擎/输出路径
        cmd += ["--python", str(cfg_py), "-o", (out_dir / "frame_").as_posix()]

    extra = body.get("extra_args")
    if isinstance(extra, list):
        cmd += [str(x) for x in extra if isinstance(x, (str, int, float))]

    if mode == "animation":
        cmd += ["-s", str(f_start), "-e", str(f_end), "-j", str(f_step), "-a"]
    elif mode == "frame":
        cmd += ["-f", str(frame)]

    label = Path(blend_rel or py_rel or "bpy_script").name
    meta = {
        "kind": "blender",
        "frame_start": f_start if mode == "animation" else frame,
        "frame_end": f_end if mode == "animation" else frame,
        "encode_mp4": encode_mp4 and mode == "animation",
        "fps": fps,
        "free_ai_vram": bool(body.get("free_ai_vram", True)),
        "public_params": {
            "blend_file": blend_rel, "python_script": py_rel, "engine": engine,
            "mode": mode, "frame": frame, "frame_start": f_start, "frame_end": f_end,
            "width": width, "height": height, "samples": samples, "output_name": out_name,
        },
    }
    return _submit_job("blender", f"Blender · {label}", cmd, cwd, out_dir, meta)


def _start_three_job(body: dict) -> dict:
    node_bin = str(RENDER_ROOT / "node26/bin/node")
    if not Path(node_bin).exists():
        node_bin = shutil.which("node") or ""
    if not node_bin:
        raise RuntimeError("Node.js 26 尚未安装")

    script_rel = (body.get("entry_script") or "").strip()
    inline_code = (body.get("inline_code") or "").strip()
    if not script_rel and not inline_code:
        raise ValueError("请提供 entry_script（相对 render_work 路径）或 inline_code")

    out_name = _safe_name(body.get("output_name") or f"three_{time.strftime('%m%d_%H%M%S')}", "three_out")
    out_dir = _ensure_work_dirs() / "outputs" / out_name
    out_dir.mkdir(parents=True, exist_ok=True)

    cwd = _ensure_work_dirs() / "projects"
    if body.get("cwd"):
        cwd = _safe_work_path(str(body["cwd"]), must_exist=True)

    if script_rel:
        sf = _safe_work_path(script_rel, must_exist=True)
        cmd = [node_bin, str(sf)]
        if not body.get("cwd"):
            cwd = sf.parent
        label = sf.name
    else:
        tmp_js = out_dir / "_run.mjs"
        tmp_js.write_text(inline_code, encoding="utf-8")
        cmd = [node_bin, str(tmp_js)]
        label = "inline.mjs"

    args = body.get("args")
    if isinstance(args, list):
        cmd += [str(x) for x in args]

    extra_env = dict(body.get("env") or {})
    extra_env["RENDER_OUTPUT_DIR"] = str(out_dir)
    meta = {
        "kind": "three",
        "free_ai_vram": bool(body.get("free_ai_vram", True)),
        "extra_env": extra_env,
        "public_params": {"entry_script": script_rel, "output_name": out_name},
    }
    return _submit_job("three", f"Three.js · {label}", cmd, cwd, out_dir, meta)


def _start_ffmpeg_job(body: dict) -> dict:
    ff_bin = "/usr/local/bin/ffmpeg" if Path("/usr/local/bin/ffmpeg").exists() else (shutil.which("ffmpeg") or "/usr/bin/ffmpeg")
    cwd = _ensure_work_dirs()
    out_name = _safe_name(body.get("output_name") or f"ffmpeg_{time.strftime('%m%d_%H%M%S')}", "ffmpeg_out")
    out_dir = _ensure_work_dirs() / "outputs" / out_name
    out_dir.mkdir(parents=True, exist_ok=True)

    raw_args = body.get("args")
    if isinstance(raw_args, list) and raw_args:
        cmd = [ff_bin, "-y", *[str(x) for x in raw_args]]
        label = "FFmpeg 自定义参数"
        out_file = None
    else:
        inp = (body.get("input_file") or "").strip()
        if not inp:
            raise ValueError("请提供 input_file 或 args")
        inp_path = _safe_work_path(inp, must_exist=True)
        codec = (body.get("codec") or "h264_nvenc").strip()
        if codec not in ("h264_nvenc", "hevc_nvenc", "av1_nvenc", "libx264", "libx264rgb", "copy"):
            raise ValueError(f"不支持的编码器: {codec}")
        cq = str(int(body.get("cq") or 18))
        fps = int(body.get("fps") or 0)
        ext = ".mp4"
        out_file = out_dir / _safe_name(body.get("output_file") or (inp_path.stem + f"_{codec}{ext}"), f"out{ext}")
        cmd = [ff_bin, "-y", "-i", str(inp_path)]
        if fps > 0:
            cmd += ["-r", str(fps)]
        if codec == "copy":
            cmd += ["-c", "copy"]
        elif codec.endswith("_nvenc"):
            cmd += ["-c:v", codec, "-preset", "p5", "-cq", cq, "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
        else:
            cmd += ["-c:v", codec, "-crf", cq, "-pix_fmt", "yuv420p" if codec == "libx264" else "rgb24", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
        cmd.append(str(out_file))
        label = f"FFmpeg · {codec} · {inp_path.name}"

    meta = {
        "kind": "ffmpeg",
        "free_ai_vram": False,
        "output_file": str(out_file) if out_file else "",
        "public_params": {"codec": body.get("codec"), "input_file": body.get("input_file"), "output_name": out_name},
    }
    return _submit_job("ffmpeg", label, cmd, cwd, out_dir, meta)


def _start_shell_job(body: dict) -> dict:
    script = (body.get("command") or "").strip()
    if not script:
        raise ValueError("command 不能为空")
    cwd = _ensure_work_dirs()
    if body.get("cwd"):
        cwd = _safe_work_path(str(body["cwd"]), must_exist=True)
    out_name = _safe_name(body.get("output_name") or f"run_{time.strftime('%m%d_%H%M%S')}", "run_out")
    out_dir = _ensure_work_dirs() / "outputs" / out_name
    out_dir.mkdir(parents=True, exist_ok=True)
    wrapped = f"set -euo pipefail\nsource /opt/render/env.sh 2>/dev/null || true\nexport RENDER_OUTPUT_DIR={shlex.quote(str(out_dir))}\n{script}\n"
    cmd = ["bash", "-lc", wrapped]
    meta = {
        "kind": "shell",
        "free_ai_vram": bool(body.get("free_ai_vram", False)),
        "public_params": {"cwd": _rel_str(cwd) if cwd != _ensure_work_dirs() else "", "output_name": out_name},
    }
    return _submit_job("shell", f"流水线命令 · {out_name}", cmd, cwd, out_dir, meta)


def _cancel_job(job_id: str) -> dict:
    global _subproc
    with _lock:
        j = _jobs.get(job_id)
        if not j:
            raise FileNotFoundError(f"找不到任务 {job_id}")
        if j["status"] != "running":
            return {"ok": True, "already_stopped": True, "status": j["status"]}
        j["status"] = "canceled"
        j["stage"] = "正在终止进程…"
        sp = _subproc if _active_job_id == job_id else None
    if sp is not None and sp.poll() is None:
        try:
            os.killpg(os.getpgid(sp.pid), signal.SIGTERM)
            time.sleep(0.8)
            if sp.poll() is None:
                os.killpg(os.getpgid(sp.pid), signal.SIGKILL)
        except Exception:
            try:
                sp.kill()
            except Exception:
                pass
    return {"ok": True, "canceled": True, "id": job_id}


def _unload_all(force: bool = False) -> dict:
    with _lock:
        busy = bool(_active_job_id and _active_job_id in _jobs and _jobs[_active_job_id]["status"] == "running")
        active_id = _active_job_id
    if busy and not force:
        return {"ok": False, "busy": True, "error": f"3D 渲染任务 {active_id} 运行中，暂不中断"}
    if busy and force:
        _cancel_job(active_id)
    g = _query_gpu()
    return {"ok": True, "unloaded": [], "freed_vram_mib": 0, "vram_used_mib": g["vram_used_mib"]}


UI_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>3D 渲染工坊 · RTX PRO 6000</title>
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
.wrap { max-width: 1320px; margin: 0 auto; padding: 24px 24px 64px; display: grid; gap: 20px; }
.top { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 16px; padding-bottom: 18px; border-bottom: 1px solid var(--line); }
.top h1 { margin: 6px 0 0; font-size: 24px; font-weight: 700; letter-spacing: -.015em; }
.sub { margin: 4px 0 0; font-size: 13px; color: var(--muted); }
.eyebrow { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-size: 11.5px; color: var(--muted); }
.chip { font: 500 10.5px var(--num); color: var(--acc-ink); padding: 2px 8px; border-radius: 99px; background: var(--acc-bg); border: 1px solid var(--acc-bd); }
.chip.ok { color: #9AE0B4; background: rgba(88,184,125,.12); border-color: rgba(88,184,125,.3); }
.stats { display: flex; gap: 10px; flex-wrap: wrap; }
.stat { padding: 9px 12px; border-radius: 10px; background: var(--panel); border: 1px solid var(--line); min-width: 138px; }
.stat k { display: block; font-size: 11px; color: var(--muted); }
.stat b { display: block; margin-top: 2px; font: 600 14px var(--num); color: var(--text); }
.grid { display: grid; grid-template-columns: minmax(0, 1.15fr) minmax(340px, 0.85fr); gap: 20px; align-items: start; }
@media (max-width: 980px) { .grid { grid-template-columns: 1fr; } }
.card { border-radius: 12px; background: var(--panel); border: 1px solid var(--line); overflow: hidden; }
.card-h { display: flex; align-items: center; justify-content: space-between; gap: 10px; padding: 12px 16px; border-bottom: 1px solid var(--line); }
.card-h h2 { margin: 0; font-size: 14px; font-weight: 650; }
.card-b { padding: 16px; display: grid; gap: 14px; }
.seg { display: inline-flex; gap: 2px; padding: 2px; border-radius: 8px; background: var(--bg-sunk); border: 1px solid var(--line); }
.seg button { appearance: none; height: 28px; padding: 0 11px; border: 0; border-radius: 6px; background: transparent; color: var(--muted); font: 500 12px var(--font); cursor: pointer; }
.seg button[aria-pressed="true"] { background: var(--acc-bg-hi); color: var(--acc-ink); box-shadow: inset 0 0 0 1px var(--acc-bd); }
.row { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.row3 { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }
label.fld { display: grid; gap: 5px; font-size: 12px; color: var(--text-2); }
input[type="text"], input[type="number"], select, textarea {
  width: 100%; border-radius: 8px; border: 1px solid var(--line-hi); background: var(--bg-sunk); color: var(--text);
  padding: 8px 10px; font: 400 12.5px var(--font); outline: none;
}
textarea, code, pre { font-family: var(--num); font-size: 11.5px; }
input:focus, select:focus, textarea:focus { border-color: var(--acc); }
.chk { display: inline-flex; align-items: center; gap: 7px; font-size: 12.5px; color: var(--text-2); cursor: pointer; }
.btn {
  appearance: none; display: inline-flex; align-items: center; justify-content: center; gap: 6px; height: 34px; padding: 0 14px;
  border-radius: 8px; border: 1px solid var(--line-hi); background: var(--surface); color: var(--text); font: 500 12.5px var(--font); cursor: pointer;
}
.btn:hover:not(:disabled) { background: var(--surface-hi); }
.btn:disabled { opacity: .45; cursor: not-allowed; }
.btn-p { background: var(--acc); border-color: var(--acc); color: var(--on-acc); font-weight: 650; }
.btn-p:hover:not(:disabled) { background: #EDB24E; }
.btn-d { border-color: rgba(224,106,90,.4); color: #F2A296; background: rgba(224,106,90,.1); }
.btn-sm { height: 27px; padding: 0 10px; font-size: 11.5px; }
.drop {
  border: 1px dashed var(--acc-bd); border-radius: 10px; padding: 16px; text-align: center; background: rgba(226,164,65,.04);
  cursor: pointer; transition: background .15s, border-color .15s;
}
.drop.over, .drop:hover { background: var(--acc-bg); border-color: var(--acc); }
.drop p { margin: 0; font-size: 12.5px; color: var(--text-2); }
.drop small { display: block; margin-top: 4px; font-size: 11.5px; color: var(--muted); }
.files { display: grid; gap: 4px; max-height: 250px; overflow-y: auto; }
.frow {
  display: grid; grid-template-columns: minmax(0,1fr) auto auto; align-items: center; gap: 8px;
  padding: 7px 10px; border-radius: 8px; background: var(--bg-sunk); border: 1px solid var(--line); font-size: 12px;
}
.frow .fn { font-family: var(--num); font-size: 11.5px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.frow .fs { font-family: var(--num); font-size: 11px; color: var(--muted); white-space: nowrap; }
.f-acts { display: inline-flex; gap: 5px; }
.logbox {
  margin: 0; padding: 12px; border-radius: 9px; background: var(--bg-sunk); border: 1px solid var(--line);
  color: #D8D3C8; max-height: 260px; overflow-y: auto; white-space: pre-wrap; word-break: break-all; line-height: 1.55;
}
.bar { height: 6px; border-radius: 99px; background: rgba(241,239,234,.08); overflow: hidden; }
.bar i { display: block; height: 100%; background: var(--acc); width: 0%; transition: width .35s ease; }
.bar.done i { background: var(--ok); }
.bar.failed i { background: var(--danger); }
.preview { display: grid; gap: 10px; }
.preview img, .preview video { width: 100%; max-height: 320px; object-fit: contain; border-radius: 9px; background: #000; border: 1px solid var(--line); }
.jobs { display: grid; gap: 6px; }
.jitem {
  display: grid; grid-template-columns: minmax(0,1fr) auto; gap: 8px; align-items: center; padding: 9px 11px;
  border-radius: 9px; background: var(--bg-sunk); border: 1px solid var(--line); cursor: pointer;
}
.jitem.act { border-color: var(--acc-bd); background: var(--acc-bg); }
.jitem b { font-size: 12.5px; display: block; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.jitem small { font-size: 11px; color: var(--muted); font-family: var(--num); }
.badge { font: 500 10.5px var(--num); padding: 2px 7px; border-radius: 99px; background: var(--surface); color: var(--muted); }
.badge.running { background: var(--acc-bg-hi); color: var(--acc-ink); }
.badge.done { background: rgba(88,184,125,.14); color: #9AE0B4; }
.badge.failed { background: rgba(224,106,90,.16); color: #F2A296; }
.toasts { position: fixed; right: 16px; bottom: 16px; z-index: 99; display: grid; gap: 8px; }
.toast { padding: 10px 14px; border-radius: 9px; background: #23211F; border: 1px solid var(--line-hi); font-size: 12.5px; box-shadow: 0 12px 30px rgba(0,0,0,.45); }
.toast.ok { border-color: rgba(88,184,125,.4); }
.toast.err { border-color: rgba(224,106,90,.5); }
.codex-box { padding: 12px; border-radius: 9px; background: var(--bg-sunk); border: 1px solid var(--acc-bd); font: 400 11.5px/1.6 var(--num); color: #E5DFD2; white-space: pre-wrap; max-height: 220px; overflow-y: auto; }
</style>
</head>
<body>
<div class="wrap">
  <header class="top">
    <div>
      <div class="eyebrow">
        <span>3D 建模与云端视频渲染</span>
        <span class="chip" id="chipBlender">Blender 检测中…</span>
        <span class="chip" id="chipThree">Three.js 检测中…</span>
        <span class="chip" id="chipFfmpeg">NVENC 检测中…</span>
      </div>
      <h1>3D 渲染工坊</h1>
      <p class="sub">上传本地 .blend / .zip 工程或脚本，调用 RTX PRO 6000 96GB（Cycles OptiX / WebGL2 GPU / NVENC）高速渲染并回传成片。</p>
    </div>
    <div class="stats">
      <div class="stat"><k>工作区高速盘剩余</k><b id="stWork">-- GB</b></div>
      <div class="stat"><k>GPU 显存 / 负载</k><b id="stGpu">--</b></div>
      <div class="stat"><k>当前队列</k><b id="stQueue">空闲</b></div>
    </div>
  </header>

  <div class="grid">
    <!-- 左栏：上传 + 任务提交 -->
    <div style="display:grid;gap:18px;">
      <section class="card">
        <div class="card-h">
          <h2>1. 上传工程或素材</h2>
          <div class="seg" id="dirSeg">
            <button data-dir="projects" aria-pressed="true">projects</button>
            <button data-dir="assets" aria-pressed="false">assets</button>
            <button data-dir="outputs" aria-pressed="false">outputs</button>
          </div>
        </div>
        <div class="card-b">
          <div class="drop" id="dropZone">
            <p>点击或拖拽上传 <b>.blend / .zip 工程包 / .py / .js / 贴图</b></p>
            <small>上传 .zip 时自动解压到 projects/&lt;包名&gt;/，工作区位于高速盘 /content/render_work</small>
            <input type="file" id="fileInput" hidden multiple>
          </div>
          <div class="row">
            <label class="fld"><span>上传子目录（可选）</span><input id="upSubdir" type="text" placeholder="例如 financial_street"></label>
            <div style="display:flex;align-items:end;justify-content:space-between;gap:8px;">
              <label class="chk"><input type="checkbox" id="upUnzip" checked>自动解压 .zip</label>
              <button class="btn btn-sm" id="btnRefreshFiles" type="button">刷新文件</button>
            </div>
          </div>
          <div class="files" id="fileList"></div>
        </div>
      </section>

      <section class="card">
        <div class="card-h">
          <h2>2. 提交云端渲染任务</h2>
          <div class="seg" id="modeTab">
            <button data-tab="blender" aria-pressed="true">Blender OptiX</button>
            <button data-tab="three" aria-pressed="false">Three.js WebGL2</button>
            <button data-tab="ffmpeg" aria-pressed="false">FFmpeg NVENC</button>
            <button data-tab="shell" aria-pressed="false">流水线命令</button>
          </div>
        </div>
        <div class="card-b">
          <!-- Blender 表单 -->
          <div id="form-blender" style="display:grid;gap:12px;">
            <div class="row">
              <label class="fld"><span>.blend 工程路径（相对 render_work）</span><input id="bBlend" type="text" placeholder="projects/scene.blend（纯脚本可留空）"></label>
              <label class="fld"><span>bpy 脚本路径（可选）</span><input id="bPy" type="text" placeholder="projects/render.py"></label>
            </div>
            <div class="row3">
              <label class="fld"><span>渲染引擎</span>
                <select id="bEngine">
                  <option value="CYCLES_OPTIX">Cycles · NVIDIA OptiX（推荐）</option>
                  <option value="CYCLES_CUDA">Cycles · NVIDIA CUDA</option>
                  <option value="BLENDER_EEVEE">EEVEE 无头 EGL</option>
                </select>
              </label>
              <label class="fld"><span>渲染模式</span>
                <select id="bMode">
                  <option value="frame">单帧渲染 (-f)</option>
                  <option value="animation">动画序列 (-s .. -e -a)</option>
                  <option value="script_only">仅执行 bpy 脚本</option>
                </select>
              </label>
              <label class="fld"><span>输出格式</span>
                <select id="bFmt">
                  <option value="PNG">PNG</option>
                  <option value="OPEN_EXR">OpenEXR</option>
                  <option value="JPEG">JPEG</option>
                </select>
              </label>
            </div>
            <div class="row3">
              <label class="fld"><span>起始帧 / 单帧</span><input id="bStart" type="number" value="1"></label>
              <label class="fld"><span>结束帧（动画）</span><input id="bEnd" type="number" value="1"></label>
              <label class="fld"><span>采样数（0=沿用工程）</span><input id="bSamples" type="number" value="0" min="0"></label>
            </div>
            <div class="row3">
              <label class="fld"><span>宽度（0=沿用工程）</span><input id="bW" type="number" value="0" min="0"></label>
              <label class="fld"><span>高度（0=沿用工程）</span><input id="bH" type="number" value="0" min="0"></label>
              <label class="fld"><span>输出目录名</span><input id="bOut" type="text" placeholder="留空自动时间戳"></label>
            </div>
            <div style="display:flex;flex-wrap:wrap;gap:16px;align-items:center;justify-content:space-between;">
              <div style="display:flex;gap:14px;flex-wrap:wrap;">
                <label class="chk"><input type="checkbox" id="bMp4" checked>动画完成后 NVENC 合成 MP4</label>
                <label class="chk"><input type="checkbox" id="bFreeVram" checked>开渲前自动释放闲置 AI 显存</label>
              </div>
              <button class="btn btn-p" id="btnRunBlender" type="button">提交 Blender 渲染</button>
            </div>
          </div>

          <!-- Three.js 表单 -->
          <div id="form-three" style="display:none;gap:12px;">
            <label class="fld"><span>入口脚本路径（相对 render_work，如 projects/app/render.mjs）</span><input id="tScript" type="text" placeholder="projects/my_scene/render.mjs"></label>
            <label class="fld"><span>或者直接运行内联 ES Module 代码（可使用 import * as THREE from 'three' / 'playwright'）</span><textarea id="tCode" rows="5" placeholder="留空则执行上方入口脚本"></textarea></label>
            <div class="row">
              <label class="fld"><span>输出目录名</span><input id="tOut" type="text" placeholder="留空自动时间戳"></label>
              <div style="display:flex;align-items:end;justify-content:flex-end;">
                <button class="btn btn-p" id="btnRunThree" type="button">提交 Three.js GPU 渲染</button>
              </div>
            </div>
          </div>

          <!-- FFmpeg 表单 -->
          <div id="form-ffmpeg" style="display:none;gap:12px;">
            <div class="row">
              <label class="fld"><span>输入文件（相对 render_work）</span><input id="fIn" type="text" placeholder="outputs/demo/render_output.mp4"></label>
              <label class="fld"><span>编码器</span>
                <select id="fCodec">
                  <option value="h264_nvenc">h264_nvenc（NVIDIA 硬件 H.264）</option>
                  <option value="hevc_nvenc">hevc_nvenc（NVIDIA 硬件 HEVC）</option>
                  <option value="av1_nvenc">av1_nvenc（Blackwell 硬件 AV1）</option>
                  <option value="libx264">libx264（软件高兼容）</option>
                  <option value="libx264rgb">libx264rgb（无损/RGB）</option>
                </select>
              </label>
            </div>
            <div class="row3">
              <label class="fld"><span>质量 CQ / CRF</span><input id="fCq" type="number" value="18" min="0" max="51"></label>
              <label class="fld"><span>帧率（0=保持原帧率）</span><input id="fFps" type="number" value="0" min="0"></label>
              <label class="fld"><span>输出文件名</span><input id="fOut" type="text" placeholder="可选，如 final_nvenc.mp4"></label>
            </div>
            <div style="display:flex;justify-content:flex-end;">
              <button class="btn btn-p" id="btnRunFfmpeg" type="button">提交 FFmpeg 编码</button>
            </div>
          </div>

          <!-- Shell 流水线 -->
          <div id="form-shell" style="display:none;gap:12px;">
            <label class="fld"><span>渲染流水线命令（自动加载 /opt/render/env.sh，支持 blender / node / ffmpeg / $RENDER_PYTHON）</span>
              <textarea id="sCmd" rows="4" placeholder="blender -b projects/scene.blend --python /opt/render/blender_enable_optix.py -f 1"></textarea>
            </label>
            <div class="row">
              <label class="fld"><span>工作子目录（相对 render_work，可选）</span><input id="sCwd" type="text" placeholder="projects"></label>
              <div style="display:flex;align-items:end;justify-content:flex-end;">
                <button class="btn btn-p" id="btnRunShell" type="button">运行渲染流水线</button>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>

    <!-- 右栏：实时进度 + 成品预览 + 交给 Codex -->
    <div style="display:grid;gap:18px;">
      <section class="card">
        <div class="card-h">
          <h2 id="curJobTitle">任务监控与输出预览</h2>
          <div style="display:flex;gap:6px;">
            <button class="btn btn-sm" id="btnZipOut" type="button" hidden>打包下载</button>
            <button class="btn btn-sm btn-d" id="btnCancelJob" type="button" hidden>取消任务</button>
          </div>
        </div>
        <div class="card-b">
          <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;">
            <span id="curStage" style="color:var(--text-2);">空闲待命</span>
            <span id="curMeta" style="font-family:var(--num);color:var(--muted);">--</span>
          </div>
          <div class="bar" id="curBar"><i></i></div>
          <div class="preview" id="previewBox"></div>
          <pre class="logbox" id="logBox">尚未运行渲染任务。</pre>
          <div>
            <div style="font-size:12px;color:var(--muted);margin-bottom:6px;">最近任务</div>
            <div class="jobs" id="jobList"></div>
          </div>
        </div>
      </section>

      <section class="card">
        <div class="card-h">
          <h2>交给 Codex / AI 远程渲染</h2>
          <div style="display:flex;gap:6px;">
            <button class="btn btn-sm" id="btnViewEnv" type="button">查看 RENDER_ENV.md</button>
            <button class="btn btn-sm btn-p" id="btnCopyCodex" type="button">复制发给 Codex</button>
          </div>
        </div>
        <div class="card-b">
          <div class="codex-box" id="codexBox"></div>
        </div>
      </section>
    </div>
  </div>
</div>
<div class="toasts" id="toasts"></div>

<script>
(() => {
  const $ = (s) => document.querySelector(s);
  const $$ = (s) => Array.from(document.querySelectorAll(s));
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"})[c]);
  const fmtSize = (b) => b < 1024 ? (b + " B") : b < 1048576 ? ((b/1024).toFixed(1) + " KB") : b < 1073741824 ? ((b/1048576).toFixed(1) + " MB") : ((b/1073741824).toFixed(2) + " GB");

  function toast(msg, kind) {
    const el = document.createElement("div");
    el.className = "toast " + (kind || "");
    el.textContent = msg;
    $("#toasts").appendChild(el);
    setTimeout(() => el.remove(), 3800);
  }

  let curDir = "projects", selJobId = "", lastJobs = [];

  function updateCodexPrompt() {
    const origin = location.origin;
    $("#codexBox").textContent = [
      "你可以直接调用我云端 RTX PRO 6000 (96GB) 工作站的 3D 渲染服务来替我渲染 Blender / Three.js / FFmpeg：",
      "工作站地址：" + origin,
      "3D 渲染面板：" + origin + "/apps/render/",
      "",
      "1. 先读取自描述文档与完整渲染环境说明（Basic Auth 见我发你的账号密码）：",
      "   - 全站协议（免密）：GET " + origin + "/llms.txt  与  GET " + origin + "/studio/api/skill.md",
      "   - 渲染环境与示例（含 RENDER_ENV.md）：GET " + origin + "/apps/render/api/env",
      "2. 标准远程渲染流程（复用现有 HTTPS，无需额外端口）：",
      "   - 上传工程：POST " + origin + "/apps/render/api/upload?dir=projects&subdir=myproj&unzip=1 （二进制或 multipart）",
      "   - 发起 Blender OptiX 渲染：POST " + origin + "/apps/render/api/jobs/blender",
      "   - 发起 Three.js WebGL2 GPU 渲染：POST " + origin + "/apps/render/api/jobs/three",
      "   - 发起 FFmpeg NVENC 编码：POST " + origin + "/apps/render/api/jobs/ffmpeg",
      "   - 查进度与日志：GET " + origin + "/apps/render/api/jobs/<job_id>",
      "   - 下载单文件/打包下载：GET " + origin + "/apps/render/api/file/<path>  或  /apps/render/api/zip?path=outputs/<dir>",
    ].join("\n");
  }
  updateCodexPrompt();

  $("#btnCopyCodex").addEventListener("click", async () => {
    try { await navigator.clipboard.writeText($("#codexBox").textContent); toast("已复制发给 Codex 的接入指令", "ok"); }
    catch (e) { toast("复制失败，请手动选中复制", "err"); }
  });
  $("#btnViewEnv").addEventListener("click", async () => {
    try {
      const d = await fetch("/api/env").then((r) => r.json());
      $("#logBox").textContent = d.render_env_md || JSON.stringify(d.manifest || {}, null, 2);
      toast("已在日志框展示 RENDER_ENV.md", "ok");
    } catch (e) { toast("读取失败：" + e.message, "err"); }
  });

  // Tab 切换
  $$("#modeTab button").forEach((b) => b.addEventListener("click", () => {
    $$("#modeTab button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    ["blender","three","ffmpeg","shell"].forEach((k) => { $("#form-" + k).style.display = k === b.dataset.tab ? "grid" : "none"; });
  }));
  $$("#dirSeg button").forEach((b) => b.addEventListener("click", () => {
    curDir = b.dataset.dir;
    $$("#dirSeg button").forEach((x) => x.setAttribute("aria-pressed", String(x === b)));
    loadFiles();
  }));

  async function loadFiles() {
    try {
      const d = await fetch("/api/files?dir=" + encodeURIComponent(curDir), { cache: "no-store" }).then((r) => r.json());
      const items = d.files || [];
      if (!items.length) {
        $("#fileList").innerHTML = `<div style="font-size:12px;color:var(--muted);padding:8px 2px;">${esc(curDir)}/ 暂无文件。</div>`;
        return;
      }
      $("#fileList").innerHTML = items.map((f) => `
        <div class="frow">
          <span class="fn" title="${esc(f.path)}">${esc(f.path)}</span>
          <span class="fs">${fmtSize(f.size)}</span>
          <span class="f-acts">
            ${f.ext === ".blend" ? `<button class="btn btn-sm" data-use-blend="${esc(f.path)}">选用</button>` : ""}
            ${f.ext === ".py" ? `<button class="btn btn-sm" data-use-py="${esc(f.path)}">选脚本</button>` : ""}
            ${[".js",".mjs"].includes(f.ext) ? `<button class="btn btn-sm" data-use-js="${esc(f.path)}">选 Three</button>` : ""}
            <a class="btn btn-sm" href="api/file/${encodeURI(f.path)}" target="_blank" style="text-decoration:none;">下载</a>
            <button class="btn btn-sm btn-d" data-del="${esc(f.path)}">删</button>
          </span>
        </div>`).join("");
    } catch (e) {}
  }
  $("#fileList").addEventListener("click", async (e) => {
    const b1 = e.target.closest("[data-use-blend]");
    if (b1) { $("#bBlend").value = b1.dataset.useBlend; toast("已填入 .blend 路径", "ok"); return; }
    const b2 = e.target.closest("[data-use-py]");
    if (b2) { $("#bPy").value = b2.dataset.usePy; toast("已填入 bpy 脚本路径", "ok"); return; }
    const b3 = e.target.closest("[data-use-js]");
    if (b3) { $("#tScript").value = b3.dataset.useJs; toast("已填入 Three.js 脚本路径", "ok"); return; }
    const bd = e.target.closest("[data-del]");
    if (bd) {
      const r = await fetch("/api/file/" + encodeURI(bd.dataset.del), { method: "DELETE" });
      if (r.ok) { toast("已删除 " + bd.dataset.del, "ok"); loadFiles(); }
    }
  });
  $("#btnRefreshFiles").addEventListener("click", loadFiles);

  // 上传
  const dz = $("#dropZone"), fi = $("#fileInput");
  dz.addEventListener("click", () => fi.click());
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("over"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("over"));
  dz.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("over"); uploadFiles(e.dataTransfer.files); });
  fi.addEventListener("change", () => { if (fi.files.length) uploadFiles(fi.files); fi.value = ""; });

  async function uploadFiles(files) {
    const subdir = $("#upSubdir").value.trim();
    const unzip = $("#upUnzip").checked ? "1" : "0";
    for (const file of files) {
      toast("正在上传 " + file.name + " (" + fmtSize(file.size) + ")…");
      const qs = new URLSearchParams({ dir: curDir, unzip });
      if (subdir) qs.set("subdir", subdir);
      const r = await fetch("/api/upload?" + qs.toString(), {
        method: "POST",
        headers: { "X-Filename": encodeURIComponent(file.name), "Content-Type": "application/octet-stream" },
        body: file,
      });
      const d = await r.json();
      if (d.ok) {
        toast("上传成功：" + (d.saved_path || file.name) + (d.extracted_count ? ("（已解压 " + d.extracted_count + " 个文件）") : ""), "ok");
        if (d.blend_candidates && d.blend_candidates.length) $("#bBlend").value = d.blend_candidates[0];
        else if ((d.saved_path || "").endsWith(".blend")) $("#bBlend").value = d.saved_path;
      } else {
        toast("上传失败：" + (d.error || "未知错误"), "err");
      }
    }
    loadFiles();
  }

  async function submitJob(endpoint, payload) {
    try {
      const r = await fetch(endpoint, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload) });
      const d = await r.json();
      if (!r.ok || !d.ok) throw new Error(d.error || ("HTTP " + r.status));
      selJobId = d.job.id;
      toast("任务已提交：" + d.job.label, "ok");
      poll();
    } catch (e) { toast("提交失败：" + e.message, "err"); }
  }

  $("#btnRunBlender").addEventListener("click", () => submitJob("/api/jobs/blender", {
    blend_file: $("#bBlend").value.trim(),
    python_script: $("#bPy").value.trim(),
    engine: $("#bEngine").value,
    mode: $("#bMode").value,
    frame: Number($("#bStart").value || 1),
    frame_start: Number($("#bStart").value || 1),
    frame_end: Number($("#bEnd").value || 1),
    samples: Number($("#bSamples").value || 0),
    width: Number($("#bW").value || 0),
    height: Number($("#bH").value || 0),
    output_format: $("#bFmt").value,
    output_name: $("#bOut").value.trim(),
    encode_mp4: $("#bMp4").checked,
    free_ai_vram: $("#bFreeVram").checked,
  }));
  $("#btnRunThree").addEventListener("click", () => submitJob("/api/jobs/three", {
    entry_script: $("#tScript").value.trim(),
    inline_code: $("#tCode").value,
    output_name: $("#tOut").value.trim(),
  }));
  $("#btnRunFfmpeg").addEventListener("click", () => submitJob("/api/jobs/ffmpeg", {
    input_file: $("#fIn").value.trim(),
    codec: $("#fCodec").value,
    cq: Number($("#fCq").value || 18),
    fps: Number($("#fFps").value || 0),
    output_file: $("#fOut").value.trim(),
  }));
  $("#btnRunShell").addEventListener("click", () => submitJob("/api/jobs/shell", {
    command: $("#sCmd").value,
    cwd: $("#sCwd").value.trim(),
  }));
  $("#btnCancelJob").addEventListener("click", async () => {
    if (!selJobId) return;
    const r = await fetch("/api/jobs/" + encodeURIComponent(selJobId) + "/cancel", { method: "POST" });
    if (r.ok) { toast("已发送取消信号", "ok"); poll(); }
  });

  function renderJobDetail(j) {
    if (!j) return;
    $("#curJobTitle").textContent = j.label || j.id;
    $("#curStage").textContent = j.stage || j.status;
    $("#curMeta").textContent = `${j.elapsed_s || 0}s · 峰值显存 ${((j.gpu_peak_vram_mib || 0)/1024).toFixed(1)}G · GPU ${j.gpu_peak_util_pct || 0}%`;
    const bar = $("#curBar");
    bar.className = "bar " + (j.status === "done" ? "done" : j.status === "failed" ? "failed" : "");
    bar.querySelector("i").style.width = (j.progress || 0) + "%";
    $("#btnCancelJob").hidden = j.status !== "running";
    const zipBtn = $("#btnZipOut");
    if (j.output_dir && (j.outputs || []).length) {
      zipBtn.hidden = false;
      zipBtn.onclick = () => { window.open("api/zip?path=" + encodeURIComponent(j.output_dir), "_blank"); };
    } else zipBtn.hidden = true;

    const outs = j.outputs || [];
    const media = outs.find((x) => [".mp4",".webm",".mov"].includes(x.ext)) || outs.find((x) => [".png",".jpg",".jpeg",".webp"].includes(x.ext));
    let pv = "";
    if (media) {
      const src = "api/file/" + encodeURI(media.path);
      pv = [".mp4",".webm",".mov"].includes(media.ext)
        ? `<video controls src="${src}"></video>`
        : `<img src="${src}" alt="${esc(media.name)}">`;
      pv += `<div style="display:flex;justify-content:space-between;align-items:center;font-size:11.5px;color:var(--muted);"><span>${esc(media.path)} (${fmtSize(media.size)})</span><a class="btn btn-sm" href="${src}" target="_blank" style="text-decoration:none;">下载成品</a></div>`;
    }
    $("#previewBox").innerHTML = pv;
    $("#logBox").textContent = (j.logs || []).join("\n") || "等待输出日志…";
    $("#logBox").scrollTop = $("#logBox").scrollHeight;
  }

  async function poll() {
    try {
      const s = await fetch("/api/status", { cache: "no-store" }).then((r) => r.json());
      const e = s.env || {}, g = s.gpu || {}, st = s.storage || {};
      const cb = $("#chipBlender"); cb.textContent = e.blender_ok ? ((e.blender_version || "Blender 5.2.1") + (e.optix_ok ? " · OptiX" : "")) : "Blender 未装"; cb.className = "chip" + (e.blender_ok ? " ok" : "");
      const ct = $("#chipThree"); ct.textContent = (e.node_ok && e.three_ok) ? ("Three.js · " + (e.node_version || "Node 26") + (e.playwright_ok ? " · GPU" : "")) : "Three.js 未装"; ct.className = "chip" + (e.three_ok ? " ok" : "");
      const cf = $("#chipFfmpeg"); cf.textContent = e.ffmpeg_ok ? ("FFmpeg NVENC" + (e.ffmpeg_libvmaf ? " · VMAF" : "")) : "FFmpeg 未装"; cf.className = "chip" + (e.ffmpeg_ok ? " ok" : "");
      $("#stWork").textContent = (st.work_free_gb ?? "--") + " / " + (st.work_total_gb ?? "--") + " GB";
      $("#stGpu").textContent = ((g.vram_used_mib||0)/1024).toFixed(1) + "/" + ((g.vram_total_mib||0)/1024).toFixed(0) + "G · " + (g.util_pct ?? 0) + "%";
      $("#stQueue").textContent = s.busy ? "渲染运行中" : "空闲待命";

      const jl = await fetch("/api/jobs", { cache: "no-store" }).then((r) => r.json());
      lastJobs = jl.jobs || [];
      if (!selJobId && lastJobs.length) selJobId = lastJobs[0].id;
      $("#jobList").innerHTML = lastJobs.slice(0, 10).map((j) => `
        <div class="jitem${j.id === selJobId ? " act" : ""}" data-jid="${esc(j.id)}">
          <div><b>${esc(j.label || j.id)}</b><small>${esc(j.stage || j.status)} · ${j.elapsed_s || 0}s</small></div>
          <span class="badge ${esc(j.status)}">${esc(j.status)}</span>
        </div>`).join("") || '<div style="font-size:12px;color:var(--muted);">暂无任务记录</div>';
      const cur = lastJobs.find((x) => x.id === selJobId) || lastJobs[0];
      if (cur) renderJobDetail(cur);
    } catch (e) {}
  }
  $("#jobList").addEventListener("click", (e) => {
    const it = e.target.closest("[data-jid]");
    if (it) { selJobId = it.dataset.jid; const j = lastJobs.find((x) => x.id === selJobId); if (j) renderJobDetail(j); }
  });

  loadFiles();
  poll();
  setInterval(poll, 2500);
})();
</script>
</body>
</html>
"""


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class RenderStudioHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj: dict, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"))

    def _read_json(self) -> dict:
        ctype = (self.headers.get("Content-Type") or "").lower()
        n = int(self.headers.get("Content-Length") or 0)
        if n > 0 and ctype and "application/json" not in ctype:
            raise ValueError("Content-Type must be application/json")
        raw = self.rfile.read(n) if n > 0 else b"{}"
        try:
            d = json.loads(raw.decode("utf-8") or "{}")
            return d if isinstance(d, dict) else {}
        except Exception:
            return {}

    def _serve_file(self, path: Path) -> None:
        ctype, _ = mimetypes.guess_type(str(path))
        ctype = ctype or "application/octet-stream"
        size = path.stat().st_size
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
                        chunk = f.read(min(65536, left))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        left -= len(chunk)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)

    def _handle_upload(self, qs: dict) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            self._json({"ok": False, "error": "空上传体"}, 400)
            return
        if length > MAX_UPLOAD_BYTES:
            self._json({"ok": False, "error": f"文件过大，单次上限 {MAX_UPLOAD_BYTES // 1024**2} MB"}, 413)
            return

        top = (qs.get("dir") or ["projects"])[0]
        if top not in ("projects", "assets", "cache"):
            top = "projects"
        subdir = (qs.get("subdir") or [""])[0].strip()
        unzip_flag = (qs.get("unzip") or ["1"])[0] in ("1", "true", "True", "yes")
        ctype = self.headers.get("Content-Type") or ""

        base_dir = _ensure_work_dirs() / top
        if subdir:
            for part in Path(subdir).parts:
                if part in ("..", ".", "/", ""):
                    continue
                base_dir = base_dir / _safe_name(part, "sub")
        base_dir.mkdir(parents=True, exist_ok=True)

        fname = urllib.parse.unquote(self.headers.get("X-Filename") or (qs.get("filename") or ["upload.bin"])[0])
        if "multipart/form-data" in ctype.lower():
            # 简单流式读取 multipart 首个文件字段
            raw = self.rfile.read(length)
            bm = re.search(r'boundary=([^;\s]+)', ctype)
            if not bm:
                self._json({"ok": False, "error": "无效 multipart boundary"}, 400)
                return
            boundary = bm.group(1).strip('"').encode("latin-1")
            parts = raw.split(b"--" + boundary)
            file_bytes = None
            for part in parts:
                if b'filename="' in part and b"\r\n\r\n" in part:
                    hdr, body = part.split(b"\r\n\r\n", 1)
                    if body.endswith(b"\r\n"):
                        body = body[:-2]
                    fm = re.search(rb'filename="([^"]+)"', hdr)
                    if fm:
                        fname = fm.group(1).decode("utf-8", errors="replace")
                    file_bytes = body
                    break
            if file_bytes is None:
                self._json({"ok": False, "error": "multipart 中未找到文件字段"}, 400)
                return
            safe_fn = _safe_name(fname, "upload.bin")
            dst = base_dir / safe_fn
            dst.write_bytes(file_bytes)
        else:
            safe_fn = _safe_name(fname, "upload.bin")
            dst = base_dir / safe_fn
            rem = length
            with open(dst, "wb") as f:
                while rem > 0:
                    chunk = self.rfile.read(min(262144, rem))
                    if not chunk:
                        break
                    f.write(chunk)
                    rem -= len(chunk)

        extracted_count = 0
        extract_dir_rel = ""
        blend_candidates: list[str] = []
        if unzip_flag and dst.suffix.lower() == ".zip":
            ex_dir = base_dir / _safe_name(dst.stem, "bundle")
            ex_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(dst, "r") as zf:
                for member in zf.infolist():
                    if member.is_dir():
                        continue
                    mp = Path(member.filename)
                    if mp.is_absolute() or ".." in mp.parts or any(p.startswith("__MACOSX") for p in mp.parts):
                        continue
                    out_p = (ex_dir / mp).resolve()
                    try:
                        out_p.relative_to(ex_dir.resolve())
                    except ValueError:
                        continue
                    out_p.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member, "r") as src_f, open(out_p, "wb") as dst_f:
                        shutil.copyfileobj(src_f, dst_f)
                    extracted_count += 1
                    if out_p.suffix.lower() == ".blend":
                        blend_candidates.append(_rel_str(out_p))
            extract_dir_rel = _rel_str(ex_dir)

        self._json({
            "ok": True,
            "saved_path": _rel_str(dst),
            "size": dst.stat().st_size,
            "extracted_count": extracted_count,
            "extract_dir": extract_dir_rel,
            "blend_candidates": blend_candidates,
        })

    def _handle_zip_download(self, rel: str) -> None:
        target = _safe_work_path(rel, must_exist=True)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=3) as zf:
            if target.is_file():
                zf.write(target, target.name)
            else:
                for f in sorted(target.rglob("*")):
                    if f.is_file() and not f.name.startswith("_"):
                        zf.write(f, f.relative_to(target).as_posix())
        data = buf.getvalue()
        zname = _safe_name(target.name, "render_outputs") + ".zip"
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="{zname}"')
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def _handle(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path in ("/", "/index.html") and self.command in ("GET", "HEAD"):
            self._send(200, UI_HTML.encode("utf-8"), "text/html; charset=utf-8")
            return

        if path == "/api/status" and self.command in ("GET", "HEAD"):
            with _lock:
                act = _jobs.get(_active_job_id) if _active_job_id else None
                busy = bool(act and act["status"] == "running")
                loaded = [act["kind"]] if busy else []
            self._json({
                "ok": True,
                "busy": busy,
                "running": busy,
                "loaded_models": loaded,
                "active_job": act,
                "gpu": _query_gpu(),
                "storage": _query_storage(),
                "env": _env_summary(),
            })
            return

        if path == "/api/env" and self.command in ("GET", "HEAD"):
            manifest = {}
            if MANIFEST_FILE.exists():
                try:
                    manifest = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
                except Exception:
                    pass
            md = RENDER_ENV_MD.read_text(encoding="utf-8") if RENDER_ENV_MD.exists() else ""
            self._json({
                "ok": True,
                "summary": _env_summary(),
                "storage": _query_storage(),
                "manifest": manifest,
                "render_env_md": md,
            })
            return

        if path == "/api/unload" and self.command == "POST":
            body = self._read_json()
            res = _unload_all(force=bool(body.get("force", False)))
            self._json(res, 200 if res.get("ok") else 409)
            return

        if path == "/api/files" and self.command in ("GET", "HEAD"):
            sub = (qs.get("dir") or ["projects"])[0]
            self._json({"ok": True, "dir": sub, "files": _list_files(sub), "storage": _query_storage()})
            return

        if path == "/api/upload" and self.command == "POST":
            try:
                self._handle_upload(qs)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return

        if path == "/api/zip" and self.command in ("GET", "HEAD"):
            try:
                rel = (qs.get("path") or [""])[0]
                self._handle_zip_download(rel)
            except FileNotFoundError as e:
                self._json({"ok": False, "error": str(e)}, 404)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return

        if path.startswith("/api/file/"):
            rel = urllib.parse.unquote(path[len("/api/file/"):])
            try:
                fp = _safe_work_path(rel, must_exist=True)
                if self.command in ("GET", "HEAD"):
                    if fp.is_dir():
                        self._json({"ok": False, "error": "目标是目录，请使用 /api/zip?path=..."}, 400)
                    else:
                        self._serve_file(fp)
                    return
                if self.command == "DELETE":
                    if fp.is_dir():
                        shutil.rmtree(fp)
                    else:
                        fp.unlink()
                    self._json({"ok": True, "deleted": rel})
                    return
            except FileNotFoundError as e:
                self._json({"ok": False, "error": str(e)}, 404)
                return
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
                return

        if path == "/api/jobs" and self.command in ("GET", "HEAD"):
            with _lock:
                items = [dict(_jobs[jid]) for jid in reversed(_job_order) if jid in _jobs]
            self._json({"ok": True, "jobs": items[:50]})
            return

        if path == "/api/jobs/blender" and self.command == "POST":
            try:
                self._json({"ok": True, "job": _start_blender_job(self._read_json())}, 200)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return

        if path == "/api/jobs/three" and self.command == "POST":
            try:
                self._json({"ok": True, "job": _start_three_job(self._read_json())}, 200)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return

        if path == "/api/jobs/ffmpeg" and self.command == "POST":
            try:
                self._json({"ok": True, "job": _start_ffmpeg_job(self._read_json())}, 200)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return

        if path == "/api/jobs/shell" and self.command == "POST":
            try:
                self._json({"ok": True, "job": _start_shell_job(self._read_json())}, 200)
            except Exception as e:
                self._json({"ok": False, "error": str(e)}, 400)
            return

        if path.startswith("/api/jobs/"):
            rest = path[len("/api/jobs/"):]
            if rest.endswith("/cancel") and self.command == "POST":
                jid = urllib.parse.unquote(rest[:-len("/cancel")])
                try:
                    self._json(_cancel_job(jid), 200)
                except FileNotFoundError as e:
                    self._json({"ok": False, "error": str(e)}, 404)
                return
            jid = urllib.parse.unquote(rest.strip("/"))
            with _lock:
                j = _jobs.get(jid)
            if j:
                self._json({"ok": True, "job": j}, 200)
            else:
                self._json({"ok": False, "error": f"找不到任务 {jid}"}, 404)
            return

        self._json({"ok": False, "error": f"Unknown path: {path}"}, 404)

    do_GET = do_POST = do_DELETE = do_HEAD = _handle


if __name__ == "__main__":
    print(f"[render-studio] Listening on http://{HOST}:{PORT} (work={WORK_DIR})", flush=True)
    ThreadingHTTPServer((HOST, PORT), RenderStudioHandler).serve_forever()
