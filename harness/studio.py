"""Studio: the poster, PDF and presentation editor's shared document.

One scene per open file, held here, edited by both the person on the canvas and any agent through the tools. Nobody
saves over anybody: every edit, whoever makes it, is a small set of operations applied to the one scene under a lock,
gets the next revision number (`rev`) and a line in the changelog saying who changed what.

- The scene is plain JSON in points with the origin at the top left: pages, each with its elements bottom to top
  (stable readable ids like `el_title`, `s2_chart1`) and, for slides, its animation timeline.
- An agent reads it with `get_state`, which also returns exactly what the person changed since that agent last looked,
  and edits with `apply_ops(base_rev, ops)`. If the person touched any element those operations touch after
  `base_rev`, nothing is applied and the answer is a conflict carrying the person's edits (HTTP 409); operations on
  other elements go through and the answer still lists what was changed underneath. So an agent can never put an
  element back where it remembered it.
- Every commit is pushed to the open canvases (the app's event stream, type "studio"), and can be undone in one step.
- The file itself (.pdf or .pptx) is written by the worker (studio_worker.py, a Python with PyMuPDF and python-pptx:
  this module is standard library only) a moment after the last edit, from the original file plus the scene.

State per file: KCH_HOME/studio/<key>/ (state.json, log.jsonl, the original, the worker's base copy, assets, renders).
HTTP: http_get / http_post below (/api/studio/...). Agent tools: TOOLS and tool_call (servers/agents.py, tools/studio.py)."""
import base64
import copy
import difflib
import hashlib
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config, osutil

ROOT = config.DATA / "studio"
APP = Path(__file__).resolve().parent
AUTOSAVE_S = 1.2
LOG_KEEP = 400                                  # commits kept in memory per document (all of them stay in log.jsonl)
UNDO_KEEP = 200
TEXT_FIELDS = ("paras", "text", "font", "size", "color", "b", "i", "u", "align", "valign", "lh", "ls", "list", "pad", "wrap", "fit")
GEOM = ("x", "y", "w", "h")


def human():
    """The name the person's own edits are recorded under (profile: "studio": {"user": "..."})."""
    try:
        return str((config.peek().get("studio") or {}).get("user") or "user")
    except Exception:
        return "user"


def norm(path):
    return os.path.normcase(os.path.normpath(str(path)))


def key_of(path):
    return hashlib.sha1(norm(path).encode("utf-8")).hexdigest()[:16]


def kind_of(path):
    return "pptx" if str(path).lower().endswith(".pptx") else "pdf"


class Conflict(Exception):
    def __init__(self, payload):
        super().__init__(payload.get("error") or "conflict")
        self.payload = payload


class StudioError(ValueError):
    pass


# ------------------------------------------------------------------------------------------------ the worker
class Worker:
    """The one helper process with the PDF and PowerPoint libraries; requests go one at a time."""

    def __init__(self):
        self.proc = None
        self.lock = threading.Lock()
        self.n = 0
        self.python = None
        self.error = None
        self.out = queue.Queue()

    def find_python(self, start=False):
        """A Python that can import PyMuPDF and python-pptx: the configured one, the Studio's own venv, this one, or
        the first `python` on PATH that has them."""
        if not start and self.python and Path(self.python).exists():
            return self.python
        cands = []
        cfg = (config.peek().get("studio") or {}) if hasattr(config, "peek") else {}
        for c in (os.environ.get("KCH_STUDIO_PYTHON"), cfg.get("python")):
            if c:
                cands.append(config.expand(c) if hasattr(config, "expand") else Path(c))
        cands.append(osutil.venv_python(config.TOOLS / "studio-venv"))
        cache = ROOT / "python.json"
        try:
            cached = json.loads(cache.read_text(encoding="utf-8")).get("python")
            if cached:
                cands.append(Path(cached))
        except (OSError, ValueError):
            pass
        cands.append(Path(sys.executable).with_name("python.exe" if osutil.WINDOWS else "python3"))
        cands.append(Path(sys.executable))
        import shutil as _sh
        for name in ("python", "python3", "py"):
            w = _sh.which(name)
            if w:
                cands.append(Path(w))
        if self.python:
            cands.insert(0, self.python)
        seen = set()
        for c in cands:
            c = str(c)
            if not c or c in seen or not Path(c).exists():
                continue
            seen.add(c)
            try:
                if start:
                    # Probe the actual worker. A separate import check doubles the cost of opening the first file.
                    self._launch(c)
                    self.proc.stdin.write(b'{"id":0,"op":"ping"}\n')
                    self.proc.stdin.flush()
                    result = self.out.get(timeout=40)
                    if not result or not result.get("ok") or not result.get("pptx"):
                        self._discard()
                        continue
                else:
                    r = subprocess.run([c, "-X", "utf8", "-c", "import pymupdf, pptx, lxml; print('ok')"], capture_output=True,
                                       text=True, timeout=40, **osutil.hidden())
                    if r.returncode or "ok" not in r.stdout:
                        continue
            except (OSError, subprocess.SubprocessError, queue.Empty):
                if start:
                    self._discard()
                continue
            self.python = c
            try:
                ROOT.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps({"python": c}), encoding="utf-8")
            except OSError:
                pass
            return c
        raise StudioError("The Studio needs a Python with PyMuPDF and python-pptx (python install.py --with-studio sets one up, "
                          "or pip install pymupdf python-pptx).")

    def _launch(self, py):
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        self.proc = subprocess.Popen([py, "-X", "utf8", str(APP / "studio_worker.py")], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=env, **osutil.hidden())
        self.out = queue.Queue()
        proc, out = self.proc, self.out

        def read():
            for raw in proc.stdout:
                try:
                    out.put(json.loads(raw.decode("utf-8")))
                except ValueError:
                    continue
            out.put(None)
        threading.Thread(target=read, daemon=True, name="studio-worker-out").start()

    def call(self, op, timeout=120, **args):
        with self.lock:
            for attempt in (0, 1):
                if self.proc is None or self.proc.poll() is not None:
                    self.find_python(start=True)
                self.n += 1
                rid = self.n
                try:
                    self.proc.stdin.write((json.dumps({"id": rid, "op": op, "cache": str(ROOT), **args}, ensure_ascii=False) + "\n").encode("utf-8"))
                    self.proc.stdin.flush()
                except OSError:
                    self.proc = None
                    if attempt:
                        raise StudioError("The Studio's file worker stopped.")
                    continue
                end = time.time() + timeout
                while True:
                    try:
                        msg = self.out.get(timeout=max(0.1, end - time.time()))
                    except queue.Empty:
                        try:
                            self.proc.kill()
                        except OSError:
                            pass
                        self.proc = None
                        raise StudioError(f"The Studio's file worker took too long ({op}).")
                    if msg is None:
                        self.proc = None
                        break
                    if msg.get("id") == rid:
                        if msg.get("error"):
                            raise StudioError(msg["error"])
                        return msg
                if attempt:
                    raise StudioError("The Studio's file worker stopped.")
        raise StudioError("The Studio's file worker stopped.")

    def _discard(self):
        proc, self.proc = self.proc, None
        if proc is not None:
            try:
                proc.stdin.close()
            except OSError:
                pass
            if proc.poll() is None:
                try:
                    proc.terminate()
                except OSError:
                    pass

    def stop(self):
        with self.lock:
            self._discard()


worker = Worker()


# ------------------------------------------------------------------------------------------------ scene helpers
def paras_of(el):
    ps = el.get("paras")
    if isinstance(ps, list) and ps:
        return ps
    t = el.get("text")
    if isinstance(t, str) and t:
        return [{"r": [{"t": line}]} for line in t.split("\n")]
    return []


def plain(el):
    out = []
    for p in paras_of(el):
        if isinstance(p, str):
            out.append(p)
        else:
            out.append("".join(str((r if isinstance(r, dict) else {"t": r}).get("t", "")) for r in (p.get("r") or [])).replace("\v", "\n"))
    return "\n".join(out)


def text_to_paras(text, old):
    """Plain text as paragraphs that keep each old paragraph's own settings and the look of its first run."""
    old = [p for p in (old or []) if isinstance(p, dict)]
    out = []
    for k, line in enumerate(str(text).split("\n")):
        src = old[min(k, len(old) - 1)] if old else {}
        para = {kk: vv for kk, vv in src.items() if kk != "r"}
        first = next((r for r in (src.get("r") or []) if isinstance(r, dict)), {})
        para["r"] = [{**{kk: vv for kk, vv in first.items() if kk != "t"}, "t": line}]
        out.append(para)
    return out


def slug(text, n=20):
    words = re.findall(r"[A-Za-z0-9]+", str(text or "").lower())
    out = ""
    for w in words[:3]:
        if len(out) + len(w) + 1 > n:
            break
        out += ("_" if out else "") + w
    return out


def rnd(v):
    return round(float(v), 2)


def bbox(els):
    xs0, ys0, xs1, ys1 = [], [], [], []
    for e in els:
        x, y, w, h = float(e.get("x") or 0), float(e.get("y") or 0), float(e.get("w") or 0), float(e.get("h") or 0)
        xs0.append(x)
        ys0.append(y)
        xs1.append(x + w)
        ys1.append(y + h)
    return (min(xs0), min(ys0), max(xs1), max(ys1)) if els else (0, 0, 0, 0)


PRESETS = {"a0-landscape": (3370.39, 2383.94), "a0-portrait": (2383.94, 3370.39), "a1-landscape": (2383.94, 1683.78), "a1-portrait": (1683.78, 2383.94),
           "a2-landscape": (1683.78, 1190.55), "a2-portrait": (1190.55, 1683.78), "a3-landscape": (1190.55, 841.89), "a3-portrait": (841.89, 1190.55),
           "a4-landscape": (841.89, 595.28), "a4-portrait": (595.28, 841.89), "letter-portrait": (612, 792), "letter-landscape": (792, 612),
           "16:9": (960, 540), "4:3": (720, 540), "16:10": (960, 600),
           "instagram-square": (810, 810), "instagram-portrait": (810, 1012.5), "instagram-story": (810, 1440), "social-wide": (900, 506.25)}


