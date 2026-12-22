"""director.review 的击穿用例：每道机器门都要有一条能让它响的输入，和一条干净输入。

    /usr/bin/python3 -m unittest tests.test_director_review

不连 ComfyUI、不调模型，纯函数级。改了 review 先跑这个。"""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import director as d  # noqa: E402

POOL = [{"id": "P1", "kind": "image", "name": "hero.jpg", "comfy": "hero.jpg"}]

CLEAN = """subject_definitions:
<Picture 1> is <Subject 1>, a woman in a grey coat (appears in [Shot 1], [Shot 2]).

summary:
[reference generation] A woman looks up and speaks.

retention_analysis:
<Subject 1>: fully_preserved - identity and coat are retained.

detailed_description:
[Shot 1] Cinematic, live-action. A medium shot frames <Subject 1> by the window. She (S1) says in a low calm female voice, <d>[Chinese] 你来了。</d>
[Shot 2] At 00:03.000, the camera cuts to a close-up of her hands on the sill, no mouth movement.

overall_soundscape: Soft rain on glass, a distant tram bell.

non_diegetic_music: N/A"""


def plan(prompt: str = CLEAN, **clip) -> dict:
    c = {"idx": 1, "title": "t", "seconds": 6, "shots": 2, "chain": False, "use": ["P1"],
         "beat": "", "prompt": prompt, "status": "pending", "file": "", "error": "",
         "seed": 0, "secs": 0, "slot": 0}
    c.update(clip)
    return {"pool": POOL, "clips": [c], "script": "梗概", "target_seconds": 0}


def gates(p: dict) -> dict:
    return {g["gate"]: g["level"] for g in d.review(p)["gates"]}


