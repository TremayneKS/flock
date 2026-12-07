"""The built-in Browser: a real Chrome that Flock starts headless and drives over the DevTools protocol (CDP), with the
Python standard library only (no Node, no Playwright). Chrome is preferred; Microsoft Edge or Chromium is used only when
Chrome is not installed (setting "browser_channel" picks one, "browser_path" points at any Chromium-based browser).

The agent's Browser tool and the Browser tab in the right-hand panel share one session: you watch what the agent does,
live, and can click, type and scroll in the same page yourself. WebSearch and WebFetch never use it; they stay on the
fast, silent HTTP search server (servers/search.py).

- A fresh, empty profile in a temporary folder (none of your cookies, logins or extensions), deleted when it closes.
- Any http(s) page, localhost included: it is there to check what you build. Project files are opened through the
  preview server (tools.py) so their scripts work.
- Downloads land in FLOCK_HOME/browser/downloads (setting "browser_downloads"), never in your own Downloads folder.
- alert/confirm/prompt dialogs are answered at once, so a page cannot hang the session; they show in the console log.
- Links that would open a new tab open in the same tab, so the page you see is the page the agent is on.
"""
import base64
import glob
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import config, osutil

VIEW_W, VIEW_H = 1280, 800
IDLE_CLOSE = 20 * 60          # close the browser after this long with no action and nobody watching
MAX_TYPE = 20_000
TAB_CLICK_GRACE = 0.35        # after a click: how long to look for a navigation starting before calling it settled


class BrowserError(Exception):
    pass


class Hung(BrowserError):
    """The page stopped answering (its script is stuck): the session was restarted."""


# ------------------------------------------------------------------------------------------------ finding a browser
def _which(*names):
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return ""


def _playwright_chromium():
    """Playwright's own Chromium build (install.py downloads it when no browser is installed)."""
    roots = [os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or ""]
    if os.name == "nt":
        roots.append(os.path.join(os.environ.get("LOCALAPPDATA") or "", "ms-playwright"))
        pats = ["chromium-*/chrome-win*/chrome.exe"]
    elif sys.platform == "darwin":
        roots.append(os.path.expanduser("~/Library/Caches/ms-playwright"))
        pats = ["chromium-*/chrome-mac*/Chromium.app/Contents/MacOS/Chromium",
                "chromium-*/chrome-mac*/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"]
    else:
        roots.append(os.path.expanduser("~/.cache/ms-playwright"))
        pats = ["chromium-*/chrome-linux*/chrome"]
    for r in roots:
        if not r or not os.path.isdir(r):
            continue
        for pat in pats:
            hits = sorted(glob.glob(os.path.join(r, pat)), reverse=True)     # newest build first
            if hits:
                return hits[0]
    return ""


