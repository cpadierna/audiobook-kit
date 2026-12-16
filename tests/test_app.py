"""The app's API end to end: Inbox -> convert -> detect -> edit -> finish, in a temp ~/Audiobooks."""
import json
import shutil
import subprocess
import time

import pytest

pytestmark = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def tone(path, seconds, freq, title):
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency={freq}:duration={seconds}",
                    "-metadata", "album=Test Book", "-metadata", "artist=Ann Author", "-metadata", f"title={title}",
                    "-c:a", "libmp3lame", str(path)], check=True)


@pytest.fixture
def client(tmp_path, monkeypatch):
    import abk.pipeline as P
    import abk.app as A
    root = tmp_path / "Audiobooks"
    for name, sub in (("ROOT", ""), ("INBOX", "Inbox"), ("LIBRARY", "Library"),
                      ("ORIGINALS", "Originals"), ("WORK", ".work")):
        monkeypatch.setattr(P, name, str(root / sub) if sub else str(root))
    monkeypatch.setattr(P, "notify", lambda *a: None)
    monkeypatch.setattr(P, "_keep_awake", lambda on: None)
    opened = []
    monkeypatch.setattr(P, "mac_open", opened.append)                # no Finder / Books in tests
    P.ensure_folders()
    book = tmp_path / "Audiobooks" / "Inbox" / "Test Book"
    book.mkdir()
    for i in range(1, 4):
        tone(book / f"{i:02d} Part {i}.mp3", 3 + i, 200 * i, f"Part {i}")
    return A.app.test_client(), P, root


def wait(c, bid):
    for _ in range(200):
        p = c.get(f"/api/books/{bid}").get_json()
        if p["status"] not in ("working", "queued"):
            return p
        time.sleep(0.1)
    raise AssertionError("job never finished")


def test_full_flow(client):
    c, P, root = client
    st = c.get("/api/state").get_json()
    assert [b["name"] for b in st["books"]] == ["Test Book"]
    bid = st["books"][0]["id"]
    proj = c.get(f"/api/books/{bid}").get_json()
    assert proj["meta"]["title"] == "Test Book" and proj["meta"]["author"] == "Ann Author"
    assert proj["existing_chapters"] == 3
    assert proj["mode"] == "smart"          # short, even files look like CD tracks -> detect

    c.post(f"/api/books/{bid}/start", json={"mode": "tracks", "meta": {"narrator": "Ned Reader"}})
    p = wait(c, bid)
    assert p["status"] == "review", p.get("error")
    assert [ch["title"] for ch in p["chapters"]] == ["Part 1", "Part 2", "Part 3"]

    # audio streams with range support (needed for seeking in the player)
    r = c.get(f"/api/books/{bid}/audio", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206 and len(r.data) == 100

    # edit: rename one, add one by hand, delete one
    chs = p["chapters"]
    chs[0]["title"] = "Opening"
    chs.append({"start": 9.5, "title": "Added", "confidence": "manual"})
    del chs[1]
    p = c.put(f"/api/books/{bid}/chapters", json={"chapters": chs}).get_json()
    assert [ch["title"] for ch in p["chapters"]] == ["Opening", "Part 3", "Added"] or \
           [ch["title"] for ch in p["chapters"]] == ["Opening", "Added", "Part 3"]

    p = c.post(f"/api/books/{bid}/finish", json={"open_in_books": True, "move_originals": True}).get_json()
    assert p["status"] == "done" and p["output"].endswith("Library/Test Book.m4b")
    out = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_chapters", "-show_format", "-of", "json",
                                     p["output"]], capture_output=True, text=True).stdout)
    assert len(out["chapters"]) == 3
    tags = {k.lower(): v for k, v in out["format"]["tags"].items()}
    assert tags["composer"] == "Ned Reader" and tags["artist"] == "Ann Author"
    st = c.get("/api/state").get_json()
    assert st["books"] == [] and st["library"][0]["name"] == "Test Book.m4b"   # moved out, in Library


def test_fast_mode(client):
    c, P, root = client
    bid = c.get("/api/state").get_json()["books"][0]["id"]
    c.post(f"/api/books/{bid}/start", json={"mode": "fast"})
    p = wait(c, bid)
    assert p["status"] == "review", p.get("error")
    assert p["chapters"] and p["chapters"][0]["start"] == 0


