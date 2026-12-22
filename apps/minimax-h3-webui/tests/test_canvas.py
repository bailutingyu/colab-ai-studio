"""画布数据模型的用例：建节点、连线校验、@ 引用编译、增量保存、导入导演方案，以及 h3 命令行的几个纯函数。

    /usr/bin/python3 -m unittest tests.test_canvas

不连 ComfyUI、不起服务，纯函数级。改了 canvas.py / h3.py 先跑这个。"""
from __future__ import annotations

import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import canvas as cv  # noqa: E402
import h3  # noqa: E402


def png_bytes(w: int, h: int) -> bytes:
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IEND", b"")


def jpeg_bytes(w: int, h: int) -> bytes:
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, h, w, 1) + b"\x01\x11\x00"
    return b"\xff\xd8" + app0 + sof + b"\xff\xd9"


def img(doc, title="主角", w=768, h=1344):
    return cv.create_node(doc, {"type": "image", "title": title,
                                "file": {"name": f"{title}.png", "preview": "/uploads/x.png", "w": w, "h": h}})


class CreateAndPlace(unittest.TestCase):
    def test_gen_node_size_follows_aspect(self):
        doc = cv.blank()
        v = cv.create_node(doc, {"type": "video", "gen": {"aspect": "9:16"}})
        self.assertLess(v["w"], v["h"])
        self.assertEqual((v["w"], v["h"]), cv.gen_size("9:16"))
        # 换画幅跟着换形状
        v2 = cv.edit_node(doc, v["id"], {"gen": {"aspect": "16:9"}})
        self.assertGreater(v2["w"], v2["h"])

    def test_video_without_file_is_gen(self):
        doc = cv.blank()
        self.assertTrue(cv.is_gen(cv.create_node(doc, {"type": "video"})))
        self.assertFalse(cv.is_gen(cv.create_node(doc, {"type": "video", "file": {"name": "a.mp4"}})))

    def test_image_size_from_file_header(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a.png").write_bytes(png_bytes(768, 1344))
            Path(d, "b.jpg").write_bytes(jpeg_bytes(1200, 600))
            self.assertEqual(cv.image_dims(Path(d, "a.png")), (768, 1344))
            self.assertEqual(cv.image_dims(Path(d, "b.jpg")), (1200, 600))
            old, cv.UPLOADS = cv.UPLOADS, Path(d)
            try:
                doc = cv.blank()
                n = cv.create_node(doc, {"type": "image", "file": {"name": "a.png", "local": "a.png"}})
                self.assertEqual(n["w"], 240)
                self.assertEqual(n["h"], 420)               # 768×1344 → 240 宽时 420 高
                self.assertEqual((n["file"]["w"], n["file"]["h"]), (768, 1344))
            finally:
                cv.UPLOADS = old

    def test_partial_size_kept(self):
        doc = cv.blank()
        t = cv.create_node(doc, {"type": "text", "h": 220})
        self.assertEqual(t["h"], 220)

    def test_sources_stack_left_gen_goes_right(self):
        doc = cv.blank()
        a = img(doc)
        b = cv.create_node(doc, {"type": "audio", "title": "音色", "file": {"name": "v.wav"}})
        self.assertEqual(b["x"], a["x"])                    # 素材竖着摞
        self.assertGreater(b["y"], a["y"] + a["h"])
        v = cv.create_node(doc, {"type": "video", "refs": [a["id"], b["id"]]})
        self.assertGreater(v["x"], a["x"] + a["w"])         # 生成节点在上游右边

    def test_downstream_gen_inherits_aspect(self):
        doc = cv.blank()
        a = cv.create_node(doc, {"type": "video", "gen": {"aspect": "9:16", "quality": "light", "fast": False}})
        b = cv.create_node(doc, {"type": "video", "refs": [a["id"]]})
        self.assertEqual(b["gen"]["aspect"], "9:16")
        self.assertEqual(b["gen"]["quality"], "light")
        self.assertFalse(b["gen"]["fast"])
        c = cv.create_node(doc, {"type": "video", "refs": [a["id"]], "gen": {"aspect": "16:9"}})
        self.assertEqual(c["gen"]["aspect"], "16:9")       # 写了就听写的

    def test_titles_unique(self):
        doc = cv.blank()
        a = img(doc, "主角")
        b = img(doc, "主角")
        self.assertNotEqual(a["title"], b["title"])


class Edges(unittest.TestCase):
    def setUp(self):
        self.doc = cv.blank()
        self.a = img(self.doc)
        self.v1 = cv.create_node(self.doc, {"type": "video"})
        self.v2 = cv.create_node(self.doc, {"type": "video"})

    def test_default_roles(self):
        e = cv.add_edge(self.doc, self.a["id"], self.v1["id"])
        self.assertEqual(e["role"], "ref")
        e2 = cv.add_edge(self.doc, self.v1["id"], self.v2["id"])
        self.assertEqual(e2["role"], "lastframe")

    def test_target_must_be_gen_or_timeline(self):
        with self.assertRaises(cv.CanvasError):
            cv.add_edge(self.doc, self.v1["id"], self.a["id"])

    def test_timeline_only_takes_video(self):
        tl = cv.create_node(self.doc, {"type": "timeline"})
        with self.assertRaises(cv.CanvasError):
            cv.add_edge(self.doc, self.a["id"], tl["id"])
        self.assertEqual(cv.add_edge(self.doc, self.v1["id"], tl["id"])["role"], "clip")

    def test_no_cycles(self):
        cv.add_edge(self.doc, self.v1["id"], self.v2["id"])
        with self.assertRaises(cv.CanvasError):
            cv.add_edge(self.doc, self.v2["id"], self.v1["id"])

    def test_role_must_fit_source(self):
        with self.assertRaises(cv.CanvasError):
            cv.add_edge(self.doc, self.a["id"], self.v1["id"], "chain")


class Compile(unittest.TestCase):
    def test_at_mentions_become_tags_in_edge_order(self):
        doc = cv.blank()
        a = img(doc, "主角")
        b = img(doc, "场景")
        s = cv.create_node(doc, {"type": "audio", "title": "音色", "file": {"name": "v.wav"}})
        t = cv.create_node(doc, {"type": "text", "title": "锚句", "text": "Ambient: soft rain."})
        v = cv.create_node(doc, {"type": "video", "refs": [b["id"], a["id"], s["id"], t["id"]],
                                 "gen": {"prompt": "@[主角] 走进 @[场景]，声音像 @[音色]。"}})
        c = cv.compile_node(doc, v["id"])
        self.assertEqual(c["mode"], "r2v")
        self.assertEqual(c["problems"], [])
        self.assertIn("<Picture 2> 走进 <Picture 1>", c["prompt"])   # 场景先连 → Picture 1
        self.assertIn("<Audio 1>", c["prompt"])
        self.assertTrue(c["prompt"].startswith("Ambient: soft rain."))   # 文本片段拼在开头

    def test_unknown_mention_warns(self):
        doc = cv.blank()
        a = img(doc, "主角")
        v = cv.create_node(doc, {"type": "video", "refs": [a["id"]], "gen": {"prompt": "@[配角] 出场"}})
        c = cv.compile_node(doc, v["id"])
        self.assertTrue(any("@[配角]" in w for w in c["warnings"]))

    def test_blocking_problems(self):
        doc = cv.blank()
        v = cv.create_node(doc, {"type": "video"})
        self.assertTrue(any("提示词是空的" in p for p in cv.compile_node(doc, v["id"])["problems"]))
        cv.edit_node(doc, v["id"], {"gen": {"mode": "i2v", "prompt": "走"}})
        self.assertTrue(any("首帧" in p for p in cv.compile_node(doc, v["id"])["problems"]))
        cv.edit_node(doc, v["id"], {"gen": {"mode": "r2v"}})
        self.assertTrue(any("参考素材" in p for p in cv.compile_node(doc, v["id"])["problems"]))

    def test_auto_mode_inference(self):
        doc = cv.blank()
        a = img(doc)
        v = cv.create_node(doc, {"type": "video", "gen": {"prompt": "x"}})
        self.assertEqual(cv.effective_mode(doc, v), "t2v")
        cv.add_edge(doc, a["id"], v["id"], "first")
        self.assertEqual(cv.effective_mode(doc, cv.by_id(doc)[v["id"]]), "i2v")

    def test_per_clip_image_cap(self):
        doc = cv.blank()
        ids = [img(doc, f"图{i}")["id"] for i in range(10)]
        v = cv.create_node(doc, {"type": "video", "refs": ids, "gen": {"prompt": "x"}})
        self.assertTrue(any("上限" in p for p in cv.compile_node(doc, v["id"])["problems"]))

    def test_pending_upstream(self):
        doc = cv.blank()
        v1 = cv.create_node(doc, {"type": "video", "gen": {"prompt": "a"}})
        v2 = cv.create_node(doc, {"type": "video", "refs": [v1["id"]], "gen": {"prompt": "b"}})
        c = cv.compile_node(doc, v2["id"])
        self.assertEqual(c["mode"], "i2v")
        self.assertEqual(c["problems"], [])
        self.assertTrue(c["inputs"][0].get("pending"))


class Patch(unittest.TestCase):
    def test_server_fields_survive_client_patch(self):
        doc = cv.blank()
        v = cv.create_node(doc, {"type": "video"}, actor="agent")
        cv.by_id(doc)[v["id"]]["outputs"] = [{"file": "a.mp4"}]
        cv.by_id(doc)[v["id"]]["run"] = {"state": "done"}
        stale = dict(cv.by_id(doc)[v["id"]], outputs=[], run={"state": "queued"}, x=500)
        cv.apply_patch(doc, {"upsert_nodes": [stale]}, actor="user")
        n = cv.by_id(doc)[v["id"]]
        self.assertEqual(n["outputs"], [{"file": "a.mp4"}])
        self.assertEqual(n["run"], {"state": "done"})
        self.assertEqual(n["x"], 500)
        self.assertEqual(n["by"], "user")

    def test_edge_order_and_deletes(self):
        doc = cv.blank()
        v1 = cv.create_node(doc, {"type": "video"})
        v2 = cv.create_node(doc, {"type": "video"})
        tl = cv.create_node(doc, {"type": "timeline", "refs": [v1["id"], v2["id"]]})
        e1, e2 = [e["id"] for e in doc["edges"]]
        cv.apply_patch(doc, {"edge_order": [e2, e1]})
        self.assertEqual([c["id"] for c, _ in cv.inputs_of(doc, tl["id"])], [e2, e1])
        cv.apply_patch(doc, {"delete_nodes": [v1["id"]]})
        self.assertEqual(len(doc["edges"]), 1)              # 连线跟着节点走


class ImportDirector(unittest.TestCase):
    PLAN = {
        "script": "雨夜。", "aspect": "9:16", "turbo": True,
        "pool": [{"id": "P1", "kind": "image", "label": "女主", "comfy": "h.png", "local": "h.png"},
                 {"id": "A1", "kind": "audio", "label": "音色", "comfy": "v.wav", "local": "v.wav"}],
        "clips": [{"idx": 1, "title": "街口", "seconds": 6, "use": ["P1", "A1"], "prompt": "<Picture 1> …",
                   "chain": False, "file": "c1.mp4", "seed": 7, "slot": 1},
                  {"idx": 2, "title": "回忆", "seconds": 8, "use": ["P1"], "prompt": "…", "chain": True}],
    }

    def test_import_builds_graph(self):
        doc = cv.blank()
        r = cv.import_director(doc, self.PLAN)
        self.assertEqual((r["assets"], r["clips"]), (2, 2))
        n = {x["title"]: x for x in doc["nodes"]}
        self.assertEqual(n["01 街口"]["outputs"][0]["file"], "c1.mp4")
        self.assertEqual(n["01 街口"]["gen"]["aspect"], "9:16")
        roles = sorted(e["role"] for e in doc["edges"])
        self.assertEqual(roles, ["chain", "clip", "clip", "ref", "ref", "ref"])
        tl = n["时间线"]
        self.assertGreater(tl["x"], max(n["01 街口"]["x"], n["02 回忆"]["x"]))   # 时间线在片段右边
        self.assertEqual(n["剧本"]["text"], "雨夜。")
        # <Picture 1> 换回 @[女主]，编译回去还是 <Picture 1>
        self.assertIn("@[女主]", n["01 街口"]["gen"]["prompt"])
        self.assertIn("<Picture 1>", cv.compile_node(doc, n["01 街口"]["id"])["prompt"])

    def test_empty_plan_refused(self):
        with self.assertRaises(cv.CanvasError):
            cv.import_director(cv.blank(), {"pool": [], "clips": []})


def boxes_overlap(a, b, head=cv.HEAD):
    return (a["x"] < b["x"] + b["w"] and a["x"] + a["w"] > b["x"]
            and a["y"] - head < b["y"] + b["h"] and a["y"] + a["h"] > b["y"] - head)


class Layout(unittest.TestCase):
    def setUp(self):
        self.doc = cv.blank()
        self.a = img(self.doc, "主角")
        self.t = cv.create_node(self.doc, {"type": "text", "title": "锚句", "text": "Ambient: rain."})
        self.v1 = cv.create_node(self.doc, {"type": "video", "title": "开场", "x": 900, "y": 900})
        self.v2 = cv.create_node(self.doc, {"type": "video", "title": "转身", "x": 50, "y": 1400})
        self.tl = cv.create_node(self.doc, {"type": "timeline", "title": "成片", "x": -300, "y": -500})
        for s, d in ((self.a, self.v1), (self.t, self.v1), (self.v1, self.v2), (self.v1, self.tl), (self.v2, self.tl)):
            cv.add_edge(self.doc, s["id"], d["id"])

    def nodes(self):
        return cv.by_id(self.doc)

    def test_smart_follows_edges_left_to_right(self):
        cv.layout(self.doc, None, "smart")
        n = self.nodes()
        xs = [n[i]["x"] for i in (self.a["id"], self.v1["id"], self.v2["id"], self.tl["id"])]
        self.assertEqual(xs, sorted(xs))
        self.assertEqual(n[self.a["id"]]["x"], n[self.t["id"]]["x"])        # 两个素材同一列
        self.assertLess(n[self.v1["id"]]["x"], n[self.v2["id"]]["x"])
        self.assertLess(n[self.v2["id"]]["x"], n[self.tl["id"]]["x"])       # 时间线在最下游
        real = list(n.values())
        self.assertFalse(any(boxes_overlap(p, q) for i, p in enumerate(real) for q in real[i + 1:]))

    def test_grid_row_col_no_overlap(self):
        for kind in ("grid", "row", "col"):
            cv.layout(self.doc, None, kind)
            real = list(self.nodes().values())
            self.assertFalse(any(boxes_overlap(p, q) for i, p in enumerate(real) for q in real[i + 1:]), kind)
        ys = {n["y"] for n in self.nodes().values()}
        xs = {n["x"] for n in self.nodes().values()}
        self.assertEqual(len(xs), 1)                    # 最后一次是 col：同一列
        self.assertEqual(len(ys), 5)

    def test_only_selected_move(self):
        before = dict(self.nodes()[self.tl["id"]])
        r = cv.layout(self.doc, [self.v1["id"], self.v2["id"]], "row")
        self.assertNotIn(self.tl["id"], r["moved"])
        self.assertEqual(self.nodes()[self.tl["id"]]["x"], before["x"])
        self.assertEqual(self.nodes()[self.v1["id"]]["y"], self.nodes()[self.v2["id"]]["y"])

    def test_partial_layout_reports_overlaps(self):
        doc = cv.blank()
        a = cv.create_node(doc, {"type": "text", "title": "甲", "x": 0, "y": 0})
        b = cv.create_node(doc, {"type": "text", "title": "乙", "x": 0, "y": 600})
        cv.create_node(doc, {"type": "video", "title": "挡路", "x": 320, "y": 0})
        r = cv.layout(doc, [a["id"], b["id"]], "row")         # 乙 排到甲右边，正好压在「挡路」上
        self.assertIn("乙 ↔ 挡路", r.get("overlaps", []))
        self.assertNotIn("overlaps", cv.layout(doc, None, "smart"))

    def test_group_carries_members(self):
        doc = cv.blank()
        g = cv.create_node(doc, {"type": "group", "title": "人物", "x": 0, "y": 0, "w": 600, "h": 400})
        inside = cv.create_node(doc, {"type": "text", "title": "框里", "x": 100, "y": 100})
        other = cv.create_node(doc, {"type": "text", "title": "框外", "x": 2000, "y": 2000})
        cv.layout(doc, [g["id"], inside["id"], other["id"]], "col")
        n = cv.by_id(doc)
        self.assertEqual((n[inside["id"]]["x"] - n[g["id"]]["x"], n[inside["id"]]["y"] - n[g["id"]]["y"]), (100, 100))
        self.assertGreater(n[other["id"]]["y"], n[g["id"]]["y"] + n[g["id"]]["h"])

    def test_bad_input(self):
        with self.assertRaises(cv.CanvasError):
            cv.layout(self.doc, None, "spiral")
        with self.assertRaises(cv.CanvasError):
            cv.layout(self.doc, ["n_nope"], "row")
        with self.assertRaises(cv.CanvasError):
            cv.layout(self.doc, [self.a["id"]], "row")


class Cli(unittest.TestCase):
    def test_global_flags_anywhere(self):
        self.assertEqual(h3.hoist_globals(["canvas", "show", "--format", "table"]),
                         ["--format", "table", "canvas", "show"])
        self.assertEqual(h3.hoist_globals(["node", "ls", "--project=片子", "--actor", "codex"]),
                         ["--project=片子", "--actor", "codex", "node", "ls"])
        args = h3.build_parser().parse_args(h3.hoist_globals(["op", "wait", "s_1", "s_2", "--format", "table"]))
        self.assertEqual(args.submit_id, ["s_1", "s_2"])
        self.assertEqual(args.format, "table")

    def test_ref_parsing(self):
        self.assertEqual(h3.parse_ref("node:n_abc"), {"node": "n_abc", "role": None})
        self.assertEqual(h3.parse_ref("node:n_abc:guide"), {"node": "n_abc", "role": "guide"})

    def test_timeout_parsing(self):
        self.assertEqual(h3.parse_timeout("600"), 600)
        self.assertEqual(h3.parse_timeout("10m"), 600)
        self.assertEqual(h3.parse_timeout("1h"), 3600)

    def test_every_command_has_a_contract(self):
        ap = h3.build_parser()
        sub = next(a for a in ap._actions if a.dest == "cmd")
        for name, p in sub.choices.items():
            inner = [a for a in p._actions if a.dest == "sub"]
            keys = [f"{name} {s}" for s in inner[0].choices] if inner else [name]
            for k in keys:
                self.assertIn(k, h3.COMMANDS, f"{k} 没写进 h3 schema")


if __name__ == "__main__":
    unittest.main()
