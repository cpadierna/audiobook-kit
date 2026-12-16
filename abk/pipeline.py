"""The whole workflow, without any printing -- shared by the app and the CLI.

Folder layout (created on first use):
    ~/Audiobooks/
        Inbox/      drop books here: one subfolder per book (MP3s/M4B + optional EPUB + cover),
                    or loose files (Book.m4b + Book.epub)
        Library/    finished .m4b files
        Originals/  sources moved here after finishing (optional)
        .work/      per-book state, converted audio, transcript cache

Detection modes:
    smart   pauses + on-device Whisper (+ EPUB if present). Free, runs locally.
    fast    pauses only. No speech recognition at all.
    tracks  keep the chapters the file already has (or one per MP3).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass

from . import audio
from .convert import AUDIO_EXT, convert, find_cover, find_inputs, looks_like_cd_tracks, order_tracks, probe_track
from .detect import CLIP_SECONDS, Candidate, Chapter, detect_with_epub, detect_without_epub

ROOT = os.path.expanduser(os.environ.get("ABK_HOME", "~/Audiobooks"))
INBOX, LIBRARY, ORIGINALS, WORK = (os.path.join(ROOT, d) for d in ("Inbox", "Library", "Originals", ".work"))


def readalong_path(m4b_name: str) -> str:
    """Library/.readalong/<book>.json (hidden, so Library stays just your .m4b files)."""
    return os.path.join(LIBRARY, ".readalong", os.path.splitext(m4b_name)[0] + ".json")


def mac_open(args: list[str]):
    """`open` on macOS: Finder, Books. Kept in one place (and easy to stub in tests)."""
    subprocess.run(["open", *args], check=False)


def ensure_folders():
    for d in (INBOX, LIBRARY, ORIGINALS, WORK):
        os.makedirs(d, exist_ok=True)


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:60] or "book"


# ---------- transcript cache ------------------------------------------------------

class Cache:
    def __init__(self, path: str):
        self.path = path
        self.data = json.load(open(path)) if os.path.exists(path) else {}
        self._lock = threading.Lock()

    def get(self, key):
        return self.data.get(key)

    def put(self, key, value, save=True):
        with self._lock:
            self.data[key] = value
            if save:
                tmp = self.path + ".tmp"
                json.dump(self.data, open(tmp, "w"))
                os.replace(tmp, self.path)


# ---------- detection (used by the CLI too) --------------------------------------

def detect_chapters(book: str, *, epub: str | None = None, mode: str = "smart",
                    expect: int | None = None, model: str = "small.en", backend: str = "auto",
                    cache: Cache | None = None, report=lambda stage, frac=None, msg="": None,
                    min_pause: float = 2.0, asin: str | None = None, region: str = "us",
                    info_out: dict | None = None) -> list[Chapter]:
    info = audio.probe(book)
    cache = cache or Cache(os.path.splitext(book)[0] + ".abk-cache.json")

    if mode == "tracks":
        return [Chapter(s, t, "high", "existing") for s, t in info.chapters] or \
               [Chapter(0.0, "Chapter 1", "high", "existing")]

    key = "pauses|1.0"
    if cache.get(key) is None:
        report("Scanning for pauses", 0.0)
        ps = audio.find_pauses(book, 1.0, on_progress=lambda f: report("Scanning for pauses", f),
                               duration=info.duration)
        cache.put(key, [[p.end, p.duration] for p in ps])
    pauses = [audio.Pause(e, d) for e, d in cache.get(key)]
    # Long pauses everywhere, plus shorter ones in the first 5 minutes (chapter 1 often
    # follows the credits with only a short gap), plus the very start of the file.
    times = [(0.0, 0.0)] + [(p.end, p.duration) for p in pauses
                            if p.duration >= min_pause or (p.end < 300 and p.duration >= 1.0)]

    if mode == "fast":
        return detect_without_epub([Candidate(t, p, "") for t, p in times], expect)

    if mode == "audible":
        from . import lookup
        if not asin:
            raise lookup.LookupError_("Pick a match from the Audible search first.")
        report("Getting Audible's chapter list", None)
        ac = lookup.chapters(asin, region)
        report("Lining Audible's chapters up with your audio", None)
        f = lookup.fit(ac.chapters, pauses, info.duration)
        if info_out is not None:
            info_out.update(asin=asin, offset=f.offset, hits=f.hits, total=f.total,
                            audible_runtime=ac.runtime)
        if f.total >= 3 and f.rate < 0.6:
            raise lookup.LookupError_(
                f"This doesn't look like the same recording: only {f.hits} of {f.total} of Audible's "
                f"chapter times line up with pauses in your file. Try another match, or use Smart.")
        out = []
        for (t, title), start, on in zip(ac.chapters, f.starts, f.on_pause):
            ev = f"Audible chapter, shifted {f.offset:+.1f}s" + ("" if on else " (no pause here)")
            out.append(Chapter(start, title, "high" if on else "check", "audible", ev))
        return out

    def transcribe(spots, label):
        return transcribe_clips(book, spots, cache, model, backend, report, label)

    cands = transcribe(times, "Listening to each pause")
    if epub:
        from .epub import read_epub
        chapters = read_epub(epub)

        def search(lo, hi):
            fine = audio.find_pauses_window(book, lo, hi, 0.6)
            return transcribe([(p.end, p.duration) for p in fine], "Searching for a chapter with no pause")
        return detect_with_epub(chapters, cands, info.duration, search, expect)
    return detect_without_epub(cands, expect)


_transcribers: dict = {}


def transcribe_clips(book: str, spots: list[tuple[float, float]], cache: Cache, model: str = "small.en",
                     backend: str = "auto", report=lambda *a, **k: None, label: str = "Listening") -> list[Candidate]:
    """Transcribe ~15 s after each (time, pause) spot, using/filling the cache."""
    out, todo = [], []
    for t, p in spots:
        txt = cache.get(f"{model}|{t:.2f}")
        (todo.append((t, p)) if txt is None else out.append(Candidate(t, p, txt)))
    for n, (t, p) in enumerate(todo, 1):
        report(label, (n - 1) / len(todo), f"{n}/{len(todo)}")
        key = (model, backend)
        if key not in _transcribers:
            report("Loading speech model (downloads once, ~500 MB)", None)
            from .transcribe import get_transcriber
            _transcribers[key] = get_transcriber(model, backend)
            report(label, (n - 1) / len(todo), f"{n}/{len(todo)}")
        txt = _transcribers[key](audio.read_clip(book, t - 0.3, CLIP_SECONDS))
        cache.put(f"{model}|{t:.2f}", txt, save=(n % 10 == 0 or n == len(todo)))
        out.append(Candidate(t, p, txt))
    return sorted(out, key=lambda c: c.time)


def build_readalong(book: str, epub: str, cache: Cache, duration: float, out_path: str,
                    model: str = "small.en", report=lambda *a, **k: None) -> dict:
    """Fill gaps so transcripts are <= 2 min apart, then align them to the EPUB text."""
    from . import readalong
    have = [float(k.split("|", 1)[1]) for k in cache.data if k.startswith(model + "|")]
    extra = readalong.gaps_to_fill(have, duration)
    transcribe_clips(book, [(t, 0.0) for t in extra], cache, model, report=report,
                     label="Syncing the text with the audio")
    report("Syncing the text with the audio", 1.0)
    clips = [(float(k.split("|", 1)[1]), v) for k, v in cache.data.items() if k.startswith(model + "|")]
    data = readalong.build(epub, clips, duration)
    readalong.save(data, out_path)
    return data


# ---------- books in the Inbox ----------------------------------------------------

@dataclass
class Book:
    id: str
    name: str
    folder: str | None          # subfolder in Inbox, or None for loose files
    audio: list[str]
    epub: str | None
    cover: str | None

    @property
    def work(self) -> str:
        return os.path.join(WORK, self.id)


def scan_inbox() -> list[Book]:
    ensure_folders()
    books = []
    entries = sorted(os.listdir(INBOX))
    loose_audio = [e for e in entries if os.path.splitext(e)[1].lower() in AUDIO_EXT]
    loose_epub = [e for e in entries if e.lower().endswith(".epub")]
    for e in entries:
        full = os.path.join(INBOX, e)
        if os.path.isdir(full) and not e.startswith("."):
            files = find_inputs([full])
            if not files:
                continue
            epubs = sorted(os.path.join(r, n) for r, _, ns in os.walk(full) for n in ns
                           if n.lower().endswith(".epub"))
            books.append(Book(slug(e), e, full, files, epubs[0] if epubs else None, find_cover(full)))
    for a in loose_audio:
        stem = os.path.splitext(a)[0]
        ep = next((x for x in loose_epub if slug(os.path.splitext(x)[0]) == slug(stem)), None)
        if ep is None and len(loose_audio) == 1 and len(loose_epub) == 1:
            ep = loose_epub[0]
        books.append(Book(slug(stem), stem, None, [os.path.join(INBOX, a)],
                          os.path.join(INBOX, ep) if ep else None, None))
    return books


def project_path(book_id: str) -> str:
    return os.path.join(WORK, book_id, "project.json")


def load_project(book: Book) -> dict:
    p = project_path(book.id)
    if os.path.exists(p):
        proj = json.load(open(p))
        proj.update(epub=book.epub, files=len(book.audio))
        return proj
    first = probe_track(book.audio[0]) if book.audio else None
    t = first.tags if first else {}
    single = len(book.audio) == 1 and os.path.splitext(book.audio[0])[1].lower() in (".m4b", ".m4a")
    existing = audio.probe(book.audio[0]).chapters if single else []
    tracks = order_tracks([probe_track(a) for a in book.audio]) if len(book.audio) > 1 else []
    good_existing = (len(existing) > 1) or (len(tracks) > 1 and not looks_like_cd_tracks(tracks))
    est = sum(t.duration for t in tracks) if tracks else (first.duration if first else None)
    return {
        "id": book.id, "name": book.name, "status": "new", "epub": book.epub, "files": len(book.audio),
        "meta": {"title": t.get("album") or t.get("title") or book.name,
                 "author": t.get("album_artist") or t.get("artist") or "",
                 "narrator": t.get("composer") or ""},
        "existing_chapters": len(existing) or len(tracks),
        "mode": "tracks" if good_existing else "smart",
        "expect": None, "chapters": [], "m4b": None, "duration": None, "duration_est": est,
        "progress": None, "error": None, "output": None,
    }


def save_project(proj: dict):
    os.makedirs(os.path.dirname(project_path(proj["id"])), exist_ok=True)
    tmp = project_path(proj["id"]) + ".tmp"
    json.dump(proj, open(tmp, "w"), indent=2)
    os.replace(tmp, project_path(proj["id"]))


# ---------- running a book --------------------------------------------------------

# One worker runs one book at a time, in order. Single starts and batches share it, so
# two books never fight over the CPU, and "Process all" is just "queue every new book".
_live: dict[str, dict] = {}       # book id -> latest progress (fast path for polling)
_queue: list[str] = []            # waiting book ids, in order
_books: dict[str, Book] = {}      # book id -> Book, for queued/running jobs
_current: dict = {"id": None}
_cv = threading.Condition()
_worker: dict = {"thread": None, "awake": None, "batch_done": [], "batch_review": []}


def progress_of(book_id: str):
    return _live.get(book_id)


def is_running(book_id: str) -> bool:
    return _current["id"] == book_id


def queue_position(book_id: str) -> int | None:
    """1 = next up. None if not waiting."""
    with _cv:
        return _queue.index(book_id) + 1 if book_id in _queue else None


def is_active(book_id: str) -> bool:
    return is_running(book_id) or queue_position(book_id) is not None


def start(book: Book, mode: str, meta: dict, expect: int | None, asin: str | None = None,
          batch: dict | None = None) -> dict:
    proj = load_project(book)
    if is_active(book.id):
        return proj
    proj.update(mode=mode, meta={**proj["meta"], **meta}, expect=expect, status="queued", error=None,
                asin=asin or proj.get("asin"), batch=batch)
    save_project(proj)
    with _cv:
        _books[book.id] = book
        _queue.append(book.id)
        _cv.notify()
        if not (_worker["thread"] and _worker["thread"].is_alive()):
            _worker["thread"] = threading.Thread(target=_work, daemon=True)
            _worker["thread"].start()
    return proj


def cancel(book_id: str) -> bool:
    """Take a waiting book out of the queue (a running one finishes its current job)."""
    with _cv:
        if book_id not in _queue:
            return False
        _queue.remove(book_id)
        book = _books.pop(book_id)
    proj = load_project(book)
    proj["status"] = "new"
    save_project(proj)
    return True


def start_batch(books: list[Book], mode: str = "auto", auto_finish: bool = True,
                open_in_books: bool = False, move_originals: bool = True,
                smart_ok: bool = True) -> list[str]:
    """Queue every book that hasn't been processed yet."""
    queued = []
    for b in books:
        proj = load_project(b)
        if proj["status"] not in ("new", "error") or is_active(b.id):
            continue
        m = proj["mode"] if mode == "auto" else mode
        if m == "smart" and not smart_ok:
            m = "fast"
        if m == "audible" and not proj.get("asin"):
            m = "smart" if smart_ok else "fast"
        start(b, m, {}, proj.get("expect"), batch={"auto_finish": auto_finish,
              "open_in_books": open_in_books, "move_originals": move_originals})
        queued.append(b.id)
    return queued


