# 外部负向清单 → H3 三类分诊表

外部 skill `reference-video-director` 的 `Negative Constraints` 一章共 25 条，
面向 Seedance / Kling 等模型写成一刀切的 `No XXX` 列表。

**在 H3 上不能一刀切照抄，也不能一刀切全删。**

依据是本项目 2026-08-15 的定案（读完 MiniMax 官方 Skill 全文后判的，依据与对照实验见文末）：
**负向词按作用对象分三类，两类有效、一类回避。** 原先笼统说的「负向词无效」已被推翻。

---

## 目录
- 先分诊，再改写（三类判断标准）
- 逐条对照：状态类 / 风格类 / 物体存在类 / 该走字段的 / 身份服装场景
- 音频负向：唯一还没定案的灰区
- 交稿前的机械自查
- 更多实测证据（no snow 招雪、比喻入画、正向计数、媒介词）
- 依据与对照实验（2026-08-15 定案）

## 先分诊，再改写

| 类别 | 判断标准 | 结论 | 处理 |
|---|---|---|---|
| **状态类** | 约束的是**身体/物件的运动状态**（动不动、变不变） | ✅ **有效，官方最推崇的一招** | **正向＋负向配对写**，别只写负向 |
| **风格类** | 约束的是**整体质感/表演腔调**（像什么、不像什么） | ✅ **有效** | 正向为主，负向做保险 |
| **物体存在类** | 约束的是**某个东西出不出现在画面里** | ⚠️ **回避使用** | 改写成正向；不想要的东西**只字不提** |

**物体存在类是最反直觉的一条。** 想要「画面里没有第三个人」，正确做法不是写
`no extra people`——写了反而把「第三个人」这个概念送进模型的注意力。正确做法是
**什么都不写**，只把该在的人写清楚。官方也从不用负向压文字，他们靠架构：
分镜标签渲染前剥离、QC 把「残留字幕」列为交付红线。

**物体存在类的真正代价不是无效，是留下叙事空白**（2026-08-16 实拍）：
一个 6 秒段台词只有 7 个字，剩下 4.5 秒写的全是「她不做什么」，
结果模型自己接了 2.5 秒含混人声，换 seed 照样出现。**否定句不给模型可演的东西。**

---

## 逐条对照

### ✅ 状态类 —— 保留负向，但必须正向＋负向配对

| 原版负向 | H3 写法 |
|---|---|
| `No excessive blinking.` | `She blinks naturally at a resting rate` ＋ 需要时补 `no rapid blinking` |
| `No fixed staring.` | **换成视线路径更好**（信息量更大）：`Her eyeline shifts on each beat: she meets his gaze, looks away, lets her eyes drop, then steals a glance back.` |
| `No disappearing hands.` | `The hand rests there for a beat, then withdraws the same way it entered` ＋ `the hand stays continuously visible while in frame` |
| （原版没有，**必写**）| **非说话人闭嘴**：`<Subject 2> listens without speaking, her reaction carried by her eyes and jaw; no mouth movement, no lip movement, no speech-related micro-motion.` |

> 最后那条是**整个负向体系里最值钱的一句**：官方称之为对抗角色串戏最有效的单一干预，
> 一句话把「嘴动」重复三遍。本项目独立得出过同样结论
> （`h3-genres/references/ad.md` §五），两边撞上，放心用。
> **POV 片型里画外搭档不入画，这句就不需要**——没有第二张嘴要管。

### ✅ 风格类 —— 有效，正向为主、负向做保险

原版这四条**不必删**，但单写负向浪费了机会——正向那句才携带信息。

| 原版负向 | H3 写法（正向在前，负向可留） |
|---|---|
| `No exaggerated facial acting.` | `Her expression changes are small and slow, carried mostly by the eyes and the corners of the mouth`（＋可留 `no exaggerated facial acting`）|
| `No influencer-style acting.` | `She behaves as if unaware of being filmed` |
| `No idol-drama acting.` | `The two behave like partners who have known each other a long time: casual proximity, half-finished sentences, unhurried reactions` |
| `No melodramatic romance.` | `The emotional beat stays understated; the reaction is visible in behavior rather than stated in dialogue` |

> 官方 3d-animation 风格锁里有整段负向约束，papercraft 更是专设一步
> 「始终输出反向提示词块以保护画风」共 17 条——风格类负向在官方体系里是标配。
> **唯一的例外是媒介声明**：写 `live-action` 是对的，
> 但 `NOT anime, NOT cartoon, NOT 3D render` 这种**列举具体物件/媒介**的写法要删，
> 它已经滑到物体存在类去了（见 `shot-vocab.md` §三注意 1）。

