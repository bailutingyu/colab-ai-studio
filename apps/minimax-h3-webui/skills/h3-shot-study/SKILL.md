---
name: h3-shot-study
description: |
  拉片：把一条成片拆成逐镜头的分析表（时长、景别、类别、运镜、画面、声音），再反推成
  H3 导演页能直接用的分镜草稿。分工刻死：**能量的都由代码量**——切点来自场景分数曲线、
  时长是切点相减、运动量和响度是逐帧曲线的中位数；模型只判断景别 / 类别 / 运镜 / 画面
  四件事，每一条判断都被 15 道质量门当场对账（声称推拉摇移却实测不动、声称对话却实测
  静音，门直接拦）。产出 shots.json + Markdown 镜头表 + 单页交互报告（内嵌播放器同步
  高亮、节奏带、可搜可筛的镜头表），`export` 一步转成 plan.clips 骨架。
  只要 python3 和 ffmpeg，零依赖、零 API key。
  触发词：拉片、拆镜头、分析这条片子、镜头表、镜头时长、景别分布、运镜统计、
  仿写这部片、参考片反推分镜、shot list、shot breakdown。
---

# 拉片 → 反推分镜

**这份管「别人的片子是怎么剪的」**。本项目其余 skill 都在解决「我的片子怎么拍」，
这一个反过来：拿一条成片，量出它的节奏和镜头语言，喂回去。

| 要解决的问题 | 去哪 |
|---|---|
| 一条参考片有多少镜、每镜多长、什么景别运镜、说了什么 | **本 skill** |
| 拉出来的节奏参数（平均镜长、切次、景别占比）套到哪种片型 | `h3-genres` |
| 拉出来的分镜草稿怎么挑素材、写六段式提示词、出片 | `h3-director` + `h3-prompt-writing` |
| 某一镜的运动怎么写成 H3 能执行的约束 | `h3-camera` |
| 拉出来的表演细节（动作序列、视线）怎么写 | `h3-performance` |

---

## 前提：镜头边界是量出来的，不是看出来的

模型看视频最不可靠的就是报时间——「这个镜头大概 3 秒」和「2.97 秒」差的不是精度，
是这份表能不能用。所以划一条死线：

| 谁来定 | 什么 | 怎么定 |
|---|---|---|
| **代码** | 切点、时长、片长、帧率 | ffmpeg 场景分数曲线 + ffprobe，两位小数 |
| **代码** | 每镜的实测运动量 | 逐帧差分曲线的区间中位数（两端剔除，避开切点尖峰） |
| **代码** | 每镜的实测响度 | 音频 RMS 曲线的区间中位数（dBFS）——H3 音画一体，声音也是证据 |
| **模型** | 景别、类别、运镜、画面、声音内容 | 看联系表判断——**只有这些是模型的活** |
| **代码** | 判断对不对 | 15 道质量门，逐条对账 |

最硬的两道门：**运镜实测对账**——写「推/拉/摇/移/跟」但帧间差分接近 0，直接拦（这是模型拉片
最常见的幻觉；反向「写固定但实测很动」只提示，因为可能是主体在动）；**对话必有声**——
写「对话」但实测静音，直接拦。

脚本：`scripts/shot_study.py`，只用标准库，`python3` 直接跑；`-h` 看所有子命令。
下面 `<skill>` 指本目录。

**边界（不做的事）**：不做语音转写（台词靠画面上烧录的字幕读，读不到就写「（听不清）」）、
不做人脸识别与人物自动归并（`cast` 是人工编号）、不评价片子好坏、不剪辑不导出片段。

---

## Step 0 — 问清两件事

只要一个视频文件。问不到就按默认走并在汇报里说明：

- **拉全片还是拉一段**：全片是默认；只要某段就先用 ffmpeg 裁出来再拉。
- **拉来干什么**：仿写（重画面 + 运镜 + 声音，最后要 `export`）、定节奏（重时长 + 类别分布）、
  盘点素材（重产品镜与字卡）。表的结构一样，`note` 里多记什么不同。

## Step 1 — seed：量出底稿 ⛔ 切点在这一步定死

```bash
cd <输出目录>
python3 <skill>/scripts/shot_study.py seed <video> --track track.json --title "<片名>" > shots.json
```

