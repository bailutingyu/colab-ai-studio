---
name: h3-performance
description: MiniMax H3 的表演层手册——把抽象情绪翻译成模型能执行的可见动作序列、视线调度、口语化对白与停顿、肢体互动的可行性边界、第一人称 POV 与画外搭档、镜面反射安全。触发词：人物表演、微表情、憋笑、假生气、眼神、视线、演技、情侣互动、男友视角、女友视角、POV、第一人称、对白太书面、演得像偶像剧、人物很木、表情假。
---

# H3 表演层：让人物「演得像人」

四个姊妹 skill 解决的是**画面里有什么**，这一个解决**人物在做什么**。

| skill | 管什么 |
|---|---|
| `h3-prompt-writing` | 提示词语法、六段式、语言红线、说话人契约 |
| `h3-director` | 素材硬规格、编号、接力、耗时标定 |
| `h3-genres` | 片型：几段、每段多长、节拍怎么排 |
| `references/tempo-density.md` | 拍怎么铺进秒数：按段长给的时间轴模板，治「表演像慢放」 |
| `h3-camera` | 相机与运动的硬约束（表演之外那一半） |
| `ref-image-craft` | 参考图本身该长什么样 |
| **本 skill** | **人物怎么演**：微表情、视线、对白语感、肢体、POV |

**落笔位置**：本 skill 的产出几乎全部写进 `detailed_description` 的 `[Shot N]` 里，
少量写进 `subject_definitions`（一致性锁）和 `overall_soundscape`（表演伴生的声音）。

---

## ⚠️ 成色声明：这份手册的来源

本 skill 的**方法论骨架**来自外部 skill `reference-video-director`（面向 Seedance /
Hailuo / Kling / Veo 等**无声视频模型**的表演指导），**尚未在本地 H3 上做过对照实验**。
按 `h3-genres` 的惯例，标 ⚠️ 的条目是「提炼自外部、未本地实测」。

引用本项目自己实测结论的地方会标出日期和出处（说话人契约、负向词无效、字数配比等）。

**移植时做了三处必要改造，别退回原版**：

1. **原版整章负向清单在 H3 上是反效果** —— 见 §8 与 `references/negative-to-positive.md`。
2. **原版的密集来回对答冲我们的说话人契约** —— 但 POV 模式恰好命中我们的例外，见 §5。
3. **原版是给哑模型写的，没有声音层** —— H3 音画一体，每个微表情都该配一条声音，见 §1.3。

---

## 一、把情绪翻译成可见动作（本 skill 的核心）

### 1.1 反模式

```
✗ She gets angry.
✗ She becomes happy.
✗ He looks embarrassed.
```

模型拿到抽象情绪词只能给一张「表情包脸」——五官同时用力、幅度过大、像网红对镜头做表情。
**情绪必须写成一串有先后顺序的可见动作。**

### 1.2 动作序列库（直接粘进 `detailed_description`）

每条都是「起点 → 转折 → 落点」的三到五拍。按需截取，不必写满。

| 情绪 | 可执行的动作序列 |
|---|---|
| **假生气 / 憋笑破功** ⭐ | `her smile holds for one extra beat, then fades as the words land; her eyes narrow slightly, lips pressing together; one corner of her mouth almost lifts before she pulls it back down; she turns her face away, glances back, and finally her shoulders give her away as she breaks into a real smile` |
| **被戳中心事** | `her hands stop moving first, then her gaze drops to the table; she blinks twice, swallows, and lifts her chin before answering` |
| **强撑镇定** | `his jaw sets, fingers curling against his thigh out of frame; his breathing goes shallow and even; only the muscle at his temple moves` |
| **难以置信** | `her eyebrows lift and stay lifted; her mouth opens a fraction without sound; her head tilts a few degrees as she leans in` |
| **想说又咽回去** | `he draws a short breath and his lips part; then he closes them, exhales through his nose, and looks at the floor` |
| **强忍眼泪** | `she blinks rapidly and looks up at the ceiling; her throat moves once; she smiles too wide, and the smile shakes` |
| **迟来的醒悟** | `she keeps smiling for a full beat after he stops talking; then the smile empties out from the eyes first, mouth last` |
| **尴尬地想补救** | `he reaches halfway toward her shoulder, stops, and redirects the hand to the back of his own neck` |
| **不服气但认了** | `she rolls her eyes and looks away, then nods once, small and reluctant` |
| **偷偷得意** | `she keeps her expression flat, but her eyes flick up briefly and the corner of her mouth twitches` |

