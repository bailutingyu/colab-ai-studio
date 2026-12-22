"""H3 重绘超分的用例：LoRA 转换的映射是否等价、Sharp 改名、工作流结构、槽位匹配。

    /usr/bin/python3 -m unittest tests.test_regen

不连 ComfyUI、不需要 torch：用小尺寸的合成 safetensors 走一遍转换，再用纯 Python 矩阵乘法
核对「转换前 q/k/v 三份增量竖拼」==「转换后 qkv_proj 的增量」。取值都是 bf16 能精确表示的整数，
所以可以逐元素精确比较。"""
from __future__ import annotations

import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import deps  # noqa: E402
import regen  # noqa: E402

HID, INNER, FFN, RANK = 4, 4, 3, 3      # 隐层 4、q/k/v 各 4 行、ffn 3（fc1 出 6 行）、rank 3


def f32(vals):
    return struct.pack(f"<{len(vals)}f", *vals)


def mat(rows, cols, seed):
    return [[float((seed * 7 + r * 3 + c * 5) % 9 - 4) for c in range(cols)] for r in range(rows)]


def flat(m):
    return [x for row in m for x in row]


def mm(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(len(b))) for j in range(len(b[0]))] for i in range(len(a))]


def read(path):
    rd = regen._Reader(path)
    out = {}
    for k in rd.hdr:
        raw, (r, c) = rd.raw(k), rd.shape(k)
        assert rd.dtype(k) == "BF16"
        vals = [struct.unpack("<f", struct.pack("<I", h << 16))[0]
                for h in struct.unpack(f"<{r * c}H", raw)]
        out[k] = [vals[i * c:(i + 1) * c] for i in range(r)]
    rd.close()
    return out


