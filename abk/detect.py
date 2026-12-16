"""Turn pauses + short transcripts into chapter start times.

The idea, in the order we trust it:

1. EPUB alignment (best). Every chapter's opening words come from the ebook. We
   score every (chapter, pause) pair by how well the transcript after that pause
   matches the chapter's opening, then pick the best *in-order* assignment with a
   small dynamic program (chapters can't swap order, and any chapter or pause may
   go unmatched). Chapters still unmatched get a second, finer search near where
   their share of the book's text says they should be.

2. Spoken headings. Lots of narrators say "Chapter Seven." If several pauses are
   followed by that, those pauses are the chapters.

3. Pause length (weakest). Narrators/editors usually leave longer gaps between
   chapters than between paragraphs. We split pause lengths into "short" and
   "long" groups (Otsu's method on log-duration) and call the long ones chapters.
   CD-era recordings also have long gaps at old disc changes, so these get
   marked low-confidence for you to check.
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass, field, asdict
from typing import Callable, Optional

from rapidfuzz import fuzz

from .audio import Pause
from .epub import EpubChapter

CLIP_SECONDS = 15.0
LEAD_IN = 0.25          # start a chapter a hair before the first word
MATCH_THRESHOLD = 0.60  # minimum fuzzy similarity to call an EPUB match


@dataclass
class Candidate:
    time: float               # where speech resumes
    pause: float              # silence length before it
    text: str = ""            # transcript of the first ~15 s


@dataclass
class Chapter:
    start: float
    title: str
    confidence: str           # high / medium / low
    method: str               # epub / epub-search / heading / pause / existing
    evidence: str = ""        # transcript snippet, so you can eyeball it
    score: float = 0.0

    def to_dict(self):
        return asdict(self)


# ---------- text helpers ----------------------------------------------------------

def norm(s: str) -> str:
    s = s.lower().replace("’", "'")
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    return " ".join(s.split())


def similarity(opening: str, transcript: str) -> float:
    """0..1. partial_ratio finds the best-matching window, so extra words at the start
    of the transcript (a spoken 'Chapter 3', 'Part Two') don't hurt."""
    a, b = norm(opening)[:160], norm(transcript)
    if not a or not b:
        return 0.0
    return fuzz.partial_ratio(a, b) / 100.0


NUMBER_WORDS = ("one two three four five six seven eight nine ten eleven twelve thirteen "
                "fourteen fifteen sixteen seventeen eighteen nineteen twenty thirty forty "
                "fifty sixty seventy eighty ninety hundred").split()
HEADING_RE = re.compile(r"^\W*(chapter|part|book|prologue|epilogue|interlude|afterword|"
                        r"foreword|introduction)\b", re.I)
BARE_NUMBER_RE = re.compile(r"^\W*(\d+|" + "|".join(NUMBER_WORDS) + r")\b[\s\-]*\w*[.!]", re.I)


def heading_score(text: str) -> float:
    if HEADING_RE.match(text):
        return 1.0
    if BARE_NUMBER_RE.match(text):
        return 0.5
    return 0.0


def heading_title(text: str) -> str:
    first = re.split(r"(?<=[.!?])\s", text.strip(), maxsplit=1)[0]
    return first.strip(" .").title()[:60]


# ---------- 1. EPUB alignment -----------------------------------------------------

def align(chapters: list[EpubChapter], cands: list[Candidate]) -> dict[int, int]:
    """Weighted in-order alignment (like a diff). Returns {chapter index: candidate index}."""
    n, m = len(chapters), len(cands)
    sim = [[similarity(ch.opening, c.text) for c in cands] for ch in chapters]

    def gain(i, j):
        s = sim[i][j]
        if s < MATCH_THRESHOLD:
            return -math.inf
        return s + 0.05 * min(cands[j].pause, 4.0) / 4.0   # tiny tie-break: longer pause wins

    F = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            F[i][j] = max(F[i - 1][j], F[i][j - 1], F[i - 1][j - 1] + gain(i - 1, j - 1))
    out, i, j = {}, n, m
    while i and j:
        if F[i][j] == F[i - 1][j]:
            i -= 1
        elif F[i][j] == F[i][j - 1]:
            j -= 1
        else:
            out[i - 1] = j - 1
            i, j = i - 1, j - 1
    return out


