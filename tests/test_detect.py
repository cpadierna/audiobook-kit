"""Tests for EPUB parsing + alignment, using a tiny made-up book."""
import zipfile

from abk.detect import Candidate, align, detect_with_epub, heading_score, similarity
from abk.epub import read_epub

CH = {
    "c1": "The lighthouse keeper counted the gulls every morning before the fog rolled in "
          "over the harbor and the bells began their slow complaint across the water.",
    "c2": "Nobody in the village remembered when the ferry had stopped running, only that "
          "the timetable was still nailed to the post office door, yellow and curling.",
    "c3": "Marta found the letter folded inside a hymnal, its ink gone brown, addressed to "
          "a sister she had never been told she had and dated the winter of the flood.",
    "c4": "By spring the harbor had frozen and thawed twice, and the keeper stopped counting "
          "anything at all except the days until the supply boat would come again.",
}
FILLER = " It was an ordinary day in every way that mattered to anyone watching." * 6


def make_epub(path):
    def page(body):
        return ("<?xml version='1.0' encoding='utf-8'?><html xmlns='http://www.w3.org/1999/xhtml'>"
                f"<head><title>x</title></head><body>{body}</body></html>")
    files = {
        "OEBPS/cover.xhtml": page("<p>Cover</p>"),
        "OEBPS/part1.xhtml": page("<h1>Part One</h1>"),
        # two chapters in one file, reached by #anchors
        "OEBPS/ch12.xhtml": page(f"<h2 id='c1'>1</h2><p>{CH['c1']}{FILLER}</p>"
                                 f"<h2 id='c2'>2</h2><p>{CH['c2']}{FILLER}</p>"),
        "OEBPS/ch3.xhtml": page(f"<h2>Chapter 3</h2><p>{CH['c3']}{FILLER}</p>"),
        "OEBPS/part2.xhtml": page("<h1>Part Two</h1>"),
        "OEBPS/ch4.xhtml": page(f"<h2>Chapter 4</h2><p>{CH['c4']}{FILLER}</p>"),
        "OEBPS/about.xhtml": page("<h1>About the Author</h1><p>" + "Bio. " * 80 + "</p>"),
    }
    nav = page("<nav epub:type='toc' xmlns:epub='http://www.idpf.org/2007/ops'><ol>"
               "<li><a href='cover.xhtml'>Cover</a></li>"
               "<li><a href='part1.xhtml'>Part One</a><ol>"
               "<li><a href='ch12.xhtml#c1'>1</a></li><li><a href='ch12.xhtml#c2'>2</a></li>"
               "<li><a href='ch3.xhtml'>Chapter 3</a></li></ol></li>"
               "<li><a href='part2.xhtml'>Part Two</a><ol><li><a href='ch4.xhtml'>Chapter 4</a></li></ol></li>"
               "<li><a href='about.xhtml'>About the Author</a></li></ol></nav>")
    names = ["cover", "part1", "ch12", "ch3", "part2", "ch4", "about"]
    opf = ("<?xml version='1.0'?><package xmlns='http://www.idpf.org/2007/opf' version='3.0'>"
           "<manifest><item id='nav' href='nav.xhtml' media-type='application/xhtml+xml' properties='nav'/>"
           + "".join(f"<item id='{n}' href='{n}.xhtml' media-type='application/xhtml+xml'/>" for n in names)
           + "</manifest><spine>" + "".join(f"<itemref idref='{n}'/>" for n in names) + "</spine></package>")
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml",
                   "<?xml version='1.0'?><container xmlns='urn:oasis:names:tc:opendocument:xmlns:container' "
                   "version='1.0'><rootfiles><rootfile full-path='OEBPS/content.opf' "
                   "media-type='application/oebps-package+xml'/></rootfiles></container>")
        z.writestr("OEBPS/content.opf", opf)
        z.writestr("OEBPS/nav.xhtml", nav)
        for k, v in files.items():
            z.writestr(k, v)


def garble(s):
    # What Whisper might plausibly get wrong
    return s.replace("lighthouse", "light house").replace("gulls", "gold").replace("Marta", "Martha")


def test_read_epub(tmp_path):
    p = tmp_path / "book.epub"
    make_epub(p)
    chs = read_epub(str(p))
    assert [c.title for c in chs] == ["Part One: 1", "2", "Chapter 3", "Part Two: Chapter 4"]
    assert chs[0].opening.startswith("The lighthouse keeper counted")
    assert chs[2].opening.startswith("Marta found the letter")   # heading stripped


def _cands():
    return [
        Candidate(0.0, 0.0, "This is an audiobook production. Read by the author."),
        Candidate(41.0, 1.6, "Part one. One. " + garble(CH["c1"])[:110]),
        Candidate(600.0, 2.4, "she turned away from the window and said nothing for a while"),   # decoy
        Candidate(1300.0, 3.8, garble(CH["c2"])[:120]),
        Candidate(2000.0, 2.2, "the gulls again, always the gulls, and the bells"),               # decoy
        # chapter 3 has no pause here -> must be found by the second-pass search
        Candidate(3950.0, 3.0, "Part two. " + CH["c4"][:100]),       # heading said first...
        Candidate(3954.0, 3.5, CH["c4"][:120]),                      # ...then the first line
    ]


def test_alignment_and_search(tmp_path):
    p = tmp_path / "book.epub"
    make_epub(p)
    chs = read_epub(str(p))
    m = align(chs, _cands())
    assert m == {0: 1, 1: 3, 3: 6}

    searched = []

    def search(lo, hi):
        searched.append((lo, hi))
        return [Candidate(2600.0, 0.9, "Chapter three. " + garble(CH["c3"])[:110]),
                Candidate(2700.0, 0.8, "and then the boat was gone")]

    out = detect_with_epub(chs, _cands(), duration=5000.0, search=search)
    starts = {c.title: round(c.start) for c in out}
    assert starts == {"Part One: 1": 41, "2": 1300, "Chapter 3": 2600, "Part Two: Chapter 4": 3950}
    assert searched and searched[0][0] < 2600 < searched[0][1]
    assert {c.title: c.method for c in out}["Chapter 3"] == "epub-search"


def test_helpers():
    assert heading_score("Chapter Seven. The rain") == 1.0
    assert heading_score("Seven. The rain fell") == 0.5
    assert heading_score("The rain fell") == 0.0
    assert similarity("124 was spiteful. Full of a baby's venom.",
                      "Part one. One. 124 was spiteful, full of a baby's venom. The women") > 0.9
