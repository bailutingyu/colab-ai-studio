---
name: h3-canvas
description: 操作 MiniMax H3 工作台的「画布」页（节点 + 连线的自由创作面板，版式对标即梦画布）。素材节点连到视频节点就是一条片子的全部配方，上一条片子连到下一条是尾帧续接或接力，全部连进时间线就拼成片子。用命令行 h3.py、DeepSeek Harness 插件的 minimax_h3_canvas 工具或 HTTP /api/canvas 来建节点、连线、在提示词里写 @[素材标题]（出片时自动编号）、排队出片、等结果、选版本、排版。用户问「画布怎么框选、多选、排列、全屏」也查这里。触发词：画布、canvas、节点、连线、在画布上做、拖进画布、交给 AI、AI 协作、h3.py、h3 node、h3 canvas、尾帧续接、时间线拼片、出几版挑一版、框选、多选、对齐、排列、布局、全屏。
---

# 画布：节点 + 连线出片

一句话：**一条片子 = 一个视频节点 + 连进来的素材**。上一条片子连到下一条，就是尾帧续接或接力。全部连进时间线节点，就拼成一部片子。
用户开着网页「画布」页时，你建或改过的节点会闪一下、标上 AI。右上角「AI 协作 → 动态」按时间列出你做的每一步。

本手册讲画布怎么操作。提示词怎么写看 `h3-prompt-writing`，片子拍得好不好看 `h3-director`、`h3-performance`、`h3-camera`，出完片的质检看 `h3-qc`。

---

## 一、什么时候用画布

| 场景 | 用什么 |
|---|---|
| 一两条互不相干的单条片子 | 生成页 / `POST /api/generate`（Harness 里是 `minimax_h3_generate`）。画布放一个节点也行 |
| 几条到几十条片子，彼此有关系：续接、共用锚句、同一角色、一条出几版挑一版 | **画布** |
| 用户想在网页上看着你做，或者想做完自己接着改 | **画布** |
| 长剧本、参考生、要过整片体检门和接力规则 | 导演页（`h3-director`）。做好以后可以 `import-director` 铺到画布上看 |
| 几十上百条互相独立的镜头，要过夜跑 | 批量（`h3-batch`） |

用户说「在画布上做」「我开着画布看」「交给 AI」，或者贴了网页「AI 协作 → 交给 AI」里那段开场白，就用画布。

## 二、开工

1. **`h3 briefing`**：一次拿全上下文——服务、ComfyUI 和显卡占用、能装哪些加速档、当前项目、画布和导演页的摘要、硬规则、建议的下一步（`next`）。
2. **定项目**：一个项目就是 `outputs/` 下一个文件夹，也就是一部片子。新片先 `h3 project create <片名>`。命令里带 `--project`，或者先 `h3 project use`。
3. **`h3 canvas show`**：列出每个节点的要点，视频节点带上 `problems`（不清零就不能跑）、`warnings` 和 `eta_seconds`。
4. 不确定一条命令怎么写，就 `h3 schema 'node create'`。**别猜参数。**

`h3.py` 在工作台目录下，用 `python3 h3.py …` 运行（macOS 用 `/usr/bin/python3`）。它默认连同目录 `config.json` 里的端口。
工作台在别的机器上时加 `--server http://<地址>:<端口>`，或者设环境变量 `H3_SERVER`。结果一律是 JSON 信封，`meta.next` 是建议的下一条命令。

## 三、节点与连线

### 节点

| 类型 | 是什么 | 怎么建 |
|---|---|---|
| `image` / `audio` | 素材：人物图、场景图、音色参考、配音 | `h3 upload <文件> --title 主角 --note "…"`（按扩展名判断类型） |
| `video` 带文件 | 上传的参考视频 | `h3 upload 参考.mp4` |
| `video` 不带文件 | **生成节点**：一条片子的出片方案，加上历次出的每一版 | `h3 node create video --prompt … --ref …` |
| `text` | 文本：剧本、便签，或者连到视频节点当提示词片段 | `h3 node create text --title 锚句 --text "…"` |
| `timeline` | 时间线：把连进来的片子按连线顺序拼成一条 | `h3 node create timeline --ref node:<片子1> --ref node:<片子2>` |
| `group` | 编组：带标题和颜色的底板，拖动时框里的节点一起走 | `h3 node create group --title 人物 --x … --y …` |

