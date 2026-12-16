"""Folder of MP3s (or M4As, FLACs...) -> one M4B with chapters, tags and cover art.

Steps:
  1. Put the files in order: by track/disc tags if every file has them, otherwise by
     "natural" filename order (so 'Track 2' comes before 'Track 10').
  2. Each file becomes a first-guess chapter (title from its tag, else its filename).
  3. ffmpeg joins them and encodes once to AAC. On a Mac it uses Apple's own encoder
     (aac_at, the same one Music/iTunes uses), which sounds better than ffmpeg's built-in one.
  4. Book tags (title, author, narrator, year) come from the first file's tags unless you
     pass them. Cover art: --cover, else cover/folder image in the folder, else the art
     embedded in the first file.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass

AUDIO_EXT = {".mp3", ".m4a", ".m4b", ".aac", ".flac", ".ogg", ".opus", ".wav", ".wma"}
COVER_NAMES = ("cover", "folder", "front", "art", "albumart")


@dataclass
class Track:
    path: str
    duration: float
    tags: dict
    has_art: bool


def natural_key(s: str):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", s)]


def _num(v) -> int | None:
    m = re.match(r"\s*(\d+)", str(v or ""))
    return int(m.group(1)) if m else None


def probe_track(path: str) -> Track:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json",
                          path], capture_output=True, text=True, check=True).stdout
    d = json.loads(out)
    tags = {k.lower(): v for k, v in d["format"].get("tags", {}).items()}
    for s in d["streams"]:                    # some files keep tags on the audio stream
        if s.get("codec_type") == "audio":
            for k, v in s.get("tags", {}).items():
                tags.setdefault(k.lower(), v)
    art = any(s.get("codec_type") == "video" for s in d["streams"])
    return Track(path, float(d["format"]["duration"]), tags, art)


def find_inputs(sources: list[str]) -> list[str]:
    files = []
    for src in sources:
        if os.path.isdir(src):
            for root, _, names in os.walk(src):
                files += [os.path.join(root, n) for n in names
                          if os.path.splitext(n)[1].lower() in AUDIO_EXT and not n.startswith(".")]
        else:
            files.append(src)
    return files


def order_tracks(tracks: list[Track]) -> list[Track]:
    if len(tracks) > 1 and all(_num(t.tags.get("track")) is not None for t in tracks):
        keys = [(_num(t.tags.get("disc")) or 1, _num(t.tags.get("track"))) for t in tracks]
        if len(set(keys)) == len(keys):       # only trust tags if they're unique
            return [t for _, t in sorted(zip(keys, tracks), key=lambda x: x[0])]
    return sorted(tracks, key=lambda t: natural_key(os.path.relpath(t.path, os.path.dirname(tracks[0].path))))


def chapter_title(t: Track, i: int) -> str:
    title = (t.tags.get("title") or "").strip()
    if not title:
        title = os.path.splitext(os.path.basename(t.path))[0]
        title = re.sub(r"^[\d\s._-]+", "", title) or f"Chapter {i}"  # drop "01 - " prefixes
    return title


def find_cover(folder: str) -> str | None:
    for n in sorted(os.listdir(folder)):
        stem, ext = os.path.splitext(n.lower())
        if ext in (".jpg", ".jpeg", ".png") and stem in COVER_NAMES:
            return os.path.join(folder, n)
    imgs = [n for n in os.listdir(folder) if os.path.splitext(n.lower())[1] in (".jpg", ".jpeg", ".png")]
    return os.path.join(folder, imgs[0]) if len(imgs) == 1 else None


def aac_encoder() -> str:
    enc = subprocess.run(["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    return "aac_at" if re.search(r"\baac_at\b", enc) else "aac"


def looks_like_cd_tracks(tracks: list[Track]) -> bool:
    """Lots of short, evenly sized files are usually CD rips, not real chapters."""
    if len(tracks) < 2:
        return True
    durs = sorted(t.duration for t in tracks)
    median = durs[len(durs) // 2]
    return len(tracks) > 60 or (median < 6 * 60 and durs[-1] < 1.6 * median)


def _esc(s: str) -> str:
    for ch in "\\=;#\n":
        s = s.replace(ch, "\\" + ch)
    return s


def convert(sources: list[str], out: str | None = None, title: str | None = None,
            author: str | None = None, narrator: str | None = None, cover: str | None = None,
            bitrate: str = "64k", mono: bool = False, track_chapters: bool = True,
            progress=print, on_progress=None) -> dict:
    paths = find_inputs(sources)
    if not paths:
        raise SystemExit("No audio files found.")
    tracks = order_tracks([probe_track(p) for p in paths])
    first = tracks[0]
    folder = sources[0] if os.path.isdir(sources[0]) else os.path.dirname(os.path.abspath(sources[0]))

    book = title or first.tags.get("album") or os.path.basename(os.path.abspath(folder))
    tags = {
        "title": book,
        "album": book,
        "artist": author or first.tags.get("album_artist") or first.tags.get("artist") or "",
        "album_artist": author or first.tags.get("album_artist") or first.tags.get("artist") or "",
        "composer": narrator or first.tags.get("composer") or "",   # Books/iTunes show narrator here
        "date": first.tags.get("date", ""),
        "genre": "Audiobook",
        "comment": f"Narrated by {narrator}" if narrator else first.tags.get("comment", ""),
    }
    tags = {k: v for k, v in tags.items() if v}

    cover = cover or find_cover(folder)
    art_from_track = None if cover else next((t.path for t in tracks if t.has_art), None)

    total = sum(t.duration for t in tracks)
    starts, t0 = [], 0.0
    for t in tracks:
        starts.append(t0)
        t0 += t.duration

    out = out or os.path.join(os.path.dirname(os.path.abspath(folder)),
                              re.sub(r'[\\/:*?"<>|]', "", book).strip() + ".m4b")

    with tempfile.TemporaryDirectory() as tmp:
        lst = os.path.join(tmp, "files.txt")
        with open(lst, "w") as f:
            for t in tracks:
                f.write("file '" + os.path.abspath(t.path).replace("'", "'\\''") + "'\n")
        meta = os.path.join(tmp, "meta.txt")
        lines = [";FFMETADATA1"] + [f"{k}={_esc(v)}" for k, v in tags.items()]
        if track_chapters and len(tracks) > 1:
            for i, (t, s) in enumerate(zip(tracks, starts), 1):
                e = starts[i] if i < len(starts) else total
                lines += ["", "[CHAPTER]", "TIMEBASE=1/1000", f"START={int(s * 1000)}",
                          f"END={int(e * 1000)}", f"title={_esc(chapter_title(t, i))}"]
        open(meta, "w").write("\n".join(lines) + "\n")

        cmd = ["ffmpeg", "-v", "error", "-y", "-nostats", "-progress", "pipe:1",
               "-f", "concat", "-safe", "0", "-i", lst, "-i", meta]
        art_input = cover or art_from_track
        if art_input:
            cmd += ["-i", art_input]
        cmd += ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
        if art_input:
            cmd += ["-map", "2:v:0", "-c:v", "copy", "-disposition:v:0", "attached_pic"]
        cmd += ["-c:a", aac_encoder(), "-b:a", bitrate, "-ar", "44100"]
        if mono:
            cmd += ["-ac", "1"]
        cmd += ["-movflags", "+faststart", "-f", "mp4", out]

        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for line in proc.stdout:
            if line.startswith("out_time_us=") and line[12:].strip().isdigit():
                done = int(line[12:]) / 1e6
                if on_progress:
                    on_progress(min(1.0, done / total))
                progress(f"\r  encoding {100 * done / total:5.1f}%", end="", file=sys.stderr)
        err = proc.stderr.read()
        if proc.wait():
            raise SystemExit("ffmpeg failed:\n" + err)
        progress("\r  encoding 100.0%", file=sys.stderr)

    return {"out": out, "tracks": len(tracks), "duration": total, "tags": tags,
            "cover": cover or (f"embedded in {os.path.basename(art_from_track)}" if art_from_track else None),
            "cd_like": looks_like_cd_tracks(tracks), "chapters": track_chapters and len(tracks) > 1}
