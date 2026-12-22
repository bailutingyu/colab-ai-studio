# 声音设计词库

查阅型文档。音色句公式与三条纪律在 `SKILL.md` 正文，这里放词表和配方。

词表提炼自 MiniMax 官方 671 条音色目录与影视配乐 skill；已按本地 H3
（音画一体、无独立 TTS、无 voice_id 克隆）改写。标注 **[推]** 的是推断，未经实测。

---

## 一、音色描述

### 句式

```
<Subject N> (Sx) says in a <音高><质感> <性别> voice <年龄>, <语速>, with <情绪基调>,
<d>[Chinese] 台词</d>
```

控制在 15–22 词。每段都要重复，太长会挤占动作描写的篇幅 **[推]**。

### 分类词表

| 维度 | 可用英文 |
|---|---|
| **性别年龄** | young / youthful / boyish / girlish；in her early twenties、in his forties、in her seventies；middle-aged；mature；elderly / aged / weathered；child voice around eight |
| **音高厚度** | high-pitched, high and airy, light, bright, mid-range, rounded, full, deep, low, booming, resonant, thin, shrill |
| **质感（干净）** | smooth, silky, velvety, warm, rich, clear, crisp, clean, polished, refined, magnetic |
| **质感（粗粝）** | husky, raspy, gravelly, gritty, rough, throaty, grainy, weathered, textured, hollow, dry, nasal, metallic |
| **语速节奏** | slow and deliberate, unhurried, measured, steady, well-paced, an easy conversational pace, fluid, brisk, quick and reactive, punchy, clipped, rapid-fire, lazy cadence, halting, hesitant |
| **情绪基调** | calm, composed, sincere, earnest, caring, tender, warm, cheerful, upbeat, playful, mischievous, wry, dry, detached, cool, aloof, weary, resigned, melancholic, anxious, tense, urgent, defiant, commanding, authoritative, intimidating, condescending |
| **口音** | neutral accent, standard Mandarin, northern-accented Mandarin, a distinct British delivery, a Southern drawl |
| **特殊质感** | breathy, airy, whisper-soft, whisper-close, trembling, tremulous, smoky, sultry, exaggerated, theatrical, sing-song |

### 十条成品句（直接粘进 `(Sx) says` 后）

| 角色型 | 英文 |
|---|---|
| 年轻女性 | `in a clear, bright young female voice in her early twenties, light and slightly breathy, at an easy conversational pace, with a warm sincere tone` |
| 成熟女性 | `in a low, smooth female voice in her late thirties, velvety with a faint smoky edge, unhurried and measured, with composed restraint` |
| 老年女性 | `in a thin, weathered elderly female voice in her seventies, soft and slightly tremulous, slow and unhurried, with a gentle worn warmth` |
| 年轻男性 | `in a bright, clean young male voice in his early twenties, light with a slight huskiness, quick and reactive, with an earnest open tone` |
| 中年男性 | `in a deep, warm male voice in his forties, rounded and lightly grainy, steady and deliberate, with grounded calm authority` |
| 老年男性 | `in a low, gravelly elderly male voice in his seventies, husky and textured, slow and deliberate, with a dry unhurried warmth` |
| 旁白腔 | `in a deep, resonant off-screen narrator voice, smooth and unhurried, measured and rhythmic, with detached cinematic calm` |
| 反派腔 | `in a low, cool male voice in his forties, smooth with a hard metallic edge, slow and lazily paced, with quiet condescending menace` |
| 童声 | `in a high, light child voice around eight years old, thin and airy, quick and bouncy, with unguarded excitement` |
| 气声耳语 | `in a soft, breathy female voice in her twenties, whisper-close and finely textured, very slow, with hushed intimacy` |

> 句里的年龄要和该角色参考图的**视觉年龄一致**，否则模型可能顺着音色描述把脸也改老改嫩 **[推]**。
> 拿不准就删掉 `in her seventies`，只留 `elderly`。

---

## 二、多角色怎么不撞

### 三轴错开

> 任意两个角色至少在 **2 个轴**上不同；**同性别 ＋ 同年龄段**的两人必须**三轴全不同**。