def _keep_awake(on: bool):
    """macOS: `caffeinate -i` stops idle sleep while books are processing."""
    p = _worker["awake"]
    if on and not (p and p.poll() is None) and shutil.which("caffeinate"):
        _worker["awake"] = subprocess.Popen(["caffeinate", "-i"])
    elif not on and p and p.poll() is None:
        p.terminate()
        _worker["awake"] = None


def notify(title: str, text: str):
    if shutil.which("osascript"):
        esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')
        subprocess.run(["osascript", "-e", f'display notification "{esc(text)}" with title "{esc(title)}"'],
                       check=False)


def _work():
    while True:
        with _cv:
            if not _queue:
                _current["id"] = None
                _keep_awake(False)
                done, review = _worker["batch_done"], _worker["batch_review"]
                if done or review:
                    parts = [f"{len(done)} finished"] if done else []
                    parts += [f"{len(review)} need a look"] if review else []
                    notify("Audiobook Kit", "Batch done: " + ", ".join(parts))
                    _worker["batch_done"], _worker["batch_review"] = [], []
                _cv.wait(timeout=5)
                if not _queue:
                    continue
            book_id = _queue.pop(0)
            book = _books.pop(book_id)
            _current["id"] = book_id
        _keep_awake(True)
        proj = load_project(book)
        proj["status"] = "working"
        save_project(proj)
        _run(book, proj)
        _after_batch_job(book)
        _current["id"] = None