### ⚠️ 物体存在类 —— 一律改写，不想要的只字不提

| 原版负向 | H3 正确做法 |
|---|---|
| `No extra people.` | **不写**。改成正向的存在声明：`Only <Subject 1> is in the room.` |
| `No visible camera operator.` | **不写**。改用 POV 正向声明：`The camera is <Subject 2>'s point of view; of him, only a forearm and the edge of a sleeve enter frame from the lower right.` |
| `No visible recording equipment.` | **不写**。同上——把镜头的身份说清楚，设备就没有出场理由 |
| `No partner face in mirrors…` | **不写**。改成正向的反射内容声明：`The mirror reflects only the empty doorway and the lamp behind her; its geometry matches the room.` |
| `No extra hands.` | **不写**。改成：`Her hand enters frame from the lower right, five fingers clearly separated` |
| `No malformed fingers.` | **不写**。上面那句「五指分明」同时解决多手和畸形，不需要第二条 |
| `No hand penetration.` | **不写**。改成接触关系：`Her fingers make contact with the surface of his sleeve and rest on it` |
| `No subtitles unless requested.` | **不写**，连「文字」二字都不要出现。字幕/字卡/品牌名一律 ffmpeg 后期加 |
| `No text unless requested.` | 同上。**也不要安排文字特写构图**——这是构图层面的自律，不是提示词里的一句话 |

> 手部还有一条比措辞更管用的：**降低难度**。一只手做一件大幅动作，
> 永远比两只手做精细动作稳。可行性阶梯见 SKILL.md §4.1。

### 🔄 该走字段或后期工序的，别写成句子

| 原版负向 | H3 正确做法 |
|---|---|
| `No background music unless requested.` | `non_diegetic_music` 字段填 `N/A`。**这是填字段，不是写句子**。长片默认各段 `N/A`、拼接后统一铺一条并做 ducking——策略二选一不许混用 |
| （原版没有，H3 需补）| **环境音必须逐段写满，别留空**。全片底噪用同一句英文锚句逐段照抄——配乐能事后铺，环境音不能 |

### 🔀 身份 / 服装 / 场景 —— 不是负向问题，是信息量问题

| 原版负向 | H3 正向复述 |
|---|---|
| `No face identity drift.` / `No face swapping.` | `<Subject 1>'s face, facial proportions, and features stay exactly as in <Picture 1> in every shot.` 多角色时逐一映射到各自的 `<Picture N>` |
| `No hairstyle changes.` | `Her hair stays the same length, cut, and parting throughout: straight, dark, shoulder-length, parted slightly off-center.` |
| `No outfit changes.` | `She wears the same cream ribbed knit top and light grey trousers, unchanged, for the entire scene.` |
| `No sudden makeup changes.` | `Her makeup stays as in <Picture 1>: bare skin with a soft neutral lip.` |
| `No unexplained age changes.` | `She is an adult woman in her late twenties, and reads the same age in every shot.` |
| `No random scene changes.` | `The furniture positions and the light direction stay fixed for the whole shot.` |
| `No jumpy continuity.` | 写清动作从哪开始、经过什么、在哪结束——连续性靠描述连续动作实现 |

> 这一组严格说属状态类（负向本身不算无效），但**正向复述明显更优**：
> 负向只说了「不要变」，正向同时把「是什么样」告诉了模型。
> 逐项清单（脸型/五官/发/肤色/年龄/体态、衣型/颜色/材质/领口/下装/鞋/配饰、
> 房型/家具/窗/灯/光向/时段）见 SKILL.md §7。

---

## 音频负向：唯一还没定案的灰区

上面的三分类是就**视觉**判的。音频类负向（抑制某种声音）
观察到似乎有效，但**尚未定案**。

**当前保守做法**：优先用「把该有的声音写满」来挤掉不想要的声音；
实在需要时才写一句音频负向，并把效果记回本文件。

---

## 交稿前的机械自查

```python
import re
body = re.sub(r'<d>.*?</d>', '', prompt, flags=re.S)   # 挖掉台词通道

# ① 中文红线：非台词位置出现中文会被念出来（2026-08-15，173 段全中）
assert not re.search(r'[一-鿿]', body), "非台词位置出现中文"

# ② 负向分诊：把所有负向摘出来人工过一遍，逐条判它属于哪一类
for m in re.finditer(r'[^.;]*\b(?:no|not|never|without|avoid)\b[^.;]*[.;]', body, re.I):
    print(m.group().strip())
    # 状态类 / 风格类 → 留着，但确认配了正向那半句
    # 物体存在类     → 删掉，改写成正向
```

**别用正则自动删负向**——三类靠语义区分，机器判不了，只能靠这个清单人工过。

