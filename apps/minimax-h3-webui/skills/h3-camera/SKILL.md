---
name: h3-camera
description: |
  H3 的运动与镜头行为控制层：把「慢一点」「有电影感」这类形容词，翻译成模型真能执行的
  硬约束——相机契约、速度的物理锚点与时间锚定、画面分区规则、对焦事件序列、负空间命名。
  写 detailed_description 里的相机与运动部分时用它。
  不包含运镜动作词表（在 references/base-en.txt §4.3）和景别/光影/情绪词表（在
  h3-prompt-writing/references/shot-vocab.md）——这里讲的是怎么把那些词组织成可执行的约束。
  要「定格环绕 / 子弹时间、镜头绕人转一整圈」时别写运镜句，用 §九 的 360° 环绕预设
  （references/orbit-360.md）。
---

# H3 运镜与画面控制

## 这份文档补的是哪一层

写运动时有三层，本项目原来只有前两层：

| 层 | 在哪 |
|---|---|
| 运镜动作词（Zoom / Push / Pan / Truck / Tilt / Arc / Tracking / Static / Shake…＋幅度＋速度） | `h3-prompt-writing/references/base-en.txt` §4.3 |
| 景别 / 机位 / 反射面 / 光影 / 情绪 / 时段 | `h3-prompt-writing/references/shot-vocab.md` |
| **把这些组织成模型能执行的硬约束** | **本文档** |

一句话概括这一层要干的事：**模型理解物理、几何、序列和约束，不理解形容词。**
「缓慢优雅地移动」对模型是噪声；「10 秒走完一整圈，像时针那样」是指令。

---

## 一、相机契约：先把相机定死，再写别的

模型会把相机当成一个有自主意识的角色——你不定义它，它就即兴发挥。所以
`detailed_description` 里**相机的行为要第一个交代，并且写成规则而不是描述**。

四种典型契约：

```
The camera holds completely static for the entire shot, with no pan, no zoom and no drift.
The camera pushes in slowly and continuously, about a ten percent change in framing across the whole shot.
The camera drifts with a single handheld sway, organic and unhurried, without any cut.
```

第四种是**人物自己举着拍**（自拍、vlog、边走边拍），见下面 §1.1。

要点：

- **静止是要专门声明的**，不写＝模型自己决定动不动。本项目实测里很多「画面莫名飘」
  都是因为压根没写相机。
- 一段只给**一条主相机指令**。写了 push-in 又写 pan、两条都铺满全段，模型两个都做一点，出来是晃。
  **允许的叠法只有一种：全段一个底子 ＋ 一个限定时段的小动作。**底子是静止或手持轻晃，
  小动作必须写明落在哪一段时间、幅度多大，例如：

  ```
  The frame sways slightly with her breathing for the whole shot.
  During the final second the camera eases in a little closer, small in amplitude and slow.
  ```

  两条在时间上不重叠，模型不会同时做两件事。常用在台词说完的收尾拍：底子保持、最后一秒轻推，
  给剪辑点留一个「落下来」的感觉。**中段不要再插第二个小动作**，多了又回到晃。
- 接力段（`chain=true`）**每段都要把相机契约重写一遍**——和景别一样，接力锁不住相机。
  这条与 `h3-director/references/relay.md` 的接力三条硬要求同源。

### 1.1 人物自己举着拍：把「谁拿着、哪只手、手臂从哪进画」写死

自拍 / vlog 镜头里，相机就是人物手里的手机。只写 `selfie` 不够——模型不知道相机在谁手上，
就容易自己补：多出一只手、举机的手臂忽长忽短、或者在画面外再安排一个拍摄者。
把相机的物理来源写成一句话，这些就都有了着落：

```
A handheld selfie medium close-up: <Subject 1> holds the phone in her left hand at arm's
length, a little above eye level, and her outstretched left arm enters from the lower-right
corner of the frame and stays there for the whole shot.
```

四个要素缺一不可：**哪只手 · 伸多远 · 镜头高度（略高于眼睛最常见）· 手臂从哪个角入画**。
写完再配一条手持底子（`the frame sways slightly with her breathing and shakes a little`），
有需要再按上面的规则在最后一秒加一个小动作。

动作设计上的连带规则：

- **举机那只手不再分配任何动作**。挥手、指东西、拿杯子全交给另一只手——表演层
  「一只手做一件事」的可行性规则（`h3-performance` §4.1）在自拍里是硬约束。
- 边走边拍写成 `she starts walking slowly along the pavement, the frame bobbing gently with
  her steps and the background sliding past behind her`，晃动来源说清是步子，不是相机自己晃。
- 镜头略广角（`a slightly wide front-camera lens`）放在风格句里，近处手臂的透视会更像手机拍的。
- 接力段每段都要重写这一句，和其他相机契约一样。

