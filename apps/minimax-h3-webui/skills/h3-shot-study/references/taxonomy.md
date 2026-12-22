# 词表：景别 / 类别 / 运镜 / 转场

四张表的键名就是 `shots.json` 里要填的值，`validate` 按表查，写错一个字母就拦。
**每个键都给了 H3 提示词里对应的英文写法**——拉片表反过来喂给 `h3-director` 写分镜时，
直接换成右边那列，不用再翻译一遍。

## 一、景别（`size`）

判据只有一条：**人占画面多高**。没人就看主体物占多大。

| 键 | 中文 | 判据 | H3 提示词写法 |
| --- | --- | --- | --- |
| `none` | 无景别 | 黑场、纯字卡、纯图形——画框里没有被取景的空间。**字卡和黑场一律用它**，别硬套景别 | —（H3 出不了字卡，见 `h3-prompt-writing/references/text-on-screen.md`） |
| `extreme-wide` | 大远景 | 人小于画高的 1/4，或根本找不到人：山川、城市、航拍 | `an extreme wide shot` / `an establishing wide shot` |
| `wide` | 全景 | 人占画高 1/3 到全身带环境，脚在画内 | `a wide shot, full-body framing` |
| `medium-wide` | 中全景 | 膝盖以上到全身，环境仍占大半 | `a medium-wide shot` |
| `medium` | 中景 | 腰以上，环境还看得清 | `a medium shot, waist-up framing` |
| `medium-close` | 中近景 | 胸以上，背景开始虚化——**对话戏的默认景别**，过肩镜通常也是它 | `a medium close-up, chest-up framing` |
| `close` | 特写 | 肩以上，脸占画面大半；物体特写同级 | `a close-up, her face filling the frame` |
| `extreme-close` | 大特写 | 五官局部、手指、物件细节，画面里只剩一件东西 | `an extreme close-up on his eyes / her hands / the letter` |

> 景别是 H3 接力段**锁不住**的东西（`h3-director/references/relay.md`），所以拉片时每一镜都要填，
> 不许写「同上」——回头写接力段提示词时，每一段都得把这个词重复写死。

## 二、类别（`category`）：这一镜在片子里干什么活

按**功能**判，不按距离：说话的特写是 `dialogue` 不是 `insert`。带「证据」的类别，
证据字段空着就过不了 `category-evidence` 门。

| 键 | 中文 | 判据 | 必须交的证据 |
| --- | --- | --- | --- |
| `establishing` | 定场 | 交代这是哪儿、有谁、什么时间。换景第一镜通常是它 | — |
| `subject` | 主体 | 跟着人或物走的常规叙事镜头 | — |
| `dialogue` | 对话 | 有人在说话，正反打的任意一边 | `audio` 非空（且实测响度不能是静音） |
| `reaction` | 反应 | 不说话，只有听、看、愣住——短剧里最便宜也最出戏的镜头 | `subjects` 非空 |
| `insert` | 插入特写 | 一个动作或细节被单独拎出来当重音：手按住箱盖、刀落下 | — |
| `pov` | 主观 | 画面就是某个人眼睛看到的东西 | — |
| `empty` | 空镜 | 画面里没有人，只有环境、天气、物件 | `subjects` 必须为空 |
| `product` | 产品展示 | 商品 / 界面被当作主角展示（广告片、带货片的主力） | — |
| `text-card` | 字卡 | 画面主体就是文字：标题、口播字幕卡、片尾版权 | `onscreenText` 非空 |
| `transition` | 转场镜头 | 这一镜本身是过渡：黑场、白闪、专门用来接的空景 | — |
| `archive` | 引用素材 | 屏摄、新闻画面、别人的片段、闪回的旧素材 | — |

`export` 到导演页时，`establishing` 会起一个新段——那是剪辑意图里的段落感，
拆 H3 分镜时应该顺着它。

## 三、运镜（`camera`）

键名与 **H3 官方运镜词一一对应**（`h3-prompt-writing/references/base-en.txt` §4.3），
写提示词时把右列的词嵌进句子里，再按需要补幅度和速度（`with small amplitude at slow speed`）。

`motion` 列是这种运镜在像素上**必然**留下的痕迹，`motion` 门只按它查一个方向：
**strong 类实测接近 0 一定是判错了**（机身动了像素不可能不变）。

