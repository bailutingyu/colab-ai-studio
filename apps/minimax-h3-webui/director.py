"""导演 —— 一个素材库 + 一整个长剧本，跑到成片。

    素材库（图/视频/音频，可整包导入本地文件夹）
      → ⓪AI 梳理：逐份看过并写出说明，说明是后面写提示词的原料
      → ①拆分镜：LLM 决定分几段、每段多长、**每段挑哪些素材**、**要不要接力**
      → ②写提示词：按该段自己的编号表写成官方六段式 Ref2VA
      → ③出片：按顺序跑，接力段钉住上一段末尾
      → ④一键成片：ffmpeg 顺序拼接

两个关键设计：

**编号按段算，不是全片固定。** 单段最多带 9 图 + 3 视频 + 3 音频（模型硬上限），
但素材库可以放得多得多。每段只挑用得上的，`<Picture 1>` 在不同段可以指不同素材——
所以写提示词和装配工作流必须共用同一张 `assets.manifest()`，两边同源就不会错位。

**接力是按段可选的开关，不是整片模式。** Motion Context 插在 conditioning 之后，
与 t2v/i2v/r2v 无关，所以「全程参考生锁身份 + 需要无缝的地方开接力」是可行的，
不用在两个 34GB 权重之间切换。同一镜头内的连续动作开，换镜头就别开。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

import assets as amod
import comfy_api
import deps
import llm
import runner
import workflow as wfmod

HERE = Path(__file__).resolve().parent
GUIDE = HERE / "skills" / "h3-prompt-writing" / "references" / "ref-en.txt"
PLAN_FILE = "director.json"

MAX_SHOTS_PER_CLIP = 4          # 官方硬规则：单段最多 4 个镜头
DEFAULT_CLIP_SECONDS = 8.0


class DirectorError(RuntimeError):
    """剧本/素材/编排层面的问题，页面上直接显示给用户。"""


# ---------- 计划的读写 ----------


def blank_plan() -> dict:
    return {
        "title": "", "script": "",
        "target_seconds": 0,         # 0 / 空 ＝ 让 AI 自己决定总时长
        "clip_seconds": DEFAULT_CLIP_SECONDS,
        "aspect": "16:9", "quality": "high", "steps": wfmod.DEFAULT_STEPS,
        "sage": True, "sparse": False, "turbo": False,     # turbo=试稿档，正片默认关
        "ref_image_size": "match", "style": "",
        "allow_chain": True,         # 允许 LLM 决定接力（插件没装会自动关）
        "models": {},                # 主模型档等，空＝服务端按候选表挑推荐档
        "assets_dir": "",            # 上次导入的本地文件夹，方便再来一次
        "pool": [], "clips": [],
        "next_slot": 1, "stitched": "", "updated": "",
    }


def load_plan(proj: Path) -> dict:
    f = proj / PLAN_FILE
    if not f.exists():
        return blank_plan()
    try:
        got = json.loads(f.read_text("utf-8"))
    except (json.JSONDecodeError, OSError):
        return blank_plan()
    if not isinstance(got, dict):
        return blank_plan()
    return backfill_takes({**blank_plan(), **got}, proj)


def take_of(clip: dict) -> dict:
    """当前选用的那一版；没有 takes 的老数据回退到扁平字段。"""
    ts = clip.get("takes") or []
    if not ts:
        return {k: clip.get(k) for k in ("file", "seed", "slot", "secs", "seconds")}
    i = int(clip.get("take") or 0)
    return ts[i] if 0 <= i < len(ts) else ts[-1]


def apply_take(clip: dict, i: int) -> dict:
    """把第 i 版设为当前版：takes 是真相，扁平字段只是它的镜像。

    保留镜像是为了让 stitch/review/前端下载这些老代码一行都不用改。
    """
    ts = clip.get("takes") or []
    if not ts:
        return clip
    i = max(0, min(i, len(ts) - 1))
    t = ts[i]
    clip["take"] = i
    for k in ("file", "seed", "slot", "secs", "seconds"):
        if t.get(k) is not None:
            clip[k] = t[k]
    return clip


def backfill_takes(plan: dict, proj: Path) -> dict:
    """给老 plan 补出 takes 历史。

    段产物从来没被删过（重跑只是写一个新时间戳的文件），所以磁盘上就是
    完整的版本史，只是 clip.file 这个单值字段把指针覆盖掉了。这里按
    dir_<idx>_ 前缀把它们捡回来，最新的那个＝当前版。
    """
    for c in plan.get("clips") or []:
        if c.get("takes"):
            continue
        idx = int(c.get("idx") or 0)
        cur = c.get("file") or ""
        found = sorted(p.name for p in proj.glob(f"dir_{idx:02d}_*.mp4")) if proj else []
        if cur and cur not in found:
            found.append(cur)
        if not found:
            c["takes"], c["take"] = [], 0
            continue
        # 只有当前那一版知道 seed/slot，历史版本的这些字段已经丢了
        c["takes"] = [
            {"file": n, "at": _stamp_of(n),
             **({"seed": c.get("seed"), "slot": c.get("slot"), "secs": c.get("secs"),
                 "seconds": c.get("seconds")} if n == cur else {})}
            for n in found]
        c["take"] = found.index(cur) if cur in found else len(found) - 1
    return plan


def _stamp_of(name: str) -> str:
    """dir_30_20260816_101500.mp4 → 2026-08-16 10:15:00"""
    m = re.search(r"_(\d{8})_(\d{6})", name)
    if not m:
        return ""
    d, t = m.group(1), m.group(2)
    return f"{d[:4]}-{d[4:6]}-{d[6:]} {t[:2]}:{t[2:4]}:{t[4:]}"


def save_plan(proj: Path, plan: dict) -> dict:
    proj.mkdir(parents=True, exist_ok=True)
    plan["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    tmp = proj / (PLAN_FILE + ".tmp")
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(proj / PLAN_FILE)
    return plan


def chain_slug(proj: Path) -> str:
    """每个项目一个 ASCII 短名，用作 ComfyUI output 下存 latent 的子目录。

    项目名多半是中文，直接拿去当远端路径不稳妥，取绝对路径的短 hash。
    """
    return hashlib.md5(str(proj.resolve()).encode("utf-8")).hexdigest()[:8]


def chain_dir(proj: Path) -> str:
    """这个项目专属的 latent 子目录（Load 节点的 latent_path 直接吃这个）。

    **必须是一个真实存在的文件夹**，不能再拼别的字符串上去当 Save 的
    filename_prefix 用——插件的 Save/Load 语义不对称：Save 的 filename_prefix
    按最后一个 "/" 切成"文件夹 + 文件名前缀"，Load 的 latent_path 则要求
    直接是一个文件夹（内部按 clip_index 扫）。两边混用同一个字符串会导致
    Save 把 "h3_context/<slug>" 拆成文件夹 h3_context + 前缀 <slug>，
    文件直接摊在**所有项目共用**的 h3_context/ 根目录下（实测踩过：
    另一个进程也在用这同一个 ComfyUI，根目录下已经躺着别人的 clip_0000N
    同名文件，clip_index 一样会撞车）；而 Load 传同一个字符串去找文件夹，
    "h3_context/<slug>" 从来没被真正建成过目录，直接 FileNotFoundError。
    所以 Save 那边要在这个目录名后面再接一段固定前缀（见 _do_render 里的
    chain_prefix=f"{chain_dir(...)}/clip"），让它老老实实建出这个子目录，
    Load 才能找到。"""
    return f"{wfmod.CHAIN_DIR}/{chain_slug(proj)}"


def alloc_slot(plan: dict) -> int:
    """给这次生成分配一个 latent 槽位。只增不减，重跑不会覆盖别人的链。"""
    slot = int(plan.get("next_slot") or 1)
    plan["next_slot"] = slot + 1
    return slot


# ---------- 计划体检 ----------

# 每条体检项一个短 id：文案给页面看，id 给 .gates.jsonl 记账（见 log_gates / gate_stats）。
# 加新检查项先在这里登记，否则 stats 不认识它、也报不出「从没响过」。
GATES = {
    "use": "素材引用不在库里 / 超出单段上限",
    "guide": "配音不在库里或不是音频",
    "shots-max": "分镜表镜头数超过单段上限",
    "seconds": "段时长不在 2–15 秒",
    "long-clip": "段超过 13 秒（画面后段会变灰噪）",
    "chain-frames": "接力段采样超过 294 帧",
    "no-use": "参考生段一份素材都没挑",
    "chain-first": "第 1 段勾了接力",
    "zh-leak": "台词以外出现中文",
    "multi-speaker": "一段多人开口",
    "no-shut": "同框他人没写闭嘴",
    "shot-count": "提示词镜头数超过单段上限",
    "shot-numbering": "[Shot k] 编号不从 1 起连号",
    "shot-mismatch": "提示词镜头数与分镜表不一致",
    "shot-time": "切点时刻越界或不递增",
    "shot-time-missing": "切镜头没写切点时刻",
    "keyframe-time": "关键帧对齐秒数超过段时长",
    "line-density": "台词密度过高",
    "file-gone": "成片文件已被删除",
    "no-prompt": "还没写提示词",
    "chain-prev-failed": "接力段的前一段是失败状态",
    "chain-orphan": "接力段的前一段没有 latent 槽位",
    "chain-stale": "接力段接的是上一段的旧版本",
    "total-seconds": "总时长与目标差太多",
    "no-script": "剧本栏为空",
}

GATE_LOG = ".gates.jsonl"       # 放在 outputs/ 根下，跨项目一份


def _description_body(t: str) -> str:
    """六段式里镜头正文那一段。subject_definitions / retention_analysis 也会提 [Shot N]
    （"appears in [Shot 1], [Shot 2]"），数镜头只能看这里。文生/图生的三字段格式叫
    integrated_multimodal_description，一并认。找不到字段头就整条当正文。"""
    m = re.search(r"(?:detailed_description|integrated_multimodal_description)\s*:(.*?)"
                  r"(?:\n\s*overall_soundscape\s*:|\Z)", t, flags=re.S | re.I)
    return m.group(1) if m else t


def review(plan: dict, proj: Path | None = None) -> dict:
    """出片前把整个方案过一遍，问题都摆到页面上，别等跑到一半才炸。"""
    pool = plan.get("pool") or []
    clips = plan.get("clips") or []
    problems, notes, gates = [], [], []

    def P(gate: str, msg: str) -> None:       # 拦出片
        problems.append(msg)
        gates.append({"gate": gate, "level": "problem", "msg": msg})

    def N(gate: str, msg: str) -> None:       # 只提醒
        notes.append(msg)
        gates.append({"gate": gate, "level": "note", "msg": msg})

    by_id = {a.get("id"): a for a in pool}
    for c in clips:
        head = f"第 {c['idx']} 段"
        for b in amod.check_use(pool, c.get("use") or []):
            P("use", f"{head}：{b}")
        if c.get("guide"):
            g = by_id.get(c["guide"])
            if not g:
                P("guide", f"{head}：配音 {c['guide']} 已经不在素材库里了")
            elif g.get("kind") != "audio":
                P("guide", f"{head}：配音 {c['guide']} 不是音频（是{amod.KIND_LABEL.get(g.get('kind'), '?')}）")
        if c.get("shots", 1) > MAX_SHOTS_PER_CLIP:
            P("shots-max", f"{head}：{c['shots']} 个镜头，超过单段上限 {MAX_SHOTS_PER_CLIP} 个")
        sec = float(c.get("seconds") or 0)
        if not (wfmod.MIN_SECONDS <= sec <= wfmod.MAX_SECONDS):
            P("seconds", f"{head}：时长 {sec:g}s 不在 2–15 秒之间")
        elif sec > 13:
            # 节点允许到 15 秒，但 4090+SageAttention 实测 15 秒（362 帧）必坏：
            # 画面后段变一片灰、声音正常、不报错。13 秒（328 帧）验证完好。
            N("long-clip", f"{head}：{sec:g} 秒偏长。实测单段超过 13 秒画面后段会变灰噪"
                           f"（声音正常、不报错），建议压到 12 秒以内，"
                           f"更长的连续镜头用接力拆段")
        if c.get("chain") and wfmod.chain_length(sec)[0] > 294:
            # 接力段要多采样 ctx 帧，12 秒就采到 311 帧、越过 ~308 那条线，
            # 尾部几帧溶成灰噪；而这几帧正好落进下一段 ctx 取的窗口里，
            # 于是下一段失去视觉锚点、直接跑成另一个镜头（t2v 尤其致命）。
            # 交付 272 帧 / 11.33 秒这一档采样正好 294，落回安全区。
            P("chain-frames", f"{head}：接力段 {sec:g} 秒会采样 "
                              f"{wfmod.chain_length(sec)[0]} 帧，尾部要崩灰噪并污染下一段的"
                              f"接力上下文——改成 11.3 秒（采样 294 帧）")
        if not (c.get("use") or []):
            # 全程 r2v 锁身份，一段一个参考都不带是提交不了的
            P("no-use", f"{head}：一份素材都没挑——参考生模式每段至少带 1 份"
                        f"（通常是主角人物图，顺便锁全片身份）")
    if clips and clips[0].get("chain"):
        P("chain-first", "第 1 段不能接力（前面没有可接的片段）")

    # 提示词层面的机器可判项。出片一段要 6–15 分钟，这些错误靠人在几十段里看是看不出来的。
    zh_leak, multi_spk, no_shut = [], [], []
    for c in clips:
        t = c.get("prompt") or ""
        if not t:
            continue
        body = re.sub(r"<d>.*?</d>", "", t, flags=re.S)      # 挖掉台词通道
        if re.search(r"[一-鿿]", body):
            # 非台词位置的中文会被模型当台词念出来（实测：连"无台词"三个字都会被读）
            zh_leak.append(str(c["idx"]))
        spk = set(re.findall(r"\((S\d)\)[^<]*<d>", t))
        if len(spk) > 1:
            multi_spk.append(str(c["idx"]))
        elif spk and len(c.get("use") or []) > 2 and not re.search(
                r"no (mouth|lip) movement|mouths? (must )?stay closed", t, re.I):
            # 有人说话、且同框还有别人，却没写"其余人闭嘴"——官方认定的头号失败模式
            no_shut.append(str(c["idx"]))
    if zh_leak:
        P("zh-leak", f"第 {'/'.join(zh_leak)} 段：台词以外的位置出现中文，"
                     f"会被模型当台词念出来。六段式除 <d> 内的台词外必须全英文")
    if multi_spk:
        N("multi-speaker", f"第 {'/'.join(multi_spk)} 段有 2 个以上说话人。H3 走原生音频，"
                           f"一段多人开口容易串戏、口型错乱，建议拆成「A 说→反应拍→B 说」")
    if no_shut:
        N("no-shut", f"第 {'/'.join(no_shut)} 段有人说话、同框还有其他人，但没写"
                     f"「非说话人闭嘴」。建议补一句正向＋负向配对的闭嘴描述")

    # 镜头结构与台词密度：分镜表上的数字和提示词正文必须对得上——改了秒数忘改
    # 提示词、加了一镜忘改分镜表，都是几十段里肉眼看不出来的错。
    for c in clips:
        t = c.get("prompt") or ""
        if not t:
            continue
        head = f"第 {c['idx']} 段"
        sec = float(c.get("seconds") or 0)
        body = _description_body(t)
        ks = sorted({int(k) for k in re.findall(r"\[Shot (\d+)\]", body)})
        if ks:
            want = int(c.get("shots") or 1)
            if ks[-1] > MAX_SHOTS_PER_CLIP:
                P("shot-count", f"{head}：提示词写到了 [Shot {ks[-1]}]，超过单段上限 "
                                f"{MAX_SHOTS_PER_CLIP} 个镜头")
            elif ks != list(range(1, ks[-1] + 1)):
                P("shot-numbering", f"{head}：镜头编号不连续（"
                                    f"{'、'.join(f'[Shot {k}]' for k in ks)}），要从 [Shot 1] 起连号")
            elif ks[-1] != want:
                N("shot-mismatch", f"{head}：提示词写了 {ks[-1]} 个镜头，分镜表记的是 {want} 个"
                                   f"——改一处让两边一致")
            # 官方格式：切镜头以 "At 00:0X.XXX," 开头，时刻严格递增且落在段内
            times, missing = [], []
            for k in ks[1:]:
                m = re.search(rf"\[Shot {k}\]\s*At (\d{{1,2}}):(\d{{2}})\.(\d{{1,3}})", body)
                if not m:
                    missing.append(f"[Shot {k}]")
                    continue
                times.append((k, int(m[1]) * 60 + int(m[2]) + int(m[3].ljust(3, "0")) / 1000))
            if missing:
                N("shot-time-missing", f"{head}：{'、'.join(missing)} 没写切点时刻。官方格式是"
                                       f"每个切镜头以「At 00:0X.XXX, the camera cuts to …」开头")
            bad, prev = [], 0.0
            for k, tm in times:
                if tm <= prev or (sec and tm >= sec):
                    bad.append(f"[Shot {k}] At {tm:.3f}s")
                prev = tm
            if bad:
                P("shot-time", f"{head}：切点时刻 {'、'.join(bad)} 不递增或超出段时长 {sec:g} 秒"
                               f"——改秒数要连提示词一起改")
        # 关键帧对齐句（首帧 / 尾帧 / 中间关键帧钉时刻）：钉的秒数不能超过段时长
        marks = [float(x) for x in re.findall(r"aligns with the (\d+(?:\.\d+)?)-second mark", t)]
        marks += [float(x) for x in re.findall(r"at (\d+(?:\.\d+)?) seconds into the target video", t)]
        over = [f"{m:g}s" for m in marks if sec and m > sec]
        if over:
            P("keyframe-time", f"{head}：关键帧钉在 {'、'.join(over)}，超出段时长 {sec:g} 秒")
        # 台词密度：实测 6 秒段超约 4.5 字/秒就开始赶（库里最高 4.8 也出了片），
        # 6 字/秒以上正常人说不出来，拦下；4.5–6 提醒加秒或拆句。
        # 低密度不设门——曾怀疑低密度会长出无关人声，18 段对照实验证明是个例。
        lines = "".join(re.findall(r"<d>(.*?)</d>", t, flags=re.S))
        zh = len(re.findall(r"[一-鿿]", lines))
        if zh and sec:
            dens = zh / sec
            if dens > 6:
                P("line-density", f"{head}：台词 {zh} 字塞进 {sec:g} 秒（{dens:.1f} 字/秒），"
                                  f"说不完——加秒或拆到下一段")
            elif dens > 4.5:
                N("line-density", f"{head}：台词 {zh} 字 / {sec:g} 秒 = {dens:.1f} 字/秒，"
                                  f"超过 4.5 会赶（甜区 3–4.5）。建议加 1–2 秒或砍一句")

    if proj is not None:
        gone = [str(c["idx"]) for c in clips if c.get("status") == "done"
                and c.get("file") and not (proj / str(c["file"])).exists()]
        if gone:
            N("file-gone", f"第 {'/'.join(gone)} 段的成片文件已被删除（可能在画廊里删的），"
                           f"拼接会跳过；要补就单独重跑那几段")

    # 缺提示词合成一条，否则十几段就刷屏了
    no_prompt = [str(c["idx"]) for c in clips if not c.get("prompt")]
    if no_prompt:
        N("no-prompt", f"第 {'/'.join(no_prompt)} 段还没有提示词，点「② 写提示词」"
                       if len(no_prompt) < len(clips) else "还没有写提示词，点「② 写提示词」")

    # 接力依赖：只有前一段"跑失败了"才值得提醒 ——
    # 前一段还没跑不算问题，顺序执行到那儿自然就有 latent 了。
    broken = [str(c["idx"]) for i, c in enumerate(clips)
              if c.get("chain") and i > 0 and clips[i - 1].get("status") == "failed"]
    if broken:
        N("chain-prev-failed", f"第 {'/'.join(broken)} 段要接力，但它前一段是失败状态，"
                               f"得先把前一段跑出来，否则这几段会退回硬切")

    # 前一段出片了、却没有 latent 槽位：多半是这个方案从别的项目迁进来的 ——
    # latent 存在 ComfyUI 的 h3_context/<项目绝对路径的 md5>/ 下，项目一换路径
    # 就对不上，跟不过来。这种情况前一段状态是 done，上面那条查不出来，
    # 但一跑就静默退化成硬切，得提前说。
    orphan = [str(c["idx"]) for i, c in enumerate(clips)
              if c.get("chain") and i > 0
              and clips[i - 1].get("status") == "done"
              and not clips[i - 1].get("slot")]
    if orphan:
        N("chain-orphan", f"第 {'/'.join(orphan)} 段勾了接力，但它前一段没有 latent 槽位"
                          f"（方案是从别的项目迁来的，latent 留在原项目那边），"
                          f"照这样跑会退回硬切。要真的接上，把前一段连着这几段一起重跑")

    # 切过版本导致的接力断链：slot 是某一次生成留下的 latent 槽位，
    # 把上一段切回旧版后，这一段当初接的那个 slot 就不是现在这一版的了。
    # 画面会突变，但状态全是 done、日志也不报错，不提示根本查不出来。
    stale = []
    for i, c in enumerate(clips):
        if not (c.get("chain") and i > 0 and c.get("status") == "done"):
            continue
        prev = clips[i - 1]
        if not (prev.get("takes") and len(prev["takes"]) > 1):
            continue
        # 这一段是接着上一段的哪一版跑的？找 slot 对得上的那一版
        mine = (c.get("takes") or [{}])[int(c.get("take") or 0)] if c.get("takes") else {}
        born = mine.get("chained_slot")
        if born is not None and born != prev.get("slot"):
            stale.append(str(c["idx"]))
    if stale:
        N("chain-stale", f"第 {'/'.join(stale)} 段是接着上一段的另一版跑的——上一段后来切了版本，"
                         f"这几段接的 latent 已经对不上，画面会在接缝处突变。要么把上一段切回去，"
                         f"要么重跑这几段")

    total = sum(c.get("seconds") or 0 for c in clips)
    want = float(plan.get("target_seconds") or 0)
    if want and clips and abs(total - want) > max(8, want * 0.12):
        N("total-seconds", f"分镜总时长 {total:g} 秒，和目标 {want:g} 秒差得有点多")

    # 剧本为空不挡出片，但要提一句：代理直接写 clips 时很容易忘了回填 script，
    # 分镜表齐全、剧本栏却是空的，回头想改片子就没有那份总纲可依。
    if clips and not (plan.get("script") or "").strip():
        N("no-script", "剧本栏是空的——分镜已经有了，但没有整体剧本。"
                       "想改片子时没有总纲可依，建议补一段梗概")

    return {"problems": problems, "notes": notes, "gates": gates,
            "total_seconds": round(total, 1)}


# ---------- 门日志：哪条体检最常响 ----------
#
# 体检结果本来看完就没了，「代理最常犯哪条」只能靠印象。这里把每次结果追加到
# outputs/.gates.jsonl，gate_stats 读回来回答三件事：
#   哪道门最常响   → 那条规则最常被无视，该改的是 skills 里的措辞
#   哪道门从没响过 → 可能是死门，也可能规则已经被内化
#   失败文案长什么样 → 反复出现却没有门的那类问题，只能靠人看
# 同一项目连续两次结果一样就不重复记（页面上每改一格就 save 一次，不去重会灌满）。
# 写不进去静默跳过——日志是附加价值，不能挡主流程。

_last_logged: dict[str, str] = {}


def log_gates(proj: Path, rev: dict, event: str) -> None:
    rows = rev.get("gates") or []
    sig = json.dumps([(g["gate"], g["msg"]) for g in rows], ensure_ascii=False)
    if _last_logged.get(proj.name) == sig:
        return
    _last_logged[proj.name] = sig
    at = time.strftime("%Y-%m-%dT%H:%M:%S")
    out = [{"kind": "run", "at": at, "project": proj.name, "event": event,
            "problems": len(rev.get("problems") or []), "notes": len(rev.get("notes") or [])}]
    out += [{"kind": "fail", "at": at, "project": proj.name,
             "gate": g["gate"], "level": g["level"], "msg": g["msg"]} for g in rows]
    try:
        with open(proj.parent / GATE_LOG, "a", encoding="utf-8") as f:
            f.write("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in out))
    except OSError:
        pass


def gate_stats(root: Path) -> dict:
    """汇总 outputs/.gates.jsonl。ranked 按响的次数降序，silent 是登记了但从没响过的门。"""
    try:
        lines = (root / GATE_LOG).read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    runs = clean = 0
    since = ""
    by: dict[str, dict] = {}
    for ln in lines:
        try:
            r = json.loads(ln)
        except ValueError:
            continue
        if not isinstance(r, dict):
            continue
        since = since or str(r.get("at") or "")
        if r.get("kind") == "run":
            runs += 1
            clean += not r.get("problems")
        elif r.get("kind") == "fail":
            g = str(r.get("gate") or "?")
            rec = by.setdefault(g, {"gate": g, "label": GATES.get(g, g), "count": 0,
                                    "problem": 0, "note": 0, "projects": set(), "samples": []})
            rec["count"] += 1
            rec[r.get("level") if r.get("level") in ("problem", "note") else "note"] += 1
            rec["projects"].add(str(r.get("project") or ""))
            if len(rec["samples"]) < 3 and r.get("msg"):
                rec["samples"].append(str(r["msg"]))
    ranked = sorted(by.values(), key=lambda x: (-x["count"], x["gate"]))
    for rec in ranked:
        rec["projects"] = len(rec["projects"])
    return {"path": str(root / GATE_LOG), "since": since, "runs": runs, "clean_runs": clean,
            "fails": sum(r["count"] for r in ranked), "ranked": ranked,
            "silent": [{"gate": g, "label": GATES[g]} for g in GATES if g not in by]}


def plugin_ready(cfg: dict) -> dict:
    """接力插件装没装。没装就把接力开关灰掉，其余功能照常。"""
    try:
        client = comfy_api.ComfyClient(cfg["comfyui_url"])
        have = wfmod.CHAIN_NODE in client.object_info()
        return {"ok": have, "reason": "" if have else
                "ComfyUI 上没有片段接力插件（节点 MiniMaxH3MotionContext）——"
                "长镜头无缝分段要靠它。去「环境自检」页看安装指引"
                "（git clone 一条命令，装完重启 ComfyUI）。"
                "不装也能出片，只是段与段之间是硬切。"}
    except Exception as e:  # noqa: BLE001  连不上就当没装，不拦着人编方案
        return {"ok": False, "reason": f"连不上 ComfyUI，暂时判断不了（{e}）"}


# ---------- ⓪AI 梳理素材 ----------

_TIDY_SYS = """你在帮一个 AI 视频生成流程整理参考素材库。

