# 画风词表

**两个用途，别混**：

- 「关键视觉特征」的中文 → 转述给 Codex，让它据此出参考图
- 「可迁移英文关键词」整行 → 贴进 H3 六段式的风格句（非台词位置必须全英文，正好吻合）
- **末尾的通用负向串只用于 Codex 生图那一步，绝不进 H3 提示词**

⚠️ **全表未在 H3 上实测过。** 扁平矢量、像素风这类「无景深无运动模糊」的风格在视频模型里
风险最高（H3 会往写实和运动模糊漂）；cel shading、厚涂立绘、3D 玄幻理论上最稳。
新风格上线前先跑一段 5 秒试片。

---

## 日系

| 风格 | 关键视觉特征 | 英文关键词 |
|---|---|---|
| **现代/萌系** | 硬边二值阴影＋干净细线；高饱和通透；大圆眼多层高光、小鼻小嘴；6–7 头身；头发玻璃光泽 | `modern anime style, cel shading, clean lineart, vibrant saturated colors, large detailed eyes with multi-layer highlights, glossy hair highlights, rim lighting, soft cheek blush` |
| **复古 90s 赛璐璐** | 粗且不匀的手绘线；暖橘黄棕低饱和、阴影偏紫；小杏仁眼尖下巴；7–8 头身；胶片颗粒 | `90s anime aesthetic, traditional cel animation, hand-drawn thick irregular lineart, warm retro muted palette, small almond eyes, sharp chin, film grain, vintage faded look, two-tone hard shadow` |
| **少年热血** | 锐利动感线＋速度线；高对比纯色特效；棱角五官锐利眼神；8 头身肌肉；仰拍对角线夸张透视 | `shonen anime style, dynamic sharp lineart, speed lines, high contrast vivid effect colors, sharp angular features, intense eyes, energy aura, low angle, dramatic foreshortening` |
| **少女浪漫** | 柔细线条无硬转折；粉/薄荷/浅紫；超大水汪眼樱桃唇；花瓣星光蕾丝；bloom 光晕 | `shojo manga style, soft delicate lineart, pastel pink and lavender palette, huge sparkling watery eyes, floating petals, sparkle particles, soft diffused lighting, bloom effect, backlight halo` |
| **吉卜力** | 手绘水彩背景＋简洁人物线；自然低饱和绿蓝；朴素圆润五官；茂密自然背景；暖金日光 | `Studio Ghibli style, hand-painted watercolor background, natural soft palette, round gentle features, lush nature scenery, warm natural sunlight, soft atmospheric perspective` |
| **新海诚** | 照片级数字背景＋cel 人物；极高饱和橙紫天空；体积云；镜头光斑丁达尔光；湿地反射；**人物占比 <30%** | `Makoto Shinkai style, hyper detailed background painting, hyper saturated magenta-orange sky, volumetric clouds, lens flare, god rays, light particles, wet asphalt reflections` |
| **手游厚涂立绘** | 精细厚涂、华丽服装、动态姿势、粒子光效 | `anime game splash art, highly detailed painted illustration, dynamic action pose, intricate fantasy outfit, flowing hair and fabric, particle effects, jewel-like eyes, cinematic dramatic lighting` |
| **轻小说插图** | 清新淡雅、简约线条、日常场景、自然光、**留白透气** | `light novel illustration, soft pastel shading, clean delicate linework, gentle natural lighting, slice of life atmosphere, muted desaturated palette, negative space` |

## 国漫

| 风格 | 关键视觉特征 | 英文关键词 |
|---|---|---|
| **仙侠/水墨** | 水墨晕染＋半厚涂；朱红青绿赭石低饱和；汉服飘带玉佩；**丹凤眼柳叶眉（非日漫大眼）**；云雾灵气；国画留白 | `chinese xianxia style, ink wash painting elements, traditional brushwork, vermillion and jade green palette, flowing hanfu, silk ribbons, jade pendant, chinese phoenix eyes, misty clouds, negative space` |
| **古风水墨（纯）** | 大面积留白、墨色浓淡、写意笔触、只用墨白青赭 | `Chinese ink wash painting, sumi-e brushwork, xuan rice paper texture, elegant negative space, misty mountains, calligraphic brush strokes, ink gradient` |
| **现代扁平** | 矢量扁平、锐利描边、无渐变；高饱和纯色大色块撞色；五官极简；单层硬边阴影 | `modern Chinese illustration, flat design, vector-style outlines, bright bold color blocks, simplified facial features, single hard-edge shadow layer, no gradient` |
| **3D 玄幻** | 全 3D 电影级；灵气粒子法术光；东方面孔立体；PBR＋全局光＋体积光 | `cinematic 3D Chinese animation, CG rendering, volumetric lighting, PBR materials, global illumination, magical particles, flowing embroidered silk robes, subsurface scattering` |

