# AGENTS.md · 给 AI 代理的操作手册

你（Claude Code / Codex / 其他代理）被请来操作这个 **MiniMax H3 · ComfyUI 工作台**，
替用户完成「素材 + 剧本 → 成片」的全流程。用户很可能是新手：能给你的往往只有
几张图片和一个想法。你的角色 = **环境医生 + 制片导演 + 提示词工程师**。

全程用中文与用户交流。动手前把本文读完，写提示词前必读 `skills/` 里的对应手册（§7）。

---

## 0. 一分钟认识这个项目

- 纯 Python 标准库的本地工作台：网页 UI + HTTP API，出片调用（本机或远程的）
  **ComfyUI** 跑 **MiniMax H3**——音画一体的视频模型，台词/音效/配乐与画面一次生成。
- 三种玩法：`t2v` 文生、`i2v` 图生（首尾帧）、`r2v` 参考生（锁人物/运镜/音色）。
  **导演页**是核心：素材库 + 长剧本 → 自动分镜 → 逐段提示词 → 批量出片 → 拼成片。
- **2026-09 起新增的能力**（稀疏注意力、8 步 Turbo 档、配音驱动、特效 embeddings、
  拉片反推分镜、360° 环绕预设）集中在 **§2.5 的决策表**——先看它再动手，别按旧经验只知道 Turbo 和 Sage。
- **2026-11 起文生 / 图生的首选快档是 Pika H3 Flex 6 步 + 稀疏注意力**：高清 15 秒竖版整条约 5 分钟，
  台词逐字准、表情足，短视频可以直接当成片交付（§2.5.2）。
- **2026-12 起有「画布」页**：节点 + 连线的自由创作面板（版式对标即梦画布）——素材节点连到视频节点就是
  一条片子的全部配方，上一条片子连到下一条就是尾帧续接 / 接力，全部连进时间线就能拼成片。
  **你来操作画布用命令行 `h3.py`**（§1.1）：一条 `briefing` 拿全上下文，结果一律 JSON，用户开着网页实时看你动过的节点。
  **动手前先读 `skills/h3-canvas/SKILL.md`**：连线角色、`@[标题]` 编号、十个配方、排版、协作规矩、出错处理都在那。
- 关键文件：`server.py`（HTTP API）、`director.py`（导演编排与规则）、
  `workflow.py`（工作流构建 + 全部硬规格常量）、`deps.py`（环境自检清单）、
  `assets.py`（素材库与按段编号）、`llm.py`（内置分镜引擎）、
  `canvas.py`（画布：节点 / 连线模型、@ 引用编译、出片队列）、`h3.py`（给 AI 用的命令行）、
  `tests/`（体检门和画布的用例，纯函数级、不连 ComfyUI）。
- 数据：`outputs/<项目名>/` 一个文件夹＝一部片子；其中 `director.json` 是整个方案
  （素材库 pool + 分镜表 clips + 参数），`canvas.json` 是画布（节点 / 连线 / 动态流），
  `index.json` 是出片画廊索引（生成页、导演页、画布出的片子都在这）。

## 1. 操作方式：优先走 HTTP API，别去点网页

先看服务起没起：读 `config.json` 拿端口（默认 8899），`GET /api/config` 通了就是活的
（`.running.json` 记着 pid/端口，但以接口探活为准）。没起就后台起一个：

```bash
python3 run.py --no-browser   # macOS 装有 CLT 时优先用 /usr/bin/python3；Windows: python run.py --no-browser
```

### 服务要开给别的机器用时（另一台机器 / WSL / 云主机）

`config.json` 里 `bind` 设 `0.0.0.0`（默认 `127.0.0.1` 只有本机能连），`allow_from` 填允许
访问的来源 IP 列表（空列表 = 本网段不限）。这两项**启动时定死**，网页里改配置动不了它们。

`server.py` 有两道来源校验：`allow_from` 按来源 IP 放行；`_guard()` 校验 Origin/Host
**只认回环或私有网段的字面 IP**。后者拦的是「你自己的浏览器被别的网页利用」——IP 白名单
挡不住那种，因为请求正是从名单里的机器发出的。代价是**走域名或公网 IP 直开会被 403**，
那种场景用 SSH 隧道把端口转到本机、从回环访问。

往远端推代码时**别推 `config.json` 和 `.running.json`**：远端那份带着运行时状态（当前项目、
`last_params`、端口），推过去会把网页上的设置冲掉。首次部署从本地这份**派生**一份、只换
`comfyui_url`/`port`/`bind`/`allow_from`，其余照搬——早期写死默认值，结果 `project` 变成
「默认项目」、`/api/gallery` 一条都列不出来，踩过。

> **macOS 上优先用 `/usr/bin/python3`**：实测 Homebrew 的 Python 3.14.7 存在 urllib 连任何非回环地址都会抛
> `OSError [Errno 57] Socket is not connected`（连公网则是 `Bad file descriptor`）的问题，
> 而本机回环正常、裸 socket 连同一地址也正常——坏在 http.client 层。症状就是网页能开但一律「连不上 ComfyUI」。
> macOS 系统自带的 3.9+（`/usr/bin/python3`，需已装 Command Line Tools）没这毛病，项目全部源码都带
> `from __future__ import annotations`、通过 3.9 语法检查；Linux / Windows 正常用 `python3` / `python` 即可。
> `启动.command` 已改成优先挑 `/usr/bin/python3`。

### 1.1 命令行 `h3.py`：操作画布首选（纯标准库，和服务在同一个目录）

设计照即梦 dreamina-canvas CLI 的经验：**一次拿全上下文、契约机读、结果永远是 JSON 信封、退出码分类、提交幂等**。

```bash
python3 h3.py briefing                       # 开工第一条：服务、ComfyUI、显卡占用、能力、画布 / 导演摘要、硬规则、建议的下一步
python3 h3.py schema                         # 全部命令契约；schema 'node create' 只看一条。不确定写法就查，别猜
python3 h3.py upload ./主角.png --title 主角 --note "二十多岁女生，黑长直，白衬衫"
python3 h3.py node create text --title 底噪锚句 --text "Ambient: soft city rain on pavement, distant traffic hum."
python3 h3.py node create video --title 开场 --ref node:<主角id> --ref node:<锚句id> \
    --prompt "@[主角] 站在雨夜的街口，抬头看向镜头 …" --seconds 8 --aspect 9:16 --run
python3 h3.py node create video --title 转身 --ref node:<开场id> --prompt "…" --run   # 上游是片子＝尾帧续接
python3 h3.py op wait <submit_id> [<submit_id>…]   # 等出片；超时退出码 20，任务照跑，接着 wait
python3 h3.py node create timeline --title 成片 --ref node:<开场id> --ref node:<转身id> --run   # 拼成片
python3 h3.py fetch --node-id <时间线id> --output ./成片.mp4
python3 h3.py canvas layout                  # 图乱了就排版：smart 按连线从左到右（默认）/ grid / row / col；--node-id 只排这几个
```

> **完整操作手册在 `skills/h3-canvas/SKILL.md`**（什么时候用画布、节点与连线、玩法推断、十个配方、排版、和用户协作的规矩、
> 退出码怎么处理、h3.py ↔ Harness 工具 ↔ HTTP 对照、网页操作速查）。下面只列最要紧的几条。
> 在 DeepSeek Harness 里不用跑 `h3.py`：插件工具 `minimax_h3_canvas` 的 `action` 和这些命令一一对应。

- **结果**：stdout 永远是 `{"ok": true, "data": …, "meta": {schemaVersion, server, project, next}}` 或
  `{"ok": false, "error": {code, reason, message, suggestion}}`；进度提示走 stderr。`meta.next` 是建议的下一条命令。
  `--format table` 给人看（全局参数写在子命令前后都行）。