stderr 会报：片长 / 帧率 / 分辨率 / 有无音轨、检测到几个切点、合并后几镜、平均镜长，
**以及换几档阈值分别会得到几镜**。先看这几行再往下走：

- 平均镜长十几秒、镜头数明显偏少 → 阈值高了（暗戏、慢片、同机位对话多的片子都要往下调）
- 镜头数比肉眼数的多出一截 → 阈值低了，或留到 Step 4 用 `recut --merge` 并

三条曲线（运动 / 响度 / 场景分数）已经在 `track.json` 里，**换阈值不用重跑 ffmpeg**：

```bash
python3 <skill>/scripts/shot_study.py cuts track.json --duration <片长>    # 一秒钟列出各档阈值的镜数
python3 <skill>/scripts/shot_study.py seed <video> --track track.json --threshold 0.15 > shots.json
```

底稿里 `start` / `end` / `seconds` / `motion` / `loudness` 已经填好，
`size` / `category` / `camera` / `frame` 是空的——**那四个空格子才是模型的活**。

## Step 2 — 抽关键帧与联系表

```bash
python3 <skill>/scripts/shot_study.py frames shots.json --video <video>
python3 <skill>/scripts/shot_study.py sheet shots.json --cols 4 --rows 6
python3 <skill>/scripts/shot_study.py sheet shots.json --cols 4 --rows 6 --pick b
```

每镜两张：`frames/S01a.jpg`（起手 15% 处）和 `S01b.jpg`（收尾 85% 处），四路并发抽。
联系表各拼一张大图（行优先，S01 在左上），**a 表看内容，b 表看运镜**——
同一格前后对照，取景变没变一眼就知道。

**先看联系表，再看单帧。** 一张联系表 = 24 镜，只在判不准的那几镜上回去看单帧。

## Step 3 — 逐批填四个字段

一批 ≤ 24 镜。每批读：`references/taxonomy.md`（词表 + 判据 + H3 英文对照，**照着填**）、
`references/reading-pass.md`（怎么看、怎么记声音、常见病）、这一批的底稿、a / b 两张联系表。

填的顺序 **景别 → 类别 → 运镜 → 画面**。运镜看 a/b 取景差 + 实测运动值，打架时**信实测**。
顺带记 `subjects` / `onscreenText` / `audio`——**给 H3 用的拉片，声音栏必须记**：
台词带说话人，没人说话就记是什么声（脚步、环境、配乐、音效），实测响度就在底稿里。

编辑 `shots.json` 时**只动那几个字段**：`start` / `end` / `seconds` / `motion` / `loudness` /
`seedCuts` / `meta` 是机器字段，改了就是伪造证据，门会点名。

## Step 4 — 补刀与并刀

场景检测必然在两处出错：叠化和暗场对暗场**漏刀**，手持晃动和闪光**多刀**。
a 帧和 b 帧根本是两个场景，就是漏刀的铁证。

```bash
python3 <skill>/scripts/shot_study.py recut shots.json --track track.json --suggest        # 列疑似漏刀的候选时刻
python3 <skill>/scripts/shot_study.py recut shots.json --track track.json \
  --split 63.5 --split 127.37 --merge 45.97 > shots.new.json && mv shots.new.json shots.json
```

`--suggest` 从场景曲线里找每镜内部分数最高、但没过阈值的时刻——只是候选，
**看画面确认了再 `--split`**。自动重编号、重算时长与两条实测值，补的刀记进 `manualCuts`。
边界没动过的镜头标注原样保留；**被拆被并的镜头标注清空并在 `note` 里写明出身**——
这两半是不是一回事，得重新看画面。改完重跑 `frames`（会覆盖整个目录），把清空的格子补上。

## Step 5 — validate ⛔ 不能跳

```bash
python3 <skill>/scripts/shot_study.py validate shots.json --track track.json --frames frames
```

15 道门全是代码：时间轴连续、时长自洽、镜号连号、三张词表、转场枚举、画面描述可核对
（12 字起 + 空话词表 + 不许「这个镜头…」开头）、画面描述不重复、主体对账、
**类别要有证据**（对话必须有台词、字卡必须有画面文字、反应必须写是谁、空镜里不许有人）、
**运镜实测对账**、**对话必有声**、**边界来自检测**（自己加的刀必须在 `manualCuts` 里）、关键帧齐全。

