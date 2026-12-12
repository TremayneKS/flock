#!/usr/bin/env python3
"""Settings > Phone (harness/phone.py + the checks in harness/server.py), against tools/fake_tailscale.py: the real
Tailscale is never run or changed. A data folder of its own (tools/testhome.py), the app's real request handler on a
free local port, and requests shaped the way Tailscale Serve forwards them (Host = the ts.net name, the
Tailscale-User-Login header, X-Forwarded-*).

    python -X utf8 tools/test_phone.py

Held here:
- discovery: not installed, disconnected, signed out (with its sign-in link), waiting for approval, tagged device,
  MagicDNS off, HTTPS off (and Tailscale's approval link while `serve` waits), Serve refused (Linux operator);
- turning on adds exactly one route to 127.0.0.1:<port> on the first free https port; routes already there (a TCP
  forward with Funnel on 443, another app on 8443) are untouched, byte for byte, after on and off; every port taken =
  "collision" and nothing changes; Funnel is never run, a port with Funnel on is never used, and one that comes on
  is taken straight back off; an existing route to this app is adopted; the old port is reused after off/on;
- turning off refuses phone requests at once and removes only this app's route; a route now pointing elsewhere is
  left alone; other config.json settings and the profile's own "remote" block survive both;
- requests: the owner's login gets the app; another login, no login (tagged device), a Funnel request, another
  website's Origin, a stale host after off are refused (the page says why; Settings shows the last refusal); a
  request through a proxy that claims Host 127.0.0.1 is refused; /api/phone and its buttons answer only the local
  window (not the phone, not a proxied request, not without the X-Flock-App header);
- state changes after setup: account changed, route removed by hand, Funnel turned on, name changed;
- the QR code decodes to the address (when OpenCV is installed)."""
import http.client
import json
import os
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import testhome  # noqa: F401,E402  (first: a data folder of its own, never the live app's)


def free_pair():
    for _ in range(50):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        p = s.getsockname()[1]
        s.close()
        t = socket.socket()
        try:
            t.bind(("127.0.0.1", p + 1))
            return p
        except OSError:
            continue
        finally:
            t.close()
    raise SystemExit("no free port pair")


ROOT = Path(__file__).resolve().parent.parent
PORT = free_pair()
HOME = Path(os.environ["KCH_HOME"])
STATE = HOME / "fake_tailscale.json"
os.environ["KCH_PORT"] = str(PORT)
os.environ["KCH_PROFILE"] = str(HOME / "profile.json")
os.environ["FLOCK_TAILSCALE"] = str(ROOT / "tools" / "fake_tailscale.py")
os.environ["FAKE_TAILSCALE_STATE"] = str(STATE)
(HOME / "profile.json").write_text(json.dumps({"remote": {"hosts": ["laptop.tail1234.ts.net"],
                                                          "tailscale_logins": ["profile-user@example.com"]}}), encoding="utf-8")
sys.path.insert(0, str(ROOT))
from harness import config, phone, server  # noqa: E402

for d in (config.CHATS, config.LOGS, config.WORKSPACE):
    d.mkdir(parents=True, exist_ok=True)
config.load()
phone.ENABLE_WAIT = 4
DNS = "pc.tail1234.ts.net"
ME = "me@example.com"
FAILS = []
OTHER_ROUTES = {"TCP": {"443": {"TCPForward": "127.0.0.1:9000", "TerminateTLS": DNS}, "8443": {"HTTPS": True}},
                "Web": {f"{DNS}:8443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:4390"}}}},
                "AllowFunnel": {f"{DNS}:443": True}}