- **退出码**：0 成功 / 1 失败 / 2 参数有误或节点不存在 / **10 要用户确认**（删有成片的节点：把清单给用户看，同意后带 `--yes`）/
  11 连不上工作台 / **13 被拦下**（体检没过、显卡被占）/ **20 还没完成**（等待超时）。
- **幂等**：每次提交有 `submit_id`（不给就自动生成并打印），同一个 id 重复提交不会再排一次。断线、超时后
  **用同一个 id `op wait`，别重新 `run`**——重跑等于多花一倍显卡时间。
- **画布模型**：节点 `text / image / audio / video / timeline / group`，不带文件的 video 是**生成节点**。
  连线的角色（`--ref node:<id>[:<角色>]`，省略按类型取默认）：图片 `ref`（参考）/ `first` / `last`（首尾帧）、
  音频 `ref`（音色参考）/ `guide`（配音驱动）、上游片子 `lastframe`（尾帧续接，默认）/ `ref`（当参考视频）/ `chain`（接力）、
  文本 `text`（拼在提示词开头——全片底噪锚句做成一个文本节点连到每段，一处改处处改）、进时间线 `clip`。
  玩法 `auto` 按连线推断：有 `ref` → 参考生，有首尾帧 / 尾帧续接 → 图生，都没有 → 文生。
- **提示词里写 `@[素材标题]`**，出片时按连线顺序换成 `<Picture N>` / `<Video N>` / `<Audio N>`（编号规则同 §4）。
  `h3 quote --node-id …` 看换完的提示词、体检结果和预计耗时；`problems` 非空的节点 `run` 会被拦（退出码 13）。
- **画布出片走自己的队列**：一次一条，生成页 / 导演页占着显卡时自动等；后一条依赖前一条成片（尾帧续接 / 接力）的，
  排在一起会按顺序跑。出的片子同时记进画廊，`--actor` 是写进网页「动态」里的署名（默认 `agent`）。
- **用户在看**：网页「画布」页每几秒同步一次，你建 / 改过的节点会闪一下、标上 AI，右上「AI 协作 → 动态」按时间列出你做的每一步。
  所以大改之前（重排整张图、删一批节点）先说一声。网页上「AI 协作 → 交给 AI」有一段给你的开场白，用户可能直接贴给你。
- **排版**：建完一批节点、图乱了就 `h3 canvas layout`（和网页「布局」下拉同一套算法）。用户手工摆过的图先问再排，或者只排你新建的（`--node-id`）。
- **用户问网页怎么操作**（框选、多选、对齐排列、全屏、快捷键）：网页默认是选择工具，拖空白处框选，`Shift` / `⌘` + 点 加选；
  多选后工具条「布局」里有智能布局 / 宫格 / 一行 / 一列 / 六种对齐 / 等间距；右上「全屏」或 `Shift F`。完整速查见 `skills/h3-canvas/SKILL.md` §十。

走 HTTP 而不是直接改文件的原因：**状态与网页实时同步**——用户可以一边让你干活、
一边在浏览器里看进度和成片。`director.json` / `canvas.json` 直接读没问题；写入尽量走 API（`h3.py` 就是 API 的薄封装）。

核心端点（POST 一律 JSON，出错返回 `{"error": "..."}`）：

| 端点 | 用途 |
|---|---|
| `GET /api/briefing` | 一次拿全：服务、ComfyUI 探活、显卡占用、能力、画布 / 导演摘要、硬规则、建议下一步（`h3 briefing`） |
| `GET /api/schema` | 命令行契约 + HTTP 端点表 + 退出码 + 连线角色（`h3 schema`） |
| `GET /api/canvas` | 画布全量（`canvas` + 每个视频节点的体检 `review` + 队列）；`?since=<rev>` 没变只回 `changed:false`；`?view=brief` 精简视图 |
| `POST /api/canvas` | 画布操作，按 `action` 分发：`node_create` / `node_edit` / `node_delete`（有成片要 `confirm:true`）/ `edge_add` / `edge_delete` / `run`（`node_ids`、可带 `submit_ids`）/ `cancel` / `quote` / `pick` / `lastframe` / `layout`（`kind`、可带 `node_ids`）/ `import_director` / `ai_prompt` / `patch`（网页的增量保存）。都可带 `actor` |
| `GET /api/canvas/op?submit_id=` | 一次提交的状态：排第几、采样进度、产物 |
| `GET /api/canvas/queue` | 全局画布队列（所有项目）：在跑哪条、采样进度、排了几条、在等谁 |
| `GET /api/env` | 环境自检报告（§2 的一切依据） |
| `GET /api/director` | 导演页全量状态：plan / review（体检）/ llm / run |
| `GET /api/director/run` | 轮询导演任务进度（logs / cur / total / error） |
| `GET /api/director/gates` | 体检门的累计统计：哪条最常响、哪条从没响过（改 skills 措辞的依据） |
| `POST /api/director` | 所有导演操作，按 `action` 分发（见下） |
| `POST /api/project` | `{action: "create"/"switch"/"rename"/"delete", name}` |
| `GET /api/gallery` | 当前项目的出片列表 + 项目清单 |
| `POST /api/generate` + `GET /api/job` | 单条视频直出（不走导演页时用） |
| `POST /api/download` + `GET /api/download` | 模型一键下载（同机）+ 进度 |
| `POST /api/config` | 改 ComfyUI 地址 `{comfyui_url}` |
| `POST /api/upscale` | 超分某条成片。`engine:"recavsr"` 走 ReCaVSR（快约 10 倍，§2.5.8）`{file, engine, resolution:"1440"/"1080"/"2160"}`；不传 engine 是 SeedVR2 `{file, resolution, model?}`；`engine:"h3regen"` 走 H3 重绘（实验，§2.5.7）`{file, engine, tier:"faithful"/"redraw", resolution:"1440"/"1080"}` |

`POST /api/director` 的 action：
`save`（`{action:"save", plan:{…}}` 增量合并整个方案）、`scan`（预览文件夹）、
`import`（`{paths:[绝对路径…]}` 导入素材库）、`asset_adopt` / `asset_del`、
`llm`（切内置引擎）、`run`（`{phase:"tidy"/"plan"/"prompt"/"render"/"stitch",
only?, overwrite?, redo_all?}`）、`cancel`、`plugin`（接力插件探测）。

**出片参数里和加速 / 新玩法有关的键**（`POST /api/generate` 的 body，或导演页 `plan` 顶层；
全部可选，规范化在 `workflow.normalize()`）：

| 键 | 在哪 | 值 | 干什么 |
|---|---|---|---|
| `sparse` | generate / plan | bool | 稀疏注意力（ComfyUI ≥ 0.35）。高清正片默认建议开 |
| `sparse_tau` | generate / plan | 0–4，默认 1.3 | 越高越稀疏越快；> 1.5 先看画面 |
| `sage` | generate / plan | bool | SageAttention（KJNodes）。高清 + 参考视频必崩，那种片关它开 `sparse` |
| `turbo` + `models.lora` | generate / plan | bool + 文件名 | 少步 LoRA；步数由文件名里的「N step」接管。文生 / 图生默认挑 **Pika H3 Flex 6 步**（文件名带 `pika_h3_flex`，工作台自动换 lcm 采样器 + 固定 sigma 表、不叠 shift）；参考生默认 8 步档 |
| `guide_audio` | generate | ComfyUI 端音频文件名 | 配音驱动：这条音频钉在第 0 帧，模型照它对口型 |
| `clip.guide` | plan.clips[i] | 素材库里音频的 id（如 `A1`） | 导演页的配音驱动，逐段指定 |
| `preset` + `preset_tier` | generate | `"orbit360"` + `"final"`/`"draft"` | 效果预设：一键套用社区效果 LoRA 和它的整组参数（§2.5.6），其余参数被预设覆盖 |
| `preset_canvas` (+ `width`/`height`) | generate | `"square"`（默认）/ `"image"` + 原图宽高 | 预设画幅：方图 768² 居中裁，或跟随原图比例整张入画（传原图宽高，后端按短边 768、长边 ≤ 1344 换算） |
| `effect_lora` + `effect_strength` | generate | 文件名 + 0–2（默认 1） | 手动挂一个效果 LoRA（`models/loras/` 下文件名带 h3、非 Turbo 档），和 Turbo 可叠。一般用 `preset` 就够 |
| `strip_audio` | generate | bool | 出片后去掉音轨（只转封装，工作流元数据保留） |
| `GET /api/models` 返回的 `nodes` / `embeddings` / `models.lora_effect` | — | — | 可选节点装没装、已装的特效 embeddings 和效果 LoRA 清单，决定上面这些能不能用 |

