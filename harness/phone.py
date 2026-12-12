"""Settings > Phone: open this app on the user's own phone through Tailscale Serve.

Tailscale Serve gives this computer a private https name on the user's tailnet (pc.tailXXXX.ts.net) and forwards it to
this app on 127.0.0.1, adding Tailscale-User-Login (who is asking). The app keeps listening on 127.0.0.1 only. When the
user turns phone access on, it:
  - finds the tailscale CLI, checks it is running and signed in, reads this computer's DNS name and the signed-in login
    from `tailscale status --json` (nothing typed, no profile edits);
  - reads `tailscale serve status --json` and picks an https port with nothing on it (443, then 8443, 10000, ...), so
    no route the user already has is changed; a port with Funnel on is never used, and Funnel is never turned on;
  - adds one route, https://<name>[:port]/ -> http://127.0.0.1:<this app's port>, with `tailscale serve --bg`;
  - saves {"on", "host", "port", "login"} in config.json "phone". server.remote_ok then accepts that host for that login
    only (plus the profile's own "remote" block, if any). Every other request is checked exactly as before.
Turning it off forgets the host first (so the app refuses at once) and then removes only that route, and only if it
still points at this app.

The tailscale CLI is FLOCK_TAILSCALE / KCH_TAILSCALE, the profile's "tailscale", on PATH, or the installer's place.
A path ending in .py is run with this Python (tools/fake_tailscale.py in tests)."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time

from . import config, osutil, qr

PORTS = (443, 8443, 10000, 8780, 18780)          # https ports tried in turn; the first with nothing on it is used
ENABLE_WAIT = 20                                 # seconds `tailscale serve` may wait (for an HTTPS approval) before giving up
APPROVE_URL = re.compile(re.escape("https://login.tailscale.com/") + r"[^\s\"'<>]*")     # the approval link `serve` prints, nothing else
ADMIN_DNS = "https://login.tailscale.com/admin/dns"
DOWNLOAD = "https://tailscale.com/download"
_lock = threading.Lock()
_refused = {}                                    # the last refused phone request (in memory only)


# ---- finding and running the CLI
def tailscale_exe():
    env = os.environ.get("FLOCK_TAILSCALE") or os.environ.get("KCH_TAILSCALE") or ""
    prof = str(config.PROFILE.get("tailscale") or "")
    for c in (env, prof):
        if c:
            p = config.expand(c)
            return str(p) if p.exists() else ""
    found = shutil.which("tailscale")
    if found:
        return found
    for c in (r"C:\Program Files\Tailscale\tailscale.exe", r"C:\Program Files (x86)\Tailscale\tailscale.exe",
              "/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale", "/usr/bin/tailscale",
              "/opt/homebrew/bin/tailscale"):
        if os.path.isfile(c):
            return c
    return ""


def _argv(args):
    exe = tailscale_exe()
    if not exe:
        raise FileNotFoundError("tailscale")
    return ([sys.executable, exe] if exe.lower().endswith(".py") else [exe]) + list(args)


def _run(args, timeout=15):
    """(exit code, stdout + stderr). A command still waiting after timeout (an approval prompt) is ended."""
    p = subprocess.Popen(_argv(args), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         **osutil.hidden())
    try:
        out, _ = p.communicate(timeout=timeout)
        return p.returncode, out.decode("utf-8", "replace")
    except subprocess.TimeoutExpired:
        p.kill()
        out, _ = p.communicate()
        return None, out.decode("utf-8", "replace")


def _json(args):
    code, out = _run(args)
    if code != 0:
        raise RuntimeError(_explain(out) or out.strip()[:300] or f"tailscale {' '.join(args)} failed")
    start = out.find("{")
    return json.loads(out[start:]) if start >= 0 else {}


def _explain(out):
    """Plain words for the CLI's usual failures."""
    low = (out or "").lower()
    if "access denied" in low or "permission denied" in low or "operator" in low:
        return ("Tailscale refused to change Serve for this user. On Linux run once: sudo tailscale set --operator=$USER, "
                "then press Check again.")
    if "is tailscale running" in low or "failed to connect to local tailscale" in low:
        return "The Tailscale service is not running on this computer. Start Tailscale, then press Check again."
    return ""