对每一份素材，写出两样东西：
- label：3–6 个字的短名，后面全程用它指代这份素材（例：林晚、老周面馆、雨夜环境音）
- note：一段客观、具体的说明，写清楚这份素材"提供什么"，供后续写视频提示词时引用

note 的写法按类型：
- 图片（人物）：年龄段、性别、发型发色、脸型五官特征、上身与下身衣着、配饰、神态。
  只写画面里看得见的，别编造背景故事。
- 图片（场景/物件）：空间结构、主要陈设、材质、光线方向与色温、色调。
- 视频：画面内容 + 镜头运动方式 + 节奏快慢；如果有音轨，说明音轨里是什么声音。
- 音频：声音类型（人声/环境音/音乐）；人声要写清音色特征——性别、年龄感、音高、
  沙哑或清亮、语速、情绪基调，因为它会被用来锁定角色的声线。

只输出 JSON，不要任何解释：
{"assets": [{"id": "照抄给你的 id", "label": "...", "note": "..."}]}"""

# CLI 引擎（claude / codex）能真的打开素材看；给出每类的看法，别凭文件名猜
_TIDY_SEE = """所有素材都给了本地绝对路径，**先真看再写，不要凭文件名猜**：
- 图片：逐张真实查看（Claude 用 Read 工具按路径打开；Codex 的图片已直接附在本条消息里）。
- 视频：`ffmpeg -ss <秒> -i <路径> -frames:v 1 -y <临时目录>/h3_probe.jpg` 抽两三帧
  （首/中/尾各一），再用 Read 看这几帧，就能写清画面内容与镜头运动。