def _after_batch_job(book: Book):
    proj = load_project(book)
    b = proj.get("batch")
    if not b:
        return
    flagged = [c for c in proj.get("chapters", []) if c.get("confidence") in ("low", "check", "missing")]
    if proj["status"] == "review" and b.get("auto_finish") and not flagged and not proj.get("missing"):
        try:
            finish(book, b.get("open_in_books", False), b.get("move_originals", True))
            _worker["batch_done"].append(proj["name"])
            return
        except Exception as e:
            proj = load_project(book)
            proj.update(status="error", error=f"Couldn't finish automatically: {e}")
            save_project(proj)
    _worker["batch_review"].append(proj["name"])


def _run(book: Book, proj: dict):
    started = time.time()

    def report(stage, frac=None, msg=""):
        _live[book.id] = {"stage": stage, "frac": frac, "msg": msg, "elapsed": time.time() - started}

    try:
        os.makedirs(book.work, exist_ok=True)
        src = book.audio
        if len(src) == 1 and os.path.splitext(src[0])[1].lower() in (".m4b", ".m4a"):
            m4b = src[0]
        else:
            m4b = os.path.join(book.work, "book.m4b")
            if not os.path.exists(m4b):
                report("Converting to M4B", 0.0)
                m = proj["meta"]
                convert(src, m4b + ".part.m4b", m.get("title"), m.get("author"), m.get("narrator"),
                        book.cover, progress=lambda *a, **k: None,
                        on_progress=lambda f: report("Converting to M4B", f))
                os.replace(m4b + ".part.m4b", m4b)
        info = audio.probe(m4b)
        proj.update(m4b=m4b, duration=info.duration)
        fit_info: dict = {}
        chs = detect_chapters(m4b, epub=book.epub if proj["mode"] == "smart" else None,
                              mode=proj["mode"], expect=proj.get("expect"),
                              cache=Cache(os.path.join(book.work, "cache.json")), report=report,
                              asin=proj.get("asin"), info_out=fit_info)
        proj["fit"] = fit_info or None
        if proj["mode"] == "smart" and book.epub:
            try:
                ra = build_readalong(m4b, book.epub, Cache(os.path.join(book.work, "cache.json")),
                                     info.duration, os.path.join(book.work, "readalong.json"), report=report)
                proj["readalong"] = len(ra["anchors"])
            except Exception as e:     # read-along is a bonus; never fail the book over it
                proj["readalong"] = None
                proj["readalong_error"] = str(e)
        proj["chapters"] = [c.to_dict() for c in chs if c.start >= 0]
        proj["missing"] = [c.title for c in chs if c.start < 0]
        proj["status"] = "review"
    except Exception as e:  # surface anything to the UI rather than dying silently
        import traceback
        from .lookup import LookupError_
        msg = str(e) if isinstance(e, LookupError_) else f"{e}\n\n{traceback.format_exc()[-1500:]}"
        proj.update(status="error", error=msg)
    finally:
        _live.pop(book.id, None)
        save_project(proj)


