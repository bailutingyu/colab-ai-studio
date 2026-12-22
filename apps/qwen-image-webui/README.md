# Qwen Image 2.1 · 图像工坊

一个页面，把 ComfyUI 官方的两个 Qwen Image 2.1 模板（**文生图** / **图像编辑**）融在一起：

- 不放参考图 → 文生图（选比例和像素量，1 MP 到原生 2K）
- 放 1–10 张参考图 → 图像编辑（第 1 张是编辑目标，其余是参考）；提示词里**输入 `@` 选参考图**，插进去的是带缩略图的胶囊，提交时才转成 `<image1>`…`<imageN>`（胶囊认的是图片本身，参考图换序会自动重编号、删掉会标红并在提交时忽略）
- 尺寸 = 比例 + 清晰度两个约束：8 个带形状图标的比例 × 4 档清晰度（0.75K / 1K / 1.5K / 2K，K 指像素总量相当于 K×1024 见方，1K ≈ 1 MP、2K = 4 MP），列表里直接给出该比例下的具体像素；编辑时「参考图」清晰度默认「原图」（官方模板默认），每档标出图1 会缩成多大
- 成品列表统一 3:4 卡片，点开是「左大图 + 右详情」弹窗：提示词（胶囊显示）、参考图缩略图（点了左侧切换显示）、模型 / 长宽比 / 分辨率 / 步数 / 种子等卡片，复制提示词、用作参考图、复用参数、对比滑块、删除、下载，← → 翻页
- 参考图卡片点开也是同一个弹窗（原始尺寸 / 喂给模型的尺寸），悬停有「@ 引用」按钮
- 内置预设：去背景（透明 PNG）、透明底文生图、换装、换背景、风格化、海报文字
- 队列 + 实时进度（WebSocket 采样步数），画廊持久化，PNG 保留 alpha
- 布局是「暗房工作台」：画廊铺满整屏，底部一块撰写坞装参考图 + 提示词 + 预设 + 参数胶囊 + 生成；
  没有模式开关，坞左上角的小字随参考图槽自动变「文生图 / 图像编辑」；尺寸 / 采样 / 种子 / 张数点胶囊开弹层；
  进行中和排队的任务就是画廊里的第一张卡，生成完原地变成成品；画廊可按「文生图 / 编辑 / 透明底」筛选，`/` 搜提示词或种子；
  什么都没填时坞缩成一行，点一下展开；参考图可以点「+」选、拖文件进来、⌘V 粘贴，或把画廊里的成品卡直接拖进坞；
  暗色为主，右上角可切亮色
- 「透明底」不是看提示词：存图时用纯标准库把 PNG 的 alpha 通道解出来数（模型出的图一律 RGBA，不透明的图 alpha 也只是 254/255 的噪声），
  alpha < 128 的像素占到千分之一才算，记在索引的 `alpha` 字段；老记录启动时后台补

- 「AI 润色」：连了 DeepSeek Harness 插件的模型桥后，提示词框旁出现这个按钮，按 Qwen 2.1 的写法改写草稿（保留 `<imageN>` 和引号里的文字，toast 里可撤销）；没连就不出现
- 环境面板（右上角状态药丸）可以改 ComfyUI 地址；画廊空闲时每 4 秒看一眼队列，别处（Harness 里的 AI、脚本）提交的任务也会自己冒出来

底下是**同一套三个模型文件**，只是后端拼的节点图不同（`workflow.py` 顶部有图）。

## 访问

- 独立运行时默认访问：`http://127.0.0.1:8907`（在 Colab AI Studio 统一网关中通过 `/apps/image/` 访问）。

## 模型（ComfyUI/models/）

| 目录 | 文件 | 大小 |
|---|---|---|
| diffusion_models | `qwen_image_2.1_int8_convrot.safetensors` | 7.3 GB |
| text_encoders | `qwen3vl_8b_int8_convrot.safetensors` | 9.4 GB |
| vae | `qwen_image_2.1_vae_bf16.safetensors` | 0.7 GB |

来源 https://huggingface.co/Comfy-Org/Qwen-Image-2.1（ModelScope 有镜像）。
另有 bf16 版主模型 14 GB / 文本编码器 17.5 GB，更准但 4090 24G 得靠 offload；
下到同目录后点网页右上角的状态药丸，在「环境」里切换即可。

需要 **ComfyUI ≥ v0.37.0**（`TextEncodeQwenImage21`、`QwenImage21Cache` 都是核心节点，不用装插件）。

## 运行与调试