- 音频：`ffmpeg -i <路径> -af volumedetect -f null - 2>&1 | tail -5` 看响度与时长，
  用来判断是人声 / 环境音 / 音乐。

每份素材最多花一两条命令，够写出说明就行，别深挖（整批有时限）。
实在分析不出来的才保守描述，并在 note 末尾加「（未看内容，请人工确认）」。"""

_TIDY_ATTACHED = """本批图片素材（以及视频抽出的代表帧）已按「附入图片=#序号」直接附在本条消息中，音频已附实测响度，**请逐张查看真实画面后再写，不要凭文件名猜，也不要尝试执行外部命令**：
- 图片：对照每条的「附入图片=#序号」查看外貌、服饰、场景陈设与光线色调。
- 视频：结合同条附入的首帧与中段帧对比画面内容与镜头推拉摇移变化。
- 音频：结合规格与实测平均/峰值分贝判断声音类型。

实在看不清或没附入画面的再保守描述，并在 note 末尾加「（未看内容，请人工确认）」。"""

# 一批太多会超时（图片要逐张打开、视频要抽帧），6 份一批、逐批落盘
_TIDY_BATCH = 6


def _extract_video_frames(video_path: Path, out_dir: Path, prefix: str, dur: float) -> list[Path]:
    ff = shutil.which("ffmpeg")
    if not ff:
        return []
    stamps = [0.1] if dur <= 1.2 else [min(0.2, dur * 0.1), round(dur * 0.55, 2)]
    frames: list[Path] = []
    for idx, t in enumerate(stamps, 1):
        dest = out_dir / f"{prefix}_f{idx}.jpg"
        try:
            r = subprocess.run(
                [ff, "-v", "error", "-ss", str(t), "-i", str(video_path),
                 "-frames:v", "1", "-vf", "scale='min(1024,iw)':-2", "-q:v", "4", "-y", str(dest)],
                capture_output=True, timeout=20)
            if r.returncode == 0 and dest.is_file() and dest.stat().st_size > 0:
                frames.append(dest)
        except (subprocess.SubprocessError, OSError):
            pass
    return frames


def _probe_audio_loudness(audio_path: Path) -> str:
    ff = shutil.which("ffmpeg")
    if not ff:
        return ""
    try:
        r = subprocess.run(
            [ff, "-hide_banner", "-i", str(audio_path), "-af", "volumedetect", "-f", "null", "-"],
            capture_output=True, text=True, timeout=20)
        txt = r.stderr or ""
        mean_m = re.search(r"mean_volume:\s*([-\d.]+)\s*dB", txt)
        max_m = re.search(r"max_volume:\s*([-\d.]+)\s*dB", txt)
        parts = []
        if mean_m:
            parts.append(f"均响 {mean_m.group(1)}dB")
        if max_m:
            parts.append(f"峰值 {max_m.group(1)}dB")
        return " / ".join(parts)
    except (subprocess.SubprocessError, OSError):
        return ""


def tidy_assets(cfg: dict, proj: Path, plan: dict, only_empty: bool = True,
                log=None, should_stop=None) -> list[dict]:
    """让 AI 逐份看过素材并写出 label / note。分批进行，每批完成即落盘。

    claude CLI 引擎会自己打开图片、给视频抽帧、给音频测响度；
    codex CLI 与支持视觉的 Harness 桥接引擎由本函数把图片与视频代表帧附进消息、音频测好响度；
    纯文本引擎看不了内容，按文件名和规格推断。
    """
    pool = plan.get("pool") or []
    todo = [a for a in pool if not (only_empty and (a.get("note") or "").strip())]
    if not todo:
        return []

    up = HERE / "uploads"
    see = llm.can_see_images(cfg)
    cli_reads_self = (llm.settings(cfg)["provider"] == "claude_cli")
    by = {a["id"]: a for a in pool}
    changed: list[dict] = []
    batches = [todo[i:i + _TIDY_BATCH] for i in range(0, len(todo), _TIDY_BATCH)]

    for bi, batch in enumerate(batches, 1):
        if should_stop and should_stop():
            break
        rows, images = [], []
        with tempfile.TemporaryDirectory(prefix="h3_tidy_") as tmp_s:
            tmp_dir = Path(tmp_s)
            for a in batch:
                bits = [f"id={a['id']}", f"类型={amod.KIND_LABEL[a['kind']]}",
                        f"文件名={a['name']}"]
                if a.get("spec"):
                    bits.append(f"规格={a['spec']}")
                if (a.get("label") or "").strip():
                    bits.append(f"用户已填的名字={a['label']}")
                if (a.get("note") or "").strip():
                    bits.append(f"用户已填的说明={a['note']}")
                local = up / a["local"] if a.get("local") else None
                if see and local and local.exists():
                    if cli_reads_self:
                        bits.append(f"本地绝对路径={local.resolve()}")
                        if a["kind"] == "image":
                            images.append(str(local))
                    elif a["kind"] == "image":
                        images.append(str(local))
                        bits.append(f"附入图片=#{len(images)}")
                    elif a["kind"] == "video":
                        dur = float((a.get("meta") or {}).get("dur") or 3.0)
                        fpaths = _extract_video_frames(local, tmp_dir, a["id"], dur)
                        if fpaths:
                            idxs = []
                            for fp in fpaths:
                                images.append(str(fp))
                                idxs.append(f"#{len(images)}")
                            bits.append(f"附入视频抽帧={','.join(idxs)}")
                    elif a["kind"] == "audio":
                        loud = _probe_audio_loudness(local)
                        if loud:
                            bits.append(f"实测响度={loud}")
                rows.append("- " + "｜".join(bits))

            tail = (f"\n\n{_TIDY_SEE}" if (see and cli_reads_self) else
                    f"\n\n{_TIDY_ATTACHED}" if see else
                    "\n\n注意：当前引擎看不到素材内容，只能依据文件名和规格推断。"
                    "拿不准的地方就写得保守些，并在 note 末尾加「（未看内容，请人工确认）」。")
            user = ("这是素材库（本批），逐份给出 label 和 note：\n" + "\n".join(rows) +
                    "\n\n用户已经填过的名字/说明要尊重，可以润色补充，但不要推翻原意。" + tail)

            if log and len(batches) > 1:
                log(f"[{bi}/{len(batches)}] 正在看：{'、'.join(a['id'] for a in batch)} …")
            got = llm.extract_json(llm.chat(cfg, _TIDY_SYS, user, images=images))
        raw = got.get("assets") if isinstance(got, dict) else got
        if not isinstance(raw, list):
            raise DirectorError("模型没有按格式返回素材说明，重试一次。")

        for r in raw:
            if not isinstance(r, dict):
                continue
            a = by.get(str(r.get("id") or ""))
            if not a:
                continue
            if str(r.get("label") or "").strip():
                a["label"] = str(r["label"]).strip()[:20]
            if str(r.get("note") or "").strip():
                a["note"] = str(r["note"]).strip()
            changed.append(a)
        save_plan(proj, plan)      # 每批落一次盘，中途失败已完成的不白干
    return changed


# ---------- ①拆分镜 ----------

_RULES = f"""硬规则（MiniMax H3 实测，违反必出问题）：
- 一个片段 2–15 秒，24fps。内部最多 {MAX_SHOTS_PER_CLIP} 个镜头，超过模型会糊。
- 负向词无效。不要写 "no watermark"、"without blur" 这类否定描述，模型不认。
- 画面里的文字必崩。不要安排招牌字、字幕、手机屏幕文字等任何需要清晰可读的文字。
- 别安排文字特写：签字笔尖、证件、屏幕、招牌的近景怼脸拍，模型必定画出无意义的类文字符号。叙事上绕不开就退到中近景，让文字自然虚化。
- 台词模型会真的开口念出来、口型对得上，务必写明说话人与语气。
  写进最终英文提示词时要用 <d>[Chinese] 台词原文</d> 包起来（六段式的规范写法，
  方括号里是台词语种）；中文 beat 里用引号写就行。