- 音高：high / mid / low
- 语速：slow-deliberate / moderate / brisk
- 质感：smooth-clean / textured-grainy / breathy-airy

3×3×3 = 27 格，五个人一定分得开。先让主角占最对味的格子，配角避让。

### cast sheet（写进 plan，别只存在脑子里）

| 角色 | Sx | 音高 | 语速 | 质感 | 参考音频 | 固定音色句 |
|---|---|---|---|---|---|---|
| 女主 25 | S1 | mid-high | moderate | clear / breathy | ✅ Audio1 | （成品句 #1） |
| 男主 30 | S2 | low-mid | moderate | warm / rounded | ✅ Audio2 | （#5 改 thirties） |
| 母亲 55 | S3 | mid | slow | warm / grainy | ❌ | （#3 改 fifties） |
| 反派 40 | S4 | low | slow-lazy | smooth ＋ metallic | ❌ | （#8） |
| 旁白 | S5 | low-mid | unhurried | smooth / resonant | ❌ | （#7） |

三条来自官方的纪律：

- **旁白音色不得与任何角色重叠**——它是全片基准音，要耐听。
- **参考音频（6 路：3 独立 ＋ 3 视频音轨）优先给主角，以及三轴上最容易撞的那一对。**
- **只有从不在同一段出现的配角**才可以共用同一句描述 **[推]**。

### 试音段门控

正式跑长片前，每个说话角色跑一条 **2 秒、低步数**的测试段（一段一人一句）。
听着像了就**换轴**（改语速档或质感档），**别去微调形容词**——微调基本无效 **[推]**。
我们的成本是渲染时间，不是 API 额度，这道门很便宜。

---

## 三、环境音 `overall_soundscape`

### 边界

只写**贯穿全片的环境音 ＋ 物理动作声**。台词、歌唱、与某个镜头同步的音效留在
`detailed_description`。角色**能听见**的音乐（收音机、街头乐队）属于这里，不属于
`non_diegetic_music`。

### ⚠️ 声景也是动作指令：画面改了，声景必须一起改

H3 音画一体，`overall_soundscape` 不是给画面配音，是**和画面同等级的生成条件**。
声景里写「行李箱撞上车门时钥匙串哗啦一响」，模型就会把撞击演出来——哪怕
`detailed_description` 已经改成了他把箱子稳稳放进后备箱、没有任何撞击。改提示词时最容易漏的就是这一段：动作改了三处
（描述、台词、素材说明），声景还停在旧版本，成片里多出一个谁也没写的动作。

自查：动作节拍改过之后，把声景逐句读一遍，**每一个动作声都要能在描述里找到对应动作**；
找不到的删掉或改掉。（外部经验，机制与本项目「非台词位置的中文会被念出来」同源——
凡是写进提示词的都会被演出来。）

### 四层写法：按"连续 → 间歇"排，用位置词表明相对响度

```
overall_soundscape: A continuous low room tone with a faint ventilation hum forms the bed.
Close-miked cloth rustle and slow footsteps on tile sit clearly above it. Muffled traffic
passes at the edge of the mix beyond the window, with an occasional distant elevator chime.
```

| 层 | 位置词 |
|---|---|
| 底噪 | `forms the bed` / `continues throughout` |
| 近景 | `sits clearly above it` / `close-miked` |
| 远景 | `at the edge of the mix` / `muffled` / `distant` |
| 点缀 | `an occasional …` |

**别写 dB**（H3 不吃数字），**别用负向说"没有音乐"**（去配乐是 `non_diegetic_music: N/A` 的活）。

---

## 四、配乐 `non_diegetic_music`

### 三要素缺一不可

乐器编制 ＋ 速度 ＋ **动态发展**。第三个最容易漏——明确说"要涨"还是"不涨"：

```
non_diegetic_music: A restrained solo-piano score at a slow tempo, with sustained low cello
underneath and no swell.
```

### 情感节拍 → 配方