def template(kind, preset, name, title=None):
    """The scene of a new document: "blank", "academic" (a scientific poster) or "talk" (a title and a content slide)."""
    w, h = PRESETS.get(preset, PRESETS["a0-landscape" if kind == "pdf" else "16:9"])
    title = title or "Title of the work"
    if kind == "pptx":
        u = h / 540.0
        s1 = {"id": "s1", "w": w, "h": h, "bg": "#101820", "anims": [], "els": [
            {"id": "s1_accent", "t": "shape", "shape": "rect", "x": 0, "y": h - 14 * u, "w": w, "h": 14 * u, "fill": "#c1121f"},
            {"id": "s1_title", "t": "text", "x": 60 * u, "y": 170 * u, "w": w - 120 * u, "h": 110 * u, "text": title, "font": "Calibri", "size": rnd(54 * u), "b": True,
             "color": "#ffffff", "valign": "bottom"},
            {"id": "s1_subtitle", "t": "text", "x": 60 * u, "y": 292 * u, "w": w - 120 * u, "h": 60 * u, "text": "Name · Course · Date", "font": "Calibri", "size": rnd(24 * u),
             "color": "#c9ced6"}]}
        if name == "blank":
            s1 = {"id": "s1", "w": w, "h": h, "bg": "#ffffff", "anims": [], "els": []}
            return {"v": 1, "kind": "pptx", "unit": "pt", "pages": [s1]}
        s2 = {"id": "s2", "w": w, "h": h, "bg": "#ffffff", "anims": [], "els": [
            {"id": "s2_title", "t": "text", "x": 50 * u, "y": 34 * u, "w": w - 100 * u, "h": 70 * u, "text": "One idea per slide", "font": "Calibri", "size": rnd(38 * u), "b": True,
             "color": "#101820", "valign": "middle"},
            {"id": "s2_rule", "t": "shape", "shape": "rect", "x": 50 * u, "y": 108 * u, "w": 90 * u, "h": 5 * u, "fill": "#c1121f"},
            {"id": "s2_body", "t": "text", "x": 50 * u, "y": 136 * u, "w": w * 0.5 - 70 * u, "h": 300 * u, "font": "Calibri", "size": rnd(22 * u), "color": "#2b2f36", "lh": 1.35,
             "paras": [{"r": [{"t": "First point, in a few words"}], "list": "bullet"}, {"r": [{"t": "Second point"}], "list": "bullet"},
                       {"r": [{"t": "Third point"}], "list": "bullet"}]},
            {"id": "s2_figure", "t": "shape", "shape": "rect", "radius": 10 * u, "x": w * 0.5 + 10 * u, "y": 136 * u, "w": w * 0.5 - 60 * u, "h": 300 * u, "fill": "#eef1f5",
             "stroke": "#c5cbd3", "sw": 1, "text": "Figure", "font": "Calibri", "size": rnd(20 * u), "color": "#8a919c", "align": "center", "valign": "middle"}]}
        for pg in (s1, s2):
            for e in pg["els"]:
                for k in GEOM:
                    e[k] = rnd(e[k])
        return {"v": 1, "kind": "pptx", "unit": "pt", "pages": [s1, s2]}
    pg = {"id": "p1", "w": rnd(w), "h": rnd(h), "bg": "#ffffff", "els": []}
    if name != "blank":
        u = min(w, h) / 2384.0                                 # sizes are written for A0 and scale down
        m = 70 * u
        head = 330 * u
        els = pg["els"]
        els.append({"id": "el_header", "t": "shape", "shape": "rect", "x": 0, "y": 0, "w": w, "h": head, "fill": "#101f4b"})
        els.append({"id": "el_title", "t": "text", "x": m, "y": 44 * u, "w": w - 2 * m, "h": 150 * u, "text": title, "font": "Arial", "size": rnd(112 * u), "b": True,
                    "color": "#ffffff", "valign": "middle"})
        els.append({"id": "el_authors", "t": "text", "x": m, "y": 206 * u, "w": w - 2 * m, "h": 90 * u, "text": "Author One, Author Two · Department, University · author@example.edu",
                    "font": "Arial", "size": rnd(40 * u), "color": "#dce5f7", "valign": "middle"})
        cols = 3 if w >= h else 2
        gap = 50 * u
        cw = (w - 2 * m - (cols - 1) * gap) / cols
        top = head + 60 * u
        ch = h - top - m
        sections = [("Introduction", "Why this matters, in three or four short sentences. One clear question at the end."),
                    ("Methods", "Who or what was studied, and how. A diagram says it faster than a paragraph."),
                    ("Results", "The main finding first. One figure per point, each with a one-line caption."),
                    ("Conclusions", "What it means and what comes next, as two or three short points."),
                    ("References", "1. Author A, et al. Journal (Year).\n2. Author B, et al. Journal (Year).")]
        per_col = [sections[:2], sections[2:3], sections[3:]] if cols == 3 else [sections[:3], sections[3:]]
        for c, group in enumerate(per_col):
            x = m + c * (cw + gap)
            els.append({"id": f"el_col{c + 1}", "t": "shape", "shape": "rect", "radius": 24 * u, "x": x, "y": top, "w": cw, "h": ch, "fill": "#f3f5f9"})
            y = top + 36 * u
            share = (ch - 36 * u) / len(group)
            for name_, body in group:
                sid = slug(name_)
                els.append({"id": f"el_{sid}_heading", "t": "text", "x": x + 36 * u, "y": y, "w": cw - 72 * u, "h": 74 * u, "text": name_, "font": "Arial", "size": rnd(54 * u),
                            "b": True, "color": "#101f4b", "valign": "middle"})
                els.append({"id": f"el_{sid}_rule", "t": "shape", "shape": "rect", "x": x + 36 * u, "y": y + 80 * u, "w": 120 * u, "h": 8 * u, "fill": "#c1121f"})
                fig = name_ in ("Methods", "Results")
                text_h = (share - 130 * u) * (0.3 if fig else 0.9)
                els.append({"id": f"el_{sid}_text", "t": "text", "x": x + 36 * u, "y": y + 110 * u, "w": cw - 72 * u, "h": text_h, "text": body, "font": "Arial",
                            "size": rnd(32 * u), "color": "#1f2733", "lh": 1.35})
                if fig:
                    fy = y + 110 * u + text_h + 20 * u
                    fh = share - 130 * u - text_h - 110 * u
                    els.append({"id": f"el_{sid}_figure", "t": "shape", "shape": "rect", "radius": 14 * u, "x": x + 36 * u, "y": fy, "w": cw - 72 * u, "h": fh, "fill": "#ffffff",
                                "stroke": "#c5cbd3", "sw": rnd(2 * u), "text": "Figure", "font": "Arial", "size": rnd(34 * u), "color": "#8a919c", "align": "center", "valign": "middle"})
                    els.append({"id": f"el_{sid}_caption", "t": "text", "x": x + 36 * u, "y": fy + fh + 12 * u, "w": cw - 72 * u, "h": 60 * u,
                                "text": "Figure. What the reader should see in it.", "font": "Arial", "size": rnd(24 * u), "i": True, "color": "#4b5563"})
                y += share
        for e in els:
            for k in GEOM:
                e[k] = rnd(e[k])
    return {"v": 1, "kind": "pdf", "unit": "pt", "pages": [pg]}


