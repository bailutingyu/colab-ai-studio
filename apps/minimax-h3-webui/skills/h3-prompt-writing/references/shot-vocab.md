# 镜头语言词表与风格锚点句

写 `detailed_description` 时的取词表。**运镜不在这里**——`base-en.txt` §4.3 已有完整的
运镜表（Zoom / Push / Pan / Truck / Tilt / Pedestal / Arc / Tracking / Static / Shake / Roll
＋ 幅度 ＋ 速度），照那份写，别在这里重复。

这份补的是本项目此前**完全没有覆盖**的五维：景别 / 机位 / 光影 / 情绪 / 时段。

---

## 一、组装方式（先看这条，比词表本身重要）

生图工具习惯把标签用逗号堆在一起：
`medium close-up, low angle, rim lighting, tense, night, cinematic still, 2.39:1` ——
**这个格式不能用**。`base-en.txt` 明确要求写成句内的自然英文，不是句尾堆标签。

正确形态，每一维都有固定落点：

```
[Shot 1] A medium close-up at a low angle frames <Subject 1> in the rain-slicked alley,
a rim light from the neon sign above tracing his shoulders while the rest of his face
stays in shadow. The camera pushes in with small amplitude at slow speed as he lifts
the cigarette; his jaw tightens.
```

| 维度 | 落点 |
|---|---|
| 景别 ＋ 机位 | 每个 `[Shot N]` 的**开头第一句** |
| 光影 | 挂在环境从句上，**给光源指名道姓** |
| 时段 | 归到 `[Shot 1]` **之前**的风格句里（见第三节） |
| 情绪 | **不要单独写形容词**，化成具体身体动作 |
| 运镜 | 句内自然英文，见 `base-en.txt` §4.3 |

⚠️ **画幅与分辨率词一个都不要写**：`8K` / `sharp focus` / `high detail` / `2.39:1` / `--ar 2:3`
都是生图工具的习惯，对 H3 无效，纯占 token。本地固定 1344×768，要宽银幕只能后期裁。

---

## 二、五维词表

### 景别（每段必写；接力段**每段都要重复写**，接力锁不住景别）

| 中文 | 英文 |
|---|---|
| 大远景 | `an extreme wide shot` / `an establishing wide shot` |
| 全景 | `a wide shot`，人物加 `full-body framing` |
| 中全景 | `a medium-wide shot` |
| 中景 | `a medium shot` / `waist-up framing` |
| 中近景 | `a medium close-up` / `chest-up framing` |
| 特写 | `a close-up`, `her face filling the frame` |
| 大特写 | `an extreme close-up on his eyes / her hands / the letter` |

### 机位角度

| 中文 | 英文 |
|---|---|
| 平视 | `at eye level` |
| 仰拍 | `a low angle looking up at <Subject 1>` |
| 俯拍 | `a high angle looking down on …` |
| 鸟瞰 | `a top-down overhead view` |
| 荷兰角 | `a dutch angle, the frame tilted` |
| 过肩 | `an over-the-shoulder framing from behind <Subject 2>` |
| 主观 | `a POV shot from <Subject 1>'s eyeline` |
| 正面 / 侧面 | `frontal framing` / `in profile` |

> **过肩是拆对白段的天然工具**：A 镜过 B 的肩、反应拍过 A 的肩，正好落在
> 「一段只有一个人开口」的说话人契约上。

> **第一人称 POV 要写死镜头是谁**。Ref2VA 不知道镜头代表谁，不声明的话人物眼神会在
> 「看对手戏的人」和「看观众」之间漂：
> `The camera is <Subject 2>'s point of view; when <Subject 1> looks into the lens,`
> `she is looking at him, not at an audience. Of him, only a forearm and the edge of a`
> `sleeve enter frame from the lower right.`
> POV 段还有一个额外好处——搭档不入画 = 一段里只有一张嘴要对口型，
> 说话人契约的那条例外就成立了。详见 `h3-performance` §5。

### 反射面（选场景图时就该看的一维）

镜子、玻璃、屏幕、水面、金属面会把**本不该出现的东西**画进反射：拍摄者、设备、
第三个人。POV 片尤其致命——搭档的脸从镜子里漏出来，第一人称当场穿帮。

**别写 `no camera operator in the mirror`**——那是**物体存在类**负向，是三类里唯一要回避的
（`h3-performance/references/negative-to-positive.md`）。正向声明反射里有什么：

```
The mirror on the left wall reflects only the empty doorway and the lamp behind her;
its geometry matches the room and stays consistent with her position.
```

**更省事的是选图时避开大面积反射面**——和「选场景图前先放大看角落」是同一类操作。

### 光影（这一维比景别更决定质感）

| 中文 | 英文 |
|---|---|
| **实用光源** | `lit only by the desk lamp / the neon sign / the phone screen` ← **最该用的一条**，给光源指名道姓，画面立刻稳 |
| 伦勃朗光 | `Rembrandt lighting, a small triangle of light on the far cheek` |
| 分割光 | `split lighting, half the face in shadow` |
| 边缘光 | `a rim light outlining her shoulders from behind` |
| 逆光剪影 | `backlit, his silhouette against the window` |
| 顶光 / 底光 | `hard top light casting shadow under the eyes` / `uplight from below` |
| 体积光 | `volumetric light rays through haze` |
| 柔光 / 硬光 | `soft diffused light with gentle falloff` / `hard light with crisp shadow edges` |
| 混色温 | `warm tungsten key against cool ambient daylight` |
| 低调 / 高调 | `low-key lighting, deep shadows` / `high-key, bright and shadowless` |