- 声音和画面是一次生成的，环境音要逐段设计，不要留空。"""

_CHAIN_RULE = """关于"接力"（chain）：
接力＝把上一段末尾的画面和声音钉住，让下一段从上一段的真实运动里长出来，
接缝处看不出拼接，说话也不会断。**它只在"同一个镜头被切成两段"时成立。**

**最重要的用法：一个镜头装不下的时候。**
模型单段最长 15 秒。如果某个镜头按内容需要 18 秒、25 秒（比如一段完整的独白、
一个不切镜的长动作、一段需要说完的对话），**不要把它压缩成 15 秒，也不要粗暴切断**——
把它拆成连续的两三段，后续段全部 chain=true。这几段合起来就是一个长镜头。
拆的时候 beat 要写清楚"这是同一个镜头的第几部分、从哪句话/哪个动作接着往下"。

chain=true 只用在：同一机位、同一主体、时间完全连续、画面内容直接承接的地方。
chain=false 用在：换镜头、换机位、换景别、换人物、换场景、换时间、转场。
第一段的 chain 必须是 false。

判断口诀：把相邻两段想象成一刀不剪地播下去——如果观众应该完全看不出这里切过，
就是 true；如果这里本来就该有一次剪辑，就是 false。

实测提醒：固定机位的人物口播接力效果最好；大幅度动作、飘动的布料头发这类
高频运动，接力反而比硬切更糟。拿不准就填 false。"""


def _plan_system(allow_chain: bool) -> str:
    chain_part = _CHAIN_RULE if allow_chain else \
        "本次不使用接力，所有片段的 chain 一律填 false。"
    return f"""你是一位短片导演，负责把长剧本拆成可以逐段生成的视频片段。

