"""abk -- audiobook kit.

  abk chapters BOOK.m4b [--epub BOOK.epub]   find chapters -> BOOK.chapters.json
  abk write    BOOK.m4b [BOOK.chapters.json] write markers -> "BOOK (chapters).m4b"
  abk convert  FOLDER [--author ..]          MP3s -> "Title.m4b" (one chapter per file)

Transcripts are cached in BOOK.abk-cache.json, so re-running (say, with an EPUB
added) skips the slow part.
"""
from __future__ import annotations

import argparse
import json
import os
import sys

from . import audio


def hms(t: float) -> str:
    if t < 0:
        return "   --   "
    t = int(round(t))
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}"


def cmd_chapters(a):
    from .pipeline import Cache, detect_chapters
    info = audio.probe(a.book)
    print(f"{os.path.basename(a.book)}  {hms(info.duration)}", file=sys.stderr)
    if info.chapters and not a.force:
        print(f"Already has {len(info.chapters)} chapter markers (use --force to detect anyway):")
        for s, t in info.chapters:
            print(f"  {hms(s)}  {t}")
        return
    last = {"stage": None}

    def report(stage, frac=None, msg=""):
        if stage != last["stage"] and last["stage"]:
            print(file=sys.stderr)
        last["stage"] = stage
        pct = f" {100 * frac:4.0f}%" if frac is not None else ""
        print(f"\r  {stage}{pct} {msg}   ", end="", file=sys.stderr)

    result = detect_chapters(a.book, epub=a.epub, mode="fast" if a.fast else "smart",
                             expect=a.expect, model=a.model, backend=a.backend,
                             cache=Cache(os.path.splitext(a.book)[0] + ".abk-cache.json"),
                             report=report, min_pause=a.min_pause)
    print("\n", file=sys.stderr)
    for i, c in enumerate(result, 1):
        print(f"{i:>3}  {hms(c.start)}  {c.confidence:<7} {c.title[:34]:<34}  {c.evidence[:60]}")
    out = a.out or os.path.splitext(a.book)[0] + ".chapters.json"
    json.dump({"book": os.path.abspath(a.book), "duration": info.duration,
               "chapters": [c.to_dict() for c in result]}, open(out, "w"), indent=2)
    lows = sum(c.confidence in ("low", "missing", "check") for c in result)
    print(f"\nSaved {out}" + (f"  — {lows} to double-check" if lows else ""))


def cmd_write(a):
    from .write import write_chapters
    info = audio.probe(a.book)
    path = a.chapters or os.path.splitext(a.book)[0] + ".chapters.json"
    data = json.load(open(path))
    chs = [(c["start"], c["title"]) for c in data["chapters"] if c["start"] >= 0]
    base, _ = os.path.splitext(a.book)
    dst = a.out or f"{base} (chapters).m4b"
    write_chapters(a.book, dst, chs, info.duration, info.tags)
    print(f"Wrote {len(chs)} chapters -> {dst}")


def cmd_convert(a):
    from .convert import convert
    r = convert(a.sources, a.out, a.title, a.author, a.narrator, a.cover, a.bitrate, a.mono,
                not a.no_track_chapters)
    print(f"\n{r['out']}")
    print(f"  {r['tracks']} files, {hms(r['duration'])}  |  "
          + "  ".join(f"{k}: {v}" for k, v in r["tags"].items() if k in ("title", "artist", "composer")))
    print(f"  cover: {r['cover'] or 'none found (use --cover image.jpg)'}")
    if not r["chapters"] or r["cd_like"]:
        why = "one file, so no chapters yet" if not r["chapters"] else \
              "the files look like CD tracks, not chapters"
        print(f"\n  Next ({why}):\n    abk chapters \"{r['out']}\" --force --epub BOOK.epub")
    else:
        print("\n  Each file became a chapter. If they aren't real chapters, run abk chapters --force.")


def main(argv=None):
    p = argparse.ArgumentParser(prog="abk", description="Audiobook kit")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("chapters", help="find chapter starts")
    c.add_argument("book")
    c.add_argument("--epub", help="the matching ebook; makes detection far more reliable")
    c.add_argument("--expect", type=int, help="number of chapters, if you know it")
    c.add_argument("--min-pause", type=float, default=2.0, help="seconds (default 2.0)")
    c.add_argument("--model", default="small.en", help="Whisper model (tiny.en/base.en/small.en)")
    c.add_argument("--backend", default="auto", choices=["auto", "mlx", "faster"])
    c.add_argument("--force", action="store_true", help="detect even if markers exist")
    c.add_argument("--fast", action="store_true", help="pauses only, no speech recognition")
    c.add_argument("-o", "--out")
    c.set_defaults(func=cmd_chapters)
    w = sub.add_parser("write", help="write chapters.json into a copy of the book")
    w.add_argument("book")
    w.add_argument("chapters", nargs="?")
    w.add_argument("-o", "--out")
    w.set_defaults(func=cmd_write)
    v = sub.add_parser("convert", help="folder of MP3s (or other audio) -> one M4B")
    v.add_argument("sources", nargs="+", help="a folder, or audio files")
    v.add_argument("-o", "--out", help="output .m4b (default: <Title>.m4b next to the folder)")
    v.add_argument("--title")
    v.add_argument("--author")
    v.add_argument("--narrator")
    v.add_argument("--cover", help="cover image (default: cover/folder.jpg, else embedded art)")
    v.add_argument("--bitrate", default="64k", help="AAC bitrate (default 64k; plenty for speech)")
    v.add_argument("--mono", action="store_true", help="mix to mono (halves size)")
    v.add_argument("--no-track-chapters", action="store_true", help="don't make one chapter per file")
    v.set_defaults(func=cmd_convert)
    a = p.parse_args(argv)
    a.func(a)


if __name__ == "__main__":
    main()