def _back_up_to_spoken_heading(idx: int, opening: str, cands: list[Candidate], used: set[int]) -> int:
    """'Two. <pause> 124 was loud.' gives two pauses a few seconds apart, and both
    transcripts contain the opening line. Start at the earlier one only if all it says
    before the opening is a short heading ("Two.", "Part Two", "Chapter 3") -- not the
    last line of the previous chapter."""
    k = idx - 1
    if k < 0 or k in used or cands[idx].time - cands[k].time > CLIP_SECONDS - 3:
        return idx
    prev = norm(cands[k].text)
    al = fuzz.partial_ratio_alignment(norm(opening)[:80], prev)
    if al is None or al.score < 100 * (MATCH_THRESHOLD - 0.05):
        return idx
    before = prev[:al.dest_start].split()
    if 0 < len(before) <= 3 and (heading_score(" ".join(before) + ".") or
                                 all(w.isdigit() or w in NUMBER_WORDS for w in before)):
        return k
    return idx


def detect_with_epub(
    chapters: list[EpubChapter],
    cands: list[Candidate],
    duration: float,
    search: Optional[Callable[[float, float], list[Candidate]]] = None,
    expected: Optional[int] = None,
) -> list[Chapter]:
    match = align(chapters, cands)
    used = set(match.values())
    found: dict[int, Chapter] = {}
    for ci, ki in match.items():
        start_k = _back_up_to_spoken_heading(ki, chapters[ci].opening, cands, used)
        s = similarity(chapters[ci].opening, cands[ki].text)
        found[ci] = Chapter(max(0.0, cands[start_k].time - LEAD_IN), chapters[ci].title,
                            "high" if s >= 0.8 else "medium", "epub", cands[ki].text[:90], round(s, 2))

    # Second pass: chapters with no clear pause. Estimate where they should start from
    # their position in the text, between the matched neighbours, and search there.
    if search:
        total = sum(c.length for c in chapters)
        cum = [0]
        for c in chapters:
            cum.append(cum[-1] + c.length)
        for ci in range(len(chapters)):
            if ci in found:
                continue
            lo = max((k for k in found if k < ci), default=None)
            hi = min((k for k in found if k > ci), default=None)
            t_lo, c_lo = (found[lo].start, cum[lo]) if lo is not None else (0.0, 0)
            t_hi, c_hi = (found[hi].start, cum[hi]) if hi is not None else (duration, total)
            guess = t_lo + (t_hi - t_lo) * (cum[ci] - c_lo) / max(1, c_hi - c_lo)
            window = max(120.0, min(600.0, 0.25 * (t_hi - t_lo)))
            near = [c for c in search(max(t_lo + 1, guess - window), min(t_hi - 1, guess + window))]
            best = max(near, key=lambda c: similarity(chapters[ci].opening, c.text), default=None)
            if best:
                s = similarity(chapters[ci].opening, best.text)
                if s >= MATCH_THRESHOLD:
                    found[ci] = Chapter(max(0.0, best.time - LEAD_IN), chapters[ci].title,
                                        "medium" if s >= 0.75 else "low", "epub-search",
                                        best.text[:90], round(s, 2))

    out = sorted(found.values(), key=lambda c: c.start)
    out += hidden_chapters(out, cands, duration, expected)
    out.sort(key=lambda c: c.start)
    retitle(out, chapters)
    missing = [chapters[i].title for i in range(len(chapters)) if i not in found]
    for title in missing:
        out.append(Chapter(-1, title, "missing", "epub", "not found in audio"))
    return out


def _pct(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, max(0, int(round(q * (len(xs) - 1)))))]


def hidden_chapters(found: list[Chapter], cands: list[Candidate], duration: float,
                    expected: Optional[int] = None) -> list[Chapter]:
    """Some EPUBs leave chapters out of their table of contents (badly converted files
    often do). Those chapters end up inside a TOC entry that runs much longer than
    the others. Inside such entries, any pause about as long as the pauses at the
    chapters we *did* match is probably a chapter break too."""
    if len(found) < 4:
        return []
    by_time = {round(c.time, 1): c for c in cands}
    matched = [by_time[k].pause for k in (round(ch.start + LEAD_IN, 1) for ch in found)
               if k in by_time and by_time[k].pause >= 2.5]
    if len(matched) < 3:
        return []
    thr = _pct(matched, 0.2) - 0.05          # as long as most real chapter pauses
    disc_cut = 1.3 * _pct(matched, 0.8)      # much longer = old CD disc change
    starts = [c.start for c in found] + [duration]
    lengths = [b - a for a, b in zip(starts, starts[1:])]
    med = _pct(lengths, 0.5)
    pool = []
    for a, b, n in zip(starts, starts[1:], lengths):
        if n > 1.6 * med:
            pool += [c for c in cands if a + 20 < c.time < b - 20 and c.pause <= disc_cut]
    if expected:
        pool = sorted(pool, key=lambda c: -c.pause)[:max(0, expected - len(found))]
    else:
        pool = [c for c in pool if c.pause >= thr]
    return [Chapter(max(0.0, c.time - LEAD_IN), "", "check", "pause-in-epub",
                    f"[{c.pause:.1f}s pause, not in ebook TOC] {c.text[:60]}") for c in pool]