**三条使用规则：**

- **一段一个主情绪**，别在 6 秒里塞两条完整序列——模型会两条都演一半。
- **序列里的动作要有先后词**（`then` / `before` / `and finally` / `first … last`），
  没有先后词模型会把所有动作叠在同一时刻做。
- **落点必须能被看见**。`she feels relieved` 不行，`her shoulders drop and she exhales` 可以。

### 1.3 ⭐ H3 的红利：每个微表情配一条声音

外部的哑模型只能写画面，H3 音画一体——**表演的声音写在 `overall_soundscape` 里，
和画面动作同一拍落地，可信度是翻倍的**。

| 表演 | 配套写进 `overall_soundscape` |
|---|---|
| 憋笑 | `a short nasal exhale, then air escaping through her teeth as her shoulders shake` |
| 想说又咽回去 | `a small intake of breath that stops short, then a slow exhale through the nose` |
| 强撑镇定 | `her breathing goes deliberately slow and even, audible in the quiet room` |
| 强忍眼泪 | `a thick swallow, then an unsteady breath` |
| 手部互动 | `the friction of a sleeve, fabric shifting against bedding` |
| 转身 / 别开脸 | `hair brushing against her collar` |

**别在 `detailed_description` 里写声音，也别在 `overall_soundscape` 里写画面**——
两段各司其职，重复写会互相打架。

### 1.4 主动作带出来的连带动作：真实感的另一半

人做一个动作，身上的东西会跟着动：转头时碎发甩开又落回，抬手时手链往下滑，
低头时耳坠晃一下。不写的时候 H3 常常不给，画面会显得「人在动、身上的东西是贴图」（经验观察，没做写 / 不写的同 seed 对照）。
**每个主动作后面挂一两个连带动作，再在 `overall_soundscape` 配上对应的声音**（§1.3 的延伸）：

| 主动作 | 连带动作（写进 `detailed_description`，紧跟主动作） | 配套声音（写进 `overall_soundscape`） |
|---|---|---|
| 转头 / 回头 | `loose strands of hair swing out and settle back` | `hair brushing against her shoulder` |
| 抬手 / 挥手 | `the thin bracelet slides down toward her wrist bone` | `a faint metallic tick from the bracelet` |
| 凑近 / 前倾 | `her small earrings swing and catch the light` | — |
| 端起热饮 | `a thin curl of steam rises and drifts sideways` | `the soft clink of the cup leaving the saucer` |
| 坐下 / 挪身子 | `the cushion dips and the hem of her cardigan settles` | `the rustle of fabric against the sofa` |
| 走路 | `the strap of her tote bag bounces against her hip` | `light footsteps on the pavement` |

写法要点：

- **挂在主动作上，别单独成句。**写成 `as she turns, loose strands of hair swing out…`，
  不要另起一句「她的头发在动」——单独写会被当成一个独立事件，变成头发一直飘。
- **一个拍子最多一两个。**每件小东西都写，模型会把注意力分散到配饰上，主动作反而弱。
- **只写参考图 / 首帧里真有的东西。**没戴耳坠就别写耳坠，否则等于让模型凭空加一件配饰
  （和「物体存在类」负向词同一个坑）。所以 `subject_definitions` 里配饰要写全（§7.2），这里才有东西可挂。
- 速度照 `h3-camera` §2 锚定，发丝、蒸汽这类轻的东西默认写成慢而短，别让它们比主动作还抢眼。

---

## 二、视线调度（eye-line）

### 2.1 视线要动，且要服务情绪节拍

模型的默认行为是**让人物持续盯着镜头**，看久了像广告代言人。给一条视线路径：

```
looks at him → looks away → gaze drops → glances back → holds the annoyed face
→ the corner of her mouth betrays her → she meets his eyes again
```

写法（英文，可直接粘）：

```
Her eyeline shifts on each beat: she meets his gaze, then looks off to the left,
lets her eyes drop to her hands, steals a glance back at him, and only re-establishes
eye contact on the last line.
```

