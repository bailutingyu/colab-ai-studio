# TTS 克隆工作台

轻量级多引擎声音克隆 WebUI 与 HTTP API，纯 Python 标准库 + 原生前端零框架依赖，支持管理声音库、多引擎进程级显存隔离、长文自动切段拼接、多人对话合成与 ASR 成品回检。

## 核心特性

- **多引擎自由切换**：支持 F5-TTS（超实时批量）、IndexTTS-2（免转写/情感可控）、VoxCPM2（48kHz 音质）、Qwen3-TTS（风格迁移）与 VibeVoice / MOSS-TTSD（多人对话）。
- **进程级显存管理**：每个引擎以独立 worker 子进程运行，卸载即退出进程彻底归零显存；切换高显存引擎时自动释放空闲引擎。
- **声音库与长稿流水线**：导入音频自动转 16-bit 单声道 WAV 并支持 ASR 转写；支持长文切段预览、批量队列生成与自动拼接。
- **断线任务恢复**：算力侧任务结果自动落盘，短时断连后自动认领恢复。

## 运行方式

在 **Colab AI Studio** 中，本工作台由 `scripts/studio_tts_setup.py` 自动部署到云端并挂载在统一门户的 `/apps/tts/` 路由下，无需手动配置。

如需本地独立调试控制台：

```bash
python3 run.py   # 默认仅监听 http://127.0.0.1:8323
```

## 目录结构

```text
tts-webui/
├── run.py              # 控制台启动入口
├── server.py           # 本地 HTTP API、任务队列、声音与成果管理
├── bridge.py           # 算力网关客户端与连接管理
├── cli.py              # 命令行客户端
├── textnorm.py         # 中文数字/年份/符号文本预处理
├── config.json         # 默认配置与各引擎参数上限
├── web/                # 无框架前端页面与本地字体
└── windows/            # 算力侧网关 gateway.py 与各引擎 worker
```

## 安全说明

- 控制台（`bind`）、网关（`windows.gateway_host`）与所有引擎 worker 默认均仅监听 `127.0.0.1` 回环地址。
- `outputs/`、`voices/`、`logs/` 为运行时数据目录，已由 `.gitignore` 排除，不会提交到版本库。
