# AGENTS.md —— TTS 克隆工作台 · 操作手册

本工作台将多套开源声音克隆引擎统一到一套轻量 WebUI 与 HTTP API 中，支持声音库管理、引擎独立进程显存隔离、长文分段合成、多人对话合成与 ASR 回检。

## 一、架构说明

- **控制台（`server.py`，默认 `127.0.0.1:8323`）**：纯 Python 标准库提供 WebUI、任务队列、声音库与成果库管理。
- **算力网关（`windows/gateway.py`，默认 `127.0.0.1:8321`）**：按需拉起/关闭独立引擎 worker 进程（`8331–8337`，始终仅监听 `127.0.0.1`），卸载即销毁进程、彻底释放显存。
- **数据目录**：`voices/<id>/`（参考音频 `ref.wav` + `meta.json`）、`outputs/<task_id>/`（成果 `out.wav` + `task.json`）。写入统一走 HTTP API，避免破坏内存队列状态。

## 二、CLI 与 HTTP API 速查

```bash
python3 cli.py state                          # 查看连接、GPU、引擎状态、声音库与任务
python3 cli.py gen -e f5 -v <voice_id> -t "你好"
python3 cli.py plan -e f5 -f script.txt --seg 300
python3 cli.py batch -e f5 -v <voice_id> -f script.txt --project "demo" --merge
python3 cli.py dialog -c 角色A=v1 角色B=v2 -f dialog.txt -e vibevoice
python3 cli.py load voxcpm / unload qwen
```

核心 HTTP 接口：
- `GET /api/state`：全量状态（带 ETag）
- `POST /api/generate` / `POST /api/generate_batch` / `POST /api/generate_dialog` / `POST /api/merge`
- `POST /api/engines/<id>/load` | `/unload`：按需加载或彻底卸载释放显存
- `POST /api/voices/from_path` / `POST /api/voices/<id>/asr` / `POST /api/tasks/<id>/asr`

## 三、引擎选型与硬约束

| 引擎 | 推荐场景 | 参考时长限制 | 是否需参考文本 |
| --- | --- | --- | --- |
| **F5-TTS** | 批量生产 / 极速超实时（24kHz） | ≤ 12s（推荐 5–10s） | 需要 |
| **IndexTTS-2** | 最稳省心 / 情感可控（22kHz） | 3–30s | 免参考文本 |
| **VoxCPM2** | 48kHz 高保真音质上限 | 5–15s | 需要 |
| **Qwen3-TTS 1.7B** | 风格迁移最像本人（24kHz） | 5–10s | 需要 |
| **VibeVoice-1.5B** | 1–4 人轻量对话（24kHz） | 10–30s | 免参考文本 |
| **MOSS-TTSD** | 多人自然对话（需 ~23GB VRAM） | ≤ 10s | 需要 |

## 四、显存与安全约定

- 所有引擎 worker 仅绑定 `127.0.0.1`；网关默认仅绑定 `127.0.0.1`。如确需跨机局域网访问，必须同时配置非空 `allow_from` IP 白名单与系统防火墙。
- 在 Colab AI Studio 云端环境中，由 `scripts/studio_tts_setup.py` 自动配置回环端口并接入统一门户 `/apps/tts/`（受网关 Basic Auth 保护）。