### 2.2 ⚠️ Ref2VA 里「看镜头 = 看谁」必须显式声明

参考生模式下模型不知道镜头代表谁。第一人称 POV 段落必须写死一句：

```
The camera occupies <Subject 2>'s point of view; when <Subject 1> looks into the lens,
she is looking at him, not at an audience.
```

不写这句，人物的眼神会在「看伴侣」和「看观众」之间漂。⚠️ 未本地实测，但成本为零。

### 2.3 眨眼与盯视：负向可以留，但视线路径更值钱

原版的 `No excessive blinking` / `No fixed staring` 属**状态类负向，在 H3 上是有效的**
（§8 的三分类）。所以不必删——但**只写负向是浪费**：

```
△ no excessive blinking, no fixed staring         ← 有效，但什么信息也没给
✓ She blinks naturally at a resting rate. Her eyeline shifts on each beat: she meets
  his gaze, looks away, lets her eyes drop, then steals a glance back.   ← 同时给了执行内容
```

**规律：能用一句正向把「该怎么做」说清楚时，就别只留一句「不要怎么做」。**

---

## 三、对白怎么写才像人说话

我们已有的是**量化约束**（`h3-genres`：6 秒段超过 4.5 字/秒开始赶；有台词段不超总时长一半），
这里补的是**质的写法**。

### 3.1 五条语感规则

1. **短句优先。** 一句话超过 12 个字就该考虑断成两句或删掉半句。
2. **允许说半截。** 「我不是那个意思，我是说——」比完整句更像真人。
3. **反应先于回答。** 人被问住时先「啊？」「……什么」再回答，别一问一答严丝合缝。
4. **潜台词 > 直白。** 情绪最好由动作承担，台词负责把话说得轻。
   核心口诀：`subtext > 直白情话`。
5. **⚠️ 装不下就删台词，绝不让人物加速念。** 这条和我们的 4.5 字/秒 是同一件事的两面：
   量化标准说「超了会赶」，这条说「超了该怎么办」——删句子，不是压缩语速。

### 3.2 停顿写在哪

`<d>` 通道里**不要**写省略号或括号提示（会被念出来或被当成文字）。停顿写在 `<d>` 外面的英文里：

```
✓ <Subject 1> (S1) says … <d>[Chinese] 我没生气。</d> She pauses for about a second,
  looking away, before adding <d>[Chinese] 真的。</d>
✗ <d>[Chinese] 我没生气……（停顿）真的。</d>
```

**社区流传的台词内联标签**（`<pause>`、`<long pause>`、`<whisper>` 等，写在 `<d>` 里面）：2026-11-27 本地
A/B 实测（同一句「我没生气。真的。」、同一种子、文生 480p Pika 6 步，四条对照）——标签**都没被念出来**，
转写和对照版一字不差，所以写了无害；但**也没测出作用**：两句之间的停顿四条都是 1.8 秒，`<whisper>` 版说话响度
和对照版持平，没变轻。样本小、对照版本身已有自然停顿，不能说标签完全无效，但**别依赖它们**——
停顿照上面写在 `<d>` 外面，耳语写进音色描述（`in a hushed whisper`）。

### 3.3 ⚠️ 语言红线复读

微表情、视线、动作序列**全部写英文**。只有 `<d>[Chinese] …</d>` 里的台词能是中文。
2026-08-15 实测：中文梗概写进 `summary`，成片里旁白把「开场无台词，只有键盘声」念了出来，
173 段全中、四部片重跑。详见 `h3-prompt-writing` 的语言红线。

---

## 四、肢体互动：按可行性挑，别按剧本挑

### 4.0 先过一道判据：这个动作在生活视频里常见吗

模型只会演它见过千万次的动作。写动作前先问一句：**上船、坐下、递东西、点头、回头、
抱紧、站起来、推开**——常见，放心写；**用工具挡住某物、微表情（睫毛颤）、以寸计的位移
（退了半寸）、三件物体的精确交互（脚勾箱停台阶边）、比喻性画面（像被雨攥住的影子）**——
生成必崩，改写或删。

