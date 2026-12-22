"""Pika H3 Flex 6 步档：认档、步数、采样尾巴（lcm + 固定 sigma、不叠 shift）、默认挑档。"""
from __future__ import annotations

import unittest

import deps
import workflow as w

PIKA_FLF = "pika_h3_flex_fl2va_v1_bf16.safetensors"
PIKA_REF = "pika_h3_flex_ref2va_v1_bf16.safetensors"
OFF8 = "minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16.safetensors"
REF8 = "minimax_h3_ref2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors"
MODELS = {"unet": "u.safetensors", "clip": "c.safetensors",
          "vae_video": "v.safetensors", "vae_audio": "a.safetensors"}


class PikaTest(unittest.TestCase):
    def test_recognized(self):
        self.assertTrue(w.is_pika(PIKA_FLF))
        self.assertTrue(w.is_pika("Pika-H3-Flex_fl2va.safetensors"))
        self.assertFalse(w.is_pika(OFF8))
        self.assertEqual(w.turbo_steps_for(PIKA_FLF), 6)
        self.assertEqual(w.turbo_steps_for(OFF8), 8)

    def test_slots(self):
        flf = deps.SLOT_BY_KEY["lora_turbo_flf"]["match"]
        ref = deps.SLOT_BY_KEY["lora_turbo_ref"]["match"]
        self.assertTrue(flf(PIKA_FLF) and not flf(PIKA_REF))
        self.assertTrue(ref(PIKA_REF) and not ref(PIKA_FLF))
        self.assertFalse(deps._match_effect(PIKA_FLF))   # 不能被当成效果 LoRA 再挂一次

    def test_sampler_tail(self):
        p = w.normalize({"mode": "t2v", "prompt": "x", "turbo": True, "sparse": True})
        wf = w.build(p, dict(MODELS, lora=PIKA_FLF))
        self.assertEqual(wf["21"]["inputs"]["sampler_name"], "lcm")
        self.assertEqual(wf["22"]["class_type"], "ManualSigmas")
        self.assertEqual(len(wf["22"]["inputs"]["sigmas"].split(",")), w.PIKA_STEPS + 1)
        # 普通 Turbo 档保持官方的 res_multistep + BasicScheduler
        wf8 = w.build(p, dict(MODELS, lora=OFF8))
        self.assertEqual(wf8["21"]["inputs"]["sampler_name"], "res_multistep")
        self.assertEqual(wf8["22"]["class_type"], "BasicScheduler")

    def test_no_shift_on_pika(self):
        p = w.normalize({"mode": "t2v", "prompt": "x", "turbo": True,
                         "shift_video": 12, "shift_audio": 3})
        pika = w.build(p, dict(MODELS, lora=PIKA_FLF))
        off8 = w.build(p, dict(MODELS, lora=OFF8))
        self.assertNotIn("6", pika)                       # MiniMaxH3SigmaShift 的键位
        self.assertEqual(off8["6"]["class_type"], "MiniMaxH3SigmaShift")

    def test_default_pick(self):
        base = {"unet_flf": ["u"], "unet_ref": ["u"], "clip": ["c"],
                "vae_video": ["v"], "vae_audio": ["a"]}
        # 文生 / 图生：两档都装时默认挑 Pika
        got = deps.pick_models(dict(base, lora_turbo_flf=[OFF8, PIKA_FLF]), "t2v", {}, turbo=True)
        self.assertEqual(got["lora"], PIKA_FLF)
        # 参考生：Pika ref 档只测过两张参考图的单条（参考视频 / 接力没测），默认仍挑 8 步档；手选才用 Pika
        got = deps.pick_models(dict(base, lora_turbo_ref=[PIKA_REF, REF8]), "r2v", {}, turbo=True)
        self.assertEqual(got["lora"], REF8)
        got = deps.pick_models(dict(base, lora_turbo_ref=[PIKA_REF, REF8]), "r2v",
                               {"lora": PIKA_REF}, turbo=True)
        self.assertEqual(got["lora"], PIKA_REF)

    def test_preset_draft_keeps_official_8step(self):
        # 预设试稿档实测用官方 8 步：前端默认挑了 Pika 也要换回去；正片档不挂加速
        p = w.apply_preset({"mode": "i2v", "preset": "orbit360", "preset_tier": "draft",
                            "first_frame": "a.png", "models": {"lora": PIKA_FLF}})
        self.assertEqual(p["models"]["lora"], w.PRESET_TURBO_LORA)
        p = w.apply_preset({"mode": "i2v", "preset": "orbit360", "preset_tier": "final",
                            "first_frame": "a.png", "models": {"lora": PIKA_FLF}})
        self.assertFalse(p["turbo"])


if __name__ == "__main__":
    unittest.main()
