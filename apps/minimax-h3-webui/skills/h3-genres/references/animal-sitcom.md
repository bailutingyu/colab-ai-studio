# 卡通动物小剧场（竖屏 15 秒单段系列）

抖音 / 视频号上常见的那种「3D 卡通动物 + 一句职场 / 生活梗」短片：一条一个笑点，
固定班底反复出场，日更也做得过来。**这个片型是 Pika 6 步 + 稀疏注意力的主场**——
文生一条 15 秒高清竖版约 5 分钟，台词逐字准、表情夸张，出来就能发。

## 1. 定位与适用

- 选它：要量（系列日更）、要快、单条自成一个笑点；人物是虚构卡通动物，不需要锁真人脸。
- 别选：要锁某个真实人物 / 固定 IP 形象 → 走参考生（`h3-director`）；要多段连续剧情 → 走 `short-drama.md`。

## 2. 规格

| 项 | 值 |
|---|---|
| 玩法 | 文生 `t2v`（不用参考图——班底靠文字锚句锁） |
| 画幅 / 画质 | 9:16、`high`（768×1344） |
| 时长 | 13–15 秒单段，不接力 |
| 加速 | `turbo:true`（Pika H3 Flex 6 步）+ `sparse:true`，`sage:false` |
| 种子 | 随机；不满意换 seed 重出，别急着改提示词 |

> 共用硬规则里「单段 ≤ 12 秒」是全量 25 步 + SageAttention 的结论；
> **Pika 6 步 + 稀疏、Sage 关**的组合 13–15 秒实测 10 条无一灰噪，可以放心用满 15 秒。

## 3. 节拍骨架（15 秒）

| 秒 | 拍 | 写什么 |
|---|---|---|
| 0–3 | 抛梗 | 一句开场台词，直接进冲突（老板质问 / 客人刁难 / 怪事发生） |
| 3–8 | 升级 | 对方一个反应动作 + 第二句台词，把期待拉满 |
| 8–12 | 抖包袱 | **动作先行**的反转（推杯子、躺成斑马线、跳出澡盆），再接一句短的 punchline |
| 12–15 | 回响 | 被整的一方夸张反应（脸红冒烟、愣住、炸毛），**不再说话** |

- 台词一共 2–3 句、10–25 个字（0.5–2 字/秒）——留够空间给动作，笑点靠演不靠说。
- 动作写成连续的正常速度节拍，用 `Right away,` / `immediately` / `Half a beat later,` 串起来；
  **别写 `slowly`**，会把整条拖成慢放（见 `h3-performance/references/tempo-density.md`）。
- 笑点要落在**大而清楚的动作**上。主体太小的梗（笼子里的仓鼠跑轮）在竖屏上不显眼，笑点会弱。

## 4. 素材清单 = 一份班底表

不用参考图，但要一份写死的班底表，**逐集一字不差复用**：

```python
STYLE = ("Stylized 3D animated feature film look, warm cozy lighting, soft global illumination, "
         "expressive cartoon animal characters with rich fur and feather detail, vertical 9:16 framing, "
         "one continuous shot with no cuts.")
CAST = {   # 外形全称（首次出场）, 短称（之后）, 声线锚句（每次开口都整句照抄）
    "cat":   ("a chubby orange tabby cat office worker in a wrinkled light-blue shirt and a loose red tie",
              "the orange cat",
              "a mid-low, lazy, slightly nasal young male voice, unhurried and deadpan"),
    "hippo": ("a huge pink hippo boss in a tight grey suit and a small yellow bow tie",
              "the hippo boss",
              "a deep, booming middle-aged male voice, loud and bossy"),
}
```

- 风格锚句放在每条 `[Shot 1]` 开头；外形用全称 + 一件标志性服饰（颜色写死），声线写成「音高 + 年龄 + 质感 + 语气」。
- 台词：`The hippo boss says in <声线锚句> (S1): <d>[Chinese] 你这个月的业绩是怎么回事？</d>`，
  说话人编号按首次开口顺序，**中文只出现在 `<d>` 里**。
