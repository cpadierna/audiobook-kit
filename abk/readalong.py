"""Line up the audio with the EPUB text, for the read-along view.

Every Whisper transcript is a short piece of the book heard at a known time. Finding
each piece in the EPUB gives an *anchor*: (seconds into the audio, position in the text).
Between anchors we interpolate linearly; narrators keep a steady pace over a few minutes,
so paragraph-level highlighting stays right.

Positions are counted in *normalised* characters (lowercase letters/digits/apostrophes and
single spaces, the same as detect.norm), so punctuation and formatting differences between
what's spoken and what's printed don't matter.
"""
from __future__ import annotations

import bisect
import json
import os

from rapidfuzz import fuzz

from .detect import norm
from .epub import read_epub_paragraphs

MIN_SCORE = 80          # how well a transcript must match the text to become an anchor
GAP = 120.0             # Smart mode adds clips so anchors are at most this many seconds apart


class Text:
    def __init__(self, paragraphs: list[str]):
        self.paragraphs = paragraphs
        normed = [norm(p) for p in paragraphs]
        self.para_off: list[int] = []
        pos = 0
        for n in normed:
            self.para_off.append(pos)
            pos += len(n) + 1
        self.flat = " ".join(normed)
        self.total = len(self.flat)

    def para_at(self, off: float) -> int:
        return max(0, bisect.bisect_right(self.para_off, off) - 1)


def locate(text: Text, transcript: str, lo: int, hi: int) -> tuple[int, float] | None:
    """Where in text.flat[lo:hi] does this transcript best match? (offset, score)"""
    q = norm(transcript)
    if len(q) < 25:
        return None
    q = q[:160]
    lo, hi = max(0, lo), min(text.total, hi)
    if hi - lo < len(q):
        return None
    al = fuzz.partial_ratio_alignment(q, text.flat[lo:hi])
    if al is None or al.score < MIN_SCORE:
        return None
    return lo + al.dest_start, al.score


def build_anchors(text: Text, clips: list[tuple[float, str]], duration: float) -> list[tuple[float, int]]:
    """clips = [(time, transcript)], any order. Returns monotonic [(time, offset)]."""
    clips = sorted((t, s) for t, s in clips if s and s.strip())
    rate = text.total / max(1.0, duration)                   # rough chars per second
    found: list[tuple[float, int, float]] = []
    for t, s in clips:
        if found:
            t0, o0, _ = found[-1]
            guess = o0 + (t - t0) * rate
            span = max(30_000, (t - t0) * rate * 0.6)
        else:
            guess, span = t * rate, max(60_000, 0.15 * text.total)
        hit = locate(text, s, int(guess - span), int(guess + span))
        if hit is None and not found:
            hit = locate(text, s, 0, text.total)             # first anchor: look everywhere
        if hit:
            found.append((t, hit[0], hit[1]))
            if len(found) >= 3:                              # refine pace from real anchors
                (ta, oa, _), (tb, ob, _) = found[0], found[-1]
                if tb > ta and ob > oa:
                    rate = (ob - oa) / (tb - ta)
    return _monotonic(found)


def _monotonic(found: list[tuple[float, int, float]]) -> list[tuple[float, int]]:
    """Longest run of anchors where text position only moves forward (drops stray matches)."""
    n = len(found)
    if not n:
        return []
    best = [1] * n
    prev = [-1] * n
    for i in range(n):
        for j in range(max(0, i - 40), i):
            if found[j][1] < found[i][1] and found[j][0] < found[i][0] and best[j] + 1 > best[i]:
                best[i], prev[i] = best[j] + 1, j
    i = max(range(n), key=lambda k: best[k])
    chain = []
    while i != -1:
        chain.append((round(found[i][0], 2), found[i][1]))
        i = prev[i]
    return chain[::-1]


def gaps_to_fill(times: list[float], duration: float, gap: float = GAP) -> list[float]:
    """Extra clip times so no two clips are more than `gap` seconds apart."""
    ts = sorted(set([0.0] + [t for t in times if 0 <= t <= duration] + [duration]))
    extra = []
    for a, b in zip(ts, ts[1:]):
        n = int((b - a) // gap)
        extra += [a + (b - a) * k / (n + 1) for k in range(1, n + 1)]
    return [round(x, 2) for x in extra if x < duration - 20]


def build(epub: str, clips: list[tuple[float, str]], duration: float) -> dict:
    text = Text(read_epub_paragraphs(epub).paragraphs)
    anchors = build_anchors(text, clips, duration)
    return {"version": 1, "paragraphs": text.paragraphs, "para_off": text.para_off,
            "total": text.total, "duration": duration, "anchors": anchors}


def time_to_offset(anchors: list, t: float, total: int, duration: float) -> float:
    """Same maths as the reader page uses (kept here for tests)."""
    if not anchors:
        return total * t / max(1.0, duration)
    ts = [a[0] for a in anchors]
    i = bisect.bisect_right(ts, t)
    if i == 0:
        (t1, o1) = anchors[0]
        return max(0.0, o1 - (t1 - t) * (o1 / max(1.0, t1)))
    if i == len(anchors):
        (t0, o0) = anchors[-1]
        return min(total, o0 + (t - t0) * (total - o0) / max(1.0, duration - t0))
    (t0, o0), (t1, o1) = anchors[i - 1], anchors[i]
    return o0 + (o1 - o0) * (t - t0) / max(1e-6, t1 - t0)


def save(data: dict, path: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.replace(tmp, path)