### 情绪（**必须配一个身体细节**，抽象词单独放没用）

| 情绪 | 写法 |
|---|---|
| 紧张 | `tense, claustrophobic framing` ＋ `his jaw tightens, fingers curling against the table edge` |
| 抒情 | `lyrical, soft diffused light, unhurried` |
| 孤独 | `isolated, dominant negative space, a single figure` |
| 温馨 | `warm and intimate, golden domestic light` |
| 悬疑 | `ominous, the face partly obscured, smoke drifting through the beam` |
| 史诗 | `awe-inducing scale, a low horizon, a dramatic sky` |

### 时段

黄金时刻 `golden hour, warm low sun` ｜ 蓝调 `blue hour, ambient blue twilight` ｜
正午 `harsh midday sun, short hard shadows` ｜ 夜 `night, lit only by <source>` ｜
黎明 `dawn, soft pink-orange sky, low contrast` ｜ 阴天 `overcast, flat diffuse daylight`

---

## 三、八种风格锚点句

**槽位是现成的**：`ref-en.txt` §5.2 规定 Ref2VA 的风格开场写在 `[Shot 1]` **之前**的一到两句。
**全片每一段一字不差地复制同一句**——这和接力段「照抄那句英文」是同一个道理，
只是要把适用范围从接力段推广到全片。

| 风格 | 直接可用的英文 | 靠什么立住 |
|---|---|---|
| 赛博朋克 | `The target video is live-action cyberpunk: rain-slicked night streets under saturated magenta-and-cyan neon, every light motivated by holographic signage and reflections on wet asphalt, deep near-black shadows in a hazy atmosphere.` | 品红＋青双色；霓虹是唯一动机光源；湿地反射 |
| 港片黑色 | `The target video is a live-action Hong Kong neon-noir piece: cramped interiors and wet pavement, a single warm tungsten source against cool ambient light, half of each face left in shadow, saturated magenta and electric cyan, smoky air.` | 单光源＋半脸阴影；暖钨丝 vs 冷环境的色温冲突 |
| IMAX 史诗 | `The target video is live-action epic large-format: vast vistas with a very low horizon line, a cool teal-grey desaturated palette, natural and practical light only, high contrast between sky and land, geometric symmetry conveying scale.` | 低地平线；冷青灰低饱和；只用自然光 |
| 对称糖果色 | `The target video is a live-action symmetrical pastel piece: perfectly centered frontal composition, a candy palette of powder pink, mustard yellow, mint green and cream, flat even lighting with almost no shadow contrast, deadpan staging.` | 完美居中＋粉彩＋极低光比平光 |
| 北欧极简 | `The target video is live-action Nordic minimalism: a cool white and grey desaturated palette, vast negative space around a single subject, soft overcast daylight with shadowless falloff, pale wood and snow textures, tranquil stillness.` | 冷白灰＋大留白＋阴天漫射 |
| 70 年代胶片 | `The target video looks like 1970s film stock: faded warm earth tones with lifted blacks and low contrast, sun flare through the windows, visible coarse 35mm grain, corner vignetting, loose candid framing.` | 暖褪色＋抬黑低对比＋颗粒＋暗角 |
| 黑色电影 | `The target video is film noir in high-contrast black and white: a single hard key light, venetian-blind shadow patterns falling across faces and walls, deep crushed shadows, smoke drifting through the beam.` | 高对比黑白＋硬单光源＋百叶窗投影 |
| 自然写实 | `The target video is naturalistic live-action: available window light only, muted earth tones and true-to-life skin tones, no visible color grade, intimate framing with slight handheld instability, documentary-style observation.` | 只用现场光＋无调色＋轻微手持 |

### 用风格句的四条注意

1. **媒介锁要写，NOT 列表不要写。** 每句都以 `live-action` 开头是对的（不声明媒介，
   模型会被风格词牵着往动画/CG 飘）。但官方配套的 `NOT anime, NOT cartoon, NOT 3D render`
   **必须删掉**——那撞我们的负向红线（物体存在类负向无效，见 `h3-performance/references/negative-to-positive.md`）。只留正向声明。
2. **参考生锁人物时，「自然写实」是默认最优**——风格偏移最小，脸最稳。
   上强风格（赛博朋克 / 黑色电影）要预期身份漂移概率上升。
3. **对称糖果色与 IMAX 在动态画面里会打折**，它们靠精确构图立住，镜头一动对称就破。
   用这两种时配静止机位或极小幅度运镜。
4. **70s 胶片的颗粒有风险**：颗粒在 768 短边上容易和噪点混淆，走 SeedVR2 超分时又可能
   被当噪声抹掉。想要胶片感优先用「抬黑＋褪色＋暗角」，颗粒词放最后。