def candidates():
    """[(kind, path)] of installed browsers, Chrome first, then Edge, then Chromium."""
    out = []
    if os.name == "nt":
        roots = [os.environ.get(k) for k in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432")]
        roots = [r for i, r in enumerate(roots) if r and r not in roots[:i]]
        table = (("chrome", ("Google", "Chrome", "Application", "chrome.exe")),
                 ("msedge", ("Microsoft", "Edge", "Application", "msedge.exe")),
                 ("chromium", ("Chromium", "Application", "chrome.exe")))
        for kind, parts in table:
            for r in roots:
                p = os.path.join(r, *parts)
                if os.path.isfile(p):
                    out.append((kind, p))
                    break
    elif sys.platform == "darwin":
        apps = [os.path.expanduser("~/Applications"), "/Applications"]
        table = (("chrome", "Google Chrome.app/Contents/MacOS/Google Chrome"),
                 ("msedge", "Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
                 ("chromium", "Chromium.app/Contents/MacOS/Chromium"))
        for kind, rel in table:
            for a in apps:
                p = os.path.join(a, rel)
                if os.path.isfile(p):
                    out.append((kind, p))
                    break
    else:
        table = (("chrome", ("google-chrome", "google-chrome-stable", "/opt/google/chrome/chrome")),
                 ("msedge", ("microsoft-edge", "microsoft-edge-stable", "/opt/microsoft/msedge/msedge")),
                 ("chromium", ("chromium", "chromium-browser", "/snap/bin/chromium")))
        for kind, names in table:
            p = next((n for n in names if n.startswith("/") and os.path.isfile(n)), "") or _which(*[n for n in names if not n.startswith("/")])
            if p:
                out.append((kind, p))
    pw = _playwright_chromium()
    if pw:
        out.append(("chromium", pw))
    return out


def find(cfg=None):
    """(kind, path) of the browser to start, or ("", "") when there is none."""
    cfg = cfg if cfg is not None else config.peek()
    own = str(cfg.get("browser_path") or "").strip()
    if own:
        p = os.path.expanduser(own)
        return ("custom", p) if os.path.isfile(p) else ("", "")
    found = candidates()
    want = str(cfg.get("browser_channel") or "").strip().lower()
    want = {"edge": "msedge", "google-chrome": "chrome"}.get(want, want)
    if want:
        for kind, p in found:
            if kind == want:
                return kind, p
    return found[0] if found else ("", "")


def available():
    return bool(find()[1])


NAMES = {"chrome": "Google Chrome", "msedge": "Microsoft Edge", "chromium": "Chromium", "custom": "your browser"}


# ------------------------------------------------------------------------------------------------ the CDP connection
class _Conn:
    """A minimal RFC 6455 WebSocket client for the loopback DevTools socket, with a reader thread: replies wake the
    caller waiting for them, events go to on_event (which must not block; it may send() but never call())."""

    def __init__(self, ws_url, on_event, timeout=10):
        u = urllib.parse.urlsplit(ws_url)
        host, port = u.hostname or "127.0.0.1", u.port or 80
        path = u.path + ("?" + u.query if u.query else "")
        self.sock = socket.create_connection((host, port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        self.sock.sendall((f"GET {path} HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                           f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise BrowserError("the browser closed the connection")
            buf += chunk
        head, self.buf = buf.split(b"\r\n\r\n", 1)
        if b" 101 " not in head.split(b"\r\n", 1)[0]:
            raise BrowserError("the browser refused the DevTools connection")
        self.sock.settimeout(None)
        self.on_event = on_event
        self.seq = 0
        self.pending = {}
        self.plock = threading.Lock()
        self.wlock = threading.Lock()
        self.alive = True
        threading.Thread(target=self._reader, name="browser-cdp", daemon=True).start()

    def _read_exact(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(1 << 20)
            if not chunk:
                raise BrowserError("the browser connection closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _recv(self):
        parts = []
        while True:
            b1, b2 = self._read_exact(2)
            op, n = b1 & 0x0F, b2 & 0x7F
            if n == 126:
                n = struct.unpack("!H", self._read_exact(2))[0]
            elif n == 127:
                n = struct.unpack("!Q", self._read_exact(8))[0]
            mask = self._read_exact(4) if (b2 & 0x80) else None
            data = self._read_exact(n)
            if mask:
                data = bytes(b ^ mask[i & 3] for i, b in enumerate(data))
            if op == 8:
                raise BrowserError("the browser closed the session")
            if op == 9:                                   # ping -> pong
                self._frame(0xA, data)
                continue
            if op in (0, 1, 2):
                parts.append(data)
                if b1 & 0x80:                             # FIN: the message is complete
                    return b"".join(parts).decode("utf-8", "replace")

    def _frame(self, op, data):
        mask = os.urandom(4)
        hdr = bytearray([0x80 | op])
        n = len(data)
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack("!H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack("!Q", n)
        hdr += mask
        if n:
            iv = int.from_bytes(mask * (n // 4 + 1), "little")      # xor in one go: fast even for big messages
            data = (int.from_bytes(data, "little") ^ (iv & ((1 << (8 * n)) - 1))).to_bytes(n, "little")
        with self.wlock:
            self.sock.sendall(bytes(hdr) + data)

    def _reader(self):
        try:
            while True:
                msg = json.loads(self._recv())
                if "id" in msg:
                    with self.plock:
                        slot = self.pending.pop(msg["id"], None)
                    if slot:
                        slot[1] = msg
                        slot[0].set()
                else:
                    try:
                        self.on_event(msg)
                    except Exception:
                        pass
        except Exception:
            pass
        self.alive = False
        with self.plock:
            slots, self.pending = list(self.pending.values()), {}
        for s in slots:
            s[0].set()

    def send(self, method, params=None):
        """Fire and forget (acks, dialog answers): safe from the reader thread."""
        with self.plock:
            self.seq += 1
            cid = self.seq
        try:
            self._frame(0x1, json.dumps({"id": cid, "method": method, "params": params or {}}).encode())
        except OSError:
            self.alive = False

    def call(self, method, params=None, timeout=20):
        if not self.alive:
            raise BrowserError("the browser is not running")
        slot = [threading.Event(), None]
        with self.plock:
            self.seq += 1
            cid = self.seq
            self.pending[cid] = slot
        try:
            self._frame(0x1, json.dumps({"id": cid, "method": method, "params": params or {}}).encode())
        except OSError as e:
            with self.plock:
                self.pending.pop(cid, None)
            raise BrowserError(f"the browser connection failed ({e.__class__.__name__})") from None
        if not slot[0].wait(timeout):
            with self.plock:
                self.pending.pop(cid, None)
            raise Hung(f"the browser did not answer {method} within {timeout:g} s")
        msg = slot[1]
        if msg is None:
            raise BrowserError("the browser stopped")
        if "error" in msg:
            raise BrowserError(str(msg["error"].get("message") or "browser error"))
        return msg.get("result") or {}

    def close(self):
        self.alive = False
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ------------------------------------------------------------------------------------------------ page scripts
# Numbers every visible control (data-fl-ref) and returns them with the page's text: the agent clicks and types by
# number, the same way it reads them.
_JS_SNAPSHOT = r"""(() => {
  const vis = (e) => { const r = e.getBoundingClientRect(); if (r.width < 2 || r.height < 2) return false;
    const s = getComputedStyle(e); return s.visibility !== 'hidden' && s.display !== 'none' && parseFloat(s.opacity) > 0; };
  document.querySelectorAll('[data-fl-ref]').forEach((e) => e.removeAttribute('data-fl-ref'));
  const sel = 'a[href], button, input, textarea, select, summary, [role="button"], [role="link"], [role="tab"], [role="checkbox"], [role="menuitem"], [role="textbox"], [contenteditable="true"], [onclick]';
  const els = []; let n = 0;
  for (const e of document.querySelectorAll(sel)) {
    const tag = e.tagName.toLowerCase(), type = (e.getAttribute('type') || '').toLowerCase();
    if (type === 'hidden') continue;
    const file = tag === 'input' && type === 'file';
    if (n >= 120 || (!file && !vis(e))) continue;
    n += 1; e.setAttribute('data-fl-ref', String(n));
    let label = (e.getAttribute('aria-label') || e.innerText || e.getAttribute('placeholder') || e.getAttribute('title') || e.getAttribute('name') || e.id || '').replace(/\s+/g, ' ').trim().slice(0, 80);
    if (tag === 'select') label = ((e.getAttribute('aria-label') || e.getAttribute('name') || e.id || 'choice') + ' = ' + (e.options[e.selectedIndex]?.text || '')).trim();
    const out = { i: n, tag, type: type || e.getAttribute('role') || '', label, file };
    if (tag === 'a') out.href = (e.getAttribute('href') || '').slice(0, 120);
    if ((tag === 'input' || tag === 'textarea') && !file && type !== 'checkbox' && type !== 'radio' && type !== 'password') out.value = String(e.value || '').slice(0, 80);
    if (type === 'checkbox' || type === 'radio') out.checked = !!e.checked;
    if (e.disabled) out.disabled = true;
    els.push(out);
  }
  const text = (document.body ? document.body.innerText : '').replace(/[ \t]+\n/g, '\n').replace(/\n{3,}/g, '\n\n').trim();
  return { url: location.href, title: document.title || '', text: text.slice(0, 9000), more: text.length > 9000,
           scroll: [Math.round(scrollY), Math.max(0, Math.round(document.documentElement.scrollHeight - innerHeight))], elements: els };
})()"""

# Same-tab navigation: a link or window.open that would start a new tab opens here instead, so the tab you watch is
# the one the agent drives.
_JS_SAME_TAB = r"""(() => {
  document.addEventListener('click', (e) => { const a = e.target && e.target.closest && e.target.closest('a[target]');
    if (a && a.target && a.target !== '_self') a.target = '_self'; }, true);
  const open = window.open;
  window.open = function (u, name, feat) { if (u) { try { location.href = new URL(u, location.href).href; } catch (e) {} return window; }
    return open.call(window, u, name, feat); };
})();"""

KEYS = {   # key name -> (code, keyCode, text)
    "enter": ("Enter", 13, "\r"), "tab": ("Tab", 9, ""), "escape": ("Escape", 27, ""), "esc": ("Escape", 27, ""),
    "backspace": ("Backspace", 8, ""), "delete": ("Delete", 46, ""), "space": ("Space", 32, " "), " ": ("Space", 32, " "),
    "arrowup": ("ArrowUp", 38, ""), "arrowdown": ("ArrowDown", 40, ""), "arrowleft": ("ArrowLeft", 37, ""),
    "arrowright": ("ArrowRight", 39, ""), "up": ("ArrowUp", 38, ""), "down": ("ArrowDown", 40, ""),
    "left": ("ArrowLeft", 37, ""), "right": ("ArrowRight", 39, ""), "home": ("Home", 36, ""), "end": ("End", 35, ""),
    "pageup": ("PageUp", 33, ""), "pagedown": ("PageDown", 34, ""),
    **{f"f{i}": (f"F{i}", 111 + i, "") for i in range(1, 13)},
}
KEY_NAMES = {"enter": "Enter", "tab": "Tab", "escape": "Escape", "esc": "Escape", "backspace": "Backspace", "delete": "Delete",
             "space": " ", " ": " ", "arrowup": "ArrowUp", "arrowdown": "ArrowDown", "arrowleft": "ArrowLeft",
             "arrowright": "ArrowRight", "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft", "right": "ArrowRight",
             "home": "Home", "end": "End", "pageup": "PageUp", "pagedown": "PageDown"}
MODS = {"alt": 1, "control": 2, "ctrl": 2, "meta": 4, "cmd": 4, "command": 4, "shift": 8}


def download_dir():
    own = str(config.peek().get("browser_downloads") or "").strip()
    return Path(os.path.expanduser(own)) if own else config.DATA / "browser" / "downloads"


def _blank_meta():
    return {"open": False, "loading": False, "url": "", "title": "", "error": "", "browser": "", "frame": 0,
            "w": VIEW_W, "h": VIEW_H}


# ------------------------------------------------------------------------------------------------ the session
class Session:
    """The one browser Flock runs. Every action holds self.lock, so the agent and the person take turns."""

    def __init__(self):
        self.lock = threading.RLock()
        self.proc = None
        self.prof = None
        self.conn = None
        self.kind = ""
        self.w, self.h = VIEW_W, VIEW_H
        self.meta = _blank_meta()
        self.img = b""                     # the latest JPEG of the page
        self.frame = 0                     # bumps with every new picture
        self.frame_cv = threading.Condition()
        self.console = []                  # [(seq, level, text)]
        self.console_seq = 0
        self.console_read = 0              # what the agent has already been shown
        self.nav = 0                       # main-frame navigations started
        self.loads = 0                     # load events
        self.dom = 0                       # DOMContentLoaded events
        self.dl_active = set()
        self.dl_done = []                  # [(name, path, bytes)] finished since the last action collected them
        self.casting = False
        self.watch_until = 0.0
        self.last_use = 0.0
        self._listeners = []
        self._last_note = 0.0
        self._note_pending = False
        self._look_t = None
        self._look_again = False
        threading.Thread(target=self._janitor, name="browser-janitor", daemon=True).start()

    # ---- listeners (the server forwards these to the page as {"type": "browser", ...})
    def listen(self, fn):
        self._listeners.append(fn)

    def _notify(self, force=False):
        """Tell listeners the state changed; frames alone are rate-limited to ~8 a second."""
        now = time.time()
        if not force and now - self._last_note < 0.12:
            if not self._note_pending:
                self._note_pending = True
                threading.Timer(0.13, self._notify_later).start()
            return
        self._last_note = now
        st = self.status()
        for fn in list(self._listeners):
            try:
                fn(st)
            except Exception:
                pass

    def _notify_later(self):
        self._note_pending = False
        self._notify(force=True)

    def status(self):
        return {**self.meta, "frame": self.frame, "w": self.w, "h": self.h,
                "available": bool(self.kind) or available(), "browser": NAMES.get(self.kind or find()[0], "")}

    # ---- events from the reader thread
    def _on_event(self, msg):
        m, p = msg.get("method") or "", msg.get("params") or {}
        if m == "Page.screencastFrame":
            if self.conn:
                self.conn.send("Page.screencastFrameAck", {"sessionId": p.get("sessionId")})
            try:
                self._set_img(base64.b64decode(p.get("data") or ""))
            except ValueError:
                pass
            self._look_soon()
        elif m == "Runtime.consoleAPICalled":
            parts = []
            for a in p.get("args") or []:
                v = a.get("value") if "value" in a else (a.get("description") or a.get("unserializableValue") or a.get("type"))
                parts.append(v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)[:500])
            self._log(p.get("type") or "log", " ".join(parts))
        elif m == "Runtime.exceptionThrown":
            d = p.get("exceptionDetails") or {}
            desc = (d.get("exception") or {}).get("description") or d.get("text") or "error"
            where = f" ({d.get('url')}:{d.get('lineNumber', 0) + 1})" if d.get("url") else ""
            self._log("error", "Uncaught " + str(desc).split("\n    at ")[0] + where)
        elif m == "Log.entryAdded":
            e = p.get("entry") or {}
            if e.get("level") in ("error", "warning") and "favicon.ico" not in str(e.get("url") or ""):
                self._log(e["level"], (e.get("text") or "") + (f" ({e.get('url')})" if e.get("url") else ""))
        elif m == "Page.javascriptDialogOpening":
            if self.conn:
                self.conn.send("Page.handleJavaScriptDialog", {"accept": True, "promptText": p.get("defaultPrompt") or ""})
            self._log("dialog", f"{p.get('type')}: {p.get('message')} (answered OK automatically)")
        elif m == "Page.frameStartedLoading" or (m == "Page.frameNavigated" and not (p.get("frame") or {}).get("parentId")):
            if m == "Page.frameNavigated":
                f = p.get("frame") or {}
                self.meta["url"] = f.get("url") or self.meta["url"]
                self.nav += 1
            else:
                self.meta["loading"] = True
            self._notify()
        elif m == "Page.frameStoppedLoading":
            self.meta["loading"] = False
            self._notify()
        elif m == "Page.domContentEventFired":
            self.dom += 1
        elif m == "Page.loadEventFired":
            self.loads += 1
        elif m in ("Browser.downloadWillBegin", "Page.downloadWillBegin"):
            self.dl_active.add(p.get("guid") or "dl")
            self._log("info", f"download started: {p.get('suggestedFilename') or p.get('url')}")
        elif m in ("Browser.downloadProgress", "Page.downloadProgress"):
            if p.get("state") in ("completed", "canceled"):
                self.dl_active.discard(p.get("guid") or "dl")
        elif m == "Inspector.targetCrashed":
            self._log("error", "the page crashed")

    def _look_soon(self):
        """The page repainted: its title or address may have changed by itself (a script, a hash link), so look again
        shortly. Runs off the reader thread; at most one look waits at a time, plus one after a burst of frames."""
        if self._look_t:
            self._look_again = True
            return
        self._look_t = threading.Timer(0.3, self._look)
        self._look_t.daemon = True
        self._look_t.start()

    def _look(self):
        c = self.conn
        try:
            if c and c.alive:
                r = c.call("Runtime.evaluate", {"expression": "[location.href, document.title]", "returnByValue": True}, timeout=3)
                v = (r.get("result") or {}).get("value")
                if isinstance(v, list) and len(v) == 2 and self.meta.get("open") and \
                        (v[0] != self.meta.get("url") or v[1] != self.meta.get("title")):
                    self.meta.update(url=v[0], title=v[1])
                    self._notify(force=True)
        except BrowserError:
            pass
        finally:
            self._look_t = None
            if self._look_again:
                self._look_again = False
                self._look_soon()

    def _log(self, level, text):
        self.console_seq += 1
        self.console.append((self.console_seq, level, str(text)[:2000]))
        if len(self.console) > 400:
            del self.console[:100]

    def _set_img(self, data):
        if not data:
            return
        with self.frame_cv:
            self.img = data
            self.frame += 1
            self.frame_cv.notify_all()
        self._notify()

    # ---- start and stop
    def _alive(self):
        return bool(self.conn and self.conn.alive and self.proc and self.proc.poll() is None)

    def ensure(self):
        if self._alive():
            return
        self._shutdown()
        kind, exe = find()
        if not exe:
            raise BrowserError("no Chrome, Edge or Chromium is installed (install Google Chrome, or set browser_path in "
                               "Settings to a Chromium-based browser)")
        self.kind = kind
        self.prof = tempfile.mkdtemp(prefix="flock-browser-")
        args = [exe, "--headless=new", "--remote-debugging-port=0", f"--user-data-dir={self.prof}",
                "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync",
                "--disable-background-networking", "--disable-default-apps", "--disable-component-update",
                "--mute-audio", "--password-store=basic", "--use-mock-keychain", f"--window-size={self.w},{self.h}",
                "about:blank"]
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            args.insert(1, "--no-sandbox")                    # Chrome refuses to run as root otherwise (containers)
        self.proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                     **osutil.group())
        port_file = Path(self.prof) / "DevToolsActivePort"
        ws_url, deadline = "", time.time() + 20
        while time.time() < deadline and not ws_url:
            if self.proc.poll() is not None:
                break
            try:
                port = int(port_file.read_text(encoding="utf-8").split()[0])
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=2) as r:
                    tabs = json.loads(r.read().decode("utf-8", "replace"))
                page = next((t for t in tabs if t.get("type") == "page" and t.get("webSocketDebuggerUrl")), None)
                ws_url = page["webSocketDebuggerUrl"] if page else ""
            except (OSError, ValueError, IndexError):
                pass
            if not ws_url:
                time.sleep(0.1)
        if not ws_url:
            self._shutdown()
            raise BrowserError(f"{NAMES.get(kind, 'the browser')} did not start")
        self.conn = _Conn(ws_url, self._on_event)
        c = self.conn
        for m in ("Page.enable", "Runtime.enable", "Log.enable", "Inspector.enable"):
            c.call(m, timeout=15)
        c.call("Emulation.setDeviceMetricsOverride", {"width": self.w, "height": self.h, "deviceScaleFactor": 1, "mobile": False})
        init = config.APP / "harness" / "browser_init.js"
        for src in ((init.read_text(encoding="utf-8") if init.exists() else ""), _JS_SAME_TAB):
            if src:
                c.call("Page.addScriptToEvaluateOnNewDocument", {"source": src})
        d = download_dir()
        d.mkdir(parents=True, exist_ok=True)
        try:
            c.call("Browser.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(d), "eventsEnabled": True})
        except BrowserError:
            c.call("Page.setDownloadBehavior", {"behavior": "allow", "downloadPath": str(d)})
        self.casting = False
        self.meta = {**_blank_meta(), "open": True, "url": "about:blank"}
        if time.time() < self.watch_until:
            self._cast(True)

    def _shutdown(self):
        if self.conn:
            if self.conn.alive and self.proc and self.proc.poll() is None:
                self.conn.send("Browser.close")               # a clean exit takes Chrome's helper processes with it
            self.conn.close()
            self.conn = None
        if self.proc:
            proc, self.proc = self.proc, None
            try:
                proc.wait(timeout=3)
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    osutil.kill_tree(proc.pid, timeout=10)    # the whole tree, while the parent still exists to walk it
                    proc.wait(timeout=5)
                except Exception:
                    pass
        if self.prof:
            prof, self.prof = self.prof, None
            for _ in range(10):                               # Windows keeps files locked for a moment after exit
                shutil.rmtree(prof, ignore_errors=True)
                if not os.path.exists(prof):
                    break
                time.sleep(0.2)
        self.casting = False
        self.meta = _blank_meta()
        self.dl_active.clear()

    def close(self):
        with self.lock:
            self._shutdown()
            self.img = b""
        self._notify(force=True)
        return "Browser closed."

    def _janitor(self):
        while True:
            time.sleep(2)
            try:
                if self.casting and time.time() > self.watch_until and self.lock.acquire(timeout=0.5):
                    try:
                        self._cast(False)
                    finally:
                        self.lock.release()
                if self.proc and time.time() - max(self.last_use, self.watch_until) > IDLE_CLOSE and self.lock.acquire(timeout=0.5):
                    try:
                        self._shutdown()
                    finally:
                        self.lock.release()
                    self._notify(force=True)
            except Exception:
                pass

    # ---- the live view
    def watch(self):
        """Someone has the Browser tab open: stream frames for the next few seconds."""
        self.watch_until = time.time() + 12               # the tab asks again at least every 8 s
        if self._alive() and not self.casting and self.lock.acquire(timeout=0.2):
            try:
                self._cast(True)
            finally:
                self.lock.release()

    def _cast(self, on):
        if not self.conn or not self.conn.alive:
            return
        if on and not self.casting:
            self.conn.send("Page.startScreencast", {"format": "jpeg", "quality": 72, "maxWidth": self.w,
                                                    "maxHeight": self.h, "everyNthFrame": 1})
            self.casting = True
        elif not on and self.casting:
            self.conn.send("Page.stopScreencast")
            self.casting = False

    def wait_frame(self, after, timeout=10):
        """The next picture newer than `after`, waiting up to `timeout` seconds: (frame, jpeg) or (frame, b"")."""
        self.watch()
        end = time.time() + timeout
        with self.frame_cv:
            while self.frame <= after and time.time() < end:
                self.frame_cv.wait(max(0.05, end - time.time()))
            return self.frame, (self.img if self.frame > after else b"")

    def capture(self):
        """A fresh JPEG of the page (also the live view's latest frame)."""
        r = self.conn.call("Page.captureScreenshot", {"format": "jpeg", "quality": 80}, timeout=20)
        data = base64.b64decode(r.get("data") or "")
        self._set_img(data)
        return data

    # ---- helpers
    def _eval(self, expr, timeout=15):
        r = self.conn.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True,
                                                "userGesture": True}, timeout=timeout)
        if "exceptionDetails" in r:
            d = r["exceptionDetails"]
            raise BrowserError(str((d.get("exception") or {}).get("description") or d.get("text") or "script error")[:600])
        return (r.get("result") or {}).get("value")

    def _wait_load(self, nav0, loads0, secs=20):
        """After something that may navigate: wait for the new page's load event (or its DOM plus a moment)."""
        end = time.time() + secs
        dom_at = None
        while time.time() < end:
            if self.loads > loads0 and self.nav > nav0:
                break
            if self.dom > 0 and dom_at is None and self.nav > nav0:
                dom_at = time.time()
            if dom_at and time.time() - dom_at > 4:              # slow third-party content: the page itself is ready
                break
            time.sleep(0.05)
        self.meta["loading"] = False

    def _settle(self, nav0, loads0):
        """After a click or key: if a navigation starts, wait for it; otherwise give the page a moment to react."""
        end = time.time() + TAB_CLICK_GRACE
        while time.time() < end:
            if self.nav > nav0 or self.meta.get("loading"):
                self._wait_load(nav0, loads0)
                break
            time.sleep(0.03)
        time.sleep(0.12)

    def _downloads(self, before, wait=15):
        """Files that finished downloading since `before` (a name->size map), waiting while any is in progress."""
        d = download_dir()
        end = time.time() + wait
        while time.time() < end:
            busy = self.dl_active or any(n.lower().endswith((".crdownload", ".tmp", ".part")) for n in os.listdir(d))
            if not busy:
                break
            time.sleep(0.15)
        out = []
        for e in os.scandir(d):
            if e.is_file() and not e.name.lower().endswith((".crdownload", ".tmp", ".part")):
                st = e.stat()
                if before.get(e.name) != (st.st_size, st.st_mtime_ns):
                    out.append((e.name, e.path, st.st_size))
        return out

    def _dl_state(self):
        d = download_dir()
        d.mkdir(parents=True, exist_ok=True)
        return {e.name: (e.stat().st_size, e.stat().st_mtime_ns) for e in os.scandir(d) if e.is_file()}

    def _ref_js(self, ref, label):
        """JS expression for the element: by number from the last snapshot, else by its words."""
        r = str(ref or "").strip().lstrip("[").rstrip("]")
        r = r[1:] if r[:1] in ("e", "E") and r[1:].isdigit() else r
        if r.isdigit():
            return f"document.querySelector('[data-fl-ref=\"{int(r)}\"]')"
        q = json.dumps(str(label or ref or "").strip().lower())
        return (f"(() => {{ const q = {q}; if (!q) return null; const all = [...document.querySelectorAll('a,button,input,textarea,"
                f"select,summary,label,[role],[contenteditable=\"true\"],[onclick]')]; const txt = (e) => (e.getAttribute('aria-label') "
                f"|| e.innerText || e.value || e.getAttribute('placeholder') || e.getAttribute('title') || e.getAttribute('name') || '')"
                f".replace(/\\s+/g, ' ').trim().toLowerCase(); return all.find((e) => txt(e) === q) || all.find((e) => txt(e).includes(q)) "
                f"|| null; }})()")

    def _point(self, ref, label):
        """Centre of the element in viewport pixels, scrolled into view."""
        r = self._eval(f"""(() => {{ const el = {self._ref_js(ref, label)}; if (!el) return null;
            el.scrollIntoView({{block: 'center', inline: 'center'}}); const b = el.getBoundingClientRect();
            return {{x: b.left + b.width / 2, y: b.top + b.height / 2, file: el.tagName === 'INPUT' && (el.type || '').toLowerCase() === 'file',
                     tag: el.tagName.toLowerCase()}}; }})()""")
        if not r:
            raise BrowserError(f"no element {ref or label!r} on the page (take a snapshot to see the numbered elements)")
        return r

    def _mouse(self, x, y, button="left", clicks=1):
        x, y = max(0, min(self.w - 1, float(x))), max(0, min(self.h - 1, float(y)))
        self.conn.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": x, "y": y})
        for t in ("mousePressed", "mouseReleased"):
            self.conn.call("Input.dispatchMouseEvent", {"type": t, "x": x, "y": y, "button": button, "clickCount": clicks})

    def _key(self, combo):
        """Press a key or combination: "Enter", "Tab", "Control+a", "Shift+Tab", "a"."""
        parts = [p for p in str(combo or "").replace(" + ", "+").split("+") if p] or ["Enter"]
        if str(combo).endswith("++"):
            parts.append("+")
        key, mods = parts[-1], 0
        for p in parts[:-1]:
            mods |= MODS.get(p.lower(), 0)
        k = KEYS.get(key.lower())
        if k:
            code, vk, text = k
            name = KEY_NAMES.get(key.lower(), key)
        else:
            name, text = key, key if len(key) == 1 else ""
            code = ("Key" + key.upper()) if (len(key) == 1 and key.isalpha()) else (("Digit" + key) if key.isdigit() else "")
            vk = ord(key.upper()) if len(key) == 1 else 0
        if mods & (2 | 4 | 1):                                # with Ctrl/Meta/Alt the key types nothing
            text = ""
        base = {"key": name, "code": code, "windowsVirtualKeyCode": vk, "nativeVirtualKeyCode": vk, "modifiers": mods}
        self.conn.call("Input.dispatchKeyEvent", {**base, "type": "keyDown" if text else "rawKeyDown", **({"text": text} if text else {})})
        self.conn.call("Input.dispatchKeyEvent", {**base, "type": "keyUp"})

    def snapshot(self):
        return self._eval(_JS_SNAPSHOT) or {}

    def _new_console(self, all_=False):
        got = [(s, lv, t) for s, lv, t in self.console if all_ or s > self.console_read]
        if self.console:
            self.console_read = self.console[-1][0]
        return got

    def _format(self, snap, note="", downloads=(), errors=True):
        lines = [f"URL: {snap.get('url', '')}", f"Title: {snap.get('title', '')}"]
        if note:
            lines += ["", note]
        for name, path, size in downloads:
            lines.append(f"Downloaded: {name} ({size:,} bytes) -> {path}")
        if errors:
            bad = [(lv, t) for _, lv, t in self._new_console() if lv in ("error", "assert", "dialog", "warning")]
            if bad:
                lines += ["", "New console messages:"] + [f"  [{lv}] {t[:400]}" for lv, t in bad[:20]]
        els = snap.get("elements") or []
        if els:
            lines += ["", "Elements (click or type by number):"]
            for e in els[:120]:
                tag = f"{e['tag']}[{e['type']}]" if e.get("type") else e["tag"]
                extra = ""
                if e.get("value"):
                    extra += f" value={e['value']!r}"
                if "checked" in e:
                    extra += " (checked)" if e["checked"] else " (unchecked)"
                if e.get("disabled"):
                    extra += " (disabled)"
                if e.get("file"):
                    extra += " (file input: use upload)"
                lines.append(f"  [{e['i']}] {tag}: {e.get('label') or e.get('href') or '(no label)'}{extra}")
        text = (snap.get("text") or "").strip()
        if text:
            sc = snap.get("scroll") or [0, 0]
            lines += ["", "Page text" + (f" (scrolled {sc[0]} of {sc[1]} px)" if sc[1] else "") + ":", text]
            if snap.get("more"):
                lines.append("[... more text: scroll, or use eval to read a part]")
        return "\n".join(lines)

    def _after(self, note="", downloads=(), shot=False):
        snap = self.snapshot()
        self.meta.update(url=snap.get("url") or self.meta.get("url", ""), title=snap.get("title") or "", loading=False, error="")
        img = self.capture() if (shot or not self.casting) else self.img
        self._notify(force=True)
        return {"text": self._format(snap, note, downloads), "jpeg": img if shot else b"", "url": snap.get("url", "")}

    # ---- actions (the agent's tool and the Browser tab both come here)
    def action(self, act, a=None):
        """Run one action; returns {"text", "jpeg" (bytes, for screenshot), "url"}. Raises BrowserError / Hung."""
        a = a or {}
        act = str(act or "snapshot").strip().lower()
        act = {"navigate": "open", "goto": "open", "read": "snapshot", "click_xy": "click", "keys": "press"}.get(act, act)
        if act == "close":
            return {"text": self.close(), "jpeg": b"", "url": ""}
        with self.lock:
            self.last_use = time.time()
            try:
                self.ensure()
                return self._act(act, a)
            except Hung:
                self._shutdown()
                self._notify(force=True)
                raise
            finally:
                self.last_use = time.time()

    def _act(self, act, a):
        c = self.conn
        nav0, loads0 = self.nav, self.loads
        if act == "open":
            url = str(a.get("url") or "").strip()
            if not url:
                raise BrowserError("a url is needed")
            if not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.I) and \
                    not re.match(r"^(about|data|blob|javascript|view-source|chrome|mailto):", url, re.I):
                host = url.split("/")[0]                    # "localhost:3000/x" has no scheme, though urlsplit says "localhost"
                url = ("http://" if host.split(":")[0] in ("localhost", "127.0.0.1", "0.0.0.0") or host.startswith("127.") else "https://") + url
            self.meta.update(open=True, loading=True, url=url, title="", error="")
            self._notify(force=True)
            before = self._dl_state()
            r = c.call("Page.navigate", {"url": url}, timeout=30)
            err = str(r.get("errorText") or "")
            if err and "ERR_ABORTED" not in err.upper():
                self.meta.update(loading=False, error=err)
                self._notify(force=True)
                raise BrowserError(f"could not open {url} ({err})")
            if r.get("isDownload") or "ERR_ABORTED" in err.upper():
                time.sleep(0.4)
                dls = self._downloads(before)
                if dls:
                    return self._after(downloads=dls)
            self._wait_load(nav0, loads0)
            return self._after(downloads=self._downloads(before, wait=0.5))
        if act == "snapshot":
            return self._after()
        if act == "screenshot":
            return self._after(shot=True)
        if act in ("back", "forward"):
            h = c.call("Page.getNavigationHistory")
            i = h.get("currentIndex", 0) + (-1 if act == "back" else 1)
            entries = h.get("entries") or []
            if not 0 <= i < len(entries):
                return self._after(note=f"(nothing to go {act} to)")
            c.call("Page.navigateToHistoryEntry", {"entryId": entries[i]["id"]})
            self._wait_load(nav0, loads0)
            return self._after()
        if act == "reload":
            c.call("Page.reload", {"ignoreCache": True})
            self._wait_load(nav0, loads0)
            return self._after()
        if act == "click":
            before = self._dl_state()
            if a.get("x") is not None and a.get("y") is not None and not (a.get("ref") or a.get("element")):
                self._mouse(a["x"], a["y"], clicks=int(a.get("clicks") or 1))
            else:
                p = self._point(a.get("ref"), a.get("element") or a.get("label"))
                if p.get("file"):
                    raise BrowserError("that is a file input: use action upload with a path instead of clicking it")
                self._mouse(p["x"], p["y"], clicks=int(a.get("clicks") or 1))
            self._settle(nav0, loads0)
            return self._after(downloads=self._downloads(before, wait=1.5))
        if act == "type":
            text = str(a.get("text") if a.get("text") is not None else a.get("value") or "")
            if len(text) > MAX_TYPE:
                raise BrowserError(f"that is more than {MAX_TYPE:,} characters to type")
            if a.get("ref") or a.get("element"):
                p = self._point(a.get("ref"), a.get("element"))
                if p.get("file"):
                    raise BrowserError("that is a file input: use action upload with a path")
                self._eval(f"""(() => {{ const el = {self._ref_js(a.get('ref'), a.get('element'))}; if (!el) return;
                    el.focus(); if (el.select && {str(not a.get('append')).lower()}) el.select();
                    else if (el.isContentEditable && {str(not a.get('append')).lower()}) document.execCommand('selectAll'); }})()""")
            if text:
                c.call("Input.insertText", {"text": text})
            if a.get("submit"):
                self._key("Enter")
            self._settle(nav0, loads0)
            return self._after()
        if act == "press":
            for k in str(a.get("key") or "Enter").split():
                self._key(k)
            self._settle(nav0, loads0)
            return self._after()
        if act == "scroll":
            dy = a.get("dy")
            if dy is None:
                amount = int(a.get("amount") or 600)
                dy = -amount if str(a.get("direction") or "down").lower() == "up" else amount
            dx = float(a.get("dx") or 0)
            if str(a.get("direction") or "").lower() in ("left", "right"):
                dx, dy = (-600 if a["direction"].lower() == "left" else 600), 0
            x = float(a.get("x") if a.get("x") is not None else self.w / 2)
            y = float(a.get("y") if a.get("y") is not None else self.h / 2)
            c.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": x, "y": y, "deltaX": dx, "deltaY": float(dy)})
            time.sleep(0.15)
            return self._after()
        if act == "hover":
            p = self._point(a.get("ref"), a.get("element"))
            c.call("Input.dispatchMouseEvent", {"type": "mouseMoved", "x": p["x"], "y": p["y"]})
            time.sleep(0.15)
            return self._after()
        if act == "select":
            val = json.dumps(str(a.get("text") or a.get("value") or ""))
            ok = self._eval(f"""(() => {{ const el = {self._ref_js(a.get('ref'), a.get('element'))}; if (!el || el.tagName !== 'SELECT') return false;
                const o = [...el.options].find((o) => o.value === {val} || o.text.trim() === {val}) ||
                          [...el.options].find((o) => o.text.toLowerCase().includes({val}.toLowerCase()));
                if (!o) return false; el.value = o.value; el.dispatchEvent(new Event('input', {{bubbles: true}}));
                el.dispatchEvent(new Event('change', {{bubbles: true}})); return true; }})()""")
            if not ok:
                raise BrowserError("no such select box or option (take a snapshot to see them)")
            self._settle(nav0, loads0)
            return self._after()
        if act == "upload":
            path = str(a.get("path") or "")
            if not os.path.isfile(path):
                raise BrowserError(f"no file at {path}")
            self._eval(f"""(() => {{ document.querySelectorAll('[data-fl-upload]').forEach((e) => e.removeAttribute('data-fl-upload'));
                let el = {self._ref_js(a.get('ref'), a.get('element')) if (a.get('ref') or a.get('element')) else 'null'};
                if (el && !(el.tagName === 'INPUT' && el.type === 'file')) el = (el.control && el.control.type === 'file') ? el.control : el.querySelector && el.querySelector('input[type=file]');
                if (!el) {{ const all = document.querySelectorAll('input[type=file]'); if (all.length === 1) el = all[0]; }}
                if (el) el.setAttribute('data-fl-upload', '1'); }})()""")
            doc = c.call("DOM.getDocument", {"depth": 0})
            node = c.call("DOM.querySelector", {"nodeId": doc["root"]["nodeId"], "selector": '[data-fl-upload="1"]'})
            if not node.get("nodeId"):
                raise BrowserError("no file input found (give its number from a snapshot)")
            c.call("DOM.setFileInputFiles", {"nodeId": node["nodeId"], "files": [os.path.abspath(path)]})
            self._settle(nav0, loads0)
            return self._after(note=f"Attached {os.path.basename(path)} ({os.path.getsize(path):,} bytes).")
        if act == "eval":
            js = str(a.get("script") or "").strip()
            if not js:
                raise BrowserError("a script is needed")
            if js.startswith(("(", "function", "async")):
                expr = f"({js})()" if not js.rstrip(";").endswith(")") or js.startswith(("function", "async function")) else js
                if js.startswith("(") and "=>" in js.split("{")[0] and not js.rstrip(";").endswith(")()"):
                    expr = f"({js})()"
            elif "return" in js:
                expr = "(async () => { " + js + "\n})()"
            else:
                expr = "(async () => { return " + js + "\n})()"
            try:
                val = self._eval(expr, timeout=20)
            except Hung:
                raise
            except BrowserError as e:
                if not str(e).startswith("SyntaxError") or "return" in js:
                    raise
                val = self._eval("(async () => { " + js + "\n})()", timeout=20)     # statements, not an expression
            out = val if isinstance(val, str) else json.dumps(val, ensure_ascii=False, indent=1)
            self.capture() if not self.casting else None
            bad = [(lv, t) for _, lv, t in self._new_console() if lv in ("error", "dialog")]
            tail = ("\n\nNew console messages:\n" + "\n".join(f"  [{lv}] {t[:400]}" for lv, t in bad[:20])) if bad else ""
            return {"text": f"Result:\n{out if out is not None else 'undefined'}"[:20000] + tail, "jpeg": b"", "url": self.meta.get("url", "")}
        if act == "console":
            got = self._new_console(all_=bool(a.get("all")))
            if not got:
                return {"text": "No new console messages.", "jpeg": b"", "url": self.meta.get("url", "")}
            return {"text": "Console:\n" + "\n".join(f"  [{lv}] {t[:600]}" for _, lv, t in got[-60:]), "jpeg": b"", "url": self.meta.get("url", "")}
        if act == "resize":
            self.w = max(320, min(2560, int(a.get("width") or VIEW_W)))
            self.h = max(240, min(2000, int(a.get("height") or VIEW_H)))
            c.call("Emulation.setDeviceMetricsOverride", {"width": self.w, "height": self.h, "deviceScaleFactor": 1,
                                                          "mobile": bool(a.get("mobile"))})
            if self.casting:
                self._cast(False)
                self._cast(True)
            time.sleep(0.2)
            return self._after(note=f"Viewport is now {self.w}x{self.h}.")
        if act == "wait":
            time.sleep(min(30.0, max(0.0, float(a.get("seconds") or 2))))
            return self._after()
        # ---- the Browser tab's own input: raw mouse, wheel, keys and text at the person's pointer
        if act == "pointer":
            self._mouse(a.get("x", 0), a.get("y", 0), button=a.get("button") or "left", clicks=int(a.get("clicks") or 1))
            self._settle(nav0, loads0)
            return self._quick()
        if act == "wheel":
            c.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": float(a.get("x") or 0), "y": float(a.get("y") or 0),
                                                "deltaX": float(a.get("dx") or 0), "deltaY": float(a.get("dy") or 0)})
            return self._quick(wait=0.08)
        if act == "key":
            self._key(a.get("key") or "Enter")
            self._settle(nav0, loads0)
            return self._quick()
        if act == "text":
            c.call("Input.insertText", {"text": str(a.get("text") or "")[:MAX_TYPE]})
            return self._quick(wait=0.03)
        raise BrowserError(f"unknown action {act!r}")

    def _quick(self, wait=0.0):
        """After the person's own input: just refresh the picture (no snapshot text)."""
        if wait:
            time.sleep(wait)
        if not self.casting:
            self.capture()
        try:
            st = self._eval("[location.href, document.title]", timeout=5) or ["", ""]
            self.meta.update(url=st[0], title=st[1])
        except BrowserError:
            pass
        self._notify(force=True)
        return {"text": "", "jpeg": b"", "url": self.meta.get("url", "")}


SESSION = Session()


def _at_exit():
    try:
        SESSION._shutdown()
    except Exception:
        pass


import atexit  # noqa: E402

atexit.register(_at_exit)