- **标题在同一张画布里唯一**（重名会自动加序号）。提示词靠标题引用素材，所以标题要短、好认，比如「主角」「咖啡馆」「女声」。
- **`--note` 要写实**：人物写年龄段、发型发色、五官、衣着、配饰、神态；音频写性别、年龄感、音高、质感、语速、情绪。这是你和内置引擎写提示词的原料。
  拿到图先真的打开看一眼再写。

### 连线角色

`--ref node:<id>[:<角色>]`。角色省略时取下表每一行的第一个。

| 上游 | 可选角色（第一个是默认） | 效果 |
|---|---|---|
| 图片 | `ref` / `first` / `last` | 参考图 `<Picture N>`（参考生）/ 首帧 / 尾帧（图生） |
| 音频 | `ref` / `guide` | 音色参考 `<Audio N>` / **配音驱动**：从第 0 帧钉住，照它对口型 |
| 上传的视频 | `ref` | 参考视频 `<Video N>`（`edge add --audio` 保留音轨） |
| 上一条片子（生成节点） | `lastframe` / `ref` / `chain` | **尾帧续接**：取它选中那版的最后一帧，图生时当首帧、参考生时当参考图 / 当参考视频 / **接力**：在 latent 层面接上，看不出拼接 |
| 文本 | `text` | 按连线顺序拼在提示词最前面，空一行隔开 |
| 片子 → 时间线 | `clip` | 按连线顺序拼接，用每条选中的那一版 |

- **连线顺序就是编号顺序**。同类素材按连进来的先后编 `<Picture 1>`、`<Picture 2>`……，每条片子各自从 1 数起。
- **已经连着的再连一次，就是改角色**（`node edit --ref node:<id>:first`），不会重复连线。
- 连线的下游只能是视频生成节点或时间线；时间线只收视频。连线不能成环。

### 玩法推断（`--mode auto`，默认）

- 有任何一条 `ref` 连线 → **参考生**（r2v）
- 没有 `ref`，有 `first` / `last` / `lastframe` → **图生**（i2v）
- 都没有 → **文生**（t2v）

推断结果和你想的不一样时，`quote` 会在 `warnings` 里说明哪条连线没用上。比如连了参考图又连了首帧，模式会落到参考生，首帧那条就被忽略。
真要指定就 `--mode t2v|i2v|r2v`。

### `@[标题]` 引用

- 提示词里写 `@[主角]`，出片时按这条片子实际的连线顺序换成 `<Picture 1>`。**你不用自己数编号**，连线改了编号会跟着变。
- 只有**参考**类连线（参考生模式下的 `ref`，以及参考生里的 `lastframe`）有编号。
  图生的首帧、尾帧、配音驱动**没有编号**。提示词里 `@` 它们只会原样留下中文标题，所以**别 `@` 它们**，按图生的写法直接描述画面就行。
- `@[某标题]` 指向一个没连进来的节点时，会在 `warnings` 里提醒你先连线。
- `h3 quote --node-id <id>` 能看到编号换完以后的最终提示词（`prompt` 字段）、体检结果和预计耗时。**跑之前看一眼。**

### 上限和默认值

- 每条片子最多 9 图 + 3 视频 + 3 音频。时长 2–15 秒。
- 新建的视频节点默认：5 秒、16:9、高清、**极速档开**（文生 / 图生装了就用 Pika 6 步，参考生用 8 步 Turbo）、稀疏注意力开。
  极速档适合竖屏短视频，可以直接交付；要大运镜的电影感正片才 `--no-fast`（全量 25 步，慢约 4 倍）。依据见 `AGENTS.md` §2.5。
- 提示词空着、图生没有首帧、参考生没有参考，这几种 `problems` 会拦着不让跑。台词超过 6 字/秒、写了招牌 / 字幕 / logo、`@` 了没连进来的素材，会进 `warnings`。

## 四、一条片子从无到成片（标准流程）

```bash
python3 h3.py briefing
python3 h3.py upload ./主角.png --title 主角 --note "二十多岁女生，黑长直，白衬衫，神情安静"
python3 h3.py node create text --title 底噪 --text "Ambient: soft city rain on pavement, distant traffic hum."
python3 h3.py node create video --title 开场 --ref node:<主角id> --ref node:<底噪id> \
    --prompt-file ./开场.txt --seconds 8 --aspect 9:16
python3 h3.py quote --node-id <开场id>        # 看最终提示词、problems、预计耗时
#  → 把要跑几条、各几秒、预计多久告诉用户，确认后再跑
python3 h3.py node run --node-id <开场id>     # 返回 ops[].submit_id
python3 h3.py op wait <submit_id>             # 超时退出码 20：用同一个 id 接着 wait
```

