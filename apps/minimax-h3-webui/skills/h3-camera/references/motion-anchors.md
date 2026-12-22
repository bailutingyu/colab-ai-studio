# 速度锚点词库

`slow` / `fast` / `gentle` 单独写等于没写。用**物理类比**给质感、**时间锚定**给精度，
两个配合。本表是取词用的，组装方式见 `SKILL.md` §二。

---

## 一、物理类比（给质感）

按「这个东西在现实里怎么动」取词，模型对物理过程的理解远好于形容词。

> ⚠️ **比喻里的名词会被画出来**（实测 `like ducklings` 让一排图标变成了鸭子）。用下表时只挑两种：
> 画面里**本来就有**的东西（场景里有烟就用烟），或者**不可能被画进画面**的抽象参照（分针、呼吸、心跳）。
> 会引进新物件的（蜂蜜、羽毛、水母、雪花）先想清楚它出现在画面里能不能接受；拿不准就用第二节的时间锚定。

### 极慢 —— 慢到几乎看不出在动

| 英文 | 适合什么 |
|---|---|
| `like dust suspended in honey` | 悬浮微粒、极慢推镜 |
| `at the pace of a clock's hour hand` | 需要「明明在动但察觉不到」的镜头 |
| `like a shadow crossing a wall at noon` | 光影移动 |
| `like ice melting` | 形变、融化、渐显 |

### 慢 —— 看得出在动，但不着急

| 英文 | 适合什么 |
|---|---|
| `like smoke through a cathedral at dawn` | 烟、雾、纱、长发 |
| `like embers floating in still air` | 火星、尘埃、雪 |
| `like something rising through water` | 抬头、举手、起身 |
| `like a curtain settling after the window closes` | 布料收势 |

### 中速 —— 日常动作的自然速度

| 英文 | 适合什么 |
|---|---|
| `at a walking pace` | 位移、平移镜头 |
| `like a page turning` | 翻转、揭示 |
| `the way a head turns when someone calls your name` | 转头、注意力转移 |

### 快 —— 但要可读

| 英文 | 适合什么 |
|---|---|
| `like a struck match flaring` | 瞬间点亮、爆发起手 |
| `like a bird startled off a branch` | 惊起、逃离 |
| `snapping taut like a rope pulled tight` | 绷紧、定格前的最后一动 |

> **快动作的可读性**：H3 一段只有 2–15 秒、24fps。快动作写得太密，出来是糊的。
> 一段里最多安排一次「快」，前后都要有慢下来的余量。

---

## 二、时间锚定（给精度）

物理类比之后跟一句时间锚定，把动作绑在本段真实秒数上。

```
completing one full arc across the entire eight seconds
travels the full distance in the first three seconds, then holds still
one continuous revolution from start to finish, never pausing
reaching the highest point at roughly the halfway mark
```

**三条纪律：**

1. **秒数必须等于本段真实时长。** 段长改了要回来改这句。H3 的段长是离散的
   （帧数对齐 17k+5 网格），接力段的交付时长更是只能取离散值——以工作台
   「实际输出」显示的秒数为准，别用你心里想的那个数。
2. **别在一段里塞两个满程动作。** 「8 秒内走完一整圈」＋「8 秒内完成三次点头」＝
   模型两个都做不完整。一段一个主运动，其余是附属。
3. **静止也要锚定。** `then holds completely still for the remaining four seconds`
   比什么都不写强——不写的话模型倾向让主体一直动。

---

## 三、次要运动清单（容易漏）

主体锁了、背景乱飘，通常是漏了这些。逐条检查本段画面里有没有：

| 元素 | 默认写法 |
|---|---|
| 头发 / 发丝 | `drifting at the pace of smoke in still air` |
| 衣料 / 裙摆 / 袖口 | `settling slowly, no billowing` |
| 烟 / 雾 / 蒸汽 | `rising in a slow continuous column` |
| 水面 / 液体 | `only the faintest ripple, no splash` |
| 树叶 / 草 / 窗帘 | `barely moving, a single slow sway` |
| 尘埃 / 粒子 / 雪 | `floating, never falling straight down` |
| 背景人群 | `moving at a walking pace, out of focus` |

> 高频软体运动（大幅飘动的布料、快速手势）**不要开接力**——本项目实测接力在这类
> 镜头上比硬切更糟（见 `h3-director`）。速度锚定管不了这个，段落规划时就要避开。

---

## 四、反面例子

```
❌ She moves gracefully and the fabric flows beautifully in slow motion.
```

三个问题：`gracefully` 是形容词、`beautifully` 是评价、`slow motion` 没有锚点。
模型只能猜。

```
✅ She turns her head the way someone does when called by name, completing the turn in the
   first two seconds and then holding still. Her sleeve settles behind the movement like a
   curtain after the window closes, with no billowing.
```

主体：物理类比＋时间锚定＋之后静止；次要运动（袖子）：自己的类比＋明确否定
（`no billowing` 属状态类负向，H3 可用）。