{_RULES}

{chain_part}

关于素材：每个片段只挑**这一段真正出现**的素材，不要把整库都塞进来。
单段上限：图片 9 张、视频 3 段、音频 3 段。用素材的 id 引用（如 P1、V2、A1）。
每段至少带 1 份素材（通常是主角人物图，顺便锁全片身份一致）；
角色出场就带上他的人物图；他要说话且库里有他的音色参考，就把那条音频也带上。

拆分要求：
- 按叙事节奏拆，不要机械等分。对话密集处给足时长，空镜和转场可以短。
- 每段自身要成立：有明确的画面内容和一个小的起承转合，不要在半句话中间切断。
- 相邻两段之间要能接上：上一段的收尾状态就是下一段的起始状态。

只输出 JSON，不要任何解释文字。格式：
{{"total_seconds": 全部片段时长之和,
  "clips": [
    {{"title": "中文小标题，6 字以内",
      "seconds": 8,
      "shots": 2,
      "chain": false,
      "use": ["P1", "A1"],
      "beat": "这一段发生什么，中文写清楚：画面内容、人物动作、镜头、台词原文（放引号里）、环境音"}}
  ]}}"""


def plan_clips(cfg: dict, plan: dict, allow_chain: bool) -> list[dict]:
    """长剧本 → 片段列表。只拆结构，不写英文提示词（那是第二步）。"""
    script = str(plan.get("script") or "").strip()
    if not script:
        raise DirectorError("先把剧本填进去。")

    want = float(plan.get("target_seconds") or 0)
    per = float(plan.get("clip_seconds") or DEFAULT_CLIP_SECONDS)
    if want:
        n = max(1, round(want / max(2.0, per)))
        length_req = (f"目标总时长：{want:g} 秒。请拆成大约 {n} 段，"
                      f"每段 {per:g} 秒上下（允许 2–15 秒浮动），"
                      f"所有片段加起来要接近 {want:g} 秒。")
    else:
        length_req = ("总时长不限，由你根据剧本内容决定拆几段、每段多长"
                      f"（每段 2–15 秒）。剧本讲完即可，不要注水也不要漏内容。"
                      f"参考节奏：每段 {per:g} 秒上下。")

    user = f"""{length_req}
画幅：{plan.get('aspect') or '16:9'}
整体风格：{plan.get('style') or '（未指定，你按剧本内容定）'}

素材库（用 id 引用）：
{amod.pool_digest(plan.get('pool') or [])}

剧本原文：
{script}"""

    got = llm.extract_json(llm.chat(cfg, _plan_system(allow_chain), user))
    raw = got.get("clips") if isinstance(got, dict) else got
    if not isinstance(raw, list) or not raw:
        raise DirectorError("模型没有拆出任何片段，检查一下剧本内容或换个 LLM。")

    known = {a["id"] for a in plan.get("pool") or []}
    clips = []
    for i, c in enumerate(raw):
        if not isinstance(c, dict):
            continue
        secs = float(c.get("seconds") or per)
        secs = max(wfmod.MIN_SECONDS, min(wfmod.MAX_SECONDS, secs))
        use = [str(x) for x in (c.get("use") or []) if str(x) in known]
        clips.append({
            "idx": i + 1,
            "title": str(c.get("title") or f"第 {i + 1} 段").strip(),
            "seconds": round(secs, 1),
            "shots": max(1, min(MAX_SHOTS_PER_CLIP, int(c.get("shots") or 1))),
            "chain": bool(c.get("chain")) and allow_chain and i > 0,
            "use": use,
            "beat": str(c.get("beat") or "").strip(),
            "prompt": "", "status": "pending", "file": "", "error": "",
            "seed": 0, "secs": 0, "slot": 0,
        })
    if not clips:
        raise DirectorError("模型返回的片段格式不对，重试一次。")
    return clips


# ---------- ②写 Ref2VA 提示词 ----------


_GUIDE_CACHE: str | None = None


def _guide() -> str:
    """官方指南 23K 字符，每段都重读一遍纯属浪费。进程内缓存一次。"""
    global _GUIDE_CACHE
    if _GUIDE_CACHE is None:
        _GUIDE_CACHE = GUIDE.read_text("utf-8") if GUIDE.exists() else ""
    return _GUIDE_CACHE


def _prompt_system() -> str:
    guide = _guide()
    return f"""你在为 MiniMax H3 的「参考生视频」（Ref2VA / full-reference mode）写提示词。
严格按下面官方指南的六段式输出：subject_definitions、summary、retention_analysis、
detailed_description、overall_soundscape、non_diegetic_music。

**参考素材的编号只在这一段内有效**，必须照用户给的编号表引用，不许自己另编号，
也不许引用表里没有的编号。

{_RULES}

**标签别写混**（官方指南 2.2，最容易错的一处）：图片只是用来定义人物 / 场景 /
服装 / 风格时，**不要给它单独立一条 <Picture N> 条目**，而是在对应的 <Subject N>
定义里引用它 —— 写成 `<Subject 1> is the woman in <Picture 1>, ...`。
只有当这张图本身要当某一镜的首帧 / 关键帧 / 构图锚点时，才单独立 <Picture N>。
<Video N> 和 <Audio N> 各自独立编号，同一个源文件可以既是 <Video 1> 又是 <Audio 2>。

