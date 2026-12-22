# 云端 3D 建模与视频渲染环境说明（`RENDER_ENV.md`）

> **运行主机**：Colab `colab-studio` · **NVIDIA RTX PRO 6000 Blackwell Server Edition (96 GB VRAM)** · 驱动 `580.82.07`（原生保留，未改动）
> **远程入口**：复用统一创作工坊 HTTPS 通道（`/apps/render/`，Basic Auth 鉴权，**不额外开放任何公网端口**）

---

## 一、已安装软件与精确路径

| 组件 | 版本 | 安装 / 调用路径 | 硬件加速状态 |
| --- | --- | --- | --- |
| **Blender** | **5.2.1 LTS** (Linux x64) | `/usr/local/bin/blender` → `/opt/render/blender-5.2.1/blender` | Cycles **NVIDIA OptiX** + **OpenImageDenoise GPU** ✅；无头 **EEVEE (EGL)** ✅ |
| **Node.js / npm** | **v26.15.0** / `11.21.3` | `/usr/local/bin/node` → `/opt/render/node26/bin/node` | — |
| **Three.js 套件** | `three` + `esbuild` + `fflate` + `playwright` | `/opt/render/three/node_modules`（`NODE_PATH`） | Playwright Chromium 无头 **ANGLE + NVIDIA EGL WebGL 2** ✅（`MAX_TEXTURE_SIZE=32768`，非 SwiftShader/llvmpipe） |
| **Playwright Chromium** | 最新版 | `/opt/render/pw-browsers`（`PLAYWRIGHT_BROWSERS_PATH`） | 实证识别：`NVIDIA RTX PRO 6000 Blackwell Server Edition` |
| **FFmpeg / ffprobe** | Ubuntu `6.1.1` (NVENC) + BtbN GPL (`libvmaf`) 智能路由 | `/usr/local/bin/ffmpeg`、`/usr/local/bin/ffprobe` | `h264_nvenc` / `hevc_nvenc` / `av1_nvenc` / `libx264` / `libx264rgb` / `aac` / `libvmaf` 全通 ✅ |
| **独立 Python 虚拟环境** | Python 3.12 (`numpy 2.5.5`, `scipy 1.18.1`, `pillow 13.0.0`, `opencv 5.1.0`, `brotli 1.2.1`) | `/opt/render/venv/bin/python` | 与 ComfyUI / AI 环境完全隔离 |
| **中文字体** | 思源黑体 / 思源宋体 (`fonts-noto-cjk` & `extra`) | 系统 fontconfig（`Noto Sans CJK SC`、`Noto Serif CJK SC`） | `fc-list :lang=zh` 可直接调用 |
| **统一环境变量脚本** | — | `/opt/render/env.sh` | 一键导出 `PATH`、`NODE_PATH`、`PLAYWRIGHT_BROWSERS_PATH`、NVIDIA EGL/LD 库路径 |
| **OptiX 预配置脚本** | — | `/opt/render/blender_enable_optix.py` | 自动启用 Cycles OptiX + OpenImageDenoise GPU 降噪 |

---

## 二、统一工作目录与存储空间规划

- **统一路径**：`/content/render_work`（软链指向 `/dev/shm/render_work`，**67.5 GB+ 超高速内存盘**；彻底规避 `/content` 仅剩 ~16 GB 的空间瓶颈，满足五画幅 26 GB+ 动画序列渲染需求）
- **目录结构**：
  - `/content/render_work/projects/` — 上传的 `.blend`、`.zip` 解压工程、bpy / Three.js 脚本
  - `/content/render_work/assets/` — 贴图、HDRI、模型、音视频素材
  - `/content/render_work/outputs/` — 渲染输出的序列帧、PNG、EXR、MP4
  - `/content/render_work/cache/` — 临时缓存
  - `/content/render_work/logs/` — 任务日志
- **注意**：`/dev/shm` 为高速内存盘，实例停机/重启后不持久；大工程成品渲完后请及时通过 `/apps/render/api/zip` 或 `/apps/render/api/file/...` 拉回本地，或同步至 Google Drive。

