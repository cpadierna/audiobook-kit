<p align="center"><img src="assets/icon.png" width="128" alt=""></p>

# Audiobook Kit

A Mac app that turns your audiobook files into one clean, chaptered `.m4b` for Apple Books.

- **MP3s → one M4B.** Drop in a folder of 40 MP3s and get one file with cover art, title, author and narrator.
- **Finds the chapters for you**, on your Mac with no account and no AI service:
  speech recognition listens after each pause and matches what it hears to the book's EPUB.
- **Review screen** to play from any chapter, nudge it, rename it or add one by hand.
- **Online lookup** of Audible's chapter list for the same edition, lined up to your file.
- **Batch mode**: queue every new book and let it run overnight.
- **Read-along**: listen with the EPUB's text highlighted and following along.

Apple Silicon Macs (M1 or newer), macOS 15 Sequoia or later. Use it with audiobooks you own.

## Install

1. Download **`AudiobookKit-x.y.z.dmg`** from [Releases](https://github.com/cpadierna/audiobook-kit/releases/latest).
2. Open it and drag **Audiobook Kit** into **Applications**.
3. Open Audiobook Kit. The first time, macOS says it can't verify the developer, because this is a
   free personal project and isn't signed through Apple's paid developer program. To allow it once:
   - Open **System Settings → Privacy & Security**, scroll down, and click **Open Anyway** next to
     "Audiobook Kit was blocked". Confirm with your password. After that it opens normally.
   - If there's no Open Anyway button, run this once in Terminal:
     `xattr -dr com.apple.quarantine "/Applications/Audiobook Kit.app"`

The first time you use **Smart** detection, the app downloads its speech model (about 500 MB). After that it works offline.

## Use

The app creates a folder, `~/Audiobooks/`:

| folder | |
|---|---|
| `Inbox/` | **drop books here**, one folder per book with its MP3s or M4B, plus the EPUB and a cover image if you have them |
| `Library/` | finished `.m4b` files |
| `Originals/` | source files, moved here after finishing (optional) |

Pick a book on the left, check the title and author, and choose how to find chapters:

| mode | how it works | |
|---|---|---|
| **Smart** | listens a few seconds after every pause (Whisper, on your Mac) and matches it to the EPUB. Also builds the read-along | best with an EPUB |
| **Fast** | pause lengths only, no speech recognition | about a minute |
| **Online lookup** | Audible's chapter list, shifted until its chapter starts land on real pauses in your file. Refuses if it's a different recording | needs internet |
| **Keep existing** | the file's own chapters, or one per MP3 | |

Then review: flagged chapters are highlighted. Play from any row, nudge ±1 s, type a time,
rename, delete, or add a chapter where the player is. Click **Finish** and the book goes to
Library and, if you like, straight into Books (and from there to your iPhone and iPad).

**Read-along**: click a finished book in Library to listen with the text highlighted. Click any
paragraph to jump there. It remembers where you stopped. Read-along is made when you use
Smart with the book's EPUB in its folder.

**Privacy**: everything runs on your Mac. Only Online lookup goes online (it sends the title and
author to Audible's catalog and the book's ID to [Audnexus](https://audnex.us)).

---

## For developers

The app is Python: a small Flask server (`abk/app.py`) shown in a native window by
[pywebview](https://pywebview.flowrl.com), with the UI in `abk/web/` (Alpine.js).

### Run from source

```bash
brew install python@3.12 ffmpeg
bash install.sh            # venv, packages, ~/Audiobooks, and ~/Applications/Audiobook Kit.app
.venv/bin/python -m pytest -q
```

`install.sh` builds a small `.app` that runs your checkout, so code edits apply on the next launch.
The same steps also work from the command line:

```bash
.venv/bin/abk convert  "~/Downloads/Some Book/" --author "Someone"   # MP3 folder -> Some Book.m4b
.venv/bin/abk chapters "Some Book.m4b" --epub "Some Book.epub"       # -> Some Book.chapters.json
.venv/bin/abk write    "Some Book.m4b"                               # -> "Some Book (chapters).m4b"
```

### Releasing

`packaging/build_app.sh` builds a self-contained app: a portable Python
([python-build-standalone](https://github.com/astral-sh/python-build-standalone) via `uv`) with
everything installed, static `ffmpeg`/`ffprobe`, a launcher, ad-hoc signing, then a `.dmg`. It also
runs the test suite against the bundled Python and ffmpeg.

GitHub Actions (`.github/workflows/release.yml`) runs it on an Apple Silicon runner. To release:

1. Bump `version` in `pyproject.toml` (and `abk/__init__.py`), commit, push.
2. Tag the commit `v1.2.3` and push the tag. Actions builds the `.dmg` and attaches it to a new release.

The Actions tab's **Run workflow** button builds one without releasing (download it from the run).
To build locally: `brew install uv && bash packaging/build_app.sh`.

### How chapter detection works

1. **Pauses.** ffmpeg's `silencedetect` scans the whole book once (about a minute for 12 hours).
   Gaps of 2 s or more, plus shorter ones in the first 5 minutes (chapter 1 often follows the
   credits closely), are *candidates*.
2. **Transcripts.** Whisper transcribes 15 s after each candidate (about 100 short clips, not the whole book).
   They're cached per book, so re-runs are quick.
3. **Deciding**, best method first:
   - **EPUB alignment.** Each chapter's opening words from the ebook are fuzzy-matched against
     every transcript, and a small dynamic program (like `diff`) picks the best in-order
     assignment. Chapters with no clear pause get a finer search where their share of the text
     says they should be. EPUBs that leave chapters out of their table of contents get those
     filled in from pauses as long as the matched chapters' pauses, marked `check`.
   - **Spoken headings.** Three or more candidates starting with "Chapter…/Part…".
   - **Pause length.** Short/long split by Otsu's method. The very longest gaps are often old
     CD disc changes and are marked `low`.
4. **Review.** Every chapter shows its confidence and the words heard there.

**Online lookup** slides Audible's chapter list ±3 minutes in 0.1 s steps and keeps the offset
where the most chapter starts fall on a detected pause. Under 60% means a different recording,
so it says so instead of guessing.

**Read-along** finds each transcript in the EPUB text (normalised, fuzzy) to get
(time, text position) anchors at most 2 minutes apart, keeps the longest consistent run, and
interpolates between them.

| file | |
|---|---|
| `abk/audio.py` | ffprobe/ffmpeg: duration, chapters, pause scan, clips |
| `abk/transcribe.py` | Whisper backends (mlx-whisper, faster-whisper) |
| `abk/epub.py` | EPUB → chapters, opening words, paragraphs |
| `abk/detect.py` | chapter decision logic |
| `abk/lookup.py` | Audible search, Audnexus chapters, offset fitting |
| `abk/readalong.py` | transcript → text anchors, time ↔ text mapping |
| `abk/convert.py` | MP3 folder → M4B: order, tags, cover, encode |
| `abk/write.py` | write chapter markers (audio copied, not re-encoded) |
| `abk/pipeline.py` | Inbox, per-book state, job queue (app + CLI) |
| `abk/app.py`, `abk/web/` | the desktop app |
| `abk/cli.py` | the `abk` command |
| `install.sh` | run-from-source setup |
| `packaging/build_app.sh` | self-contained app + `.dmg` |

## License

MIT, see [LICENSE](LICENSE). Bundled components and their licenses are in
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
