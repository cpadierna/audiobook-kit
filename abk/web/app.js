// Audiobook Kit UI (Alpine.js). Talks to abk/app.py over a local HTTP API.

// Read-along data lives outside Alpine: thousands of paragraphs don't need to be reactive.
let RA = null;          // { paragraphs, para_off, total, duration, anchors }
let RA_EL = [];         // rendered <p> elements
let RA_CUR = -1;
const api = async (method, url, body) => {
  const r = await fetch(url, {
    method, headers: { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `HTTP ${r.status}`);
  return data;
};

document.addEventListener("alpine:init", () => {
  Alpine.data("kit", () => ({
    state: { books: [], library: [], inbox: "", root: "", whisper: true },
    current: null,          // full project for the open book
    chapters: [],           // editable copy of current.chapters
    setup: { mode: "smart", expect: "", asin: "" },
    look: { title: "", author: "", results: [], busy: false, error: "", searched: false },
    batchOpen: false,
    batch: { mode: "auto", auto_finish: true, open_in_books: false, move_originals: true },
    fin: { books: true, move: true },
    now: 0, playing: false, rate: 1,
    onlyFlagged: false, finishing: false, saveState: "", toast: "",
    _saveTimer: null, _key: 0,
    lib: null, follow: true, fontSize: 18, _lastPosSave: 0,

    async init() {
      await this.refresh();
      setInterval(() => this.tick(), 1000);
      window.addEventListener("keydown", (e) => {
        if (e.code === "Space" && !["INPUT", "SELECT", "TEXTAREA"].includes(e.target.tagName) && this.audioEl()) {
          e.preventDefault(); this.toggle();
        }
      });
    },

    async refresh() { this.state = await api("GET", "/api/state"); },

    async tick() {
      await this.refresh();
      if (!this.current) return;
      const summary = this.state.books.find((b) => b.id === this.current.id);
      if (!summary) {                         // moved out of the Inbox
        if (this.current.status !== "done") this.current = null;
        return;
      }
      if (["working", "queued"].includes(this.current.status) || summary.status !== this.current.status) {
        const p = await api("GET", `/api/books/${this.current.id}`);
        const wasBusy = ["working", "queued"].includes(this.current.status);
        this.current = { ...this.current, ...p };
        if (wasBusy && !["working", "queued"].includes(p.status)) this.loadChapters();
      }
    },

    async openBook(id) {
      await this.flushSave();
      this.closeLib();
      this.current = await api("GET", `/api/books/${id}`);
      this.setup = { mode: this.current.mode || "smart", expect: this.current.expect || "",
                     asin: this.current.asin || "" };
      this.look = { title: this.current.meta.title || "", author: this.current.meta.author || "",
                    results: [], busy: false, error: "", searched: false };
      if (this.setup.mode === "smart" && !this.state.whisper) this.setup.mode = "fast";
      this.loadChapters();
      this.now = 0; this.playing = false;
    },

    loadChapters() {
      this.chapters = (this.current.chapters || []).map((c) => ({ ...c, _k: ++this._key }));
    },

    async start() {
      await api("POST", `/api/books/${this.current.id}/start`,
                { mode: this.setup.mode, meta: this.current.meta, expect: this.setup.expect,
                  asin: this.setup.mode === "audible" ? this.setup.asin.trim() : null });
      this.current.status = "queued";
      this.current.progress = null;
    },

    async searchAudible() {
      this.look.busy = true; this.look.error = "";
      try {
        const r = await api("POST", `/api/books/${this.current.id}/audible-search`,
                            { title: this.look.title, author: this.look.author });
        this.look.results = r.matches;
        const close = r.matches.find((m) => m.diff_min !== null && Math.abs(m.diff_min) <= 2);
        if (close && !this.setup.asin) this.setup.asin = close.asin;
      } catch (e) { this.look.error = e.message; this.look.results = []; }
      this.look.busy = false; this.look.searched = true;
    },
    lenLabel(m) {
      if (m.runtime_min == null) return "length ?";
      const len = `${Math.floor(m.runtime_min / 60)}h ${m.runtime_min % 60}m`;
      if (m.diff_min == null) return len;
      if (Math.abs(m.diff_min) <= 1) return `${len} · same length`;
      return `${len} · ${m.diff_min > 0 ? "+" : ""}${m.diff_min} min`;
    },
    lenClass(m) {
      if (m.diff_min == null) return "";
      return Math.abs(m.diff_min) <= 2 ? "good" : Math.abs(m.diff_min) <= 10 ? "meh" : "bad";
    },

    async cancelQueued() {
      await api("POST", `/api/books/${this.current.id}/cancel`);
      this.current.status = "new";
    },
    get newCount() { return this.state.books.filter((b) => ["new", "error"].includes(b.status)).length; },
    async runBatch() {
      const r = await api("POST", "/api/batch", this.batch);
      this.batchOpen = false;
      this.flash(`Queued ${r.queued.length} book${r.queued.length === 1 ? "" : "s"}`);
      await this.refresh();
      if (this.current) await this.openBook(this.current.id);
    },

    async manual() {
      // Prepare the audio (converts MP3s if needed) with no detection, then go to review.
      await api("POST", `/api/books/${this.current.id}/start`,
                { mode: "tracks", meta: this.current.meta });
      this.current.status = "queued";
    },

    async redo() {
      if (!confirm("Start over with this book? Your chapter edits will be thrown away (the transcripts stay cached, so a re-run is quick).")) return;
      const keep = this.current.id;
      await api("POST", `/api/books/${keep}/reset`);
      await this.refresh();
      await this.openBook(keep);
    },

    // ---------- player (review screen or reader, whichever is showing) ----------
    audioEl() { return this.lib ? this.$refs.libaudio : this.$refs.audio; },
    toggle() { const a = this.audioEl(); if (!a) return; a.paused ? a.play() : a.pause(); },
    seek(t) { const a = this.audioEl(); if (a) { a.currentTime = Math.max(0, t); this.now = a.currentTime; } },
    skip(d) { this.seek(this.now + d); },
    playFrom(c) { this.seek(Math.max(0, c.start - 1)); this.$refs.audio.play(); },
    get playingIndex() {
      let k = -1;
      this.chapters.forEach((c, i) => { if (c.start <= this.now + 0.05) k = i; });
      return k;
    },

    // ---------- editing ----------
    isFlagged(c) { return ["low", "check", "missing"].includes(c.confidence); },
    get flaggedCount() { return this.chapters.filter((c) => this.isFlagged(c)).length; },
    confLabel(c) {
      return { high: "sure", medium: "likely", low: "check", check: "check", ok: "checked",
               manual: "added", missing: "missing" }[c.confidence] || c.confidence;
    },
    sort() { this.chapters.sort((a, b) => a.start - b.start); },
    nudge(c, d) { c.start = Math.max(0, +(c.start + d).toFixed(2)); this.sort(); this.dirty(); this.playFrom(c); },
    setTime(c, text) {
      const t = parseTime(text);
      if (t === null) { this.flash("Use a time like 1:23:45 or 83:45"); return; }
      c.start = t; this.sort(); this.dirty();
    },
    addAtNow() {
      const t = +this.now.toFixed(2);
      if (this.chapters.some((c) => Math.abs(c.start - t) < 1)) { this.flash("There's already a chapter there"); return; }
      this.chapters.push({ start: t, title: "New chapter", confidence: "manual",
                           method: "manual", evidence: "added by hand", _k: ++this._key });
      this.sort(); this.dirty();
    },
    remove(i) { this.chapters.splice(i, 1); this.dirty(); },
    renumber() {
      // "Part Two: Chapter 19" keeps "Part Two"; everything else becomes "Chapter N".
      this.chapters.forEach((c, i) => {
        const m = /^(Part|Book)\s+[^:]+:/i.exec(c.title);
        c.title = (m ? m[0] + " " : "") + `Chapter ${i + 1}`;
      });
      this.dirty();
    },
    dirty() {
      this.saveState = "Saving…";
      clearTimeout(this._saveTimer);
      this._saveTimer = setTimeout(() => this.flushSave(), 600);
    },
    async flushSave() {
      if (!this.current || !this._saveTimer) return;
      clearTimeout(this._saveTimer); this._saveTimer = null;
      const chapters = this.chapters.map(({ _k, ...c }) => c);
      await api("PUT", `/api/books/${this.current.id}/chapters`, { chapters, meta: this.current.meta });
      this.saveState = "Saved";
      setTimeout(() => { if (this.saveState === "Saved") this.saveState = ""; }, 1500);
    },

    async finish() {
      this.finishing = true;
      try {
        await this.flushSave();
        const p = await api("POST", `/api/books/${this.current.id}/finish`,
                            { open_in_books: this.fin.books, move_originals: this.fin.move });
        if (this.$refs.audio) this.$refs.audio.pause();
        this.current = { ...this.current, ...p };
        this.flash("Saved to Library");
        await this.refresh();
      } catch (e) { this.flash(e.message); }
      this.finishing = false;
    },

    // ---------- reader ----------
    async openLib(name) {
      await this.flushSave();
      if (this.$refs.audio) this.$refs.audio.pause();
      this.closeLib();
      this.current = null;
      this.lib = await api("GET", `/api/library/${encodeURIComponent(name)}/info`);
      this.now = this.lib.position || 0; this.follow = true;
      RA = null; RA_EL = []; RA_CUR = -1;
      this.$refs.pages.innerHTML = "";
      if (this.lib.readalong) {
        RA = await api("GET", `/api/library/${encodeURIComponent(name)}/readalong`);
        const esc = (t) => t.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
        this.$refs.pages.innerHTML = RA.paragraphs.map((p, i) => `<p data-i="${i}">${esc(p)}</p>`).join("");
        RA_EL = Array.from(this.$refs.pages.children);
        this.highlight(this.now, true);
      }
    },
    closeLib() {
      if (this.lib) { this.savePos(); this.$refs.libaudio?.pause(); }
      this.lib = null; RA = null; RA_EL = []; RA_CUR = -1;
    },
    libLoaded() { if (this.lib?.position) { this.$refs.libaudio.currentTime = this.lib.position; } },
    libTick() {
      const a = this.$refs.libaudio;
      this.now = a.currentTime;
      this.highlight(this.now);
      if (!a.paused && Date.now() - this._lastPosSave > 15000) this.savePos();
    },
    savePos() {
      if (!this.lib || !this.$refs.libaudio) return;
      this._lastPosSave = Date.now();
      this.lib.position = this.$refs.libaudio.currentTime;
      api("PUT", `/api/library/${encodeURIComponent(this.lib.name)}/position`, { t: this.lib.position }).catch(() => {});
    },
    highlight(t, instant) {
      if (!RA || !RA_EL.length) return;
      const i = paraAt(RA, timeToOffset(RA, t));
      if (i === RA_CUR) return;
      if (RA_CUR >= 0) RA_EL[RA_CUR]?.classList.remove("now");
      RA_CUR = i;
      RA_EL[i]?.classList.add("now");
      if (this.follow) this.scrollToCurrent(instant);
    },
    scrollToCurrent(instant) {
      RA_EL[RA_CUR]?.scrollIntoView({ block: "center", behavior: instant ? "auto" : "smooth" });
    },
    pageClick(e) {
      const p = e.target.closest("p[data-i]");
      if (!p || !RA || window.getSelection().toString()) return;
      this.seek(offsetToTime(RA, RA.para_off[+p.dataset.i] + 2));   // +2: land inside it, not on the edge
      this.follow = true;
      this.highlight(this.now);
    },
    currentChapterTitle() {
      const chs = this.lib?.chapters || [];
      let title = "Chapters";
      for (const c of chs) if (c.start <= this.now + 0.5) title = c.title;
      return title;
    },

    // ---------- misc ----------
    reveal(path) { api("POST", "/api/reveal", { path }); },
    openInBooks(path) { api("POST", "/api/open-in-books", { path }); },
    flash(msg) { this.toast = msg; setTimeout(() => (this.toast = ""), 2500); },
    statusLabel(b) {
      if (b.status === "working") return b.progress?.stage || "Working…";
      if (b.status === "queued") return `Queued · #${b.queue_pos || "…"}`;
      if (b.status === "review") return b.flagged ? `Review · ${b.flagged} to check` : "Ready to finish";
      return { new: "New", done: "Done", error: "Needs attention" }[b.status] || b.status;
    },
    hms: (t, tenths) => fmtTime(t, tenths),
    mb: (n) => (n / 1048576).toFixed(0) + " MB",
    basename: (p) => (p || "").split("/").pop(),
  }));
});

function fmtTime(t, tenths) {
  if (t == null || isNaN(t)) return "–";
  const s = Math.max(0, t), h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
  const sec = tenths ? (s % 60).toFixed(1).padStart(4, "0") : String(Math.floor(s % 60)).padStart(2, "0");
  return `${h}:${String(m).padStart(2, "0")}:${sec}`;
}

function parseTime(text) {
  const parts = String(text).trim().split(":").map((x) => x.trim());
  if (!parts.length || parts.some((x) => x === "" || isNaN(+x))) return null;
  return parts.reduce((acc, x) => acc * 60 + +x, 0);
}

// time <-> text position, piecewise linear between anchors (same as abk/readalong.py)
function timeToOffset(ra, t) {
  const A = ra.anchors;
  if (!A.length) return ra.total * t / Math.max(1, ra.duration);
  if (t <= A[0][0]) return Math.max(0, A[0][1] - (A[0][0] - t) * (A[0][1] / Math.max(1, A[0][0])));
  const L = A[A.length - 1];
  if (t >= L[0]) return Math.min(ra.total, L[1] + (t - L[0]) * (ra.total - L[1]) / Math.max(1, ra.duration - L[0]));
  let lo = 0, hi = A.length - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; (A[m][0] <= t ? (lo = m) : (hi = m)); }
  const [t0, o0] = A[lo], [t1, o1] = A[hi];
  return o0 + (o1 - o0) * (t - t0) / Math.max(1e-6, t1 - t0);
}
function offsetToTime(ra, off) {
  const A = ra.anchors;
  if (!A.length) return ra.duration * off / Math.max(1, ra.total);
  if (off <= A[0][1]) return Math.max(0, A[0][0] * off / Math.max(1, A[0][1]));
  const L = A[A.length - 1];
  if (off >= L[1]) return L[0] + (off - L[1]) * (ra.duration - L[0]) / Math.max(1, ra.total - L[1]);
  let lo = 0, hi = A.length - 1;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; (A[m][1] <= off ? (lo = m) : (hi = m)); }
  const [t0, o0] = A[lo], [t1, o1] = A[hi];
  return t0 + (t1 - t0) * (off - o0) / Math.max(1e-6, o1 - o0);
}
function paraAt(ra, off) {
  const P = ra.para_off;
  let lo = 0, hi = P.length - 1;
  if (off >= P[hi]) return hi;
  while (hi - lo > 1) { const m = (lo + hi) >> 1; (P[m] <= off ? (lo = m) : (hi = m)); }
  return lo;
}
