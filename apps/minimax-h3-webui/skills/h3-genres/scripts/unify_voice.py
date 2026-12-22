#!/usr/bin/env python3
"""多段 H3 成片的人声统一：拼片前把每段声音往同一个「录音条件」上拉。

为什么需要它：H3 每段各自生成声音，同一个人、同一句底噪锚句，段与段之间仍会有
频响和齿音的差别——拼起来像换了支麦克风。提示词层面（锚句照抄、<Audio N> 锁音色）
能压住大头，这个脚本是后期兜底。

做四件事（顺序固定）：
  1) 频谱匹配：每段 1/3 倍频程能量向参照组中位数靠拢（单段修正封顶 ±4 dB）
  2) 去刺耳：去齿音 + 6.6 / 3.6 kHz 轻收 + 200 Hz 轻补 + 轻压缩
  3) （可选 --room）同一个小房间：原本尾巴长的段少加混响、干的段多加
  4) 每段 -18 LUFS

用法：
  python3 unify_voice.py <输出目录> 片段1.mp4 片段2.mp4 …              # 参照组 = 这批片段自己
  python3 unify_voice.py <输出目录> --ref <旧片段目录> 片段…            # 新段向旧段靠拢（系列片补一集）
  python3 unify_voice.py <输出目录> 片段1.mp4 片段2.mp4:scene …         # :scene 后缀 = 无人声的段，只去齿音 + 响度
  python3 unify_voice.py <输出目录> 片段… --stitch 成片.mp4 [--lufs -16] # 顺带按给定顺序拼好成片（画面原样、声音换成统一后的）
  python3 unify_voice.py <输出目录> 片段… --stitch 成片.mp4 --trim-tail  # 拼片时裁掉每段说完之后的空白（留 0.25 秒）
  可选 --room：再加一层同一个小房间的混响。默认不加——H3 自己生成了空间感，实测加不加段间一致性
  一样（离散度 1.73 vs 1.75 dB）、试听也分不出，收益全在频谱匹配和去齿音
  :keep 后缀 = 这段不裁尾。**下一段是接力段时，这一段必须 :keep**——接力段从它的最后几帧接着生成，
  裁掉尾巴接缝就断了；以动作收尾、说完还有戏的段也 :keep。

输出 <输出目录>/<文件名>.wav（48k 立体声）。自己剪辑时视频轨一定要静音、只铺这里的 wav——
两条同源人声叠在一起会发虚、重影。

**只用于人声为主、没有段内配乐的片子**（non_diegetic_music: N/A）：频谱匹配和混响作用在
整条音轨上，段内有配乐会把配乐一起 EQ、一起加混响。

实测（2026-10-26，三组真实成片，1/6 倍频程另行测量，非本脚本自己的指标）：
  段间频谱离散度  系列口播 21 段 1.72 → 1.07 dB · 硬切口播 16 段 2.79 → 1.73 dB · 接力口播 5 段 1.85 → 1.17 dB
  齿音比极差      6.2 → 3.0 dB · 12.5 → 6.5 dB · 3.9 → 3.0 dB
  统一后 whisper 逐段识别率不降（42 段平均 0.975 → 0.978）
  裁尾用能量判「说完」（50 ms 窗，低于全段 95 分位 25 dB 算安静），和 whisper 字级时间戳对照：
  42 段没有一段裁早，中位晚 0.06 秒；说完后还有动作声的段会多留，方向是安全的。
依赖 numpy + ffmpeg。
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import numpy as np

SR = 48000
CENTERS = [100, 125, 160, 200, 250, 315, 400, 500, 630, 800, 1000, 1250, 1600, 2000,
           2500, 3150, 4000, 5000, 6300, 8000, 10000, 12500]
CHAIN = ("highpass=f=80,lowpass=f=15000,deesser=i=0.6:m=0.6:f=0.55,"
         "equalizer=f=6600:t=q:w=1.3:g=-3,equalizer=f=3600:t=q:w=1.1:g=-1.2,"
         "equalizer=f=200:t=q:w=0.9:g=1.4,"
         "acompressor=threshold=-22dB:ratio=2.3:attack=8:release=120:makeup=1.4")
SCENE = "highpass=f=70,deesser=i=0.5:m=0.5:f=0.55,equalizer=f=6600:t=q:w=1.3:g=-2"
NORM = "loudnorm=I=-18:TP=-2:LRA=7"


def load(p, af=None):
    cmd = ["ffmpeg", "-loglevel", "error", "-i", str(p)] + (["-af", af] if af else []) \
        + ["-ac", "1", "-ar", str(SR), "-f", "f32le", "-"]
    return np.frombuffer(subprocess.run(cmd, capture_output=True, check=True).stdout,
                         np.float32).copy()


def band_db(x):
    """说话帧的 1/3 倍频程能量（减去均值，只看形状不看响度）"""
    n = 1 << 14
    win = np.hanning(n)
    acc, k = None, 0
    for i in range(0, len(x) - n, n // 2):
        seg = x[i:i + n]
        if np.sqrt(np.mean(seg ** 2)) < 0.01:
            continue
        s = np.abs(np.fft.rfft(seg * win)) ** 2
        acc = s if acc is None else acc + s
        k += 1
    if acc is None:
        raise ValueError("整段几乎无声")
    f = np.fft.rfftfreq(n, 1 / SR)
    s = acc / k
    out = np.array([10 * np.log10(np.sum(s[(f >= c / 2 ** (1 / 6)) & (f < c * 2 ** (1 / 6))]) + 1e-12)
                    for c in CENTERS])
    return out - out.mean()


def tail_ms(x):
    """语音峰值后衰减 20 dB 所需时间的中位数（ms），越大越「湿」"""
    hop = SR // 50
    env = np.array([np.sqrt(np.mean(x[i:i + hop] ** 2)) + 1e-9 for i in range(0, len(x) - hop, hop)])
    db = 20 * np.log10(env)
    out = []
    for i in range(1, len(db) - 15):
        if db[i] > db.max() - 18 and db[i + 1] < db[i] - 3:
            j = i
            while j < len(db) - 1 and db[j] > db[i] - 20:
                j += 1
            if j - i < 40:
                out.append((j - i) * 20)
    return int(np.median(out)) if out else 0


def speech_end(x, drop=25.0):
    """最后一个「响」的 50 ms 窗的结束时刻（秒）。响 = 高于全段 95 分位 drop dB 以内"""
    h = SR // 20
    db = 20 * np.log10(np.array([np.sqrt(np.mean(x[i:i + h] ** 2)) + 1e-9 for i in range(0, len(x) - h, h)]))
    loud = np.nonzero(db > np.percentile(db, 95) - drop)[0]
    return (loud[-1] + 1) * 0.05 if len(loud) else len(x) / SR


def room_ir():
    """小房间脉冲响应：早期反射 + 0.32 秒衰减尾巴，高频吸收"""
    rng = np.random.default_rng(7)
    n = int(0.55 * SR)
    t = np.arange(n) / SR
    ir = np.zeros((n, 2), np.float32)
    ir[0] = 1.0
    for d, g in [(0.0061, .42), (0.0093, .33), (0.0137, .28), (0.0189, .22), (0.0247, .17), (0.0311, .12)]:
        j = int(d * SR)
        ir[j, 0] += g * (1 if rng.random() > .5 else -1)
        ir[j + int(rng.integers(5, 40)), 1] += g * (1 if rng.random() > .5 else -1)
    tail = rng.standard_normal((n, 2)).astype(np.float32) * np.exp(-6.91 * t / 0.32)[:, None] * 0.09
    tail[: int(0.012 * SR)] = 0
    k = np.exp(-np.arange(0, 60) / 9.0)
    k /= k.sum()
    for c in range(2):
        tail[:, c] = np.convolve(tail[:, c], k, mode="same")
    return ir + tail


IR = room_ir()


def roomify(dry, wet):
    # FFT 卷积：和 np.convolve 结果相同，10 秒一段从一分多钟降到不到一秒
    n = len(dry) + len(IR) - 1
    F = np.fft.rfft(dry, n)
    w = np.stack([np.fft.irfft(F * np.fft.rfft(IR[:, c], n), n)[: len(dry)] for c in range(2)], 1)
    return np.stack([dry, dry], 1) * (1 - wet) + w * wet


def fq(g):
    g = np.convolve(np.pad(g, 1, mode="edge"), [0.25, 0.5, 0.25], mode="valid")
    return "firequalizer=gain_entry='" + ";".join(f"entry({c},{v:.2f})" for c, v in zip(CENTERS, g)) + "'"


def write(path, st):
    tmp = path.with_suffix(".tmp.wav")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "f32le", "-ar", str(SR), "-ac", "2", "-i", "-",
                    str(tmp)], input=st.astype(np.float32).tobytes(), check=True)
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(tmp), "-af", NORM, "-ar", str(SR), "-ac", "2",
                    str(path)], check=True)
    tmp.unlink()


def vdur(p):
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=duration",
                        "-of", "csv=p=0", str(p)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:      # 有的容器流上没有 duration，退回容器时长
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                           capture_output=True, text=True)
        return float(r.stdout.strip())


def stitch(clips, wavs, dest, lufs, keep):
    """画面按顺序拼（不裁尾时直拷），每段声音补齐/裁到该段画面时长再接，最后整片响度。
    keep：{片段: 保留秒数}，有值的段先把画面重编码裁短、声音尾部淡出 0.12 秒"""
    cut = []
    for i, c in enumerate(clips):
        if c in keep:
            t = dest.with_name(f"{dest.stem}.cut{i:03d}.mp4")
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(c), "-t", f"{keep[c]:.3f}", "-an",
                            "-c:v", "libx264", "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p", str(t)],
                           check=True)
            cut.append(t)
    it = iter(cut)
    vids = [next(it) if c in keep else c for c in clips]
    lst = dest.with_suffix(".concat.txt")
    lst.write_text("".join(f"file '{v.resolve()}'\n" for v in vids), "utf-8")
    vtmp = dest.with_suffix(".v.mp4")
    base = ["ffmpeg", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst), "-an"]
    # 裁过的段是重编码的，和原段参数未必一致，直拷可能花屏——有裁尾就整片重编码
    if keep or subprocess.run(base + ["-c:v", "copy", str(vtmp)]).returncode:
        subprocess.run(base + ["-c:v", "libx264", "-crf", "17", "-preset", "medium", "-pix_fmt", "yuv420p",
                               str(vtmp)], check=True)
    ins, fc = [], []
    for i, (v, w) in enumerate(zip(vids, wavs)):
        d = vdur(v)
        fade = f",afade=t=out:st={max(0.0, d - 0.12):.3f}:d=0.12" if clips[i] in keep else ""
        ins += ["-i", str(w)]
        fc.append(f"[{i + 1}:a]apad,atrim=0:{d:.3f}{fade},asetpts=N/SR/TB[a{i}]")   # 0 号输入是画面
    fc.append("".join(f"[a{i}]" for i in range(len(wavs))) + f"concat=n={len(wavs)}:v=0:a=1,"
              f"loudnorm=I={lufs}:TP=-1.5:LRA=11[a]")
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(vtmp), *ins, "-filter_complex", ";".join(fc),
                    "-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k",
                    "-movflags", "+faststart", str(dest)], check=True)
    for t in [vtmp, lst, *cut]:
        t.unlink()


def main():
    a = sys.argv[1:]
    if len(a) < 2:
        sys.exit(__doc__)
    out = Path(a.pop(0))
    out.mkdir(parents=True, exist_ok=True)

    def opt(k, cast=str):
        if k not in a:
            return None
        i = a.index(k)
        v = cast(a[i + 1])
        del a[i:i + 2]
        return v

    ref = opt("--ref", Path)
    dest = opt("--stitch", Path)
    lufs = opt("--lufs", float) or -16.0
    flags = {f for f in ("--room", "--trim-tail") if f in a}
    for f in flags:
        a.remove(f)
    room, trim = "--room" in flags, "--trim-tail" in flags
    if trim and not dest:
        sys.exit("--trim-tail 要和 --stitch 一起用：只裁声音不裁画面，音画就对不上了")
    clips, scene, nocut = [], set(), set()
    for s in a:
        tags = set()
        while s.endswith((":scene", ":keep")):
            s, tag = s.rsplit(":", 1)
            tags.add(tag)
        c = Path(s)
        if "scene" in tags:
            scene.add(c)
        if "keep" in tags:
            nocut.add(c)
        clips.append(c)

    voice = [c for c in clips if c not in scene]
    B = {c: band_db(load(c)) for c in voice}
    if ref:
        pool = [band_db(load(p)) for p in sorted(ref.glob("*.mp4"))]
        if not pool:
            sys.exit(f"--ref 目录里没有 mp4：{ref}")
    else:
        pool = list(B.values())
    med = np.median(np.stack(pool), 0) if pool else None

    wavs = []
    for c in clips:
        w = out / f"{c.stem}.wav"
        if c in scene:
            subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-i", str(c), "-af", f"{SCENE},{NORM}",
                            "-ar", str(SR), "-ac", "2", str(w)], check=True)
            print(f"{c.stem:28s} 无人声段：去齿音 + 响度")
        else:
            g = np.clip(med - B[c], -4, 4)
            x = load(c, fq(g) + "," + CHAIN)
            if room:
                tl = tail_ms(load(c))
                wet = float(np.clip(0.24 - (tl - 60) / 320 * 0.16, 0.08, 0.24))
                write(w, roomify(x, wet))
                print(f"{c.stem:28s} 频谱修正 {np.abs(g).max():.1f} dB  混响 wet {wet:.2f}（原尾巴 {tl} ms）")
            else:
                write(w, np.stack([x, x], 1))
                print(f"{c.stem:28s} 频谱修正 {np.abs(g).max():.1f} dB")
        wavs.append(w)

    keep = {}
    if trim:
        for c in clips:
            if c in scene or c in nocut:
                continue
            d = vdur(c)
            k = min(d, speech_end(load(c)) + 0.25)
            if d - k > 0.05:
                keep[c] = k
                print(f"{c.stem:28s} 裁尾 {d - k:.2f} 秒（{d:.2f} → {k:.2f}）")
        print(f"共裁掉 {sum(vdur(c) - k for c, k in keep.items()):.2f} 秒")

    if dest:
        stitch(clips, wavs, dest, lufs, keep)
        print(f"✓ 成片 {dest}（{lufs} LUFS）")


if __name__ == "__main__":
    main()

# 改编自 digital-human-koubo 的 scripts/voicefx/unify.py
# （https://github.com/andyhuo520/digital-human-koubo）。原作许可如下：
#
# MIT License
# Copyright (c) 2026 Berryxia (andyhuo520)
#
# Permission is hereby granted, free of charge, to any person obtaining a copy of this software
# and associated documentation files (the "Software"), to deal in the Software without restriction,
# including without limitation the rights to use, copy, modify, merge, publish, distribute,
# sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all copies or
# substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
# NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
# NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM,
# DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT
# OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