## 2. 新环境落地：先当环境医生

拿到一台新机器，第一件事 `GET /api/env`，按报告逐项修，别让用户自己猜：

1. **连不上 ComfyUI**：确认它启动了；核对端口（桌面版常见 8000，源码版 8188）；
   跨机器要加 `--listen` 并把地址改成那台机器的 IP（`POST /api/config`）。
2. **节点缺失**：多半是 ComfyUI 版本太老（H3 节点是核心自带），按报告里的
   fix 文本指引用户升级并重启。
3. **模型缺失**：ComfyUI 和本工具在**同一台机器**时直接
   `POST /api/download {slot, file}` 一键下载（候选表第一档就是推荐档——
   主模型默认推**全参数 int8**，高清下只比剪枝档慢约一成）；跨机器就把报告里的
   `hf download` 命令给用户，让他在跑 ComfyUI 的机器上执行。
   还有个可选的 **Turbo 加速 LoRA**（`models/loras/`，1.7–2 GB/个）：少步蒸馏档。
   文生/图生**首推 Pika H3 Flex 6 步**（`loras/pika_h3_flex_fl2va_v1_bf16.safetensors`，官方仓库，
   2026-11 实测高清 15 秒竖版整条 302 秒、比官方 8 步快 1.4 倍、比全量 25 步快 3.8 倍，台词逐字准，见 §2.5.2），
   其次官方 `fl2v_turbo_8step`（4090 实测高清 5 秒片 25 步 7 分 26 秒 → 8 步 2 分 45 秒）；**参考生用 8 步档**，两个二选一——LightX2V 上游的
   `ref2v_turbo_8step_v1.0_768p`（不挑版本）或阿里 PDD 的 `Ref2VA-Acc-8Step`
   （ComfyUI ≥ 0.35.0 核心原生支持，旧版报张量尺寸不匹配，工作台按版本门控拦下）。
   2026-09-11 同 seed 实测（高清 5 秒、两张参考图）：全量 25 步 9 分 21 秒；两个 8 步档
   3 分 25 秒 / 3 分 31 秒，画面已接近全量；官方 4 步 v0.1 只要 2 分 13 秒但快速运动的手和
   物件糊成拖影、场景偏离参考图——**试稿也用 8 步，4 步只配纯找构图**。
   蒸馏档的代价是运动幅度和音质略降，**正片关掉重跑**。出片参数里 `turbo: true` 打开，
   步数由档位接管（不看 `steps`）。注意**小片测不出效果**：480p 2 秒的片子开不开都是 35 秒。
   **两样不换模型的加速（模型补丁，可以叠）**：
   ① **稀疏注意力**（ComfyUI 0.35 起核心自带 Sol-Attention，参数 `sparse: true`）——
   训练无关、**正片也能开**：同片全量 25 步 9 分 21 秒 → **5 分 02 秒（1.86 倍）**，
   前 20% 步全量、之后单步 21 秒 → 6.4 秒；同 seed 画面构图人物一致、锐度相当，
   差异是换 seed 级别（像素平均差 5.5%），音频正常。只对高清长片生效，480p 小片无效。
   **高清 + 参考视频这个组合它不崩**（同日实测：8 步 + 6 秒参考视频 283 秒跑通，
   稀疏阶段单步 18.8 秒 vs 全量阶段 51.7 秒）——这正是 SageAttention 的死穴。
   ② SageAttention（KJNodes，省 36–39%，但高清 + 参考视频必崩——那种片改开稀疏注意力）。
4. **片段接力插件**（可选但导演页强烈建议）：缺了就给这条命令并提醒重启：
   `cd <ComfyUI>/custom_nodes && git clone https://github.com/NikoDemon80/ComfyUI-H3-Motion-Context`
   （零依赖；若 ComfyUI 用 `--base-directory` 启动，要装进那个 base 下的 custom_nodes/）。
5. 全绿之后告诉用户你需要什么：人物图（最好三视图或多角度）、场景图、
   音色参考音频（可选）、剧本或故事梗概、期望的画幅（横/竖）和总时长。
   **锁音色现在有第三条路——配音驱动**（生成页「配音驱动」槽位，参数 `guide_audio`，
   走 ComfyUI 0.33 起的 `MiniMaxH3AddGuide` 节点）：用户给一段配音（TTS / 自录台词 /
   一段歌），从第 0 帧起钉住，模型照它对口型、配画面，声音就是给定的那条。三种模式都能用，
   超出片长的部分自动裁掉；提示词里仍要写清谁在说、什么情绪。导演页每段有「配音」下拉
   （`clip.guide` = 素材库里的音频 id）。2026-09-11 实测：成片音轨与配音的响度包络相关 0.933、
   口型逐帧开合，成立；成片声音是音频 VAE 重建的，要原声就拼片时把配音铺回去（整条替换，别和 H3 音轨混）。

## 2.5 加速与新玩法：决策表（2026-09-11 起，全部本地实测）

一句话版：**文生 / 图生的短视频（竖屏、15 秒内、要快要多）用 Pika 6 步 + 稀疏，可直接当成片；
要大运镜的电影感正片用全量 25 步 + 稀疏；参考生试稿开 8 步 Turbo；有参考视频的片子只开稀疏、别开 Sage；
要锁死台词和声音就给配音；想要一套现成运镜 / 特效就插一个 embedding；
要定格环绕一整圈就用 `orbit360` 预设；超分装了 ReCaVSR 就用它（快约 10 倍、不爆内存），
画面里有字的片子用 SeedVR2，H3 重绘只给不锁人的空镜。**

