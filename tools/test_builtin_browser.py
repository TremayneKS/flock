"""Tests for the built-in Browser (harness/browser.py): finding a browser (Chrome first), every action of the agent's
Browser tool on a real page, the HTTP API and events the Browser tab uses, the Browser tab itself in a real page, and
that WebSearch and WebFetch never touch it.

    python -X utf8 tools/test_builtin_browser.py           everything
    python -X utf8 tools/test_builtin_browser.py --no-ui   without the Browser tab part (no Playwright needed)

It needs Google Chrome, Microsoft Edge or Chromium. Everything it makes is in a temp folder; the app it starts is its
own copy on a free port with its own data folder."""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import urllib.error
import urllib.request
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: F401,E402

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="flock-browser-test-"))
FAILED, PASSED = [], 0


def free_port():
    for _ in range(40):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        try:
            with socket.socket() as s2:
                s2.bind(("127.0.0.1", port + 1))
            return port
        except OSError:
            continue
    raise RuntimeError("no free port pair")


os.environ["KCH_PORT"] = str(free_port())            # this process's preview server: never the live app's port
os.environ.pop("FLOCK_PORT", None)
from harness import browser, config, preview, tools  # noqa: E402


def check(name, cond, detail=""):
    global PASSED
    if cond:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name}" + (f"   [{str(detail)[:400]}]" if detail != "" else ""))


def section(title):
    print(f"\n== {title}")


# ------------------------------------------------------------------------------------------------ the test site
SITE = TMP / "site"
PAGES = {
    "index.html": """<!doctype html><html><head><title>Test Home</title><style>body{font:16px sans-serif;margin:0}
      #big{position:absolute;left:40px;top:40px;width:240px;height:70px} #tall{height:3000px}</style></head><body>
      <button id="big" onclick="n++;document.getElementById('count').textContent='Count: '+n">Add one</button>
      <div style="height:130px"></div>
      <p id="count">Count: 0</p>
      <input id="name" placeholder="Your name" oninput="document.getElementById('echo').textContent='Hello '+this.value">
      <p id="echo"></p>
      <form action="result.html"><input name="q" placeholder="Search box"><button>Go</button></form>
      <select id="colour" onchange="document.getElementById('picked').textContent='colour: '+this.value">
        <option value="red">Red</option><option value="green">Green</option></select><p id="picked"></p>
      <input type="file" id="up" onchange="document.getElementById('got').textContent='file: '+this.files[0].name+' '+this.files[0].size">
      <p id="got"></p>
      <button onclick="console.error('boom from page')">Log error</button>
      <button onclick="alert('hi there');document.getElementById('dlg').textContent='after alert '+confirm('sure?')">Alert</button>
      <p id="dlg"></p>
      <a href="page2.html" target="_blank">New tab link</a>
      <button onclick="window.open('page2.html')">Pop up</button>
      <a href="data.csv" download>Get data</a>
      <p id="lastkey"></p>
      <canvas id="chart" width="300" height="120"></canvas>
      <div id="tall">tall</div><p>The end of the page</p>
      <script>let n=0;console.log('hello from page');
        document.addEventListener('keydown',(e)=>{document.getElementById('lastkey').textContent='key: '+(e.ctrlKey?'Control+':'')+e.key});
        const c=document.getElementById('chart').getContext('2d');c.fillStyle='#36c';c.fillRect(10,20,120,80);
        c.fillStyle='#000';c.font='14px sans-serif';c.fillText('Revenue 42',150,60);</script></body></html>""",
    "page2.html": """<!doctype html><title>Second page</title><p>Second page</p><p id="loads"></p>
      <script>const k='loads';sessionStorage[k]=(+sessionStorage[k]||0)+1;document.getElementById('loads').textContent='loads: '+sessionStorage[k]</script>""",
    "result.html": """<!doctype html><title>Result</title><p id="r"></p>
      <script>document.getElementById('r').textContent='You searched for '+new URLSearchParams(location.search).get('q')</script>""",
    "hang.html": """<!doctype html><title>Hang</title><button onclick="while(true){}">Freeze</button>""",
    "ui.html": """<!doctype html><html><head><title>UI Test</title><style>body{margin:0;font:16px sans-serif}
      #b{position:absolute;left:50px;top:50px;width:300px;height:100px;font-size:20px}
      #t{position:absolute;left:50px;top:200px;width:300px;height:40px;font-size:18px} #tall{height:4000px}</style></head><body>
      <button id="b" onclick="k++;document.title='clicked '+k">Click me</button>
      <input id="t" oninput="document.title='typed:'+this.value" onkeydown="if(event.key==='Enter')document.title='entered:'+this.value">
      <div id="tall"></div>
      <script>let k=0;addEventListener('scroll',()=>{clearTimeout(window._s);window._s=setTimeout(()=>{document.title='scroll:'+Math.round(scrollY)},80)})</script>
      </body></html>""",
    "data.csv": "a,b\n1,2\n",
}