# ------------------------------------------------------------------------------------------------ a document
class Doc:
    def __init__(self, path):
        self.path = str(Path(path))
        self.key = key_of(path)
        self.kind = kind_of(path)
        self.dir = ROOT / self.key
        self.lock = threading.RLock()
        self.scene = None
        self.rev = 0
        self.saved_rev = 0                      # the revision the file on disk holds
        self.log = []                           # commits, oldest first (without the undo data)
        self.undo, self.redo = [], []           # commits with their primitives
        self.seen = {}                          # agent -> the last revision it read or wrote
        self.noted = {}                         # chat -> the last revision its message note covered
        self.armed = {}                         # chat -> True: the next message from this chat carries the Studio note
        self.sel = {"page": None, "ids": []}
        self.chat = None
        self.autosave = True
        self.file_sig = None
        self.save_error = None
        self.disk_changed = False
        self._timer = None
        self._persist_at = 0
        self.touched = time.time()
        self.page_rev = {}                      # page id -> the last revision that changed it (names its thumbnail)
        self.rev0 = 0

    # ---- loading
    def sig(self):
        try:
            st = os.stat(self.path)
            return [st.st_mtime_ns, st.st_size]
        except OSError:
            return None

    def load(self):
        """Bring the scene up: from the saved state when the file is still the one it describes, else by reading the file."""
        with self.lock:
            if self.scene is not None:
                self.check_disk()
                return
            st = None
            try:
                st = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                st = None
            cur = self.sig()
            pv_ok = self.kind != "pdf" or not st or int((st.get("scene") or {}).get("pv") or 1) >= 3 or int(st.get("rev") or 0) != int(st.get("saved_rev") or 0)
            if st and st.get("scene") and st.get("file_sig") == cur and cur is not None and st.get("v") == 1 and pv_ok:
                self.scene, self.rev, self.saved_rev = st["scene"], int(st.get("rev") or 0), int(st.get("saved_rev") or 0)
                self.seen, self.noted = st.get("seen") or {}, st.get("noted") or {}
                self.autosave, self.file_sig = st.get("autosave", True), st.get("file_sig")
                self.sel, self.chat = st.get("sel") or {"page": None, "ids": []}, st.get("chat")
                self.log = self._read_log()
                self.rev0 = self.rev
                return
            prev_rev = int((st or {}).get("rev") or 0)
            self.seen, self.noted = (st or {}).get("seen") or {}, (st or {}).get("noted") or {}
            self.autosave = (st or {}).get("autosave", True)
            upgrade_only = bool(st and st.get("file_sig") == cur and not pv_ok)
            self._import(prev_rev, None if upgrade_only else ("read the file again: it changed on disk" if st else None))

    def _import(self, prev_rev=0, why=None):
        if not Path(self.path).is_file():
            raise FileNotFoundError(f"no such file: {self.path}")
        self.dir.mkdir(parents=True, exist_ok=True)
        orig = self.dir / ("original." + self.kind)
        if not orig.exists():
            shutil.copyfile(self.path, orig)                  # the file as it was before the Studio ever wrote to it
        res = worker.call("open", state=str(self.dir), path=self.path, timeout=300)
        self.scene = res["scene"]
        self.file_sig = self.sig()
        self.undo, self.redo = [], []
        self.log = self._read_log() if prev_rev else []
        self.rev = prev_rev
        self.saved_rev = prev_rev
        self.rev0 = prev_rev + 1
        _invalidate_doc_caches(self.key)
        if why:
            self.rev += 1
            self.saved_rev = self.rev
            self._log({"rev": self.rev, "who": "file", "at": time.time(), "summary": why, "changes": [{"id": "*", "kind": "reloaded"}]})
        self.persist(now=True)

    def check_disk(self):
        """If something else wrote the file, read it again (unless there are edits here not yet saved to it)."""
        cur = self.sig()
        if cur is None or cur == self.file_sig or self.file_sig is None:
            return False
        if self.rev != self.saved_rev:
            self.disk_changed = True
            return False
        self._import(self.rev, "read the file again: it changed on disk")
        publish({"type": "studio", "doc": self.key, "path": self.path, "rev": self.rev, "who": "file", "reload": True, "summary": "The file changed on disk"})
        return True

    def _read_log(self):
        out = []
        try:
            with open(self.dir / "log.jsonl", encoding="utf-8") as f:
                for line in f.readlines()[-LOG_KEEP:]:
                    try:
                        out.append(json.loads(line))
                    except ValueError:
                        pass
        except OSError:
            pass
        return out

    def _log(self, entry):
        self.log.append(entry)
        del self.log[:-LOG_KEEP]
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            with open(self.dir / "log.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def persist(self, now=False):
        if not now and time.time() - self._persist_at < 0.8:
            threading.Timer(1.0, self.persist, kwargs={"now": True}).start()
            return
        with self.lock:
            if self.scene is None:
                return
            self._persist_at = time.time()
            data = {"v": 1, "path": self.path, "kind": self.kind, "rev": self.rev, "saved_rev": self.saved_rev, "scene": self.scene, "seen": self.seen,
                    "noted": self.noted, "autosave": self.autosave, "file_sig": self.file_sig, "sel": self.sel, "chat": self.chat}
            try:
                self.dir.mkdir(parents=True, exist_ok=True)
                tmp = self.dir / "state.json.tmp"
                tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                tmp.replace(self.dir / "state.json")
            except OSError:
                pass

    # ---- lookups
    def page(self, ref=None, must=True):
        pages = self.scene["pages"]
        if ref is None or ref == "":
            ref = self.sel.get("page")
            if ref is None:
                return pages[0] if pages else None
        if isinstance(ref, (int, float)) or (isinstance(ref, str) and ref.isdigit()):
            n = int(ref)
            if 1 <= n <= len(pages):
                return pages[n - 1]
        for pg in pages:
            if pg["id"] == ref:
                return pg
        if must:
            raise StudioError(f"no page {ref!r} (pages: {', '.join(p['id'] for p in pages[:30])})")
        return None

    def find(self, el_id, must=True):
        for pg in self.scene["pages"]:
            for k, el in enumerate(pg.get("els") or []):
                if el.get("id") == el_id:
                    return pg, k, el
        if must:
            every = [e["id"] for pg in self.scene["pages"] for e in pg.get("els") or []]
            near = difflib.get_close_matches(str(el_id), every, n=3, cutoff=0.5)
            raise StudioError(f"no element {el_id!r}" + (f" (did you mean {', '.join(near)}?)" if near else ""))
        return None, -1, None

    def all_ids(self):
        return {e["id"] for pg in self.scene["pages"] for e in pg.get("els") or []} | {pg["id"] for pg in self.scene["pages"]}

    def new_id(self, base, prefix, taken=None):
        taken = taken if taken is not None else self.all_ids()
        base = re.sub(r"[^a-z0-9_]", "", str(base or "el").lower())[:24] or "el"
        if base.startswith(prefix + "_"):
            base = base[len(prefix) + 1:]
        cand = f"{prefix}_{base}"
        k = 1
        while cand in taken:
            k += 1
            cand = f"{prefix}_{base}{k}"
        taken.add(cand)
        return cand

    def prefix(self, pg):
        if self.kind == "pptx" or (self.scene["pages"] and self.scene["pages"][0] is not pg and self.scene["pages"][0]["id"] != pg["id"]):
            return pg["id"]
        return "el"

    def ensure_page(self, pg):
        """A page of a long PDF is taken apart the first time someone looks at it."""
        if pg.get("lazy") and pg.get("src"):
            res = worker.call("pdf_page", state=str(self.dir), i=pg["src"]["i"])
            pg["els"] = res["els"]
            if res.get("bg"):
                pg["bg"] = res["bg"]
            pg.pop("lazy", None)
            self.persist()
        return pg

    # ---- committing
    def commit(self, prims, who, summary=None, client=None, extra=None):
        """Apply primitives as one revision. Returns the commit (with its changes) or None when nothing changed."""
        prims = [p for p in prims if not _empty(p)]
        if not prims:
            return None
        for p in prims:
            _apply(self.scene, p)
        self.rev += 1
        changes = _changes(prims)
        entry = {"rev": self.rev, "who": who, "at": round(time.time(), 2), "summary": summary or _summary(changes), "changes": changes}
        if extra:
            entry.update(extra)
        self._log(entry)
        for ch in changes:
            if ch.get("page"):
                self.page_rev[ch["page"]] = self.rev
        full = {**entry, "prims": prims}
        self.touched = time.time()
        return full

    def push(self, commit, client=None):
        publish({"type": "studio", "doc": self.key, "path": self.path, "rev": commit["rev"], "who": commit["who"], "client": client,
                 "summary": commit["summary"], "ids": [c["id"] for c in commit["changes"] if c.get("id")], "prims": commit["prims"],
                 "undo": len(self.undo), "redo": len(self.redo)})
        self.persist()
        self.schedule_save()

    def schedule_save(self):
        if not self.autosave:
            publish({"type": "studio_saved", "doc": self.key, "dirty": True, "rev": self.rev})
            return
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(AUTOSAVE_S, self._autosave)
        self._timer.daemon = True
        self._timer.start()

    def _autosave(self):
        try:
            self.save()
        except Exception as e:                                # the canvas shows it; the scene is safe in state.json
            self.save_error = str(e)
            publish({"type": "studio_saved", "doc": self.key, "dirty": True, "rev": self.rev, "error": str(e)})

    def save(self, force=False):
        """Write the scene to the file itself. Returns what the worker reported."""
        with self.lock:
            if self.scene is None:
                raise StudioError("not open")
            if self.rev == self.saved_rev and not force and Path(self.path).exists():
                return {"saved": False, "rev": self.rev}
            cur = self.sig()
            if cur is not None and self.file_sig is not None and cur != self.file_sig and not force:
                self.disk_changed = True
                publish({"type": "studio_saved", "doc": self.key, "dirty": True, "rev": self.rev, "disk_changed": True})
                raise StudioError("The file changed on disk since it was opened here. Choose which version to keep.")
            scene = copy.deepcopy(self.scene)
            rev = self.rev
        res = worker.call("export", state=str(self.dir), scene=scene, out=self.path, format=self.kind, timeout=300)
        with self.lock:
            self.saved_rev = rev
            self.file_sig = self.sig()
            self.save_error = None
            self.disk_changed = False
            self.persist(now=True)
        publish({"type": "studio_saved", "doc": self.key, "dirty": self.rev != rev, "rev": rev, "ms": res.get("ms")})
        return {"saved": True, "rev": rev, **{k: v for k, v in res.items() if k not in ("id", "ok")}}

    def export(self, fmt, to=None, page=None, px=None):
        fmt = fmt.lower().lstrip(".")
        if fmt not in ("pdf", "pptx", "png"):
            raise StudioError("export format must be pdf, pptx or png")
        stem = Path(self.path).with_suffix("")
        if not to:
            to = str(stem) + (f"-p{page}" if fmt == "png" and page else "") + "." + fmt
            if norm(to) == norm(self.path):
                return {**self.save(force=True), "path": self.path}
        to = str(Path(os.path.expanduser(to)))
        if not Path(to).is_absolute():
            to = str(Path(self.path).parent / to)
        with self.lock:
            for pg in self.scene["pages"]:
                if fmt == "pptx":
                    self.ensure_page(pg)
            scene = copy.deepcopy(self.scene)
            pno = self.scene["pages"].index(self.page(page)) if page else 0
        res = worker.call("export", state=str(self.dir), scene=scene, out=to, format=fmt, page=pno, px=px, timeout=600)
        publish({"type": "file", "path": to, "change": "created"})
        return {"path": to, **{k: v for k, v in res.items() if k not in ("id", "ok")}}

    # ---- undo and redo
    def do_undo(self, who, redo=False):
        with self.lock:
            stack = self.redo if redo else self.undo
            if not stack:
                return None
            target = stack.pop()
            prims = [_invert(p) for p in reversed(target["prims"])]
            label = ("Redo: " if redo else "Undo: ") + re.sub(r"^(Undo|Redo): ", "", target["summary"])
            commit = self.commit(prims, who, summary=label, extra={"undo_of": target["rev"]})
            if commit is None:
                return None
            (self.undo if redo else self.redo).append(commit)
            self.push(commit)
            return commit

    def record(self, commit):
        self.undo.append(commit)
        del self.undo[:-UNDO_KEEP]
        self.redo = []


_docs = {}
_docs_lock = threading.Lock()


def doc_for(path, load=True):
    k = key_of(path)
    with _docs_lock:
        d = _docs.get(k)
        if d is None:
            d = _docs[k] = Doc(path)
    if load:
        d.load()
    return d


def doc_by_key(key):
    with _docs_lock:
        d = _docs.get(key)
    if d is None:
        try:
            st = json.loads((ROOT / key / "state.json").read_text(encoding="utf-8"))
            d = doc_for(st["path"])
        except (OSError, ValueError, KeyError):
            raise StudioError("that document is not open")
    if d.scene is None:
        d.load()
    return d


def publish(ev):
    try:
        from . import agent
        agent.hub.publish(ev)
    except Exception:
        pass


# ------------------------------------------------------------------------------------------------ primitives
# ["set", page, id, {field: [old, new]}]   ["add", page, index, element]   ["del", page, index, element]
# ["order", page, [ids before], [ids after]]   ["anims", page, before, after]
# ["padd", index, page]   ["pdel", index, page]   ["pset", page, {field: [old, new]}]   ["porder", [before], [after]]
def _empty(p):
    if p[0] in ("set", "pset"):
        return not p[-1]
    if p[0] in ("order", "anims", "porder"):
        return p[-1] == p[-2]
    return False


def _page(scene, pid):
    for pg in scene["pages"]:
        if pg["id"] == pid:
            return pg
    raise StudioError(f"no page {pid!r}")


def _apply(scene, p):
    kind = p[0]
    if kind == "set":
        pg = _page(scene, p[1])
        for el in pg["els"]:
            if el["id"] == p[2]:
                for f, (_, new) in p[3].items():
                    if new is None:
                        el.pop(f, None)
                    else:
                        el[f] = new
                return
    elif kind == "add":
        _page(scene, p[1])["els"].insert(min(p[2], len(_page(scene, p[1])["els"])), copy.deepcopy(p[3]))
    elif kind == "del":
        pg = _page(scene, p[1])
        pg["els"] = [e for e in pg["els"] if e["id"] != p[3]["id"]]
        pg["anims"] = [a for a in (pg.get("anims") or []) if a.get("el") != p[3]["id"]] if "anims" in pg else pg.get("anims")
        if pg.get("anims") is None:
            pg.pop("anims", None)
    elif kind == "order":
        pg = _page(scene, p[1])
        by = {e["id"]: e for e in pg["els"]}
        want = [by[i] for i in p[3] if i in by]
        pg["els"] = want + [e for e in pg["els"] if e["id"] not in set(p[3])]
    elif kind == "anims":
        _page(scene, p[1])["anims"] = copy.deepcopy(p[3])
    elif kind == "padd":
        scene["pages"].insert(min(p[1], len(scene["pages"])), copy.deepcopy(p[2]))
    elif kind == "pdel":
        scene["pages"] = [pg for pg in scene["pages"] if pg["id"] != p[2]["id"]]
    elif kind == "pset":
        pg = _page(scene, p[1])
        for f, (_, new) in p[2].items():
            if new is None:
                pg.pop(f, None)
            else:
                pg[f] = new
    elif kind == "porder":
        by = {pg["id"]: pg for pg in scene["pages"]}
        scene["pages"] = [by[i] for i in p[2] if i in by] + [pg for pg in scene["pages"] if pg["id"] not in set(p[2])]


def _invert(p):
    kind = p[0]
    if kind == "set":
        return ["set", p[1], p[2], {f: [v[1], v[0]] for f, v in p[3].items()}]
    if kind == "add":
        return ["del", p[1], p[2], p[3]]
    if kind == "del":
        return ["add", p[1], p[2], p[3]]
    if kind == "order":
        return ["order", p[1], p[3], p[2]]
    if kind == "anims":
        return ["anims", p[1], p[3], p[2]]
    if kind == "padd":
        return ["pdel", p[1], p[2]]
    if kind == "pdel":
        return ["padd", p[1], p[2]]
    if kind == "pset":
        return ["pset", p[1], {f: [v[1], v[0]] for f, v in p[2].items()}]
    if kind == "porder":
        return ["porder", p[2], p[1]]
    return p


def _short(v):
    if isinstance(v, list) and v and isinstance(v[0], dict) and "r" in v[0]:
        v = plain({"paras": v})
    if isinstance(v, str) and len(v) > 90:
        return v[:88] + "…"
    if isinstance(v, float):
        return rnd(v)
    return v


def _changes(prims):
    """What a set of primitives did, element by element, for the changelog and for telling an agent."""
    out, by = [], {}
    for p in prims:
        kind = p[0]
        if kind == "set":
            ch = by.get(p[2])
            if ch is None:
                ch = by[p[2]] = {"id": p[2], "page": p[1], "kind": [], "fields": {}}
                out.append(ch)
            if "fields" not in ch:
                continue
            for f, (old, new) in p[3].items():
                first = ch["fields"][f][0] if f in ch["fields"] else _short(old)
                ch["fields"][f] = [first, _short(new)]
                k = "moved" if f in ("x", "y") else "resized" if f in ("w", "h") else "rotated" if f == "rot" else "text" if f in ("paras", "text") else "restyled"
                if k not in ch["kind"]:
                    ch["kind"].append(k)
        elif kind == "add":
            ch = {"id": p[3]["id"], "page": p[1], "kind": ["added"], "el": _brief(p[3])}
            by[p[3]["id"]] = ch
            out.append(ch)
        elif kind == "del":
            if p[3]["id"] in by and "added" in by[p[3]["id"]]["kind"]:
                out.remove(by.pop(p[3]["id"]))
                continue
            ch = {"id": p[3]["id"], "page": p[1], "kind": ["deleted"], "el": _brief(p[3])}
            by[p[3]["id"]] = ch
            out.append(ch)
        elif kind == "order":
            moved = [i for k, i in enumerate(p[3]) if k >= len(p[2]) or p[2][k] != i]
            out.append({"id": moved[0] if len(moved) == 1 else None, "page": p[1], "kind": ["reordered"], "order": p[3] if len(p[3]) <= 40 else None})
        elif kind == "anims":
            out.append({"id": None, "page": p[1], "kind": ["animation"], "anims": p[3]})
        elif kind == "padd":
            out.append({"id": p[2]["id"], "page": p[2]["id"], "kind": ["page added"]})
        elif kind == "pdel":
            out.append({"id": p[2]["id"], "page": p[2]["id"], "kind": ["page deleted"]})
        elif kind == "pset":
            out.append({"id": p[1], "page": p[1], "kind": ["page changed"], "fields": {f: [_short(a), _short(b)] for f, (a, b) in p[2].items()}})
        elif kind == "porder":
            out.append({"id": None, "kind": ["pages reordered"], "order": p[2]})
    return out


def _brief(el):
    b = {"t": el.get("t"), "x": el.get("x"), "y": el.get("y"), "w": el.get("w"), "h": el.get("h")}
    t = plain(el)
    if t:
        b["text"] = _short(t)
    return b


def _summary(changes):
    parts = []
    for ch in changes[:6]:
        kinds, f = ch.get("kind") or [], ch.get("fields") or {}
        i = ch.get("id") or ch.get("page") or ""
        if "added" in kinds:
            parts.append(f"added {i}")
        elif "deleted" in kinds:
            parts.append(f"deleted {i}")
        elif "moved" in kinds and not [k for k in kinds if k != "moved"]:
            dx = rnd((f["x"][1] or 0) - (f["x"][0] or 0)) if "x" in f else 0
            dy = rnd((f["y"][1] or 0) - (f["y"][0] or 0)) if "y" in f else 0
            parts.append(f"moved {i} by ({dx:+g}, {dy:+g})")
        elif "resized" in kinds and not [k for k in kinds if k not in ("moved", "resized")]:
            parts.append(f"resized {i} to {_now(f, 'w')}x{_now(f, 'h')}")
        elif kinds == ["rotated"]:
            parts.append(f"rotated {i} to {f['rot'][1] or 0:g}°")
        elif "text" in kinds:
            parts.append(f"changed the text of {i}")
        elif "restyled" in kinds:
            names = [k for k in f if k not in GEOM + ("rot",)]
            parts.append(f"restyled {i} ({', '.join(names[:4])})")
        elif "animation" in kinds:
            parts.append(f"changed the animations on {ch.get('page')}")
        elif "reordered" in kinds:
            parts.append(f"restacked {i or ch.get('page')}")
        else:
            parts.append(f"{', '.join(kinds)} {i}".strip())
    if len(changes) > 6:
        parts.append(f"and {len(changes) - 6} more")
    return "; ".join(parts)


def _now(fields, k):
    v = fields.get(k)
    return f"{v[1]:g}" if v and isinstance(v[1], (int, float)) else "?"


# ------------------------------------------------------------------------------------------------ operations
STYLE_KEYS = {"fill", "stroke", "sw", "radius", "op", "font", "size", "color", "b", "i", "u", "align", "valign", "lh", "ls", "pad", "shadow", "dash", "list",
              "shape", "head", "crop", "asset", "flip", "wrap", "name", "grad", "fit", "auto", "icon", "d", "vb", "cells", "cols", "rows", "label"}
ALIASES = {"bold": "b", "italic": "i", "underline": "u", "opacity": "op", "line_height": "lh", "letter_spacing": "ls", "stroke_width": "sw",
           "font_size": "size", "font_family": "font", "background": "fill", "border": "stroke", "border_radius": "radius", "rotation": "rot",
           "width": "w", "height": "h", "text_align": "align", "vertical_align": "valign", "padding": "pad"}
FX = ("appear", "fade", "fly", "wipe", "zoom", "float", "pulse", "grow", "spin")
EMPH = ("pulse", "grow", "spin")
DUR = {"appear": 0.01, "fade": 0.5, "fly": 0.5, "wipe": 0.5, "zoom": 0.5, "float": 1.0, "pulse": 0.5, "grow": 1.0, "spin": 1.0}


def _ids(op):
    ids = op.get("ids")
    if ids is None:
        ids = [op["id"]] if op.get("id") else []
    if isinstance(ids, str):
        ids = [ids]
    return [str(i) for i in ids]


def _clean_fields(d):
    out = {}
    for k, v in (d or {}).items():
        k = ALIASES.get(k, k)
        if k in ("id", "src", "t") or k.startswith("_"):
            continue
        out[k] = rnd(v) if k in GEOM + ("rot", "size", "sw", "radius", "lh", "ls", "op") and isinstance(v, (int, float)) and not isinstance(v, bool) else v
    return out


def _norm_anim(a, el_id=None):
    fx = str(a.get("fx") or a.get("effect") or a.get("type") or "fade").lower().replace("-", "").replace("_", "").replace(" ", "")
    fx = {"flyin": "fly", "flyout": "fly", "fadein": "fade", "fadeout": "fade", "zoomin": "zoom", "zoomout": "zoom", "floatin": "float", "growshrink": "grow",
          "disappear": "appear", "wipein": "wipe"}.get(fx, fx)
    raw = str(a.get("fx") or a.get("effect") or "").lower()
    cls = str(a.get("cls") or a.get("class") or a.get("kind") or "").lower()
    cls = {"entrance": "in", "entr": "in", "enter": "in", "exit": "out", "emphasis": "emph"}.get(cls, cls)
    if cls not in ("in", "out", "emph"):
        cls = "emph" if fx in EMPH else "out" if ("out" in raw or "disappear" in raw) else "in"
    if fx in EMPH:
        cls = "emph"
    if a.get("raw") is not None:
        return {k: v for k, v in a.items() if k in ("el", "fx", "cls", "on", "dur", "delay", "dir", "raw", "label")}
    if fx not in FX:
        raise StudioError(f"unknown animation {a.get('fx')!r} (use one of: {', '.join(FX)}; cls in|out|emph)")
    on = str(a.get("on") or a.get("trigger") or a.get("start") or "click").lower().replace("_", "").replace("-", "").replace(" ", "")
    on = {"onclick": "click", "withprevious": "with", "afterprevious": "after", "withprev": "with", "afterprev": "after"}.get(on, on)
    if on not in ("click", "with", "after"):
        on = "click"
    out = {"el": a.get("el") or a.get("id") or el_id, "fx": fx, "cls": cls, "on": on, "dur": rnd(a.get("dur") or a.get("duration") or DUR[fx])}
    if a.get("delay"):
        out["delay"] = rnd(a["delay"])
    if fx in ("fly", "wipe"):
        d = str(a.get("dir") or a.get("from") or a.get("direction") or ("down" if fx == "fly" else "left")).lower()
        out["dir"] = {"bottom": "down", "top": "up", "frombottom": "down", "fromtop": "up", "fromleft": "left", "fromright": "right"}.get(d.replace(" ", ""), d)
        if out["dir"] not in ("left", "right", "up", "down"):
            out["dir"] = "down"
    return out


class Planner:
    """Turns operations into primitives against a working copy of the scene, so a batch is all or nothing."""

    def __init__(self, doc, who):
        self.doc, self.who = doc, who
        self.scene = copy.deepcopy(doc.scene)
        self.prims = []
        self.touched = set()                    # elements the batch reads or writes (for the conflict check)
        self.struct = set()                     # pages whose stacking, timeline or size the batch changes
        self.needs = set()                      # pages the batch needs to still be there
        self.pages = False                      # the batch adds, removes or reorders pages
        self.results = []
        self.after = []                         # exports and saves to run once the batch is in
        self.taken = {e["id"] for pg in self.scene["pages"] for e in pg.get("els") or []} | {pg["id"] for pg in self.scene["pages"]}
        self.measure = set()

    def emit(self, prim):
        if _empty(prim):
            return
        _apply(self.scene, prim)
        self.prims.append(prim)

    def page(self, ref=None):
        pages = self.scene["pages"]
        if ref in (None, ""):
            ref = self.doc.sel.get("page")
            if ref is None or not any(p["id"] == ref for p in pages):
                return pages[0]
        if isinstance(ref, (int, float)) or (isinstance(ref, str) and ref.isdigit()):
            n = int(ref)
            if 1 <= n <= len(pages):
                return pages[n - 1]
        for pg in pages:
            if pg["id"] == ref:
                return pg
        raise StudioError(f"no page {ref!r} (pages: {', '.join(p['id'] for p in pages[:30])})")

    def find(self, el_id):
        for pg in self.scene["pages"]:
            for k, el in enumerate(pg.get("els") or []):
                if el.get("id") == el_id:
                    return pg, k, el
        every = [e["id"] for pg in self.scene["pages"] for e in pg.get("els") or []]
        near = difflib.get_close_matches(str(el_id), every, n=3, cutoff=0.5)
        raise StudioError(f"no element {el_id!r}" + (f" (did you mean {', '.join(near)}?)" if near else ""))

    def els(self, op, need=1):
        ids = _ids(op)
        if len(ids) < need:
            raise StudioError(f"{op.get('op')}: give " + ("an element id" if need == 1 else f"at least {need} element ids") + " (id or ids)")
        out = []
        for i in ids:
            pg, _, el = self.find(i)
            if el.get("layer") == "master":
                raise StudioError(f"{i} belongs to the slide master and cannot be edited here")
            out.append((pg, el))
            self.touched.add(i)
        return out

    def set(self, pg, el, fields):
        """Change fields on an element, with what follows from it (a re-typed PDF block stops being the PDF's own
        glyphs, a restyled PDF picture needs its pixels, a new fill replaces a gradient)."""
        fields = dict(fields)
        if "text" in fields and "paras" not in fields:
            t = fields.pop("text")
            fields["paras"] = text_to_paras(t, paras_of(el)) if t not in (None, "") else []
        elif "text" in fields:
            fields.pop("text")
        if "paras" in fields and isinstance(fields["paras"], list):
            fields["paras"] = [({"r": [{"t": p}]} if isinstance(p, str) else p) for p in fields["paras"]]
        src = el.get("src") or {}
        if src.get("k") == "text" and not el.get("reflow") and any(k in fields for k in TEXT_FIELDS):
            fields["reflow"] = True
            fields.setdefault("auto", "height")
            if "w" not in fields:
                fields["w"] = rnd(float(el["w"]) * 1.02 + 2)   # a hair of slack: the replacement font is never the same width
        if src.get("k") == "image" and not el.get("asset") and any(k in fields for k in ("crop", "radius", "shape", "op", "stroke", "sw", "shadow", "flip")):
            res = worker.call("image_asset", state=str(self.doc.dir), p=src["p"], i=src["i"])
            fields["asset"] = res["asset"]
        if "fill" in fields and el.get("grad"):
            fields["grad"] = None
        if el.get("t") in ("text", "shape") and any(k in fields for k in ("paras", "size", "font", "w", "lh", "ls", "pad", "b")) and "h" not in fields \
                and (el.get("auto") == "height" or fields.get("auto") == "height") and not (src.get("k") == "text" and not (el.get("reflow") or fields.get("reflow"))):
            self.measure.add(el["id"])
        delta = {}
        for f, new in fields.items():
            old = el.get(f)
            if new is False and f in ("lock", "hide", "reflow"):
                new = None
            if old != new:
                delta[f] = [copy.deepcopy(old), copy.deepcopy(new)]
        if delta:
            self.emit(["set", pg["id"], el["id"], delta])

    # ---- each operation
    def run(self, op):
        name = str(op.get("op") or "").lower().replace("-", "_")
        name = {"update_style": "style", "set": "update", "add_element": "add", "delete_element": "delete", "remove": "delete", "add_slide": "add_page",
                "delete_slide": "delete_page", "move_slide": "move_page", "set_slide": "set_page", "bring_to_front": "front", "send_to_back": "back",
                "set_animation": "set_anim", "set_animations": "set_anim", "add_animation": "add_anim", "animate": "add_anim",
                "clear_animations": "clear_anim", "clear_animation": "clear_anim", "export": "export_pdf" if op.get("format", "pdf") == "pdf" else "export_" + str(op.get("format"))}.get(name, name)
        fn = getattr(self, "op_" + name, None)
        if fn is None:
            raise StudioError(f"unknown op {op.get('op')!r}. Ops: move, resize, rotate, update_style, set_text, update, add_element, delete_element, duplicate, "
                              "reorder, group, ungroup, lock, unlock, hide, show, align, distribute, set_animation, add_animation, clear_animations, add_slide, "
                              "delete_slide, move_slide, set_page, export_pdf, export_pptx, export_png, save")
        r = fn(op)
        self.results.append(r if r is not None else {"ok": True})

    def op_move(self, op):
        els = self.els(op)
        if "x" in op or "y" in op:
            x0, y0, _, _ = bbox([e for _, e in els])
            dx = float(op["x"]) - x0 if op.get("x") is not None else 0.0
            dy = float(op["y"]) - y0 if op.get("y") is not None else 0.0
        else:
            dx, dy = float(op.get("dx") or 0), float(op.get("dy") or 0)
        for pg, el in els:
            self.set(pg, el, {"x": rnd(float(el.get("x") or 0) + dx), "y": rnd(float(el.get("y") or 0) + dy)})

    def op_resize(self, op):
        els = self.els(op)
        for pg, el in els:
            w0, h0 = float(el.get("w") or 0), float(el.get("h") or 0)
            if op.get("scale"):
                w, h = w0 * float(op["scale"]), h0 * float(op["scale"])
            else:
                w = float(op["w"]) if op.get("w") is not None else None
                h = float(op["h"]) if op.get("h") is not None else None
                keep = op.get("keep_ratio", el.get("t") in ("image", "region") or (el.get("src") or {}).get("k") in ("text", "image", "region"))
                if w is None and h is None:
                    raise StudioError("resize: give w and/or h (points) or scale")
                if w is None:
                    w = w0 * h / h0 if keep and h0 else w0
                if h is None:
                    h = h0 * w / w0 if keep and w0 else h0
            anchor = str(op.get("anchor") or "nw").lower()
            x, y = float(el.get("x") or 0), float(el.get("y") or 0)
            if anchor in ("center", "c", "middle"):
                x, y = x + (w0 - w) / 2, y + (h0 - h) / 2
            else:
                if "e" in anchor:
                    x = x + w0 - w
                if "s" in anchor:
                    y = y + h0 - h
                if anchor in ("n", "s"):
                    x = x + (w0 - w) / 2
                if anchor in ("e", "w"):
                    y = y + (h0 - h) / 2
            fields = {"x": rnd(x), "y": rnd(y), "w": rnd(w), "h": rnd(h)}
            if (el.get("src") or {}).get("k") == "text" and not el.get("reflow") and w0 and h0 and abs(w / w0 - h / h0) > 0.02:
                fields["reflow"] = True                       # stretching a block only one way means its words must wrap again
                fields["auto"] = "height"
            self.set(pg, el, fields)

    def op_rotate(self, op):
        for pg, el in self.els(op):
            rot = float(op["rot"]) if op.get("rot") is not None else float(el.get("rot") or 0) + float(op.get("by") or 0)
            self.set(pg, el, {"rot": rnd(rot % 360) if rot % 360 else None})

    def op_style(self, op):
        style = _clean_fields(op.get("style") or op.get("set") or {k: v for k, v in op.items() if ALIASES.get(k, k) in STYLE_KEYS})
        if not style:
            raise StudioError("update_style: give style: {…} (fill, stroke, sw, radius, op, font, size, color, b, i, u, align, valign, lh, ls, pad, shadow, dash, list)")
        for pg, el in self.els(op):
            self.set(pg, el, style)

    def op_set_text(self, op):
        for pg, el in self.els(op):
            if el.get("t") not in ("text", "shape"):
                raise StudioError(f"{el['id']} is a {el.get('t')}: it has no text")
            if op.get("paras") is not None:
                self.set(pg, el, {"paras": op["paras"]})
            else:
                self.set(pg, el, {"text": str(op.get("text") or "")})

    def op_update(self, op):
        fields = _clean_fields(op.get("set") or op.get("fields") or op.get("style") or {})
        for k in ("x", "y", "w", "h", "rot", "text", "paras", "lock", "hide", "group", "name"):
            if k in op and k not in fields:
                fields[k] = op[k]
        if not fields:
            raise StudioError("update: give set: {field: value}")
        for pg, el in self.els(op):
            self.set(pg, el, fields)

    def op_add(self, op):
        el = dict(op.get("el") or op.get("element") or {})
        for k, v in op.items():
            if k not in ("op", "el", "element", "page", "index", "above", "below", "id") and k not in el:
                el[ALIASES.get(k, k)] = v
        el = {ALIASES.get(k, k): v for k, v in el.items()}
        pg = self.page(op.get("page") or el.pop("page", None))
        self.needs.add(pg["id"])
        t = str(el.get("t") or el.pop("type", None) or ("text" if el.get("text") or el.get("paras") else "shape")).lower()
        if t in ("rect", "ellipse", "line", "arrow", "triangle", "diamond", "star", "pill", "callout", "hexagon", "chevron", "blockarrow", "divider", "circle", "icon", "path"):
            el["shape"] = "ellipse" if t == "circle" else t
            t = "shape"
        if t in ("textbox", "heading", "title"):
            t = "text"
        if t not in ("text", "shape", "image", "table"):
            raise StudioError(f"add_element: unknown type {t!r} (text, shape, image, table; shape: rect, ellipse, line, arrow, triangle, diamond, star, pill, callout)")
        el["t"] = t
        if "text" in el and "paras" not in el:
            txt = el.pop("text")
            el["paras"] = [{"r": [{"t": line}]} for line in str(txt).split("\n")] if txt not in (None, "") else []
        if t == "image":
            if el.get("path") and not el.get("asset"):
                el["asset"], iw, ih = add_asset_file(self.doc, el.pop("path"))
                if not el.get("w") and not el.get("h"):
                    el["w"] = min(float(pg["w"]) * 0.4, iw * 0.75)
                if not el.get("h"):
                    el["h"] = float(el["w"]) * ih / max(iw, 1)
                elif not el.get("w"):
                    el["w"] = float(el["h"]) * iw / max(ih, 1)
            if not el.get("asset"):
                raise StudioError("add_element image: give path (a picture file) or asset")
        line = t == "shape" and el.get("shape") in ("line", "arrow", "divider")
        el.setdefault("w", rnd(pg["w"] * (0.3 if t != "text" else 0.4)))
        if line:
            el["h"] = 0
            el.setdefault("stroke", "#222222")
            el.setdefault("sw", max(1.0, rnd(min(pg["w"], pg["h"]) / 400)))
        elif t == "text":
            el.setdefault("size", rnd(max(10, min(pg["w"], pg["h"]) / 30)))
            el.setdefault("font", "Arial" if self.doc.kind == "pdf" else "Calibri")
            el.setdefault("color", "#111111")
            el.setdefault("auto", "height")
            el.setdefault("h", rnd(float(el["size"]) * 1.4))
        else:
            el.setdefault("h", rnd(float(el["w"]) * 0.6))
            if t == "shape" and not el.get("fill") and not el.get("stroke"):
                el["fill"] = "#d9dee7"
        el.setdefault("x", rnd((pg["w"] - float(el["w"])) / 2))
        el.setdefault("y", rnd((pg["h"] - float(el.get("h") or 0)) / 2))
        for k in GEOM:
            el[k] = rnd(el[k])
        prefix = self.doc.prefix(pg)
        want = op.get("id") or el.pop("id", None)
        if want and want not in self.taken and re.match(r"^[A-Za-z0-9_]+$", str(want)):
            el_id = str(want)
            self.taken.add(el_id)
        else:
            base = slug(el.get("name") or plain(el)) or {"text": "text", "image": "img", "table": "table"}.get(t, el.get("shape") or "shape")
            el_id = self.doc.new_id(want or base, prefix, self.taken)
        el = {"id": el_id, **{k: v for k, v in el.items() if k != "id"}}
        index = len(pg["els"])
        if op.get("index") is not None:
            index = max(0, min(len(pg["els"]), int(op["index"])))
        for key, off in (("above", 1), ("below", 0)):
            if op.get(key):
                _, k, _ = self.find(op[key])
                index = k + off
        self.emit(["add", pg["id"], index, el])
        if t == "text" and el.get("auto") == "height":
            self.measure.add(el_id)
        self.touched.add(el_id)
        return {"id": el_id}

    def op_delete(self, op):
        for pg, el in self.els(op):
            _, k, _ = self.find(el["id"])
            anims = pg.get("anims") or []
            if any(a.get("el") == el["id"] for a in anims):
                self.emit(["anims", pg["id"], copy.deepcopy(anims), [a for a in anims if a.get("el") != el["id"]]])
            self.emit(["del", pg["id"], k, copy.deepcopy(el)])

    def op_duplicate(self, op):
        dx, dy = float(op.get("dx", 12)), float(op.get("dy", 12))
        made = []
        target = self.page(op["to_page"]) if op.get("to_page") else None
        for pg, el in self.els(op):
            new = copy.deepcopy(el)
            dest = target or pg
            new["id"] = self.doc.new_id(re.sub(r"\d+$", "", el["id"].split("_", 1)[-1]) or "copy", self.doc.prefix(dest), self.taken)
            new["x"], new["y"] = rnd(float(el.get("x") or 0) + dx), rnd(float(el.get("y") or 0) + dy)
            new.pop("lock", None)
            if dest is not pg and self.doc.kind == "pptx":
                new.pop("src", None)
            _, k, _ = self.find(el["id"])
            self.emit(["add", dest["id"], (k + 1) if dest is pg else len(dest["els"]), new])
            made.append(new["id"])
        return {"ids": made}

    def _reorder(self, op, to):
        for pg, el in self.els(op):
            ids = [e["id"] for e in pg["els"]]
            k = ids.index(el["id"])
            floor = sum(1 for e in pg["els"] if e.get("layer") == "master")
            ids.pop(k)
            if to == "front":
                ids.append(el["id"])
            elif to == "back":
                ids.insert(floor, el["id"])
            elif to == "forward":
                ids.insert(min(len(ids), k + 1), el["id"])
            elif to == "backward":
                ids.insert(max(floor, k - 1), el["id"])
            else:
                ids.insert(max(floor, min(len(ids), int(to))), el["id"])
            self.struct.add(pg["id"])
            self.emit(["order", pg["id"], [e["id"] for e in pg["els"]], ids])

    def op_reorder(self, op):
        if op.get("order") and op.get("page"):
            pg = self.page(op["page"])
            self.struct.add(pg["id"])
            self.emit(["order", pg["id"], [e["id"] for e in pg["els"]], [str(i) for i in op["order"]]])
            return
        to = op.get("to") if op.get("to") is not None else op.get("index")
        to = {"top": "front", "bottom": "back", "up": "forward", "down": "backward"}.get(to, to)
        if to is None:
            raise StudioError("reorder: give to: front | back | forward | backward (or an index)")
        self._reorder(op, to)

    def op_front(self, op):
        self._reorder(op, "front")

    def op_back(self, op):
        self._reorder(op, "back")

    def op_group(self, op):
        els = self.els(op, need=2)
        gid = self.doc.new_id("g", self.doc.prefix(els[0][0]), self.taken)
        for pg, el in els:
            self.set(pg, el, {"group": gid})
        return {"group": gid}

    def op_ungroup(self, op):
        ids = set(_ids(op))
        groups = {op["group"]} if op.get("group") else set()
        for pg in self.scene["pages"]:
            for el in list(pg["els"]):
                if el["id"] in ids and el.get("group"):
                    groups.add(el["group"])
        for pg in self.scene["pages"]:
            for el in list(pg["els"]):
                if el.get("group") in groups:
                    self.touched.add(el["id"])
                    self.set(pg, el, {"group": None})

    def _flag(self, op, field, value):
        for pg, el in self.els(op):
            self.set(pg, el, {field: value})

    def op_lock(self, op):
        self._flag(op, "lock", True)

    def op_unlock(self, op):
        self._flag(op, "lock", None)

    def op_hide(self, op):
        self._flag(op, "hide", True)

    def op_show(self, op):
        self._flag(op, "hide", None)

    def op_align(self, op):
        els = self.els(op)
        how = str(op.get("how") or op.get("to_edge") or op.get("align") or "").lower()
        how = {"centre": "center", "hcenter": "center", "vcenter": "middle", "center_h": "center", "center_v": "middle"}.get(how, how)
        if how not in ("left", "center", "right", "top", "middle", "bottom"):
            raise StudioError("align: how must be left, center, right, top, middle or bottom")
        pg = els[0][0]
        if str(op.get("to") or "").lower() == "page" or len(els) == 1:
            x0, y0, x1, y1 = 0.0, 0.0, float(pg["w"]), float(pg["h"])
        elif op.get("to") and op.get("to") not in ("selection", "page"):
            _, _, ref = self.find(op["to"])
            x0, y0, x1, y1 = bbox([ref])
        else:
            x0, y0, x1, y1 = bbox([e for _, e in els])
        for p2, el in els:
            w, h = float(el.get("w") or 0), float(el.get("h") or 0)
            f = {}
            if how == "left":
                f["x"] = x0
            elif how == "right":
                f["x"] = x1 - w
            elif how == "center":
                f["x"] = (x0 + x1 - w) / 2
            elif how == "top":
                f["y"] = y0
            elif how == "bottom":
                f["y"] = y1 - h
            else:
                f["y"] = (y0 + y1 - h) / 2
            self.set(p2, el, {k: rnd(v) for k, v in f.items()})

    def op_distribute(self, op):
        els = self.els(op, need=3 if op.get("gap") is None else 2)
        axis = str(op.get("axis") or op.get("how") or "h").lower()[:1]
        pos, size = ("x", "w") if axis == "h" else ("y", "h")
        items = sorted(els, key=lambda pe: float(pe[1].get(pos) or 0))
        total = sum(float(e.get(size) or 0) for _, e in items)
        first, last = items[0][1], items[-1][1]
        if op.get("gap") is not None:
            gap = float(op["gap"])
        else:
            span = float(last.get(pos) or 0) + float(last.get(size) or 0) - float(first.get(pos) or 0)
            gap = (span - total) / (len(items) - 1)
        cur = float(first.get(pos) or 0)
        for pg, el in items:
            self.set(pg, el, {pos: rnd(cur)})
            cur += float(el.get(size) or 0) + gap
        return {"gap": rnd(gap)}

    # ---- animations
    def _anims(self, pg):
        return copy.deepcopy(pg.get("anims") or [])

    def op_set_anim(self, op):
        if op.get("page") and not _ids(op):
            pg = self.page(op["page"])
            self.struct.add(pg["id"])
            new = [_norm_anim(a) for a in (op.get("anims") or [])]
            ids = {e["id"] for e in pg["els"]}
            for a in new:
                if a.get("el") not in ids:
                    raise StudioError(f"animation: no element {a.get('el')!r} on {pg['id']}")
            self.emit(["anims", pg["id"], self._anims(pg), new])
            return
        for pg, el in self.els(op):
            old = self._anims(pg)
            mine = [_norm_anim(a, el["id"]) for a in (op.get("anims") or ([op] if (op.get("fx") or op.get("effect")) else []))]
            for a in mine:
                a["el"] = el["id"]
            at = next((k for k, a in enumerate(old) if a.get("el") == el["id"]), len(old))
            rest = [a for a in old if a.get("el") != el["id"]]
            at = min(at, len(rest))
            self.emit(["anims", pg["id"], old, rest[:at] + mine + rest[at:]])

    def op_add_anim(self, op):
        els = self.els(op)
        stagger = float(op.get("stagger") or 0)
        by_page = {}
        for pg, el in els:
            by_page.setdefault(pg["id"], (pg, []))[1].append(el)
        for pid, (pg, members) in by_page.items():
            old = self._anims(pg)
            new = list(old)
            if op.get("order") in ("reading", "position") or stagger:
                members = sorted(members, key=lambda e: (round(float(e.get("y") or 0) / max(1.0, float(pg["h"]) * 0.06)), float(e.get("x") or 0)))
            for k, el in enumerate(members):
                a = _norm_anim(op, el["id"])
                a["el"] = el["id"]
                if stagger and k:
                    a["on"] = "with"
                    a["delay"] = rnd(float(op.get("delay") or 0) + stagger * k)
                new.append(a)
            self.emit(["anims", pg["id"], old, new])
        return {"count": len(els)}

    def op_clear_anim(self, op):
        ids = set(_ids(op))
        pages = [self.page(op["page"])] if op.get("page") else self.scene["pages"] if not ids else [pg for pg in self.scene["pages"] if any(e["id"] in ids for e in pg["els"])]
        for pg in pages:
            if not ids:
                self.struct.add(pg["id"])
            old = self._anims(pg)
            self.emit(["anims", pg["id"], old, [a for a in old if ids and a.get("el") not in ids]])

    # ---- pages
    def op_add_page(self, op):
        pages = self.scene["pages"]
        index = len(pages)
        ref = None
        if op.get("after") is not None:
            ref = self.page(op["after"])
            index = pages.index(ref) + 1
        elif op.get("index") is not None:
            index = max(0, min(len(pages), int(op["index"]) - 1))
        prefix = "s" if self.doc.kind == "pptx" else "p"
        n = len(pages) + 1
        while f"{prefix}{n}" in self.taken:
            n += 1
        pid = f"{prefix}{n}"
        self.taken.add(pid)
        self.pages = True
        if op.get("copy_of") is not None:
            src = self.page(op["copy_of"])
            self.needs.add(src["id"])
            new = copy.deepcopy(src)
            new["id"] = pid
            idmap = {}
            for el in new["els"]:
                old = el["id"]
                el["id"] = self.doc.new_id(old.split("_", 1)[-1] if "_" in old else old, pid, self.taken)
                idmap[old] = el["id"]
                if el.get("group"):
                    el["group"] = pid + "_" + el["group"].split("_", 1)[-1]
            if new.get("anims"):
                new["anims"] = [{**a, "el": idmap.get(a.get("el"), a.get("el"))} for a in new["anims"]]
        else:                                                 # (on a PDF the copies keep lifting from the page they came from)
            base = ref or (pages[-1] if pages else {"w": 960, "h": 540})
            w, h = PRESETS.get(str(op.get("preset") or "").lower(), (op.get("w") or base["w"], op.get("h") or base["h"]))
            new = {"id": pid, "w": rnd(w), "h": rnd(h), "bg": op.get("bg") or "#ffffff", "els": []}
            if self.doc.kind == "pptx":
                new["anims"] = []
                if op.get("title"):
                    u = float(new["h"]) / 540.0
                    new["els"].append({"id": f"{pid}_title", "t": "text", "x": rnd(50 * u), "y": rnd(34 * u), "w": rnd(new["w"] - 100 * u), "h": rnd(70 * u),
                                       "paras": [{"r": [{"t": str(op["title"])}]}], "font": "Calibri", "size": rnd(38 * u), "b": True, "color": "#101820", "valign": "middle"})
                    self.taken.add(f"{pid}_title")
        self.emit(["padd", index, new])
        return {"page": pid}

    def op_delete_page(self, op):
        pg = self.page(op.get("page") or op.get("id"))
        if len(self.scene["pages"]) <= 1:
            raise StudioError("the last page cannot be deleted")
        self.pages = True
        self.struct.add(pg["id"])
        self.emit(["pdel", self.scene["pages"].index(pg), copy.deepcopy(pg)])

    def op_move_page(self, op):
        pg = self.page(op.get("page") or op.get("id"))
        ids = [p["id"] for p in self.scene["pages"]]
        new = [i for i in ids if i != pg["id"]]
        to = op.get("to")
        to = len(new) + 1 if to in ("end", "last") else 1 if to in ("start", "first") else int(to)
        new.insert(max(0, min(len(new), to - 1)), pg["id"])
        self.pages = True
        self.emit(["porder", ids, new])

    def op_set_page(self, op):
        pg = self.page(op.get("page") or op.get("id"))
        self.struct.add(pg["id"])
        f = {}
        w, h = op.get("w"), op.get("h")
        if op.get("preset"):
            if str(op["preset"]).lower() not in PRESETS:
                raise StudioError(f"set_page: preset must be one of {', '.join(PRESETS)}")
            w, h = PRESETS[str(op["preset"]).lower()]
        targets = self.scene["pages"] if self.doc.kind == "pptx" and (w or h) else [pg]     # a deck has one slide size
        for target in targets:
            f = {}
            if w:
                f["w"] = [target["w"], rnd(w)]
            if h:
                f["h"] = [target["h"], rnd(h)]
            if target is pg:
                for k in ("bg", "name", "hidden"):
                    if k in op:
                        f[k] = [target.get(k), op[k]]
            f = {k: v for k, v in f.items() if v[0] != v[1]}
            scale = op.get("scale_content", True) and ("w" in f or "h" in f) and target.get("els")
            if scale:
                sx, sy = (f.get("w", [target["w"]] * 2)[1] / target["w"]), (f.get("h", [target["h"]] * 2)[1] / target["h"])
                k = min(sx, sy)
                ox, oy = (f.get("w", [target["w"]] * 2)[1] - target["w"] * k) / 2, (f.get("h", [target["h"]] * 2)[1] - target["h"] * k) / 2
                for el in list(target["els"]):
                    if el.get("layer") == "master":
                        continue
                    g = {"x": rnd(float(el.get("x") or 0) * k + ox), "y": rnd(float(el.get("y") or 0) * k + oy), "w": rnd(float(el.get("w") or 0) * k), "h": rnd(float(el.get("h") or 0) * k)}
                    for fk in ("size", "sw", "radius"):
                        if isinstance(el.get(fk), (int, float)) and not ((el.get("src") or {}).get("k") == "text" and not el.get("reflow")):
                            g[fk] = rnd(float(el[fk]) * k)
                    delta = {fk: [el.get(fk), v] for fk, v in g.items() if el.get(fk) != v}
                    if delta:
                        self.emit(["set", target["id"], el["id"], delta])
            if f:
                self.emit(["pset", target["id"], f])

    # ---- files
    def op_export_pdf(self, op):
        self.after.append(("pdf", op.get("to") or op.get("path"), None))
        return {"queued": "export_pdf"}

    def op_export_pptx(self, op):
        self.after.append(("pptx", op.get("to") or op.get("path"), None))
        return {"queued": "export_pptx"}

    def op_export_png(self, op):
        self.after.append(("png", op.get("to") or op.get("path"), op.get("page")))
        return {"queued": "export_png"}

    def op_save(self, op):
        self.after.append(("save", None, None))
        return {"queued": "save"}


def apply_ops(path, ops, who=None, base_rev=None, client=None, summary=None, agent=None, strict=False, chat=None):
    """Apply a batch of operations as one revision. `who` is the person's name for canvas edits, "ai" for an agent's
    (then `agent` names which one, so its own earlier edits are not mistaken for someone else's). An agent must say
    which revision it worked from: if the batch touches anything changed since by someone else it is refused whole."""
    doc = doc_for(path)
    person = human()
    who = who or person
    is_agent = who != person
    agent = agent or (who if is_agent else None)
    if isinstance(ops, dict):
        ops = [ops]
    if not isinstance(ops, list) or not ops:
        raise StudioError("ops must be a list of operations, for example [{\"op\": \"move\", \"id\": \"el_title\", \"dx\": 40}]")
    with doc.lock:
        doc.check_disk()
        wanted = {str(o.get(k)) for o in ops if isinstance(o, dict) for k in ("page", "copy_of", "after", "to_page") if o.get(k) is not None}
        for n, pg in enumerate(doc.scene["pages"]):
            if pg.get("lazy") and (pg["id"] in wanted or str(n + 1) in wanted):
                doc.ensure_page(pg)
        if is_agent and base_rev is None:
            raise StudioError("base_rev is required: read the document first (studio_get_state) and pass its rev")
        others = []
        if is_agent and int(base_rev) < doc.rev:
            others = [c for c in doc.log if c["rev"] > int(base_rev) and not (c["who"] == who and c.get("agent") == agent)]

        def conflict(hit):
            return Conflict({"error": "conflict: the document changed since rev %d and these operations touch what was changed. Nothing was applied. "
                                      "Read the edits below, then send operations built on the current state with base_rev %d." % (int(base_rev), doc.rev),
                             "conflict": True, "rev": doc.rev, "base_rev": int(base_rev), "conflicts": sorted(str(x) for x in hit if x),
                             "edits_since_base": net_edits(others), "log": [f"r{c['rev']} {c['who']}: {c['summary']}" for c in others[-20:]]})

        plan = Planner(doc, who)
        for k, op in enumerate(ops):
            if not isinstance(op, dict):
                raise StudioError(f"op {k + 1} is not an object")
            try:
                plan.run(op)
            except StudioError as e:
                gone = {ch["id"] for c in others for ch in c.get("changes") or [] if any(x in ("deleted", "page deleted") for x in ch.get("kind") or [])}
                named = set(_ids(op)) | {str(op.get(x)) for x in ("page", "above", "below", "to", "copy_of", "after") if op.get(x) is not None}
                if gone & named:                              # it was there when the agent read it: that is a conflict, not a typo
                    raise conflict(gone & named)
                raise StudioError(f"op {k + 1} ({op.get('op')}): {e}. Nothing was applied.")
            except (KeyError, TypeError, ValueError) as e:
                raise StudioError(f"op {k + 1} ({op.get('op')}): bad or missing value {e}. Nothing was applied.")
        merged_over = None
        if others:
            hit = set()
            for c in others:
                for ch in c.get("changes") or []:
                    kinds = ch.get("kind") or []
                    if ch.get("id") == "*":
                        hit.add("the whole file (it was read again from disk)")
                    if ch.get("id") in plan.touched:
                        hit.add(ch["id"])
                    if ch.get("page") in plan.struct and any(k in ("reordered", "animation", "page changed", "page deleted") for k in kinds):
                        hit.add(ch["page"])
                    if ch.get("page") in (plan.needs | plan.struct) and "page deleted" in kinds:
                        hit.add(ch["page"])
                    if plan.pages and any(k in ("page added", "page deleted", "pages reordered") for k in kinds):
                        hit.add("the page list")
            if hit or strict:
                raise conflict(hit)
            if True:
                merged_over = {"note": "applied on top of edits made since your base_rev (they touched other elements)", "edits": net_edits(others),
                               "log": [f"r{c['rev']} {c['who']}: {c['summary']}" for c in others[-20:]]}
        if plan.measure:
            try:
                els = []
                for pg in plan.scene["pages"]:
                    for el in pg["els"]:
                        if el["id"] in plan.measure:
                            els.append(el)
                heights = worker.call("measure", els=els, timeout=30).get("heights") or {}
                for pg in plan.scene["pages"]:
                    for el in pg["els"]:
                        hgt = heights.get(el["id"])
                        if hgt and abs(hgt - float(el.get("h") or 0)) > 0.5 and (is_agent or hgt > float(el.get("h") or 0)):
                            plan.emit(["set", pg["id"], el["id"], {"h": [el.get("h"), rnd(hgt)]}])
            except StudioError:
                pass
        # the plan was made on a copy; play its primitives onto the real scene as one commit
        commit = doc.commit(_squash(plan.prims), who, summary=summary, extra={"agent": agent} if agent else None)
        if commit is not None:
            doc.record(commit)
            if agent:
                doc.seen[agent] = doc.rev
            doc.push(commit, client)
        if chat:
            doc.chat = chat
        out = {"ok": True, "rev": doc.rev, "changed": bool(commit), "summary": commit["summary"] if commit else "nothing changed", "results": plan.results}
        if merged_over:
            out["merged_over"] = merged_over
    for fmt, to, page in plan.after:
        if fmt == "save":
            out.setdefault("files", []).append({**doc.save(force=True), "path": doc.path})
        else:
            out.setdefault("files", []).append(doc.export(fmt, to, page))
    return out


def _squash(prims):
    """Several changes to one element in a batch become one (so undo and the changelog see a single step)."""
    out, last = [], {}
    for p in prims:
        if p[0] == "set":
            k = (p[1], p[2])
            if k in last:
                tgt = last[k][3]
                for f, (old, new) in p[3].items():
                    tgt[f] = [tgt[f][0] if f in tgt else old, new]
                continue
            p = ["set", p[1], p[2], dict(p[3])]
            last[k] = p
        else:
            last = {}
        out.append(p)
    for p in out:
        if p[0] == "set":
            p[3] = {f: v for f, v in p[3].items() if v[0] != v[1]}
    return [p for p in out if not (p[0] == "set" and not p[3])]


def net_edits(commits):
    """The net effect of some commits, one record per element: {"id", "page", "change", "fields": {f: [was, now]}}."""
    by, out = {}, []
    for c in commits:
        for ch in c.get("changes") or []:
            i = ch.get("id")
            if not i:
                out.append({"page": ch.get("page"), "change": ch.get("kind"), "by": c["who"], "rev": c["rev"],
                            **({"anims": ch["anims"]} if "anims" in ch else {}), **({"order": ch["order"]} if ch.get("order") else {})})
                continue
            rec = by.get(i)
            if rec is None:
                rec = by[i] = {"id": i, "page": ch.get("page"), "change": [], "by": c["who"], "rev": c["rev"]}
                out.append(rec)
            rec["rev"] = c["rev"]
            for k in ch.get("kind") or []:
                if k not in rec["change"]:
                    rec["change"].append(k)
            if "deleted" in (ch.get("kind") or []) and "added" in rec["change"]:
                out.remove(rec)
                by.pop(i)
                continue
            if ch.get("el"):
                rec["el"] = ch["el"]
            for f, v in (ch.get("fields") or {}).items():
                rec.setdefault("fields", {})
                rec["fields"][f] = [rec["fields"][f][0] if f in rec["fields"] else v[0], v[1]]
    for rec in list(out):
        f = rec.get("fields")
        if f is not None:
            rec["fields"] = {k: v for k, v in f.items() if v[0] != v[1]}
            if not rec["fields"] and not [k for k in rec["change"] if k in ("added", "deleted", "page added", "page deleted")]:
                out.remove(rec)
    return out


# ------------------------------------------------------------------------------------------------ what an agent sees
AI_KEYS = ("x", "y", "w", "h", "rot", "font", "size", "color", "b", "i", "u", "align", "valign", "lh", "fill", "stroke", "sw", "radius", "shape", "op",
           "group", "lock", "hide", "name", "list", "head", "dash", "label", "crop")


def el_for_ai(el, full=False):
    out = {"id": el["id"], "t": el.get("t")}
    for k in AI_KEYS:
        v = el.get(k)
        if v is None or v is False or v == "":
            continue
        out[k] = rnd(v) if isinstance(v, float) else v
    t = plain(el)
    if t:
        out["text"] = t if full or len(t) <= 400 else t[:400] + f"… (+{len(t) - 400} characters)"
    if el.get("t") == "table":
        out["cells"] = [[(c or {}).get("text", "") for c in row] for row in (el.get("cells") or [])]
    src = el.get("src") or {}
    if src.get("k") in ("text", "image", "region", "shade") and not el.get("reflow") and not (el.get("t") == "image" and el.get("asset")):
        out["from_pdf"] = True                 # still the PDF's own content: moving and scaling keep it exact
    if full:
        for k in ("paras", "d", "vb", "asset", "cols", "rows", "pad", "ls", "shadow"):
            if el.get(k) is not None:
                out[k] = el[k]
    return out


def get_state(path, agent=None, page=None, ids=None, detail=None, peek=False, chat=None):
    """The document as an agent needs it: the revision, the pages, the page in view with its elements, the selection,
    and what the person changed since this agent last read or edited it."""
    doc = doc_for(path)
    agent = agent or "ai"
    with doc.lock:
        doc.check_disk()
        if chat:
            doc.chat = chat
        pages = doc.scene["pages"]
        pg = None
        if page not in (None, "", "all"):
            pg = doc.page(page)
        elif page != "all":
            pg = doc.page(doc.sel.get("page"), must=False) or (pages[0] if pages else None)
        full = detail == "full"
        out = {"path": doc.path, "kind": doc.kind, "rev": doc.rev, "unit": "points (1/72 inch), origin top left, y down; rot in degrees clockwise",
               "saved": doc.rev == doc.saved_rev, "autosave": doc.autosave,
               "pages": [{"id": p["id"], "n": k + 1, "w": p["w"], "h": p["h"], "elements": len([e for e in p.get("els") or [] if e.get("layer") != "master"]) if not p.get("lazy") else "not read yet",
                          **({"animations": len(p["anims"])} if p.get("anims") else {})} for k, p in enumerate(pages)]}
        show = pages if page == "all" else ([pg] if pg else [])
        want = set(ids or [])
        out["page" if page != "all" else "page_details"] = None
        details = []
        for p in show:
            doc.ensure_page(p)
            els = [el_for_ai(e, full or e["id"] in want) for e in p.get("els") or [] if e.get("layer") != "master" and (not want or e["id"] in want)]
            d = {"id": p["id"], "w": p["w"], "h": p["h"], "bg": p.get("bg"), "els": els}
            if p.get("anims"):
                d["anims"] = p["anims"]
            back = len([e for e in p.get("els") or [] if e.get("layer") == "master"])
            if back:
                d["master_backdrop_elements"] = back
            details.append(d)
        if page == "all":
            out["page_details"] = details
            out.pop("page", None)
        else:
            out["page"] = details[0] if details else None
        out["selection"] = {"page": doc.sel.get("page"), "ids": list(doc.sel.get("ids") or [])}
        since = doc.seen.get(agent)
        if since is None:
            out["human_edits_since_last_ai_read"] = {"first_read": True, "edits": [], "log": []}
        else:
            others = [c for c in doc.log if c["rev"] > since and not (c.get("agent") == agent)]
            out["human_edits_since_last_ai_read"] = {"from_rev": since, "to_rev": doc.rev, "edits": net_edits(others),
                                                     "log": [f"r{c['rev']} {c['who']}: {c['summary']}" for c in others[-30:]]}
        if not peek:
            doc.seen[agent] = doc.rev
            if chat:
                doc.noted[chat] = doc.rev
            doc.persist()
        return out


def chat_note(chat_id):
    """A few lines for the model, added to the person's message when a Studio document is open beside that chat and
    they have edited it (or selected something and asked from the Studio's prompt bar) since the model last looked."""
    if not chat_id:
        return ""
    notes = []
    with _docs_lock:
        docs = [d for d in _docs.values() if d.chat == chat_id and d.scene is not None]
    for doc in docs:
        with doc.lock:
            agent = "chat:" + str(chat_id)
            armed = doc.armed.pop(chat_id, False)
            first_open = chat_id not in doc.noted and agent not in doc.seen
            base = max(doc.noted.get(chat_id, -1), doc.seen.get(agent, -1))
            person = human()
            edits = [c for c in doc.log if c["rev"] > base and c["who"] == person] if base >= 0 else []
            if not armed and not edits and not first_open:
                continue
            if time.time() - doc.touched > 6 * 3600 and not armed:
                continue
            pg = doc.page(doc.sel.get("page"), must=False)
            lines = [f"[Studio] {Path(doc.path).name} ({doc.path}) is open in the editor beside this chat: rev {doc.rev}" +
                     (f", page {pg['id']} ({pg['w']:g} x {pg['h']:g} pt)" if pg else "") + "."]
            sel = [doc.find(i, must=False)[2] for i in (doc.sel.get("ids") or [])]
            sel = [e for e in sel if e]
            if sel:
                lines.append("Selected on the canvas: " + "; ".join(_describe(e) for e in sel[:8]) + (f"; and {len(sel) - 8} more" if len(sel) > 8 else "") + ".")
            if edits:
                lines.append(f"The user's own edits on the canvas since you last read it (rev {base} to {doc.rev}), newest last:")
                lines += [f"- r{c['rev']}: {c['summary']}" for c in edits[-12:]]
                if len(edits) > 12:
                    lines.insert(-12, f"- ({len(edits) - 12} earlier edits not listed)")
            lines.append(
                f"Edit this open document IN PLACE ({doc.path}): read with studio_get_state and change with studio_apply_ops (pass base_rev from the read) "
                f"so your edits appear live on top of the user's canvas and can be undone. Never spin off a duplicate or v2 file unless the user explicitly asks for a new file. "
                f"Without those MCP tools, use: python \"{APP.parent / 'tools' / 'studio.py'}\" state|apply \"{doc.path}\". "
                f"Only if a build script must regenerate the whole PDF from scratch (with no unsaved hand edits to preserve), write directly to \"{doc.path}\" and run "
                f"python \"{APP.parent / 'tools' / 'studio.py'}\" reload \"{doc.path}\" so the open canvas refreshes cleanly in place."
            )
            doc.noted[chat_id] = doc.rev
            notes.append("\n".join(lines))
    return "\n\n".join(notes)


def _describe(el):
    t = plain(el)
    what = {"text": "text", "image": "picture", "region": "figure", "table": "table", "opaque": el.get("label") or "object"}.get(el.get("t"), el.get("shape") or "shape")
    return f"{el['id']} ({what}" + (f" \"{t[:40]}{'…' if len(t) > 40 else ''}\"" if t else "") + f", {el.get('w', 0):g} x {el.get('h', 0):g} at {el.get('x', 0):g}, {el.get('y', 0):g})"


# ------------------------------------------------------------------------------------------------ assets and new files
def _image_size(data):
    if data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
        return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little")
    if data[:2] == b"\xff\xd8":
        i = 2
        while i + 9 < len(data):
            if data[i] != 0xFF:
                i += 1
                continue
            m = data[i + 1]
            if m in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                return int.from_bytes(data[i + 7:i + 9], "big"), int.from_bytes(data[i + 5:i + 7], "big")
            i += 2 + int.from_bytes(data[i + 2:i + 4], "big")
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        if data[12:16] == b"VP8X":
            return 1 + int.from_bytes(data[24:27], "little"), 1 + int.from_bytes(data[27:30], "little")
        if data[12:16] == b"VP8 ":
            return int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF
    return 0, 0


def add_asset(doc, data, name=""):
    """Keep a picture with the document. Returns (asset name, width, height in pixels)."""
    w, h = _image_size(data)
    ext = {b"\x89PNG": "png", b"\xff\xd8\xff": "jpg", b"GIF8": "gif", b"RIFF": "webp"}.get(data[:4], {b"\xff\xd8": "jpg"}.get(data[:2]))
    if ext is None:
        ext = "jpg" if data[:3] == b"\xff\xd8\xff" else None
    if ext is None or not w:
        raise StudioError("that is not a PNG, JPEG, GIF or WebP picture")
    asset = hashlib.sha1(data).hexdigest()[:16] + "." + ext
    d = doc.dir / "assets"
    d.mkdir(parents=True, exist_ok=True)
    f = d / asset
    if not f.exists():
        f.write_bytes(data)
    return asset, w, h


def add_asset_file(doc, path):
    p = Path(os.path.expanduser(str(path)))
    if not p.is_absolute():
        p = Path(doc.path).parent / p
    if not p.is_file():
        raise StudioError(f"no such picture: {p}")
    return add_asset(doc, p.read_bytes(), p.name)


def create(folder, name, kind="pdf", preset=None, tpl="blank", title=None):
    """Make a new poster (.pdf) or presentation (.pptx) and open it. Returns the document."""
    kind = "pptx" if kind in ("pptx", "presentation", "slides", "deck") else "pdf"
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", str(name or ("Presentation" if kind == "pptx" else "Poster"))).strip().rstrip(".") or "Untitled"
    stem = re.sub(r"\.(pdf|pptx)$", "", stem, flags=re.I)
    folder = Path(os.path.expanduser(str(folder)))
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{stem}.{kind}"
    n = 1
    while path.exists():
        n += 1
        path = folder / f"{stem} {n}.{kind}"
    scene = template(kind, str(preset or "").lower(), tpl, title or stem)
    doc = Doc(path)
    doc.dir.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(doc.dir, ignore_errors=True)
    doc.dir.mkdir(parents=True, exist_ok=True)
    pg0 = scene["pages"][0]
    worker.call("new", state=str(doc.dir), kind=kind, w=pg0["w"], h=pg0["h"])
    doc.scene = scene
    doc.rev = 1
    doc.saved_rev = 0
    doc._log({"rev": 1, "who": human(), "at": time.time(), "summary": f"made a new {'presentation' if kind == 'pptx' else 'poster'} ({tpl})",
              "changes": [{"id": "*", "kind": ["created"]}]})
    try:                                                      # text boxes get the height their words need
        els = [e for pg in scene["pages"] for e in pg["els"] if e.get("t") == "text"]
        heights = worker.call("measure", els=els, timeout=30).get("heights") or {}
        for e in els:
            if heights.get(e["id"]) and heights[e["id"]] > float(e["h"]):
                e["h"] = rnd(heights[e["id"]])
    except StudioError:
        pass
    with _docs_lock:
        _docs[doc.key] = doc
    doc.save(force=True)
    publish({"type": "file", "path": str(path), "change": "created"})
    return doc


# ------------------------------------------------------------------------------------------------ agent tools
from .studio_tools import TOOLS  # noqa: E402  (plain data, also read by servers/agents.py)


def tool_call(name, args, chat=None):
    """Run one of TOOLS. Returns (text for the model, is_error)."""
    args = args or {}
    agent = ("chat:" + str(chat)) if chat else str(args.get("agent") or "ai")
    try:
        if name == "studio_get_state":
            res = get_state(_tool_path(args), agent=agent, page=args.get("page"), ids=args.get("ids"), detail=args.get("detail"), chat=chat)
        elif name == "studio_apply_ops":
            res = apply_ops(_tool_path(args), args.get("ops"), who="ai", base_rev=args.get("base_rev"), summary=args.get("summary"), agent=agent,
                            strict=bool(args.get("strict")), chat=chat)
        elif name == "studio_new":
            kind = str(args.get("kind") or "poster").lower()
            doc = create(args.get("folder") or "", args.get("name") or "", "pptx" if kind in ("presentation", "pptx", "slides", "deck") else "pdf",
                         args.get("preset"), str(args.get("template") or "blank").lower(), args.get("title"))
            if chat:
                doc.chat = chat
            publish({"type": "studio_open", "path": doc.path, "chat": chat})
            res = get_state(doc.path, agent=agent, chat=chat)
        else:
            return f"unknown tool {name}", True
        return json.dumps(res, ensure_ascii=False, separators=(",", ":")), False
    except Conflict as c:
        return json.dumps(c.payload, ensure_ascii=False, separators=(",", ":")), True
    except (StudioError, FileNotFoundError, PermissionError, ValueError, KeyError, TypeError) as e:
        return f"Error: {e}", True


def _tool_path(args):
    p = str(args.get("path") or "").strip().strip('"')
    if not p:
        raise StudioError("path is required (the .pdf or .pptx file)")
    p = Path(os.path.expanduser(p))
    if not p.is_absolute():
        raise StudioError("path must be absolute")
    if p.suffix.lower() not in (".pdf", ".pptx"):
        raise StudioError("the Studio opens .pdf and .pptx files")
    return str(p)


# ------------------------------------------------------------------------------------------------ HTTP
def _safe(p):
    from . import tools
    path = Path(os.path.normpath(os.path.expanduser(str(p or ""))))
    if not p or not path.is_absolute():
        raise ValueError("path must be absolute")
    if tools.DENY_RE.search(str(path)):
        raise PermissionError("that is a credential store")
    return str(path)


def _doc(q):
    if q.get("doc"):
        return doc_by_key(re.sub(r"[^0-9a-f]", "", str(q["doc"])))
    return doc_for(_safe(q.get("path")))


def open_payload(doc, chat=None):
    with doc.lock:
        if chat:
            doc.chat = chat
        doc.touched = time.time()
        return {"doc": doc.key, "path": doc.path, "kind": doc.kind, "rev": doc.rev, "scene": doc.scene, "saved": doc.rev == doc.saved_rev,
                "autosave": doc.autosave, "undo": len(doc.undo), "redo": len(doc.redo), "user": human(), "sel": doc.sel,
                "disk_changed": doc.disk_changed, "save_error": doc.save_error,
                "log": [{k: c.get(k) for k in ("rev", "who", "at", "summary")} for c in doc.log[-40:]]}


_cache_guard = threading.Lock()
_layers_cache = {}          # (doc_key, file_sig, src_i, px_int) -> layers dict
_layers_locks = {}          # cache_key -> threading.Lock (single-flight)
_thumb_locks = {}           # str(out_path) -> threading.Lock (single-flight)
_fonts_lock = threading.Lock()
_fonts_cache = None         # list of font family names once fetched from worker
_font_file_lock = threading.Lock()
_font_file_cache = {}       # (family, bold, italic) -> str path or ""


def _invalidate_doc_caches(doc_key):
    with _cache_guard:
        for k in [k for k in _layers_cache if k[0] == doc_key]:
            _layers_cache.pop(k, None)


def _layers_files_exist(doc_dir, payload):
    if not isinstance(payload, dict):
        return False
    rel_dir = payload.get("dir")
    if not rel_dir:
        return False
    base = Path(doc_dir) / rel_dir
    for key in ("text", "images", "rest"):
        name = payload.get(key)
        if name and not (base / name).is_file():
            return False
    sprites = payload.get("sprites") or {}
    if isinstance(sprites, dict):
        for name in sprites.values():
            if name and not (base / name).is_file():
                return False
    return True


def _get_layers_cached(doc, pg, px):
    src_i = pg["src"]["i"]
    px_int = int(round(float(px)))
    sig = tuple(doc.file_sig) if isinstance(doc.file_sig, list) else doc.file_sig
    pv = int((doc.scene or {}).get("pv") or 1)
    cache_key = (doc.key, sig, pv, src_i, px_int)
    with _cache_guard:
        hit = _layers_cache.get(cache_key)
        if hit is not None and _layers_files_exist(doc.dir, hit):
            return hit
        lk = _layers_locks.get(cache_key)
        if lk is None:
            lk = threading.Lock()
            _layers_locks[cache_key] = lk
    with lk:
        with _cache_guard:
            hit = _layers_cache.get(cache_key)
            if hit is not None and _layers_files_exist(doc.dir, hit):
                return hit
        res = worker.call("layers", state=str(doc.dir), i=src_i, px=float(px_int), timeout=180)
        payload = {k: v for k, v in res.items() if k not in ("id", "ok")}
        payload["v"] = f"{sig[0]}-{sig[1]}-p{pv}" if sig else f"{doc.rev0}-p{pv}"
        with _cache_guard:
            if len(_layers_cache) > 128:
                _layers_cache.clear()
            _layers_cache[cache_key] = payload
            _layers_locks.pop(cache_key, None)
        return payload


def _get_fonts_cached():
    global _fonts_cache
    if _fonts_cache is not None:
        return _fonts_cache
    with _fonts_lock:
        if _fonts_cache is not None:
            return _fonts_cache
        fams = worker.call("fonts", timeout=60).get("families") or []
        _fonts_cache = list(fams)
        return _fonts_cache


def _get_font_file_cached(family, bold, italic):
    fkey = (family, bool(bold), bool(italic))
    with _font_file_lock:
        hit = _font_file_cache.get(fkey)
    if hit is not None:
        if not hit:
            return Path("")
        p = Path(hit)
        if p.is_file():
            return p
    res = worker.call("font_file", family=family, b=bool(bold), i=bool(italic), timeout=60)
    raw = str(res.get("path") or "")
    p = Path(raw) if raw else Path("")
    with _font_file_lock:
        if len(_font_file_cache) > 512:
            _font_file_cache.clear()
        _font_file_cache[fkey] = str(p) if p.is_file() else ""
    return p


def _ensure_thumb(doc, pg, px):
    with doc.lock:
        scene = {"kind": doc.kind, "pages": [copy.deepcopy(pg)]}
        out = doc.dir / "thumbs" / f"{pg['id']}-{doc.page_rev.get(pg['id'], doc.rev0)}-{px}.png"
    if out.is_file():
        return out
    tkey = str(out)
    with _cache_guard:
        lk = _thumb_locks.get(tkey)
        if lk is None:
            lk = threading.Lock()
            _thumb_locks[tkey] = lk
    try:
        with lk:
            if not out.is_file():
                out.parent.mkdir(parents=True, exist_ok=True)
                for old in out.parent.glob(f"{pg['id']}-*-{px}.png"):
                    try:
                        old.unlink()
                    except OSError:
                        pass
                worker.call("export", state=str(doc.dir), scene=scene, out=str(out), format="png", page=0, px=px, timeout=120)
    finally:
        with _cache_guard:
            if _thumb_locks.get(tkey) is lk and not lk.locked():
                _thumb_locks.pop(tkey, None)
    return out


def http_get(h, path, q):
    """GET /api/studio/..."""
    if path == "/api/studio/open":
        return h._json(open_payload(_doc(q), q.get("chat")))
    if path == "/api/studio/state":                         # what an agent's studio_get_state returns
        return h._json(get_state(_safe(q.get("path")), agent=q.get("agent") or "ai", page=q.get("page"), ids=[i for i in (q.get("ids") or "").split(",") if i] or None,
                                 detail=q.get("detail"), peek=q.get("peek") == "1"))
    if path == "/api/studio/page":
        doc = _doc(q)
        with doc.lock:
            pg = doc.ensure_page(doc.page(q.get("page")))
            return h._json({"page": pg, "rev": doc.rev})
    if path == "/api/studio/layers":
        doc = _doc(q)
        pg = doc.page(q.get("page"))
        if not pg.get("src") or doc.kind != "pdf":
            return h._json({"layers": None})
        return h._json({"layers": _get_layers_cached(doc, pg, float(q.get("px") or 1700))})
    if path == "/api/studio/file":
        doc = _doc(q)
        rel = str(q.get("f") or "").replace("\\", "/")
        target = (doc.dir / rel).resolve()
        if doc.dir.resolve() not in target.parents or not target.is_file() or target.suffix.lower() not in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"):
            return h._bytes(b"not found", "text/plain", 404)
        ctype = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif", ".webp": "image/webp", ".svg": "image/svg+xml"}[target.suffix.lower()]
        return _send(h, target.read_bytes(), ctype, cache=True, sandbox=target.suffix.lower() == ".svg")
    if path == "/api/studio/thumb":
        doc = _doc(q)
        pg = doc.page(q.get("page"))
        px = max(80, min(2400, int(q.get("px") or 320)))
        out = _ensure_thumb(doc, pg, px)
        return _send(h, out.read_bytes(), "image/png", cache=True)
    if path == "/api/studio/fonts":
        return h._json({"families": _get_fonts_cached()})
    if path == "/api/studio/font":
        f = _get_font_file_cached(q.get("family") or "Arial", q.get("b") == "1", q.get("i") == "1")
        if not f.is_file():
            return h._bytes(b"not found", "text/plain", 404)
        ctype = {".ttf": "font/ttf", ".otf": "font/otf", ".ttc": "font/collection"}.get(f.suffix.lower(), "application/octet-stream")
        return _send(h, f.read_bytes(), ctype, cache=True)
    if path == "/api/studio/log":
        doc = _doc(q)
        since = int(q.get("since") or 0)
        return h._json({"rev": doc.rev, "log": [{k: v for k, v in c.items() if k != "prims"} for c in doc.log if c["rev"] > since][-200:]})
    if path == "/api/studio/presets":
        return h._json({"presets": {k: list(v) for k, v in PRESETS.items()}})
    if path == "/api/studio/worker":
        try:
            return h._json({"ok": True, **{k: v for k, v in worker.call("ping", timeout=60).items() if k not in ("id",)}, "python_path": worker.python})
        except StudioError as e:
            return h._json({"ok": False, "error": str(e)})
    return h._json({"error": "unknown"}, 404)


def _send(h, data, ctype, cache=False, sandbox=False):
    h.send_response(200)
    h.send_header("Content-Type", ctype)
    h.send_header("Content-Length", str(len(data)))
    h.send_header("Cache-Control", "private, max-age=86400, immutable" if cache else "no-store")
    h.send_header("X-Content-Type-Options", "nosniff")
    if sandbox:
        h.send_header("Content-Security-Policy", "sandbox")
    h.end_headers()
    h.wfile.write(data)


def http_post(h, path, b):
    """POST /api/studio/..."""
    try:
        return _post(h, path, b)
    except Conflict as c:
        return h._json(c.payload, 409)
    except StudioError as e:
        return h._json({"error": str(e)}, 400)


def _post(h, path, b):
    if path == "/api/studio/tool":                          # an agent's tool call (servers/agents.py, tools/studio.py)
        text, err = tool_call(str(b.get("name") or ""), b.get("args") or {}, b.get("chat") or None)
        return h._json({"ok": not err, "text": text})
    if path == "/api/studio/ops":
        who = b.get("who") or human()
        res = apply_ops(_safe(b.get("path")) if b.get("path") else doc_by_key(str(b.get("doc") or "")).path, b.get("ops"), who=who, base_rev=b.get("base_rev"),
                        client=b.get("client"), summary=b.get("summary"), agent=b.get("agent"), strict=bool(b.get("strict")), chat=b.get("chat"))
        d = _doc(b)
        res.update({"undo": len(d.undo), "redo": len(d.redo)})
        return h._json(res)
    if path == "/api/studio/new":
        doc = create(_safe(b.get("dir")), b.get("name") or "", b.get("kind") or "pdf", b.get("preset"), str(b.get("template") or "blank"), b.get("title"))
        if b.get("chat"):
            doc.chat = b["chat"]
        return h._json({"path": doc.path, "doc": doc.key})
    doc = _doc(b)
    if path in ("/api/studio/undo", "/api/studio/redo"):
        c = doc.do_undo(b.get("who") or human(), redo=path.endswith("redo"))
        return h._json({"ok": bool(c), "rev": doc.rev, "summary": c["summary"] if c else None, "undo": len(doc.undo), "redo": len(doc.redo)})
    if path == "/api/studio/select":
        with doc.lock:
            doc.sel = {"page": b.get("page") or doc.sel.get("page"), "ids": [str(i) for i in (b.get("ids") or [])][:200]}
            if b.get("chat"):
                doc.chat = b["chat"]
            doc.touched = time.time()
        return h._json({"ok": True})
    if path == "/api/studio/arm":                           # the Studio's prompt bar: the next message from this chat carries the note
        with doc.lock:
            if b.get("chat"):
                doc.chat = b["chat"]
                doc.armed[b["chat"]] = True
            if "ids" in b:
                doc.sel = {"page": b.get("page") or doc.sel.get("page"), "ids": [str(i) for i in (b.get("ids") or [])][:200]}
        return h._json({"ok": True, "rev": doc.rev})
    if path == "/api/studio/save":
        return h._json(doc.save(force=bool(b.get("force"))))
    if path == "/api/studio/export":
        return h._json(doc.export(str(b.get("format") or "pdf"), b.get("to"), b.get("page"), b.get("px")))
    if path == "/api/studio/settings":
        with doc.lock:
            if "autosave" in b:
                doc.autosave = bool(b["autosave"])
                if doc.autosave and doc.rev != doc.saved_rev:
                    doc.schedule_save()
            doc.persist(now=True)
        return h._json({"autosave": doc.autosave})
    if path == "/api/studio/asset":
        data = base64.b64decode(b.get("data") or "")
        if len(data) > 60 * 1024 * 1024:
            raise StudioError("that picture is over 60 MB")
        asset, w, hgt = add_asset(doc, data, b.get("name") or "")
        return h._json({"asset": asset, "w": w, "h": hgt})
    if path == "/api/studio/reload":                        # reload from disk (or keep the canvas version)
        with doc.lock:
            if b.get("take") == "disk":
                if b.get("if_clean") and doc.rev != doc.saved_rev:
                    doc.disk_changed = True
                    return h._json({"error": "the open canvas has unsaved edits; apply edits via studio_apply_ops or pass force to replace from disk", "conflict": True, "rev": doc.rev}, 409)
                why = "reloaded the file from disk" if doc.rev == doc.saved_rev else "read the file again: it changed on disk (edits made here were dropped)"
                doc._import(doc.rev, why)
                doc.disk_changed = False
                publish({"type": "studio", "doc": doc.key, "path": doc.path, "rev": doc.rev, "who": "file", "reload": True, "summary": "The file was reloaded from disk"})
                return h._json(open_payload(doc))
        return h._json(doc.save(force=True))
    if path == "/api/studio/revert":                        # back to the file as it was before the Studio first wrote it
        with doc.lock:
            orig = doc.dir / ("original." + doc.kind)
            if not orig.exists():
                raise StudioError("the original copy is not kept for this file")
            shutil.copyfile(orig, doc.path)
            doc._import(doc.rev, "put the original file back")
            publish({"type": "studio", "doc": doc.key, "path": doc.path, "rev": doc.rev, "who": "file", "reload": True})
            return h._json(open_payload(doc))
    return h._json({"error": "unknown"}, 404)
