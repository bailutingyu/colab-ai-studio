# 【模板 3/6】检测 H3 成片底部是否生成了伪字幕。
#
# 为什么需要它：H3 会把提示词「」里的台词同时渲染成画面字幕，随机发生（实测 9 镜中 2 镜）。
# 两个必须避开的检测陷阱（都踩过）：
#   ① 字幕常只存在于中段几帧（实测 2.2~4.6s 有、首尾无）——只抽首尾两帧会完全漏检；
#   ② 扫描区域要覆盖画面高度 58%~90%，压到 78% 以下扫不到字幕。
# 取样按时长自动铺满全片：写死 0~5s 的话，15 秒成片只会检查第一镜。
#
# 判据：底部区域"边缘密集行"占比。干净片 0.000，有字幕 0.07~0.11，阈值 0.03。
# 注意：自己后期叠的品牌尾标也会被判为"有字幕"，看命中时间点区分（尾标在最后 2 秒）。
#
# 用法：python check_subs.py a.mp4 b.mp4 …   有字幕时退出码为 1
import subprocess
import sys
from pathlib import Path
from PIL import Image

THRESH = 0.03
STEP = 0.6          # 取样间隔，别调大


def sample_times(mp4: Path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration", "-of", "csv=p=0", str(mp4)],
        capture_output=True, text=True).stdout.strip()
    d = float(out) if out else 5.0
    n = max(1, int((d - 0.3) / STEP))
    return [round(0.3 + i * STEP, 2) for i in range(n)]


def text_score(img: Image.Image) -> float:
    w, h = img.size
    band = img.convert("L").crop(
        (int(w * 0.10), int(h * 0.58), int(w * 0.90), int(h * 0.90)))
    px = band.load()
    bw, bh = band.size
    hits = 0
    for y in range(0, bh, 2):
        run = sum(1 for x in range(1, bw) if abs(px[x, y] - px[x - 1, y]) > 60)
        if run > bw * 0.06:          # 该行边缘密集 ＝ 疑似文字行
            hits += 1
    return hits / (bh / 2)


def check(mp4: Path) -> float:
    times = sample_times(mp4)
    sc = []
    for t in times:
        subprocess.run(["ffmpeg", "-y", "-v", "error",
                        "-ss", str(t), "-i", str(mp4), "-frames:v", "1",
                        "-q:v", "2", "/tmp/_sub.png"], check=False)
        if Path("/tmp/_sub.png").exists():
            sc.append(round(text_score(Image.open("/tmp/_sub.png")), 3))
    m = max(sc) if sc else 0.0
    flag = "❌ 有字幕" if m > THRESH else "✅ 干净"
    hot = [f"{t}s={v}" for t, v in zip(times, sc) if v > THRESH]
    print(f"{mp4.name}  {len(sc)} 帧  max={m:.3f}  {flag}"
          + (f"  命中: {hot}" if hot else ""))
    return m


if __name__ == "__main__":
    bad = 0
    for a in sys.argv[1:]:
        if check(Path(a)) > THRESH:
            bad += 1
    sys.exit(1 if bad else 0)
