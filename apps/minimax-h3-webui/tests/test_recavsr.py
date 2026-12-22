"""ReCaVSR 超分的用例：切点 → 分段、倍数、工作流结构、槽位匹配。

    /usr/bin/python3 -m unittest tests.test_recavsr

不连 ComfyUI、不调 ffmpeg，全是纯函数。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import deps  # noqa: E402
import recavsr as rcv  # noqa: E402


class Segments(unittest.TestCase):
    def test_no_cuts_is_one_segment(self):
        self.assertEqual(rcv.plan_segments([], 243), [(0, 243)])

    def test_real_film_cuts(self):
        # 《桥上一炷香》前 16 秒实测切点（帧号）
        segs = rcv.plan_segments([58, 125, 249, 310, 373], 384)
        self.assertEqual(segs, [(0, 58), (58, 67), (125, 124), (249, 61), (310, 63), (373, 11)])
        self.assertEqual(sum(n for _, n in segs), 384)

    def test_flash_frames_merge_into_previous(self):
        # 闪白 / 误检产生的两三帧「镜头」并进前一段，片尾碎镜头也并
        self.assertEqual(rcv.plan_segments([50, 52, 100], 103), [(0, 50), (50, 53)])

    def test_out_of_range_and_duplicates_ignored(self):
        self.assertEqual(rcv.plan_segments([0, 60, 60, 999], 120), [(0, 60), (60, 60)])

    def test_cap_merges_shortest_neighbours(self):
        cuts = list(range(10, 1000, 10))           # 100 段
        segs = rcv.plan_segments(cuts, 1000, max_segments=50)
        self.assertEqual(len(segs), 50)
        self.assertEqual(sum(n for _, n in segs), 1000)
        starts = [a for a, _ in segs]
        self.assertEqual(starts, sorted(starts))


class Scale(unittest.TestCase):
    def test_768_to_targets(self):
        self.assertEqual(rcv.scale_for(768, 1440), 1.875)      # 1344×768 → 2520×1440，实测直出
        self.assertEqual(round(1344 * rcv.scale_for(768, 1080)), 1890)
        self.assertEqual(round(1344 * rcv.scale_for(768, 2160)), 3780)

    def test_parse_size(self):
        self.assertEqual(rcv.parse_size("768×1344"), (768, 1344))
        self.assertEqual(rcv.parse_size("1344x768"), (1344, 768))
        self.assertEqual(rcv.parse_size("短边 1440"), (0, 0))

    def test_pick_transformer_prefers_int8(self):
        self.assertEqual(rcv.pick_transformer(["transformer.safetensors", "transformer_int8_convrot.safetensors",
                                               "flashdecoder.safetensors"]),
                         "transformer_int8_convrot.safetensors")
        self.assertEqual(rcv.pick_transformer(["transformer.safetensors"]), "transformer.safetensors")
        self.assertEqual(rcv.pick_transformer(["prompt.safetensors"]), "")


class Workflow(unittest.TestCase):
    def test_single_segment_has_no_slice_or_concat(self):
        wf = rcv.build("a.mp4", transformer="t.safetensors", scale=1.875, segments=[(0, 119)])
        types = [n["class_type"] for n in wf.values()]
        self.assertNotIn("Video Slice", types)
        self.assertNotIn("ConcatenateVideo", types)
        up = next(n for n in wf.values() if n["class_type"] == rcv.NODE)
        self.assertEqual(up["inputs"]["video"], ["1", 0])
        self.assertEqual(up["inputs"]["decoder"], "flashdecoder")   # vae 解码会卡死，写死不用
        self.assertEqual(wf["99"]["inputs"]["video"], ["10", 0])

    def test_multi_segment_slices_and_concat(self):
        segs = [(0, 58), (58, 67), (125, 124)]
        wf = rcv.build("a.mp4", transformer="t.safetensors", scale=1.875, segments=segs, fps=24.0)
        slices = [wf[f"s{i}"]["inputs"] for i in range(3)]
        self.assertEqual([round(s["start_time"] * 24) for s in slices], [0, 58, 125])
        self.assertEqual([round(s["duration"] * 24) for s in slices], [58, 67, 124])
        for i in range(3):
            self.assertEqual(wf[f"u{i}"]["inputs"]["video"], [f"s{i}", 0])
            self.assertEqual(wf[f"u{i}"]["inputs"]["model"], ["2", 0])     # 一个加载器给所有段
        concat = wf["90"]["inputs"]
        self.assertEqual([concat[f"videos.video{i}"] for i in range(3)], [["u0", 0], ["u1", 0], ["u2", 0]])
        self.assertEqual(wf["99"]["inputs"]["video"], ["90", 0])

    def test_estimate(self):
        self.assertLess(rcv.estimate_seconds(243, 1440), 90)
        self.assertGreater(rcv.estimate_seconds(243, 2160), rcv.estimate_seconds(243, 1440))


class Slots(unittest.TestCase):
    def test_slots_match_real_filenames(self):
        files = ["transformer_int8_convrot.safetensors", "flashdecoder.safetensors", "prompt.safetensors",
                 ".cache/huggingface/download/prompt.safetensors.lock"]
        hit = {k: [f for f in files if deps.SLOT_BY_KEY[k]["match"](f)]
               for k in ("recavsr_dit", "recavsr_decoder", "recavsr_prompt")}
        self.assertEqual(hit, {"recavsr_dit": ["transformer_int8_convrot.safetensors"],
                               "recavsr_decoder": ["flashdecoder.safetensors"],
                               "recavsr_prompt": ["prompt.safetensors"]})

    def test_download_lands_in_recavsr_folder(self):
        # 一键下载按文件名落到槽位目录：int8 仓库的 recavsr/ 前缀、原版仓库的根目录都要对
        for k in ("recavsr_dit", "recavsr_decoder", "recavsr_prompt"):
            slot = deps.SLOT_BY_KEY[k]
            self.assertEqual(slot["folder"], "recavsr")
            for c in slot["candidates"]:
                self.assertTrue(c["file"].split("/")[-1].endswith(".safetensors"))
        int8 = deps.SLOT_BY_KEY["recavsr_dit"]["candidates"][0]
        self.assertEqual(int8.get("repo"), rcv.REPO_INT8)

    def test_node_in_optional_list(self):
        self.assertIn(rcv.NODE, deps.NODE_OPT)


if __name__ == "__main__":
    unittest.main()
