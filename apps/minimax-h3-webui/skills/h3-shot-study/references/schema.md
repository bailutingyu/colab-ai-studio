# shots.json 与 track.json 的结构

一层：**片 → 镜头（shot）**。没有段、没有场——拉片拆的是成片，成片里只有镜头。
段是 `export` 时按 H3 规格另外算出来的（见末尾）。

```json
{
  "source": "sample.mp4",
  "title": "片名",
  "lang": "zh",
  "meta": { "durationSeconds": 30.0, "fps": 24, "width": 1280, "height": 720, "aspect": "16:9", "codec": "h264", "hasAudio": true },
  "params": { "sceneThreshold": 0.3, "minShotSeconds": 0.3 },
  "seedCuts": [3.0, 7.5, "…检测到的全部切点，含被并掉的碎片"],
  "manualCuts": [12.4],
  "cast": [ { "id": "P1", "name": "老太太", "note": "主角，儿子在城里" } ],
  "shots": [ { "…": "见下" } ]
}
```

## 机器字段：模型不许改

由 `seed` / `recut` 写入，**改了就等于伪造证据**，门会当场点名：

| 字段 | 来源 |
| --- | --- |
| `meta` | ffprobe |
| `seedCuts` | 场景分数曲线按阈值取出的原始切点（含被并掉的碎片，备查） |
| `shot.start` / `shot.end` / `shot.seconds` | 切点相减，两位小数 |
| `shot.motion` | 该区间逐帧差分的中位数（两端剔除，避开切点尖峰） |
| `shot.loudness` | 该区间音频 RMS 的中位数（dBFS），无音轨为 null |

要改边界只有一条路：**`recut --split` / `--merge`**。它会重编号、重算时长、重算两条实测值，
并把补的刀记进 `manualCuts`。

## shot（镜头）

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | string | 镜号 `S01`：两位补零、从 1 起、**按顺序连号**。它也是关键帧文件名（`S01a.jpg` / `S01b.jpg`） |
| `start` / `end` | number | 起止秒。相邻镜头首尾相接，首镜从 0 起，末镜收在片长 |
| `seconds` | number | `end − start`。冗余存一份是为了让门能对账 |
| `motion` | number \| null | 实测帧间变化中位数。短镜可能为 null |
| `loudness` | number \| null | 实测响度中位数（dBFS）。-20 附近是人声，-45 以下基本无声 |
| `size` | enum | 景别，见 `taxonomy.md` §一 |
| `category` | enum | 类别，见 §二；带证据要求 |
| `camera` | enum | 运镜，见 §三；`motion` 门按它对账 |
| `transitionIn` | enum | 这一镜怎么进来的，省略 = `cut` |
| `subjects` | string[] | 出场人物的 cast id |
| `frame` | string | 画面描述，12 字起，能拿去核对 |
| `onscreenText` | string | 画面上的文字原文（片名、字卡、界面、时间标注） |
| `audio` | string | 这一镜听到什么：台词（带说话人）、旁白、音效、环境音 |
| `note` | string | 备注：判不准的地方、短镜的说明、`recut` 留下的出身记录 |

## track.json：三条曲线

```json
{ "hz": 5, "values": [27.1, 3.2, "…运动"], "audio": [-29.2, -35.8, "…响度 dBFS"], "scene": [[0.9, 0.187], [2.97, 0.61], "…[时刻, 场景分数]"] }
```

| 字段 | 用途 |
| --- | --- |
| `values` | 逐帧差分曲线（每秒 `hz` 个点），`motion` 门和 `recut` 重算用它 |
| `audio` | 音频 RMS 曲线（每秒 `hz` 个点），`audio-evidence` 门用它；无音轨为空数组 |
| `scene` | 场景分数（只存 ≥ 0.02 的帧）。`cuts` 子命令在它上面试阈值，`recut --suggest` 在它上面找疑似漏刀 |

三条曲线在 `seed` 时一次抽全，之后所有操作都是本地计算，不再碰 ffmpeg。

## export 的产物：导演页 `plan.clips` 骨架

```json
{ "clips": [ {
  "idx": 1, "title": "土屋门洞逆光", "seconds": 9.5, "shots": 3, "chain": false,
  "use": [], "beat": "S01（00:00.00–00:02.97，2.97s）全景·跟拍·定场：…｜人物 P1\nS02（…）…｜声音：老太太：…",
  "prompt": "", "status": "pending", "file": "", "error": "", "seed": 0, "secs": 0, "slot": 0,
  "source_shots": ["S01", "S02", "S03"]
} ], "total_seconds": 203.7 }
```

字段与 `director.py` 的 clip 一致，多一个 `source_shots` 做溯源。合进方案：
`POST /api/director {action:"save", plan:{clips:[…]}}`——先挑素材填 `use`，
按 `beat` 写 `prompt`，再 `GET /api/director` 看 `review.problems` 清零。
