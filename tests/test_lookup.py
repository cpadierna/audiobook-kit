"""Audible lookup: response parsing (mocked network) and fitting chapter times to pauses."""
import json
import random

import pytest

from abk import lookup
from abk.audio import Pause


def _pauses_at(times, seed=1):
    """Silences ending at each chapter start, plus lots of ordinary mid-chapter pauses."""
    rnd = random.Random(seed)
    ps = [Pause(t, rnd.uniform(2.5, 4.5)) for t in times]
    ps += [Pause(rnd.uniform(0, max(times) + 600), rnd.uniform(1.0, 2.5)) for _ in range(300)]
    return ps


AUDIBLE = [(0.0, "Opening Credits"), (35.2, "Chapter 1"), (1810.0, "Chapter 2"), (3933.4, "Chapter 3"),
           (5200.9, "Chapter 4"), (7011.0, "Chapter 5"), (8890.5, "Chapter 6"), (10044.2, "End Credits")]


def test_fit_finds_offset():
    # Your copy lacks Audible's 2.3 s "This is Audible" intro: everything is 2.3 s earlier.
    real = [max(0.0, t - 2.3) for t, _ in AUDIBLE]
    f = lookup.fit(AUDIBLE, _pauses_at(real[1:]), duration=10100)
    assert abs(f.offset + 2.3) < 0.15
    assert f.hits == f.total == 7
    assert all(abs(a - (b - 0.25)) < 0.01 for a, b in zip(f.starts[1:], real[1:]))  # snapped to speech


def test_fit_rejects_different_recording():
    other = [0, 900, 2500, 4100, 6900, 8000, 9500]            # someone else's chapter times
    f = lookup.fit(AUDIBLE, [Pause(t + 1, 3.0) for t in other] +
                   [Pause(t, 1.2) for t in range(50, 10000, 700)], duration=10100)
    assert f.rate < 0.6


def test_search_and_chapters_parsing(monkeypatch):
    def fake_get(url):
        if "catalog/products" in url:
            assert "title=Beloved" in url and "author=Toni+Morrison" in url
            return {"products": [
                {"asin": "B000", "title": "Beloved", "authors": [{"name": "Toni Morrison"}],
                 "narrators": [{"name": "Toni Morrison"}], "runtime_length_min": 723,
                 "release_date": "2006-05-16", "product_images": {"500": "https://x/img.jpg"}},
                {"title": "no asin, skipped"}]}
        assert url.startswith("https://api.audnex.us/books/B000/chapters")
        return {"asin": "B000", "brandIntroDurationMs": 2300, "brandOutroDurationMs": 4100,
                "runtimeLengthMs": 43424000, "isAccurate": True,
                "chapters": [{"title": "Opening Credits", "startOffsetMs": 0, "lengthMs": 41000},
                             {"title": "Chapter 1", "startOffsetMs": 41000, "lengthMs": 3000000}]}
    monkeypatch.setattr(lookup, "_get", fake_get)
    ms = lookup.search("Beloved", "Toni Morrison")
    assert [m.asin for m in ms] == ["B000"] and ms[0].narrators == "Toni Morrison" and ms[0].runtime_min == 723
    ac = lookup.chapters("B000")
    assert ac.chapters == [(0.0, "Opening Credits"), (41.0, "Chapter 1")] and ac.intro == 2.3


def test_network_errors_are_friendly(monkeypatch):
    import urllib.error

    def boom(*a, **k):
        raise urllib.error.URLError("no route")
    monkeypatch.setattr(lookup.urllib.request, "urlopen", boom)
    with pytest.raises(lookup.LookupError_, match="internet"):
        lookup.search("x")