# ---- what config.json holds
def saved():
    p = config.peek().get("phone") or {}
    return p if isinstance(p, dict) else {}


def _host(name, port):
    return name if int(port) == 443 else f"{name}:{int(port)}"


def allowed():
    """{host: {login}} phone access adds to server.remote_ok (that login on that host only); empty when it is off."""
    p = saved()
    if not p.get("on") or not p.get("host") or not str(p.get("login") or "").strip():
        return {}
    return {_host(str(p["host"]).lower(), p.get("port") or 443): {str(p["login"]).strip().lower()}}


def note_refused(headers, reason):
    """Remember the last refused phone request, so Settings can say why the phone saw "Not allowed"."""
    login = (headers.get("Tailscale-User-Login") or "").strip()[:120]
    _refused.update({"t": time.time(), "login": login, "reason": reason})


def target():
    return f"http://127.0.0.1:{config.PORT}"


def _ours(handler):
    proxy = str((handler or {}).get("Proxy") or "").rstrip("/").lower()
    return proxy in {f"http://127.0.0.1:{config.PORT}", f"http://localhost:{config.PORT}", f"127.0.0.1:{config.PORT}",
                     f"localhost:{config.PORT}", str(config.PORT)}


# ---- reading Tailscale
def _me(st):
    """This computer's DNS name, the signed-in login, and why it cannot be used (or "")."""
    me = st.get("Self") or {}
    name = str(me.get("DNSName") or "").rstrip(".").lower()
    users = st.get("User") or {}
    user = users.get(str(me.get("UserID"))) or users.get(me.get("UserID")) or {}
    login = str(user.get("LoginName") or "")
    tagged = bool(me.get("Tags")) or login == "tagged-devices"
    return name, ("" if tagged else login), tagged


def _https_ok(st):
    me = st.get("Self") or {}
    caps = set((me.get("CapMap") or {}).keys()) | set(me.get("Capabilities") or [])
    return bool(st.get("CertDomains")) or "https" in caps


def _routes(sc, name):
    """{port: what is there} for every port Serve or Funnel already uses on this computer."""
    used = {}
    for port, h in (sc.get("TCP") or {}).items():
        used[int(port)] = {"tcp": h}
    for hp, web in (sc.get("Web") or {}).items():
        h, _, port = str(hp).rpartition(":")
        if not port.isdigit():
            continue
        e = used.setdefault(int(port), {})
        e.setdefault("web", {})[h.lower()] = (web or {}).get("Handlers") or {}
    for hp, on in (sc.get("AllowFunnel") or {}).items():
        port = str(hp).rpartition(":")[2]
        if on and port.isdigit():
            used.setdefault(int(port), {})["funnel"] = True
    return used


def _flock_port(used, name):
    """The port that already serves exactly this app at / on this name (no Funnel), or None."""
    for port, e in used.items():
        handlers = (e.get("web") or {}).get(name) or {}
        if _ours(handlers.get("/")) and not e.get("funnel") and len(e.get("web") or {}) == 1:
            return port
    return None


def _free_port(used):
    for p in PORTS:
        if p not in used:
            return p
    return None


