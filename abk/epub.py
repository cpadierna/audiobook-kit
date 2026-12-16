"""Pull each chapter's title and opening words out of an EPUB.

An EPUB is a zip of XHTML files plus two index files:
  * the OPF "spine"  -- the reading order of the XHTML files
  * the table of contents (EPUB3 nav.xhtml, or EPUB2 toc.ncx) -- chapter titles,
    each pointing at a file, sometimes at an #anchor inside it

We flatten the spine into one long string, note where every TOC entry lands in it,
and slice the text between consecutive entries. The first ~40 words of each slice
are what the narrator should be saying right after that chapter's pause.
"""
from __future__ import annotations

import posixpath
import re
import zipfile
from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import unquote
from xml.etree import ElementTree as ET

# Entries that are almost never narrated. Anything else unmatched is just skipped
# by the aligner, so this list only needs the obvious ones.
FRONT_BACK_MATTER = re.compile(
    r"^(cover|title( page)?|copyright|contents|table of contents|dedication|"
    r"also by|books by|other books|about the (author|publisher)|praise for|"
    r"reading group guide|newsletter|sign up)", re.I)

BLOCK_TAGS = {"p", "div", "br", "h1", "h2", "h3", "h4", "h5", "h6", "li", "section",
              "blockquote", "tr"}


@dataclass
class EpubChapter:
    title: str
    opening: str   # first ~40 words of body text
    length: int    # characters of text in the chapter (rough size, used for sanity checks)
    part: str = "" # e.g. "One" when this chapter follows a "Part One" title page
    own_title: str = ""  # the TOC title without any folded-in part/book titles


