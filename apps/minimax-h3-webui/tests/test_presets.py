"""效果预设与效果 LoRA 的用例：预设展开、两档区别、效果 LoRA 挂在 model 链上、槽位匹配。

    /usr/bin/python3 -m unittest tests.test_presets

不连 ComfyUI、不调模型，纯函数级。"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import deps  # noqa: E402
import workflow as w  # noqa: E402

MODELS = {"unet": "u", "clip": "c", "vae_video": "v", "vae_audio": "a"}


class OrbitPreset(unittest.TestCase):
    def test_final_tier_expands(self):
        p = w.normalize({"preset": "orbit360", "first_frame": "girl.png",
                         "prompt": "用户写的会被覆盖", "seconds": 8, "quality": "standard",
                         "sage": True, "turbo": True, "models": {"unet": "pruned.safetensors"},
                         "guide_audio": "x.wav", "chain": {"slot": 3, "ctx": 22}})
        self.assertEqual((p["mode"], p["width"], p["height"], p["length"], p["steps"]),
                         ("i2v", 768, 768, 73, 28))
        self.assertEqual(p["first_frame"], "girl.png")
        self.assertEqual(p["last_frame"], "girl.png")
        self.assertEqual(p["prompt"], w.ORBIT_PROMPT)
        self.assertEqual(p["effect_lora"], w.ORBIT_LORA)
        self.assertEqual(p["models"]["unet"], w.PRESETS["orbit360"]["unet"])
        self.assertFalse(p["turbo"] or p["sage"] or p["sparse"])
        self.assertTrue(p["strip_audio"])
        self.assertEqual(p["guide_audio"], "")
        self.assertNotIn("chain", p)
        self.assertEqual(p["preset_tier"], "final")

    def test_draft_tier_turbo(self):
        p = w.normalize({"preset": "orbit360", "preset_tier": "draft", "last_frame": "only_last.png"})
        self.assertTrue(p["turbo"])
        self.assertEqual(p["steps"], w.TURBO_STEPS)
        self.assertEqual(p["first_frame"], "only_last.png")   # 只给了尾帧也能两头用它

    def test_idempotent(self):
        once = w.normalize({"preset": "orbit360", "preset_tier": "draft", "first_frame": "a.png"})
        self.assertEqual(w.normalize(once), once)

    def test_canvas_follow_image(self):
        p = w.normalize({"preset": "orbit360", "preset_canvas": "image", "width": 2048,
                         "height": 3072, "first_frame": "tall.png"})
        self.assertEqual((p["width"], p["height"], p["preset_canvas"]), (768, 1152, "image"))
        self.assertEqual(w.normalize(p)["height"], 1152)            # 幂等
        self.assertEqual(w.fit_canvas(736, 400), (1344, 736))        # 长边封顶 1344
        sq = w.normalize({"preset": "orbit360", "width": 2048, "height": 3072, "first_frame": "a"})
        self.assertEqual((sq["width"], sq["height"]), (768, 768))    # 默认方图，忽略传入宽高

    def test_unknown_preset(self):
        with self.assertRaises(ValueError):
            w.normalize({"preset": "nope"})

    def test_no_preset_untouched(self):
        p = w.normalize({"mode": "i2v", "first_frame": "a.png", "last_frame": "b.png"})
        self.assertEqual((p["last_frame"], p["effect_lora"], p["strip_audio"]), ("b.png", "", False))


class EffectLora(unittest.TestCase):
    def test_chain_after_turbo(self):
        p = w.normalize({"preset": "orbit360", "preset_tier": "draft", "first_frame": "a.png"})
        wf = w.build(p, {**MODELS, "lora": "turbo.safetensors", "effect_lora": w.ORBIT_LORA})
        self.assertEqual(wf["7"]["inputs"]["model"], ["1", 0])
        self.assertEqual(wf["9"]["inputs"]["model"], ["7", 0])
        self.assertEqual(wf["9"]["inputs"]["lora_name"], w.ORBIT_LORA)

    def test_same_frame_center_crop(self):
        # H3 节点首帧拉伸、尾帧居中裁：非方图两头会对不上，预设要先裁成方图、首尾共用
        p = w.normalize({"preset": "orbit360", "first_frame": "wide.png"})
        wf = w.build(p, {**MODELS, "effect_lora": w.ORBIT_LORA})
        self.assertEqual(wf["13"]["inputs"]["crop"], "center")
        self.assertEqual((wf["13"]["inputs"]["width"], wf["13"]["inputs"]["height"]), (768, 768))
        self.assertEqual(wf["10"]["inputs"]["first_frame"], ["13", 0])
        self.assertEqual(wf["10"]["inputs"]["last_frame"], ["13", 0])
        self.assertNotIn("12", wf)

    def test_no_effect_no_node(self):
        p = w.normalize({"mode": "t2v", "prompt": "x"})
        self.assertNotIn("9", w.build(p, MODELS))

    def test_slot_match(self):
        self.assertTrue(deps._match_effect(w.ORBIT_LORA))
        for n in ("minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors",
                  "MiniMax-H3-Ref2VA-Acc-8Step_comfy.safetensors",
                  "krea2_darkbrush.safetensors"):
            self.assertFalse(deps._match_effect(n), n)

    def test_pick_missing_effect_raises(self):
        found = {"unet_flf": ["u"], "clip": ["c"], "vae_video": ["v"], "vae_audio": ["a"],
                 "lora_effect": []}
        with self.assertRaises(RuntimeError):
            deps.pick_models(found, "i2v", {}, effect=w.ORBIT_LORA)


if __name__ == "__main__":
    unittest.main()
