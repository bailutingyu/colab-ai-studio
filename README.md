<p align="center">
  <img src="assets/hero-banner.jpg" alt="Colab AI Studio - 11-in-1 Cloud AI Workstation" width="100%"/>
</p>

# Colab AI Studio · 11-in-1 Cloud AI Creative Workstation

<p align="center">
  <strong>把一张 Google Colab 云端 GPU（RTX PRO 6000 96GB / A100 / H100 / L4），一键变成 11 合一全能 AI 创作工作站。</strong><br/>
  生图 · 生视频 · 旗舰大模型 · 5 引擎声音克隆 · 语音转录 · 音乐音效 · 视频后期 · LoRA 炼丹 · 3D 渲染 · 云盘管理 · 原生 AI Agent 协议
</p>

<p align="center">
  <a href="https://bailutingyu.github.io/colab-ai-studio/">
    <img src="https://img.shields.io/badge/🚀%20Live%20Demo-在线体验模拟%20WebUI-E2A441?style=for-the-badge" alt="Live Interactive Demo"/>
  </a>
  <a href="https://colab.research.google.com/github/bailutingyu/colab-ai-studio/blob/main/notebooks/Colab_AI_Studio_OneClick.ipynb">
    <img src="https://colab.research.google.com/assets/colab-badge.svg" alt="Open In Colab" height="28"/>
  </a>
  <img src="https://img.shields.io/badge/License-MIT-amber.svg?style=flat-square" alt="MIT License"/>
  <img src="https://img.shields.io/badge/GPU-RTX%20PRO%206000%20%7C%20A100%20%7C%20H100%20%7C%20L4-green.svg?style=flat-square" alt="Supported GPUs"/>
  <img src="https://img.shields.io/badge/Modules-11%20in%201-orange.svg?style=flat-square" alt="11 in 1"/>
</p>