**有违规逐条修，改完重跑，直到通过。** 跳过的门会明说原因（没给 `--track`、没建 `cast`）——
**跳过不是通过**，汇报时要讲。「提示（不拦）」是需要人判断的地方：固定机位实测偏高，
多半是主体在动，也可能是你把一次缓推看漏了。

## Step 6 — 出报告

```bash
python3 <skill>/scripts/shot_study.py render shots.json --md --track track.json > shots.md
python3 <skill>/scripts/shot_study.py render shots.json --html --track track.json \
  --video <原片相对报告的路径> > shots-report.html
```

报告是**单文件交互页**（样式与交互来自 `scripts/report.css` / `report.js`，render 时内联，
三个文件要一起拷走），配色和本工作台一套、跟随系统深浅色：
播放器同步高亮当前镜头、镜头节奏带（宽 = 时长、深浅 = 景别）、可搜可筛可排序的镜头表
（列表 / 卡片、首尾关键帧并排、点图开大图）、分布、出场人物、质量门。
`--video` 指原片路径，观众也能在页面上现场选本地文件；`--lang en` 切英文界面
（运镜标签直接是 H3 官方英文词）。

## Step 7 — export：反推成分镜草稿（仿写时才做）

```bash
python3 <skill>/scripts/shot_study.py export shots.json > clips.json
```

按 H3 硬规格把镜头折成段：一段 ≤ 4 镜、≤ 15 秒，定场镜 / 淡入 / 叠化起新段，
单镜超过 15 秒拆成接力段（`chain: true`）。产物就是 `plan.clips` 的骨架：
`seconds` / `shots` / `chain` 已定，`beat` 里是这几镜的全部拉片信息（画面 + 人物 + 台词 +
声音 + 转场），`use` 和 `prompt` 留空，`source_shots` 记来源镜号。

接下来就是 `h3-director` 的常规流程：建项目 → 导入用户自己的素材 → 按 `beat` 挑 `use`
→ 逐段写六段式提示词（`beat` 里的运镜键名在 `taxonomy.md` 里有 H3 英文对照）→
`action=save` 写进 plan → `review.problems` 清零 → 出片。

## 汇报

一句话说清：**多少镜、平均镜长、每分钟切次、景别与运镜的大头、对话 / 反应占比、
最长和最短的镜头在哪、报告路径**；补了几刀并了几刀、哪几道门跳过了、哪几条提示需要人看，
明说。仿写任务再加一句：折成几段、几个接力段、总时长。

最终落地：

```
<输出目录>/
├── shots.json              ← 拉片主数据
├── track.json              ← 三条曲线（机器证据，别手改）
├── shots.md
├── shots-report.html       ← 双击就能开
├── clips.json              ← 仿写时才有：导演页分镜草稿
├── frames/                 ← S01a.jpg / S01b.jpg …
└── sheets/                 ← sheet-a01.jpg / sheet-b01.jpg …
```

---

## 边界

- **没有语音转写。** 台词只来自画面上烧录的字幕；没字幕的片子 `audio` 记「说话人：（听不清）」
  也算证据，`dialogue` 类别照样成立——但要在 `note` 里说明
- **实测运动不区分机位动还是主体动**，所以运镜门只拦「声称大动却实测不动」这一向；
  松紧调 `params.staticMaxMotion` / `busyMinMotion`
- **实测响度不区分人声还是配乐**，所以声音门只拦「声称对话却实测静音」这一向；
  松紧调 `params.silentMaxDb` / `loudMinDb`
- **场景检测不认叠化**：叠化段落切点取中点，`transitionIn` 写 `dissolve`
- **长片按章节裁段分次拉**：一部 90 分钟的片子能拉，但那是几十张联系表
- 报告要看视频得有原片：`--video` 指对路径，或在页面上现场选文件；报告本身不嵌视频数据

## 自测

```bash
python3 <skill>/scripts/selftest.py
```

不调模型、不碰 ffmpeg，几百毫秒跑完。**15 道门每一道都有击穿用例**——证明它真的会拦；
`recut` / `export` / `render` 也各有行为断言。改完脚本先跑这个。
