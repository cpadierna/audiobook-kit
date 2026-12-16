"""Write chapter markers into a copy of the audiobook (audio is copied, not re-encoded)."""
from __future__ import annotations

import os
import subprocess
import tempfile


def _esc(s: str) -> str:
    # ffmetadata needs = ; # \ and newlines escaped
    for ch in "\\=;#\n":
        s = s.replace(ch, "\\" + ch)
    return s


def write_chapters(src: str, dst: str, chapters: list[tuple[float, str]], duration: float,
                   tags: dict | None = None) -> None:
    chapters = sorted((max(0.0, s), t) for s, t in chapters if s >= 0)
    if chapters and chapters[0][0] > 1.0:
        chapters.insert(0, (0.0, "Opening Credits"))
    lines = [";FFMETADATA1"] + [f"{k}={_esc(str(v))}" for k, v in (tags or {}).items()]
    for i, (start, title) in enumerate(chapters):
        end = chapters[i + 1][0] if i + 1 < len(chapters) else duration
        lines += ["", "[CHAPTER]", "TIMEBASE=1/1000", f"START={int(start * 1000)}",
                  f"END={int(end * 1000)}", f"title={_esc(title)}"]
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write("\n".join(lines) + "\n")
        meta = f.name
    try:
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", src, "-i", meta, "-map", "0",
                        "-map_metadata", "1", "-map_chapters", "1", "-c", "copy",
                        "-f", "mp4", dst], check=True)
    finally:
        os.unlink(meta)