def retitle(out: list[Chapter], chapters: list[EpubChapter]) -> None:
    """Use the ebook's titles if they look like real titles; if they're just opening
    words ('NOT QUITE', 'RAINWATER'), number the chapters and keep the part names."""
    own = {c.title: (c.own_title or c.title, c.part) for c in chapters}
    real = sum(bool(re.search(r"\d|chapter|prologue|epilogue", t, re.I)) or not t.isupper()
               for t, _ in own.values())
    numbered = real < len(own) / 2
    part, n = "", 0
    for ch in out:
        own_title, new_part = own.get(ch.title, ("", ""))
        if new_part:
            part = new_part if re.match(r"(part|book)\b", new_part, re.I) else f"Part {new_part}"
            part = part.title()
        n += 1
        if numbered or not ch.title:
            base = f"Chapter {n}"
        else:
            base = own_title or ch.title
        ch.title = f"{part}: {base}" if part and new_part else base


# ---------- 2 & 3. No EPUB --------------------------------------------------------

def otsu_threshold(values: list[float]) -> float:
    """Best split of values into two groups (minimises within-group variance)."""
    xs = sorted(values)
    best, best_t = -1.0, xs[-1]
    for k in range(1, len(xs)):
        a, b = xs[:k], xs[k:]
        wa, wb = len(a) / len(xs), len(b) / len(xs)
        ma, mb = sum(a) / len(a), sum(b) / len(b)
        between = wa * wb * (ma - mb) ** 2
        if between > best:
            best, best_t = between, (xs[k - 1] + xs[k]) / 2
    return best_t


def detect_without_epub(cands: list[Candidate], expected: Optional[int] = None) -> list[Chapter]:
    # Spoken headings?
    heads = [c for c in cands if heading_score(c.text) >= 1.0]
    if len(heads) >= 3:
        return [Chapter(max(0.0, c.time - LEAD_IN), heading_title(c.text), "high", "heading",
                        c.text[:90]) for c in heads]

    # Pause length. Ignore the trailing silence at the very end of the file.
    end = max(c.time for c in cands)
    pool = []
    for c in sorted((c for c in cands if c.pause > 0 and c.time < end - 15), key=lambda c: c.time):
        # "Two. <pause> 124 was loud." is one break, not two: merge pauses a few seconds
        # apart. Start at the earlier one if it opens with a spoken heading ("Two.",
        # "Part Two"), otherwise at the longer pause.
        if pool and c.time - pool[-1].time < 12:
            prev = pool[-1]
            keep = prev if heading_score(prev.text) or prev.pause >= c.pause else c
            pool[-1] = Candidate(keep.time, max(prev.pause, c.pause), keep.text)
        else:
            pool.append(c)
    if not pool:
        return [Chapter(0.0, "Chapter 1", "low", "pause", "no long pauses found")]
    thr = math.exp(otsu_threshold([math.log(c.pause) for c in pool]))
    longest = max(c.pause for c in pool)
    # Old CD recordings leave the very longest gaps at disc changes, usually mid-chapter.
    disc_like = {id(c) for c in pool if longest > 1.4 * thr and c.pause > 0.85 * longest}
    if expected:
        # Prefer ordinary long pauses; only fall back to disc-like ones if we run short.
        ranked = sorted(pool, key=lambda c: (id(c) in disc_like, -c.pause))
        picked = ranked[: expected - 1]
    else:
        picked = [c for c in pool if c.pause >= thr]
    chapters = [Chapter(0.0, "Chapter 1", "medium", "pause", cands[0].text[:90])] if cands else []
    for n, c in enumerate(sorted(picked, key=lambda c: c.time), start=2):
        conf = "low" if id(c) in disc_like else "medium"
        if heading_score(c.text):
            conf = "high"
        chapters.append(Chapter(max(0.0, c.time - LEAD_IN), f"Chapter {n}", conf, "pause",
                                f"[{c.pause:.1f}s pause] {c.text[:80]}"))
    return chapters