| 写法 | 例子 | 生成结果 |
|---|---|---|
| ✗ 精确物理交互 | 行李箱撞上车门，钥匙串哗啦一响。他伸脚一勾，箱子稳稳停在台阶边 | 脚、箱、车门三物交互，必崩 |
| ✓ 常见动作的组合 | 他拎着行李箱走到车尾，她搭手帮他把箱子放进后备箱 | 拎、走、搭手、放下，全是常见动作 |

戏剧信息靠**常见动作的组合与时机**给，不靠动作本身的精巧。这条和 §一「把情绪翻译成
可见动作」是一件事的两面：情绪要落成动作，动作还得是模型会演的那种。
（外部经验，未本地实测；4.1 阶梯里「别碰」那一列用的是同一判据。）

### 4.1 可行性阶梯（⚠️ 排序提炼自外部经验，未本地实测）

| 稳 | 中等 | 别碰 |
|---|---|---|
| 扯袖口 / 拉衣角 | 轻捏脸颊 | 十指相扣 |
| 推开对方的手 | 拨开额前碎发 | 复杂手势（比心、数数、打手势） |
| 抱枕头 / 拉被子 | 点一下鼻尖 | 两人同时操作同一件小物 |
| 用手挡镜头 | 短暂拥抱 | 接住抛来的东西 |
| 身体前倾 / 后仰 | 手背碰手背 | 手指穿过对方头发 |

**一段最多一个肢体互动**，且要写清**进出画面的路径**——手从哪进画、停多久、从哪出去。

**本地实测补充（2026-11）**：

- **坐姿下的「跳起来」会悬空**：盘腿坐着写 `bounces up onto her knees`，结果保持盘腿姿势悬空 20 厘米。
  要写「全程坐在垫子上，臀部不离垫」，把兴奋放到上半身和表情。
- **动作被前景挡住等于没演**：「手按胃」被腿上的笔记本挡住，重拍也没用。关键动作设计在不被遮挡的位置。
- **「手里还拿着东西」靠写「双手已空」压不住**：把东西转到另一个主体身上（狗叼着跑远），一次就好。
- **起身、坐下写成步骤**，并说明家具不动：`plants both hands on the armrests, slides forward, stands; the chair does not move`。

### 4.2 手部：这几条恰好落在「物体存在类」，必须改正向

原版的 `No extra hands` / `No malformed fingers` / `No hand penetration` 约束的是
**某个东西出不出现**，属三分类里唯一要回避的那类（§8）——写了等于把「多余的手」
送进模型的注意力。改成正向：

```
✓ Her hand enters frame from the lower right, five fingers clearly separated,
  makes contact with his sleeve, rests there for a beat, and withdraws the same way.
✗ No extra hands, no malformed fingers, no penetration.
```

**降低难度比修复更有效**：手部动作难写好，那就少写、写慢、写大。
一只手做一件大幅动作，永远比两只手做精细动作稳。

---

## 五、⭐ 第一人称 POV 与画外搭档（本 skill 最值钱的一节）

### 5.1 POV 写法

「男友视角」这类第一人称：**搭档的脸永远不入画**，可以出现手、前臂、袖口、
虚化的肩膀边缘。写成正向的存在声明，而不是「不要拍到他」：

```
The camera is <Subject 2>'s point of view, handheld at his eye height with a slight
natural breathing sway. Of him, only a forearm and the edge of a sleeve enter frame
from the lower right when he reaches toward her; the rest of him stays behind the lens.
```

**镜头别乱动**：轻微手持呼吸感即可。禁用（正向说法：不要写这些运镜词）快速推拉、
环绕、MV 式运镜、每句台词一个切。

### 5.2 ⭐⭐ POV 正好破解「一段一个说话人」的限制

这是外部 skill 和我们实测结论**严丝合缝**的一处，值得单独记：

我们的硬规则是**一段有且只有一个人开口**（2026-08-16 实测，J 片 28 个有台词段逐段转写：
单说话人段台词全念到 **17/17**，多说话人段 **10/11**，丢的那段是两字短句被整句吞掉）。
所以两人对答必须拆成「A 镜 → 反应拍 → B 镜」三段。

但我们同时记过**一条例外**（2026-08-17，手持自拍短片，单段 12 秒塞 6 句一问一答、
39 字、3.25 字/秒，**一句没吞、字数差 +0**），成立条件是：