- **长提示词用 `--prompt-file`**，省得在 shell 里转义引号。
- **跑之前先 `quote`**，再把摘要发给用户确认：几条、各几秒、哪些是续接、预计总耗时。本地显卡出片不花钱，花的是时间，而且显卡是和生成页、导演页共用的。
- 出完片按 `h3-qc` 过一遍（台词对不对、有没有多余人声、伪字幕、分身），再决定是选这一版还是重跑。
- 重跑一条：`h3 node run --node-id <id>`。种子是 0（默认）时每次换新的随机种子；新版本追加在节点上，并自动选中最新那版。

## 五、配方

**1. 文生竖屏短视频（系列片首选）**

```bash
h3 node create video --title 第1集 --prompt-file ep1.txt --seconds 15 --aspect 9:16 --run
```

不连任何素材就是文生。全片共用的锚句（画风、底噪、光线）做成一个文本节点，连到每一集——改一处，每一集都跟着改。

**2. 图生：首帧，或者首尾帧**

```bash
h3 node create video --title 推门 --ref node:<首帧图>:first --ref node:<尾帧图>:last --prompt-file p.txt --run
```

首帧和尾帧最好先裁成出片的画幅比例，不然会被居中裁掉一部分。

**3. 参考生：锁人物、锁场景、锁音色**

```bash
h3 node create video --title 对峙 --ref node:<女主> --ref node:<男主> --ref node:<咖啡馆> --ref node:<女声> \
    --prompt "… @[女主] … @[男主] … 音色参考 @[女声] …" --seconds 10
```

图片按连线顺序编成 `<Picture 1..3>`，音频编成 `<Audio 1>`。写法见 `h3-director` 的必守规则和 `references/voice.md`。

**4. 连续剧情：尾帧续接**

```bash
h3 node create video --title 转身 --ref node:<开场id> --prompt-file p2.txt --run
```

上游是一条片子，默认角色就是 `lastframe`。下游会**等上游出完再跑**，排在一起时自动按顺序来。
图生模式下尾帧当首帧，接缝最稳。参考生模式下尾帧当一张参考图（编号照算），要锁人物仍得连人物图。

**5. 超过 15 秒的同一个镜头：接力**

`--ref node:<上一段>:chain`。**只用于同一个镜头被切成几段**（长独白、长动作），换机位、换景别一律用尾帧续接或者硬切。
需要接力插件；上游那一版要是装了插件以后出的（`problems` 会提示没有接力槽位）。接力段的三条硬要求见 `h3-director/references/relay.md`。

**6. 配音驱动：台词、语速、情绪照给定音频来**

```bash
h3 upload ./第1句.wav --title 配音1
h3 node create video --title 口播1 --ref node:<人物图>:first --ref node:<配音1>:guide --prompt-file p.txt --seconds 7
```

提示词里仍要写清楚谁在说、什么情绪，`<d>` 里的台词和音频一致。成片的声音是重建的，要原声就拼片时把配音铺回去。详见 `AGENTS.md` §2.5.3。

**7. 一条出几版、挑一版**

同一个节点多跑几次（网页上是「再抽一版」），版本追加在 `outputs` 里。挑中了用 `h3 node pick --node-id <id> --index <第几版，从 0 起>`。
下游的尾帧续接和时间线都只认选中的那一版，所以**先 pick 再跑下游**。

**8. 抽尾帧当素材**

`h3 node lastframe --node-id <id>` 把选中那版的最后一帧抽成一个新的图片节点，放在右边。
想先改一改这一帧（比如修图、换背景），或者把它当首帧连给好几条片子时用。只是简单接下一段的话，直接连 `lastframe` 就够了。

**9. 导演页方案铺到画布**

`h3 canvas import-director`：素材摆一列，片段摆一行，最后接一条时间线。提示词里的 `<Picture N>` 会换回 `@[素材标题]`。
已经出过的片子也会带过来。

**10. 拼成片**

