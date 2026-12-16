"""Everything that touches the audio file goes through ffmpeg/ffprobe here.

Three jobs:
  * probe()          -> duration + any chapter markers already in the file
  * find_pauses()    -> every silence longer than `min_pause` seconds
  * read_clip()      -> a few seconds of audio as 16 kHz mono floats (what Whisper wants)
"""
from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass

import numpy as np

SAMPLE_RATE = 16_000


@dataclass
class Pause:
    end: float       # where the silence ends = where speech resumes (seconds)
    duration: float  # how long the silence lasted

    @property
    def start(self) -> float:
        return self.end - self.duration


@dataclass
class ProbeResult:
    duration: float
    chapters: list[tuple[float, str]]  # (start seconds, title)
    tags: dict


def probe(path: str) -> ProbeResult:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_chapters", "-of", "json", path],
        capture_output=True, text=True, check=True,
    ).stdout
    data = json.loads(out)
    chapters = [
        (float(c["start_time"]), c.get("tags", {}).get("title", f"Chapter {i + 1}"))
        for i, c in enumerate(data.get("chapters", []))
    ]
    fmt = data["format"]
    return ProbeResult(float(fmt["duration"]), chapters, fmt.get("tags", {}))


_SILENCE_RE = re.compile(r"silence_end: ([\d.]+) \| silence_duration: ([\d.]+)")


def find_pauses(path: str, min_pause: float = 1.5, noise_db: int = -40,
                on_progress=None, duration: float | None = None) -> list[Pause]:
    """Decode the whole book once (downsampled to 8 kHz, which is plenty for
    finding silence and about 2x faster) and let ffmpeg's silencedetect report gaps.
    A 12-hour book takes ~1 minute on a laptop. on_progress(fraction) if given."""
    import tempfile
    with tempfile.TemporaryFile("w+") as err:
        proc = subprocess.Popen(
            ["ffmpeg", "-nostats", "-hide_banner", "-progress", "pipe:1", "-i", path, "-vn",
             "-ac", "1", "-ar", "8000", "-af", f"silencedetect=noise={noise_db}dB:d={min_pause}",
             "-f", "null", "-"],
            stdout=subprocess.PIPE, stderr=err, text=True)
        for line in proc.stdout:
            if on_progress and duration and line.startswith("out_time_us=") and line[12:].strip().isdigit():
                on_progress(min(1.0, int(line[12:]) / 1e6 / duration))
        proc.wait()
        err.seek(0)
        text = err.read()
    return [Pause(float(m[1]), float(m[2])) for m in _SILENCE_RE.finditer(text)]


def find_pauses_window(path: str, lo: float, hi: float, min_pause: float = 0.6,
                       noise_db: int = -40) -> list[Pause]:
    """Same as find_pauses but only for [lo, hi] -- used for the finer second pass."""
    proc = subprocess.run(
        ["ffmpeg", "-nostats", "-hide_banner", "-ss", f"{lo:.3f}", "-t", f"{hi - lo:.3f}",
         "-i", path, "-vn", "-ac", "1", "-ar", "8000",
         "-af", f"silencedetect=noise={noise_db}dB:d={min_pause}", "-f", "null", "-"],
        capture_output=True, text=True,
    )
    return [Pause(lo + float(m[1]), float(m[2])) for m in _SILENCE_RE.finditer(proc.stderr)]


def read_clip(path: str, start: float, length: float) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-ss", f"{max(0.0, start):.3f}", "-t", f"{length:.3f}",
         "-i", path, "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