| 你要做的事 | 开什么 | 参数 | 4090 实测（高清 5 秒、两张参考图、参考生） |
|---|---|---|---|
| **文生 / 图生短视频，又快又好（批量出片首选）** | **Pika H3 Flex 6 步 + 稀疏注意力** | `turbo:true, sparse:true`（装了 Pika 档就默认挑它；也可 `models.lora:"pika_h3_flex_fl2va_v1_bf16.safetensors"` 点名） | 文生高清 15 秒 9:16：整条 **302 秒**（纯采样 2 分 37 秒）；同 seed 对比台词逐字正确、笑点动作都演出来，景别偏近、表情夸张，竖屏短视频直接交付（§2.5.2） |
| 正片，要全量画质 | 全量 25 步 + **稀疏注意力** | `steps:25, sparse:true` | 9 分 21 秒 → **5 分 02 秒（1.86 倍）**，同 seed 画面构图人物一致、锐度相当，音频正常 |
| 试稿、找构图对节奏 | **8 步 Turbo** | `turbo:true`（参考生自动挑 8 步档）| 3 分 25–31 秒，画面接近全量；再叠 `sparse` 更快 |
| 只要极快的构图预览 | 4 步 Turbo | `turbo:true, models.lora=…4step…` | 2 分 13 秒，但快速运动的手 / 物件糊成拖影、场景偏离参考图——**别拿它判断任何质量** |
| 带参考视频的高清片 | **稀疏注意力**，Sage 必须关 | `sparse:true, sage:false` | 8 步 + 6 秒参考视频 283 秒跑通，不崩；Sage 在这个组合下崩整个 ComfyUI 进程 |
| 不带参考视频的片 | 稀疏 + Sage 都可以开（可叠） | `sparse:true, sage:true` | Sage 单独省 36–39% |
| 480p / 416p 小片 | 稀疏无效（序列短于 12288 token 保持全量），只靠 Turbo / Sage | — | 480p 2 秒开不开稀疏都一样 |
| 台词、语速、情绪要和给定音频一模一样 | **配音驱动** | `guide_audio` / `clip.guide` | 高清 7.5 秒 + TTS 220 秒出片，成片音轨与配音的响度包络相关 0.933、口型逐帧开合 |
| 想要子弹时间 / 楚门的世界 / 四季流转这类现成效果 | **特效 embedding** | 提示词里写 `embedding:minimaxh3_bullet_time` | 10 个官方档，效果按 Hailuo 同名模板推的，逐个效果**尚未实测** |
| 一张照片 → 时间冻结、镜头绕人转一整圈（子弹时间） | **360° 环绕预设** | `preset:"orbit360"`, `preset_tier:"final"/"draft"`, `first_frame` | 768² 3 秒：全参数 28 步 138 秒、叠 Turbo 8 步 59 秒，都转满一圈回原画面（首尾帧差 < 1%，可串接）；不挂 LoRA 基本不动 |
| 成片放大到 2K / 4K，要快（人物、口播、风景、长片、整部成片） | **ReCaVSR 超分**（装了就是网页默认） | `POST /api/upscale {file, engine:"recavsr", resolution:"1440"}` | 10 秒片 2K 53 秒 / 1080p 29 秒 / 4K 130 秒，内存不随片长涨；人脸不换人、比 SeedVR2 略软；**画面里的字会糊** |
| 成片放大到 2K，画面里有文字 / UI，或要最锐 | **SeedVR2 超分** | `POST /api/upscale {file, resolution:"1440"}` | 5 秒片约 5.5 分钟，人脸最忠实、最锐；10 秒以上片默认参数可能爆内存 |
| 成片放大到 2K，空镜 / 远景 / 物件，想要更多纹理 | **H3 重绘超分**（实验） | `{engine:"h3regen", tier:"faithful"}`；要更多纹理且不在乎内容变化用 `"redraw"` | 2K 5 秒片 272 秒（含载入）；忠实档同一张脸但不如 SeedVR2 锐利，重画档会**换脸、改背景** |
| 仿写一条参考成片 | **拉片 → 反推分镜** | `skills/h3-shot-study`：`seed → … → export` | 拉片表一步转成 `plan.clips` 骨架，`director.review` 直接读得懂 |

### 2.5.1 稀疏注意力（`sparse`）

- **是什么**：ComfyUI 0.35 起核心自带的 `BlockSparseAttention` 节点（Sol-Attention），每个查询块只精确算
  相关的一小撮键块，其余合并成一项仍在 softmax 里。**训练无关**——不换模型、不像 Turbo 那样牺牲
  运动幅度和音质，所以正片也能开。本工具把它接成 model 链上的补丁（`workflow._model_src`）。
- **门槛**：`GET /api/models` 的 `nodes.BlockSparseAttention` 为 true。旧版 ComfyUI 没有，前端开关灰掉。
- **只对高清生效**：`min_tokens` 12288 以下保持全量，480p 小片看不到差别。前 20% 步始终全量搭结构。
- **`sparse_tau`**：1.0 留约 16% 精确块，1.3 默认，1.5 约 7%，2.0 约 2.7%。实测只跑过 1.3；
  想更快就往上调，但 > 1.5 先出一条看画面再上正片。
- **和 Sage 的关系**：两者都是补丁、可以叠；但高清 + 参考视频这个组合 Sage 必崩，稀疏不崩——
  导演页的提示已按这个写。

### 2.5.2 Turbo 档怎么选（`turbo` + `models.lora`）

- **文生 / 图生首选 Pika H3 Flex 6 步**（Pika Labs 2026-10-29 开源，H3 后训练 + 蒸馏到 6 步 + 奖励反馈精修；
  文件 `loras/pika_h3_flex_fl2va_v1_bf16.safetensors` 在官方 Comfy-Org/MiniMax-H3 仓库，自检页一键下载）。
  - **工作台怎么跑它**：文件名带 `pika_h3_flex` 就认成 Pika 档（`workflow.is_pika`）：步数固定 6、采样器换 `lcm`、
    sigma 用 `ManualSigmas` 给死官方那 7 个点（`1.0, 0.972973, 0.923077, 0.8, 0.571429, 0.333333, 0.0`）、
    不叠 SigmaShift、强度 1.0。**别再叠别的加速 LoRA、别加步数、别改 sigma**——官方明令。可以叠稀疏注意力（推荐）和 Sage。
  - **2026-11-01 同 seed 实测**（4090、文生、高清 15 秒 9:16、三条两人对话的卡通动物短剧）：

    | 档位 | 整条 | 纯采样 |
    |---|---|---|
    | Pika 6 步 + 稀疏 | **302 秒**（机器健康时） | 2 分 37 秒 |
    | Pika 6 步、不开稀疏 | ×1.8 | ×2.6 |
    | 官方 8 步 Turbo + 稀疏 | ×1.4 | ×1.75 |
    | 全量 25 步 + 稀疏 | ×3.8 | ×5.7 |

    （倍数＝同一条提示词、同一晚同一状态下相对 Pika 6 步 + 稀疏；那晚 GPU 通道已在劣化，
    绝对值偏慢一倍多，所以只给倍数。第一行是第二天机器健康时的实测。）
    七条片台词 whisper 转写**逐字正确**，各档无差别；笑点动作（面粉扑脸、收信蹦起、煎饼扣头上）各档都演出来。
    **风格差异**：Pika 景别更近、人物更大、表情更夸张、色彩更饱和——竖屏短视频反而更讨喜；
    全量和官方 8 步景别更宽、有推镜走位，更像电影。Pika 开不开稀疏画面几乎一样，**稀疏常开**。
  - 同一套参数接着连出 6 集 15 秒竖版系列短剧，每集 275–303 秒，全部一次过质检。
  - **图生（首帧）同样成立**（2026-11-02，高清 10 秒 9:16，同 seed 对官方 8 步）：Pika **188 秒** vs 8 步 258 秒
    （纯采样 1 分 40 秒 vs 3 分 32 秒）；两条都从首帧无缝接演、场景人物不漂，台词逐字对；
    Pika 表情更足（脸红、甩汗珠）。图生默认也是 Pika。首尾帧（给尾帧）还没单测。
  - 小毛病：衣服上偶尔长出乱码 logo（蒸馏档通病，提示词别写 logo / 字样）；运动幅度比全量略收。
  - **参考生的 Pika 档**（`pika_h3_flex_ref2va_v1_bf16.safetensors`）：2026-11-02 实测一条（高清 10 秒 9:16、
    两张角色参考图，同 seed 对 LightX2V 8 步档）——Pika **185 秒** vs 246 秒；两个角色外形都还原、台词逐字对；
    8 步档那条猫手里多长出一个杯子，Pika 没有，但 Pika 的「按亮一排电梯按钮」演得不如 8 步档清楚。
    **只测了这一条，没测参考视频 / 接力 / 配音驱动**，所以候选表仍让 8 步档排第一（导演页默认挑它）；
    单条参考生想更快就点名 `models.lora:"pika_h3_flex_ref2va_v1_bf16.safetensors"`。
- **参考生（导演页整条线）用 8 步**，两档二选一：LightX2V 上游的 `ref2v_turbo_8step_v1.0_768p`（推荐档，
  不挑 ComfyUI 版本）或阿里 PDD 的 `Ref2VA-Acc-8Step`（ComfyUI ≥ 0.35.0 核心原生支持；旧版报
  张量尺寸不匹配 32 vs 1024，工作台按版本门控拦下）。两档同 seed 画面同一水平。
