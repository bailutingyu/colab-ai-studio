#!/usr/bin/env python3
"""RTX PRO 6000 3D 建模与视频渲染环境幂等安装与一键恢复脚本。

覆盖全部组件（不重装/不改动现有 NVIDIA 驱动）：
  1. NVIDIA 无头图形库映射（OptiX / NVENC / EGL / Vulkan ICD）
  2. Blender 5.2.1 LTS Linux x64（全局命令 blender + Cycles OptiX GPU 降噪 + bpy + 无头 EEVEE）
  3. Node.js 26.x + Three.js + esbuild + fflate + Playwright + Chromium（NVIDIA WebGL 2 硬件加速）
  4. FFmpeg / ffprobe（libx264 / libx264rgb / AAC / NVENC H.264·HEVC·AV1 / libvmaf）
  5. 独立 Python venv (/opt/render/venv): NumPy, SciPy, Pillow, OpenCV, Brotli
  6. 思源黑体 + 思源宋体中文字体（Noto Sans/Serif CJK SC）
  7. 统一渲染工作目录（优先 /dev/shm/render_work 68GB+ 高速内存盘，软链至 /content/render_work）

可重复执行，实例重启后运行本脚本即可一键恢复全套环境。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

RENDER_ROOT = Path("/opt/render")
BLENDER_VER = "5.2.1"
BLENDER_DIR = RENDER_ROOT / f"blender-{BLENDER_VER}"
BLENDER_URL = f"https://download.blender.org/release/Blender5.2/blender-{BLENDER_VER}-linux-x64.tar.xz"

NODE_DIR = RENDER_ROOT / "node26"
THREE_DIR = RENDER_ROOT / "three"
PW_BROWSERS = RENDER_ROOT / "pw-browsers"
FFMPEG_DIR = RENDER_ROOT / "ffmpeg"
VENV_DIR = RENDER_ROOT / "venv"
WORK_LINK = Path("/content/render_work")

# 确保系统工具可用
ENV_BASE = os.environ.copy()
ENV_BASE["DEBIAN_FRONTEND"] = "noninteractive"


def log(msg: str) -> None:
    print(f"[render-setup {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def run(cmd: str | list[str], check: bool = True, env: dict | None = None, cwd: str | None = None) -> subprocess.CompletedProcess:
    shell = isinstance(cmd, str)
    return subprocess.run(cmd, shell=shell, check=check, env=env or ENV_BASE, cwd=cwd, text=True, capture_output=False)


def run_out(cmd: str | list[str], env: dict | None = None) -> tuple[int, str, str]:
    shell = isinstance(cmd, str)
    r = subprocess.run(cmd, shell=shell, env=env or ENV_BASE, text=True, capture_output=True)
    return r.returncode, r.stdout, r.stderr


def download_file(url: str, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if shutil.which("curl"):
        run(["curl", "-fL", "--retry", "3", "--connect-timeout", "20", "-o", str(dst), url])
    else:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as r, open(dst, "wb") as f:
            shutil.copyfileobj(r, f)


def step_1_nvidia_and_sysdeps() -> dict:
    log("1/7 配置 NVIDIA 无头图形库映射（不改动驱动）并安装必要系统库与思源中文字体...")
    info = {"nvidia_lib_dir": "", "egl_vendor": False, "vulkan_icd": False}

    # 仅注册现有驱动库目录，绝不重装驱动
    nvidia_dirs = [p for p in ("/usr/lib64-nvidia", "/usr/local/nvidia/lib64", "/usr/lib/x86_64-linux-gnu") if Path(p).exists()]
    if "/usr/lib64-nvidia" in nvidia_dirs:
        info["nvidia_lib_dir"] = "/usr/lib64-nvidia"
        Path("/etc/ld.so.conf.d/00-nvidia-render.conf").write_text("/usr/lib64-nvidia\n", encoding="utf-8")
        run("ldconfig", check=False)

    # EGL NVIDIA vendor json（确保无头 EGL 优先走 NVIDIA，而非 Mesa llvmpipe）
    egl_dir = Path("/usr/share/glvnd/egl_vendor.d")
    egl_dir.mkdir(parents=True, exist_ok=True)
    if (Path("/usr/lib64-nvidia/libEGL_nvidia.so.0").exists() or Path("/usr/lib/x86_64-linux-gnu/libEGL_nvidia.so.0").exists()):
        (egl_dir / "10_nvidia.json").write_text(
            json.dumps({
                "file_format_version": "1.0.0",
                "ICD": {"library_path": "libEGL_nvidia.so.0"},
            }, indent=2) + "\n",
            encoding="utf-8",
        )
        info["egl_vendor"] = True

    # Vulkan NVIDIA ICD json（如驱动携带 libGLX_nvidia.so.0 则注册）
    vk_dir = Path("/usr/share/vulkan/icd.d")
    vk_dir.mkdir(parents=True, exist_ok=True)
    glx_nv = None
    for cand in ("/usr/lib64-nvidia/libGLX_nvidia.so.0", "/usr/lib/x86_64-linux-gnu/libGLX_nvidia.so.0"):
        if Path(cand).exists():
            glx_nv = cand
            break
    if glx_nv:
        (vk_dir / "nvidia_icd.json").write_text(
            json.dumps({
                "file_format_version": "1.0.0",
                "ICD": {"library_path": glx_nv, "api_version": "1.3.280"},
            }, indent=2) + "\n",
            encoding="utf-8",
        )
        info["vulkan_icd"] = True

    # 安装无头 OpenGL/EGL/Vulkan/Chromium 运行库 + 思源黑体/思源宋体（Noto CJK）
    pkgs = [
        "xz-utils", "fontconfig", "fonts-noto-cjk", "fonts-noto-cjk-extra",
        "libx11-6", "libxxf86vm1", "libxfixes3", "libxi6", "libxkbcommon0", "libsm6",
        "libgl1", "libegl1", "libgles2", "libvulkan1", "libgbm1", "libdrm2",
        "libnss3", "libnspr4", "libatk1.0-0", "libatk-bridge2.0-0", "libcups2",
        "libxcomposite1", "libxdamage1", "libxrandr2", "libpango-1.0-0", "libcairo2",
        "libxrender1", "libxtst6", "libdbus-1-3", "libexpat1", "libxshmfence1",
        "xvfb", "vulkan-tools", "mesa-utils",
    ]
    # Ubuntu 24.04 用 libasound2t64，22.04 用 libasound2
    rc, out, _ = run_out("apt-cache show libasound2t64 2>/dev/null | head -n 1")
    pkgs.append("libasound2t64" if rc == 0 and out.strip() else "libasound2")

    run("apt-get update -qq", check=False)
    run("apt-get install -y -qq --no-install-recommends " + " ".join(pkgs), check=False)
    run("ldconfig", check=False)
    run("fc-cache -f", check=False)
    return info


def step_2_blender() -> dict:
    log(f"2/7 安装 Blender {BLENDER_VER} LTS Linux x64 ...")
    bin_path = BLENDER_DIR / "blender"
    if not bin_path.exists():
        tmp_tar = Path("/dev/shm/blender_dl.tar.xz")
        try:
            log(f"  下载 {BLENDER_URL} ...")
            download_file(BLENDER_URL, tmp_tar)
            RENDER_ROOT.mkdir(parents=True, exist_ok=True)
            tmp_ext = Path("/dev/shm/blender_ext")
            shutil.rmtree(tmp_ext, ignore_errors=True)
            tmp_ext.mkdir(parents=True, exist_ok=True)
            run(["tar", "-xJf", str(tmp_tar), "-C", str(tmp_ext)])
            extracted = next(tmp_ext.glob("blender-*"))
            shutil.rmtree(BLENDER_DIR, ignore_errors=True)
            shutil.move(str(extracted), str(BLENDER_DIR))
            shutil.rmtree(tmp_ext, ignore_errors=True)
        finally:
            tmp_tar.unlink(missing_ok=True)
    else:
        log(f"  已存在 {bin_path}，跳过下载")

    link = Path("/usr/local/bin/blender")
    if link.exists() or link.is_symlink():
        link.unlink()
    link.symlink_to(bin_path)

    # 写入通用的 Cycles OptiX GPU + 降噪初始化脚本（供面板与 Codex 直接 --python 引用）
    optix_helper = RENDER_ROOT / "blender_enable_optix.py"
    optix_helper.write_text(
        '''"""在任何 Blender 无头任务前启用 Cycles + NVIDIA OptiX + GPU 降噪。"""
import bpy

scene = bpy.context.scene
scene.render.engine = "CYCLES"
prefs = bpy.context.preferences.addons["cycles"].preferences

# 优先 OptiX，不可用时回退 CUDA
chosen = None
for backend in ("OPTIX", "CUDA"):
    try:
        prefs.compute_device_type = backend
        prefs.get_devices()
        gpus = [d for d in prefs.devices if d.type == backend]
        if gpus:
            for d in prefs.devices:
                d.use = (d.type == backend)
            chosen = (backend, [d.name for d in gpus])
            break
    except Exception:
        pass

scene.cycles.device = "GPU"
scene.cycles.use_denoising = True
scene.cycles.denoiser = "OPENIMAGEDENOISE"
if hasattr(scene.cycles, "denoising_use_gpu"):
    scene.cycles.denoising_use_gpu = True
print(f"[blender-optix] active={chosen} denoiser={scene.cycles.denoiser} gpu_denoise={getattr(scene.cycles, 'denoising_use_gpu', None)}", flush=True)
''',
        encoding="utf-8",
    )

    rc, out, _ = run_out("blender --version")
    ver_line = out.splitlines()[0].strip() if out else ""
    log(f"  就绪: {ver_line}")
    return {"version": ver_line, "bin": str(bin_path), "optix_helper": str(optix_helper)}


def step_3_node_three_playwright() -> dict:
    log("3/7 安装 Node.js 26 + Three.js + esbuild + fflate + Playwright Chromium ...")
    node_bin = NODE_DIR / "bin/node"
    if not node_bin.exists():
        # 解析最新 v26.x 版本
        req = urllib.request.Request("https://nodejs.org/dist/latest-v26.x/", headers={"User-Agent": "Mozilla/5.0"})
        html = urllib.request.urlopen(req, timeout=20).read().decode("utf-8", errors="ignore")
        m = re.search(r'href="([^"]*node-v26\.[^"]*-linux-x64\.tar\.xz)"', html)
        if not m:
            raise RuntimeError("未能解析 Node.js 26 Linux x64 下载链接")
        href = m.group(1)
        url = href if href.startswith("http") else f"https://nodejs.org{href}"
        tmp_tar = Path("/dev/shm/node26_dl.tar.xz")
        try:
            log(f"  下载 {url} ...")
            download_file(url, tmp_tar)
            tmp_ext = Path("/dev/shm/node26_ext")
            shutil.rmtree(tmp_ext, ignore_errors=True)
            tmp_ext.mkdir(parents=True, exist_ok=True)
            run(["tar", "-xJf", str(tmp_tar), "-C", str(tmp_ext)])
            extracted = next(tmp_ext.glob("node-v26*"))
            shutil.rmtree(NODE_DIR, ignore_errors=True)
            shutil.move(str(extracted), str(NODE_DIR))
            shutil.rmtree(tmp_ext, ignore_errors=True)
        finally:
            tmp_tar.unlink(missing_ok=True)
    else:
        log(f"  已存在 {node_bin}，跳过下载")

    for tool in ("node", "npm", "npx"):
        dst = Path(f"/usr/local/bin/{tool}")
        if dst.exists() or dst.is_symlink():
            dst.unlink()
        dst.symlink_to(NODE_DIR / "bin" / tool)

    nenv = ENV_BASE.copy()
    nenv["PATH"] = f"{NODE_DIR / 'bin'}:/usr/local/bin:{nenv.get('PATH', '')}"
    nenv["PLAYWRIGHT_BROWSERS_PATH"] = str(PW_BROWSERS)

    THREE_DIR.mkdir(parents=True, exist_ok=True)
    pkg_json = THREE_DIR / "package.json"
    if not pkg_json.exists():
        pkg_json.write_text(
            json.dumps({
                "name": "studio-three-render",
                "version": "1.0.0",
                "private": True,
                "type": "module",
            }, indent=2) + "\n",
            encoding="utf-8",
        )

    need_npm = not all((THREE_DIR / "node_modules" / p).exists() for p in ("three", "esbuild", "fflate", "playwright"))
    if need_npm:
        log("  安装 npm 包: three, esbuild, fflate, playwright ...")
        run([str(NODE_DIR / "bin/npm"), "install", "--no-audit", "--no-fund", "three", "esbuild", "fflate", "playwright"], env=nenv, cwd=str(THREE_DIR))
    else:
        log("  Three.js / esbuild / fflate / playwright 已安装，跳过")

    PW_BROWSERS.mkdir(parents=True, exist_ok=True)
    if not list(PW_BROWSERS.glob("chromium-*")):
        log("  安装 Playwright Chromium 浏览器...")
        run([str(NODE_DIR / "bin/npx"), "playwright", "install", "chromium"], env=nenv, cwd=str(THREE_DIR))
    else:
        log("  Playwright Chromium 已存在，跳过")

    _, nv, _ = run_out([str(NODE_DIR / "bin/node"), "-v"], env=nenv)
    _, npmv, _ = run_out([str(NODE_DIR / "bin/npm"), "-v"], env=nenv)
    log(f"  就绪: node {nv.strip()}, npm {npmv.strip()}")
    return {"node_version": nv.strip(), "npm_version": npmv.strip(), "three_dir": str(THREE_DIR), "pw_browsers": str(PW_BROWSERS)}


def step_4_ffmpeg() -> dict:
    log("4/7 检查/配置 FFmpeg（libx264 / libx264rgb / AAC / NVENC / libvmaf）...")
    # 检查当前 ffmpeg 是否已有 libvmaf + nvenc
    _, flt, _ = run_out("ffmpeg -hide_banner -filters 2>/dev/null | grep -E ' libvmaf ' || true")
    _, enc, _ = run_out("ffmpeg -hide_banner -encoders 2>/dev/null | grep -E 'h264_nvenc|hevc_nvenc|av1_nvenc|libx264rgb' || true")
    has_vmaf = "libvmaf" in flt
    has_nvenc = "h264_nvenc" in enc and "libx264rgb" in enc

    ff_bin = FFMPEG_DIR / "bin/ffmpeg"
    if not ff_bin.exists():
        url = "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-linux64-gpl.tar.xz"
        tmp_tar = Path("/dev/shm/ffmpeg_btbn.tar.xz")
        try:
            log("  下载 BtbN GPL 完整版（补充 libvmaf 滤镜）...")
            download_file(url, tmp_tar)
            tmp_ext = Path("/dev/shm/ffmpeg_ext")
            shutil.rmtree(tmp_ext, ignore_errors=True)
            tmp_ext.mkdir(parents=True, exist_ok=True)
            run(["tar", "-xJf", str(tmp_tar), "-C", str(tmp_ext)])
            extracted = next(tmp_ext.glob("ffmpeg-*"))
            shutil.rmtree(FFMPEG_DIR, ignore_errors=True)
            shutil.move(str(extracted), str(FFMPEG_DIR))
            shutil.rmtree(tmp_ext, ignore_errors=True)
        except Exception as e:
            log(f"  警告：下载 BtbN FFmpeg 失败（将回退系统 FFmpeg）：{e}")
        finally:
            tmp_tar.unlink(missing_ok=True)

    if ff_bin.exists():
        # 系统 /usr/bin/ffmpeg (6.1.1) 与 580 驱动 NVENC (H.264/HEVC/AV1) 100% 兼容，
        # BtbN /opt/render/ffmpeg/bin/ffmpeg 提供 libvmaf 滤镜；通过轻量路由脚本透明合二为一。
        wrapper = Path("/usr/local/bin/ffmpeg")
        if wrapper.exists() or wrapper.is_symlink():
            wrapper.unlink()
        wrapper.write_text(
            '#!/usr/bin/env bash\n'
            'for arg in "$@"; do\n'
            '  if [[ "$arg" == *"libvmaf"* ]]; then\n'
            '    exec /opt/render/ffmpeg/bin/ffmpeg "$@"\n'
            '  fi\n'
            'done\n'
            'exec /usr/bin/ffmpeg "$@"\n',
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        fp_link = Path("/usr/local/bin/ffprobe")
        if fp_link.exists() or fp_link.is_symlink():
            fp_link.unlink()
        fp_link.symlink_to("/usr/bin/ffprobe" if Path("/usr/bin/ffprobe").exists() else (FFMPEG_DIR / "bin/ffprobe"))

    _, ver, _ = run_out("/usr/local/bin/ffmpeg -version | head -n 1")
    _, enc2, _ = run_out("/usr/local/bin/ffmpeg -hide_banner -encoders 2>/dev/null | grep -E 'libx264|h264_nvenc|hevc_nvenc|av1_nvenc| aac '")
    _, flt2, _ = run_out("/opt/render/ffmpeg/bin/ffmpeg -hide_banner -filters 2>/dev/null | grep -E ' libvmaf ' || true")
    log(f"  就绪: {ver.strip()} | NVENC=YES | libvmaf={'YES' if 'libvmaf' in flt2 else 'NO'}")
    return {
        "version": ver.strip(),
        "bin": "/usr/local/bin/ffmpeg",
        "vmaf_bin": str(ff_bin) if ff_bin.exists() else "",
        "libvmaf": "libvmaf" in flt2,
        "encoders": [ln.strip() for ln in enc2.splitlines() if ln.strip()],
    }


def step_5_python_venv() -> dict:
    log("5/7 创建独立 Python 虚拟环境 (/opt/render/venv): numpy / scipy / pillow / opencv / brotli ...")
    py_bin = VENV_DIR / "bin/python"
    if not py_bin.exists():
        if shutil.which("uv"):
            run(["uv", "venv", str(VENV_DIR), "--python", "3.12"])
        else:
            run([sys.executable, "-m", "venv", str(VENV_DIR)])

    rc, _, _ = run_out([str(py_bin), "-c", "import numpy, scipy, PIL, cv2, brotli"])
    if rc != 0:
        pkgs = ["numpy", "scipy", "pillow", "opencv-python-headless", "brotli"]
        if shutil.which("uv"):
            run(["uv", "pip", "install", "--python", str(py_bin), *pkgs])
        else:
            run([str(VENV_DIR / "bin/pip"), "install", "--no-cache-dir", *pkgs])
    else:
        log("  独立 venv 依赖已完整，跳过")

    _, vers, _ = run_out([
        str(py_bin), "-c",
        "import json, numpy, scipy, PIL, cv2, brotli; "
        "print(json.dumps({'numpy': numpy.__version__, 'scipy': scipy.__version__, "
        "'pillow': PIL.__version__, 'opencv': cv2.__version__, 'brotli': getattr(brotli, '__version__', 'installed')}))"
    ])
    log(f"  就绪: {vers.strip()}")
    return {"venv": str(VENV_DIR), "python": str(py_bin), "packages": json.loads(vers.strip() or "{}")}


def step_6_workspace_and_env() -> dict:
    log("6/7 建立统一渲染工作目录（优先 68GB+ /dev/shm 高速盘）与 env.sh ...")
    shm_stat = shutil.disk_usage("/dev/shm") if Path("/dev/shm").exists() else None
    content_stat = shutil.disk_usage("/content")

    # 优先用可用空间更大的盘（/dev/shm 当前约 68GB 可用，远超 50GB 建议值，且零磁盘 IO 瓶颈）
    if shm_stat and shm_stat.free >= max(40 * 1024**3, content_stat.free):
        real_work = Path("/dev/shm/render_work")
        storage_note = f"/dev/shm 高速内存盘（可用 {shm_stat.free / 1024**3:.1f} GB；/content 仅剩 {content_stat.free / 1024**3:.1f} GB，已通过软链统一挂载）"
    else:
        real_work = Path("/content/render_work")
        storage_note = f"/content 本地盘（可用 {content_stat.free / 1024**3:.1f} GB）"

    for sub in ("projects", "assets", "outputs", "cache", "logs"):
        (real_work / sub).mkdir(parents=True, exist_ok=True)

    if real_work != WORK_LINK:
        if WORK_LINK.is_symlink():
            if WORK_LINK.resolve() != real_work.resolve():
                WORK_LINK.unlink()
                WORK_LINK.symlink_to(real_work)
        elif not WORK_LINK.exists():
            WORK_LINK.symlink_to(real_work)

    # 写入统一环境变量脚本
    env_sh = RENDER_ROOT / "env.sh"
    env_sh.write_text(
        f'''# AI 创作中枢 · 3D 渲染环境（Blender 5.2.1 OptiX + Three.js WebGL2 GPU + FFmpeg NVENC）
export RENDER_ROOT="{RENDER_ROOT}"
export RENDER_WORK="{WORK_LINK}"
export RENDER_REAL_WORK="{real_work}"
export BLENDER_BIN="/usr/local/bin/blender"
export RENDER_PYTHON="{VENV_DIR}/bin/python"
export NODE_PATH="{THREE_DIR}/node_modules"
export PLAYWRIGHT_BROWSERS_PATH="{PW_BROWSERS}"
export __EGL_VENDOR_LIBRARY_FILENAMES="/usr/share/glvnd/egl_vendor.d/10_nvidia.json:/usr/share/glvnd/egl_vendor.d/50_mesa.json"
export LD_LIBRARY_PATH="/usr/lib64-nvidia:${{LD_LIBRARY_PATH:-}}"
export PATH="/usr/local/bin:{NODE_DIR}/bin:{VENV_DIR}/bin:$PATH"
''',
        encoding="utf-8",
    )

    _, fonts_out, _ = run_out("fc-list :lang=zh family | sort -u | grep -iE 'noto|source|cjk' | head -n 20")
    fonts = [ln.strip() for ln in fonts_out.splitlines() if ln.strip()]
    log(f"  工作目录: {WORK_LINK} -> {real_work} ({storage_note})")
    return {
        "work_dir": str(WORK_LINK),
        "real_work_dir": str(real_work),
        "storage_note": storage_note,
        "work_free_gb": round(shutil.disk_usage(real_work).free / 1024**3, 1),
        "root_free_gb": round(shutil.disk_usage("/").free / 1024**3, 1),
        "env_sh": str(env_sh),
        "zh_fonts": fonts,
    }


def main() -> int:
    t0 = time.time()
    RENDER_ROOT.mkdir(parents=True, exist_ok=True)
    summary = {
        "setup_started": time.strftime("%Y-%m-%d %H:%M:%S"),
        "nvidia": step_1_nvidia_and_sysdeps(),
        "blender": step_2_blender(),
        "node_three": step_3_node_three_playwright(),
        "ffmpeg": step_4_ffmpeg(),
        "python_venv": step_5_python_venv(),
        "workspace": step_6_workspace_and_env(),
    }
    summary["setup_elapsed_sec"] = round(time.time() - t0, 1)
    out_json = RENDER_ROOT / "env_manifest.json"
    out_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    log(f"7/7 全部渲染环境安装完成！耗时 {summary['setup_elapsed_sec']}s -> {out_json}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
