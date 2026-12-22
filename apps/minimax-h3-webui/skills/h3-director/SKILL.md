---
name: h3-director
description: MiniMax H3 本地参考生（Ref2VA）导演式出片——用一个素材库（人物/场景/运镜/音色）加一整个长剧本，自动分镜、按段挑素材、逐段写六段式提示词、批量出片、片段接力缝合、拼成成片。含参考图/视频/音频的全部硬规格与踩坑。触发词：参考生、Ref2VA、锁人物、多角色短片、导演模式、长剧本拆分镜出片、素材库生视频。
---

# MiniMax H3 参考生（Ref2VA）导演式出片

给**一个素材库 + 一整个长剧本**，产出多段连贯短片。与姊妹 skill 的分工：

| skill | 路线 | 一致性靠什么 |
|---|---|---|
| skill `h3-batch` | 一批互相独立的镜头（文生 / 关键帧图生），队列批量跑 | 首帧图锁死（人物姿态也被锁死） |
| **本 skill** | 直接参考生 r2v | 模型身份锁定（人物可自由运动、能锁音色） |
| skill `h3-prompt-writing` | —— | 提示词语法本身，六段式细则看它 |

**最大收益：省掉「每镜先生图」这一步**，且人物在镜头里可自由运动、换角度。

## 必守规则速查

每条后面是细节所在的分册。

**素材**（`references/specs.md`）
- 单段最多 9 图 + 3 视频 + 3 音频；素材库可以更多，每段只挑用得上的。参考 token 每步都参与采样，带得越多越慢。
- 参考图只提供身份，横图出竖片没问题；短边别小于出片短边；图上的标注文字导入前裁掉。
- 单段时长：**不开 Sage（默认）最长 15 秒**；开 Sage 时硬切 ≤12 秒、接力 11.33 秒。甜区 7–10 秒。
- 参考视频必须 24 fps，它的帧数要和出片帧数折算后一起算预算；超了不是灰噪，是 ComfyUI 进程崩。

**声音**（`references/voice.md`）
- 主角用参考音频锁音色，配角用**一字不差重复**的音色描述 + `(Sx)`；`(Sx)` 按首次发声顺序全片复用。
- 系列片让 H3 先给每个角色出一条中性试音，截成 `<Audio N>` 每段都带。
- 没人说话的段不挂音色参考（参考音频里的话会被念出来）。
- 默认一段一个人开口；给原声配音驱动时可以两人对话。

**接力**（`references/relay.md`）
- 只用于「同一镜头被切成几段」，换机位 / 景别 / 场景一律硬切，第 1 段永远不接力。
- 接力段：锁死光线亮度机位景别（照抄那句英文）、不写开头静默、每段重复写死景别、开口前先做 1 秒动作。
- 高频运动（飘动布料、舞蹈）别开接力。

**站位与机位**（`references/staging.md`）
- 先定死站位，每段重复写；机位靠图锁（尾帧当首帧锚点），不靠字。
- 用了机位锚点就别再挂空场景图；不入画的角色别放进这一段的人物列表。
- 说话的人脸要够大：全景图先裁半身当首帧。

**提示词**（skill `h3-prompt-writing`、`h3-performance`、`h3-camera`）
- 除 `<d>` 里的台词外全英文（中文会被念出来）；台词密度 > 4.5 字/秒体检提醒、> 6 拦下。
- 负向词分三类：状态类、风格类有效，物体存在类回避。
- 全片底噪用同一句英文锚句逐段照抄；配乐二选一：各段 `N/A` 后期统一铺，或段内统一描述，不许混用。

**出了问题**：按 `references/failure-ladder.md` 分类逐级升级；质检按 skill `h3-qc`。

---

## 二、编号必须按段算

单段最多 9/3/3，而素材库更大，所以**每段的编号表是这一段专属的**：`<Picture 1>` 在第 2 段和第 7 段可以指不同素材。

**铁律：写提示词时给 LLM 的编号表，和执行时装配工作流用的编号表，必须由同一个函数生成。** 两边各算一次必然错位。

编号顺序 = 该段 `use` 列表的顺序，按素材库顺序稳定排列，这样编号可预期。

---

## 四、标签体系两个易错点

**① `<Subject N>` ≠ `<Picture N>`。** 官方：*"If an image is used **only** to define a character, scene, costume, or style, **do not create a standalone picture entry**. Instead, cite the image source inside the corresponding `<Subject N>` definition."*

- `<Subject N>` = 可复用的视觉内容（人/物/场景/风格）—— **锁身份用这个**
- `<Picture N>` = 图**本身**当某镜的首帧 / 关键帧 / 构图锚点

正确：`<Subject 1> is the woman in <Picture 1>, long dark hair, beige cardigan.`

**② `<Video N>` 和 `<Audio N>` 各自独立编号**，同一个视频文件可以既是 `<Video 1>` 又是 `<Audio 2>`。

---

## 六、导演编排流程

```
素材库 → ⓪AI梳理 → ①拆分镜 → ②写提示词 → ③批量出片 → ④拼接成片
```