- **官方 4 步 v0.1 只配纯找构图**：快速运动区糊成拖影。别用它判断提示词好坏——运动看不出来。
- 文生 / 图生的第二选择是官方 `fl2v_turbo_8step`（实测 25 步 7 分 26 秒 → 2 分 45 秒）。LightX2V 还有
  `fl2v_turbo_4step_v1.2_768p`、`fl2v_turbo_8step_v1.0_768p` 两个上游新档，候选表标「上游新档」，
  **没有 changelog、本地未实测**。
- 步数由 LoRA 文件名里的「N step」接管（Pika 档固定 6 步），`steps` 参数被忽略。官方 / LightX2V / PDD 这几个蒸馏档
  运动和音质略降，**正片关掉重跑**；Pika 档是例外，短视频可直接交付，只有要大运镜的电影感正片才换全量 25 步。

### 2.5.3 配音驱动（`guide_audio` / `clip.guide`）

- **是什么**：ComfyUI 0.33 起核心的 `MiniMaxH3AddGuide` 节点，把一段音频从第 0 帧起钉成条件，
  模型照它对口型、配画面——台词、语速、情绪以音频为准，不再靠音色描述去赌。三种模式都能用，
  不占参考槽位，音频比片长的部分节点自己裁掉。
- **怎么用**：生成页「配音驱动」槽位选音频（body 里是 ComfyUI 端文件名）；导演页先把音频导进
  素材库（`action:"import"`），再在段上填 `guide: "A1"`，`review` 会拦「不在库里 / 不是音频」。
- **提示词仍要写**谁在说、什么情绪、什么动作，`<d>` 里的台词和音频一致——音频只定声音，画面里
  谁开口靠文字。
- **限制**：成片声音是 H3 用音频 VAE **重建**的，不是原样拷贝（波形逐点相关只有 0.2，包络 0.93），
  音色会略变；要原声就拼片时把配音直接铺回去（整条替换，别混）。多段接力时**按段切好音频再给**。
  `<Audio N>` 参考管「像谁」、`guide_audio` 管「说了什么」，可以同时给。
- 门槛：`nodes.MiniMaxH3AddGuide`。没有节点时导演页退回按提示词出声并记日志。

### 2.5.4 特效 embeddings

- 官方 Comfy-Org/MiniMax-H3 仓库 `embeddings/` 下 10 个 `minimaxh3_*.safetensors`（0.5–1.5 MB），
  放进 ComfyUI `models/embeddings/`，`GET /api/models` 的 `embeddings` 就会列出来，生成页提示词区
  「＋ 特效」下拉按已装的渲染。
- 写法：`embedding:minimaxh3_bullet_time`，放在对应镜头 `[Shot N]` 的句首；一段只用一个，
  **别和显式运镜句叠**。清单与注意事项见 `skills/h3-prompt-writing/references/effect-embeddings.md`。
- 上游没有效果说明，名字对应 Hailuo 平台同名模板；**逐个效果尚未实测**，先 480p 试一条。

### 2.5.5 拉片 → 反推分镜（`skills/h3-shot-study`）

用户说「仿写这部片」「分析这条片子的节奏」时走它：切点 / 时长 / 运动 / 响度全由 ffmpeg 量，
你只判景别 / 类别 / 运镜 / 画面，15 道门对账，`export` 一步转成 `plan.clips` 骨架
（`use` 留空等挑素材、`prompt` 留空等你写）。流程见该 skill 的 SKILL.md。

### 2.5.6 360° 环绕预设（效果 LoRA，`preset: "orbit360"`）

- **是什么**：社区 LoRA `pablodawson/MiniMax-H3-360-Orbit-LoRA`（`minimax_h3_flf2v_lora_v1.safetensors`，
  155 MB，放 `models/loras/`，环境自检「效果 LoRA」槽位一键下载）。同一张图钉成首帧和尾帧，人物场景冻住，
  镜头绕主体转满 360° 回到原画面。H3 基座做不到：首尾帧相同时不动，只给首帧会漂走。
- **怎么调**：`POST /api/generate {"preset":"orbit360","preset_tier":"final"|"draft","first_frame":图}`。
  预设在 `workflow.apply_preset` 里展开：i2v、尾帧＝首帧（非方图先居中裁成方图、两头共用）、768²、3 秒 73 帧、作者要求的原句提示词、
  全参数 int8、LoRA 强度 1.0、Sage / 稀疏关、不接力不配音、出片去掉音轨。**别自己写提示词**——会被覆盖，
  也不该改：训练集每条都是那一句。生成页是图生模式下的「效果预设」卡片。
- **画幅**：默认 `preset_canvas:"square"`（768²，训练尺寸，非方图居中裁）；用户要「整张图都入画」时传
  `preset_canvas:"image"` 和原图 `width`/`height`（后端 `fit_canvas` 换算，2:3 竖图 → 768×1152）——作者没训过非方图，属扩展用法。
- **两档**：`final` 全参数 28 步（138 秒）交付；`draft` 叠 Turbo 8 步（59 秒）先看转不转得好——
  两档转到背面补出的背景不同，背面以正片为准。
- **导演页接不了**（参考生 vs 首尾帧图生是两套主模型）：单条直出，拼片时插进去；首帧可用上一段成片的尾帧。
- **边界**：只实测过人物近景半身方图。横竖版、更长时长、多人、非人物题材都没测，先跑 `draft`。
  选图、实测明细见 `skills/h3-camera/references/orbit-360.md`。
- **工作台的效果 LoRA 通道是通用的**：`effect_lora` 接在 Turbo 之后（工作流节点 9），文件名带 h3 且不是
  Turbo 档就能挂。以后再有好用的社区 LoRA，在 `deps.py` 的 `lora_effect` 候选表里登记、需要的话在
  `workflow.PRESETS` 加一个预设即可。
  社区经验（本地未实测）：同时挂多个 LoRA 时总强度别超过约 1.0，单个效果 LoRA 配多张参考图时 0.6–0.7 起步；
  直接拉到 0.9 以上容易崩。

### 2.5.7 H3 重绘超分（实验，`engine: "h3regen"`）

- **是什么**：NVIDIA 的 `Efficient-Large-Model/Open-H3-Regenerate-2K`（MiniMax 闭源 H3-Regenerate-2K 的开源替代）。
  草稿 latent 用 3D 卷积放大器直接放大到 2K → 重新加噪到 σ₀ → 挂「精修 + LightX2V Turbo 4 步 v1.2 + LMS Sharp」
  三合一 LoRA 的 fl2va 去噪 2–3 步 → 解码，铺回源片原声。官方跑法要 150 GB 显存，`regen.py` 把同一套权重搭成
  ComfyUI 工作流，4090 能跑。**是拿 768p 成片去超分，不是直接生成 2K。**
- **两档**：`faithful`（默认，起点 0.7 两步）人物场景基本不变；`redraw`（官方默认，起点 0.909 三步）纹理最多，
  但放大器只搬布局 / 颜色 / 运动、细节全由扩散重画——2026-10-29 实测 r2v 人物近景：**换脸、人群换人、
  城墙变楼阁、冒出带字匾额**，改提示词、换静音都压不住。忠实档和 SeedVR2 2K 1:1 比：脸不如 SeedVR2 锐利忠实，
  浅色皮肤偶尔偏白，只在布料 / 铠甲 / 墙面纹理上多一点。**锁人物的正片用 SeedVR2，别默认推这个。**
- **耗时**（4090、5 秒片、开稀疏）：2K 忠实档整条 272 秒（纯采样 2 × 36 秒），1080p 约 3 分钟；内存峰值 +6 GB、
  显存 23 GB 不爆。跑之前工作台会 `/free` 让 ComfyUI 卸模型。
