"""Audiobook Kit desktop app: a small local web server shown in a native Mac window.

Nothing here talks to the internet. The only network use anywhere is Whisper downloading
its speech model the first time you use Smart detection.
"""
from __future__ import annotations

import os
import shutil
import socket
import threading

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

from . import pipeline as P

WEB = os.path.join(os.path.dirname(__file__), "web")
app = Flask(__name__, static_folder=None)


def _books() -> dict[str, P.Book]:
    return {b.id: b for b in P.scan_inbox()}


def _book(book_id: str) -> P.Book:
    b = _books().get(book_id)
    if not b:
        abort(404, "That book isn't in the Inbox anymore.")
    return b


def _project(b: P.Book) -> dict:
    proj = P.load_project(b)
    if not os.path.exists(P.project_path(b.id)):
        P.save_project(proj)                     # probe tags once, then read the JSON
    proj["progress"] = P.progress_of(b.id)
    proj["running"] = P.is_running(b.id)
    proj["queue_pos"] = P.queue_position(b.id)
    if proj["running"]:
        proj["status"] = "working"               # until the whole job (incl. auto-finish) is done
    elif proj["status"] in ("working", "queued") and not P.is_active(b.id):
        proj["status"] = "new"                   # app was closed mid-job
    return proj


@app.get("/")
def index():
    return send_from_directory(WEB, "index.html")


@app.get("/web/<path:name>")
def static_file(name):
    return send_from_directory(WEB, name)


@app.get("/api/state")
def state():
    books = []
    for b in _books().values():
        p = _project(b)
        books.append({k: p.get(k) for k in ("id", "name", "status", "files", "epub", "meta",
                                            "progress", "running", "output", "queue_pos")}
                     | {"flagged": sum(c["confidence"] in ("low", "check", "missing")
                                       for c in p.get("chapters", []))})
    library = sorted(
        ({"name": f, "size": os.path.getsize(os.path.join(P.LIBRARY, f)),
          "mtime": os.path.getmtime(os.path.join(P.LIBRARY, f)),
          "readalong": os.path.exists(P.readalong_path(f))}
         for f in os.listdir(P.LIBRARY) if f.lower().endswith(".m4b")),
        key=lambda x: -x["mtime"])
    return jsonify(root=P.ROOT, inbox=P.INBOX, books=books, library=library,
                   whisper=_whisper_available())


def _whisper_available() -> bool:
    import importlib.util
    return any(importlib.util.find_spec(m) for m in ("mlx_whisper", "faster_whisper"))


@app.get("/api/books/<book_id>")
def get_book(book_id):
    return jsonify(_project(_book(book_id)))


@app.post("/api/books/<book_id>/start")
def start(book_id):
    d = request.get_json(force=True)
    expect = d.get("expect")
    P.start(_book(book_id), d.get("mode", "smart"), d.get("meta") or {},
            int(expect) if str(expect or "").isdigit() else None, d.get("asin"))
    return jsonify(ok=True)


@app.post("/api/books/<book_id>/cancel")
def cancel(book_id):
    return jsonify(ok=P.cancel(book_id))


@app.post("/api/batch")
def batch():
    d = request.get_json(force=True)
    ids = P.start_batch(list(_books().values()), d.get("mode", "auto"), bool(d.get("auto_finish", True)),
                        bool(d.get("open_in_books")), bool(d.get("move_originals", True)),
                        smart_ok=_whisper_available())
    return jsonify(queued=ids)


@app.post("/api/books/<book_id>/audible-search")
def audible_search(book_id):
    """Search Audible's catalog. Each match gets the length difference from this book."""
    from . import lookup
    d = request.get_json(force=True)
    proj = P.load_project(_book(book_id))
    title = (d.get("title") or proj["meta"].get("title") or "").strip()
    author = (d.get("author") if d.get("author") is not None else proj["meta"].get("author", "")).strip()
    try:
        matches = lookup.search(title, author, d.get("region", "us"))
        if not matches and author:
            matches = lookup.search(title, "", d.get("region", "us"))     # author spelled differently?
    except lookup.LookupError_ as e:
        return jsonify(error=str(e)), 502
    mine = proj.get("duration") or proj.get("duration_est")
    out = []
    for m in matches:
        x = m.to_dict()
        x["diff_min"] = round(m.runtime_min - mine / 60) if (m.runtime_min and mine) else None
        out.append(x)
    # closest length first: the best hint that it's the same recording
    out.sort(key=lambda x: abs(x["diff_min"]) if x["diff_min"] is not None else 1e9)
    return jsonify(matches=out, duration=mine)


@app.put("/api/books/<book_id>/chapters")
def put_chapters(book_id):
    d = request.get_json(force=True)
    return jsonify(P.save_chapters(_book(book_id), d.get("chapters", []), d.get("meta")))