```bash
python3 run.py   # 读取 config.json，默认连接 ComfyUI http://127.0.0.1:8188，监听 127.0.0.1:8907
```

## 接口

| 路径 | 说明 |
|---|---|
| `GET /api/meta` | ComfyUI 状态、三件套是否在位、可选模型列表、上次参数 |
| `POST /api/upload?name=` | 请求体即文件字节；存 uploads/ 并推到 ComfyUI input |
| `POST /api/generate` | 参数见 `workflow.normalize`；网页直接传 `width`/`height`（32 倍数、≤ 5 MP），没传才按 `aspect`+`megapixels` 算；`count` 连出几张 |
| `GET /api/status` | 当前任务 / 队列 / 最近结果 |
| `POST /api/cancel` `{id}` | 中断当前或移出队列 |
| `GET /api/gallery` / `POST /api/delete` | 画廊（支持 `filter=all\|fav\|private\|t2i\|edit\|alpha` 与 `q=`）。列表按索引版本缓存序列化 + gzip 的结果，带 ETag（没变就 304）|
| `POST /api/fav` `{id, fav}` / `POST /api/private` `{id, private}` | 切换画廊成品的收藏标记 / 隐私打码（毛玻璃遮罩）|
| `GET /api/thumb?id=` / `?up=<uploads 文件名>` | 成品 / 参考图的缩略图（webp），见下面「画廊性能」|
| `POST /api/config` `{models:{unet,clip,vae}}` / `{comfyui_url}` | 切换模型文件 / 改 ComfyUI 地址 |
| `GET /api/llm` / `POST /api/llm` `{base_url, api_key}` | 「AI 润色」模型桥的状态 / 连接（Harness 插件调用；`base_url` 为空 = 断开）|
| `POST /api/enhance` `{prompt, refs, hint?}` | 按 Qwen 2.1 规范改写提示词，返回 `{prompt, model}` |
| `POST /api/free` | 腾出显存：让 ComfyUI 卸掉三件套并释放显存 / 内存（`/free {unload_models, free_memory}`），返回前后空闲量；有任务在跑会拒绝。入口在网页「环境」面板 |

## 画廊性能（上千张之后）

- **缩略图只做一次、落盘缓存在 `thumbs/`**（单独目录：outputs 挂在外置盘或网络盘时，小文件仍留在本地快盘；丢了按需重做）。
  WebUI 没有 PIL，转码借 ComfyUI 的 `/view?preview=webp;70`（只重编码不缩放，1.5 MB PNG → 50–200 KB）：
  成品存图时顺手做好；老图启动后在后台补（自己在生成或 ComfyUI 上有别的任务就让路）；
  ComfyUI 那份产物没了就把本地文件借道它的 input 目录（固定名 `qiw_thumbsrc.*`）转一次。
  以前每次请求都现转，ComfyUI 在事件循环里同步跑 PIL，几十张一起来就排长队、采样时一张要 1 秒多。
- **响应头别叠两个 `Cache-Control`**：`_send` 以前固定先写 `no-store`，缩略图再追加 `immutable`，浏览器按 `no-store` 办，
  等于从来没缓存过；现在 extra 里给了就不再叠默认值。
- **`/api/gallery` 不再逐条 `is_file()`**：outputs 在外置/网络盘上时一千多条逐条 stat 要 2 秒，改成一次 `listdir` 拿集合（几毫秒）；
  `index.json` 按 (mtime, size) 做内存缓存，不再每个请求读 + 解析 3 MB。
- **轮询只换任务卡**：`renderJobs` 以前每秒整块重建全部成品卡，一千多张时页面卡死、正在加载的缩略图还会被打断；
  现在 `renderJobCards` 只动画廊最前面的任务卡，成品卡在新图完成时才重建。
- **详情弹窗**：大图先用画廊里已缓存的缩略图占位、原图后台载完再换；打开时预取左右相邻两张；参考图缩略条 / 胶囊用 `?up=` 缩略图，不再拿十几 MB 的原图当图标。

## 参数速记（来自官方模板说明）

- cfg 保持 1（官方路径），负向提示词只在 cfg > 1 时起作用
- 官方管线 40–50 步 euler，模板默认 25 步；步数少画面糊就往上加
- 编辑的 `resolution` 是参考图的**总像素预算**（非宽高，= K×1024 的平方），0 = 原图只取 32 倍数（官方模板默认）；节点默认 1024，最大 2048
- 透明图：提示词包成 `This is an RGBA format image with transparency. …. The image has an alpha channel and a transparent background.`