```bash
h3 node create timeline --title 成片 --ref node:<片1> --ref node:<片2> --ref node:<片3> --run
h3 op wait <submit_id>
h3 fetch --node-id <成片id> --output ./成片.mp4      # 工作台在别的机器上时才需要
```

## 六、排版：让用户看得清

- **自动摆位**：建节点时不给坐标的话，素材竖着排在最左边一列，生成节点摆在它上游的右边，撞上了会往下挪。
  一次建一批节点，图一般不会乱。
- **`h3 canvas layout`**（和网页「布局」下拉是同一套算法）：
  - `--kind smart`（默认）按连线从左往右排：没有上游的在第一列，每往下游走一层就右移一列。
  - `grid` 排成宫格，`row` 排成一行，`col` 排成一列。
  - 不给 `--node-id` 就排整张图。智能布局会跳过编组里的节点，编组整块不动。
- **用户手工摆过位置的图，排版前先问一声**，或者只排你新建的那几个（`--node-id` 可以重复）。
  只排一部分时，排完可能压到没参与的节点上：结果里会有 `overlaps`（哪两个叠在一起），这时再不带 `--node-id` 排一次整张图。
- 一组同类素材（几个人物、几个场景）可以放进一个编组，标题写清楚。

## 七、和用户协作的规矩

1. **用户在看**。重排整张图、删一批节点、一次排几十条片子之前，先说一声。
2. **跑之前给摘要**：几条、各几秒、哪些互相依赖、预计多久，用户确认了再 `run`。
3. **删带成片的节点**会被拦下（退出码 10），返回要删的清单。把清单给用户看，用户同意了再带 `--yes`。
   成片文件和画廊记录不会被删，只是画布上不再显示。
4. **等待超时（退出码 20）不等于失败**：任务还在跑。用**同一个 submit_id** 接着 `op wait`，**别重新 `run`**——重跑等于多花一倍显卡时间。
   同一个 submit_id 重复提交不会重复排队。
5. **显卡是共用的**：生成页、导演页在跑时，画布队列会自动等（`briefing.busy` 和 `op show` 的 `waiting` 能看到在等谁）。别为了插队去取消别人的任务。
6. **署名**：`--actor` 是写进「动态」里的名字（默认 `agent`，网页上显示为 AI）。别冒充 `user`。
7. 用户在网页上也会动画布。改节点之前先 `canvas show` 看最新状态，别拿几分钟前的节点 id 和内容硬写。

## 八、出错了怎么办

| 退出码 / 状态 | 意思 | 怎么办 |
|---|---|---|
| 0 | 成功 | 看 `meta.next` |
| 1 `failed` | 服务端报错，或者出片失败 | 读 `error.message`。显存、连接类错误：建议用户重启 ComfyUI 再跑。字幕幻觉、画面崩：换种子重跑，反复出现才改提示词 |
| 2 `bad_input` / `not_found` | 参数不对，或者节点 / 连线不存在 | 改参数。节点 id 用 `canvas show` 重新拿 |
| 10 `needs_confirmation` | 要用户确认 | 见上面第 3 条 |
| 11 | 连不上工作台 | 服务没起或者地址不对：`--server` / `H3_SERVER` |
| 13 `blocked` | 体检没过，或者显卡被占 | 按 `error.message` 修：补提示词、连素材、等显卡空出来 |
| 20 `pending` | 等待超时，任务还在跑 | 同一个 submit_id 接着 `op wait` |

`op show <submit_id>` 能看到排第几（`ahead`）、在等谁（`waiting`）、采样进度（`progress`）。服务重启以后，还标着「排队 / 运行中」的节点会被标成中断（`interrupted`），重新 `run` 就行。

## 九、三种调用方式对照