| 键 | 中文 | motion | 判据 | H3 提示词写法 |
| --- | --- | --- | --- | --- |
| `static` | 固定 | still | 机位不动。**人在画面里跑也照样是固定** | `The camera holds a static shot` |
| `push-in` | 推 | strong | 机身整体靠近被摄体，背景透视跟着变 | `The camera pushes in` |
| `pull-out` | 拉 | strong | 机身整体后退 | `The camera pulls out` |
| `zoom-in` / `zoom-out` | 变焦推 / 拉 | strong | 焦段变化，**透视不变**——和推拉的区别就在背景会不会「涌过来」 | `The camera zooms in / out` |
| `pan-left` / `pan-right` | 左摇 / 右摇 | strong | 机位不动，机身水平转 | `The camera pans left / right` |
| `tilt-up` / `tilt-down` | 上摇 / 下摇 | strong | 机位不动，机身垂直转 | `The camera tilts up / down` |
| `truck-left` / `truck-right` | 左移 / 右移 | strong | 机身水平平移 | `The camera trucks left / right` |
| `pedestal-up` / `pedestal-down` | 升 / 降 | strong | 机身垂直升降 | `The camera pedestals up / down` |
| `tracking` | 跟拍 | strong | 跟着运动的主体走，主体在画框里位置基本不变 | `a tracking shot following …` |
| `arc` | 环绕 | strong | 绕着主体转圈 | `an arc shot around …` |
| `whip-pan` | 甩镜 | strong | 快到拉出模糊的摇，通常兼作转场 | `a whip pan` |
| `handheld` | 手持微晃 | subtle | 构图不变，画面持续小幅呼吸——纪实感的主要来源 | `the camera shakes slightly, handheld` |
| `shake` | 剧烈晃动 | strong | 大幅度抖动：爆炸、奔跑、假装摄影机被撞 | `the camera shakes strongly` |
| `rack-focus` | 变焦点 | subtle | 机位构图都不变，焦点在前后景之间转移 | `a rack focus from … to …` |
| `micro-push` | 微推 | subtle | 极慢的推，几秒内只走一点点——情绪镜头常用 | `the camera pushes in with small amplitude at slow speed` |
| `roll` | 旋转 | strong | 画面绕光轴转 | `the camera rolls clockwise / counterclockwise` |
| `drone` | 航拍移动 | strong | 空中机位的整体位移 | `an aerial tracking shot` |

**判法**：看 a / b 两张关键帧的取景差 + 实测运动值，两者打架**信实测**。
`static` 是默认项，不是备选项——人在跑就写跟拍是最常见的运镜幻觉。

## 四、转场（`transitionIn`）：这一镜是**怎么进来**的

可省略，省略 = 硬切。写了就得在表里。

| 键 | 中文 | 说明 |
| --- | --- | --- |
| `cut` | 硬切 | 一帧之内换画面。绝大多数镜头都是它 |
| `dissolve` | 叠化 | 两个画面重叠几帧到几十帧。**场景检测在这里最容易漏刀**，切点取叠化的中点 |
| `fade-in` | 淡入 | 从黑（或白）淡出画面 |
| `fade-out` | 淡出 | 画面淡到黑（或白）。黑场单独成镜时，它的入点就是 `fade-out` |
| `whip` | 甩切 | 靠一次甩镜的模糊接上 |
| `match-cut` | 匹配剪辑 | 前后两镜的形状或动作对齐了才切 |
| `wipe` | 划像 | 一条边推过画面 |
| `morph` | 特效转场 | 变形、粒子、模板动效 |

H3 段内换镜头用 `the camera cuts to`；`export` 时 `fade-in` 和 `dissolve` 会起新段，
其余转场都当硬切处理。

## 五、画面（`frame`）：要能拿去核对

一句话，12 字起，写**看得见的东西**：谁、在哪、做什么、画面里有什么显眼的物件或光。
写完自问：只看这句话，能不能从整部片里把这一镜找出来？

- 拦的：空话（氛围感 / 高级感 / 唯美 / 电影感…）、「这个镜头…」开头、两镜一字不差
- 不拦但没用的：只写情绪不写身体（「她很紧张」→「她把手指抠进袖口」）

给 H3 做仿写参考时，这一栏就是 `detailed_description` 的素材——按 `h3-performance` 的要求，
**动作要能拆成序列**，所以拉片时多记一个动作进度：「抬手—停住—放下」比「犹豫」有用。

## 六、字幕、台词、画面文字怎么归

| 看到的 | 归哪 | 写法 |
| --- | --- | --- |
| 有人在说话（烧录的对白字幕） | `audio` | `老太太：给我拿最猛的药` ——带说话人，多句用 `／` 分开 |
| 旁白 / 画外音 | `audio` | `旁白：事情的起因…` |
| 音效、配乐（拉给 H3 用时**必须记**） | `audio` | `刀切进肉的闷响` / `底噪：炉火噼啪` |
| 片名、字卡、界面文字、时间标注 | `onscreenText` | 原文照抄 |

H3 是音画一体的模型，成片里每一段都会自己出声——拉参考片时**声音栏留空等于扔掉一半信息**。
`audio-evidence` 门会用实测响度对账：写了「对话」却实测静音直接拦；有明显声音却没记只提示。

## 七、主体（`subjects`）与 `cast`

顶层 `cast` 声明人物：`{"id": "P1", "name": "老太太", "note": "主角，儿子在城里"}`。
每镜 `subjects` 填出场者的 id，`subjects` 门会查它在不在 cast 里。
没有 cast 也能跑（门跳过），但拉给 H3 用时**一定要建**——它就是 `h3-director` 里
`<Subject N>` 编号的雏形，note 就是素材说明的原料。