**⓪ AI 梳理素材**：逐份生成"短名 + 说明"。说明不是备注，是**写提示词的原料**——长相/场景结构/音色特征写清楚，模型才锁得住。本机 `claude -p` 可以在 prompt 里给图片**绝对路径**让它用 Read 真的打开看（实测能报出准确色值，不是编）；经 Harness 的 DeepSeek 目前只传文字，看不了图，只能按文件名推断。

**① 拆分镜**：LLM 决定拆几段、每段几秒几镜、**每段挑哪些素材**、**哪几段接力**。
- 期望总时长可选：填了按它分；**留空让 AI 自己决定**总长与段数
- 硬规则要喂进 system prompt：单段 2–15 秒（开 Sage 时 ≤12 秒）/ 最多 4 镜 / 负向词按三类分诊（`h3-performance/references/negative-to-positive.md`）/
  文字必崩 / 台词写 `<d>[Chinese] …</d>` / **除台词外六段全英文，中文会被念出来**

**② 写提示词**：每段按**该段自己的编号表**写成六段式。接力段要额外告诉 LLM"开头承接上一段最后一刻，不要重新交代场景、不要从静止起势"——正确的产出会写成 *"picks up mid-sentence inside an already-running long take"*、音频 *"no fade-in"*。

**③ 出片**：顺序跑，断点续跑（只补没出成的段），单段失败不中断整条流水线。接力段读上一段的 latent 槽位。

**④ 拼接**：ffmpeg concat，先试 `-c copy`，失败再重编码。

**失败了怎么办**：按类别走 `references/failure-ladder.md` 的阶梯——先分清是渲染失败 /
画面退化 / 身份漂移 / 说话人错乱 / 内容违规（**说话人错乱要排在画面类之前处理**），
每类逐级升级手段，同一段连续失败 2 次以上就停下来问用户，别无脑重试。

**每一步的产物都要可编辑再往下走** —— 分镜表的标题/秒数/梗概/提示词/用哪些素材/是否接力全部可改，确认无误再开跑。

**体检（`review`）是机器门，不是备注**：`GET /api/director` 的 `review.problems` 拦出片、
`notes` 只提醒。除素材引用 / 时长 / 接力那些结构项外，提示词正文也有几条是从文本里机械读出来
对账的——`[Shot k]` 从 1 起连号且 ≤ 4、和分镜表的镜头数一致、每个切镜头以官方格式
`At 00:0X.XXX,` 开头且时刻递增落在段内、关键帧对齐句的秒数不超过段时长、台词密度
（`<d>` 内中文字数 ÷ 秒）> 4.5 提醒、> 6 拦下。**改了秒数忘改提示词、加了一镜忘改分镜表，
这两类在几十段里肉眼看不出来，全靠它。** 每次结果记进 `outputs/.gates.jsonl`，
`GET /api/director/gates` 汇总哪道门最常响——那条对应的 skill 措辞就该改；从没响过的门要么
是死门、要么规则已内化。门的清单在 `director.GATES`，加门先登记；击穿用例在
`tests/test_director_review.py`，改了 `review` 先跑它。

---

## 七、环境与边界

- **权重不同**：参考生用 `minimax_h3_ref2va_*`，首尾帧用 `minimax_h3_fl2va_*`，两套**不能混用**。两档权重（21 GB 剪枝 / 34 GB 全参数），24 GB 显存跑得动全参数，高清下全参数只比剪枝档慢约一成。
- **加速档**：参考生试稿用 8 步 Turbo；参考生的 Pika 6 步档只测过一条（能用，更快）；带参考视频只开稀疏、别开 Sage。档位和耗时以总手册 §2.5 为准，旧时代的耗时公式在 `references/calibration.md`。
- 分辨率上限 1344×768（及各画幅等价面积），要更高走超分。
- 接力插件若用 `--base-directory` 启动 ComfyUI，必须装进那个 base 下的 `custom_nodes/`。
- **现成实现：本工作台的「导演」页**——这套流程就是它的操作逻辑，本 skill 相当于它的原理手册。

## 分册

| 文件 | 内容 |
|---|---|
| `references/specs.md` | 参考图 / 视频 / 音频的硬规格、时长上限、参考视频帧数预算、云端与本地差异 |
| `references/voice.md` | 锁音色三条路、配音驱动、台词配比、几个人开口、试音、音色泄漏、念错字 |
| `references/relay.md` | 片段接力：什么时候开、11.33 秒、三条提示词硬要求、景别漂移、吞字 |
| `references/staging.md` | 站位、机位锚点、场景图拉回全景、脸的像素 |
| `references/failure-ladder.md` | 失败分类与逐级升级手段 |
| `references/calibration.md` | 耗时标定（旧档位）与标定方法 |
| `references/timing.tsv` | 131 段耗时原始数据 |

## 出处

- ComfyUI 节点定义：`GET /object_info/MiniMaxH3ReferenceToVideo`（tooltip 由源码生成，数字以它为准）
- 官方 Ref2VA 指南全文：`skills/h3-prompt-writing/references/ref-en.txt`（341 行，写提示词时整份塞进 system prompt）
- ComfyUI 官方教程：https://docs.comfy.org/tutorials/video/minimax/minimax-h3
- 云端规格对照：https://morphic.com/resources/models/minimax-h3