class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()


def serve_site():
    SITE.mkdir(parents=True)
    for name, body in PAGES.items():
        (SITE / name).write_text(body, encoding="utf-8")
    (SITE / "blob.bin").write_bytes(os.urandom(5000))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(SITE)))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


# ------------------------------------------------------------------------------------------------ A. finding a browser
def test_find():
    section("A. finding a browser: Chrome first, Edge or Chromium only without it")
    found = browser.candidates()
    kinds = [k for k, _ in found]
    check("a browser is installed on this machine (the rest of the test needs one)", bool(found), found)
    order = {"chrome": 0, "msedge": 1, "chromium": 2}
    check("installed browsers are listed Chrome, then Edge, then Chromium", kinds == sorted(kinds, key=lambda k: order.get(k, 3)), kinds)
    if "chrome" in kinds:
        check("Chrome is installed here, so the built-in browser uses Chrome", browser.find({})[0] == "chrome", browser.find({}))
    # a fake machine: the same lookup with made-up install folders
    fake = TMP / "fake"
    saved = {k: os.environ.get(k) for k in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "PATH",
                                            "PLAYWRIGHT_BROWSERS_PATH")}

    def make(rel):
        p = fake / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\n", encoding="utf-8")
        os.chmod(p, 0o755)
        return p
    try:
        if os.name == "nt":
            for k in saved:
                os.environ[k] = str(fake / "none") if k != "PATH" else saved[k] or ""
            os.environ["LOCALAPPDATA"], os.environ["ProgramFiles"] = str(fake / "local"), str(fake / "pf")
            edge = make("pf/Microsoft/Edge/Application/msedge.exe")
            check("only Edge installed: Edge is used", browser.find({}) == ("msedge", str(edge)), browser.find({}))
            chrome = make("local/Google/Chrome/Application/chrome.exe")
            check("Chrome and Edge installed: Chrome is used, not Edge", browser.find({}) == ("chrome", str(chrome)), browser.find({}))
            chromium = make("pf/Chromium/Application/chrome.exe")
            check("Chrome, Edge and Chromium: still Chrome", browser.find({})[0] == "chrome")
            check("setting browser_channel = msedge picks Edge on purpose", browser.find({"browser_channel": "msedge"}) == ("msedge", str(edge)))
            check("setting browser_channel = chromium picks Chromium", browser.find({"browser_channel": "chromium"}) == ("chromium", str(chromium)))
            os.remove(chrome)
            os.remove(edge)
            check("only Chromium: Chromium is used", browser.find({}) == ("chromium", str(chromium)))
        elif sys.platform != "darwin":
            bin_ = fake / "bin"
            os.environ["PATH"] = str(bin_)
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(fake / "none")
            edge = make("bin/microsoft-edge")
            if not os.path.exists("/opt/google/chrome/chrome"):
                check("only Edge on PATH: Edge is used", browser.find({})[0] == "msedge", browser.find({}))
                make("bin/google-chrome")
                check("Chrome and Edge on PATH: Chrome is used", browser.find({})[0] == "chrome", browser.find({}))
            check("browser_channel = msedge picks Edge on purpose", browser.find({"browser_channel": "msedge"})[0] == "msedge")
        else:
            print("  skip the fake-install checks (macOS looks in /Applications only)")
        own = make("own/browser.exe")
        check("browser_path wins over everything", browser.find({"browser_path": str(own)}) == ("custom", str(own)))
        check("a browser_path that does not exist means no browser (not a silent other one)", browser.find({"browser_path": str(fake / "nope.exe")}) == ("", ""))
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    check("after the fake install, the real browser is found again", browser.find({})[1] == (found[0][1] if found else ""))