---

## 三、远程调用方式（供 Codex / 任意 AI Agent 直接使用）

所有接口均挂在工作站统一公网地址 `<BASE_URL>` 下，统一使用 HTTP Basic Auth（`-u "<user>:<pass>"`）：

### 1. 查询环境与状态
```bash
# 查看完整环境状态与本说明文档
curl -sS -u "$USER:$PASS" "$BASE_URL/apps/render/api/env"

# 查看工作区剩余空间、GPU 状态与任务队列
curl -sS -u "$USER:$PASS" "$BASE_URL/apps/render/api/status"
```

### 2. 上传本地 `.blend` / `.zip` 工程包或脚本
```bash
# 上传本地打包好的工程 zip（自动解压到 projects/financial_street/，支持最大 2 GB）
curl -sS -u "$USER:$PASS" \
  -X POST "$BASE_URL/apps/render/api/upload?dir=projects&subdir=financial_street&unzip=1" \
  -H "X-Filename: project.zip" \
  --data-binary @./project.zip
```

### 3. 提交 Blender 5.2.1 Cycles OptiX 渲染
```bash
# 单帧 1080P / 4K 渲染（开渲前自动释放闲置 AI 显存）
curl -sS -u "$USER:$PASS" -X POST "$BASE_URL/apps/render/api/jobs/blender" \
  -H "Content-Type: application/json" \
  -d '{
    "blend_file": "projects/financial_street/scene.blend",
    "engine": "CYCLES_OPTIX",
    "mode": "frame",
    "frame": 1,
    "width": 1920,
    "height": 1080,
    "samples": 128,
    "output_format": "PNG",
    "output_name": "shot_01",
    "free_ai_vram": true
  }'

# 动画序列渲染 + 完成后自动 NVENC 合成 MP4
curl -sS -u "$USER:$PASS" -X POST "$BASE_URL/apps/render/api/jobs/blender" \
  -H "Content-Type: application/json" \
  -d '{
    "blend_file": "projects/financial_street/scene.blend",
    "python_script": "projects/financial_street/linux_override.py",
    "engine": "CYCLES_OPTIX",
    "mode": "animation",
    "frame_start": 1,
    "frame_end": 120,
    "fps": 24,
    "encode_mp4": true,
    "output_name": "anim_01"
  }'
```

### 4. 提交 Three.js WebGL 2 NVIDIA 硬件离屏渲染
Playwright Chromium 启动务必使用已实测通过的 NVIDIA EGL 参数（切勿启用 SwiftShader）：
```js
const browser = await chromium.launch({
  headless: true,
  args: [
    '--no-sandbox', '--headless=new',
    '--use-gl=angle', '--use-angle=gl-egl',
    '--enable-webgl', '--ignore-gpu-blocklist',
    '--enable-gpu-rasterization', '--disable-gpu-sandbox',
  ],
});
```
通过 API 提交：
```bash
curl -sS -u "$USER:$PASS" -X POST "$BASE_URL/apps/render/api/jobs/three" \
  -H "Content-Type: application/json" \
  -d '{"entry_script": "projects/three_app/render_4k.mjs", "output_name": "three_4k"}'
```

### 5. 提交 FFmpeg NVENC 编码或组合流水线命令
```bash
# FFmpeg NVENC 硬件编码（支持 h264_nvenc / hevc_nvenc / av1_nvenc / libx264rgb）
curl -sS -u "$USER:$PASS" -X POST "$BASE_URL/apps/render/api/jobs/ffmpeg" \
  -H "Content-Type: application/json" \
  -d '{"input_file": "outputs/anim_01/render_output.mp4", "codec": "hevc_nvenc", "cq": 18}'

# 自由组合命令（自动 source /opt/render/env.sh）
curl -sS -u "$USER:$PASS" -X POST "$BASE_URL/apps/render/api/jobs/shell" \
  -H "Content-Type: application/json" \
  -d '{"cwd": "projects/financial_street", "command": "$RENDER_PYTHON build_frames.py && ffmpeg -y ..."}'
```