**锁音色**（同一个人全片声音要一致，靠这两样）：
- `(Sx)` 说话人 ID 按目标视频里**实际发声的先后顺序**分配一次、全片复用：
  第一个开口的是 S1，他在后面第 8 段再开口仍然是 S1，不许重新编号。
  写法 `<Subject 2> (S1) says <d>[Chinese] …</d>`；画外音同样写法并标 off-screen。
- **这一段带了他的音色参考音频时**：在 subject_definitions 写
  `<Audio N> is the voice-timbre reference for <Subject M> (Sx).`，
  并在 retention_analysis 标 `reference` —— 只借音色，
  **不要把参考音频里的原话搬进这一段的台词**。
- **没带音色参考时**：用一句**稳定的**音色描述跟在 (Sx) 上，每次提到这个人都
  **一字不差地重复这句描述** —— 这就是锁音色的机制本身。
  写法＝性别 + 年龄感 + 音高 + 质感 + 语速 + 情绪基调，
  例 `in a low raspy male voice in his sixties, slow and deliberate`。

输出语言：除了台词、歌词、以及画面中确实存在的文字保留原文，其余一律用英文写。
只输出提示词正文，不要 JSON、不要代码围栏、不要任何解释或前言。

======== 官方指南原文 ========
{guide}"""


def write_prompt(cfg: dict, plan: dict, clip: dict, prev_beat: str = "") -> str:
    """把一段的中文梗概写成给模型吃的提示词。编号表是这一段专属的。"""
    m = amod.manifest(plan.get("pool") or [], clip.get("use") or [])
    # 接力段的三条硬要求都是实测踩出来的，见 projects/_H3接力插件实测/实测报告.md：
    # 同一套参数只改提示词，不锁光线接缝差 27.229、锁了只有 1.725（16 倍）。
    chain_note = (
        "这一段是上一段的**接力段**：开头会自动承接上一段的最后一刻。\n"
        "  ① 不要重新交代场景、不要从静止起势，直接从进行中的动作往下写。\n"
        "  ② **必须把光线锁死**——不锁的话人物姿态虽然接得上、整幅画面却会重新"
        "曝光，亮度跳一档（实测接缝差 27.2 vs 锁了的 1.7）。请在 "
        "detailed_description 开头明确写出这层意思，可直接照抄："
        "\"The lighting, brightness, camera position and shot size remain exactly "
        "as in the previous moment, neither brighter nor darker; the take continues "
        "without any cut.\"\n"
        "  ③ 连续说话时**不要写开头静默 / 沉默两秒**，会把语流切断（实测接力段"
        "开头静音、响度掉 40dB）；音频写成不淡入、承接上一刻已在进行的声场。\n"
        "  ④ 不要描述与上一段矛盾的人物安排（多出几个人、换了位置），"
        "模型会把两者**叠加**而不是替换。"
        if clip.get("chain") else
        "这一段是硬切进入的新镜头，开头要自己把画面交代清楚。")

    user = f"""这一段的规格：
- 时长 {clip['seconds']:g} 秒，内部 {clip['shots']} 个镜头
- 画幅 {plan.get('aspect') or '16:9'}，整体风格：{plan.get('style') or '（跟随剧本）'}
- {chain_note}

这一段可用的参考素材编号表（只有这些，引用时照抄）：
{m['text']}

上一段的收尾（这一段要接得上；空＝本段是开场）：
{prev_beat or '（这是第一段）'}

这一段要拍的内容：
{clip.get('beat') or clip.get('title')}"""

    out = llm.chat(cfg, _prompt_system(), user).strip()
    out = _unfence(out)
    if not out:
        raise DirectorError(f"第 {clip['idx']} 段的提示词生成为空，重试一次。")
    return out


def _unfence(out: str) -> str:
    """LLM 爱把结果裹在 ``` 围栏里，扒掉。"""
    if out.startswith("```"):
        body = out.split("```")
        out = max(body, key=len).strip()
        out = re.sub(r"^(json|text|markdown)\s*\n", "", out)
    return out.strip()


# 一批写几段。官方指南 23K 字符要随每次调用重传，逐段写等于把它重传 N 遍；
# 一批 4 段能省掉约 75% 的输入，同时批内还能看到彼此的梗概，接得更顺。
PROMPT_BATCH = 4
_SEP = re.compile(r"^=====\s*CLIP\s+(\d+)\s*=====\s*$", re.M)


def write_prompts_batch(cfg: dict, plan: dict, batch: list[dict],
                        prev_beats: dict) -> dict:
    """一次调用写几段，返回 {idx: prompt}。解析不出来的段不返回，交给调用方兜底。

    用分隔符而不是 JSON：提示词正文里全是引号、换行和 <d> 标签，
    JSON 转义稍有闪失整批就废了，分隔符扒起来稳得多。
    """
    blocks = []
    for c in batch:
        m = amod.manifest(plan.get("pool") or [], c.get("use") or [])
        blocks.append(f"""===== CLIP {c['idx']} =====
时长 {c['seconds']:g} 秒，内部 {c['shots']} 个镜头
{'【接力段】承接上一段最后一刻，按接力四条硬要求写' if c.get('chain')
  else '【硬切】新镜头，开头自己交代画面'}
可用素材编号表（只有这些，引用时照抄）：
{m['text']}
上一段收尾（要接得上；空＝开场）：
{prev_beats.get(c['idx']) or '（这是第一段）'}
要拍的内容：
{c.get('beat') or c.get('title')}""")

    user = f"""下面有 {len(batch)} 段要写，每段都按六段式各写一份完整提示词。

全片规格：画幅 {plan.get('aspect') or '16:9'}，整体风格：{plan.get('style') or '（跟随剧本）'}

**输出格式（务必严格照做）**：每段以单独一行 `===== CLIP <编号> =====` 开头，
紧跟这一段的六段式正文。除此之外不要写任何解释、标题或围栏。
编号必须用下面给的原编号：{', '.join(str(c['idx']) for c in batch)}。

**每段的素材编号表是各自独立的**，只能引用自己那一段表里有的编号，不许跨段借用。

{chr(10).join(blocks)}"""

    out = _unfence(llm.chat(cfg, _prompt_system(), user).strip())
    parts = _SEP.split(out)
    got = {}
    # split 后形如 [前言, 编号, 正文, 编号, 正文, ...]
    for i in range(1, len(parts) - 1, 2):
        try:
            idx = int(parts[i])
        except ValueError:
            continue
        body = parts[i + 1].strip()
        if body:
            got[idx] = body
    return got


# ---------- ③批量出片 ----------