> 真正致命的不是「一段里有两个人说话」，而是「一段里有两张嘴要对口型」。
> **只要另一个人是画外音，风险就小得多。**

**第一人称 POV 天然满足这个条件**——搭档的脸本来就不入画。所以：

| | 同框两人对答 | POV + 画外搭档 |
|---|---|---|
| 画面里的嘴 | 2 张 | **1 张** |
| 是否必须拆段 | **必须拆** | **可以不拆** |
| 单段能塞几句 | 1 句 | 实测 6 句 / 12 秒可行 |

写法照抄那次成立的三条对冲：

1. **把搭档写成明确的画外人**：
   `The off-screen partner (S2), never visible in frame, answers …`
2. **句间显式衔接**，不留空白：整体写 `the lines land on top of each other with no pauses`，
   句与句之间写 `cuts in immediately` / `answers straight away`。
3. **她不说话的每一刻都写满正向动作**（眼神上抬、手停住、拍拍口袋找东西、脸红），
   空白时间一秒都不留给模型自由发挥。

> **样本只有一条，别当保票。** 拿不准就退回拆段——拆段永远是安全的那条路。

### 5.3 说话人参考图排第一位

有台词的段，说话人的参考图放 `use` 列表第一个（官方明确要求，零成本）。
POV 段里画外搭档如果有音色参考音频，一并带上锁声线。

---

## 六、反射面安全（原版最实用的一条冷门规则）

场景里有镜子、玻璃、屏幕、水面、金属面时，模型有概率把**本不该出现的东西**画进反射：
拍摄者的脸、手机/相机/设备、第三个人。POV 片尤其致命——搭档的脸从镜子里漏出来，
整个第一人称就穿帮了。

**正向写法**（别写 `No camera operator in the mirror`）：

```
The mirror on the left wall reflects only the empty doorway and the lamp behind her;
its geometry matches the room, and the reflection stays consistent with her position
throughout the shot.
```

**更省事的做法：选场景图时就避开大面积反射面。** ⚠️ 未本地实测反射穿帮率，
但选图规避是零成本的——和我们「选场景图前先放大看角落」是同一类操作
（`h3-genres/references/short-drama.md` 的水印/招牌坑）。

---

## 七、一致性锁：写进 `subject_definitions` 的逐项清单

`ref-image-craft` 管的是**图该怎么拍**，这里管的是**提示词里怎么把图上的信息锁死**。
参考图给了身份，但**提示词不复述，模型仍会漂**。

### 7.1 人物（逐项写，别只写「和参考图一致」）

脸型 · 五官比例 · 眼 · 鼻 · 唇 · 眉 · 发型 · 发色 · 肤色 · 成年年龄感 · 体态比例

```
<Subject 1> is the woman in <Picture 1>: an adult woman with a soft oval face,
straight dark shoulder-length hair parted slightly off-center, thin arched brows,
and warm fair skin. Her face, hair, and proportions stay exactly as in <Picture 1>
through every shot.
```

### 7.2 服装（连续场景内不换装）

衣型 · 颜色 · 材质 · 肩带 · 袖 · 领口 · 下装 · 鞋 · 配饰

```
Her outfit is from <Picture 2>: a cream ribbed knit top with long sleeves and a round
neckline, worn with light grey drawstring trousers; she wears the same outfit,
unchanged, for the entire scene.
```

### 7.3 场景（空间锚点）

房间形状 · 床/沙发/桌 · 窗 · 窗帘 · 镜 · 灯 · 门 · 大件家具位置 · 光向 · 时段

```
The room is from <Picture 3>: a small bedroom with a window on the left wall,
sheer curtains half drawn, a low bed against the right wall and a warm floor lamp
in the far corner. The furniture positions and the light direction stay fixed;
the space never becomes a different or larger room.
```

#### 7.3.1 参考生里，把场景升格成一个主体，用道具清单锁住

上面那种写法锁得住房间格局，锁不住**桌上、架上那些小东西**——参考生会把它们换样、挪位或者干脆省掉。
场景来自参考图（或场景就在人物图的背景里）时，**给它单独一个 `<Subject N>`**，三处配合写：

