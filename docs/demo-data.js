// Colab AI Studio — Static Interactive Demo Dataset (All assets sanitized & web-optimized)
window.STUDIO_DEMO = {
  gpu: { name: "NVIDIA RTX PRO 6000 Blackwell", vramTotal: 96.0, ramTotal: 168.0, ramUsed: 29.4, ccuBalance: 842.6, ccuRate: 12.35 },
  moduleVram: {
    image: 32.4, video: 44.8, canvas: 38.2, tela: 34.6, llm: 24.8,
    tts: 8.6, asr: 5.4, audio: 14.2, post: 18.5, lora: 52.0, render: 16.8, drive: 1.4
  },
  images: [
    {
      id: "qi-01",
      title: "江南烟雨 · 红伞汉服",
      src: "demo-media/img_01_jiangnan_hanfu.jpg",
      ratio: "1:1",
      res: "1024 × 1024",
      precision: "BF16",
      steps: 28,
      time: "6.2s",
      seed: 88429104,
      refs: [],
      prompt: "江南古镇细雨石板路，身着赤金暗纹汉服的少女手执红油纸伞回眸浅笑，乌篷船泊在烟雨河面，电影级自然光，85mm 浅景深，细腻肌肤与织物纹理。"
    },
    {
      id: "qi-02",
      title: "江南窗畔 · 一伞入梦",
      src: "demo-media/img_02_jiangnan_window.jpg",
      ratio: "16:9",
      res: "2048 × 1152",
      precision: "BF16",
      steps: 28,
      time: "7.1s",
      seed: 61904421,
      refs: ["@image1 江南红伞少女"],
      prompt: "保持 @image1 角色五官与发辫一致，换穿米白针织开衫站在临水雕花木窗边，手执红油纸伞微笑回望，窗外烟雨江南粉墙黛瓦，柔光电影色调。"
    },
    {
      id: "qi-03",
      title: "午夜暗房 · 银发少女与黑猫",
      src: "demo-media/img_03_midnight_cat.jpg",
      ratio: "16:9",
      res: "2048 × 1152",
      precision: "BF16",
      steps: 30,
      time: "6.8s",
      seed: 33091822,
      refs: [],
      prompt: "低饱和暗黑工作室背景，紫银长发少女穿炭灰针织毛衣坐在黑色皮质沙发上，怀抱一只金色瞳孔的蓬松黑猫，静谧温柔的棚拍主光，极简杂志封面质感。"
    },
    {
      id: "qi-04",
      title: "35mm 胶片 · 午后窗边逆光",
      src: "demo-media/img_09_tela_4090_sample.jpg",
      ratio: "1:1",
      res: "1024 × 1024",
      precision: "BF16",
      steps: 24,
      time: "5.4s",
      seed: 70241195,
      refs: [],
      prompt: "Kodak Portra 400 胶片质感，咖啡馆靠窗位置，温暖午后阳光透过玻璃洒在针织毛衣与发丝上，轻微自然颗粒与光晕，真实抓拍人像。"
    },
    {
      id: "qi-05",
      title: "霓虹契约 · 女主定妆照",
      src: "demo-media/img_04_noir_female.jpg",
      ratio: "9:16",
      res: "1152 × 2048",
      precision: "BF16",
      steps: 28,
      time: "6.5s",
      seed: 91827364,
      refs: [],
      prompt: "都市悬疑电影定妆照，利落齐肩短发女性身着黑色双排扣长风衣与暗红高领内搭，右手轻举一枚银色加密 U 盘，深灰影棚光效，眼神冷静锐利。"
    },
    {
      id: "qi-06",
      title: "霓虹契约 · 男主定妆照",
      src: "demo-media/img_05_noir_male.jpg",
      ratio: "9:16",
      res: "1152 × 2048",
      precision: "BF16",
      steps: 28,
      time: "6.4s",
      seed: 55102938,
      refs: [],
      prompt: "都市悬疑电影角色定妆照，挺拔冷峻男性穿深藏青羊毛大衣与全黑西装领带，极简深炭灰影棚侧逆光，电影级面部轮廓光。"
    },
    {
      id: "qi-07",
      title: "月夜药轩 · 宋风青年医者",
      src: "demo-media/img_06_song_scholar.jpg",
      ratio: "9:16",
      res: "1152 × 2048",
      precision: "BF16",
      steps: 26,
      time: "6.1s",
      seed: 44182710,
      refs: [],
      prompt: "宋代雅致古风角色全身设定图，青白竹纹交领长袍，肩背竹编药篓，双手捧一只泛着暖微光的青瓷小药瓶，素雅米灰背景，工笔写实质感。"
    },
    {
      id: "qi-08",
      title: "梧桐夜街 · 暖光烟火气",
      src: "demo-media/img_07_sycamore_street.jpg",
      ratio: "9:16",
      res: "1152 × 2048",
      precision: "BF16",
      steps: 25,
      time: "5.9s",
      seed: 22984103,
      refs: [],
      prompt: "深夜老城梧桐人行道实景摄影，暖黄路灯穿过梧桐叶洒在石板路面上，街边亮着温暖招牌的小店，真实城市夜色，无人物，适合作为视频场景锚点。"
    },
    {
      id: "qi-09",
      title: "蓝调时刻 · 都市露台客厅",
      src: "demo-media/img_08_bluehour_terrace.jpg",
      ratio: "9:16",
      res: "1152 × 2048",
      precision: "BF16",
      steps: 25,
      time: "5.8s",
      seed: 10948271,
      refs: [],
      prompt: "极简现代高层公寓客厅，暖黄落地灯与奶白弧形沙发、大理石茶几白玫瑰，敞开落地玻璃门外是蓝调时刻的远方城市天际线，建筑室内摄影。"
    }
  ],
  videos: [
    {
      id: "v-01",
      title: "长安雪夜花灯 · 电影感文生视频",
      engine: "MiniMax H3 · INT8 + Pika 6-Step",
      mode: "T2VA 文生音视频",
      src: "demo-media/vid_01_changan_lantern.mp4",
      poster: "demo-media/poster_01_lantern.jpg",
      ratio: "16:9",
      duration: "6.0s",
      fps: "24 fps",
      time: "38s",
      prompt: "盛唐长安雪夜长街，漫天细雪与温暖灯笼长廊，红衣唐装少女手提花灯在人群中微笑转身，镜头缓缓推进，带古风环境声效与脚步声。"
    },
    {
      id: "v-02",
      title: "江南烟雨 S1 · 临窗撑伞转身",
      engine: "MiniMax H3 · Ref2VA 参考生",
      mode: "I2VA 图生音视频",
      src: "demo-media/vid_02_jiangnan_s1.mp4",
      poster: "demo-media/poster_02_jiangnan_s1.jpg",
      ratio: "16:9",
      duration: "6.0s",
      fps: "24 fps",
      time: "34s",
      prompt: "从临水雕花木窗边缓缓推近，少女撑开红油纸伞轻轻旋转，柔和的烟雨微风拂起发丝，衔接古镇入梦转场。"
    },
    {
      id: "v-03",
      title: "江南烟雨 S2 · 伞落入梦烟雨巷",
      engine: "MiniMax H3 · Ref2VA 参考生",
      mode: "Ref2VA 角色锁定",
      src: "demo-media/vid_03_jiangnan_s2.mp4",
      poster: "demo-media/poster_03_jiangnan_s2.jpg",
      ratio: "16:9",
      duration: "6.0s",
      fps: "24 fps",
      time: "36s",
      prompt: "红衣汉服少女举起红油纸伞在江南雨巷轻盈旋舞，河面乌篷船缓缓划过，细雨涟漪，电影级长镜头跟拍。"
    },
    {
      id: "v-04",
      title: "江南烟雨 S4 · 华灯乌篷夜泊",
      engine: "MiniMax H3 · FL2VA 首尾帧",
      mode: "FL2VA 首尾帧衔接",
      src: "demo-media/vid_04_jiangnan_boat.mp4",
      poster: "demo-media/poster_04_jiangnan_boat.jpg",
      ratio: "16:9",
      duration: "6.0s",
      fps: "24 fps",
      time: "35s",
      prompt: "暮色降临，两岸灯笼次第点亮，少女坐在挂满暖黄灯笼的乌篷船头，镜头缓慢拉远呈现整条江南水乡夜景倒影。"
    },
    {
      id: "v-05",
      title: "霓虹契约 · 雨夜天台对峙",
      engine: "MiniMax H3 · Ref2VA 双人锁定",
      mode: "Ref2VA 双角色对白",
      src: "demo-media/vid_05_neon_rooftop.mp4",
      poster: "demo-media/poster_05_neon_rooftop.jpg",
      ratio: "9:16",
      duration: "6.0s",
      fps: "24 fps",
      time: "41s",
      prompt: "霓虹摩天楼雨夜天台，撑黑伞的男女主角正面交锋，细雨在赛博蓝红霓虹中拉出光轨，电影级双人中景与情绪特写。"
    },
    {
      id: "v-06",
      title: "硬核广场舞 · 五层楼巨型音箱墙",
      engine: "Tela v0.5.25 · INT8 硬件直出",
      mode: "Tela I2V 极速直出",
      src: "demo-media/vid_06_tela_4090.mp4",
      poster: "demo-media/poster_06_tela_4090.jpg",
      ratio: "9:16",
      duration: "6.0s",
      fps: "24 fps",
      time: "22s",
      prompt: "夕阳下的小区广场，白衣大爷淡定拧开保温杯站在五层楼高的巨型音响塔前，身后广场舞方阵整齐起舞，超现实喜剧大片感。"
    }
  ],
  canvasProjects: [
    {
      id: "proj-jiangnan",
      name: "《江南烟雨 · 一伞入梦》16:9 国风 MV",
      badge: "4 镜头连续分镜 · Ref2VA 锁脸",
      characters: [
        { name: "女主 · 现代造型", img: "demo-media/img_02_jiangnan_window.jpg", tag: "Ref #1 · Qwen 2.1 BF16" },
        { name: "女主 · 红衣汉服", img: "demo-media/img_01_jiangnan_hanfu.jpg", tag: "Ref #2 · Qwen 2.1 BF16" }
      ],
      shots: [
        {
          id: "S01", title: "Shot 01 · 窗畔起伞", duration: "6.0s",
          camera: "缓推中景 → 360° 旋伞转场",
          video: "demo-media/vid_02_jiangnan_s1.mp4", poster: "demo-media/poster_02_jiangnan_s1.jpg",
          dialogue: "（旁白/轻笛）推开雕花木窗，一柄红伞，便落进百年前的烟雨。",
          status: "已锁帧"
        },
        {
          id: "S02", title: "Shot 02 · 雨巷旋舞", duration: "6.0s",
          camera: "跟拍平移 · 浅景深水面倒影",
          video: "demo-media/vid_03_jiangnan_s2.mp4", poster: "demo-media/poster_03_jiangnan_s2.jpg",
          dialogue: "（环境声：细雨滴落伞面 + 潺潺桨声）",
          status: "已锁帧"
        },
        {
          id: "S03", title: "Shot 03 · 华灯夜泊", duration: "6.0s",
          camera: "高机位航拍拉远 · 暖灯冷雾对比",
          video: "demo-media/vid_04_jiangnan_boat.mp4", poster: "demo-media/poster_04_jiangnan_boat.jpg",
          dialogue: "（尾声）船行灯影里，一梦不愿醒。",
          status: "已成片"
        }
      ]
    },
    {
      id: "proj-neon",
      name: "《霓虹契约 · 雨夜天台》9:16 赛博短剧",
      badge: "双角色一致性 · 竖屏影视级",
      characters: [
        { name: "林岚 · 调查员", img: "demo-media/img_04_noir_female.jpg", tag: "Ref #1 · 黑色风衣" },
        { name: "陆沉 · 情报官", img: "demo-media/img_05_noir_male.jpg", tag: "Ref #2 · 藏青大衣" }
      ],
      shots: [
        {
          id: "S01", title: "Shot 01 · 雨夜天台对峙", duration: "6.0s",
          camera: "双人中景 → 推近对白",
          video: "demo-media/vid_05_neon_rooftop.mp4", poster: "demo-media/poster_05_neon_rooftop.jpg",
          dialogue: "「加密盘我带来了，但条件你得先兑现。」",
          status: "已锁帧"
        },
        {
          id: "S02", title: "Shot 02 · 长安回忆插叙", duration: "6.0s",
          camera: "暖调闪回 · 慢动作回眸",
          video: "demo-media/vid_01_changan_lantern.mp4", poster: "demo-media/poster_01_lantern.jpg",
          dialogue: "（回忆闪回：雪夜灯火长街的旧约）",
          status: "已锁帧"
        },
        {
          id: "S03", title: "Shot 03 · 赛博都市空镜", duration: "4.0s",
          camera: "蓝调露台静镜 · 字幕压尾",
          video: "demo-media/vid_04_jiangnan_boat.mp4", poster: "demo-media/img_08_bluehour_terrace.jpg",
          dialogue: "（片尾字幕：未完待续 · EP02）",
          status: "待渲染"
        }
      ]
    }
  ],
  llmThreads: [
    {
      id: "t1",
      title: "把江南烟雨拆成 3 个 MiniMax H3 分镜提示词",
      messages: [
        { role: "user", text: "我刚用 Qwen Image 2.1 生成了现代窗边撑伞和汉服红伞两张图，帮我拆成 3 个 6 秒的 MiniMax H3 连续分镜，要求运镜丝滑、带环境声描述。" },
        { role: "assistant", meta: "Qwen4-35B-A3B · 198.4 tok/s · 131K ctx", text: "好的，已按「现代入梦 → 雨巷旋舞 → 华灯夜泊」的三段式节奏拆好分镜，可直接点左侧按钮送入【导演画布】：\n\n**Shot 01（0–6s · 窗畔起伞）**\n- 运镜：中景缓慢推近，少女撑开红油纸伞轻转 180°，利用伞面遮挡完成时空切换。\n- 声景：轻柔竹笛起音 + 窗外细密雨滴声。\n\n**Shot 02（6–12s · 烟雨长巷）**\n- 运镜：低机位横向跟拍，红衣汉服少女沿湿润青石板旋步，远处乌篷船缓缓划过水雾。\n- 声景：石板轻步声 + 木桨划水涟漪。\n\n**Shot 03（12–18s · 华灯夜泊）**\n- 运镜：从船头特写拉升至高机位全景，两岸暖琥珀灯笼倒映墨绿河面。\n- 声景：古筝泛音收尾，渐隐至寂静。" }
      ]
    },
    {
      id: "t2",
      title: "怎么把云端 11 合一工作站接进 Claude Code？",
      messages: [
        { role: "user", text: "我已经跑通了 ./studio.sh start，怎么让本机的 Claude Code 自动调用我的云端生图、视频和语音转录接口？" },
        { role: "assistant", meta: "Qwen4-35B-A3B · 214.6 tok/s · 131K ctx", text: "非常简单！这套网关原生内置了 AI Agent 自描述协议，只需要 2 步：\n\n1. 在本地终端运行 `./studio.sh ai-info`，复制输出的 `/llms.txt` 地址、Basic Auth 和 OpenAI Bearer Key；\n2. 直接发给 Claude Code：\n> 「请先读取 `https://你的域名/llms.txt` 和 `/openapi.json`，用里面的图像、视频和 ASR 接口帮我批量制作一条 15 秒产品短片。」\n\nAgent 会自动发现 11 套服务的端点、鉴权头和显存释放接口，全程免人工点按钮。" }
      ]
    }
  ],
  ttsEngines: [
    { id: "f5", name: "F5-TTS", badge: "极速 · 超实时", vram: "2.5 GB", rtf: "0.18x", sr: "24 kHz", desc: "336M Flow Matching 并行生成，批量配音首选，200 字仅需 4 秒。" },
    { id: "index", name: "IndexTTS-2", badge: "最稳 · 情感可控", vram: "6.0 GB", rtf: "1.9x", sr: "22 kHz", desc: "免参考文本，3~30 秒参考音频全稳，支持 emo_text 细腻情感控制。" },
    { id: "voxcpm", name: "VoxCPM2", badge: "48kHz 音质天花板", vram: "8.2 GB", rtf: "1.1x", sr: "48 kHz", desc: "广播级高频细节与呼吸感还原，适合旁白解说与有声书。" },
    { id: "qwen", name: "Qwen3-TTS", badge: "最像本人声线", vram: "5.4 GB", rtf: "0.9x", sr: "24 kHz", desc: "1.7B 底座极强风格迁移能力，中英混读自然无违和。" },
    { id: "vibevoice", name: "VibeVoice-1.5B", badge: "1~4人播客对话", vram: "9.5 GB", rtf: "0.8x", sr: "24 kHz", desc: "多角色播客长音频一次生成，接话、停顿与语气连贯自然。" }
  ],
  asrSegments: [
    { start: "00:00:00,200", end: "00:00:02,650", text: "欢迎来到 Colab AI Studio 云端创作工作站，" },
    { start: "00:00:02,650", end: "00:00:05,800", text: "只需一张云端 GPU，就能把生图、视频、配音与 3D 渲染全部装进浏览器。" },
    { start: "00:00:05,800", end: "00:00:08,950", text: "切页自动释放显存，手机和电脑随时打开即用，用完一键停机绝不浪费算力。" }
  ]
};