class _TextAndAnchors(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.size = 0
        self.anchors: dict[str, int] = {}
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("head", "script", "style"):
            self._skip += 1
        for k, v in attrs:
            if k in ("id", "name") and v:
                self.anchors.setdefault(v, self.size)
        if tag in BLOCK_TAGS:
            self._add("\n")

    def handle_endtag(self, tag):
        if tag in ("head", "script", "style"):
            self._skip = max(0, self._skip - 1)
        elif tag in BLOCK_TAGS:
            self._add("\n")

    def handle_data(self, data):
        if not self._skip:
            self._add(data)

    def _add(self, s):
        self.parts.append(s)
        self.size += len(s)


def _ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _toc_entries(z: zipfile.ZipFile, opf_path: str, opf: ET.Element) -> list[tuple[str, str]]:
    """Return [(title, 'path/in/zip.xhtml#frag')] in TOC order."""
    base = posixpath.dirname(opf_path)
    manifest = {}
    for item in opf.iter():
        if _ns(item.tag) == "item":
            manifest[item.get("id")] = (posixpath.normpath(posixpath.join(base, unquote(item.get("href")))),
                                        item.get("properties", ""), item.get("media-type", ""))

    def resolve(rel_to: str, href: str) -> str:
        path, _, frag = href.partition("#")
        full = posixpath.normpath(posixpath.join(posixpath.dirname(rel_to), unquote(path)))
        return f"{full}#{frag}" if frag else full

    # EPUB3 nav document
    nav = next((p for p, props, _ in manifest.values() if "nav" in props.split()), None)
    if nav:
        root = ET.fromstring(z.read(nav))
        for el in root.iter():
            if _ns(el.tag) == "nav" and "toc" in " ".join(v for k, v in el.attrib.items() if k.endswith("type")):
                out = []
                for a in el.iter():
                    if _ns(a.tag) == "a" and a.get("href"):
                        out.append((" ".join("".join(a.itertext()).split()), resolve(nav, a.get("href"))))
                if out:
                    return out
    # EPUB2 NCX
    ncx = next((p for p, _, mt in manifest.values() if mt == "application/x-dtbncx+xml"), None)
    if ncx:
        root = ET.fromstring(z.read(ncx))
        out = []
        for np_ in root.iter():
            if _ns(np_.tag) == "navPoint":
                label = next((" ".join("".join(t.itertext()).split()) for t in np_.iter() if _ns(t.tag) == "text"), "")
                src = next((c.get("src") for c in np_ if _ns(c.tag) == "content"), None)
                if src:
                    out.append((label, resolve(ncx, src)))
        return out
    return []


def _flatten(path: str) -> tuple[str, list[tuple[int, str]]]:
    """The whole book as one string (block elements -> newlines), and the TOC entries
    as (offset in that string, title) in TOC order."""
    with zipfile.ZipFile(path) as z:
        container = ET.fromstring(z.read("META-INF/container.xml"))
        opf_path = next(el.get("full-path") for el in container.iter() if _ns(el.tag) == "rootfile")
        opf = ET.fromstring(z.read(opf_path))
        base = posixpath.dirname(opf_path)
        id_to_href = {it.get("id"): posixpath.normpath(posixpath.join(base, unquote(it.get("href"))))
                      for it in opf.iter() if _ns(it.tag) == "item"}
        spine = [id_to_href[i.get("idref")] for i in opf.iter() if _ns(i.tag) == "itemref"]

        # One long string for the whole book, remembering where each file/anchor starts.
        text_parts, offsets, size = [], {}, 0
        for doc in spine:
            p = _TextAndAnchors()
            p.feed(z.read(doc).decode("utf-8", "replace"))
            offsets[doc] = size
            for frag, pos in p.anchors.items():
                offsets[f"{doc}#{frag}"] = size + pos
            chunk = "".join(p.parts) + "\n"
            text_parts.append(chunk)
            size += len(chunk)
        full = "".join(text_parts)

        entries = []
        for title, target in _toc_entries(z, opf_path, opf):
            pos = offsets.get(target, offsets.get(target.split("#")[0]))
            if pos is not None:
                entries.append((pos, title))
    return full, entries


def read_epub(path: str, words: int = 40) -> list[EpubChapter]:
    full, entries = _flatten(path)

    # Keep TOC order but drop duplicates pointing at the same spot (e.g. "Part One"
    # and "1" both pointing at the same heading -> merge their titles).
    merged: list[list] = []
    for pos, title in entries:
        if merged and merged[-1][0] == pos:
            merged[-1][1] += f": {title}"
        else:
            merged.append([pos, title])
    merged.sort(key=lambda e: e[0])

    chapters = []
    for i, (pos, title) in enumerate(merged):
        if FRONT_BACK_MATTER.match(title):
            continue   # checked first, so "Cover" never gets folded into chapter 1's title
        end = merged[i + 1][0] if i + 1 < len(merged) else len(full)
        body = " ".join(full[pos:end].split())
        # The slice usually starts with the heading itself ("Chapter 1", "Part One") -- skip it.
        for piece in reversed(re.split(r":\s*", title)):
            if piece and body.lower().startswith(piece.lower()):
                body = body[len(piece):].lstrip(" .:-")
        if len(body) < 200 and i + 1 < len(merged):
            # A part-title page with no real text: fold its title into the next chapter.
            merged[i + 1][1] = f"{title}: {merged[i + 1][1]}"
            continue
        pieces = [x for x in re.split(r":\s*", title) if x]
        part = pieces[-2] if len(pieces) >= 2 else ""
        chapters.append(EpubChapter(title, " ".join(body.split()[:words]), len(body),
                                    part, pieces[-1] if pieces else title))
    return chapters


@dataclass
class EpubText:
    """The book as paragraphs, for the read-along view."""
    paragraphs: list[str]


def read_epub_paragraphs(path: str) -> EpubText:
    full, entries = _flatten(path)
    # Start at the first real chapter, so the reader doesn't open on the copyright page.
    starts = sorted(pos for pos, title in entries if not FRONT_BACK_MATTER.match(title))
    begin = starts[0] if starts else 0
    paras = [" ".join(line.split()) for line in full[begin:].split("\n")]
    return EpubText([p for p in paras if p])