@app.post("/api/books/<book_id>/finish")
def finish(book_id):
    d = request.get_json(force=True)
    proj = P.finish(_book(book_id), bool(d.get("open_in_books")), bool(d.get("move_originals")))
    return jsonify(proj)


@app.post("/api/books/<book_id>/reset")
def reset(book_id):
    b = _book(book_id)
    if not P.is_running(b.id):
        shutil.rmtree(b.work, ignore_errors=True)
    return jsonify(ok=True)


@app.get("/api/books/<book_id>/audio")
def audio_file(book_id):
    proj = P.load_project(_book(book_id))
    if not proj.get("m4b") or not os.path.exists(proj["m4b"]):
        abort(404)
    return send_file(proj["m4b"], mimetype="audio/mp4", conditional=True)


# ---------- Library (finished books) + read-along ----------

def _lib_file(name: str) -> str:
    path = os.path.normpath(os.path.join(P.LIBRARY, name))       # no realpath: symlinks are fine
    if os.path.dirname(path) != os.path.normpath(P.LIBRARY) or not os.path.isfile(path):
        abort(404, "That book isn't in the Library anymore.")
    return path


@app.get("/api/library/<path:name>/info")
def library_info(name):
    from . import audio as A
    path = _lib_file(name)
    info = A.probe(path)
    ra = P.readalong_path(name)
    pos_file = os.path.splitext(ra)[0] + ".position"
    pos = float(open(pos_file).read() or 0) if os.path.exists(pos_file) else 0.0
    return jsonify(name=name, path=path, title=info.tags.get("title") or os.path.splitext(name)[0],
                   author=info.tags.get("artist", ""), duration=info.duration,
                   chapters=[{"start": s, "title": t} for s, t in info.chapters],
                   readalong=os.path.exists(ra), position=pos)


@app.get("/api/library/<path:name>/audio")
def library_audio(name):
    return send_file(_lib_file(name), mimetype="audio/mp4", conditional=True)


@app.get("/api/library/<path:name>/readalong")
def library_readalong(name):
    _lib_file(name)
    ra = P.readalong_path(name)
    if not os.path.exists(ra):
        abort(404, "No read-along for this book.")
    return send_file(ra, mimetype="application/json")


@app.put("/api/library/<path:name>/position")
def library_position(name):
    """Remember where you stopped listening (seconds)."""
    _lib_file(name)
    t = float(request.get_json(force=True).get("t", 0))
    pos_file = os.path.splitext(P.readalong_path(name))[0] + ".position"
    os.makedirs(os.path.dirname(pos_file), exist_ok=True)
    with open(pos_file, "w") as f:
        f.write(f"{max(0.0, t):.1f}")
    return jsonify(ok=True)


@app.post("/api/reveal")
def reveal():
    """Show a folder or file in Finder."""
    target = request.get_json(force=True).get("path") or P.INBOX
    target = os.path.realpath(target)
    if not target.startswith(os.path.realpath(P.ROOT)):
        abort(400)
    P.mac_open(["-R", target] if os.path.isfile(target) else [target])
    return jsonify(ok=True)


@app.post("/api/open-in-books")
def open_in_books():
    target = os.path.realpath(request.get_json(force=True)["path"])
    if not target.startswith(os.path.realpath(P.LIBRARY)):
        abort(400)
    P.mac_open(["-a", "Books", target])
    return jsonify(ok=True)


@app.errorhandler(404)
@app.errorhandler(400)
def err(e):
    return jsonify(error=getattr(e, "description", str(e))), e.code


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main():
    P.ensure_folders()
    port = _free_port()
    threading.Thread(target=lambda: app.run("127.0.0.1", port, threaded=True, use_reloader=False),
                     daemon=True).start()
    url = f"http://127.0.0.1:{port}/"
    try:
        import webview
    except ImportError:
        import time
        import webbrowser
        webbrowser.open(url)
        while True:
            time.sleep(3600)
    _mac_branding()
    webview.create_window("Audiobook Kit", url, width=1100, height=780, min_size=(820, 560))
    webview.start()


def _mac_branding():
    """The .app launches Python, so macOS would show Python's name and rocket icon.
    Swap in our own (best effort; harmless if it fails)."""
    try:
        from AppKit import NSApplication, NSImage
        from Foundation import NSBundle
        info = NSBundle.mainBundle().infoDictionary()
        info["CFBundleName"] = "Audiobook Kit"
        icon = os.environ.get("ABK_ICON")
        if icon and os.path.exists(icon):
            NSApplication.sharedApplication().setApplicationIconImage_(
                NSImage.alloc().initWithContentsOfFile_(icon))
    except Exception:
        pass


if __name__ == "__main__":
    main()