class ConvertLora(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        cls.src_m, tensors = {}, []
        for bi, blk in enumerate(("transformer_blocks.0", "token_refiner.refiner_blocks.0")):
            shared_row = [1.0, -2.0, 3.0, 0.5]           # rank 第 3 行三份相同（模拟 Sharp 部分）
            for ci, c in enumerate("qkv"):
                a = mat(RANK, HID, bi * 10 + ci)
                a[2] = list(shared_row)
                b = mat(INNER, RANK, bi * 10 + ci + 3)
                cls.src_m[f"{blk}.attn.to_{c}"] = (a, b)
            cls.src_m[f"{blk}.attn.to_out.0"] = (mat(RANK, INNER, bi + 20), mat(HID, RANK, bi + 21))
            cls.src_m[f"{blk}.ff.net.0.proj"] = (mat(RANK, HID, bi + 30), mat(2 * FFN, RANK, bi + 31))
            cls.src_m[f"{blk}.ff.net.2"] = (mat(RANK, FFN, bi + 40), mat(HID, RANK, bi + 41))
        for mod, (a, b) in cls.src_m.items():
            tensors.append((f"transformer.{mod}.lora_A.weight", "F32", [len(a), len(a[0])], f32(flat(a))))
            tensors.append((f"transformer.{mod}.lora_B.weight", "F32", [len(b), len(b[0])], f32(flat(b))))
        regen._write(str(d / "src.safetensors"), tensors, {})
        cls.stats = regen.convert_lora(str(d / "src.safetensors"), str(d / "out.safetensors"), log=lambda m: None)
        cls.out = read(str(d / "out.safetensors"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def delta_src(self, mod):
        a, b = self.src_m[mod]
        return mm(b, a)

    def delta_out(self, key):
        return mm(self.out[f"{key}.lora_B.weight"], self.out[f"{key}.lora_A.weight"])

    def test_qkv_fused_equals_stacked(self):
        for blk, tgt in (("transformer_blocks.0", "diffusion_model.blocks.0"),
                         ("token_refiner.refiner_blocks.0", "diffusion_model.token_refiner.blocks.0")):
            want = sum((self.delta_src(f"{blk}.attn.to_{c}") for c in "qkv"), [])
            self.assertEqual(self.delta_out(f"{tgt}.attn.qkv_proj"), want, blk)

    def test_shared_rows_deduplicated(self):
        # 1 行共享 + 2 行 × 3 份分开 = 7
        self.assertEqual(self.stats["qkv_rank"], 1 + 2 * 3)
        self.assertEqual(len(self.out["diffusion_model.blocks.0.attn.qkv_proj.lora_A.weight"]), 7)

    def test_fc1_halves_swapped(self):
        d = self.delta_src("transformer_blocks.0.ff.net.0.proj")      # Diffusers [value; gate]
        self.assertEqual(self.delta_out("diffusion_model.blocks.0.mlp.fc1"), d[FFN:] + d[:FFN])

    def test_plain_renames(self):
        self.assertEqual(self.delta_out("diffusion_model.blocks.0.attn.out_proj"),
                         self.delta_src("transformer_blocks.0.attn.to_out.0"))
        self.assertEqual(self.delta_out("diffusion_model.blocks.0.mlp.fc2"),
                         self.delta_src("transformer_blocks.0.ff.net.2"))
        self.assertEqual(len(self.out), 2 * 4 * 2)       # 2 个 block × 4 层 × A/B


class Bf16Rounding(unittest.TestCase):
    def test_round_to_nearest(self):
        # 1 + 2^-8 + 2^-9：bf16 尾数 7 位，截断得 1.0，四舍五入得 1 + 2^-7
        x = 1 + 2 ** -8 + 2 ** -9
        h = struct.unpack("<H", regen._bf16(struct.pack("<f", x), "F32"))[0]
        self.assertEqual(struct.unpack("<f", struct.pack("<I", h << 16))[0], 1 + 2 ** -7)


class ConvertSharp(unittest.TestCase):
    def test_rename(self):
        with tempfile.TemporaryDirectory() as d:
            src = str(Path(d) / "s.safetensors")
            regen._write(src, [("transformer.transformer_blocks.3.adaln_proj.linear.curve_A.weight", "F32", [2, 8], f32([0.5] * 16)),
                               ("transformer.transformer_blocks.3.adaln_proj.linear.curve_B.weight", "F32", [4, 2], f32([1.0] * 8))], {})
            regen.convert_sharp(src, str(Path(d) / "o.safetensors"), log=lambda m: None)
            rd = regen._Reader(str(Path(d) / "o.safetensors"))
            self.assertEqual(sorted(rd.hdr), ["diffusion_model.blocks.3.adaln_proj.linear.lora_A.weight",
                                              "diffusion_model.blocks.3.adaln_proj.linear.lora_B.weight"])
            self.assertEqual(rd.dtype("diffusion_model.blocks.3.adaln_proj.linear.lora_A.weight"), "F32")
            rd.close()


class Workflow(unittest.TestCase):
    KW = dict(clip="c", vae_video="v", vae_audio="a", lora=regen.LORA_OUT,
              upscaler="up.safetensors", silence_name=regen.SILENCE_FILE)

    def test_sharp_only_on_curve_form(self):
        wf = regen.build("x.mp4", unet="minimax_h3_fl2va_pruned_int8_convrot.safetensors", sharp=regen.SHARP_OUT, **self.KW)
        self.assertEqual(wf["9"]["inputs"]["lora_name"], regen.SHARP_OUT)
        self.assertEqual(wf["23"]["inputs"]["model"], ["9", 0])
        wf = regen.build("x.mp4", unet="minimax_h3_fl2va_int8_convrot.safetensors", sharp=regen.SHARP_OUT, **self.KW)
        self.assertNotIn("9", wf)
        self.assertEqual(wf["23"]["inputs"]["model"], ["7", 0])

    def test_tiers_and_sparse(self):
        wf = regen.build("x.mp4", unet="u", tier="redraw", sparse=True, **self.KW)
        self.assertEqual(wf["22"]["inputs"]["sigmas"], regen.TIER_BY_KEY["redraw"]["sigmas"])
        self.assertEqual(wf["23"]["inputs"]["model"], ["8", 0])
        wf = regen.build("x.mp4", unet="u", **self.KW)
        self.assertEqual(wf["22"]["inputs"]["sigmas"], "0.7, 0.494118, 0")
        self.assertNotIn("8", wf)

    def test_frame_padding_math(self):
        wf = regen.build("x.mp4", unet="u", **self.KW)
        pad = wf["43"]["inputs"]["expression"].replace("a", "{a}")
        for n in (73, 107, 119, 120, 5, 6):
            p = eval(pad.format(a=n))           # noqa: S307  只算我们自己写的表达式
            self.assertTrue(1 <= p <= 17)
            self.assertEqual((n + p) % 17, 5, n)
        # 解码后按源帧数裁回、音轨用源片原声
        self.assertEqual(wf["26"]["inputs"]["length"], ["42", 2])
        self.assertEqual(wf["27"]["inputs"]["audio"], ["41", 1])

    def test_audio_is_clean_condition(self):
        wf = regen.build("x.mp4", unet="u", **self.KW)
        self.assertEqual(wf["64"]["inputs"]["value"], 0.0)
        self.assertEqual(wf["66"]["inputs"]["audio_latent"], ["65", 0])
        self.assertEqual(wf["24"]["inputs"]["latent_image"], ["66", 0])


class Slots(unittest.TestCase):
    def test_matching(self):
        self.assertTrue(deps.SLOT_BY_KEY["regen_lora"]["match"](regen.LORA_OUT))
        self.assertFalse(deps.SLOT_BY_KEY["regen_lora"]["match"]("open_h3_regenerate_2k_lora.safetensors"))
        self.assertTrue(deps.SLOT_BY_KEY["regen_sharp"]["match"](regen.SHARP_OUT))
        self.assertTrue(deps.SLOT_BY_KEY["regen_upscaler"]["match"](regen.UPSCALER_SRC.split("/")[-1]))
        # 重绘的 LoRA 不能混进「效果 LoRA」下拉
        self.assertFalse(deps._match_effect(regen.LORA_OUT))
        self.assertFalse(deps._match_effect(regen.SHARP_OUT))
        self.assertTrue(deps._match_effect("minimax_h3_flf2v_lora_v1.safetensors"))

    def test_convert_candidates_registered(self):
        for key in ("regen_lora", "regen_sharp"):
            c = deps.SLOT_BY_KEY[key]["candidates"][0]
            self.assertIn(c["convert"], regen.CONVERTERS)
            self.assertEqual(regen.CONVERTERS[c["convert"]][1], c["out"])


if __name__ == "__main__":
    unittest.main()