---

## 更多实测证据（2026-09 ～ 11）

- **「no snow」把雪招进画面**：写「还没下雪 / no snow」的两段都在几秒内下起雪、屋顶变白；连风格句和环境音锚句里的
  `winter` 都要删，只写正向状态（`dark grey tiled roofs, bare brown willow branches, dry stone paths, clear lavender sky`）才干净。
  生图模型也一样。这是「物体存在类会把概念引进画面」最直接的一次验证。
- **比喻也会被画出来**：`waddle across the desktop like ducklings` 让一排图标真变成了橡皮鸭。提示词里出现的每个名词都可能入画，
  `like a …` / `as if …` 里不想出现的东西换成纯动作描述。
- **人数用正向计数写死，不算负向**：`exactly one woman` / `the one and only fox` / `only these two people in the room` 能治分身和复制体
  （同类同框、转到背面时最容易长出第二个）。这是正向声明数量，和「不要第三个人」是两回事。
- **媒介词要正向声明**：写实人物的锚句里带 `3D CG`，一到特写 + 夸张表情就整段漂成卡通。去掉这个词，改成
  `a real photographed woman` 并在特写处加真皮肤句（`real skin pores, real hair strands, natural human proportions`）可锁回写实；别写 `NOT anime`。

---

## 依据与对照实验（2026-08-15 定案）

**✅ 已定案：负向词按作用对象分三类。**（2026-08-15，依据 MiniMax 官方 Skill 实证）

原先笼统写"负向词无效"，与外部指南冲突。读完官方 Skill 全文后可以判了——
**争的不是同一件事**：

| 类别 | 例子 | 结论 |
|---|---|---|
| **状态类** | `no mouth movement, no lip movement, no speech-related micro-motion` | **有效，且是官方最推崇的一招**——被称为对抗角色串戏最有效的单一干预，一句话把"嘴动"重复三遍。**必须正向＋负向配对**（"靠眉眼下颌传情" ＋ "无口型变化"） |
| **风格类** | 不要塑料 CG 皮肤 / 不要真人写实 / 不要僵硬姿势 | **有效**。官方 3d-animation 的全局风格锁里有整段负向约束；papercraft 更是专设一步「始终输出反向提示词块以保护画风」，17 条 |
| **物体存在类** | 画面不要出现文字 / 不要招牌 | **回避使用**。官方从不用负向压文字——他们靠架构：分镜标签渲染前剥离、QC 把"残留标注/字幕"列为交付红线。我们实测也无效，维持改写成正向约束 |

状态类那条本项目独立得出过同样结论（早期广告片「正向为主 ＋ 官方防开口负向短语」），两边撞上，可以放心用。

**物体存在类真正的代价不是"无效"，是留下叙事空白**（2026-08-16 实拍补充）。
一个 6 秒段只有 7 个字台词（1.17 字/秒，甜区是 3–4.5），台词之后整整 4.5 秒
写的全是「她不做什么」：

```
She does not add a qualifier, does not glance toward another room,
does not do any of the things people do when they are lying about this.
```

结果模型在台词后**自己接了 2.5 秒含混人声**，转写成一串无意义汉字。
**换 seed 重跑照样出现**——不是随机幻觉，是那 4.5 秒压根没给它可演的东西。

改写三处就治好了（一次通过）：

1. 否定改成她实际在做的事：`holds his gaze steadily, hands still at her sides,
   and lets the pause sit longer than is comfortable`
2. 补一句**状态类**锁嘴（这类有效，见上表）：`both of them keep their lips closed,
   no mouth movement, no speech-related micro-motion`
3. 给同框另一个人也安排无声动作：`lets his eyes wander once across the room and
   brings them back to her`

**别把这条推广成规律——当天做的对照实验推翻了它。** 起初以为「低密度 ＋ 物体存在型
否定」就会长出人声，全库扫出 38 个这样的段，抽 18 段做三组对照：

| 组 | 台词外人声 |
|---|---|
| 低密度 ＋ 否定（高风险组） | **0/8** |
| 低密度、无否定 | 0/5 |
| 高密度（≥3 字/秒） | 0/5 |

**三组都是零。** 所以这两段是个例，不是系统性问题，那 38 段不用批量返工。
（第一轮跑出过"命中"，是比对逻辑把同音字当成了外来内容——`卖尘系`＝「脉沉细」、
`苏婉`＝「苏晚」。判据不对，结论就是假的。）

**能确定的只有**：这两段换 seed 无效、改写提示词一次就好。所以遇到某一段
反复长出人声时，按上面三步改写值得一试；但没必要预防性地全库改。