def check():
    """Everything Settings > Phone shows. Never changes anything."""
    p = saved()
    out = {"on": bool(p.get("on")), "host": p.get("host") or "", "port": p.get("port") or 443, "login": p.get("login") or "",
           "app_port": config.PORT, "target": target(), "state": "", "detail": "", "fix": "", "link": "",
           "serving": False, "url": "", "qr": "", "funnel": False, "refused": dict(_refused) if _refused else None}

    def done(state, detail, fix="", link=""):
        out.update(state=state, detail=detail, fix=fix, link=link)
        return out
    exe = tailscale_exe()
    if not exe:
        return done("missing", "Tailscale is not installed on this computer.",
                    "Install Tailscale, sign in, then press Check again.", DOWNLOAD)
    out["cli"] = exe
    try:
        st = _json(["status", "--json"])
    except (RuntimeError, ValueError, OSError) as e:
        return done("error", str(e)[:300], "Open Tailscale on this computer, then press Check again.")
    backend = st.get("BackendState") or ""
    if backend == "Stopped":
        return done("stopped", "Tailscale is installed but disconnected.", "Open Tailscale and connect, then press Check again.")
    if backend in ("NeedsLogin", "NoState", ""):
        url = str(st.get("AuthURL") or "")              # from this computer's own tailscaled (its control server)
        return done("signed_out", "Tailscale is not signed in on this computer.",
                    "Sign in to Tailscale on this computer, then press Check again.",
                    url if url.startswith("https://") else "")
    if backend == "NeedsMachineAuth":
        return done("needs_approval", "This computer is waiting for approval in your Tailscale admin console.",
                    "Approve this device in the Tailscale admin console, then press Check again.",
                    "https://login.tailscale.com/admin/machines")
    if backend != "Running":
        return done("error", f"Tailscale is {backend}.", "Open Tailscale on this computer, then press Check again.")
    name, login, tagged = _me(st)
    out.update(dns=name, account=login)
    if tagged:
        return done("tagged", "This computer is a tagged device in Tailscale, so Serve cannot tell which login is yours.",
                    "Sign this computer in to your own Tailscale account (not a tag), then press Check again.")
    if not name or not name.endswith(".ts.net") or not (st.get("CurrentTailnet") or {}).get("MagicDNSEnabled", True):
        return done("no_dns", "This computer has no private ts.net name: MagicDNS is off.",
                    "Turn on MagicDNS in the Tailscale admin console (DNS page), then press Check again.", ADMIN_DNS)
    if not login:
        return done("error", "Tailscale did not say which account is signed in.", "Sign in again in Tailscale.")
    try:
        sc = _json(["serve", "status", "--json"])
    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
        return done("error", f"Could not read Tailscale Serve: {str(e)[:200]}", "Press Check again.")
    used = _routes(sc, name)
    mine = _flock_port(used, name)
    https = _https_ok(st)
    if out["on"]:
        port = int(p.get("port") or 443)
        e = used.get(port) or {}
        handler = ((e.get("web") or {}).get(name) or {}).get("/")
        out["serving"] = _ours(handler)
        out["funnel"] = bool(e.get("funnel"))
        out["url"] = "https://" + _host(name, port) + "/"
        out["qr"] = qr.svg(out["url"])
        if out["funnel"]:
            return done("funnel", "Funnel is on for this address, so the public internet can reach it. Flock refuses "
                        "those requests, but turn it off.",
                        f"Run: tailscale funnel --https={port} off  (or turn phone access off and on again).")
        if name != str(p.get("host") or "").lower():
            return done("moved", f"This computer's Tailscale name changed to {name}.", "Turn phone access off and on again.")
        if login.lower() != str(p.get("login") or "").lower():
            return done("account", f"Tailscale is now signed in as {login}; phone access still only lets {p.get('login')} in.",
                        "Turn phone access off and on again to use the new account.")
        if not out["serving"]:
            return done("route_gone", "Phone access is on, but its Tailscale Serve route is missing or now points elsewhere.",
                        "Press Turn on again to restore it (other routes are left alone).")
        if not https:
            return done("needs_https", "HTTPS certificates are off for your tailnet.",
                        "Turn on HTTPS certificates in the Tailscale admin console (DNS page).", ADMIN_DNS)
        prof = config.peek().get("remote") or {}
        if _host(name, port) in {str(h).lower() for h in prof.get("hosts") or []} and                 login.lower() not in {str(x).strip().lower() for x in prof.get("tailscale_logins") or []}:
            return done("profile", "profile.json's \"remote\" block also names this address without your login, so "
                        "nobody is let in (a host named twice only opens for a login both allow).",
                        "Remove this address from profile.json's remote hosts, or add your login there.")
        return done("ready", "Your phone can open Flock at this address while this computer and Flock are running.")
    out["port_free"] = _free_port(used) if mine is None else mine
    out["existing"] = mine
    if not https:
        return done("needs_https", "HTTPS certificates are off for your tailnet. Turn on will ask Tailscale for them.",
                    "Turn on HTTPS certificates in the Tailscale admin console (DNS page), or press Turn on and follow the link.",
                    ADMIN_DNS)
    if out["port_free"] is None:
        return done("collision", "Every port Flock would use already has a Tailscale route. None will be changed.",
                    "Free one of ports " + ", ".join(map(str, PORTS)) + " in Tailscale Serve, then press Check again.")
    return done("off", "Phone access is off.")


