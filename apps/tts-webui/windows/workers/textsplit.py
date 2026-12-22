# Text -> generation chunks. Stdlib only, no numpy: imported by the workers on
# the Windows box AND by the Mac side server.py, so both sides split scripts
# exactly the same way. Deployed with the workers (deploy.sh copies workers/*.py).
import re

# Sentence enders and secondary (clause) separators used by the splitter.
_END = "。！？!?…\n"
_SUB = "，,、；;：:"


def _hard_wrap(s, max_chars):
    return [s[i:i + max_chars] for i in range(0, len(s), max_chars)]


def _atoms(text, max_chars):
    """text -> list of pieces, each <= max_chars, split at the most natural
    boundary available (sentence end > clause separator > hard cut)."""
    sents, cur = [], ""
    for ch in text:
        cur += ch
        if ch in _END:
            if cur.strip():
                sents.append(cur.strip())
            cur = ""
    if cur.strip():
        sents.append(cur.strip())

    atoms = []
    for s in sents:
        if len(s) <= max_chars:
            atoms.append(s)
            continue
        buf, parts = "", []
        for ch in s:
            buf += ch
            # only break at a clause separator once the piece is big enough,
            # otherwise a comma-heavy sentence explodes into fragments
            if ch in _SUB and len(buf) >= max_chars * 0.5:
                parts.append(buf)
                buf = ""
        if buf:
            parts.append(buf)
        for p in parts:
            atoms.extend(_hard_wrap(p, max_chars) if len(p) > max_chars else [p])
    return atoms


def split_sentences(text, max_chars=80):
    """Split into generation chunks of at most max_chars, packing short
    sentences together.

    Naive per-period splitting is what we used to do and it hurt twice: a
    stream of 2-char lines ("Yes." "Right.") each paid a full inference's
    fixed cost and gave the model almost no context, while a 200-char
    comma-only sentence still went in whole. Now every chunk sits in a sane
    window regardless of how the author punctuates."""
    max_chars = max(8, int(max_chars or 80))
    out = []
    for a in _atoms(text, max_chars):
        if out and len(out[-1]) + len(a) <= max_chars:
            out[-1] += a
        else:
            out.append(a)
    # A tiny tail ("The end.") is worse as its own inference than as a slight
    # overflow on the previous chunk -- glue it back on.
    if len(out) > 1 and len(out[-1]) < max_chars * 0.25 \
            and len(out[-2]) + len(out[-1]) <= max_chars * 1.3:
        # pop() first, then append: `out[-2] += out.pop()` would resolve the
        # negative index AFTER the list shrank and clobber the wrong chunk.
        tail = out.pop()
        out[-1] += tail
    return [s.strip() for s in out if s.strip()]