### 6. 查询进度、日志与拉回成品
```bash
# 轮询任务进度与实时日志
curl -sS -u "$USER:$PASS" "$BASE_URL/apps/render/api/jobs/<job_id>"

# 下载单个成片 / 单帧
curl -sS -u "$USER:$PASS" -o out.mp4 "$BASE_URL/apps/render/api/file/outputs/anim_01/render_output.mp4"

# 将整个输出目录打包为 zip 下载
curl -sS -u "$USER:$PASS" -o anim_01.zip "$BASE_URL/apps/render/api/zip?path=outputs/anim_01"
```

---

## 四、实机验收结果汇总（RTX PRO 6000 Blackwell 96GB）

| 验收项目 | 状态 | 实测耗时 | 峰值显存 / GPU 利用率 | 核验结论 |
| --- | --- | --- | --- | --- |
| **Blender 5.2.1 Cycles OptiX 1080P (64 samples)** | ✅ 通过 | **1.65s**（总 1.80s） | `6915 MiB` / **99%** | 识别 `NVIDIA RTX PRO 6000 Blackwell Server Edition`，OptiX 光追 + OpenImageDenoise GPU 降噪，输出 `2.03 MB` PNG |
| **Blender 5.2.1 EEVEE 无头 EGL (720P)** | ✅ 通过 | **8.72s**（含首次着色器编译） | `3474 MiB` / `4%` | 无桌面 EGL 直接出图 `317 KB` PNG |
| **Three.js WebGL 2 4K (`3840×2160`) 离屏渲染** | ✅ 通过 | **0.54s**（10 帧 + 导出） | `2836 MiB` / `2%` | 实证 `ANGLE (NVIDIA Corporation, NVIDIA RTX PRO 6000 Blackwell Server Edition/PCIe/SSE2, OpenGL ES 3.2)`，`MAX_TEXTURE_SIZE=32768`，非软件渲染 |
| **FFmpeg `h264_nvenc` (1080p60 4s + AAC)** | ✅ 通过 | **1.22s** | `3505 MiB` / `3%` | 硬件 NVENC H.264 正常出片 `12.74 MB` |
| **FFmpeg `hevc_nvenc` (1080p60 4s + AAC)** | ✅ 通过 | **0.97s** | `3506 MiB` / `3%` | 硬件 NVENC HEVC 正常出片 `7.94 MB` |
| **FFmpeg `av1_nvenc` (1080p60 4s + AAC)** | ✅ 通过 | **0.98s** | `3563 MiB` / `4%` | Blackwell 原生硬件 AV1 正常出片 `14.54 MB` |
| **FFmpeg `libx264rgb` + `libvmaf`** | ✅ 通过 | `0.95s` / `1.29s` | — | RGB 编码 `17.07 MB` + VMAF 实测得分 `97.73` |
| **已知细节与规避策略** | ⚠️ 已处理 | — | — | ① 容器内 `denoiser='OPTIX'` 缺少 OptiX AI 降噪库，已统一默认改用 `OPENIMAGEDENOISE` + `denoising_use_gpu=True`（同走 GPU 且零报错）；② BtbN master 的 NVENC SDK 高于 580 驱动，已由 `/usr/local/bin/ffmpeg` 透明路由至 `/usr/bin/ffmpeg`（NVENC 全通）+ `/opt/render/ffmpeg/bin/ffmpeg`（`libvmaf` 全通）。 |

---

## 五、实例重启后一键恢复方法

在本地仓库根目录执行以下两条命令，约 **55 秒** 即可在新实例上完整复原全套渲染环境并启动 `/apps/render/` 面板服务：
```bash
colab upload -s colab-studio scripts/setup_render_env.py /content/setup_render_env.py
colab exec   -s colab-studio --timeout 0 -f scripts/setup_render_env.py
```
（使用 `./studio.sh start` 完整部署时也会自动携带 `studio_render_server.py` 与 `setup_render_env.py`。）