| 要做的事 | 命令行 `h3.py` | DeepSeek Harness 工具 `minimax_h3_canvas` | HTTP |
|---|---|---|---|
| 开工简报 | `briefing` | `{action:"briefing"}` | `GET /api/briefing` |
| 看画布 | `canvas show` / `node ls` / `node show` | `{action:"show"}` | `GET /api/canvas?view=brief` |
| 传素材建节点 | `upload <文件> --title --note` | `{action:"create", node:{file:"<路径/附件/网址>", title, note}}` | `POST /api/upload` 后再 `node_create` |
| 建节点 | `node create <类型> …` | `{action:"create", node:{type, title, prompt, seconds, aspect, refs:["node:<id>[:角色]"]}}` | `POST /api/canvas {action:"node_create", node}` |
| 改节点 / 追加连线 | `node edit --node-id … [--ref …]` | `{action:"edit", node_id, patch:{…}, refs:[…]}` | `{action:"node_edit", node_id, patch, refs}` |
| 删节点 | `node delete --node-id … [--yes]` | `{action:"delete", node_ids, confirm}` | `{action:"node_delete", node_ids, confirm}` |
| 连线 / 删连线 | `edge add --from --to [--role]` / `edge rm` | `{action:"connect", from, to, role}` / `{action:"disconnect", …}` | `{action:"edge_add" / "edge_delete"}` |
| 估时 + 体检 | `quote --node-id …` | `{action:"quote", node_ids}` | `{action:"quote", node_ids}` |
| 出片 / 拼片 | `node run --node-id … [--submit-id …]` | `{action:"run", node_ids, submit_ids?}` | `{action:"run", node_ids, submit_ids}` |
| 等结果 | `op wait <submit_id>…` | `{action:"wait", submit_ids}`（出完在对话里放视频卡片） | `GET /api/canvas/op?submit_id=` |
| 取消 | `node cancel [--node-id …]` | `{action:"cancel", node_ids?}` | `{action:"cancel"}` |
| 选版本 / 抽尾帧 | `node pick` / `node lastframe` | `{action:"pick", node_id, index}` / `{action:"lastframe", node_id}` | `{action:"pick" / "lastframe"}` |
| 排版 | `canvas layout [--kind] [--node-id …]` | `{action:"layout", kind, node_ids?}` | `{action:"layout", kind, node_ids}` |
| 导演方案铺上来 | `canvas import-director` | `{action:"import_director"}` | `{action:"import_director"}` |
| 内置引擎写提示词 | `node prompt-ai --node-id … [--idea …]` | 用 `minimax_h3_api` 调 `{action:"ai_prompt"}` | `{action:"ai_prompt", node_id, idea}` |
| 下载成片 | `fetch --node-id … --output …` | `wait` 自动存到本地 | `GET /outputs/<项目>/<文件>` |

- Harness 工具里的 `node.file` 可以直接给本地路径、用户拖进对话的附件或者网址，会自动上传。
- 同一张画布用哪种方式改都一样，网页都会实时同步。全局队列（所有项目）在 `GET /api/canvas/queue`。

## 十、用户问「画布怎么用」时：网页操作速查

| 想做 | 怎么做 |
|---|---|
| 框选 / 多选 | 默认是选择工具：在空白处拖一个框；`Shift` 或 `⌘/Ctrl` + 点节点 加选 / 减选；`⌘/Ctrl A` 全选 |
| 平移 | 触控板双指滑动；空格 + 拖；鼠标中键拖；左下角切到抓手 `H`（`V` 换回选择） |
| 缩放 | `⌘/Ctrl` + 滚轮；触控板捏合；`⌘/Ctrl` `+` `-` `0`；`F` 看全部或看所选 |
| 排列 / 对齐 | 选两个以上，顶上工具条「布局」：智能布局、宫格、一行、一列、六种对齐、等间距。右键菜单里也有。排完能 `⌘/Ctrl Z` 撤销 |
| 全屏 | 右上角「全屏」，或者 `Shift F`（`Esc` 退出）。工作台嵌在别的页面里时也能全屏（外层页面要允许全屏，不允许时会铺满外层的框） |
| 连线 | 从节点右侧的 ＋ 拖到视频节点或时间线上；松在空白处会新建一个下游节点 |
| 添加节点 | 双击空白处；左侧工具条；`N` 视频、`T` 文本；把文件拖进来；粘贴图片 |
| 出片 | 点视频节点上的「生成」（出过的叫「再抽一版」），或者选中后按 `⌘/Ctrl Enter` |
| 复制 / 删除 / 编组 | `⌘/Ctrl D` / `Delete` / `⌘/Ctrl G` |
| 引用素材 | 在提示词里输入 `@` 选素材，会写成 `@[标题]` |
| 让 AI 来做 | 右上角「AI 协作 → 交给 AI」复制开场白，贴给 Claude Code / Codex；「动态」里能看到 AI 的每一步 |
| 看全部快捷键 | 按 `?` |
