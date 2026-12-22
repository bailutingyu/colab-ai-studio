#!/usr/bin/env python3
# 命令行入口——给 AI 代理和脚本用，走本地服务的同一套 HTTP API。
# 常用：
#   python3 cli.py state                            # 概览（连接/引擎/声音/最近任务）
#   python3 cli.py gen -e f5 -v benren -t "你好"     # 生成并等待，打印音频绝对路径
#   python3 cli.py gen -e index -v benren -f 文稿.txt
#   python3 cli.py plan -e f5 -f 稿.txt              # 先看切成几段、要跑多久
#   python3 cli.py batch -e f5 -v benren -f 稿.txt --project 第9期 --merge
#   python3 cli.py merge <task_id> <task_id> ...     # 把几条成果拼成一条
#   python3 cli.py dialog -c A=声音1 B=声音2 -f 剧本.txt # 多角色对话（默认 moss 整段生成），每行「A: 台词」
#   python3 cli.py load f5 / unload qwen            # 加载 / 卸载（释放显存）
#   python3 cli.py voices / projects / tasks        # 列声音库 / 项目 / 成果
# 前提：server.py 已在跑（python3 run.py 或 启动.command）。
import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))


def base_url():
    run = {}
    try:
        with open(os.path.join(ROOT, ".running.json"), "r", encoding="utf-8") as f:
            run = json.load(f)
    except Exception:
        pass
    port = run.get("port")
    if not port:
        with open(os.path.join(ROOT, "config.json"), "r", encoding="utf-8") as f:
            port = json.load(f).get("port", 8323)
    return "http://127.0.0.1:%d" % port


def call(path, payload=None, timeout=30, quiet_404=False):
    url = base_url() + path
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if quiet_404 and e.code == 404:
            return None
        body = e.read().decode("utf-8", "ignore")
        try:
            msg = json.loads(body).get("error", body)
        except Exception:
            msg = body
        sys.exit("出错: %s" % msg)
    except urllib.error.URLError:
        sys.exit("本地服务没在跑——先 python3 run.py --no-browser")