def check(name, cond, detail=""):
    print("%s %s%s" % ("ok  " if cond else "FAIL", name, ("  " + str(detail)[:400]) if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


ALL_CALLS = []


def world(**kw):
    if STATE.exists():
        ALL_CALLS.extend(ts().get("calls") or [])
    s = {"backend": "Running", "dns": DNS, "login": ME, "https": True, "magicdns": True, "serve": {}, "calls": []}
    s.update(kw)
    STATE.write_text(json.dumps(s), encoding="utf-8")


def ts():
    return json.loads(STATE.read_text(encoding="utf-8"))


def reset_app():
    config.update(lambda c: c.pop("phone", None))
    phone._refused.clear()


srv = server.preview.Server(("127.0.0.1", PORT), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()


def req(method, path, host=None, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
    h = {"Host": host or f"127.0.0.1:{PORT}"}
    h.update(headers or {})
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        h["Content-Type"] = "application/json"
    c.request(method, path, body=data, headers=h)
    r = c.getresponse()
    raw = r.read()
    c.close()
    try:
        return r.status, json.loads(raw.decode())
    except ValueError:
        return r.status, raw.decode("utf-8", "replace")


APP_H = {"X-Flock-App": "1"}

# The browser reuses the same connection for setup and later UI requests.
world()
c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=30)
try:
    for toggle in ("on", "off"):
        c.request("POST", "/api/phone/" + toggle, body=b"{}", headers={**APP_H, "Content-Type": "application/json"})
        reply = c.getresponse()
        payload = json.loads(reply.read())
        check("desktop toggle " + toggle, reply.status == 200 and payload["on"] == (toggle == "on"), payload)
        old_socket = c.sock
        c.request("GET", "/api/phone")
        reply = c.getresponse()
        raw = reply.read()
        check("same connection after " + toggle, reply.status == 200 and c.sock is old_socket and old_socket, raw[:100])
    c.request("POST", "/api/phone/on", body=b"{}", headers={"Content-Type": "application/json"})
    reply = c.getresponse()
    reply.read()
    check("refused POST tells the browser to reconnect", reply.status == 403 and reply.will_close)
    c.request("GET", "/api/build")
    reply = c.getresponse()
    reply.read()
    check("browser reconnects after refused POST", reply.status == 200)
finally:
    c.close()
reset_app()

# ---- discovery and recovery states (nothing turned on, no route added)
os.environ["FLOCK_TAILSCALE"] = str(HOME / "no-such-tailscale.exe")
st = phone.check()
check("not installed -> missing + download link", st["state"] == "missing" and "tailscale.com/download" in st["link"], st)
check("not installed: Turn on refuses", phone.enable()["state"] == "missing" and not phone.saved().get("on"))
os.environ["FLOCK_TAILSCALE"] = str(ROOT / "tools" / "fake_tailscale.py")
for kw, want in (({"backend": "Stopped"}, "stopped"), ({"backend": "NeedsLogin", "auth_url": "https://login.tailscale.com/a/xyz"}, "signed_out"),
                 ({"backend": "NeedsMachineAuth"}, "needs_approval"), ({"tagged": True}, "tagged"),
                 ({"magicdns": False}, "no_dns")):
    world(**kw)
    st = phone.check()
    on = phone.enable()
    check(f"{want}: state, recovery text, Turn on changes nothing", st["state"] == want and st["fix"] and on["state"] == want
          and not ts()["serve"] and not phone.saved().get("on"), (st, on))
world(backend="NeedsLogin", auth_url="https://login.tailscale.com/a/xyz")
check("signed out shows Tailscale's own sign-in link", phone.check()["link"] == "https://login.tailscale.com/a/xyz")

world(https=False, consent=True)
st = phone.check()
check("HTTPS off: says so before anything is tried", st["state"] == "needs_https" and "admin/dns" in st["link"], st)
t0 = time.time()
on = phone.enable()
check("HTTPS approval: the approval link Tailscale prints, after a bounded wait", on["state"] == "needs_https" and
      on["link"] == "https://login.tailscale.com/f/serve?node=nFAKE" and time.time() - t0 < phone.ENABLE_WAIT + 8, on)
check("HTTPS approval: no route, phone access stays off", not ts()["serve"] and not phone.saved().get("on"))

world(deny=True)
on = phone.enable()
check("Serve refused (Linux operator): plain-words fix, nothing on", on["state"] == "error" and "--operator" in on["detail"]
      and not phone.saved().get("on"), on)

# ---- turning on next to routes the user already has
config.update(lambda c: c.update(reasoning="deep", compact_at=0.8))
world(serve=json.loads(json.dumps(OTHER_ROUTES)))
st = phone.check()
check("off: offers the first free port (443 has a Funnel TCP forward, 8443 another app)", st["state"] == "off" and st["port_free"] == 10000, st)
check("Phone API answers the local window", req("GET", "/api/phone")[0] == 200)
code, on = req("POST", "/api/phone/on", headers=APP_H)
url = f"https://{DNS}:10000/"
check("Turn on via the API: ready, URL, QR", code == 200 and on["state"] == "ready" and on["url"] == url and on["qr"].startswith("<svg"), on)
sc = ts()["serve"]
check("one route added: 10000 -> 127.0.0.1:<app port>", sc["Web"][f"{DNS}:10000"]["Handlers"] == {"/": {"Proxy": f"http://127.0.0.1:{PORT}"}}, sc)
check("existing routes untouched (443 TCP+Funnel, 8443 app)", all(sc[k][x] == OTHER_ROUTES[k][x] for k in OTHER_ROUTES for x in OTHER_ROUTES[k]), sc)
check("Funnel never set for Flock", f"{DNS}:10000" not in (sc.get("AllowFunnel") or {}))
check("config.json: phone saved, other settings kept", phone.saved().get("host") == DNS and phone.saved().get("port") == 10000
      and config.get()["reasoning"] == "deep" and config.get()["compact_at"] == 0.8)
check("Turn on is idempotent", phone.enable()["state"] == "ready" and len(ts()["serve"]["Web"]) == 2)

try:
    import cv2
    import numpy as np
    m = server.phone.qr.matrix(url)
    n, s, b = len(m), 8, 4
    img = np.full(((n + 2 * b) * s,) * 2, 255, np.uint8)
    for y, row in enumerate(m):
        for x, v in enumerate(row):
            if v:
                img[(y + b) * s:(y + b + 1) * s, (x + b) * s:(x + b + 1) * s] = 0
    check("QR code decodes to the phone address", cv2.QRCodeDetector().detectAndDecode(img)[0] == url)
except ImportError:
    print("skip QR decode (no OpenCV)")

# ---- the phone's requests, as Tailscale Serve forwards them
RH = f"{DNS}:10000"
FWD = {"X-Forwarded-Host": RH, "X-Forwarded-Proto": "https", "X-Forwarded-For": "100.64.0.5"}
code, body = req("GET", "/", host=RH, headers={**FWD, "Tailscale-User-Login": ME})
check("owner's phone: the app page", code == 200 and "<title>Flock</title>" in body, code)
code, body = req("GET", "/static/flock.webmanifest", host=RH, headers={**FWD, "Tailscale-User-Login": ME})
check("owner's phone: static files (manifest)", code == 200)
code, body = req("GET", "/api/state", host=RH, headers={**FWD, "Tailscale-User-Login": ME.upper(), "Origin": f"https://{RH}"})
check("owner's phone: API with its own https Origin (login case-insensitive)", code == 200, body)
code, _ = req("POST", "/api/config", host=RH, headers={**FWD, "Tailscale-User-Login": ME, "Origin": f"https://{RH}", **APP_H}, body={})
check("owner's phone: a change with X-Flock-App", code == 200)
code, _ = req("POST", "/api/config", host=RH, headers={**FWD, "Tailscale-User-Login": ME, "Origin": f"https://{RH}"}, body={})
check("owner's phone: a change without X-Flock-App refused", code == 403)
for label, h, why in (("another login", {"Tailscale-User-Login": "other@example.com"}, "different Tailscale account"),
                      ("no login (tagged device)", {}, "no Tailscale login"),
                      ("Funnel request", {"Tailscale-User-Login": ME, "Tailscale-Funnel-Request": "?1"}, "public internet"),
                      ("another website's Origin", {"Tailscale-User-Login": ME, "Origin": "https://evil.example"}, "another website"),
                      ("http Origin", {"Tailscale-User-Login": ME, "Origin": f"http://{RH}"}, "another website")):
    c1, b1 = req("GET", "/api/state", host=RH, headers={**FWD, **h})
    c2, b2 = req("GET", "/", host=RH, headers={**FWD, **h})
    ref = phone.check()["refused"] or {}
    check(f"refused: {label} (API 403, page explains, Settings says why)", c1 == 403 and c2 == 403 and "not shared with you" in str(b2)
          and why in ref.get("reason", ""), (c1, c2, ref))
code, _ = req("GET", "/api/state", host="laptop.tail1234.ts.net", headers={"Tailscale-User-Login": "profile-user@example.com"})
check("the profile's own remote block still works alongside", code == 200)
code, _ = req("GET", "/api/state", host=RH, headers={**FWD, "Tailscale-User-Login": "profile-user@example.com"})
check("pairing: the profile's login cannot open the Settings > Phone host", code == 403)
code, _ = req("GET", "/api/state", host="laptop.tail1234.ts.net", headers={"Tailscale-User-Login": ME})
check("pairing: the phone's login cannot open the profile's host", code == 403)
check("pairing: remote map keeps each host with its own login", server._remote() == {RH: {ME}, "laptop.tail1234.ts.net": {"profile-user@example.com"}},
      server._remote())
code, _ = req("GET", "/api/state", host=f"127.0.0.1:{PORT}", headers={**FWD, "Tailscale-User-Login": "other@example.com"})
check("proxied request claiming Host 127.0.0.1 refused", code == 403)
code, _ = req("GET", "/api/state", host=f"127.0.0.1:{PORT}", headers={"X-Forwarded-For": "100.64.0.9"})
check("any X-Forwarded-* with a loopback Host refused", code == 403)
code, _ = req("GET", "/api/llm/v1/models", host=f"127.0.0.1:{PORT}", headers=FWD)
check("/api/llm refuses proxied requests", code == 403)
code, _ = req("GET", "/api/state")
check("local window unchanged: /api/state", code == 200)
for label, host, h in (("the phone itself", RH, {**FWD, "Tailscale-User-Login": ME, "Origin": f"https://{RH}"}),
                       ("a proxied loopback request", f"127.0.0.1:{PORT}", FWD)):
    check(f"/api/phone refused for {label}", req("GET", "/api/phone", host=host, headers=h)[0] == 403)
    check(f"/api/phone/off refused for {label}", req("POST", "/api/phone/off", host=host, headers={**h, **APP_H}, body={})[0] == 403)
check("/api/phone/on without X-Flock-App refused", req("POST", "/api/phone/on", body={})[0] == 403)
check("/api/phone/on from another local Origin refused", req("POST", "/api/phone/on", headers={**APP_H, "Origin": "http://evil.example"}, body={})[0] == 403)
check("phone access still on after refused attempts", phone.saved().get("on") and f"{DNS}:10000" in ts()["serve"]["Web"])

# ---- changes after setup
s = ts(); s["login"] = "new@example.com"; STATE.write_text(json.dumps(s))
st = phone.check()
check("account changed: says so, old login still the only one allowed", st["state"] == "account" and req("GET", "/api/state", host=RH,
      headers={**FWD, "Tailscale-User-Login": "new@example.com"})[0] == 403, st)
s = ts(); s["login"] = ME; STATE.write_text(json.dumps(s))
s = ts(); del s["serve"]["Web"][f"{DNS}:10000"]; del s["serve"]["TCP"]["10000"]; STATE.write_text(json.dumps(s))
check("route removed by hand: route_gone", phone.check()["state"] == "route_gone")
on = phone.enable()
check("Turn on again restores it on the same port", on["state"] == "ready" and on["url"] == url, on)
s = ts(); s["serve"].setdefault("AllowFunnel", {})[f"{DNS}:10000"] = True; STATE.write_text(json.dumps(s))
st = phone.check()
check("Funnel turned on by hand: flagged, Turn on refuses", st["state"] == "funnel" and phone.enable()["state"] == "funnel", st)
s = ts(); del s["serve"]["AllowFunnel"][f"{DNS}:10000"]; STATE.write_text(json.dumps(s))

# ---- turning off
code, off = req("POST", "/api/phone/off", headers=APP_H, body={})
sc = ts()["serve"]
check("Turn off: removed, state off", code == 200 and off["removed"] and off["state"] == "off", off)
check("Turn off: only Flock's route went", f"{DNS}:10000" not in sc["Web"] and "10000" not in sc["TCP"]
      and sc == json.loads(json.dumps(OTHER_ROUTES)), sc)
check("Turn off: the phone is refused at once", req("GET", "/api/state", host=RH, headers={**FWD, "Tailscale-User-Login": ME})[0] == 403)
check("Turn off: a remaining proxy gets a clear refusal page", req("GET", "/", host=RH, headers={**FWD, "Tailscale-User-Login": ME})[0] == 403)
check("Turn off: other settings kept", config.get()["reasoning"] == "deep" and config.get()["compact_at"] == 0.8
      and config.get()["remote"]["hosts"] == ["laptop.tail1234.ts.net"])
on = phone.enable()
check("on again after off: same address as before (bookmarks keep working)", on["state"] == "ready" and on["url"] == url, on)
s = ts(); s["serve"]["Web"][f"{DNS}:10000"]["Handlers"]["/"] = {"Proxy": "http://127.0.0.1:5555"}; STATE.write_text(json.dumps(s))
off = phone.disable()
check("off when the route now points elsewhere: left alone, still off in Flock", not off["removed"] and "left alone" in off["kept"]
      and ts()["serve"]["Web"][f"{DNS}:10000"]["Handlers"]["/"]["Proxy"].endswith(":5555") and not phone.saved().get("on"), off)

# ---- collisions and adoption
reset_app()
full = json.loads(json.dumps(OTHER_ROUTES))
for p in phone.PORTS:
    full["TCP"].setdefault(str(p), {"TCPForward": "127.0.0.1:1"})
world(serve=full)
before = json.dumps(ts()["serve"], sort_keys=True)
st, on = phone.check(), phone.enable()
check("every port taken: collision, nothing changed", st["state"] == "collision" and on["state"] == "collision"
      and json.dumps(ts()["serve"], sort_keys=True) == before and not phone.saved().get("on"), (st, on))
world(serve={"TCP": {"443": {"HTTPS": True}}, "Web": {f"{DNS}:443": {"Handlers": {"/": {"Proxy": f"http://127.0.0.1:{PORT}"}}}}})
st = phone.check()
on = phone.enable()
check("a route to this app already there: adopted, no new route", st["existing"] == 443 and on["state"] == "ready"
      and on["url"] == f"https://{DNS}/" and len(ts()["serve"]["Web"]) == 1
      and not any(c[:2] == ["serve", "--bg"] for c in ts()["calls"]), on)
check("port 443 host has no :443 suffix", phone.allowed() == {DNS: {ME}})
before = json.dumps(ts()["serve"], sort_keys=True)
off = phone.disable()
check("Turn off keeps a route that was there before (adopted), but refuses the phone", not off["removed"]
      and "left in place" in off["kept"] and json.dumps(ts()["serve"], sort_keys=True) == before
      and req("GET", "/api/state", host=DNS, headers={**FWD, "Tailscale-User-Login": ME})[0] == 403, off)
on = phone.enable()
off = phone.disable()
check("adopted route still kept after a second on/off", on["state"] == "ready" and not off["removed"]
      and json.dumps(ts()["serve"], sort_keys=True) == before, (on, off))
# a host both the profile and Settings > Phone name: only a login both allow (never the union)
world()
reset_app()
config.update(lambda c: c.update(remote={"hosts": [f"{DNS}:8443"], "tailscale_logins": ["profile-user@example.com"]}))
on = phone.enable()
check("shared-host setup: Flock took 443, profile host keeps only its login", on["state"] == "ready"
      and server._remote().get(f"{DNS}:8443") == {"profile-user@example.com"} and server._remote().get(DNS) == {ME}, server._remote())
check("phone login cannot use the profile's :8443 host", req("GET", "/api/state", host=f"{DNS}:8443",
      headers={**FWD, "Tailscale-User-Login": ME})[0] == 403)
config.update(lambda c: c.update(remote={"hosts": [DNS], "tailscale_logins": ["profile-user@example.com"]}))
st = phone.check()
check("same host named by profile and Phone: nobody unless both allow, and Settings says so", st["state"] == "profile"
      and server._remote().get(DNS) == set() and req("GET", "/api/state", host=DNS, headers={**FWD, "Tailscale-User-Login": ME})[0] == 403
      and req("GET", "/api/state", host=DNS, headers={**FWD, "Tailscale-User-Login": "profile-user@example.com"})[0] == 403, st)
phone.disable()
config.update(lambda c: c.pop("remote", None))
reset_app()
world(funnel_on_add=True)
on = phone.enable()
check("Funnel that comes on with the route is taken straight back off", on["state"] == "error" and not ts()["serve"].get("Web")
      and not phone.saved().get("on"), on)

world()
check("never ran funnel or serve reset (all %d tailscale calls)" % len(ALL_CALLS),
      ALL_CALLS and not any(c and (c[0] == "funnel" or c[:2] == ["serve", "reset"]) for c in ALL_CALLS))
srv.shutdown()
print("\n%d failed" % len(FAILS) if FAILS else "\nall passed")
sys.exit(1 if FAILS else 0)