def test_batch_queue_auto_finish(client, tmp_path):
    c, P, root = client
    # a second book: an M4B whose chapters are already fine
    other = root / "Inbox" / "Second Book"
    other.mkdir()
    tone(other / "a.mp3", 4, 300, "One")
    tone(other / "b.mp3", 4, 500, "Two")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(other / "a.mp3"), "-i", str(other / "b.mp3"),
                    "-filter_complex", "concat=n=2:v=0:a=1", "-c:a", "aac", str(other / "Second Book.m4b")],
                   check=True)
    (other / "a.mp3").unlink()
    (other / "b.mp3").unlink()

    r = c.post("/api/batch", json={"mode": "fast", "auto_finish": True, "move_originals": False}).get_json()
    assert sorted(r["queued"]) == ["second-book", "test-book"]
    st = c.get("/api/state").get_json()
    assert all(b["status"] in ("queued", "working", "review") for b in st["books"])
    for bid in r["queued"]:
        wait(c, bid)
    # Fast mode on pause-less tones gives one 'low' chapter -> left for review, not finished
    st = {b["id"]: b for b in c.get("/api/state").get_json()["books"]}
    assert st["test-book"]["status"] == "review"
    # running a batch again doesn't re-queue books already in review
    assert c.post("/api/batch", json={"mode": "fast"}).get_json()["queued"] == []


def test_batch_finishes_clean_books(client):
    c, P, root = client
    # 'tracks' mode on the 3-file book: nothing flagged -> finished automatically
    r = c.post("/api/batch", json={"mode": "tracks", "auto_finish": True, "move_originals": False}).get_json()
    wait(c, r["queued"][0])
    p = c.get(f"/api/books/{r['queued'][0]}").get_json()
    assert p["status"] == "done" and p["output"].endswith("Test Book.m4b")


def test_cancel_queued(client, monkeypatch):
    c, P, root = client
    gate = __import__("threading").Event()
    real_run = P._run
    monkeypatch.setattr(P, "_run", lambda b, p: (gate.wait(5), real_run(b, p)))
    other = root / "Inbox" / "Other"
    other.mkdir()
    tone(other / "x.mp3", 3, 300, "X")
    c.post("/api/batch", json={"mode": "tracks"})
    time.sleep(0.3)
    st = {b["id"]: b for b in c.get("/api/state").get_json()["books"]}
    waiting = [k for k, b in st.items() if b["queue_pos"]]
    assert len(waiting) == 1
    assert c.post(f"/api/books/{waiting[0]}/cancel").get_json()["ok"]
    gate.set()
    st = {b["id"]: b for b in c.get("/api/state").get_json()["books"]}
    assert st[waiting[0]]["status"] == "new"


def test_library_reader_endpoints(client):
    c, P, root = client
    bid = c.get("/api/state").get_json()["books"][0]["id"]
    c.post(f"/api/books/{bid}/start", json={"mode": "tracks"})
    wait(c, bid)
    work = root / ".work" / bid
    (work / "readalong.json").write_text(json.dumps(
        {"version": 1, "paragraphs": ["One.", "Two."], "para_off": [0, 4], "total": 8, "duration": 15, "anchors": []}))
    p = c.post(f"/api/books/{bid}/finish", json={"move_originals": False}).get_json()
    name = p["output"].split("/")[-1]
    lib = c.get("/api/state").get_json()["library"]
    assert lib[0]["name"] == name and lib[0]["readalong"] is True
    info = c.get(f"/api/library/{name}/info").get_json()
    assert info["readalong"] and len(info["chapters"]) == 3 and info["position"] == 0
    assert c.get(f"/api/library/{name}/readalong").get_json()["paragraphs"] == ["One.", "Two."]
    r = c.get(f"/api/library/{name}/audio", headers={"Range": "bytes=0-9"})
    assert r.status_code == 206
    c.put(f"/api/library/{name}/position", json={"t": 7.25})
    assert c.get(f"/api/library/{name}/info").get_json()["position"] == 7.2 or \
           c.get(f"/api/library/{name}/info").get_json()["position"] == 7.3
    assert c.get("/api/library/../../etc/passwd/info").status_code == 404     # stays inside Library