> **在线交互体验 & 零门槛试用**：
> - 直接点击上方 **[🚀 Live Demo 在线体验模拟 WebUI](https://bailutingyu.github.io/colab-ai-studio/)**，无需部署即可提前试用 11 合一暖炭黑门户、真实生图画廊、可播放 MP4 视频库、自由多素材连线画布与 SeedVR2 超分对比滑块。
> - 如需 Fork 后搭建你自己的在线演示站，在你的仓库 **Settings → Pages** 选择 `main` 分支 `/docs` 目录即可免费启用。

---

## 为什么做这个项目？

很多开了 **Google AI Pro（200 CCU/月）** 或 **Google AI Ultra（1,000 CCU/月 + 96GB RTX PRO 6000 G4 权限）** 的创作者和开发者，用 Colab 跑开源 AI 时都会踩这几个大坑：

1. **一次只能跑一个工具**：想生图得开一套 ComfyUI，想做视频换一套，想配音、转字幕、跑大模型又得重开环境、反复下载几十 GB 模型；
2. **多服务共存必爆显存（OOM）**：没有统一显存调度，模型互相抢显存直接崩掉；
3. **高峰期抢不到 G4 卡 / 电脑合盖断心跳**：手动刷新累死人，一不留神空闲断线或忘了关机白烧算力；
4. **手机和 iPad 没法用**：原生 Colab 只能在电脑浏览器里盯着代码格，没法像正常 SaaS 网站一样随时打开创作。

**Colab AI Studio** 把上述痛点一次性全部打包解决：
- **一套统一暖炭黑 + 琥珀暗房门户**，把 **11 套开源多模态工具**收进同一个公网 HTTPS 地址（Cloudflare Tunnel + HTTP Basic Auth 密码保护）；
- **内置智能显存 / 内存大管家**：实时监控 VRAM、RAM、GPU 利用率与 ComfyUI 队列；支持**切页自动清显存**与**一键手动释放**，绝不打断正在生成的任务；
- **全自动低频蹲卡 + 6 分钟心跳保活 + 隧道自愈 + 空闲自动备份并停机**：真正做到“该干活时不掉线，不用时自动关机省算力”；
- **本地零凭证上云算力同步桥**：在网页顶栏直接看 Google Colab 真实剩余 CCU 余额与每小时消耗速率，Google OAuth 凭据永不离开你的本机；
- **原生 AI Agent 自描述协议**：自带 `/llms.txt`、`/openapi.json`、`/studio/api/skill.md`，把公网链接直接丢给 Claude Code / Codex / OpenClaw，AI 就能自动调度你云端 11 套模型干活。

---

## 真实 WebUI 界面实拍 & 在线交互体验

> 点击下方任意页面截图，即可直达 **[GitHub Pages 在线模拟 WebUI](https://bailutingyu.github.io/colab-ai-studio/)** 亲自点击体验（含真实生成画廊、可播放 MP4 成品视频、分镜画布、SeedVR2 超分滑块与智能显存管家）：

### 1. 图像创作 · Qwen Image 2.1（满血 BF16 + `@` 胶囊多图编辑）

[![图像创作 WebUI 实拍](assets/demo-shot-image.png)](https://bailutingyu.github.io/colab-ai-studio/#image)

### 2. 视频创作 · MiniMax H3 + Tela（Pika 6 步加速 + Ref2VA 音视频直出）

[![视频创作 WebUI 实拍](assets/demo-shot-video.png)](https://bailutingyu.github.io/colab-ai-studio/#video)

### 3. 自由多素材视频画布 · Spatial Video Canvas（多图/场景/音轨自由拖拽连线 → 一键出片）

> 在一个无限点阵暗房画布里同时铺开多张角色图、场景锚点、风格参考与背景音轨，**自由拖拽节点、点击接入/断开流光连线**，由居中的 `MiniMax H3 Ref2VA` 多模态融合引擎一键生成多条可播放视频成片：

[![自由多素材视频画布 WebUI 实拍](assets/demo-shot-canvas.png)](https://bailutingyu.github.io/colab-ai-studio/#canvas)

### 4. 视频后期工坊 · SeedVR2 超分实时对比 + RIFE 补帧 + LatentSync

[![视频后期工坊 WebUI 实拍](assets/demo-shot-post.png)](https://bailutingyu.github.io/colab-ai-studio/#post)

### 5. 任意轻薄本 / 手机随时随地调用 96GB 云端 GPU

![轻薄本与手机远程接入云端 96GB AI 工作站](assets/mobile-cloud-scene.jpg)

---

## 11 大创作模块一览

| # | 模块 | 路由入口 | 核心引擎与能力 |
| :---: | --- | --- | --- |
| 1 | **图像创作** | `/apps/image/` | **Qwen Image 2.1**（>=45GB 显存自动满血 BF16，中低显存自动切 INT8），文生图 + 最多 10 图 `@` 胶囊编辑 |
| 2 | **视频创作** | `/apps/video/` | **MiniMax H3 + ComfyUI**（Pika 6 步加速 + Ref2VA 参考生视频 + 导演分镜画布） |
| 3 | **极速视频** | `/apps/tela/` | **Tela 加速引擎**（Blackwell / Ada 架构硬件直出，与 ComfyUI 共用权重不重复占磁盘） |
| 4 | **旗舰对话 & API** | `/apps/llm/` | **Qwen4-35B-A3B**（llama-server CUDA 12.8，131K 长上下文 + 识图 + 标准 OpenAI `/v1` 接口） |
| 5 | **语音创作 & 克隆** | `/apps/tts/` | **5 引擎声音克隆**（F5-TTS / IndexTTS-2 / VoxCPM2 / Qwen3-TTS / VibeVoice）+ 免克隆 20 声线多人播客 |
| 6 | **语音转录** | `/apps/asr/` | **WhisperX large-v3**，自动中文标点、词级时间戳对齐、SRT / JSON 导出，提供标准 `/transcribe` API |
| 7 | **音频与音乐工坊** | `/apps/audio/` | **ACE-Step 1.5**（AI 写歌）+ **MMAudio**（给视频自动配音效）+ **Demucs v4**（人声/伴奏分轨） |
| 8 | **视频后期工坊** | `/apps/post/` | **SeedVR2**（视频超分）+ **RIFE**（丝滑补帧）+ **LatentSync**（对口型）+ **BiRefNet**（智能抠像） |
| 9 | **LoRA 炼丹工坊** | `/apps/lora/` | **原生 Qwen Image 2.1 BF16 单卡微调**，内置本地大模型一键自动打标与训练监控 |
| 10 | **3D 渲染工坊** | `/apps/render/` | **Blender 5.2.1 Cycles OptiX** + **Three.js NVIDIA EGL WebGL2** + **FFmpeg NVENC** 硬件编码 |
| 11 | **云盘资产管理** | `/apps/drive/` | **Google Drive 浏览器可视化管理** + 作品一键增量备份与恢复 + 模型缓存秒启 |

---

## 系统架构

![Colab AI Studio 系统架构与智能显存调度全景图](assets/architecture-diagram.png)

<details>
<summary>展开查看文本版架构图</summary>

```text
                    ┌──────────────────────────────────────────┐
                    │   任意设备浏览器 / 手机 / AI Agent (MCP)    │
                    └────────────────────┬─────────────────────┘
                                         │ HTTPS + Basic Auth / Bearer Key
                                         ▼
                    ┌──────────────────────────────────────────┐
                    │  Cloudflare Tunnel (随机公网 / 自有固定域名) │
                    └────────────────────┬─────────────────────┘
                                         │
                                         ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                 Google Colab GPU VM (推荐 G4 96GB / A100 / L4)                │
│                                                                              │
│   ┌──────────────────────────────────────────────────────────────────────┐   │
│   │  统一暗房门户网关 studio_gateway.py (127.0.0.1:18899)                   │   │
│   │  • 11 合一顶栏切换 (iframe 保活不丢状态)   • 实时 VRAM / RAM / 队列监控  │   │
│   │  • 切页自动释放显存 & 队列安全锁          • /llms.txt + /openapi.json    │   │
│   └──┬──────────┬──────────┬──────────┬──────────┬──────────┬───────────┘   │
│      ▼          ▼          ▼          ▼          ▼          ▼               │
│  [ComfyUI]   [Tela]   [Qwen4 LLM]  [TTS x5]  [WhisperX] [Audio/Post/LoRA/   │
│  Image+Video  8920       8001      8323/8321    9911     3D Render/Drive]   │
│  8907 / 8899                                             8930~8970          │
└──────────────────────────────────────────────────────────────────────────────┘
                                         ▲
                                         │ 本地零凭证上云（仅推 CCU 数值）
                    ┌────────────────────┴─────────────────────┐
                    │  本地总控 ./studio.sh                     │
                    │  • 低频蹲卡  • 6 分钟心跳保活  • 算力同步桥 │
                    └──────────────────────────────────────────┘
```

</details>

---

## 两种一键部署方式（任选其一）

### 路线 A：本机 `colab-cli` 一键部署（强烈推荐 · 全自动抢卡 + 保活 + 算力监控）

适合 macOS / Linux（Windows 可在 WSL2 运行）。支持**自动蹲卡、6 分钟防休眠心跳保活、隧道自愈同步、空闲自动备份停机、顶栏实时看 CCU 余额**。

#### 第 1 步：安装 Google 官方 `google-colab-cli` 并登录

```bash
# 推荐用 uv 安装（也可 pip install google-colab-cli）
uv tool install google-colab-cli

# 触发首次 OAuth2 授权登录（只读命令，不分配 VM、不扣算力）
# 按提示在浏览器用你的 Google 账号授权并粘贴授权码即可
colab whoami

# 查看你的 Colab 算力余额与当前实例
colab usage
colab sessions
```

#### 第 2 步：克隆本项目并一键启动

```bash
git clone https://github.com/bailutingyu/colab-ai-studio.git
cd colab-ai-studio
chmod +x studio.sh

# 方式 1：默认蹲守 96GB RTX PRO 6000 (G4)，抢到后自动部署全部 11 合一服务
./studio.sh start

# 方式 2：自动按 G4 -> A100 -> H100 -> L4 顺位抢卡（Pro 用户推荐）
./studio.sh start --any-gpu

# 方式 3：指定某张卡（如 L4 或 A100）并只装核心生图+生视频模块（更快更省盘）
./studio.sh start --gpu L4 --core-only

# 方式 4：后台常驻保活（终端关闭后依然每 6 分钟自动保活 + 同步算力）
./studio.sh start --any-gpu --daemon-keepalive
```

部署完成后，终端会打印出：
- **统一门户公网 HTTPS 地址**（手机/电脑浏览器直接打开）
- **自动生成的登录账号与 16 位随机密码**
- **OpenAI 兼容接口地址与随机 `sk-studio-...` API Key**

![一行命令一键部署输出预览](assets/terminal-oneclick-deploy.png)

#### 常用运维命令

```bash
./studio.sh status        # 查看在线 GPU、剩余 CCU、公网地址、实时显存/内存
./studio.sh free          # 远程一键安全清理云端显存与内存缓存（不打断运行中的任务）
./studio.sh ai-info       # 打印给 Claude Code / Codex / OpenClaw 用的接入地址
./studio.sh sync-drive    # 用超便宜的 CPU 实例把常用大模型提前缓存到 Google Drive
./studio.sh stop          # 一键停机释放 GPU 并确认 0 残留实例（省算力必备！）
```

---

### 路线 B：浏览器零命令行一键部署（最适合新手）

不想装终端工具？直接点上方 **Open in Colab** 徽章打开 `notebooks/Colab_AI_Studio_OneClick.ipynb`：

1. 顶部菜单选择 **代码执行程序 → 更改运行时类型**，选 **GPU**（G4 / A100 / H100 / L4）；
2. 在第 1 格勾选你要的模式（`full_11in1` 完整 11 合一，或 `core_image_video` 轻量核心版）以及是否挂载 Google Drive；
3. 点击 **全部运行（Runtime → Run all）**；
4. 等待完成，点击输出的 `https://xxx.trycloudflare.com` 公网链接，输入屏幕显示的账号和随机密码即可直接开始创作！

---

## 进阶配置（固定域名 / 自定义密码 / Drive 秒启）

### 1. 自定义账号密码与固定公网域名（可选）

复制 `.env.example` 为 `.env`：

```bash
cp .env.example .env
```

在 `.env` 中填入：
- `STUDIO_AUTH_USER` / `STUDIO_AUTH_PASS`：固定登录账密（留空则自动生成随机密码）
- `CLOUDFLARE_TUNNEL_TOKEN` + `CLOUDFLARE_PUBLIC_URL`：绑定你自己的 Cloudflare Zero Trust Named Tunnel 固定域名（如 `https://studio.yourdomain.com`），重启换机地址永不变！
- `HF_TOKEN`：可选 Hugging Face Token，加速模型拉取。

### 2. Google Drive 模型缓存（冷启动提速）

Colab 实例停机后本地磁盘会清空。如果你开通了 Google AI Pro（2TB~5TB 云盘）或 Ultra（20TB~30TB 云盘），推荐先跑一次：

```bash
./studio.sh sync-drive
```

它会用几乎不花钱的 **CPU 实例** 把大模型拉进你的 `Google Drive`，下次启动加 `--with-drive`（或在 Notebook 勾选 `MOUNT_GOOGLE_DRIVE`），脚本会自动优先从 Drive 高速拷贝权重，大幅缩短冷启动等待时间！

### 3. 硬件选型与算力参考

![一图看懂 Google Colab 三档算力选型与防烧算力铁律](assets/colab-tiers-guide.png)

| 账号档位 | 常见每月额度 | 推荐启动方式 | 推荐启用范围 |
| --- | --- | --- | --- |
| **Google AI Ultra** | ~1,000 CCU + 大容量云盘 | `./studio.sh start`（首选 96GB G4） | 全套 **11 合一满血版**（BF16 生图 + H3 视频 + 35B 对话 + 3D 渲染） |
| **Google AI Pro** | ~100–200 CCU | `./studio.sh start --gpu L4 --core-only` 或 `--any-gpu` | 核心 **图像/视频/LLM/TTS/ASR**（按需启用，自动降精度省显存） |
| **Colab Free** | 免费 T4 限时长 | 仅建议测试单模块或学习脚本 | 显存与磁盘受限，不建议全开 11 合一 |

> **省算力铁律**：
> 1. 抢卡阶段探测失败 **0 CCU 消耗**；
> 2. 网页门户右上角可直接开启「**空闲自动停机**」（如 30 分钟无操作自动备份到云盘并释放 GPU）；
> 3. 不用时记得执行 `./studio.sh stop` 并用 `colab sessions` 确认无残留实例。

---

## 让 AI Agent 直接接管你的 11 合一工作站

部署完成后，网关自带完整的 AI 自描述端点：
- `GET /llms.txt`（免密公开能力地图）
- `GET /openapi.json`（OpenAPI 3.1 完整接口定义）
- `GET /studio/api/skill.md`（Agent 操作指南）
- `POST /apps/llm/v1/chat/completions`（标准 OpenAI 兼容接口）

运行 `./studio.sh ai-info` 拿到信息后，直接粘贴给 **Claude Code / Codex / Antigravity / OpenClaw**，即可让 AI 全自动完成「写脚本 → 生图 → 图生视频 → 配音 → 转字幕 → 后期超分」整条多模态流水线。

---

## 安全与隐私说明

- **零硬编码凭证**：仓库不包含任何个人账号、默认固定密钥或私人内网地址；未显式设置密码和 LLM API Key 时，每次部署均使用 `secrets` 模块动态生成高强度随机密钥。
- **全站鉴权保护**：除浏览器取图标资源（`/favicon.*`）和不含敏感信息的 `/llms.txt` 外，所有 WebUI 与 API 路由均受 HTTP Basic Auth 或 Bearer Token 保护。
- **OAuth 凭据不离本机**：`studio_usage_bridge.py` 仅在本地读取 `google-colab-cli` 凭据查询余额并推送数值，绝不向远端 VM 上传 Google Token。

---

## 致谢与开源组件

本项目整合编排了以下优秀开源社区成果（权重与代码版权归各自原作者所有）：
- [google-colab-cli](https://github.com/googlecolab/google-colab-cli) · [ComfyUI](https://github.com/comfyanonymous/ComfyUI) · [llama.cpp](https://github.com/ggml-org/llama.cpp)
- [Qwen-Image-2.1](https://huggingface.co/Comfy-Org/Qwen-Image-2.1) · [MiniMax-H3](https://huggingface.co/Comfy-Org/MiniMax-H3) · [Tela](https://github.com/sfumato-ai/tela)
- [WhisperX](https://github.com/m-bain/whisperX) · [F5-TTS](https://github.com/SWivid/F5-TTS) · [IndexTTS-2](https://huggingface.co/IndexTeam/IndexTTS-2) · [VoxCPM2](https://huggingface.co/openbmb/VoxCPM2) · [Qwen3-TTS](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-Base)
- [ACE-Step 1.5](https://github.com/ace-step/ACE-Step-1.5) · [MMAudio](https://github.com/hkchengrex/MMAudio) · [Demucs](https://github.com/facebookresearch/demucs) · [SeedVR2](https://github.com/numz/ComfyUI-SeedVR2_VideoUpscaler) · [Practical-RIFE](https://github.com/hzwer/Practical-RIFE) · [LatentSync](https://github.com/bytedance/LatentSync) · [Blender](https://www.blender.org/)

## License

MIT License. See [LICENSE](LICENSE) for details.
