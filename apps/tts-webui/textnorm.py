# 文稿 → 适合朗读的文本。纯标准库。
#
# 为什么要有这一层：模型看到 "2026年" "35%" "3.5万" 时读法全凭运气，
# 同一段稿子换个引擎就换个读法。这里把书面写法改写成明确的口语写法，
# 交给模型的就只剩发音本身。
#
# 原则：宁可少改，不可改错。所有改写都收集成 changes 列表，
# 前端/CLI 会把它摆给用户过目——这一层永远是「可预览、可关掉」的。
import re

_D = "零一二三四五六七八九"
_U = ["", "十", "百", "千"]
_BIG = ["", "万", "亿", "万亿"]


def num_to_cn(n):
    """整数 → 中文读法。12→十二，105→一百零五，3000→三千，10800→一万零八百。"""
    n = int(n)
    if n == 0:
        return "零"
    if n < 0:
        return "负" + num_to_cn(-n)
    groups = []
    while n > 0:
        groups.append(n % 10000)
        n //= 10000
    out = []
    for gi in range(len(groups) - 1, -1, -1):
        g = groups[gi]
        if g == 0:
            # 中间整组为 0：补一个「零」，但不叠加
            if out and not out[-1].endswith("零"):
                out.append("零")
            continue
        s, zero = "", False
        for ui in range(3, -1, -1):
            d = (g // (10 ** ui)) % 10
            if d == 0:
                if s:
                    zero = True
                continue
            if zero:
                s += "零"
                zero = False
            s += _D[d] + _U[ui]
        # 组内不足四位、且不是最高组时要补零：10800 → 一万「零」八百
        if out and g < 1000 and not out[-1].endswith("零"):
            out.append("零")
        out.append(s + _BIG[gi])
    r = "".join(out).rstrip("零")
    # 十几：一十二 → 十二（仅当整串以「一十」开头）
    if r.startswith("一十"):
        r = r[1:]
    # 口语里「两万」远多于「二万」，但「十二万」不能动
    r = re.sub(r"(?<![一二三四五六七八九十百千万])二(?=[万亿千])", "两", r)
    return r or "零"


def digits_to_cn(s):
    """逐位读：2026 → 二零二六（年份、编号、电话）。"""
    return "".join(_D[int(c)] if c.isdigit() else c for c in s)


def _dec_to_cn(s):
    """3.5 → 三点五；0.25 → 零点二五。"""
    a, _, b = s.partition(".")
    head = num_to_cn(a) if a.strip("-") else "零"
    return head + ("点" + digits_to_cn(b) if b else "")


# 单位后缀：数字紧跟这些字时按「数值」读而不是逐位读
_UNIT_TAIL = "年月日号点分秒岁个人次条件元块角分毛倍成层期章节课集部本页排位名天周月米厘公斤克吨升度秒分时"

_RULES = []


def _rule(pattern, repl, note):
    _RULES.append((re.compile(pattern), repl, note))


# —— 顺序有讲究：先处理带上下文的，再处理裸数字 ——

# 年份：四位数字 + 年 → 逐位
_rule(r"(?<![\d.])(\d{4})\s*年", lambda m: digits_to_cn(m.group(1)) + "年", "年份逐位读")
# 百分比 / 千分比
_rule(r"(\d+(?:\.\d+)?)\s*%", lambda m: "百分之" + _dec_to_cn(m.group(1)), "百分号")
_rule(r"(\d+(?:\.\d+)?)\s*‰", lambda m: "千分之" + _dec_to_cn(m.group(1)), "千分号")
# 数字范围：3~5 / 3-5 / 3—5（两侧都是数字才算）
_rule(r"(\d+(?:\.\d+)?)\s*[~～—–-]\s*(\d+(?:\.\d+)?)",
      lambda m: _dec_to_cn(m.group(1)) + "到" + _dec_to_cn(m.group(2)), "数字范围")
# 时刻 9:30 → 九点三十
_rule(r"(?<!\d)(\d{1,2}):(\d{2})(?::(\d{2}))?(?!\d)",
      lambda m: num_to_cn(m.group(1)) + "点" + (num_to_cn(m.group(2)) if m.group(2) != "00" else "整")
                + (num_to_cn(m.group(3)) + "秒" if m.group(3) else ""), "时刻")
# 带单位的小数/整数（含万亿单位）
_rule(r"(\d+(?:\.\d+)?)\s*([万亿])", lambda m: _dec_to_cn(m.group(1)) + m.group(2), "万亿单位")
_rule(r"(\d+(?:\.\d+)?)\s*(?=[" + _UNIT_TAIL + r"])", lambda m: _dec_to_cn(m.group(1)), "数字带单位")
# 长数字串（7 位以上、无单位）：电话/编号，逐位读
_rule(r"(?<![\d.])(\d{7,})(?![\d.])", lambda m: digits_to_cn(m.group(1)), "长数字逐位读")
# 剩下的裸数字与小数
_rule(r"(?<![\d.\w])(\d+\.\d+)(?![\d.])", lambda m: _dec_to_cn(m.group(1)), "小数")
_rule(r"(?<![\d.\w])(\d+)(?![\d.])", lambda m: num_to_cn(m.group(1)), "数字")
# 符号
_rule(r"(?<=[一-龥\d])\s*&\s*(?=[一-龥\d])", "和", "& 读作和")
_rule(r"(?<=\d)\s*\+\s*(?=\d)", "加", "+ 读作加")

# 排版残留：读出来就是噪音
_CLEAN = [
    (re.compile(r"^[ \t]*[-*+•]\s+", re.M), "", "去列表符号"),
    (re.compile(r"^#{1,6}\s*", re.M), "", "去标题井号"),
    (re.compile(r"\*\*(.+?)\*\*"), r"\1", "去加粗标记"),
    (re.compile(r"(?<!\*)\*(?!\*)(.+?)(?<!\*)\*(?!\*)"), r"\1", "去斜体标记"),
    (re.compile(r"`([^`]+)`"), r"\1", "去代码反引号"),
    (re.compile(r"\[([^\]]+)\]\([^)]+\)"), r"\1", "链接只留文字"),
    (re.compile(r"[ \t]{2,}"), " ", "合并多余空格"),
    (re.compile(r"\n{3,}"), "\n\n", "合并多余空行"),
    (re.compile(r"\.{3,}|。{3,}"), "……", "省略号统一"),
]

_FULL = {ord(c): ord(c) - 0xFEE0 for c in
         "０１２３４５６７８９ＡＢＣＤＥＦＧＨＩＪＫＬＭＮＯＰＱＲＳＴＵＶＷＸＹＺ"
         "ａｂｃｄｅｆｇｈｉｊｋｌｍｎｏｐｑｒｓｔｕｖｗｘｙｚ％"}


def normalize(text, do_numbers=True, do_clean=True):
    """返回 (新文本, changes)。changes 是 [{rule, before, after}]，给用户过目用。"""
    changes = []
    out = (text or "").translate(_FULL)
    if out != (text or ""):
        changes.append({"rule": "全角转半角", "before": "", "after": ""})

    if do_clean:
        for rx, repl, note in _CLEAN:
            new = rx.sub(repl, out)
            if new != out:
                changes.append({"rule": note, "before": "", "after": ""})
                out = new

    if do_numbers:
        for rx, repl, note in _RULES:
            hits = []

            def _sub(m):
                r = repl(m) if callable(repl) else repl
                hits.append((m.group(0), r))
                return r

            new = rx.sub(_sub, out)
            if hits:
                for before, after in hits[:20]:
                    changes.append({"rule": note, "before": before, "after": after})
                out = new
    return out.strip(), changes


if __name__ == "__main__":
    import sys
    src = sys.stdin.read() if not sys.argv[1:] else " ".join(sys.argv[1:])
    t, ch = normalize(src)
    print(t)
    for c in ch:
        if c["before"]:
            print("  %s: %s -> %s" % (c["rule"], c["before"], c["after"]), file=sys.stderr)