class Run(runner.ProgressMixin):
    """按顺序把片段一条条送去 ComfyUI。和「生成」页共用一台显卡，所以两边互斥。"""

    def __init__(self):
        self.lock = threading.Lock()
        self.reset()

    def reset(self):
        self.running = False
        self.stage = "空闲"
        self.phase = ""            # tidy / plan / prompt / render / stitch
        self.cur = 0
        self.total = 0
        self.clip_title = ""       # stage 会被 ws 的「采样中」冲掉，段名单独存
        self.step = 0
        self.max_step = 0
        self.node = ""
        self.error = ""
        self.logs: list[str] = []
        self.started = 0.0
        self.project = ""          # 任务属于哪个项目——切走后运行条还得说得清在跑谁
        self._stop = False
        self._soft = False
        self._client: comfy_api.ComfyClient | None = None

    def log(self, msg: str):
        with self.lock:
            self.logs.append(f"[{time.strftime('%H:%M:%S')}] {msg}")
            self.logs[:] = self.logs[-300:]
        print(msg, flush=True)

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "running": self.running, "stage": self.stage, "phase": self.phase,
                "cur": self.cur, "total": self.total, "clip": self.clip_title,
                "project": self.project,
                "stopping": "soft" if (self._stop and self._soft) else
                            ("hard" if self._stop else ""),
                "step": self.step, "max_step": self.max_step, "error": self.error,
                "elapsed": round(time.monotonic() - self.started, 1) if self.started else 0,
                "logs": list(self.logs[-80:]),
            }

    def request_stop(self, soft: bool = False):
        """soft=True：不打断当前段，等它出片后再收 —— 一段十几二十分钟，
        硬中断等于把这些算力全扔了。硬停留给「显存炸了要赶紧腾卡」这种场合。"""
        self._stop = True
        self._soft = bool(soft)
        if soft:
            self.log("已请求：当前这段跑完就停，剩下的保持原状，下次点「继续」接着跑。")
            return
        if self._client:
            try:
                self._client.interrupt()
            except Exception:  # noqa: BLE001  中断本身失败不该再抛
                pass
        self.log("已请求中断，当前这段作废（退回待跑），下次点「继续」重跑它。")

    def start(self, cfg: dict, proj: Path, phase: str, opts: dict,
              on_entry=None) -> None:
        with self.lock:
            if self.running:
                raise DirectorError("导演任务已经在跑了。")
            self.reset()
            self.running = True
            self.started = time.monotonic()
            self.phase = phase
            self.stage = "准备"
            self.project = proj.name
        threading.Thread(target=self._run, args=(cfg, proj, phase, opts, on_entry),
                         daemon=True).start()

    def _run(self, cfg, proj, phase, opts, on_entry):
        try:
            {"tidy": self._do_tidy, "plan": self._do_plan,
             "prompt": self._do_prompts, "render": self._do_render,
             "stitch": self._do_stitch}[phase](cfg, proj, opts, on_entry)
            with self.lock:
                self.stage = "已停止" if self._stop else "完成"
        except KeyError:
            with self.lock:
                self.error = f"不认识的阶段：{phase}"
                self.stage = "失败"
        except Exception as e:  # noqa: BLE001  失败原因必须回到页面上
            with self.lock:
                self.error = str(e)
                self.stage = "失败"
            self.log(f"❌ {e}")
        finally:
            with self.lock:
                self.running = False
                self._client = None

    # -- ⓪梳理素材 --

    def _do_tidy(self, cfg, proj, opts, _on_entry):
        plan = load_plan(proj)
        if not plan.get("pool"):
            raise DirectorError("素材库是空的，先导入素材。")
        with self.lock:
            self.stage = "AI 正在看素材"
        see = llm.can_see_images(cfg)
        self.log(f"用 {llm.PROVIDERS[llm.settings(cfg)['provider']]['label']} 梳理素材"
                 + ("（图片逐张打开看，视频抽帧、音频测响度）" if see
                    else "（当前引擎看不到内容，只能按文件名推断）"))
        changed = tidy_assets(cfg, proj, plan,
                              only_empty=not opts.get("overwrite"),
                              log=self.log, should_stop=lambda: self._stop)
        save_plan(proj, plan)
        if not changed:
            self.log("每份素材都已经有说明了。要重写就勾上「覆盖已有」。")
            return
        for a in changed:
            self.log(f"  {a['id']} → {a['label']}：{(a.get('note') or '')[:60]}")
        self.log(f"✅ 梳理了 {len(changed)} 份素材")

    # -- ①拆分镜 --

    def _do_plan(self, cfg, proj, _opts, _on_entry):
        plan = load_plan(proj)
        with self.lock:
            self.stage = "正在拆分镜"
        allow = bool(plan.get("allow_chain")) and plugin_ready(cfg)["ok"]
        if plan.get("allow_chain") and not allow:
            self.log("接力插件不可用，本次按全硬切拆。")
        self.log(f"用 {llm.PROVIDERS[llm.settings(cfg)['provider']]['label']} 拆分镜 …")
        clips = plan_clips(cfg, plan, allow)
        plan["clips"] = clips
        save_plan(proj, plan)
        total = sum(c["seconds"] for c in clips)
        nchain = sum(1 for c in clips if c.get("chain"))
        want = float(plan.get("target_seconds") or 0)
        self.log(f"✅ 拆出 {len(clips)} 段，合计 {total:g} 秒"
                 + (f"（目标 {want:g} 秒）" if want else "（时长由 AI 决定）")
                 + f"，其中 {nchain} 段接力")

    # -- ②写提示词 --

    def _do_prompts(self, cfg, proj, opts, _on_entry):
        plan = load_plan(proj)
        clips = plan.get("clips") or []
        if not clips:
            raise DirectorError("还没有分镜表，先点「拆分镜」。")
        only = opts.get("only")
        todo = [c for c in clips
                if (only is None and (opts.get("overwrite") or not c.get("prompt")))
                or (only is not None and c["idx"] == only)]
        if not todo:
            self.log("每段都已经有提示词了。要重写就勾上「覆盖已有」。")
            return

        with self.lock:
            self.total = len(todo)

        # 上一段的收尾，按原分镜顺序取（不是 todo 的顺序——只补写某几段时
        # 前一段可能不在 todo 里，但它的 beat 照样要给）
        prev_beats = {c["idx"]: (clips[clips.index(c) - 1].get("beat", "")
                                 if clips.index(c) > 0 else "")
                      for c in todo}

        done_n = 0
        for start in range(0, len(todo), PROMPT_BATCH):
            if self._stop:
                break
            batch = todo[start:start + PROMPT_BATCH]
            head = f"第{batch[0]['idx']}–{batch[-1]['idx']}段" if len(batch) > 1 \
                else f"第{batch[0]['idx']}段"
            with self.lock:
                self.cur = done_n + 1
                self.clip_title = f"{head} {batch[0]['title']}"
                self.stage = "正在写提示词"
            self.log(f"批量写 {head}（一批 {len(batch)} 段，指南只传一次）")

            try:
                got = write_prompts_batch(cfg, plan, batch, prev_beats)
            except Exception as e:  # noqa: BLE001  整批挂了就退回逐段
                self.log(f"  批量写失败（{e}），这批改为逐段写")
                got = {}

            for clip in batch:
                if self._stop:
                    break
                text = got.get(clip["idx"], "")
                if not text:                  # 没解析出来的单独补，别整批作废
                    self.log(f"  第 {clip['idx']} 段没从批量结果里解析出来，单独重写")
                    text = write_prompt(cfg, plan, clip, prev_beats.get(clip["idx"], ""))
                clip["prompt"] = text
                done_n += 1
                with self.lock:
                    self.cur = done_n
                self.log(f"✅ 第 {clip['idx']} 段「{clip['title']}」提示词已生成"
                         f"（{len(text)} 字）")
            save_plan(proj, plan)             # 一批存一次，少写几次盘

    # -- ③出片 --

    def _do_render(self, cfg, proj, opts, on_entry):
        plan = load_plan(proj)
        clips = plan.get("clips") or []
        pool = plan.get("pool") or []
        if not clips:
            raise DirectorError("还没有分镜表。")
        rev = review(plan, proj)
        log_gates(proj, rev, "render")
        if rev["problems"]:
            raise DirectorError("方案还有问题要先解决：" + "；".join(rev["problems"]))

        # 导入时连不上 ComfyUI 的素材只落了本地副本，出片是第一个真正需要
        # 远端副本的环节，在这儿统一补传
        fixed = amod.ensure_uploaded(cfg, pool, HERE / "uploads")
        if fixed:
            save_plan(proj, plan)
            self.log(f"补传了 {len(fixed)} 份导入时没上传成功的素材：{'、'.join(fixed)}")

        only = opts.get("only")
        if only is not None:
            todo = [c for c in clips if c["idx"] == only]
        elif opts.get("redo_all"):
            todo = list(clips)
        else:                                # 默认只补没跑成的，天然断点续跑
            todo = [c for c in clips if c.get("status") != "done"]
        todo = [c for c in todo if c.get("prompt")]
        if not todo:
            raise DirectorError("没有可跑的片段：要么都跑完了，要么还没生成提示词。")

        want_chain = any(c.get("chain") for c in clips)
        if want_chain:
            pr = plugin_ready(cfg)
            if not pr["ok"]:
                raise DirectorError(pr["reason"])

        client = comfy_api.ComfyClient(cfg["comfyui_url"])
        self._client = client
        stats = client.get_json("/system_stats")
        dev = (stats.get("devices") or [{}])[0]
        self.log(f"已连接 ComfyUI｜{dev.get('name', '?')}"
                 f"｜空闲显存 {dev.get('vram_free', 0) / 1e9:.1f} GB")

        found = {s["key"]: [n for n in client.list_models(s["folder"]) if s["match"](n)]
                 for s in deps.MODEL_SLOTS}
        models = deps.pick_models(found, "r2v", plan.get("models") or {},
                                  turbo=bool(plan.get("turbo")))
        for note in deps.pop_fallbacks(models):
            self.log(note)
        self.log("模型：" + "｜".join(f"{k}={v}" for k, v in models.items()))
        if plan.get("turbo"):
            self.log(f"Turbo 开：{wfmod.turbo_steps_for(models['lora'])} 步出片，"
                     f"快两三倍，运动与音质略降 —— 试分镜用，正片记得关掉重跑")

        cdir = chain_dir(proj)
        # 配音驱动走核心的 AddGuide 节点（ComfyUI 0.33 起）；旧版没有就退回按提示词出声
        has_guide_node = "MiniMaxH3AddGuide" in client.object_info()
        if any(c.get("guide") for c in todo) and not has_guide_node:
            self.log("这台 ComfyUI 没有 MiniMaxH3AddGuide 节点（0.33 起才有），"
                     "标了配音的段会按提示词自己出声——升级 ComfyUI 后重跑即可")
        by_id = {a.get("id"): a for a in pool}
        with self.lock:
            self.total = len(todo)

        for n, clip in enumerate(todo, 1):
            if self._stop:
                self.log("已停止，剩下的片段保持原状，下次点「继续」接着跑。")
                break
            with self.lock:
                self.cur = n
                self.clip_title = f"第{clip['idx']}段 {clip['title']}"
                self.stage = "准备"
                self.step = self.max_step = 0
            clip["status"] = "running"
            clip["error"] = ""
            save_plan(proj, plan)

            t0 = time.monotonic()
            try:
                m = amod.manifest(pool, clip.get("use") or [])
                if m["over"]:
                    self.log(f"  注意：{'/'.join(m['over'])} 超出单段上限，已跳过")

                chain = None
                i = clips.index(clip)
                if clip.get("chain") and i > 0:
                    prev = clips[i - 1]
                    if prev.get("status") == "done" and prev.get("slot"):
                        chain = {"dir": cdir, "slot": int(prev["slot"]),
                                 "ctx": wfmod.CHAIN_CTX,
                                 "audio_ctx": wfmod.CHAIN_CTX_AUDIO}
                        self.log(f"  接力自第{prev['idx']}段（槽位 {prev['slot']}）")
                    elif prev.get("status") == "done":
                        self.log(f"  想接第{prev['idx']}段，但它没有 latent 槽位"
                                 f"（方案多半是从别的项目迁来的，latent 留在原项目），"
                                 f"本段改为硬切；重跑第{prev['idx']}段后就能接上")
                    else:
                        self.log(f"  想接第{prev['idx']}段但它还没出片，本段改为硬切")

                slot = alloc_slot(plan)
                params = {
                    "mode": "r2v", "prompt": clip["prompt"],
                    "seconds": clip["seconds"], "steps": plan.get("steps"),
                    "quality": plan.get("quality"), "aspect": plan.get("aspect"),
                    "sage": plan.get("sage"), "sparse": bool(plan.get("sparse")),
                    "sparse_tau": plan.get("sparse_tau") or 0,
                    "guide_audio": (by_id.get(clip.get("guide") or "", {}).get("comfy") or ""
                                    if has_guide_node else ""),
                    "seed": clip.get("seed") or 0,
                    "turbo": bool(plan.get("turbo")),
                    "turbo_steps": (wfmod.turbo_steps_for(models.get("lora") or "")
                                    if plan.get("turbo") else 0),
                    "ref_image_size": plan.get("ref_image_size") or "match",
                    "models": plan.get("models") or {},
                    "ref_images": m["images"], "ref_videos": m["videos"],
                    "ref_audios": m["audios"],
                    "chain": chain, "save_slot": slot, "chain_prefix": f"{cdir}/clip",
                }
                p = wfmod.normalize(params)
                stamp = time.strftime("%Y%m%d_%H%M%S")
                wf = wfmod.build(p, models, prefix=f"MiniMaxH3/dir_{stamp}")
                self.log(f"▶ 第{clip['idx']}段「{clip['title']}」"
                         f"{p['width']}×{p['height']}｜{p['seconds']:g}s"
                         f"（{p['length']} 帧）｜{p['steps']} 步｜seed={p['seed']}"
                         f"｜图{len(m['images'])} 视频{len(m['videos'])} 音频{len(m['audios'])}"
                         + (f"｜配音 {clip['guide']}" if p.get("guide_audio") else ""))

                ws = None
                try:
                    ws = client.ws()
                except Exception:  # noqa: BLE001  没有实时进度不影响出片
                    pass
                with self.lock:
                    self.max_step = p["steps"]
                pid = client.submit(wf)
                outputs = self.wait(client, ws, pid)

                items = comfy_api.collect_videos(outputs)
                if not items:
                    raise DirectorError("跑完了但没拿到视频产物。")
                ext = os.path.splitext(str(items[0].get("filename", "")))[1] or ".mp4"
                name = f"dir_{clip['idx']:02d}_{stamp}{ext}"
                client.download(items[0], str(proj / name))

                took = round(time.monotonic() - t0, 1)
                # 重跑不覆盖：追加一版，指针指到最新那版
                clip.setdefault("takes", [])
                clip["takes"].append({
                    "file": name, "at": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "seed": p["seed"], "slot": slot, "secs": took,
                    "seconds": p["seconds"],
                    # 接的是上一段的哪个 latent 槽位——上一段将来切了版本，
                    # 靠这个字段才能发现接缝已经对不上了（review 会查）
                    "chained_slot": int(chain["slot"]) if chain else None})
                clip.update({"status": "done", "error": ""})
                apply_take(clip, len(clip["takes"]) - 1)
                save_plan(proj, plan)
                self.log(f"✅ 第{clip['idx']}段 → {name}（{took:g} 秒）")
                if on_entry:
                    on_entry({
                        "file": name, "prompt": clip["prompt"], "mode": "r2v",
                        "mode_label": f"导演·{clip['title']}"
                                      + ("·接力" if chain else ""),
                        "size": f"{p['width']}×{p['height']}", "seconds": p["seconds"],
                        "length": p["length"], "steps": p["steps"], "seed": p["seed"],
                        "models": models, "sage": p["sage"], "sparse": p.get("sparse", False),
                        "quality": p.get("quality", ""), "turbo": p["turbo"],
                        # 素材也记进索引，画廊「复用」才能把参考区还原
                        **wfmod.asset_record(p),
                        "at": time.strftime("%Y-%m-%d %H:%M:%S"), "secs": took,
                    })
            except Exception as e:  # noqa: BLE001  单段失败不该带走整条流水线
                if self._stop:
                    # 用户主动停下的不算失败，别把"待跑"污染成红色
                    clip.update({"status": "pending", "error": ""})
                    save_plan(proj, plan)
                    self.log("已停止（当前段计为未跑）。")
                    break
                clip.update({"status": "failed", "error": str(e)})
                save_plan(proj, plan)
                self.log(f"❌ 第{clip['idx']}段失败：{e}")
                if opts.get("keep_going") is False:
                    raise

        ok = sum(1 for c in clips if c.get("status") == "done")
        self.log(f"本轮结束：{ok}/{len(clips)} 段已出片。")

    # -- ④拼接 --

    def _do_stitch(self, _cfg, proj, _opts, _on_entry):
        plan = load_plan(proj)
        with self.lock:
            self.stage = "正在拼接"
        out, missing = stitch(proj, plan)
        plan["stitched"] = out
        save_plan(proj, plan)
        if missing:
            self.log(f"⚠ 第 {'/'.join(missing)} 段还没出片，被跳过了。")
        self.log(f"✅ 成片：{out}")