def cmd_state(_):
    s = call("/api/state")
    b = s["bridge"]
    print("桥接: 隧道=%s 网关=%s 别名=%s %s"
          % ("✓" if b["tunnel"] else "✗", "✓" if b["gateway"] else "✗",
             b.get("alias") or "-", b.get("error") or ""))
    g = s.get("gpu") or {}
    if g.get("vram_total_mb"):
        print("GPU : %d/%dMB (%d%%) util=%d%%"
              % (g["vram_used_mb"], g["vram_total_mb"],
                 100 * g["vram_used_mb"] // g["vram_total_mb"], g["util_pct"]))
    print("引擎:")
    for eid, e in s["engines"].items():
        rt = e.get("runtime") or {}
        print("  %-7s %-12s %-8s %s" % (eid, e["label"], rt.get("state", "?"),
                                        ("busy:" + rt["busy_task"]) if rt.get("busy_task") else ""))
    print("声音: " + (", ".join("%s(%ss%s)" % (v["id"], v["duration_s"],
                                              "" if v.get("transcript") else ",无转写")
                               for v in s["voices"]) or "（空）"))
    for t in s["tasks"][:8]:
        print("任务 %s [%s] %s %s·%s" % (t["id"], t["status"], t.get("stage_note") or "",
                                        t["engine"], t["voice_id"]))


def cmd_gen(a):
    text = a.text
    if a.file:
        with open(a.file, "r", encoding="utf-8") as f:
            text = f.read()
    if not text:
        sys.exit("用 -t 或 -f 给文本")
    r = call("/api/generate", {"engine": a.engine, "voice": a.voice, "text": text,
                               "mode": a.mode, "title": a.title or "",
                               "project": a.project or "", "normalize": bool(a.norm)})
    tid = r["task_id"]
    print("任务已入队: %s" % tid, file=sys.stderr)
    if a.no_wait:
        print(tid)
        return
    last = ""
    while True:
        time.sleep(2)
        # 排队时被取消的任务会连记录一起消失，别把 404 当故障
        t = call("/api/tasks/" + tid, quiet_404=True)
        if t is None:
            sys.exit("已取消：这条任务在排队时被撤下了")
        note = "%s %s" % (t["status"], t.get("stage_note") or "")
        if note != last:
            print("  " + note, file=sys.stderr)
            last = note
        if t["status"] == "done":
            res = t["result"]
            print("完成: 音频%ss 生成%ss RTF %s 模型=%s"
                  % (res["audio_s"], res["gen_s"], res["rtf"], res["model"]),
                  file=sys.stderr)
            print(os.path.join(ROOT, "outputs", tid, "out.wav"))
            return
        if t["status"] == "error":
            sys.exit("失败: %s" % t["error"])
        if t["status"] == "cancelled":
            sys.exit("已取消: %s" % (t.get("stage_note") or ""))


def cmd_engine(a):
    r = call("/api/engines/%s/%s" % (a.engine, a.action), {}, timeout=90)
    print(json.dumps(r, ensure_ascii=False))
    if a.action == "load" and not a.no_wait:
        while True:
            time.sleep(2)
            s = call("/api/state")
            st = s["engines"][a.engine]["runtime"].get("state")
            print("  " + st, file=sys.stderr)
            if st == "ready":
                return
            if st == "error":
                sys.exit("加载失败: %s" % s["engines"][a.engine]["runtime"].get("error"))


def cmd_cancel(a):
    r = call("/api/tasks/%s/cancel" % a.task_id, {"force": bool(a.force)}, timeout=60)
    if r.get("mode") == "needs_confirm":
        print(r["note"], file=sys.stderr)
        sys.exit("这条已经在推理了——确认要停就加 --force（会杀掉该引擎的 worker 进程）")
    print(r.get("note") or "已取消")


def cmd_queue(_):
    ts = call("/api/state")["tasks"]
    live = [t for t in ts if t["status"] not in ("done", "error", "cancelled")]
    if not live:
        print("队列是空的")
        return
    for i, t in enumerate(live[::-1]):
        print("%d. [%s] %-22s %s·%s %s字  %s"
              % (i + 1, t["status"], t["title"][:22], t["engine_label"],
                 t["voice_name"], t["chars"], t.get("stage_note") or ""))
        print("   %s" % t["id"])


def _read_text(a):
    if getattr(a, "file", None):
        with open(a.file, "r", encoding="utf-8") as f:
            return f.read()
    return a.text or ""


def _wait(tid, quiet=False):
    """盯一条任务到收摊，返回最终 task。"""
    last = ""
    while True:
        time.sleep(2)
        t = call("/api/tasks/" + tid, quiet_404=True)
        if t is None:
            sys.exit("已取消：这条任务在排队时被撤下了")
        note = "%s %s" % (t["status"], t.get("stage_note") or "")
        if note != last and not quiet:
            print("  " + note, file=sys.stderr)
            last = note
        if t["status"] in ("done", "error", "cancelled"):
            return t


def cmd_plan(a):
    r = call("/api/plan", {"engine": a.engine, "text": _read_text(a),
                           "seg_chars": a.seg, "normalize": bool(a.norm)})
    print("%s · 切成 %d 段 · 共 %d 字 · 预计 %.0f 秒（%.1f 分钟）"
          % (r["engine_label"], r["count"], r["chars"], r["estimate_s"],
             r["estimate_s"] / 60))
    for s in r["segments"]:
        print("  %2d. [%3d字] %s" % (s["seq"], s["chars"], s["text"][:46]))
    if r.get("norm_changes"):
        print("文本预处理改动 %d 处，前几条：" % len(r["norm_changes"]), file=sys.stderr)
        for c in r["norm_changes"][:8]:
            if c.get("before"):
                print("  %s → %s" % (c["before"], c["after"]), file=sys.stderr)


def cmd_batch(a):
    text = _read_text(a)
    if not text.strip():
        sys.exit("用 -t 或 -f 给文本")
    r = call("/api/generate_batch",
             {"engine": a.engine, "voice": a.voice, "text": text,
              "project": a.project or "", "mode": a.mode, "seg_chars": a.seg,
              "normalize": bool(a.norm), "title": a.title or ""})
    print("项目「%s」：%d 条 · %d 字 · 预计 %.0f 秒（%.1f 分钟）"
          % (r["project"], r["count"], r["chars"], r["estimate_s"],
             r["estimate_s"] / 60), file=sys.stderr)
    if a.no_wait:
        print("\n".join(r["task_ids"]))
        return
    done = []
    for i, tid in enumerate(r["task_ids"]):
        print("[%d/%d] %s" % (i + 1, r["count"], tid), file=sys.stderr)
        t = _wait(tid)
        if t["status"] != "done":
            sys.exit("第 %d 条失败：%s" % (i + 1, t.get("error") or t["status"]))
        done.append(tid)
    if a.merge:
        m = call("/api/merge", {"task_ids": done, "project": r["project"],
                                "title": (a.title or r["project"]) + " · 整条"},
                 timeout=120)
        res = m["task"]["result"]
        print("已合并 %d 段 → %.1f 秒" % (res["segments"], res["audio_s"]),
              file=sys.stderr)
        print(os.path.join(ROOT, "outputs", m["task_id"], "out.wav"))
    else:
        for tid in done:
            print(os.path.join(ROOT, "outputs", tid, "out.wav"))


def cmd_dialog(a):
    """剧本每行「角色: 台词」，按 --cast 映射到声音。对话引擎（moss/vibevoice）整段一次
    生成；其它引擎逐句生成，服务端跑完自动拼成一条。"""
    cast = {}
    for c in a.cast:
        k, _, v = c.partition("=")
        if not v:
            sys.exit("--cast 格式是 角色=声音id：%s" % c)
        cast[k.strip()] = v.strip()
    opts = {"language": a.lang} if a.lang and a.engine == "qwen" else {}
    if a.seed is not None:
        opts["seed"] = a.seed
    r = call("/api/generate_dialog", {
        "engine": a.engine, "text": _read_text(a), "cast": cast, "options": opts,
        "title": a.title or "", "project": a.project or "", "gap_ms": a.gap,
        "normalize": bool(a.norm)})
    how = "整段一次生成" if r["mode"] == "dialog" else "逐句 %d 条、跑完自动拼接" % r["count"]
    print("已提交（%s，%s，%d 字，预计 %.0f 秒）" % (a.engine, how, r["chars"], r["estimate_s"]),
          file=sys.stderr)
    for i, tid in enumerate(r["task_ids"]):
        if r["mode"] != "dialog":
            print("[%d/%d] %s" % (i + 1, r["count"], tid), file=sys.stderr)
        t = _wait(tid, quiet=r["mode"] != "dialog")
        if t["status"] != "done":
            sys.exit("失败：%s" % (t.get("error") or t["status"]))
    if r["mode"] == "dialog":
        print(os.path.join(ROOT, "outputs", r["task_id"], "out.wav"))
        return
    for _ in range(20):            # 拼接是服务端在全部收摊后做的，稍等它一下
        hits = call("/api/tasks?" + urllib.parse.urlencode(
            {"project": r["project"], "kind": "merged", "limit": 1}))["items"]
        if hits and set(hits[0].get("parts") or []) == set(r["task_ids"]):
            print(os.path.join(ROOT, "outputs", hits[0]["id"], "out.wav"))
            return
        time.sleep(1.5)
    sys.exit("各句都好了，但没等到自动拼接——用 cli.py merge 手动拼")


def cmd_merge(a):
    m = call("/api/merge", {"task_ids": a.task_ids, "title": a.title or "",
                            "gap_ms": a.gap}, timeout=120)
    res = m["task"]["result"]
    print("合并 %d 段 → %.1f 秒 · %dHz" % (res["segments"], res["audio_s"], res["sr"]),
          file=sys.stderr)
    print(os.path.join(ROOT, "outputs", m["task_id"], "out.wav"))


def cmd_projects(_):
    ps = call("/api/state")["projects"]
    if not ps:
        print("还没有项目（批量提交时带 --project 就会归堆）")
        return
    for p in ps:
        print("%-24s %d/%d 完成  %d 字  %s%s"
              % (p["name"], p["done"], p["count"], p["chars"], p["latest"],
                 "  已合并" if p["merged"] else ""))


def cmd_tasks(a):
    q = "/api/tasks?limit=%d&offset=%d" % (a.limit, a.offset)
    for k in ("project", "engine", "voice", "status"):
        v = getattr(a, k)
        if v:
            q += "&%s=%s" % (k, urllib.parse.quote(v))
    if a.q:
        q += "&q=" + urllib.parse.quote(a.q)
    d = call(q)
    print("共 %d 条，显示 %d~%d" % (d["total"], d["offset"] + 1,
                                   d["offset"] + len(d["items"])))
    for t in d["items"]:
        print("%-22s [%-9s] %-7s %-22s %s"
              % (t["id"], t["status"], t["engine"], (t["title"] or "")[:22],
                 (t.get("project") or "")))


def cmd_norm(a):
    r = call("/api/normalize", {"text": _read_text(a)})
    print(r["text"])
    for c in r["changes"][:30]:
        if c.get("before"):
            print("  %s: %s → %s" % (c["rule"], c["before"], c["after"]),
                  file=sys.stderr)


def cmd_voices(_):
    for v in call("/api/state")["voices"]:
        print("%-16s %5ss  %s  %s" % (v["id"], v["duration_s"], v["name"],
                                      (v.get("transcript") or "（无转写）")[:40]))


def main():
    ap = argparse.ArgumentParser(description="TTS 克隆工作台 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("state").set_defaults(fn=cmd_state)
    sub.add_parser("voices").set_defaults(fn=cmd_voices)
    sub.add_parser("queue").set_defaults(fn=cmd_queue)
    c = sub.add_parser("cancel")
    c.add_argument("task_id")
    c.add_argument("--force", action="store_true",
                   help="已经在推理的任务：杀掉该引擎 worker 进程才能停下（约 30~60 秒）")
    c.set_defaults(fn=cmd_cancel)
    g = sub.add_parser("gen")
    g.add_argument("-e", "--engine", required=True,
                   choices=["f5", "index", "voxcpm", "spark", "qwen", "moss", "vibevoice"])
    g.add_argument("-v", "--voice", required=True)
    g.add_argument("-t", "--text")
    g.add_argument("-f", "--file")
    g.add_argument("-m", "--mode", default="auto", choices=["auto", "whole", "split"])
    g.add_argument("--title")
    g.add_argument("--project", help="项目名（成果库里按它归堆）")
    g.add_argument("--norm", action="store_true", help="先做文本预处理（数字读法等）")
    g.add_argument("--no-wait", action="store_true")
    g.set_defaults(fn=cmd_gen)
    ENG = ["f5", "index", "voxcpm", "spark", "qwen", "moss", "vibevoice"]
    pl = sub.add_parser("plan", help="切段预览与耗时预估，不提交")
    pl.add_argument("-e", "--engine", required=True, choices=ENG)
    pl.add_argument("-t", "--text")
    pl.add_argument("-f", "--file")
    pl.add_argument("--seg", type=int, help="每段目标字数（默认 300）")
    pl.add_argument("--norm", action="store_true", help="先做文本预处理")
    pl.set_defaults(fn=cmd_plan)

    b = sub.add_parser("batch", help="长稿自动切段批量生成")
    b.add_argument("-e", "--engine", required=True, choices=ENG)
    b.add_argument("-v", "--voice", required=True)
    b.add_argument("-t", "--text")
    b.add_argument("-f", "--file")
    b.add_argument("-m", "--mode", default="auto", choices=["auto", "whole", "split"])
    b.add_argument("--project", help="项目名（成果库里按它归堆）")
    b.add_argument("--title")
    b.add_argument("--seg", type=int, help="每段目标字数（默认 300）")
    b.add_argument("--norm", action="store_true")
    b.add_argument("--merge", action="store_true", help="全部跑完后拼成一条")
    b.add_argument("--no-wait", action="store_true")
    b.set_defaults(fn=cmd_batch)

    dg = sub.add_parser("dialog", help="多角色对话：剧本每行「角色: 台词」；moss/vibevoice 整段生成，其它逐句拼接")
    dg.add_argument("-e", "--engine", default="moss", choices=ENG)
    dg.add_argument("-c", "--cast", nargs="+", required=True, help="角色=声音id，如 Anna=en女-anna-舞蹈对话")
    dg.add_argument("-t", "--text")
    dg.add_argument("-f", "--file")
    dg.add_argument("--lang", default="English", help="qwen 的 language 参数，中文稿传 Chinese 或 Auto")
    dg.add_argument("--project")
    dg.add_argument("--title")
    dg.add_argument("--norm", action="store_true", help="先做文本预处理（数字读法等）")
    dg.add_argument("--seed", type=int, help="随机种子（moss/vibevoice）：换一个数就换一种演绎，比如串了角色时重来")
    dg.add_argument("--gap", type=int, default=380, help="逐句拼接时的句间静音毫秒，默认 380")
    dg.set_defaults(fn=cmd_dialog)

    mg = sub.add_parser("merge", help="把几条成果按顺序拼成一条")
    mg.add_argument("task_ids", nargs="+")
    mg.add_argument("--title")
    mg.add_argument("--gap", type=int, default=350, help="段间静音毫秒，默认 350")
    mg.set_defaults(fn=cmd_merge)

    sub.add_parser("projects").set_defaults(fn=cmd_projects)

    tl = sub.add_parser("tasks", help="翻成果库（服务端分页/搜索）")
    tl.add_argument("--limit", type=int, default=20)
    tl.add_argument("--offset", type=int, default=0)
    tl.add_argument("--project")
    tl.add_argument("--engine")
    tl.add_argument("--voice")
    tl.add_argument("--status")
    tl.add_argument("-q", "--q", help="全文搜索（搜完整正文）")
    tl.set_defaults(fn=cmd_tasks)

    nm = sub.add_parser("norm", help="文本预处理预览（数字/符号/排版）")
    nm.add_argument("-t", "--text")
    nm.add_argument("-f", "--file")
    nm.set_defaults(fn=cmd_norm)

    for act in ("load", "unload"):
        p = sub.add_parser(act)
        p.add_argument("engine", choices=["f5", "index", "voxcpm", "spark", "qwen", "moss", "vibevoice"])
        p.add_argument("--no-wait", action="store_true")
        p.set_defaults(fn=cmd_engine, action=act)
    a = ap.parse_args()
    a.fn(a)


if __name__ == "__main__":
    main()
