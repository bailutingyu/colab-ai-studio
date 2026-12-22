---
name: h3-prompt-writing
description: 写 MiniMax H3 视频提示词——文生 T2VA、图生 I2VA、首尾帧 FL2VA、尾帧 L2VA、参考生 Ref2VA 五种玩法的结构（三字段 / 六段式）、台词 <d> 通道与说话人编号、语言红线（除台词外全英文）、音色句与底噪锚、配乐策略、运镜与镜头语言词表、关键帧对齐句、参考素材标签、画面文字两阶段写法。写或改任何 H3 提示词前先读。触发词：写提示词、H3 提示词、prompt、六段式、台词怎么写、<d> 标签、音色描述、环境音、配乐、运镜词、关键帧对齐、画面文字。Writes MiniMax H3 prompts for T2VA, I2VA, FL2VA, L2VA and Ref2VA.
---

# H3 Prompt Writing

## Workflow

1. Identify the input mode: T2VA, I2VA, FL2VA, L2VA, or full-reference Ref2VA.
2. For base text/keyframe modes, read `references/base-en.txt` and follow its final prompt structure.
3. For full-reference mode, read `references/ref-en.txt` and follow its six-section rewrite format.
4. Preserve the exact field names, section order, labels, and timing notation from the selected guide.

## Base Modes

- T2VA: build the full audiovisual timeline from text.
- I2VA: start from the first frame and develop forward from it.
- FL2VA: describe the continuous path between the first and last frames.
- L2VA: infer a plausible opening and converge to the supplied last frame.

**图生三种（I2VA / FL2VA / L2VA）：不要重述首帧里已有的东西。** 人物长相、衣服、发型、背景首帧已经定了，
提示词只写一句「从 <Picture 1> 开始」，其余字数全给接下来发生的事：动作、表情变化、运镜、声音。
重述外貌不加分，还会和首帧打架、挤掉动作描述。

Use `integrated_multimodal_description`, `overall_soundscape`, and `non_diegetic_music` in the order shown in `references/base-en.txt`.

## Full-Reference Mode

Ref2VA rewrites use `subject_definitions`, `summary`, `retention_analysis`, `detailed_description`, `overall_soundscape`, and `non_diegetic_music` in that order. Reference labels stay consistent across all sections.

Read `references/ref-en.txt` for label rules, retention analysis, and complete examples.

**场景也当主体写**：场景来自参考图时，给它单独一个 `<Subject N>`，在 `subject_definitions` 逐件列 5–8 件有辨识度的道具（颜色 / 材质 / 位置），
`retention_analysis` 再点一遍名，`detailed_description` 按人物的相对位置摆一遍——只写「房间和图里一致」锁不住小道具。
写法和例子见 `h3-performance` §7.3.1。人物自己举机拍的段，相机写法见 `h3-camera` §1.1。

## ⚠️ 语言红线：非台词位置一个中文字都不能有

六段里，**只有 `<d>[Chinese] …</d>` 内的台词、以及画面上真实存在的文字**可以是中文。
其余全部写英文——`subject_definitions` / `summary` / `retention_analysis` /
`detailed_description` 的叙述部分 / `overall_soundscape` / `non_diegetic_music` 一律英文。

**违反的后果不是"模型看不懂"，而是它把那些中文当台词念出来。**

**想让动作卡在某句台词上时，也别在 `<d>` 外照抄中文**：写 `on "先看症状" her eyebrows lift` 一样会出事。
用时间点（`at 00:03.500 her eyebrows lift`）或英文意译（`as she mentions checking the symptoms first`）。

> 2026-08-15 实测（173 段全中，四部片受损）：用生成器批量写提示词时，
> 把中文分镜梗概插进了 `summary` 段——
> `[reference generation] 深夜空办公室，苏晚独自改方案。开场无台词，只有键盘声。`
> 成片里旁白真的念出了"开场无台词，只有键盘声"。**连"无台词"三个字都被读了出来。**

机制：`<d>` 是唯一的发声通道，描述性文字只要待在英文里就只是视觉指令
（官方说法："only `<d>[language] text</d>` becomes spoken"）。裸露的中文没有这层保护，
模型只能按它最像的东西处理——像台词。

**批量生成提示词时必须加一道机械校验**（人眼在几十段里发现不了）：

```python
import re
body = re.sub(r'<d>.*?</d>', '', prompt, flags=re.S)   # 挖掉台词通道
assert not re.search(r'[一-鿿]', body), "非台词位置出现中文，会被念出来"
```

## 用户侧提示词 vs 六段式改写（别混淆两套体系）

官方给终端用户的公式是 `完整提示词 = 参考素材说明 + 核心创意 + 画面过程说明`，
素材用 `@图片1` / `@音频2` 这种标记，整段可以是中文。