- **依赖**（自检页「可选 · 实验」几项）：`regen_lora`、`regen_upscaler` 两个槽位 + 第三方节点
  `MinimaxH3LatentUpscaler3D`（`git clone https://github.com/LBH-123-AI/Comfyui_Minimax_h3_latent_Upscaler`）
  + `unet_flf` 主模型；`regen_sharp` 可选。主模型优先挑剪枝档：剪枝档是曲线形式 adaln，Sharp 分支只能挂它。
- **转换**：上游 LoRA 是 Diffusers 命名，ComfyUI 的 H3 键映射只认原生名，**直接挂会静默不生效**。一键下载完
  `downloader` 会调 `regen.convert_lora` 就地转成 `open_h3_regenerate_2k_comfy_bf16.safetensors` 并删掉原始文件
  （纯标准库、约 1 分钟、内存约 2 GB）。ComfyUI 在别的机器：`python3 regen.py convert-lora <src> <dst>`。
- **工作流里的两个坑**（已在 `regen.build` 处理，改动时别丢）：① H3 的 VAE 只认 17k+5 帧，119 帧会被截到 107、
  丢片尾半秒——先用末帧补齐、解码后裁回；② 音频流按官方用**干净的编码静音**当条件（`SetLatentNoiseMask` 0），
  不加噪不去噪。
- **导演页没接**：只在画廊卡片的「超分」里选引擎，或直接调 `/api/upscale`。

### 2.5.8 ReCaVSR 超分（`engine: "recavsr"`）

- **是什么**：中科大的 ReCaVSR，单步流式扩散视频超分（底座 Wan2.2 TI2V-5B）。先处理 21 帧、之后每次 8 帧，
  每块一步去噪，沿用上一块的 latent 和注意力缓存；自带的 FlashDecoder 解完一块就编码进视频，
  **片子多长都不多占内存**。ComfyUI 节点是 `PedroMarinhoDev/ComfyUI-ReCaVSR`（需 ComfyUI ≥ 0.44）。
- **2026-11-12 4090 实测**（int8 主模型，热启动，同片对 SeedVR2 2K）：5 秒片 33 秒（SeedVR2 326 秒），
  10 秒片 2K 53 秒 / 1080p 29 秒 / 4K 130 秒（SeedVR2 2K 562 秒）。显存峰值约 17 GB，ComfyUI 内存约 9.7 GB。
  人脸（皇帝 / 新娘 / 老人 / 口播医生）都不换人，比 SeedVR2 略软；闪烁和 SeedVR2 持平。
  **画面里的字糊得比 SeedVR2 狠**（图标标签 Finder → "Fodor"）——带招牌 / 界面 / 文字的片子用 SeedVR2。
- **切点自动分段**：模型把整条当一个镜头，硬切后头半秒还沾着上一个镜头，比按镜头分开超软 20–26%。
  工作台先在本机用 ffmpeg 找切点（场景分阈值 0.2：实测真切点 0.31–0.63，段内大动作 / 运镜最高 0.10），
  在**同一条工作流里**用核心节点 `Video Slice` 按镜头切（只记时间窗口、不解码，仍是流式）、各自超分、
  `ConcatenateVideo` 转封装拼回——16 秒 5 个切点 97.6 秒，和整条直接超的 93 秒几乎一样。
  拼完每段音频各自重编码会短约 0.16 秒，所以下载回来后用 ffmpeg 把**源片原音轨原样装回**（不重编码）。
  本机没有 ffmpeg 就不分段、用节点自带的音轨，照样出片。
- **倍数**：按「目标短边 / 源片短边」算（768 → 1440 是 1.875 倍），节点直接出目标尺寸，不用先超 2 倍再缩。
  实测先缩一半再按训练设定放 4 倍、和直接 2 倍画面差不多，所以不做这一步。
- **别用节点的 `decoder: vae`**（Wan2.2 VAE 解码）：2688×1536 解码 18 分钟没完、显存吃满、`/interrupt` 打不断，
  只能重启 ComfyUI。工作台写死 FlashDecoder。
- **依赖**（自检页三个槽位 + 一个节点）：`recavsr_dit`（int8 ConvRot 6.27 GB 推荐，或原版 bf16 10.6 GB）、
  `recavsr_decoder`（flashdecoder 229 MB）、`recavsr_prompt`（4 MB），都放 `models/recavsr/`——
  这个目录类别是节点注册的，**先装节点、重启 ComfyUI，一键下载才找得到地方放**。节点：
  `git clone https://github.com/PedroMarinhoDev/ComfyUI-ReCaVSR` 进 custom_nodes，`pip install -r requirements.txt`
  （triton + opencv，装不上也能跑、只是慢）。代码在 `recavsr.py`，用例 `tests/test_recavsr.py`。
- **导演页没接**：画廊卡片「超分」里选引擎（装了就是默认），或直接调 `/api/upscale`。
- **还没测的**：别的显卡（只测过 4090）、15 秒以上长片和整部成片的端到端、bf16 主模型、导演页拼好的成片里
  溶解 / 淡入淡出转场（场景分低，不会被当成切点，转场后可能略软）。

### 2.5.9 知道有、但工作台还没接的

- **Fun ControlNet Union**（阿里 PAI，官方仓库 `model_patches/` 下有 int8 档 2.3 GB）：Canny / Depth /
  HED / MLSD / Pose 控制视频 + 局部重绘，ComfyUI 0.35 起可与参考生同用（「参考图锁人 + 姿态视频锁动作」）。
  核心节点 `MiniMaxH3FunControlNetApply` 已在，工作台没有 UI；要用就手工搭工作流。
- **H3 LoRA 训练**：musubi-tuner 原生支持（含单张图训人物 LoRA 的实验功能），12 GB 显存可训；
  产出的 LoRA 放 `loras/`、文件名带 h3，就能当效果 LoRA 用 `effect_lora` 挂上（§2.5.6 那条通道）；
  网页上还没有通用的效果 LoRA 下拉，目前只有预设入口。
- **H3 Max / Max Turbo**：MiniMax 托管 API，按秒计费、不开源，和本地工作台无关。

## 3. 素材接入：先真看，不清楚就问

用户丢来图片/视频/音频后：

1. 新片先建项目：`POST /api/project {action:"create", name:"片名"}`。
2. 导入：`POST /api/director {action:"import", paths:[…]}`（素材会被复制进
   `uploads/` 并上传给 ComfyUI，原文件不动；参考视频自动转 24fps/≤15s）。
3. **逐份真的打开看**（你有视觉能力），给每份写 `label`（3–6 字短名）和
   `note`——note 是后面写提示词的原料，人物要写年龄段/发型发色/五官特征/
   上下身衣着/配饰/神态；音频要写性别/年龄感/音高/质感/语速/情绪。
   写回：`action=save`，plan 里带修改后的 `pool`。
4. **信息不够就问用户，不要猜**。必问清单：
   - 这几个人物分别是谁？相互什么关系？谁是主角？
   - 谁会开口说话？希望什么音色（或给音色参考音频）？
   - 画幅横版还是竖版？目标总时长？整体风格（写实电影感/古装/广告感…）？
5. 素材红线：**图里不能有文字**（标注、水印会被模型学进画面——发现了先建议
   用户裁掉或你来裁）；参考图短边最好 ≥ 出片短边（768）；一段最多带
   9 图 + 3 视频 + 3 音频，素材库可以放更多、每段只挑用得上的。

## 4. 剧本 → 分镜 → 提示词：你自己就是导演

**关键认知：你就是 LLM。** 内置引擎（`phase=plan/prompt` 会调 `llm.py` 里配置的
本机 Claude Code / Codex，或经 Harness 插件的 DeepSeek）是给没有代理在场的用户兜底的；**你在场时，①拆分镜和
②写提示词应该你亲自做**——你有完整上下文（看过素材、问过用户），效果更好、
也不用二次花钱。做法：把结果直接 `action=save` 写进 plan。