- 每条写 `overall_soundscape`（场景底噪 + 关键拟音：碎杯、溅水）和一句 `non_diegetic_music`
  （短视频单条自带配乐即可，卡在包袱上停一下效果好，如 `stop dead on the crash`）。

完整的一条（14 秒，实测一次过）：

```
integrated_multimodal_description: [Shot 1] <STYLE> A medium shot frames a small meeting room with a
wooden table and a big window. Across the table, <hippo 全称> leans forward, jabbing a finger at <cat 全称>.
A white coffee mug sits right at the edge of the table in front of the cat. Right away, the hippo boss
says in <hippo 声线> (S1): <d>[Chinese] 你这个月的业绩是怎么回事？</d> The cat keeps steady, unblinking
eye contact with the boss, and without looking down, slides one paw toward the mug. The hippo's eyes
widen immediately and he points at the paw. The hippo boss says in <hippo 声线> (S1): <d>[Chinese] 你敢！</d>
Half a beat later, the cat calmly pushes the mug off the table edge. It falls and shatters on the floor
with a loud crash. Still staring at the boss, the cat blinks once. The orange cat says in <cat 声线> (S2):
<d>[Chinese] 手滑。</d> The hippo's face turns bright red, his cheeks puff up, and steam seems to shoot
out of his ears while the cat calmly licks his paw.
overall_soundscape: Quiet meeting room ambience with an air conditioner hum. A ceramic mug scrapes on
wood, then a loud crash of shattering porcelain on a hard floor, followed by an angry huff.
non_diegetic_music: Sneaky pizzicato strings that stop dead on the crash, then a single comedic tuba note.
```

## 5. 该片型特有的坑

- **撞脸知名动画角色**：「穿绿夹克的狐狸」「黄衣服的兔子警官」「长颈鹿 + 斑马」很容易被模型画成
  某部大片里的角色。班底的物种 + 服饰组合要避开经典造型；发布前抽帧看一眼。
- **衣服上的乱码 logo**：围裙、制服胸口偶尔长出一个看不懂的标志。提示词里别写 logo、名牌、字样；
  画面里也别安排招牌和屏幕文字。
- **whisper 的假阴性**：同音字（「手滑→守华」「加急→佳吉」「职场→智场」）和繁体输出会把吻合度拉到 0.6–0.9，
  原声其实没错。吻合度低于 0.9 就回听一下，别直接判废。
- **发布前去元数据**：成片里嵌着整份工作流和提示词，
  `ffmpeg -i in.mp4 -map_metadata -1 -c copy out.mp4`；抖音 / 视频号要勾「AI 生成内容」声明。

## 6. 验收

每条两样：

```bash
# 抽帧拼图：每 1.5 秒一帧、10 帧一行——看笑点动作演没演出来、人物有没有崩
ffmpeg -i clip.mp4 -vf "fps=1/1.5,scale=200:-1,tile=10x1" -frames:v 1 sheet.jpg
# 台词对账：whisper 转写和剧本 <d> 里的字逐字比（见本 skill 的验收一节）
```

## 7. 实测记录

- 2026-11-02，4090，Pika 6 步 + 稀疏、Sage 关、文生高清 9:16：一个 7 角色班底的职场系列，
  连出 6 集（13–15 秒），每集 275–303 秒，**6/6 一次过质检**——笑点动作全部演出，台词转写除同音字外逐字一致。
- 同晚对比测试另有 3 条两人对话短片（面包店、送信、厨房），Pika / 官方 8 步 / 全量 25 步台词全部逐字正确；
  Pika 景别更近、表情更夸张，最适合这个片型。
- 坑：机器连续出片数小时后 GPU 通道会劣化卡死（`AGENTS.md` §5.5 ⑦），过夜批量要带看门狗。