def save_chapters(book: Book, chapters: list[dict], meta: dict | None = None) -> dict:
    proj = load_project(book)
    clean = []
    for c in chapters:
        start = float(c["start"])
        if start >= 0:
            clean.append({**c, "start": round(start, 2), "title": (c.get("title") or "").strip() or "Chapter"})
    proj["chapters"] = sorted(clean, key=lambda c: c["start"])
    if meta:
        proj["meta"] = {**proj["meta"], **meta}
    save_project(proj)
    return proj


def finish(book: Book, open_in_books: bool, move_originals: bool) -> dict:
    from .write import write_chapters
    proj = load_project(book)
    info = audio.probe(proj["m4b"])
    m = proj["meta"]
    tags = {**{k: v for k, v in info.tags.items() if k.lower() not in ("encoder",)},
            "title": m.get("title") or book.name, "album": m.get("title") or book.name,
            "artist": m.get("author", ""), "album_artist": m.get("author", ""),
            "composer": m.get("narrator", ""), "genre": "Audiobook"}
    tags = {k: v for k, v in tags.items() if v}
    name = re.sub(r'[\\/:*?"<>|]', "", tags["title"]).strip() or book.name
    out = os.path.join(LIBRARY, f"{name}.m4b")
    n = 2
    while os.path.exists(out):
        out = os.path.join(LIBRARY, f"{name} ({n}).m4b")
        n += 1
    write_chapters(proj["m4b"], out, [(c["start"], c["title"]) for c in proj["chapters"]],
                   info.duration, tags)
    proj.update(status="done", output=out)
    save_project(proj)
    ra = os.path.join(book.work, "readalong.json")
    if os.path.exists(ra):
        dst = readalong_path(os.path.basename(out))
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        shutil.copy(ra, dst)
    if move_originals:
        dest = os.path.join(ORIGINALS, book.name)
        if book.folder:
            shutil.move(book.folder, _free(dest))
        else:
            dest = _free(dest)
            os.makedirs(dest)
            for f in book.audio + ([book.epub] if book.epub else []):
                shutil.move(f, os.path.join(dest, os.path.basename(f)))
    converted = os.path.join(book.work, "book.m4b")
    if os.path.exists(converted):
        os.remove(converted)          # the finished copy is in Library now
    if open_in_books:
        mac_open(["-a", "Books", out])
    return proj


def _free(path: str) -> str:
    p, n = path, 2
    while os.path.exists(p):
        p, n = f"{path} ({n})", n + 1
    return p