## 韩系

| 风格 | 关键视觉特征 | 英文关键词 |
|---|---|---|
| **webtoon** | 极锐利均匀数字线；平滑渐变、低饱和高级灰；**偏写实五官中等眼睛高鼻梁**；8–9 头身腿长；大量留白 | `Korean webtoon style, manhwa aesthetic, sharp clean lineart, smooth gradient shading, soft muted palette, realistic facial proportion, medium-sized eyes, high nose bridge, 8-head slender figure` |
| **厚涂** | 可见笔触、颜料堆叠、**无描边**；油画色相丰富；理想化写实、眼睛极精致、皮肤通透；伦勃朗光 | `painterly Korean illustration, thick impasto brushstrokes, visible paint texture, no lineart, oil painting colors, intricate eye details, luminous translucent skin, strong chiaroscuro, rim lighting` |
| **淡彩言情** | 低饱和柔和、面部极精细、水彩晕染、花瓣光斑、朦胧 | `Korean manhwa watercolor style, soft pastel watercolor wash, delicate features with long eyelashes, dreamy bokeh, floating flower petals, transparent color layers` |

## 欧美 / 其它

| 风格 | 关键视觉特征 | 英文关键词 |
|---|---|---|
| **卡通/皮克斯** | 圆润饱满无尖角；明亮撞色；夸张大眼大嘴；3–5 头身 | `Western cartoon style, Disney-Pixar aesthetic, rounded soft shapes, no sharp angles, bright vibrant color blocks, expressive exaggerated features` |
| **美漫** | 粗黑描边、强明暗对比、肌肉夸张、动态透视、网点半调 | `American comic book art, bold black ink outlines, dramatic chiaroscuro, vivid saturated colors, dynamic foreshortened pose, halftone dot texture` |
| **Q 版 chibi** | **必须 3 头身**（核心识别特征）；大眼占脸 30%+、鼻嘴省略、腮红 | `chibi style, super deformed, 3-head body proportion, oversized round eyes, tiny nose and mouth, blush cheeks, kawaii pastel palette, simple flat shading` |
| **二次元赛博朋克** | 明确二次元非真人；霓虹紫粉青蓝撞暗底；锐利眼神＋义眼光；霓虹边缘光＋湿地反射 | `anime cyberpunk style, neon-lit megacity, hot pink and cyan neon palette against dark background, cybernetic implants, glowing cyber eye, neon rim lighting, wet street reflections, rainy night` |

---

## 笔触辨析（最容易翻车的五组，必须显式排他）

| 用户说 | 必须出现 | 必须避开 |
|---|---|---|
| 水彩 | `transparent watercolor washes, wet-on-wet, paper grain visible, soft pigment bleed` | `painterly` / `thick brushstrokes` |
| 厚涂 | `thick opaque oil paint strokes, impasto texture, no paper grain` | `watercolor` / 透明叠层 |
| 赛璐璐 | `cel shading, flat colors, hard-edge shadows, no gradient` | `smooth gradient` |
| 吉卜力 | `watercolor texture, soft hand-drawn warmth, rounded character design` | 大眼萌系赛璐璐 |
| 国漫 3D | `cinematic 3D render, volumetric lighting` | `flat 2D` / painterly |

## 两条差异化技巧

**相近风格趋同**（赛璐璐 vs 轻小说）：靠**互加对方特征做负向**拉开——赛璐璐加
`hard shadow, vibrant saturated, bold outlines`、负向 `soft, pastel, gradient, watercolor`；
轻小说反过来。**饱和度与留白是这对的核心差异轴。**

**多角色趋同**（双胞胎/队伍）：不要写「一黑一白」，写
`LEFT character has long BLACK hair, RIGHT character has long WHITE hair`
——**位置 ＋ 大写强调**，再加 `contrasting, mirror symmetry, distinct`。

## Codex 生图的通用负向（不进 H3）

```
realistic photo, photorealistic, real human face, distorted face, asymmetric eyes,
extra limbs, malformed hands, watermark, signature
```