> 2026-11-30 本地实测：r2v + Pika 6 步，16:9 高清 8 秒单人自拍段 4 条（卧室 / 厨房 / 咖啡店 / 街边），另有 1 条 i2v 对照同样成立，
> 按上面四要素写，手臂全程在声明的那个角，空手完成挥手、端杯、指方向、遮阳，没有多手、没有第二个拍摄者。

---

## 二、速度：物理锚点 ＋ 时间锚定，永远别单独写「慢」

`slow` / `fast` / `gentle` / `subtle` 单独出现时，等于没写。两个手段配合用：

**物理类比**给质感，**时间锚定**给精度。

```
Her hand rises like dust suspended in honey, completing one full arc across the entire eight seconds.
The smoke crosses the frame at the pace of a clock's minute hand, never accelerating.
```

常用锚点见 `references/motion-anchors.md`。写的时候注意三件事：

- **比喻里的名词会被画出来**（实测 `like ducklings` 让一排图标真变成了鸭子）。所以**时间锚定优先**；
  用物理类比时，挑画面里本来就有、或者不可能被画出来的东西（「像分针一样匀速」），
  别引进新物件（蜂蜜、羽毛、水母）。

- **时间锚定必须落在本段真实秒数上**。H3 一段 2–15 秒，写「across the entire 20 seconds」
  模型无法执行，写「across the entire 5 seconds」才有意义——**改段长时记得回来改这句**。
- **每个会动的元素各给一个锚点**。主体一个，次要运动（布料、烟、头发、粒子）各一个。
  只锁主体不锁次要运动，是「人物动作对了但背景乱飘」的常见原因。

> 高频运动的元素（飘动布料、大幅手势）**不要开接力**——这是本项目实测结论
> （见 `h3-director`），和这里的速度锚定是两件事，别混。

---

### 两种会出事的运镜（实测）

- **升降、弧形镜头会让前景物体变形**：竖版寺庙片里香炉在 crane up 过程中逐渐变成了小亭子。
  前景有重要物件时，改成「机位固定、只缓慢上摇，物件全程完整在画内、形状大小不变」。
- **图生一推到特写就容易漂脸**：图生只钉第 0 帧，推近后五官全靠模型补。锁人物的段别推特写，
  保持首帧的机位（过肩、中景），或者改走参考生（`h3-director/references/staging.md` §五）。

---

## 三、空间分区：把画面切成有名字的区域，逐区给规则

不要笼统说「构图干净」。把画面切开，每块单独下规则：

```
The left third of the frame stays in deep shadow with no light and no movement.
All action is contained in the right two-thirds.
The foreground plane carries only the drifting particles; the subject never enters it.
```

常用切法：`left / center / right third`、`upper / lower half`、
`foreground plane / midground / background`。

这一招在 H3 上尤其值：它是音画一体模型，画面越有明确的空间秩序，
声源的方位感（脚步在左、门在右）越稳。

---

## 四、对焦：写成事件序列，不要写成静态属性

「浅景深」是属性，模型只会给你一个从头糊到尾的背景。要让景深**发生**，写成因果链：

**trigger → shift → state → return → repeat**

```
Focus opens on her eyes. As the foreground branch crosses the lens plane, focus shifts onto
the branch and her face softens into warm bokeh. The branch drifts past and focus breathes
back to her eyes. This cycle repeats twice across the shot.
```

可用词：`shallow depth of field`、`rack focus`、`focus breathes back`、
`bokeh silhouette`、`lens plane crossing`、`anamorphic rendering`。

**H3 独有的用法**：对焦事件可以配声音。焦点切到前景树枝时，让树叶的窸窣声同时抬起来——
这是单模态视频模型做不到的，写进 `overall_soundscape` 里和画面对齐。

---

## 五、负空间：空的地方也要命名

画面里空着的区域，如果不说，模型倾向填满它。把「空」写成刻意的决定：

```
The left two-thirds is a deliberate void — an active darkness, not an empty background.
```

比起「不要在左边放东西」（物体存在类负向，无效且有害，见 §六），
「左边是刻意的暗部重量」是模型能执行的正向描述。

---

## 六、H3 与通用运镜方法论的三处差异（照搬别的模型教程会翻车）

网上大量运镜方法论是为 Seedance / Kling / Wan 写的。有三条**不能照搬到 H3**：

### 1. H3 没有负向提示词输入

通用方法论里「把相机规则在 negative prompt 里再强化一次」是核心手法。
**H3 做不到**——它是蒸馏模型、CFG=1、走 `BasicGuider`，工作流里根本没有负向输入口
（见 `workflow.py` 的节点说明）。

替代做法，按本项目的三类分诊（`h3-performance/references/negative-to-positive.md`）：