class ReviewGates(unittest.TestCase):
    def test_clean_plan_passes(self):
        rev = d.review(plan())
        self.assertEqual(rev["problems"], [])
        self.assertEqual(rev["notes"], [])
        self.assertEqual(rev["gates"], [])

    def test_every_gate_is_registered(self):
        # review 里用到的 id 必须都在 GATES 里登记，否则 stats 不认识
        src = (Path(d.__file__).read_text(encoding="utf-8"))
        import re
        used = set(re.findall(r'\b[PN]\("([a-z-]+)"', src))
        self.assertTrue(used, "没扫到任何 P()/N() 调用")
        self.assertEqual(used - set(d.GATES), set())

    # --- 镜头结构 ---
    def test_shot_count_over_limit(self):
        p = CLEAN.replace("[Shot 2] At 00:03.000, the camera cuts to a close-up",
                          "[Shot 2] At 00:01.000, cut.\n[Shot 3] At 00:02.000, cut.\n"
                          "[Shot 4] At 00:03.000, cut.\n[Shot 5] At 00:04.000, the camera cuts to a close-up")
        self.assertEqual(gates(plan(p, shots=4)).get("shot-count"), "problem")

    def test_shot_numbering_gap(self):
        p = CLEAN.replace("[Shot 2] At 00:03.000", "[Shot 3] At 00:03.000")
        self.assertEqual(gates(plan(p)).get("shot-numbering"), "problem")

    def test_shot_mismatch_with_table(self):
        self.assertEqual(gates(plan(shots=3)).get("shot-mismatch"), "note")
        self.assertNotIn("shot-mismatch", gates(plan(shots=2)))

    def test_shot_markers_outside_body_are_ignored(self):
        # subject_definitions 里的 "[Shot 1], [Shot 2]" 不算镜头；单镜头段照样干净
        p = CLEAN.replace("[Shot 2] At 00:03.000, the camera cuts to a close-up of her hands on the sill, no mouth movement.\n", "")
        self.assertEqual(gates(plan(p, shots=1)), {})

    def test_shot_time_missing(self):
        p = CLEAN.replace("[Shot 2] At 00:03.000, the camera cuts", "[Shot 2] The camera cuts")
        self.assertEqual(gates(plan(p)).get("shot-time-missing"), "note")

    def test_shot_time_beyond_clip(self):
        p = CLEAN.replace("At 00:03.000", "At 00:06.000")
        self.assertEqual(gates(plan(p, seconds=6)).get("shot-time"), "problem")

    def test_shot_time_not_increasing(self):
        p = CLEAN.replace("[Shot 2] At 00:03.000, the camera cuts to a close-up",
                          "[Shot 2] At 00:04.000, cut.\n[Shot 3] At 00:02.000, the camera cuts to a close-up")
        self.assertEqual(gates(plan(p, shots=3, seconds=8)).get("shot-time"), "problem")

    def test_shot_time_zero_ms_form(self):
        # "At 00:03.5" 这种少写毫秒位的也要能读
        p = CLEAN.replace("At 00:03.000", "At 00:03.5")
        self.assertNotIn("shot-time", gates(plan(p)))
        self.assertNotIn("shot-time-missing", gates(plan(p)))

    # --- 关键帧 ---
    def test_keyframe_mark_beyond_clip(self):
        p = ("How the reference pictures align with the target video — Picture 1 (from Shot 1) "
             "aligns with the 0.00-second mark of the target video; Picture 2 (from Shot 2) "
             "aligns with the 9.00-second mark of the target video.\n\n" + CLEAN)
        self.assertEqual(gates(plan(p, seconds=6)).get("keyframe-time"), "problem")
        self.assertNotIn("keyframe-time", gates(plan(p, seconds=10, shots=2)))

    def test_keyframe_first_frame_form(self):
        p = "For the target video, at 0.00 seconds into the target video, <Picture 1> (from [Shot 1]) is fully referenced.\n\n" + CLEAN
        self.assertNotIn("keyframe-time", gates(plan(p)))

    # --- 台词密度 ---
    def test_line_density_note_and_problem(self):
        line = "<d>[Chinese] " + "字" * 29 + "</d>"       # 29 字 / 6 秒 = 4.8
        p = CLEAN.replace("<d>[Chinese] 你来了。</d>", line)
        self.assertEqual(gates(plan(p)).get("line-density"), "note")
        line = "<d>[Chinese] " + "字" * 40 + "</d>"       # 40 字 / 6 秒 = 6.7
        p = CLEAN.replace("<d>[Chinese] 你来了。</d>", line)
        self.assertEqual(gates(plan(p)).get("line-density"), "problem")

    def test_line_density_ignores_english(self):
        p = CLEAN.replace("<d>[Chinese] 你来了。</d>", "<d>[English] " + "word " * 30 + "</d>")
        self.assertNotIn("line-density", gates(plan(p)))

    # --- 老门抽两条，确认改造没丢 ---
    def test_zh_leak_is_problem(self):
        p = CLEAN.replace("Soft rain on glass", "轻柔的雨声")
        self.assertEqual(gates(plan(p)).get("zh-leak"), "problem")

    def test_chain_first_clip(self):
        self.assertEqual(gates(plan(chain=True)).get("chain-first"), "problem")


class GateLog(unittest.TestCase):
    def test_log_dedupe_and_stats(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            proj = root / "片子"
            proj.mkdir()
            d._last_logged.clear()
            bad = d.review(plan(shots=3))          # 一条 note
            d.log_gates(proj, bad, "save")
            d.log_gates(proj, bad, "save")         # 同状态不重复
            d.log_gates(proj, d.review(plan()), "render")   # 修好了，记一条干净的
            rows = [json.loads(x) for x in (root / d.GATE_LOG).read_text(encoding="utf-8").splitlines()]
            self.assertEqual([r["kind"] for r in rows], ["run", "fail", "run"])
            self.assertEqual(rows[1]["gate"], "shot-mismatch")
            st = d.gate_stats(root)
            self.assertEqual((st["runs"], st["clean_runs"], st["fails"]), (2, 2, 1))
            self.assertEqual(st["ranked"][0]["gate"], "shot-mismatch")
            self.assertEqual(st["ranked"][0]["projects"], 1)
            self.assertIn("zh-leak", {g["gate"] for g in st["silent"]})
            self.assertNotIn("shot-mismatch", {g["gate"] for g in st["silent"]})

    def test_stats_without_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = d.gate_stats(Path(tmp))
            self.assertEqual(st["runs"], 0)
            self.assertEqual(len(st["silent"]), len(d.GATES))


if __name__ == "__main__":
    unittest.main()
