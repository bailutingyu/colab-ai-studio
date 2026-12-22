#!/usr/bin/env python3
"""shot_study.py 的自测：不调模型、不碰 ffmpeg，几百毫秒跑完。

    python3 selftest.py

15 道质量门每一道都有击穿用例——证明它真的会拦，不是摆设；
recut / export / render 也各有行为断言。改完主脚本先跑这个。"""
from __future__ import annotations

import copy
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import shot_study as ss  # noqa: E402

PASS = 0
FAIL: list = []


def ok(cond, msg: str) -> None:
    global PASS
    if cond:
        PASS += 1
    else:
        FAIL.append(msg)
        print(f"  ✗ {msg}")


def gate_of(v: dict, gid: str) -> dict:
    return next(g for g in v["gates"] if g["id"] == gid)


# ---------- 合成一份「全绿」样本 ----------
# 8 镜、30 秒；曲线按标注合成：大动的运镜给高差分，固定给低差分；对话镜给响、其他给轻。

HZ = 5
SPEC = [  # (end, size, category, camera, frame, subjects, text, audio, motion, db)
    (3.0,  "wide",          "establishing", "push-in",  "雪后山村的土路，远处两排平房冒着炊烟",         ["P1"], "",       "",                 20, -36),
    (7.5,  "medium-close",  "dialogue",     "static",   "老太太伏在柜台边上，一只手按着台面往前说话",   ["P1"], "",       "老太太：给我拿最猛的药", 0.6, -20),
    (10.0, "medium-close",  "dialogue",     "handheld", "老中医抬眼从眼镜上方看过来，笔停在纸上",       ["P2"], "",       "老中医：咳？还是癌？",  3.0, -22),
    (12.0, "close",         "reaction",     "static",   "老太太抿住嘴点头，眼睛往下瞟，没再说话",       ["P1"], "",       "",                 0.8, -50),
    (14.5, "extreme-close", "insert",       "static",   "案板上整扇猪肉被刀背压住，刀刃切进肥膘",       [],     "",       "刀切进肉的闷响",     4.0, -26),
    (22.0, "wide",          "subject",      "tracking", "雪坡土路上老太太弓背小跑，镜头贴在侧后方跟着", ["P1"], "",       "",                 25,  -33),
    (26.0, "none",          "text-card",    "static",   "黑场正中一行白色片名，下面一行小字署导演名",   [],     "啥都好", "",                 0.0, -60),
    (30.0, "wide",          "empty",        "pan-left", "空荡的诊室，窗外雪光把桌面照得发白",           [],     "",       "",                 15,  -40),
]


def make_doc() -> tuple:
    shots, values, audio, start = [], [], [], 0.0
    cuts = []
    for i, (end, size, cat, cam, frame, subs, text, aud, mo, db) in enumerate(SPEC):
        shots.append({"id": ss.shot_no(i), "start": start, "end": end, "seconds": ss.r2(end - start), "motion": mo, "loudness": db,
                      "size": size, "category": cat, "camera": cam, "transitionIn": "cut",
                      "subjects": subs, "frame": frame, "onscreenText": text, "audio": aud})
        n = round((end - start) * HZ)
        values += [mo] * n
        audio += [db] * n
        if i:
            cuts.append(start)
        start = end
    # 切点那一格给个尖峰，验证两端剔除
    for t in cuts:
        values[int(t * HZ)] = 80
    scene = [[t, 0.6] for t in cuts] + [[5.0, 0.2], [18.0, 0.22]]   # 两个低于阈值的「疑似漏刀」
    doc = {"source": "demo.mp4", "title": "自测片", "lang": "zh",
           "meta": {"durationSeconds": 30.0, "fps": 24, "width": 1280, "height": 720, "aspect": "16:9", "codec": "h264", "hasAudio": True},
           "params": {"sceneThreshold": 0.3}, "seedCuts": cuts, "manualCuts": [],
           "cast": [{"id": "P1", "name": "老太太", "note": "主角"}, {"id": "P2", "name": "老中医", "note": ""}],
           "shots": shots}
    track = {"hz": HZ, "values": values, "audio": audio, "scene": sorted(scene)}
    return doc, track