# ------------------------------------------------------------------------------------------------ B. the agent's tool
def test_tool(base):
    section("B. the agent's Browser tool on the built-in browser")
    check("the Browser tool drives the built-in browser by default", tools.browser_engine() == "builtin", tools.browser_engine())
    chat = types.SimpleNamespace(dir=TMP / "chat")
    ctx = tools.Ctx(chat, SITE, {}, lambda ev: None, threading.Event(), {})

    def run(**a):
        try:
            return tools.t_browser(ctx, a), None
        except tools.ToolError as e:
            return None, str(e)

    def text(r):
        return (r[0] or {}).get("text", "") if r[0] else "ERROR " + str(r[1])

    def ref_of(t, label):
        for line in t.splitlines():
            if label in line and line.strip().startswith("["):
                return line.strip()[1:line.strip().index("]")]
        return ""

    t0 = time.time()
    r = run(action="open", url=base + "/index.html")
    t = text(r)
    check("open: an http page loads, with its title", "Title: Test Home" in t, t[:300])
    check("open: the browser started and the page loaded in good time", time.time() - t0 < 25, f"{time.time() - t0:.1f}s")
    check("open: the reply lists the page's controls by number", "[1] button: Add one" in t, t[:600])
    check("open: the reply holds the page's text", "Count: 0" in t and "The end of the page" in t)
    check("open: console errors are none yet (a console.log is not an error)", "New console messages" not in t)
    check("open: the canvas check says what the chart holds", "Canvas check" in t and "Revenue 42" in t, t[-500:])
    prof = browser.SESSION.prof
    check("the browser runs on its own empty profile in a temp folder", bool(prof) and Path(prof).is_dir() and
          Path(prof).resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()), prof)
    check("it is the browser find() chose (Chrome when installed)", browser.SESSION.kind == browser.find()[0], browser.SESSION.kind)

    t = text(run(action="open", url=str(SITE / "page2.html")))
    check("open by file path: served over http by the preview server", f"127.0.0.1:{config.PREVIEW_PORT}/" in t and "Second page" in t, t[:300])
    t = text(run(action="open", url="result.html?q=rel"))
    check("open by a path relative to the project folder", "You searched for rel" in t, t[:300])
    t = text(run(action="open", url="file:///" + str(SITE / "page2.html").replace("\\", "/")))
    check("open a file:// url: served over http too", "URL: http://127.0.0.1:" in t and "Second page" in t, t[:200])
    port = base.rsplit(":", 1)[1]
    t = text(run(action="open", url=f"localhost:{port}/index.html"))
    check("open localhost without a scheme: http, allowed", f"URL: http://localhost:{port}/index.html" in t and "Test Home" in t, t[:200])
    dead = free_port()
    r = run(action="open", url=f"http://127.0.0.1:{dead}/")
    check("open a closed port: a clear error, not a hang", r[1] is not None and "could not open" in r[1].lower() and "ERR_CONNECTION_REFUSED" in r[1], r)

    t = text(run(action="open", url=base + "/index.html"))
    n = ref_of(t, "button: Add one")
    t = text(run(action="click", ref=n))
    check("click by number: the button's handler ran", "Count: 1" in t, t[:400])
    t = text(run(action="click", ref="e" + n))
    check("click by e-number (Playwright style ref): works too", "Count: 2" in t)
    t = text(run(action="click", element="Add one"))
    check("click by the element's words", "Count: 3" in t)
    t = text(run(action="click", x=160, y=75))
    check("click by x and y (from a screenshot)", "Count: 4" in t, t[:300])
    r = run(action="click", ref="999")
    check("click a number that is not there: a clear error", r[1] is not None and "no element" in r[1], r)

    t = text(run(action="type", ref=ref_of(t, "Your name"), text="Ada"))
    check("type: the text went in and the page saw it (input events)", "Hello Ada" in t and "value='Ada'" in t, t[:600])
    t = text(run(action="type", ref=ref_of(t, "Your name"), text="Grace"))
    check("type again: replaces what was there", "Hello Grace" in t and "AdaGrace" not in t)
    t = text(run(action="type", ref=ref_of(t, "Search box"), text="cats & dogs", submit=True))
    check("type with submit: Enter sends the form and the next page loads", "You searched for cats & dogs" in t and "URL: " + base + "/result.html" in t, t[:300])

    t = text(run(action="back"))
    check("back: the previous page", "Title: Test Home" in t, t[:200])
    t = text(run(action="forward"))
    check("forward: the next page again", "Title: Result" in t, t[:200])
    run(action="open", url=base + "/page2.html")
    t1 = text(run(action="snapshot"))
    t2 = text(run(action="reload"))
    check("reload: the page loads again", "loads: 1" in t1 and "loads: 2" in t2, (t1[-80:], t2[-80:]))
    run(action="open", url=base + "/index.html")
    t = text(run(action="back"))
    check("back after reload: the reloaded page", "Second page" in t)
    run(action="open", url=base + "/index.html")
    t = text(run(action="press", key="Escape"))
    check("press a key: the page gets keydown", "key: Escape" in t, t[:900])
    t = text(run(action="press", key="Control+a"))
    check("press a combination: Control+a", "key: Control+a" in t)
    t = text(run(action="scroll", direction="down"))
    check("scroll down: the page moved", "(scrolled 600 of" in t, [ln for ln in t.splitlines() if "scrolled" in ln])
    t = text(run(action="scroll", direction="up"))
    check("scroll up: back at the top", "(scrolled 0 of" in t, [ln for ln in t.splitlines() if "scrolled" in ln])

    t = text(run(action="select", ref=ref_of(t, "select: colour = Red"), text="Green"))
    check("select: picks an option by its words (change event fires)", "colour: green" in t, [ln for ln in t.splitlines() if "colour" in ln])
    f = TMP / "upload me.txt"
    f.write_text("twelve bytes", encoding="utf-8")
    t = text(run(action="upload", ref=ref_of(t, "file input"), path=str(f)))
    check("upload: the file reached the page's file input", "file: upload me.txt 12" in t, t[:300])
    t = text(run(action="click", element="Log error"))
    check("a console error shows in the next reply", "[error] boom from page" in t, t[:600])
    t = text(run(action="console"))
    check("console: new messages only (already shown ones are not repeated)", t == "No new console messages.", t)
    t = text(run(action="console", all=True))
    check("console all: everything, logs too", "hello from page" in t and "boom from page" in t, t)

    t = text(run(action="click", element="Alert"))
    check("alert and confirm are answered, so the page never hangs", "after alert true" in t, t[:600])
    check("the dialog shows in the reply", "[dialog] alert: hi there" in t and "[dialog] confirm: sure?" in t)
    t = text(run(action="click", element="New tab link"))
    check("a target=_blank link opens in the same tab (the one you watch)", "URL: " + base + "/page2.html" in t, t[:200])
    run(action="back")
    t = text(run(action="click", element="Pop up"))
    check("window.open opens in the same tab too", "URL: " + base + "/page2.html" in t, t[:200])
    run(action="back")

    dl = browser.download_dir()
    t = text(run(action="click", element="Get data"))
    check("a download link: the file is saved and named in the reply", "Downloaded: data.csv" in t and (dl / "data.csv").read_text() == PAGES["data.csv"], t[:400])
    check("downloads go to Flock's own folder, never the user's Downloads", dl == config.DATA / "browser" / "downloads", dl)
    t = text(run(action="open", url=base + "/blob.bin"))
    check("opening a file that downloads: saved and reported", "Downloaded: blob.bin (5,000 bytes)" in t, t[:400])

    t = text(run(action="eval", script="return document.title"))
    check("eval a function body", t == "Result:\nTest Home", t)
    t = text(run(action="eval", script="document.querySelectorAll('button').length"))
    check("eval an expression", t.startswith("Result:\n") and int(t.split("\n")[1]) >= 5, t)
    t = text(run(action="eval", script="() => ({a: 6 * 7})"))
    check("eval an arrow function: JSON back", '"a": 42' in t, t)
    t = text(run(action="eval", script="return await new Promise((ok) => setTimeout(() => ok('late'), 50))"))
    check("eval awaits a promise", t == "Result:\nlate", t)
    r = run(action="eval", script="throw new Error('nope')")
    check("eval that throws: the error comes back", r[1] is not None and "nope" in r[1], r)

    r = run(action="screenshot")
    img = Path(r[0]["image"]) if r[0] and r[0].get("image") else None
    check("screenshot: a JPEG file the model can view and the chat shows", img is not None and img.read_bytes()[:3] == b"\xff\xd8\xff"
          and r[0].get("ui", {}).get("image") == str(img), r)
    t = text(run(action="resize", width=500, height=700))
    w = text(run(action="eval", script="return innerWidth + 'x' + innerHeight"))
    check("resize: the page now has that size", "Viewport is now 500x700" in t and w == "Result:\n500x700", (t[:120], w))
    run(action="resize", width=1280, height=800)
    t = text(run(action="hover", ref="1"))
    check("hover: works and replies with the page", "Title: Test Home" in t)
    t = text(run(action="wait", seconds=0.2))
    check("wait: replies with the page after waiting", "Title: Test Home" in t)
    r = run(action="dance")
    check("an unknown action: a clear error naming the real ones", r[1] is not None and "unknown action" in r[1] and "screenshot" in r[1], r)

    t = text(run(action="open", url=base + "/hang.html"))
    t0 = time.time()
    r = run(action="click", element="Freeze")
    check("a page whose script never ends: the browser restarts and says why", r[1] == tools.BROWSER_HUNG, r)
    check("...within the time limit", time.time() - t0 < 45, f"{time.time() - t0:.1f}s")
    t = text(run(action="open", url=base + "/page2.html"))
    check("after the restart the next page opens in a fresh browser", "Second page" in t, t[:200])

    proc, prof = browser.SESSION.proc, browser.SESSION.prof
    t = text(run(action="close"))
    time.sleep(0.5)
    check("close: says so", t == "Browser closed.", t)
    check("close: the browser process has ended", proc is not None and proc.poll() is not None)
    check("close: its temporary profile is deleted", prof and not os.path.exists(prof), prof)
    check("close: nothing left running in the session", browser.SESSION.proc is None and not browser.SESSION.meta["open"])


