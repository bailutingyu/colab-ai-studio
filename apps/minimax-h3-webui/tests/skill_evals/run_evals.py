#!/usr/bin/env python3
"""技能评测：同一组任务，让模型分别带「某个 git 版本的技能」和「当前工作区的技能」写 H3 提示词，
再用机械规则打分，看改技能有没有让产出变好。

    python3 tests/skill_evals/run_evals.py                    # 对比 HEAD 与工作区
    python3 tests/skill_evals/run_evals.py --base <commit>    # 对比别的版本
    python3 tests/skill_evals/run_evals.py --only cat_sitcom

模型走 DeepSeek Harness 插件 external-harness-plugin 的本机桥接（Harness 里登录的账号，不额外花钱）；
地址和口令从 ~/.dsh/integrations/minimax-h3/settings.json 读。也可以 --url/--token 指定。

规则都是能机械判的（语言红线、镜头编号、时间戳格式、台词密度、markdown 记号、物体存在类负向、
单人戏写死人数）。它们只覆盖「明确写成规则的东西」，表演好不好、镜头美不美仍要人看。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent

# 每个场景给模型看的技能文件（相对仓库根）
CONTEXT = ["AGENTS.md", "skills/h3-prompt-writing/SKILL.md", "skills/h3-performance/SKILL.md"]


def read_version(path: str, rev: str | None) -> str:
    if rev is None:
        p = ROOT / path
        return p.read_text("utf-8") if p.exists() else ""
    r = subprocess.run(["git", "-C", str(ROOT), "show", f"{rev}:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else ""


def bridge(args) -> tuple[str, str]:
    if args.url and args.token:
        return args.url, args.token
    s = json.loads((Path.home() / ".dsh/integrations/minimax-h3/settings.json").read_text("utf-8"))
    return f"http://127.0.0.1:{s['bridge']['port']}", s["bridge"]["token"]


def chat(url: str, token: str, system: str, user: str) -> str:
    req = urllib.request.Request(url + "/v1/chat", method="POST",
                                 data=json.dumps({"system": system, "user": user}).encode(),
                                 headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=900) as r:
        return json.loads(r.read().decode())["text"]


# ---------- 机械规则 ----------

NEG_OBJECT = re.compile(r"\b(?:no|without|never|not any)\s+(?:text|subtitles?|captions?|words?|letters?|logos?|watermarks?|"
                        r"extra|other|additional|second|third|people|person|hands?|fingers?|snow|rain|crowd|signs?)\b"
                        r"|\b(?:no one|nobody|no-one)\s+else\b", re.I)
APPEARANCE = re.compile(r"\b(hair|glasses|eyeglasses|coat|jacket|sweater|shirt|wears?|wearing|bookshel(?:f|ves))\b", re.I)


def checks(prompt: str, case: dict) -> list[tuple[str, bool, str]]:
    out = []
    body = re.sub(r"<d>.*?</d>", "", prompt, flags=re.S)
    han = re.findall(r"[一-鿿]", body)
    out.append(("非台词位置无中文", not han, "".join(han[:12])))
    # retention_analysis 里官方格式的「(appears in [Shot 1])」是引用，不是新开一镜，先挖掉再数
    cited = re.sub(r"\(appears in [^)]*\)", "", prompt)
    shots = [int(x) for x in re.findall(r"\[Shot (\d+)\]", cited)]
    ok = shots == list(range(1, len(shots) + 1)) and 1 <= len(shots) <= 4
    out.append(("[Shot k] 从 1 连号且 ≤4", ok, str(shots)))
    stamps = [float(m) for m in re.findall(r"At 00:(\d\d\.\d{3})", prompt)]
    ok = all(b > a for a, b in zip(stamps, stamps[1:])) and all(t < case["seconds"] for t in stamps)
    out.append(("切镜时刻递增且在段内", ok, str(stamps)))
    lines = "".join(re.findall(r"<d>\[[^\]]*\]\s*(.*?)</d>", prompt, re.S))
    n = len(re.findall(r"[一-鿿]", lines))
    out.append(("台词密度 ≤4.5 字/秒", n / case["seconds"] <= 4.5, f"{n} 字 / {case['seconds']} 秒"))
    if case.get("lines_expected"):
        out.append(("有台词且进了 <d>", n > 0, f"{n} 字"))
    out.append(("没有 markdown 粗体", "**" not in prompt, ""))
    neg = [m.group(0) for m in NEG_OBJECT.finditer(prompt)]
    out.append(("没有物体存在类负向", not neg, ", ".join(neg[:4])))
    out.append(("[Shot 1] 不带时间戳", not re.search(r"\[Shot 1\]\s*At 00:", prompt), ""))
    first = re.search(r"<d>", prompt)
    before = prompt[:first.start()] if first else ""
    t_first = re.findall(r"(?:At|at) 00:(\d\d\.\d{3})", before)
    early = bool(t_first) and float(t_first[-1]) < 1.0
    out.append(("首句台词不早于 1 秒", not early, t_first[-1] if t_first else ""))
    if case.get("image_mode"):
        # 「…remain exactly as in <Picture 1>」这类保持句不算重述
        kept = " ".join(x for x in re.split(r"(?<=[.;])\s+", prompt) if not re.search(r"as in <Picture", x))
        hits = APPEARANCE.findall(kept)
        out.append(("图生不重述首帧外貌", len(hits) <= 1, ", ".join(hits[:6])))
    if case.get("single_person"):
        out.append(("单人戏写死人数", bool(re.search(r"\b(exactly one|only one|the one and only|alone in)\b", prompt, re.I)), ""))
    for label in case.get("must_have", []):
        out.append((f"包含 {label}", label in prompt, ""))
    return out


def run_case(case: dict, rev: str | None, url: str, token: str) -> tuple[str, list]:
    system = ("You are the prompt writer for a local MiniMax H3 video workbench. Follow the manual and skills below exactly.\n\n"
              + "\n\n".join(f"===== {p} =====\n{read_version(p, rev)}" for p in CONTEXT + case.get("extra_context", [])))
    user = case["task"] + "\n\n只输出最终提示词正文，不要解释，不要代码块。"
    text = chat(url, token, system, user).strip()
    text = re.sub(r"^```\w*\n|\n```$", "", text)
    return text, checks(text, case)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="HEAD", help="对照组技能版本（git 修订号）；工作区是实验组")
    ap.add_argument("--only")
    ap.add_argument("--url")
    ap.add_argument("--token")
    args = ap.parse_args()
    url, token = bridge(args)
    cases = json.loads((HERE / "cases.json").read_text("utf-8"))
    if args.only:
        cases = [c for c in cases if c["id"] == args.only]
    outdir = HERE / "out"
    outdir.mkdir(exist_ok=True)
    total = {"base": [0, 0], "work": [0, 0]}
    for case in cases:
        print(f"\n=== {case['id']}：{case['title']}")
        for tag, rev in (("base", args.base), ("work", None)):
            text, res = run_case(case, rev, url, token)
            (outdir / f"{case['id']}.{tag}.txt").write_text(text, "utf-8")
            passed = sum(ok for _, ok, _ in res)
            total[tag][0] += passed
            total[tag][1] += len(res)
            print(f"  [{tag:4}] {passed}/{len(res)}  " + "  ".join(("✅" if ok else "❌") + name + (f"（{why}）" if why and not ok else "")
                                                         for name, ok, why in res))
    print(f"\n合计：对照组（{args.base}）{total['base'][0]}/{total['base'][1]}　实验组（工作区）{total['work'][0]}/{total['work'][1]}")
    print(f"产出原文在 {outdir}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