而 `references/ref-en.txt` 是 **Rewrite Output Format**——**扩写之后**的格式，
用 `<Picture N>` / `<Subject N>`、六段、全英文。本项目直接产出六段式，
等于**代替系统扮演那个扩写器**，所以适用的是后者那套规矩（包括英文红线）。
看到官方示例里满屏中文提示词时别动摇，那是扩写前的输入。

## 声音的三条锚（都靠"一字不差重复"生效）

**词库与配方见 `references/audio-design.md`**：音色分类词表、十条成品音色句、
三轴错开分配法、环境音分层写法、情感节拍→配乐配方、事后铺 BGM 的 ffmpeg 全套。

正文只留必须每次遵守的三条：

**① 音色锚**。句式固定，15–22 词，选定后**一字不差复用**：

```
<Subject N> (Sx) says in a <音高><质感> <性别> voice <年龄>, <语速>, with <情绪基调>,
<d>[Chinese] 台词</d>
```

> **跨段真正锁住声线的是这句描述，不是 `(Sx)`。** 每段是一次独立生成，
> 第 5 段的 S1 对模型来说和第 1 段的 S1 毫无关系——`(Sx)` 只管段内消歧、
> 兼作我们自己的记账。所以宁可音色句写长些，也绝不能各段改写措辞。

**② 底噪锚**（容易被忽略的坑）。配乐可以事后铺，**环境音不能**——它和画面动作绑死。
各段各写各的 room tone，拼起来底噪会一段一个色。做法：先定一句全片底噪锚句，
每段照抄，再各自追加本段的近景动作声。

**③ 配乐策略二选一，不许混用**：

| | A · 段内全 `N/A`，拼接后铺一条 | B · 段内出配乐 |
|---|---|---|
| 连续性 | 100% 连续，可整体换曲不重跑视频 | 乐句必断，只是风格不跳 |
| 适用 | **对白片、长片的默认** | 全片单一情绪的短片 |

段内已经出了配乐、事后又铺一条 = 两层音乐打架。官方对此有明文规定：
**禁止逐镜生成 BGM**，全片拼完后配一条连续的，并在对白与重要音效下压低。

## 镜头语言与风格锚点

**取词表见 `references/shot-vocab.md`**：景别 / 机位 / 光影 / 情绪 / 时段五维的中英对照、
自然句组装法、以及八种视觉风格的成品英文锚点句。（运镜不在那里，见 `base-en.txt` §4.3；把运镜组织成硬约束的方法在 `h3-camera`。）
画面里真要出现文字时，见 `references/text-on-screen.md`——直接写引号文字实测会崩。

官方还给了 10 个**特效 embeddings**（子弹时间、楚门的世界、四季流转…），提示词里一个词换一套运镜 / 特效，见 `references/effect-embeddings.md`。

两条最值钱的：

- **给光源指名道姓**：`lit only by the desk lamp / the neon sign / the phone screen`
  比任何抽象光影词都稳。
- **全片共用一句风格锚点，一字不差**。`ref-en.txt` §5.2 规定 Ref2VA 的风格开场写在
  `[Shot 1]` 之前——把同一句复制进每一段，全片调性才不会逐段漂。这和接力段
  「照抄那句锁光线的英文」是同一个道理，只是适用范围推广到全片。
  **媒介要正向声明（`live-action`），但不要写 `NOT anime` 这类列表**——撞负向红线。

## 实测补充的写法细节

- **图生（I2VA / FL2VA / L2VA）别再描述首帧里已有的东西**：长相、衣服、场景首帧已经定了，
  提示词字数留给接下来发生的动作、运镜和声音。开头一句保持句即可。
- **提示词里出现的每个名词都可能被画出来**，比喻也一样（`like ducklings` 让图标变成了鸭子）；
  写「没下雪」会招来雪。不想出现的东西只字不提，比喻换成纯动作描述。细节和更多证据见
  `h3-performance/references/negative-to-positive.md`。
- **媒介词正向声明**：写实片的锚句别带 `3D CG`（特写时会漂成卡通），写 `a real photographed woman`。
- **台词别贴着第 0 秒开口**：段一开头就说话容易吞字或被截，先给半秒到一秒的动作或表情再开口
  （接力段尤其明显，见 `h3-director/references/relay.md`）。社区经验是第一句台词放在 1 秒之后。
- **人数写死用正向计数**：`exactly one woman`、`only these two people in the room`，能治分身和复制体。
- **社区流传的台词内联标签**（`<pause>` / `<long pause>` / `<whisper>`）本地实测不会被念出来，但也没测出效果，
  别依赖；停顿写在 `<d>` 外面（`h3-performance` §3.2）。
- **提示词写成纯文本**：别用 `**粗体**`、标题这类 markdown 记号。社区反映星号会干扰文本编码器解析，
  本地没有单测，但写成纯文本没有任何代价。

## Output Rules

- Write rewrite sections in English; preserve dialogue, lyrics, and visible scene text in their
  original language. **See the language red line above — this is the single most expensive rule to
  get wrong.**