# ---- turning it on and off
def _save(fn):
    def change(c):
        ph = dict(c["phone"]) if isinstance(c.get("phone"), dict) else {}
        fn(ph)
        c["phone"] = ph
    config.update(change)


def enable():
    with _lock:
        st = check()
        if st["state"] in ("missing", "stopped", "signed_out", "needs_approval", "tagged", "no_dns", "error", "collision", "funnel"):
            return st
        if st["on"] and st["state"] == "ready":
            return st
        name, login = st["dns"], st["account"]
        sc = _json(["serve", "status", "--json"])
        used = _routes(sc, name)
        port = _flock_port(used, name)
        prev = saved()
        # a route Flock finds already there stays the user's: Turn off leaves it (unless Flock added it earlier itself)
        added = (port is not None and bool(prev.get("added"))
                 and str(prev.get("host") or "").lower() == name and int(prev.get("port") or 0) == port)
        if port is None and str(st["host"]).lower() == name and int(st["port"]) not in used:
            port_free = int(st["port"])                # the address it had before (a phone's bookmark), if still free
        else:
            port_free = _free_port(used)
        if port is None:
            if port_free is None:
                return {**st, "state": "collision", "detail": "Every port Flock would use already has a Tailscale route."}
            code, text = _run(["serve", "--bg", "--yes", f"--https={port_free}", "--set-path=/", target()], timeout=ENABLE_WAIT)
            if code != 0:
                link = next(iter(APPROVE_URL.findall(text)), "")
                if code is None or link:
                    return {**st, "state": "needs_https", "link": link or ADMIN_DNS,
                            "detail": "Tailscale needs you to allow HTTPS (Serve) for your tailnet first.",
                            "fix": "Open the link, allow it, then press Turn on again."}
                return {**st, "state": "error", "detail": _explain(text) or text.strip()[:300] or "tailscale serve failed",
                        "fix": "Nothing was changed. Press Check again."}
            port, added = port_free, True
            sc = _json(["serve", "status", "--json"])
            used = _routes(sc, name)
            e = used.get(port) or {}
            if e.get("funnel"):                         # never public: take it straight back off
                _run(["serve", "--yes", f"--https={port}", "--set-path=/", "off"])
                return {**st, "state": "error", "detail": "Tailscale turned Funnel on for that port, so it was removed again.",
                        "fix": "Turn Funnel off in Tailscale, then try again."}
            if not _ours(((e.get("web") or {}).get(name) or {}).get("/")):
                return {**st, "state": "error", "detail": "Tailscale did not keep the new route.", "fix": "Press Check again."}
        _save(lambda ph: ph.update(on=True, host=name, port=int(port), login=login, added=added, since=int(time.time())))
        return check()


def disable():
    """Forget the host first (the app refuses at once), then remove the route only if Flock added it and it still points
    at this app. A route that was there before phone access was turned on is never removed."""
    with _lock:
        p = dict(saved())
        _save(lambda ph: ph.update(on=False))
        out = {"removed": False, "kept": ""}
        name, port = str(p.get("host") or "").lower(), int(p.get("port") or 443)
        if name and tailscale_exe():
            try:
                sc = _json(["serve", "status", "--json"])
                handlers = ((_routes(sc, name).get(port) or {}).get("web") or {}).get(name) or {}
                if _ours(handlers.get("/")) and not p.get("added"):
                    out["kept"] = ("The Tailscale route to Flock was there before phone access was turned on, so it was "
                                   "left in place. Flock refuses phone requests now.")
                elif _ours(handlers.get("/")):
                    code, text = _run(["serve", "--yes", f"--https={port}", "--set-path=/", "off"])
                    out["removed"] = code == 0
                    if code != 0:
                        out["kept"] = (_explain(text) or text.strip()[:200]) + " Flock already refuses phone requests."
                elif handlers.get("/"):
                    out["kept"] = "That address now points at something else, so it was left alone."
            except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as e:
                out["kept"] = f"Could not reach Tailscale ({str(e)[:160]}). Flock already refuses phone requests."
        _refused.clear()
        return {**check(), **out}