# ------------------------------------------------------------------------------------------------ C. web tools stay apart
def test_web_tools_apart():
    section("C. WebSearch and WebFetch stay on the search server, never the Browser")
    import inspect
    calls = []
    real = tools._mcp_text
    tools._mcp_text = lambda server, tool, args, ctx, timeout=0: (calls.append((server, tool)) or ("result text", []))
    try:
        ctx = tools.Ctx(types.SimpleNamespace(dir=TMP / "chat"), SITE, {}, lambda ev: None, threading.Event(), {})
        browser.SESSION.close()
        tools.t_websearch(ctx, {"query": "anything"})
        tools.t_webfetch(ctx, {"url": "https://example.com/"})
    finally:
        tools._mcp_text = real
    check("WebSearch and WebFetch call the search server (servers/search.py)", [c[0] for c in calls] == ["web", "web"], calls)
    check("...and the built-in browser was not started for them", browser.SESSION.proc is None and not browser.SESSION.meta["open"])
    src = inspect.getsource(tools.t_websearch) + inspect.getsource(tools.t_webfetch)
    search = (ROOT / "harness" / "servers" / "search.py").read_text(encoding="utf-8")
    check("their code never mentions the built-in browser", "browser.SESSION" not in src and "harness.browser" not in search
          and "from .. import browser" not in search and "/api/browser" not in search)