def stitch(proj: Path, plan: dict) -> str:
    """按顺序把已出片的片段拼成一条成片。"""
    if not shutil.which("ffmpeg"):
        raise DirectorError("拼接需要 ffmpeg，本机没装。")
    clips = plan.get("clips") or []
    files, missing = [], []
    for c in clips:
        if c.get("status") == "done" and c.get("file") and (proj / c["file"]).exists():
            files.append(proj / c["file"])
        else:
            missing.append(str(c["idx"]))
    if len(files) < 2:
        raise DirectorError("至少要有两段出好的片子才能拼。")

    lst = proj / "_concat.txt"
    lst.write_text("".join(f"file '{f.name}'\n" for f in files), "utf-8")
    name = f"成片_{time.strftime('%Y%m%d_%H%M%S')}.mp4"
    dest = proj / name
    # 同名 .json 记下这条成片是用每段的哪一版拼的——成片能自我说明，
    # 也才有可能"一键回到这条成片的版本组合"
    manifest = {
        "at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "total_seconds": round(sum(c.get("seconds") or 0 for c in clips
                                   if c.get("status") == "done"), 1),
        "missing": missing,
        "clips": [{"idx": c["idx"], "title": c.get("title", ""),
                   "file": c.get("file"), "take": int(c.get("take") or 0) + 1,
                   "takes": len(c.get("takes") or []) or 1,
                   "seed": c.get("seed")}
                  for c in clips if c.get("status") == "done"],
    }
    base = ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst)]
    # 都是同一套参数出的片，先试无损直拷；不行再重编码
    r = None
    for tail in (["-c", "copy", str(dest)],
                 ["-c:v", "libx264", "-crf", "18", "-preset", "medium",
                  "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(dest)]):
        r = subprocess.run(base + tail, capture_output=True, text=True, timeout=3600)
        if r.returncode == 0 and dest.exists() and dest.stat().st_size > 0:
            lst.unlink(missing_ok=True)
            dest.with_suffix(".json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2), "utf-8")
            return name, missing
    lst.unlink(missing_ok=True)
    raise DirectorError(f"ffmpeg 拼接失败：{(r.stderr if r else '')[-400:]}")