| 节拍 | 乐器 | 速度 | 动态 |
|---|---|---|---|
| 紧张 | tremolo strings, low brass, timpani | 中速渐快 | 渐强 |
| 浪漫 | piano, acoustic guitar, soft strings | 慢 | 平稳柔和 |
| 喜剧 | pizzicato, xylophone, light percussion | 中快 | 跳跃 |
| 揭秘 | full orchestra, choir accent, piano hit | 突变 | 静→爆 |
| 打斗 | percussion-heavy, brass, electric guitar | 快 | 持续高能 |
| 背叛 | solo cello, minor piano, sparse | 慢 | 稀疏冰冷 |
| 重逢 | strings ensemble, piano, gentle choir | 中速渐快 | 渐强暖化 |
| 牺牲 | full orchestra, solo violin, choir | 中 | 宏大悲壮 |
| 回忆 | music box, piano, soft strings | 慢 | 轻柔飘渺 |
| 决心 | drums, brass, driving strings | 中→快 | 层层递进 |

### 题材 → 乐器调色板

古装言情 `古筝/二胡/笛/琵琶＋弦乐＋钢琴`｜都市甜宠 `ukulele/木吉他/轻打击/glockenspiel`｜
霸总 `大钢琴/全编管弦/电子节拍`｜悬疑 `low synth drone/小调稀疏钢琴/反向音效`｜
复仇 `电吉他/重鼓/铜管/战鼓`｜仙侠 `古琴/箫/琵琶/合唱/空灵 pad`｜
年代谍战 `爵士三重奏/弱音小号/打字机节奏/收音机噪声`｜家庭 `木吉他/钢琴/柔弦/口琴/八音盒`｜
喜剧 `拨弦/木琴/大号/拍手/滑哨`｜军旅 `军鼓/铜管群/合唱/军号`

速度桶：极慢 40–60 / 慢 60–80 / 中慢 80–100 / 中 100–120 / 中快 120–140 / 快 140–170。

写法四条：核心风格前置；别自相矛盾（`peaceful` ＋ `aggressive` 同现）；
具体优于抽象（`solo cello with piano accompaniment` 胜过 `sad music`）；描述动态弧线。

---

## 五、事后铺 BGM（策略 A 的操作）

长片默认各段 `non_diegetic_music: N/A`，拼接后统一铺一条。本地没有音乐生成，
曲子来源：用户自备 / 无版权曲库 / 外部服务。

```bash
# 0) 先量化，别拍脑袋给倍率
ffmpeg -i film.mp4 -af volumedetect -f null /dev/null    # 记 mean_volume
ffmpeg -i bgm.mp3  -af volumedetect -f null /dev/null

# 1) 铺底 + 对白侧链 ducking + 首尾淡入淡出（DUR=成片秒数，FO=DUR-6）
ffmpeg -y -i film.mp4 -stream_loop -1 -i bgm.mp3 -filter_complex "
 [1:a]volume=${V},afade=t=in:st=0:d=3,afade=t=out:st=${FO}:d=6,
      aformat=sample_fmts=fltp:sample_rates=48000:channel_layouts=stereo[bg];
 [0:a]asplit=2[dry][key];
 [bg][key]sidechaincompress=threshold=0.03:ratio=8:attack=20:release=400[duck];
 [dry][duck]amix=inputs=2:normalize=0:duration=first[a]" \
 -map 0:v -map "[a]" -c:v copy -c:a aac -b:a 192k -shortest out.mp4

# 2) 验收：max_volume 必须 < 0 dB
ffmpeg -i out.mp4 -af volumedetect -f null /dev/null
```

**三条硬约束**（都是官方踩出来的）：

1. **`amix` 必须带 `normalize=0`** —— 默认会把每路除以 N，对白音量当场塌掉。
2. **禁用 `loudnorm`** —— 它会在对白停顿时把背景抬上来，正好毁掉 ducking。
3. **淡出只给背景轨**，成片原声不淡出，否则会削掉结尾最后一句台词。

**电平起点**（剧情片；助眠类那套 15–35 dB 差值别照抄，会听不见音乐）：

| 项 | 值 |
|---|---|
| BGM 静态电平 | 低于对白 mean_volume **12–18 dB** |
| 对白出现时额外压低 | **6–10 dB**（`ratio=6~10`） |
| attack / release | `20ms` / `300–500ms` |
| 旁白段 | 在对白基准上再 **−3 dB** |
