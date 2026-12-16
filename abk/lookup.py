"""Chapter times from Audible's data (via Audnexus), fitted to *your* copy of the audio.

1. search()   Audible's catalog by title/author -> candidates with ASIN, narrator, length.
2. chapters() Audnexus /books/{ASIN}/chapters -> Audible's chapter start times.
3. fit()      Your file may not be byte-identical to Audible's: a "This is Audible" intro
              might be missing, or it's a different recording entirely. So we slide
              Audible's chapter list along your audio (±3 minutes, 0.1 s steps) and keep
              the offset where the most chapter starts land on a real pause. If few do,
              it's probably a different edition, and we say so instead of guessing.

Only this module uses the network, and only when you pick Online lookup.
"""
from __future__ import annotations

import bisect
import json
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from .audio import Pause

AUDIBLE = {"us": "api.audible.com", "uk": "api.audible.co.uk", "ca": "api.audible.ca",
           "au": "api.audible.com.au", "de": "api.audible.de", "fr": "api.audible.fr",
           "it": "api.audible.it", "es": "api.audible.es", "jp": "api.audible.co.jp",
           "in": "api.audible.in"}
HEADERS = {"User-Agent": "Audible/3.50.0 (iPhone; iOS 16.0)", "Accept": "application/json"}
TIMEOUT = 15


class LookupError_(RuntimeError):
    """Shown to the user as-is."""


def _ssl_context():
    """Use certifi's certificates when available: the Python bundled in the downloadable
    app can't always find macOS's own, and HTTPS would fail without them."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers=HEADERS)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT, context=_ssl_context()) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise LookupError_("Audible has no chapter data for that book.") from e
        raise LookupError_(f"The lookup service answered with an error ({e.code}). Try again later.") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise LookupError_("Couldn't reach the lookup service. Check your internet connection.") from e


@dataclass
class Match:
    asin: str
    title: str
    authors: str
    narrators: str
    runtime_min: int | None
    release_date: str
    image: str | None

    def to_dict(self):
        return self.__dict__.copy()


def search(title: str, author: str = "", region: str = "us", limit: int = 10) -> list[Match]:
    q = {"title": title, "num_results": str(limit), "products_sort_by": "Relevance",
         "response_groups": "contributors,product_attrs,product_desc,media"}
    if author:
        q["author"] = author
    data = _get(f"https://{AUDIBLE[region]}/1.0/catalog/products?" + urllib.parse.urlencode(q))
    out = []
    for p in data.get("products", []):
        imgs = p.get("product_images") or {}
        out.append(Match(
            asin=p.get("asin", ""),
            title=p.get("title", "") + (f": {p['subtitle']}" if p.get("subtitle") else ""),
            authors=", ".join(a.get("name", "") for a in p.get("authors") or []),
            narrators=", ".join(n.get("name", "") for n in p.get("narrators") or []),
            runtime_min=p.get("runtime_length_min"),
            release_date=p.get("release_date") or p.get("issue_date") or "",
            image=next(iter(imgs.values()), None),
        ))
    return [m for m in out if m.asin]


@dataclass
class AudibleChapters:
    asin: str
    chapters: list[tuple[float, str]]   # (start seconds, title)
    runtime: float                      # seconds
    intro: float                        # "This is Audible" lengths, seconds
    outro: float
    accurate: bool


def chapters(asin: str, region: str = "us") -> AudibleChapters:
    d = _get(f"https://api.audnex.us/books/{urllib.parse.quote(asin)}/chapters?region={region}")
    chs = [(c["startOffsetMs"] / 1000.0, c.get("title") or f"Chapter {i + 1}")
           for i, c in enumerate(d.get("chapters") or []) if "startOffsetMs" in c]
    if not chs:
        raise LookupError_("Audible has no chapter list for that book.")
    return AudibleChapters(asin, chs, d.get("runtimeLengthMs", 0) / 1000.0,
                           d.get("brandIntroDurationMs", 0) / 1000.0,
                           d.get("brandOutroDurationMs", 0) / 1000.0, bool(d.get("isAccurate", True)))


# ---------- fitting to your audio -------------------------------------------------

@dataclass
class Fit:
    offset: float          # add to Audible times to get times in your file
    hits: int              # chapter starts (after the first) that land on a pause
    total: int
    starts: list[float]    # fitted + snapped start times
    on_pause: list[bool]

    @property
    def rate(self) -> float:
        return self.hits / self.total if self.total else 1.0


def _dist_to_pause(t: float, ends: list[float], starts: list[float]) -> tuple[float, int]:
    """Distance from t to the nearest silence interval (0 if inside one), and its index."""
    i = bisect.bisect_left(ends, t)
    best, best_j = float("inf"), -1
    for j in (i - 1, i):
        if 0 <= j < len(ends):
            d = 0.0 if starts[j] <= t <= ends[j] else min(abs(t - starts[j]), abs(t - ends[j]))
            if d < best:
                best, best_j = d, j
    return best, best_j


def fit(audible: list[tuple[float, str]], pauses: list[Pause], duration: float,
        window: float = 180.0, step: float = 0.1, tol: float = 1.5) -> Fit:
    ps = sorted(pauses, key=lambda p: p.end)
    ends, begins = [p.end for p in ps], [p.start for p in ps]
    times = [t for t, _ in audible]
    inner = [t for t in times if t > 1.0]            # the first chapter at 0 says nothing

    def score(off: float) -> float:
        s = 0.0
        for t in inner:
            d, _ = _dist_to_pause(t + off, ends, begins)
            if d <= tol:
                s += 1.0 - 0.3 * d / tol             # closer is a little better (tie-break)
        return s

    n = int(window / step)
    best_off, best = 0.0, -1.0
    for k in range(-n, n + 1):
        off = k * step
        s = score(off)
        if s > best or (s == best and abs(off) < abs(best_off)):
            best, best_off = s, off

    starts, on = [], []
    for t in times:
        tt = t + best_off
        d, j = _dist_to_pause(tt, ends, begins) if t > 1.0 else (float("inf"), -1)
        if d <= tol:
            starts.append(max(0.0, ends[j] - 0.25))   # start just before speech resumes
            on.append(True)
        else:
            starts.append(min(max(0.0, tt), max(0.0, duration - 1)))
            on.append(t <= 1.0)
    hits = sum(o for t, o in zip(times, on) if t > 1.0)
    return Fit(round(best_off, 2), hits, len(inner), starts, on)