| 想禁止的东西 | H3 的写法 |
|---|---|
| 相机乱动 | 正向写死契约：`The camera holds completely static…`（§一） |
| 左边不要有东西 | 改写成正向的空间规则：`The left third stays in deep shadow…`（§三、§五） |
| 嘴不要动 | 这条**可以**用负向：`no mouth movement, no lip movement`，正负配对写 |

### 2. 坐标控制（`[L,T,W,H]` / bbox）不适用于 H3

有一类方法论用归一化边界框控制主体位置和撞击点。**H3 官方从未提供这个机制**：
官方提示词指南（`h3-prompt-writing/references/ref-en.txt`，341 行）和官方 H3 专用 skill 里，
`coordinate` / `bounding box` / `bbox` 命中数都是 **0**。

H3 描述位置用自然语言（官方原话是 `position in the frame`）：
`in the lower left of the frame`、`entering from frame right`、`at the center of the doorway`。
写坐标字符串进去，模型只会当作无意义 token。

### 3. H3 是音画一体的

通用方法论只管画面。H3 每一条运镜/对焦/速度决策都可以在声音上有对应
（推近时环境声收紧、摇到窗边时雨声变大）。这层收益别浪费——写法见
`h3-prompt-writing/references/audio-design.md`。

---

## 七、这些信息写进六段式的哪一段

| 内容 | 落点 |
|---|---|
| 相机契约、空间分区、对焦序列、负空间、速度锚点 | `detailed_description` |
| 对焦/运镜引起的声音变化 | `overall_soundscape` |
| 主体在画面里的位置与首次出现 | `detailed_description`（首次出现时按 `<Subject N>` 规范写） |
| 与参考素材的位置关系 | `retention_analysis` |

六段式本身见 `h3-prompt-writing/SKILL.md`，别在这里重复。

---

## 八、一个填完的例子

10 秒，参考生，固定机位人物特写：

```
detailed_description:
[Shot 1] The camera holds completely static for the entire shot, with no pan, no zoom and
no drift. A medium close-up frames <Subject 1> against the rain-streaked window, her head and
shoulders occupying the right two-thirds of the frame; the left third stays in deep shadow
with no light and no movement, a deliberate void rather than an empty background. She lifts
her chin like something rising through water, completing the movement across the first three
seconds and then holding still. Loose strands of her hair drift at the pace of smoke in
still air, never faster. Focus opens on her eyes; as a rain droplet runs down the glass in
the foreground, focus shifts onto the droplet and her face softens into warm bokeh, then
breathes back to her eyes as the droplet leaves the frame. This cycle happens twice.

overall_soundscape:
A steady low room tone runs underneath the entire shot. Rain against the glass sits close and
even; as focus moves to the droplet the rain detail lifts slightly, then settles back.
```

对照检查：相机契约 ✓ 空间分区 ✓ 负空间命名 ✓ 主体速度锚定（3 秒内完成）✓
次要运动各自锚定（发丝＝静止空气里的烟）✓ 对焦事件序列 ✓ 声音跟着对焦走 ✓

---

## 九、定格环绕一整圈：不写，用预设

用户要「时间冻结、镜头绕人转一圈」「子弹时间」「360° 展示这个人」时，**别在提示词里写
`360-degree orbit`**——H3 基座做不到：只给首帧会漂走回不来，首尾帧给同一张图时干脆不动。

工作台有现成的 `orbit360` 预设（社区效果 LoRA，本地实测成立）：

```json
POST /api/generate
{"preset": "orbit360", "preset_tier": "final", "first_frame": "<上传后的图片名>"}
```

- `final` = 全参数 28 步（4090 768² 3 秒 138 秒），交付用；`draft` = 叠 Turbo 8 步（59 秒），先看转不转得好。
- 提示词、画幅（768²）、时长（3 秒）、主模型都被预设接管，不用也不该自己写；出片自动去音轨。
- 首尾帧几乎一样，可循环、可多段串接；导演页（参考生）接不了，要单条直出后拼进成片。
- 选图、实测数据、和 `bullet_time` embedding 的区别、未测清单：`references/orbit-360.md`。

---

## 来源与验证状态

五支柱的框架来自 MiniMax Design 官方 Skill 市场的 `cinematic-motion-language`
（通用多模型方法论）。本文档做了三处改造才落地到 H3：去掉对 negative prompt 的依赖、
剔除不适用的坐标控制、补上音画一体的写法。

⚠️ **验证状态**：§一（相机契约必须写、接力段要重写）和 §六.1（H3 无负向输入）
是本项目实测结论；§二～§五的写法尚未在本地做 A/B 对照，属于方法论移植，
按 `h3-genres` 的惯例标注待验证。