0. **润色剧本**：保留用户原意，台词改口语化、写明说话人与语气；写回 `plan.script`。
   动大刀前把润色稿给用户过目。
1. **拆分镜**：写 `plan.clips`，每段
   `{idx, title, seconds(2–15), shots(≤4), chain, use:[素材id…], beat, prompt:"",
   status:"pending", file:"", error:"", seed:0, secs:0, slot:0}`。
   规则全文在 `skills/h3-director/SKILL.md`，最容易错的几条：
   - 按叙事节奏拆，别机械等分；每段至少带 1 份素材（通常是主角人物图）；
   - **接力（chain）只用于"同一镜头被切成几段"**：超过 15 秒的连续独白/长动作
     拆成几段、后续段 `chain=true`；换镜头/换机位/换景别一律 `false`；第 1 段永远 `false`；
   - 高频运动（飘动布料、大幅动作）别开接力，实测比硬切更糟。
2. **写提示词**：逐段写成官方六段式（subject_definitions / summary /
   retention_analysis / detailed_description / overall_soundscape /
   non_diegetic_music）。**动笔前必读**：
   - `skills/h3-prompt-writing/SKILL.md`（写法规范）
   - `skills/h3-prompt-writing/references/ref-en.txt`（官方指南原文，341 行）
   - `skills/h3-director/SKILL.md` 的「必守规则速查」，以及 `references/voice.md`（锁音色）、`references/relay.md`（接力段三条硬要求）
   编号规则：`<Picture N>`/`<Video N>`/`<Audio N>` = 该段 `use` 列表里**同类型
   素材的出现顺序**（每段各自从 1 数起，与全库编号无关）——与 `assets.manifest()`
   的装配逻辑同源，别自己另编号。
3. **硬规则速查**（违反基本就是废片）：
   - 负向词分三类，别一刀切（定案见 `skills/h3-performance/references/negative-to-positive.md`）：**物体存在类**
     （不要文字/不要多余的手/不要第三个人）无效且有害——等于把概念引进画面，改写成
     正向约束或只字不提；**状态类**（`no mouth movement, no lip movement`）和**风格类**
     （不要塑料 CG 感）**有效**，状态类那句锁嘴还是官方最推崇的一招，要正向＋负向配对写。
     逐条分诊表见 `skills/h3-performance/references/negative-to-positive.md`。
     音频类负向仍是未决分歧；
   - 画面文字必崩——不安排招牌/字幕/屏幕文字，也不安排文字特写构图；
     真需要文字（广告/产品/UI）走两阶段：先做一张文字正确的参考图再让 H3 保持它，
     写法见 `skills/h3-prompt-writing/references/text-on-screen.md`；
   - 台词写 `<Subject N> (Sx) says <d>[Chinese] 台词</d>`，说话人 (Sx) 全片
     按首次发声顺序编号复用；没音色参考就用**一字不差重复**的音色描述锁声线；
   - 环境音逐段设计，别留空；**全片底噪用同一句英文锚句、逐段照抄**，
     否则拼起来底噪一段一个色（配乐能事后铺，环境音不能）；
   - **配乐策略二选一不许混用**：长片默认各段 `non_diegetic_music: N/A`、
     拼接后统一铺一条并做 ducking；或段内统一描述。两者混用＝两层音乐打架；
   - 接力段：锁死光线亮度机位景别（照抄英文那句）、不写"开头静默"、
     不写与上一段矛盾的人物安排、**每一段都重复写死景别**（接力锁不住景别）。
4. 保存后 `GET /api/director` 看 `review.problems`，**清零才能出片**；
   把分镜表摘要（几段/各几秒/哪些接力/总时长）发给用户确认再跑。
   体检除了素材 / 时长 / 接力这些结构项，还会从提示词正文里机械对账几样：`[Shot k]`
   从 1 起连号、≤ 4、和分镜表 `shots` 一致；切镜头以官方格式 `At 00:0X.XXX,` 开头、
   时刻递增且落在段内；关键帧对齐句的秒数不超过段时长；台词密度 > 4.5 字/秒提醒、
   > 6 拦下。**改了秒数就要连提示词一起改，加了一镜就要改 `shots`。**
   每次体检结果记进 `outputs/.gates.jsonl`；`GET /api/director/gates` 能看哪道门最常响——
   那条对应的 skill 措辞就该改。加门先在 `director.GATES` 登记，
   改了 `review` 跑 `/usr/bin/python3 -m unittest tests.test_director_review`。

## 5. 出片与拼接

- 跑：`POST /api/director {action:"run", phase:"render"}`，然后轮询
  `GET /api/director/run`（几秒一次即可）。**提前告诉用户时长预期**：
  高清 + 全参数档在 RTX 4090 上约 9–15 分钟/段（多参考图和接力段更慢），
  8 段的片子就是一两个小时。
- **不走导演页的单条 / 系列短视频**（文生、图生）：`POST /api/generate` 带 `turbo:true, sparse:true`，
  装了 Pika 档就自动用它，高清 15 秒竖版约 5 分钟一条，可直接交付；过夜批量见 §5.5。
- **正片先开稀疏注意力**（plan 里 `"sparse": true`）：高清全量 25 步 9 分 21 秒 → 5 分 02 秒，
  画面无损；带参考视频的片子只开它、别开 Sage（决策表见 §2.5）。
- **试分镜想快**：导演页「片子设定」里勾 Turbo（或 plan 里 `"turbo": true`），参考生自动挑 8 步档，
  实测高清 5 秒片 3 分半/段、画面接近全量，一部 8 段的片子半小时能看到全片轮廓；
  **定稿前务必关掉整片重跑**，蒸馏档的运动幅度和音质不够交付。别用 4 步档看分镜——运动区是糊的。
- **锁台词 / 锁声音**：段上填 `guide: "<素材库音频 id>"`，模型照那条配音对口型（§2.5.3）。
- 断点续跑是默认行为（只补没出成的段）；单独重跑第 N 段：
  `{action:"run", phase:"render", only:N}`。中途停：`{action:"cancel"}`。
- 失败处理：看 `plan.clips[].error`。显存类/连接类错误 → 建议用户重启 ComfyUI
  后再点续跑；提示词问题（字幕幻觉、画面崩）→ 换 seed 重跑，复发才改提示词。
- 全部 done → `{action:"run", phase:"stitch"}` 拼成片；产物在
  `outputs/<项目>/`，把绝对路径发给用户。想更清晰可再走 `/api/upscale`（装了 ReCaVSR 就用它，
  画面有字的用 SeedVR2，见 §2.5.8；H3 重绘只用于不锁人的镜头，见 §2.5.7）。
- **显卡互斥**：生成页任务（/api/job）和导演任务共用一张卡，同时只能跑一个。

## 5.5 跑长任务与做基准测试：七条踩过的坑

出片动辄几小时，代理往往要起后台进程来盯。以下六条都是实测栽过的，别再踩：

**① 别把服务起成自己的子进程。** 用 `subprocess.Popen` 起 `run.py`，服务就成了
你的子进程；你被回收时整个进程组一起走，**正在跑的渲染当场中断**。实测：挂在
调度器下面的服务活了 4 小时被连坐杀死，独立起的那个同期安然无恙。
起服务要用主会话自己的 shell、和任何驱动进程解耦；驱动只读 API，被杀了也
不影响服务里的渲染循环。

**② 子代理起的后台进程会被回收。** 实测最长活 55 分钟。差别不在启动方式而在
**归属**：主会话起的能活几小时（对照组 3 小时 25 分安然无恙）。所以长驻的东西
交给主会话；子代理只做能在一轮内跑完的事。
换启动方式是躲不掉的，别浪费时间试——另外 **macOS 根本没有 `setsid`**
（`command not found`），要脱离终端用 `(nohup … &)` 子 shell。