def with_frames(doc: dict, tmp: Path, missing: str = "") -> str:
    d = tmp / "frames"
    d.mkdir(parents=True, exist_ok=True)
    for s in doc["shots"]:
        for x in "ab":
            if f"{s['id']}{x}" != missing:
                (d / f"{s['id']}{x}.jpg").write_bytes(b"\xff\xd8\xff\xd9")
    return str(d)


def main() -> None:
    doc, track = make_doc()
    tmp = Path(tempfile.mkdtemp(prefix="shot-study-selftest-"))
    frames = with_frames(doc, tmp)

    print("· 基准样本")
    v = ss.validate(doc, track, frames)
    ok(v["ok"], f"合成样本应全绿：{[g['label'] + str(g['issues']) for g in v['failed']]}")
    ok(len(v["gates"]) == 15, f"应有 15 道门，实际 {len(v['gates'])}")
    ok(all(not g["skipped"] for g in v["gates"]), "给足 track / frames / cast 时没有门被跳过")
    ok(v["hints"] == [], f"合成样本不该有提示：{v['hints']}")

    print("· 曲线测量")
    ok(ss.window_median(track["values"], HZ, 3.0, 7.5) == 0.6, "切点尖峰被两端剔除，固定镜实测 0.6")
    ok(ss.window_median(track["values"], HZ, 14.5, 22.0) == 25, "跟拍镜实测 25")
    ok(ss.window_median([], HZ, 0, 1) is None, "空曲线给 None")
    ok(ss.window_median([1, 2, 3], HZ, 5, 4) is None, "区间倒置给 None")
    mo, au = ss.measure(track, 3.0, 7.5)
    ok((mo, au) == (0.6, -20.0), f"measure 同时给运动与响度：{(mo, au)}")
    ok(ss.measure(None, 0, 1) == (None, None), "没有 track 时 measure 给 (None, None)")

    print("· seed / cuts")
    meta = {"durationSeconds": 10.0}
    seed = ss.build_seed(meta, [2.0, 2.1, 2.2, 5.0, 9.9], None, params={"minShotSeconds": 0.3})
    ok([s["end"] for s in seed["shots"]] == [2.0, 5.0, 10.0], f"碎片并进上一镜、末尾碎片并进末镜：{[s['end'] for s in seed['shots']]}")
    ok(seed["seedCuts"] == [2.0, 2.1, 2.2, 5.0, 9.9], "被并掉的切点仍留在 seedCuts 备查")
    ok(all(s["id"] == ss.shot_no(i) for i, s in enumerate(seed["shots"])), "seed 镜号连号")
    ok(ss.cuts_from_scene([[1.0, 0.5], [2.0, 0.2], [3.0, 0.31]], 0.3) == [1.0, 3.0], "按阈值从场景曲线取切点")
    ok(ss.build_seed({"durationSeconds": 1.0}, [], None)["shots"][0]["seconds"] == 1.0, "没有切点就是一镜到底")

    print("· recut")
    cut = ss.recut(doc, splits=[5.0], track=track)
    ok(len(cut["shots"]) == 9, "补一刀多一镜")
    ok(cut["shots"][1]["end"] == 5.0 and cut["shots"][2]["start"] == 5.0, "新边界落在 5.0")
    ok(cut["shots"][1]["frame"] == "" and cut["shots"][1].get("note", "").startswith("边界变过（原 S02）"), "被拆的镜头标注清空并写明出身")
    ok(cut["shots"][3]["frame"] == doc["shots"][2]["frame"] and cut["shots"][3]["id"] == "S04", "没动过的镜头标注保留、编号顺延")
    ok(cut["manualCuts"] == [5.0], "补的刀记进 manualCuts")
    cut_v = ss.validate(cut, track, None)
    ok(cut_v["failed"] and {g["id"] for g in cut_v["failed"]} == {"size", "category", "camera", "frame-text"},
       f"拆出来的空镜头只在四个待填字段上报错：{[g['id'] for g in cut_v['failed']]}")
    merged = ss.recut(doc, merges=[12.0], track=track)
    ok(len(merged["shots"]) == 7 and merged["shots"][3]["start"] == 10.0 and merged["shots"][3]["end"] == 14.5, "并一刀少一镜，区间接上")
    ok("原 S04+S05" in merged["shots"][3]["note"], "并出来的镜头写明来自哪两镜")
    both = ss.recut(doc, splits=[5.0], merges=[12.0], track=track)
    ok(len(both["shots"]) == 8 and both["manualCuts"] == [5.0], "同时补刀并刀")
    for bad_args, why in (({"splits": [3.0]}, "已有边界上再补刀"), ({"splits": [31.0]}, "超出片长"), ({"merges": [6.0]}, "没边界的地方并刀")):
        try:
            ss.recut(doc, track=track, **bad_args)
            ok(False, f"{why}应报错")
        except SystemExit:
            ok(True, "")
    sug = ss.suggest_cuts(doc, track)
    ok([c["at"] for c in sug] == [5.0, 18.0], f"疑似漏刀候选：{[c['at'] for c in sug]}")
    ok(sug[0]["shot"] == "S02" and sug[1]["shot"] == "S06", "候选标明落在哪一镜")

    print("· 15 道门逐一击穿")

    def broken(mutate, gid: str, label: str, track_=track, frames_=frames):
        d = copy.deepcopy(doc)
        mutate(d)
        vv = ss.validate(d, track_, frames_)
        g = gate_of(vv, gid)
        ok(not g["ok"] and not g["skipped"], f"[{gid}] {label} 应被拦：{g}")
        return vv

    broken(lambda d: d["shots"].__setitem__(2, {**d["shots"][2], "start": 7.8}), "timeline", "相邻镜头漏了 0.3 秒")
    broken(lambda d: d["shots"].__setitem__(2, {**d["shots"][2], "start": 7.2}), "timeline", "相邻镜头重叠")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "start": 0.5}), "timeline", "首镜不从 0 开始")
    broken(lambda d: d["shots"].__setitem__(-1, {**d["shots"][-1], "end": 29.0}), "timeline", "末镜没收在片尾")
    broken(lambda d: d.__setitem__("shots", []), "timeline", "没有镜头")
    broken(lambda d: d["shots"].__setitem__(1, {**d["shots"][1], "seconds": 4.0}), "duration", "seconds 与 end−start 不符")

    def short_no_note(d):
        d["shots"][0]["end"] = 0.2
        d["shots"][0]["seconds"] = 0.2
        d["shots"][1]["start"] = 0.2
        d["shots"][1]["seconds"] = ss.r2(7.5 - 0.2)
        d["seedCuts"] = [0.2] + d["seedCuts"][1:]
    broken(short_no_note, "duration", "短于 0.3 秒却没写 note")
    broken(lambda d: d["shots"].__setitem__(3, {**d["shots"][3], "id": "S03"}), "numbering", "镜号重复")
    broken(lambda d: d["shots"].__setitem__(3, {**d["shots"][3], "id": "S4"}), "numbering", "镜号不补零")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "size": ""}), "size", "景别没填")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "size": "远景"}), "size", "景别不在词表")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "category": "b-roll"}), "category", "类别不在词表")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "camera": "dolly"}), "camera", "运镜不在词表")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "transitionIn": "cross"}), "transition", "转场不在词表")
    vv = ss.validate({**doc, "shots": [{**doc["shots"][0], "transitionIn": ""}] + doc["shots"][1:]}, track, frames)
    ok(gate_of(vv, "transition")["ok"], "转场留空视为硬切，不拦")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "frame": ""}), "frame-text", "画面描述为空")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "frame": "雪村远景"}), "frame-text", "画面描述太短")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "frame": "雪后山村的清晨，氛围感很强，非常唯美"}), "frame-text", "画面描述有空话")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "frame": "这个镜头拍的是雪后山村的土路和两排平房"}), "frame-text", "画面描述用「这个镜头」开头")
    broken(lambda d: d["shots"].__setitem__(1, {**d["shots"][1], "frame": d["shots"][0]["frame"]}), "dedup", "两镜画面描述一字不差")
    broken(lambda d: d["shots"].__setitem__(0, {**d["shots"][0], "subjects": ["P9"]}), "subjects", "主体不在 cast 里")
    vv = ss.validate({**doc, "cast": []}, track, frames)
    ok(gate_of(vv, "subjects")["skipped"], "没有 cast 时主体门明说跳过")
    broken(lambda d: d["shots"].__setitem__(1, {**d["shots"][1], "audio": ""}), "category-evidence", "对话没台词")
    broken(lambda d: d["shots"].__setitem__(3, {**d["shots"][3], "subjects": []}), "category-evidence", "反应没写是谁")
    broken(lambda d: d["shots"].__setitem__(6, {**d["shots"][6], "onscreenText": ""}), "category-evidence", "字卡没画面文字")
    broken(lambda d: d["shots"].__setitem__(7, {**d["shots"][7], "subjects": ["P1"]}), "category-evidence", "空镜里有人")
    broken(lambda d: d["shots"].__setitem__(1, {**d["shots"][1], "camera": "push-in"}), "motion", "写推镜、实测 0.6 不动")
    vv = ss.validate({**doc, "shots": [{**doc["shots"][5], "camera": "static"} if i == 5 else s for i, s in enumerate(doc["shots"])]}, track, frames)
    ok(gate_of(vv, "motion")["ok"] and any("S06" in h and "固定" in h for h in vv["hints"]), "写固定、实测 25 大动：不拦，出提示")
    vv = ss.validate(doc, None, frames)
    ok(gate_of(vv, "motion")["skipped"] and gate_of(vv, "audio-evidence")["skipped"], "没有 track 时运动门与声音门明说跳过")
    tiny = copy.deepcopy(doc)
    tiny["shots"][4]["camera"] = "push-in"      # 2.5 秒镜，实测 4 > 1.5，不该拦
    ok(gate_of(ss.validate(tiny, track, frames), "motion")["ok"], "实测 4.0 的推镜过门（阈值 1.5）")
    broken(lambda d: d["shots"].__setitem__(3, {**d["shots"][3], "category": "dialogue", "audio": "老太太：嗯"}), "audio-evidence", "写对话、实测 -50 dBFS 基本无声")
    broken(lambda d: d["shots"].__setitem__(6, {**d["shots"][6], "category": "dialogue", "audio": "旁白：完"}), "audio-evidence", "写对话、实测静音")
    vv = ss.validate({**doc, "shots": [{**s, "audio": ""} if s["id"] == "S05" else s for s in doc["shots"]]}, track, frames)
    ok(gate_of(vv, "audio-evidence")["ok"] and any("S05" in h for h in vv["hints"]), "有明显声音但 audio 空：不拦，出一条合并提示")
    vv = ss.validate({**doc, "meta": {**doc["meta"], "hasAudio": False}}, track, frames)
    ok(gate_of(vv, "audio-evidence")["skipped"], "原片无音轨时声音门跳过")

    def moved(d):
        d["shots"][1]["end"] = 7.7
        d["shots"][1]["seconds"] = 4.7
        d["shots"][2]["start"] = 7.7
        d["shots"][2]["seconds"] = 2.3
    broken(moved, "boundary", "手改边界、没在 manualCuts 声明")
    declared = copy.deepcopy(doc)
    moved(declared)
    declared["manualCuts"] = [7.7]
    ok(gate_of(ss.validate(declared, track, frames), "boundary")["ok"], "声明进 manualCuts 就过")
    vv = ss.validate({**doc, "seedCuts": []}, track, frames)
    ok(gate_of(vv, "boundary")["skipped"], "没有 seedCuts 时边界门明说跳过")
    broken(lambda d: None, "frames", "缺一张关键帧", frames_=with_frames(doc, tmp / "m", missing="S03a"))
    vv = ss.validate(doc, track, str(tmp / "nope"))
    ok(gate_of(vv, "frames")["skipped"], "关键帧目录不存在时明说跳过")

    print("· 统计")
    st = ss.stats(doc)
    ok(st["count"] == 8 and st["totalSeconds"] == 30.0 and st["avgSeconds"] == 3.75, f"count/total/avg：{st['count']}/{st['totalSeconds']}/{st['avgSeconds']}")
    ok(st["cutsPerMinute"] == 16.0 and st["minSeconds"] == 2.0 and st["maxSeconds"] == 7.5, "切次 / 最短 / 最长")
    ok(st["categories"][0]["key"] == "subject" and st["categories"][0]["seconds"] == 7.5 and st["categories"][1]["key"] == "dialogue", "类别按占时排序（一镜 7.5 秒的主体排在两镜 7 秒的对话前面）")
    ok(ss.stats({"shots": []})["count"] == 0, "空文档统计不炸")

    print("· export → 导演页分镜草稿")
    clips = ss.export_clips(doc)
    ok(all(c["shots"] <= 4 and 2.0 <= c["seconds"] <= 15.0 for c in clips), "每段 ≤ 4 镜、2–15 秒")
    ok(sum(c["shots"] for c in clips) == 8 and [c["idx"] for c in clips] == list(range(1, len(clips) + 1)), "镜头一个不丢、idx 连号")
    ok(clips[0]["chain"] is False and all(k in clips[0] for k in ("title", "seconds", "shots", "chain", "use", "beat", "prompt", "status", "source_shots")), "字段齐、首段不接力")
    ok(all(c["use"] == [] and c["prompt"] == "" and c["status"] == "pending" for c in clips), "use / prompt 留空等导演填")
    ok(clips[0]["source_shots"] == ["S01", "S02", "S03", "S04"] and "S02" in clips[0]["beat"] and "老太太：给我拿最猛的药" in clips[0]["beat"], "前四镜成一段，beat 带上镜号与台词")
    long_doc = {"shots": [{"id": "S01", "start": 0, "end": 40, "seconds": 40, "size": "wide", "category": "subject", "camera": "static", "frame": "四十秒的长镜头，人从左走到右", "subjects": [], "onscreenText": "", "audio": ""}]}
    lc = ss.export_clips(long_doc)
    ok(len(lc) == 3 and [c["chain"] for c in lc] == [False, True, True] and all(abs(c["seconds"] - 13.3) < 0.2 for c in lc), f"40 秒单镜拆成 3 段接力：{[(c['seconds'], c['chain']) for c in lc]}")
    ok("第 2/3 段" in lc[1]["beat"], "接力段 beat 写明第几段")
    est = copy.deepcopy(doc)
    est["shots"][2]["category"] = "establishing"
    ec = ss.export_clips(est)
    ok(any(c["source_shots"][0] == "S03" for c in ec), "定场镜起新段")
    tiny = {"shots": [{"id": "S01", "start": 0, "end": 0.5, "seconds": 0.5, "size": "wide", "category": "subject", "camera": "static", "frame": "半秒闪切，画面一亮而过", "subjects": [], "onscreenText": "", "audio": ""},
                      {"id": "S02", "start": 0.5, "end": 15.5, "seconds": 15.0, "size": "wide", "category": "subject", "camera": "static", "frame": "十五秒的长镜头，人从左走到右", "subjects": [], "onscreenText": "", "audio": ""}]}
    tc = ss.export_clips(tiny)
    ok(tc[0]["seconds"] == 2.0 and "只有 0.5 秒" in tc[0]["beat"], "短到不够 2 秒的段：钉到 2 秒并在 beat 里说明")

    print("· render")
    md = ss.render_md(doc, track, frames)
    ok(md.startswith("# 自测片 · 拉片报告") and "| S08 |" in md and "✅ **对话必有声**" in md, "Markdown 含标题、镜头行、门结果")
    en = ss.render_md(doc, track, frames, lang="en")
    ok("Shot Study" in en and "Tracking Shot" in en, "英文界面用 H3 官方运镜词")
    hdoc = copy.deepcopy(doc)
    hdoc["shots"][0]["frame"] = "土屋门洞<script>alert(1)</script>逆光，老太太扶着门框往外冲"
    h = ss.render_html(hdoc, track, frames, video="demo.mp4")
    ok("<script>alert" not in h and "\\u003cscript" in h, "内嵌 JSON 的 < 被转义，截不断脚本块")
    ok('id="shots-data"' in h and 'id="shots-cfg"' in h and "getElementById('shots-data')" in h, "HTML 内联了数据与脚本")
    ok('"video": "demo.mp4"' in h and f'"frameDir": "{frames}"' in h, "cfg 带原片路径与关键帧目录")
    ok("prefers-color-scheme" in h and "--accent: #ec3013" in h, "内联了样式")
    cfg = json.loads(h.split('id="shots-cfg" type="application/json">')[1].split("</script>")[0].replace("\\u003c", "<"))
    ok(cfg["portraits"] == {"P1": "S04", "P2": "S03"}, f"人物头像优先独角、更近的景别：{cfg['portraits']}")
    ok(cfg["frames"]["S01"] == "ab" and len(cfg["gates"]) == 15, "cfg 带关键帧清单与门结果")

    print()
    if FAIL:
        print(f"❌ {len(FAIL)} 项失败，{PASS} 项通过")
        raise SystemExit(1)
    print(f"✅ {PASS} 项断言全部通过（15 道门每道都有击穿用例）")


if __name__ == "__main__":
    main()
