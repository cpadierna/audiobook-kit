"""convert(): ordering, chapters, tags and cover, on tiny generated MP3s."""
import json
import shutil
import subprocess

import pytest

from abk.convert import convert, natural_key

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def make_mp3(path, seconds, freq, tags, art=None):
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}"]
    if art:
        cmd += ["-i", art, "-map", "0:a", "-map", "1:v", "-c:v", "copy", "-id3v2_version", "3",
                "-metadata:s:v", "comment=Cover (front)"]
    for k, v in tags.items():
        cmd += ["-metadata", f"{k}={v}"]
    subprocess.run(cmd + ["-c:a", "libmp3lame", "-b:a", "64k", str(path)], check=True)


def probe(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-show_streams", "-show_chapters",
                          "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)


def test_natural_key():
    names = ["Track 10.mp3", "Track 2.mp3", "Track 1.mp3"]
    assert sorted(names, key=natural_key) == ["Track 1.mp3", "Track 2.mp3", "Track 10.mp3"]


def test_convert_folder(tmp_path):
    book = tmp_path / "Some Book"
    book.mkdir()
    art = tmp_path / "art.jpg"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:size=300x300",
                    "-frames:v", "1", str(art)], check=True)
    # Filenames sort wrong on purpose ("10" before "2" alphabetically); track tags say the truth.
    common = {"album": "Some Book", "artist": "A. Writer", "composer": "N. Reader", "date": "2001"}
    make_mp3(book / "01 Opening.mp3", 3, 300, {**common, "track": "1/3", "title": "Opening"}, art)
    make_mp3(book / "10 Ending.mp3", 2, 500, {**common, "track": "3/3", "title": "Ending"})
    make_mp3(book / "2 Middle.mp3", 4, 400, {**common, "track": "2/3"})   # no title tag

    r = convert([str(book)], progress=lambda *a, **k: None)
    assert r["out"].endswith("Some Book.m4b") and r["tracks"] == 3
    d = probe(r["out"])
    titles = [c["tags"]["title"] for c in d["chapters"]]
    assert titles == ["Opening", "Middle", "Ending"]          # tag order, filename fallback title
    starts = [round(float(c["start_time"])) for c in d["chapters"]]
    assert starts == [0, 3, 7]
    tags = {k.lower(): v for k, v in d["format"]["tags"].items()}
    assert tags["title"] == "Some Book" and tags["artist"] == "A. Writer"
    assert tags["composer"] == "N. Reader" and tags["genre"] == "Audiobook"
    vids = [s for s in d["streams"] if s["codec_type"] == "video"]
    assert vids and vids[0]["disposition"]["attached_pic"] == 1   # cover carried over
    assert abs(float(d["format"]["duration"]) - 9) < 0.3