# ------------------------------------------------------------------------------------------------ D. the running app
class App:
    def __init__(self):
        self.port = free_port()
        self.home = TMP / "app-home"
        self.home.mkdir()
        env = {**os.environ, "KCH_HOME": str(self.home), "KCH_PORT": str(self.port), "KCH_TEST": "1"}
        self.log = open(TMP / "app.log", "w", encoding="utf-8")
        flags = {"creationflags": 0x08000000} if os.name == "nt" else {}
        self.proc = subprocess.Popen([sys.executable, "-X", "utf8", str(ROOT / "run.py")], env=env, stdout=self.log,
                                     stderr=subprocess.STDOUT, cwd=str(ROOT), **flags)
        for _ in range(120):
            try:
                self.get("/api/browser/state")
                return
            except Exception:
                time.sleep(0.25)
        raise RuntimeError("the test copy of the app did not start: " + (TMP / "app.log").read_text(encoding="utf-8")[-600:])

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def open(self, path, data=None, headers=None, timeout=60):
        req = urllib.request.Request(self.url(path), data=data, method="POST" if data is not None else "GET", headers=headers or {})
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout)

    def get(self, path):
        with self.open(path) as r:
            return json.loads(r.read())

    def post(self, path, body, app_header=True):
        h = {"Content-Type": "application/json", **({"X-Flock-App": "1"} if app_header else {})}
        try:
            with self.open(path, json.dumps(body).encode(), h) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def stop(self):
        try:
            self.post("/api/browser/action", {"action": "close"})
        except Exception:
            pass
        self.proc.terminate()
        try:
            self.proc.wait(10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
        self.log.close()


def test_api(app, base):
    section("D. the Browser tab's HTTP API and events")
    st = app.get("/api/browser/state")
    check("state: a browser is available, closed until used", st.get("available") is True and st.get("open") is False, st)
    check("state: names the browser it will use (Chrome when installed)",
          st.get("browser") == browser.NAMES.get(browser.find()[0]), st.get("browser"))
    events, stop = [], threading.Event()

    def listen():
        try:
            with app.open("/api/events", timeout=40) as r:
                for line in r:
                    if stop.is_set():
                        break
                    if line.startswith(b"data: "):
                        ev = json.loads(line[6:])
                        if ev.get("type") == "browser":
                            events.append(ev)
        except Exception:
            pass
    threading.Thread(target=listen, daemon=True).start()
    time.sleep(0.8)
    code, r = app.post("/api/browser/action", {"action": "open", "url": base + "/ui.html"})
    check("open from the address bar: the page loads", code == 200 and r["state"]["open"] and r["state"]["title"] == "UI Test", (code, r))
    code, r = app.post("/api/browser/action", {"action": "open", "url": str(SITE / "page2.html")})
    check("open a project file from the address bar: through the preview server",
          code == 200 and f":{app.port + 1}/" in r["state"]["url"] and r["state"]["title"] == "Second page", (code, r))
    code, r = app.post("/api/browser/action", {"action": "open", "url": str(SITE / "missing.html")})
    check("a file that is not there: a clear error", code == 400 and "no file" in r.get("error", ""), r)
    code, r = app.post("/api/browser/action", {"action": "back"})
    check("back from the bar", code == 200 and r["state"]["title"] == "UI Test", r.get("state", {}).get("title"))
    code, r = app.post("/api/browser/action", {"action": "forward"})
    check("forward from the bar", code == 200 and r["state"]["title"] == "Second page", r.get("state", {}).get("title"))
    app.post("/api/browser/action", {"action": "back"})
    with app.open("/api/browser/frame?after=0", timeout=20) as resp:
        body, n = resp.read(), int(resp.headers.get("X-Frame") or 0)
        ctype = resp.headers.get("Content-Type")
    check("frame: the page's picture as a JPEG, numbered", ctype == "image/jpeg" and body[:3] == b"\xff\xd8\xff" and n > 0, (ctype, n))
    time.sleep(1.0)                                      # the live view has started: take its latest picture
    with app.open("/api/browser/frame?after=0", timeout=20) as resp:
        n = int(resp.headers.get("X-Frame") or 0)
    got = {}

    def wait_next():
        t0 = time.time()
        with app.open(f"/api/browser/frame?after={n}", timeout=20) as resp:
            got.update(code=resp.status, n=int(resp.headers.get("X-Frame") or 0), dt=time.time() - t0)
    th = threading.Thread(target=wait_next)
    th.start()
    time.sleep(0.3)
    code, r = app.post("/api/browser/action", {"action": "pointer", "x": 200, "y": 100})
    th.join(20)
    check("pointer: the person's click reaches the page", code == 200 and r["state"]["title"] == "clicked 1", r.get("state"))
    check("frame long-poll: the next picture comes as soon as the page changes", got.get("code") == 200 and got.get("n", 0) > n and got.get("dt", 99) < 5, got)
    app.post("/api/browser/action", {"action": "pointer", "x": 200, "y": 220})
    app.post("/api/browser/action", {"action": "text", "text": "hey"})
    code, r = app.post("/api/browser/action", {"action": "key", "key": "Enter"})
    check("text and key: typing reaches the focused box, Enter too", r["state"]["title"] == "entered:hey", r.get("state"))
    code, r = app.post("/api/browser/action", {"action": "wheel", "x": 400, "y": 400, "dx": 0, "dy": 500})
    time.sleep(0.8)
    st = app.get("/api/browser/state")
    check("wheel: the page scrolls (and a title the page sets by itself shows without another action)",
          st["title"] == "scroll:500", st["title"])
    code, r = app.post("/api/browser/action", {"action": "eval", "script": "1"})
    check("the tab's API cannot run scripts (only the agent's tool can)", code == 400, (code, r))
    code, r = app.post("/api/browser/action", {"action": "reload"}, app_header=False)
    check("actions need the app's header (another site cannot drive it)", code == 403, code)
    time.sleep(0.5)
    stop.set()
    urls = [e.get("url", "") for e in events]
    check("events: {type: browser} with the address reach every open page", any(u.endswith("/ui.html") for u in urls) and
          any(u.endswith("/page2.html") for u in urls), urls[:12])
    check("events: titles come with them", any(e.get("title") == "UI Test" for e in events))
    check("events: new pictures alone are not broadcast (few events, not one per frame)", len(events) < 40, len(events))
    code, r = app.post("/api/browser/action", {"action": "close"})
    check("close from the bar", code == 200 and r["state"]["open"] is False, r)


# ------------------------------------------------------------------------------------------------ E. the Browser tab
def test_ui(app, base):
    section("E. the Browser tab in a real page")
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("  skip Playwright is not installed (pip install playwright)")
        return
    with sync_playwright() as pw:
        try:
            br = pw.chromium.launch(channel="chrome", headless=True)
        except Exception:
            try:
                br = pw.chromium.launch(headless=True)
            except Exception as e:
                print(f"  skip no browser for Playwright ({str(e)[:80]})")
                return
        page = br.new_page(viewport={"width": 1600, "height": 950})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(app.url("/"))
        page.wait_for_function("() => window.KCB && window.KCF && window.KCH")
        page.evaluate("() => window.KCH.showRight()")
        check("the panel has a Browser tab next to Files, Preview, Notes and Terminal",
              page.eval_on_selector_all("#rightTabs [data-tab]", "els => els.map(e => e.dataset.tab)") == ["files", "preview", "notes", "terminal", "browser"])
        page.click("#rightTabs [data-tab=browser]")
        check("the Browser tab shows its pane (and hides the others)", page.is_visible("#pane-browser") and not page.is_visible("#pane-files"))
        check("closed: it says how to start", "browser is closed" in page.inner_text("#brEmpty").lower())
        page.fill("#brUrl", base + "/ui.html")
        page.press("#brUrl", "Enter")
        page.wait_for_function("() => { const i = document.getElementById('brImg'); return !i.hidden && i.naturalWidth > 0; }", timeout=30000)
        check("address bar + Enter: the page shows, live", page.inner_text("#brTitle") == "UI Test", page.inner_text("#brTitle"))
        check("the address bar shows the page's address", page.input_value("#brUrl").endswith("/ui.html"))
        check("it names the browser it uses", page.inner_text("#brWho") == browser.NAMES.get(browser.find()[0]), page.inner_text("#brWho"))
        nat = page.evaluate("() => [document.getElementById('brImg').naturalWidth, document.getElementById('brImg').naturalHeight]")
        check("the picture is the page's 1280x800 view", nat == [1280, 800], nat)
        box = page.locator("#brImg").bounding_box()
        sx, sy = box["width"] / 1280, box["height"] / 800
        f0 = page.evaluate("() => +document.getElementById('brImg').src.length")
        page.mouse.click(box["x"] + 200 * sx, box["y"] + 100 * sy)
        page.wait_for_function("() => document.getElementById('brTitle').textContent === 'clicked 1'", timeout=10000)
        check("a click on the picture clicks the page at that spot", True)
        src0 = page.evaluate("() => document.getElementById('brImg').src")
        page.mouse.click(box["x"] + 200 * sx, box["y"] + 100 * sy)
        page.wait_for_function("s => document.getElementById('brImg').src !== s", arg=src0, timeout=10000)
        check("the picture updates by itself after the page changes", True)
        del f0
        page.mouse.click(box["x"] + 200 * sx, box["y"] + 220 * sy)
        page.keyboard.type("hi you")
        page.wait_for_function("() => document.getElementById('brTitle').textContent === 'typed:hi you'", timeout=10000)
        check("typing on the picture types into the page", True)
        page.keyboard.press("Backspace")
        page.keyboard.press("Enter")
        page.wait_for_function("() => document.getElementById('brTitle').textContent === 'entered:hi yo'", timeout=10000)
        check("Backspace and Enter reach the page", True)
        page.keyboard.press("Control+e")
        page.wait_for_timeout(300)
        check("app shortcuts (Ctrl+E) stay out of the way while typing in the page", page.is_visible("#pane-browser"))
        page.mouse.move(box["x"] + 600 * sx, box["y"] + 500 * sy)
        page.mouse.wheel(0, 400)
        page.wait_for_function("() => /^scroll:[1-9]/.test(document.getElementById('brTitle').textContent)", timeout=10000)
        check("the mouse wheel scrolls the page", True)
        page.fill("#brUrl", str(SITE / "page2.html"))
        page.click("#brGo")
        page.wait_for_function("() => document.getElementById('brTitle').textContent === 'Second page'", timeout=20000)
        check("Open with a project file's path", True)
        page.click("#brBack")
        page.wait_for_function("() => document.getElementById('brTitle').textContent.startsWith('UI Test') || /^(scroll|entered)/.test(document.getElementById('brTitle').textContent)", timeout=20000)
        check("Back button", page.input_value("#brUrl").endswith("/ui.html"), page.input_value("#brUrl"))
        page.click("#brFwd")
        page.wait_for_function("() => document.getElementById('brTitle').textContent === 'Second page'", timeout=20000)
        check("Forward button", True)
        page.click("#brReload")
        page.wait_for_timeout(800)
        loads = app.post("/api/browser/action", {"action": "snapshot"})
        check("Reload button (the page loaded again)", loads[0] == 200)
        page.click("#brWide")
        wide = page.evaluate("() => [document.body.classList.contains('br-wide'), getComputedStyle(document.getElementById('side')).display, document.getElementById('right').getBoundingClientRect().width]")
        check("Wider: more room for the page, the chat stays", wide[0] and wide[1] == "none" and wide[2] > 1000 and page.is_visible("#center"), wide)
        page.click("#rightTabs [data-tab=files]")
        check("leaving the tab puts the width back", not page.evaluate("() => document.body.classList.contains('br-wide')"))
        app.post("/api/browser/action", {"action": "open", "url": base + "/index.html"})
        page.wait_for_selector("#brDot:not([hidden])", timeout=10000)
        check("when the browser goes somewhere while the tab is hidden, a dot shows on the tab", True)
        page.click("#rightTabs [data-tab=browser]")
        check("opening the tab clears the dot", page.is_hidden("#brDot"))
        page.wait_for_function("() => document.getElementById('brTitle').textContent === 'Test Home'", timeout=10000)
        check("the tab shows what was opened while it was hidden", True)
        page.click("#brClose")
        page.wait_for_function("() => document.getElementById('brImg').hidden && !document.getElementById('brEmpty').hidden", timeout=15000)
        check("Close: the picture goes and it says the browser is closed", "browser is closed" in page.inner_text("#brEmpty").lower())
        check("no script errors in the app page", not errors, errors[:3])
        br.close()


def main():
    no_ui = "--no-ui" in sys.argv
    preview.serve()             # first: Windows hands out port-0 ports in order, so the site could take the preview port
    base = serve_site()
    preview.register(str(SITE))
    test_find()
    if not browser.available():
        print("\nNo Chrome, Edge or Chromium here: the rest is skipped.")
        return 1 if FAILED else 0
    try:
        test_tool(base)
        test_web_tools_apart()
    finally:
        browser.SESSION.close()
    app = App()
    try:
        test_api(app, base)
        if not no_ui:
            test_ui(app, base)
    finally:
        app.stop()
    print(f"\n{PASSED} passed, {len(FAILED)} failed")
    for f in FAILED:
        print("  -", f)
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