- Describe each shot by composition, subjects, environment, actions, camera, sound, and the exact point where referenced content appears.
- Avoid plot summaries, unresolved reference labels, and timing that does not match the requested duration.
- **`[Shot 1]` 不带时间戳**，从 `[Shot 2]` 起才写 `At 00:0X.XXX,`。
- **第一句台词不早于 1 秒**（`At 00:01.000` 之后）：开头先给半秒到一秒的动作或表情。贴着 0 秒开口容易吞字。
- **不想出现的东西只字不提**：别写 `no one else appears`、`no other people`、`no text`——这是物体存在类负向，
  会把概念引进画面。人数要锁就正向写 `exactly one woman`、`only these two people`。
- **⚠️ 说话人契约：一段里有且只有一个人开口，其余人整段闭嘴。**（默认硬规则）

  MiniMax 官方 Skill 把「角色串戏、口型错乱」列为当前视频模型**最高频的失败**，
  并用四层防御堵它。**唯一的例外是配音驱动给的是原声对话**（原片音轨、真人对话录音）：
  模型照音频分配口型，单段两人对话实测成立（`h3-director/references/voice.md` §3.5）。
  其余情况照抄这几条：

  1. **两人对答必须拆**：A 镜（A 说完，其他人嘴闭）→ 反应拍（不说话的人反应，嘴闭）
     → B 镜。**反应拍永远是独立一段**，不许塞进对白段里。
  2. **非说话人要显式闭嘴**，正向＋负向配对写：
     `<Subject 2> listens without speaking, her reaction carried by her eyes and jaw;
     no mouth movement, no lip movement, no speech-related micro-motion.`
     这句负向是官方称为"最有效的单一干预"的那句，照抄即可（定案见 `h3-performance/references/negative-to-positive.md`）。
  3. **旁白段同理**：画外音期间画面里的人也必须闭嘴，并且要写清他们的表情变化路径
     （眉毛/眼神/下颌），否则画外音一响，画面里的人看着像死了。
  4. **说话人的参考图排在该段 `use` 列表第一位**（零成本，官方明确要求）。

  **实测代价不是"口型变差"，是直接吞台词**（2026-08-16，J 片 28 个有台词段逐段转写）：

  | | 台词全部念到 |
  |---|---|
  | 单说话人段 | **17/17** |
  | 多说话人段 | **10/11** |

  丢的那一段是 `(S3) 画外音说「解法。」→ (S2) 答「金银花配甘草……」`，
  转写从 0.00 秒直接是 S2 的答句，**S3 那两个字整句没出声**。
  三重不利叠加：多说话人 ＋ 画外音 ＋ 两字短句。样本还小，但方向明确——
  **短的那句最容易被吞，而对答里先开口的往往正是短句。**

  **非要在一段里对答怎么办**（2026-08-17，一次成立的例外）：复刻一条手持自拍
  短片时，拆成 6 段硬切会把「一镜到底」的质感切没，所以退回单段 12 秒、
  塞进 6 句一问一答（39 字，3.25 字/秒）。**结果一句没吞，字数差 +0。**
  三条对冲同时用上的：

  1. **另一个人始终不在画面里** —— 写成 `The off-screen speaker (S2), a man never
     visible in frame, says …`。画面里只有一张嘴要调度，口型冲突就不存在了
  2. **句间显式衔接**，逼出快节奏、不留空白：整体写 `the lines land on top of each
     other with no pauses`，每句之间写 `cuts in immediately` / `answers straight away`
  3. **她不说话的每一刻都写满正向动作**（眼神上抬、僵住、拍肩找东西、脸红），
     空白时间一秒都不留给模型自己发挥

  **样本只有一条，别当保票。** 但可以看出：真正致命的不是"一段里有两个人说话"，
  而是"一段里有两张嘴要对口型"。**只要另一个人是画外音，风险就小得多。**
  同框两人真的互相说话，仍然照拆不误。

  **推论：第一人称 POV 天然满足这个条件**——搭档本来就不入画。这条例外因此
  对 POV 片型是常态而非特例，写法三条对冲见 `h3-performance` §5.2。
- **台词长度要能装进这一段。** 5 秒的镜头塞不下一大段话；实测 6 秒段超过约 4.5 字/秒
  就开始赶。先按秒数配字数，再写台词。
- **给每份参考素材一个明确的职责**——官方手册把"素材上传了但没说用途"直接列为
  最常见的坑之一。官方给的用途分类可以照着挑：人物参考（锁脸/形象）、物体参考、
  场景参考、关键帧、音色参考、故事板、风格参考、构图参考、动作参考、运镜参考、
  音频复用 / 音频部分复用、视频编辑。写法：
  `<Subject 1> is the woman in <Picture 1>: …` 之后在 `retention_analysis` 里
  写清是 `fully_preserved` 还是别的关系。社区指南的等价说法是
  "Image 1 defines the character's face and hairstyle; Image 3 defines the environment"。