**③ 改 `director.json` 前，先打印一条真实记录确认字段名。** 踩过：给素材库去重时
按 `file` 取键，实际字段叫 `name`，`get()` 全返回 `None` → 键全为空 → 除首条外
全判成重复，10 份 pool 删到剩 1 份。代码逻辑没错，错在没先确认数据结构。
靠 `uploads/` 里的本地副本 + 条目里的 `comfy`（ComfyUI 端文件名）才重建回来，
**没重传**。推论：`uploads/` 那份副本是这个设计里的安全网，别顺手清理掉。

**④ 跑基准测试时别重启服务。** 重启会杀掉 Job 线程，但**提交给 ComfyUI 的任务不会停**——
它在那边继续跑到底，只是工作台不再取回产物。轮询 `/api/job` 的脚本会看到
`running=False`，把中断当成"完成"记下一个假数据（实测：一条 25 步的片子被记成
123 秒，实际它还在跑）。改了 `deps.py` / `workflow.py` 必须重启才生效，所以
**先确认 `GET /api/job` 空闲、`GET /queue` 也空，再重启**。
真被打断了也别急着重跑：ComfyUI 的 `/internal/logs/raw` 里有采样进度条那行
（`100%|...| 25/25 [07:02<00:00, 16.89s/it]`），纯采样时间照样拿得到。

**⑤ 比速度要看纯采样时间，别看整条耗时。** 冷启动要载 34GB 主模型 + 15GB 文本编码器，
热启动省掉这一段——同样 25 步，冷的 445 秒、热的可以只有一半。
`/internal/logs/raw` 里的 `s/it`（秒/步）才是干净指标：实测每步耗时基本恒定
（高清 17–19 秒/步，与步数无关），所以**步数比 ≈ 采样时间比**。
小片（480p 2 秒）根本测不出加速效果——那种规模下耗时几乎全在模型加载。

**⑥ 真正需要长驻的只有服务本身。** 渲染循环跑在服务进程里，一次 `phase=render`
就能把整片跑完，中途不需要任何外部驱动。外部只在几个离散节点上动手：发起、
补跑、拼接。把驱动写成「可以随时被杀、醒来接着干」的样子——用
`status != "done"` 判断该跑哪些段（失败段重新发起会自动补跑，且每次拿新随机
种子），部署前先看项目是否已存在且提示词齐全，这样重跑一遍也不会重复建项目
或覆盖已出的段。

**⑦ 过夜批量要带看门狗，别指望一条命令跑到天亮。** 实测在 WSL 上连续出片几个小时后，
GPU 通道（内核日志里的 `dxg ... Ioctl failed`）会坏：先是每条越来越慢（同档从 5 分钟拖到 11 分钟、
单步耗时突然翻倍），然后要么整个 WSL 重启、挂在上面的驱动脚本全没了，要么任务卡在
「Model Initializing」、显卡 100% 却不出步，工作台等到超时也清不掉队列。另一个诱因是**别的程序中途抢显卡**
（比如半夜被拉起的语音识别服务）——卡死的时刻正好是它启动的时刻。所以驱动要：
单条超过正常耗时两倍就重启 ComfyUI 再续跑；用开机自启的方式跑，别靠 `nohup` 活过重启；
每条耗时写日志，突然变长就是要出事的信号；批量前看一眼 `nvidia-smi` 有没有别的进程占着卡。

## 6. 与用户的相处方式

- 每个大节点（素材说明写完、分镜表定稿、开始出片前）给用户看摘要、要确认；
  跑长任务前说清预计耗时。
- 别删用户的素材原件和 `outputs/` 里的产物；任何删除先问。
- **画质三档**：`high` 短边 768（正片）/ `standard` 480（试稿）/ `light` 416（显卡吃力）。
  实测 352、288 也不崩脸（五官结构完整，只是细节少），但没开成档位——5 秒短片的整条耗时
  从 416 往下就不动了（固定开销占大头）；只有长片 + 参考视频那种采样占绝对大头的场景，
  往更低走才划算，那时直接传自定义 `width`/`height`。
  另外提醒用户：**降分辨率省时间不省显存**，显存不够要换剪枝档主模型。
- 用户只要一条单段小视频时不必动用导演页：`POST /api/generate` 直出
  （参数结构看 `workflow.py` 的 `normalize()`，模式/画质/画幅/秒数/步数/参考素材）。
- 网页始终是用户的观察窗口：让他开着浏览器看进度即可，你负责开车。用画布干活时请用户开着「画布」页——
  你动过的节点会亮起来，「AI 协作 → 动态」一条条列着你做了什么。

## 7. 参考资料索引（写提示词前必读）

| 位置 | 内容 |
|---|---|
| `skills/h3-prompt-writing/` | H3 提示词规范：六段式、运镜词表、`<d>` 台词通道、参考标签 |
| `skills/h3-prompt-writing/references/ref-en.txt` | 官方 Ref2VA 指南原文（写 r2v 提示词时通读） |
| `skills/h3-prompt-writing/references/effect-embeddings.md` | 官方 10 个特效 embeddings 的写法、放哪、别和什么叠 |
| `skills/h3-director/` | 导演式出片方法论：主文件是必守规则速查；`references/` 分册讲素材规格与时长上限、锁音色、接力、站位与机位锚点、失败阶梯 |
| `skills/h3-batch/` | 批量出片：JSON 队列 + `scripts/batch_generate.py` 逐条调工作台接口，断点续跑、僵死中断重试、按镜头名导出 |
| `skills/h3-qc/` | 成片质检：台词转写比对、多余人声、伪字幕、分身联系表四个脚本；分清 H3 的问题和 whisper 自己的幻觉 |
| `skills/h3-genres/` | 片型库：广告 / 伪广告 / 短剧 / **卡通动物小剧场（竖屏 15 秒系列，Pika 6 步主场）** / MV / 纪录片 / 关系日常 POV，各自的段数、节拍、素材清单；`scripts/unify_voice.py` 拼片前统一各段人声；`references/post-production.md` 是交付前的后期：人声统一、响度与配乐数值、包装节奏 |
| `skills/h3-performance/` | 表演层：微表情动作序列、视线调度、对白语感、肢体可行性、第一人称 POV、负向词三类分诊；`references/tempo-density.md` 是按段长排拍数的时间轴模板（治「表演像慢放」） |
| `skills/h3-camera/` | 运动与镜头行为：相机契约、速度的物理锚点＋时间锚定、画面分区、对焦事件序列。**内含一节说明 H3 用不了坐标控制**，防止照搬别的模型教程；`references/orbit-360.md` 是 360° 环绕预设的完整说明 |
| `skills/h3-broll/` | 口播片的 A-roll / B-roll 拆分。**先读它的 §一**——H3 音画一体，B-roll 段会自己生成声音，和旁白打架 |
| `skills/ref-image-craft/` | 参考图 / 首帧图本身该长什么样，三类生图提示词模板，各生图引擎的已知坑 |
| `skills/h3-canvas/` | **画布操作手册**：节点与连线角色、玩法推断、`@[标题]` 编号、十个配方（文生 / 图生 / 参考生 / 尾帧续接 / 接力 / 配音驱动 / 多版挑一 / 抽尾帧 / 导入导演方案 / 拼片）、排版、协作规矩、退出码、h3.py ↔ Harness 工具 ↔ HTTP 对照、网页操作速查。用画布前先读 |
| `skills/h3-shot-study/` | **拉片**：把一条参考成片量成逐镜头的表（切点 / 时长 / 运动 / 响度全由 ffmpeg 量，模型只判景别 / 类别 / 运镜 / 画面，15 道门对账），`export` 一步反推成导演页的 `plan.clips` 草稿。用户说「仿写这部片」「分析这条片子的节奏」时先走它 |
| `README.md` | 面向人类用户的完整说明（安装、下载、超分、打包分发） |