1. **`subject_definitions`：逐件列道具**，5–8 件，每件带颜色 / 材质 / 位置（左 / 右 / 身后 / 台面上）。
   挑画面里**看得见、有辨识度**的，不列「一些装饰品」这种虚词。

   ```
   <Subject 2> is the small home studio in <Picture 1>: a pegboard wall with coiled cables
   on the left, a walnut desk with a mint-green desk lamp, a stack of three hardcover books,
   a cactus in a terracotta pot by the window on the right, and a framed seascape print
   above the desk.
   ```

2. **`retention_analysis`：把同一份清单再点一遍名**，标 `fully_preserved`：

   ```
   <Subject 2> (appears in [Shot 1]): fully_preserved - the pegboard and cables, walnut
   desk, mint-green lamp, book stack, potted cactus and seascape print are retained.
   ```

3. **`detailed_description`：按人物的相对位置把道具摆一遍**——谁在她身后左边、谁在右边、
   台面上有什么。动作要碰到的道具（要端的杯子、要指的那盏灯）**必须在这里点到**，
   否则动作没有落点，模型会临时变出一个。

人物仍然是 `<Subject 1>`；一张图里同时有人和场景时，两个主体都指向同一个 `<Picture 1>` 即可。
多段换场景时，每段的场景主体按那一段的图重写，别沿用上一段的清单。

> 2026-11-30 本地实测：r2v + Pika 6 步 4 段（每段一张图、人和场景同图），按这三处写，
> 清单里的道具逐段对照全部保留，没有换样或丢失；动作要用到的杯子、灯都在原位被用上。

> **接力段每段都要重复写这三块**——接力锁得住内容，锁不住景别和造型
> （`h3-director/references/relay.md`「接力锁得住内容，锁不住景别」）。

---

## 八、负向词要分诊，不是全删

外部教程的 `No XXX` 清单在 H3 上既不能照抄、也不能一刀切删掉：**状态类**（`no mouth movement, no lip movement`）和
**风格类**有效，**物体存在类**（不要文字 / 不要多余的人）回避——它会把概念引进画面，还会留下叙事空白让模型补出含糊人声。
逐条分诊、改写对照、实测证据全在 **`references/negative-to-positive.md`**（全项目的唯一出处）。

---

## 九、改写用户已有提示词的操作顺序

用户带着一份自己写的提示词来时，**保住他的故事**，按这个顺序动刀：

```
保留故事内核
→ 删冗余对白（先删，不要压语速）
→ 加停顿
→ 加视线变化
→ 加微表情序列
→ 修物理连续性（手/服装/空间）
→ 降狗血（去掉偶像剧腔和霸总台词）
→ 把难做的动作换成好做的（§4.1 阶梯）
→ 负向清单正向化（§8）
→ 中文只留在 <d> 里（§3.3）
```

**不要因为「我能写得更好」就重写用户有特色的设定**——只在它和用户自己声明的约束冲突时才改。

---

## 十、交稿前的表演层自查

- [ ] 每段的主情绪都写成了**有先后顺序的动作序列**，不是抽象情绪词
- [ ] 每个微表情都在 `overall_soundscape` 里配了一条声音（§1.3）
- [ ] 主动作挂了一两个连带动作（发丝 / 配饰 / 衣摆 / 蒸汽），只挂图里真有的东西，并配了声音（§1.4）
- [ ] 视线有路径，不是全程盯镜头；POV 段声明了「看镜头 = 看谁」
- [ ] 台词字数 ÷ 段秒数 ≤ 4.5 字/秒；超了是**删句**不是加速
- [ ] `<d>` 外面没有中文；停顿写在 `<d>` 外
- [ ] 一段一个肢体互动，写清了手的进出路径
- [ ] 同框两人对答的段已拆开；未拆的段搭档确为画外音（§5.2）
- [ ] 场景有反射面的，写了正向的反射内容声明
- [ ] `subject_definitions` 里人物/服装/场景三块逐项写全；接力段每段重复
- [ ] 参考生段的场景单独成一个 `<Subject N>`，道具清单在 `retention_analysis` 和 `detailed_description` 里各出现一次（§7.3.1）
- [ ] **全文把负向句摘出来逐条分诊**（§8）：状态类/风格类留下并配正向，物体存在类删掉改正向
- [ ] 有同框第二人的段，写了那句「非说话人闭嘴」的状态类负向
