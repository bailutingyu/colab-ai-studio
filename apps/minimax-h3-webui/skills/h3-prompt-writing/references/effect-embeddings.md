# 官方特效 embeddings：一个词换一套运镜 / 特效

2026-08-22 起 Comfy-Org/MiniMax-H3 仓库带了 10 个 `embeddings/minimaxh3_*.safetensors`
（每个 0.5–1.5 MB），名字对应 Hailuo 平台同名的官方特效模板。**放进 ComfyUI 的
`models/embeddings/`，提示词里写 `embedding:minimaxh3_bullet_time` 就生效**，
本工作台不用改任何东西——文本编码器自己认。

| 写法 | 名字见义 | 大概是什么 |
|---|---|---|
| `embedding:minimaxh3_bullet_time` | 子弹时间 | 主体定格、镜头环绕 |
| `embedding:minimaxh3_kiss_camera` | 亲吻镜头 | 两人靠近、镜头推近 |
| `embedding:minimaxh3_truman_show` | 楚门的世界 | 场景像布景一样揭开 / 拉远 |
| `embedding:minimaxh3_spiral_ascent` | 螺旋上升 | 机位螺旋上升拉远 |
| `embedding:minimaxh3_four_seasons` | 四季流转 | 同一画面换四季 |
| `embedding:minimaxh3_fire_breath` | 喷火 | 主体喷出火焰 |
| `embedding:minimaxh3_storm_magic` | 风暴魔法 | 手起风暴 |
| `embedding:minimaxh3_dark_magic` | 暗黑魔法 | 黑色魔法能量 |
| `embedding:minimaxh3_blooming_flowers` | 百花盛开 | 花从画面里长出来 |
| `embedding:minimaxh3_art_is_explosion` | 艺术就是爆炸 | 主体炸成颜料 / 碎片 |

## 怎么用

- **放在 `detailed_description` 里对应镜头的句首**，后面照常写画面：
  `[Shot 1] embedding:minimaxh3_bullet_time — <Subject 1> mid-leap over the puddle, ...`
- 它替代的是**运镜 + 特效**那一层，人物、场景、光线、声音仍然要自己写；
  `subject_definitions` / `retention_analysis` 照旧
- 一段只用一个；和 `h3-camera` 的显式运镜句（`The camera arcs around…`）**别叠**，会打架
- 参考生（Ref2VA）里能不能保住身份，取决于特效本身动不动脸——`bullet_time` /
  `spiral_ascent` / `truman_show` 这类只动机位的大概率没事，`art_is_explosion` 这类
  把主体炸掉的注定保不住

> **要「子弹时间 / 定格环绕一整圈」**：`bullet_time` 这个 embedding 还没实测；
> 工作台有个**已实测**的替代——`orbit360` 预设（社区 360° 环绕 LoRA，一张图转满一圈回原画面），
> 见 `skills/h3-camera/references/orbit-360.md`。两者别叠用。

## 状态

上游没有效果说明（上传 PR 里只有一句用法），上表「大概是什么」是按 Hailuo 官方同名模板推的，
**本地尚未逐个实测**。第一次用先在 480p 试稿档跑一条看效果，别直接上正片。
实测后把结论补回这张表。
