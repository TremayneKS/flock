"""The Studio from a shell: read and edit an open poster, PDF or presentation IN PLACE without saving over what the
user changed by hand (never spin off duplicate v2 files unless asked). For agents without MCP studio_* tools, and scripts.

    python tools/studio.py state  FILE [--page N|all] [--ids a,b] [--full]
    python tools/studio.py apply  FILE --base-rev N --ops '[{"op":"move","id":"el_title","dx":40}]' [--summary "..."]
    python tools/studio.py apply  FILE --base-rev N --ops-file ops.json
    python tools/studio.py reload FILE [--force]
    python tools/studio.py new    FOLDER NAME [--kind poster|presentation] [--preset a0-landscape|16:9|...] [--template blank|academic|talk]
    python tools/studio.py export FILE pdf|pptx|png [--to OUT] [--page N]

`state` prints the revision (rev), the elements of the page in view, the user's selection and
human_edits_since_last_ai_read. `apply` needs the rev you read: if the user changed anything your operations touch
since then, nothing is applied and their edits are printed (exit code 3); read the state again and build on it.
`reload` refreshes the open Studio canvas cleanly from disk after a source build script rewrites FILE in place.
The app must be running (port: --port, or KCH_PORT, or the one in KCH_AGENT_URL, else 8780). Standard library only."""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request


def port(arg):
    if arg:
        return int(arg)
    if os.environ.get("KCH_PORT"):
        return int(os.environ["KCH_PORT"])
    u = urllib.parse.urlsplit(os.environ.get("KCH_AGENT_URL") or "")
    return u.port or 8780


def post(prt, ep, payload):
    url = f"http://127.0.0.1:{prt}{ep}"
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={"Content-Type": "application/json", "X-Flock-App": "1", "Host": f"127.0.0.1:{prt}"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=600) as r:
            return 200, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode("utf-8"))
        except ValueError:
            return e.code, {"ok": False, "error": f"HTTP {e.code}"}
    except OSError as e:
        return 0, {"ok": False, "error": f"the app is not answering on port {prt} ({e})"}


def call(prt, name, args, agent):
    _, res = post(prt, "/api/studio/tool", {"name": name, "args": {**args, "agent": agent}, "chat": os.environ.get("KCH_AGENT_CHAT") or None})
    if "text" not in res and res.get("error"):
        return {"ok": False, "text": f"Error: {res['error']}"}
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--port")
    ap.add_argument("--agent", default="cli", help="who is reading and editing (the edits you are told about are those made since this name last read)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("state")
    s.add_argument("file")
    s.add_argument("--page")
    s.add_argument("--ids")
    s.add_argument("--full", action="store_true")
    a = sub.add_parser("apply")
    a.add_argument("file")
    a.add_argument("--base-rev", type=int, required=True)
    a.add_argument("--ops")
    a.add_argument("--ops-file")
    a.add_argument("--summary")
    rl = sub.add_parser("reload")
    rl.add_argument("file")
    rl.add_argument("--force", action="store_true", help="reload even if there are unsaved canvas edits")
    n = sub.add_parser("new")
    n.add_argument("folder")
    n.add_argument("name")
    n.add_argument("--kind", default="poster")
    n.add_argument("--preset")
    n.add_argument("--template", default="blank")
    n.add_argument("--title")
    e = sub.add_parser("export")
    e.add_argument("file")
    e.add_argument("format", choices=["pdf", "pptx", "png"])
    e.add_argument("--to")
    e.add_argument("--page")
    args = ap.parse_args()
    prt = port(args.port)
    if args.cmd == "state":
        res = call(prt, "studio_get_state", {"path": os.path.abspath(args.file), "page": args.page, "ids": args.ids.split(",") if args.ids else None,
                                             "detail": "full" if args.full else None}, args.agent)
    elif args.cmd == "apply":
        raw = open(args.ops_file, encoding="utf-8").read() if args.ops_file else (args.ops or sys.stdin.read())
        try:
            ops = json.loads(raw)
        except ValueError as err:
            sys.exit(f"--ops is not JSON: {err}")
        res = call(prt, "studio_apply_ops", {"path": os.path.abspath(args.file), "base_rev": args.base_rev, "ops": ops, "summary": args.summary}, args.agent)
    elif args.cmd == "reload":
        code, data = post(prt, "/api/studio/reload", {"path": os.path.abspath(args.file), "take": "disk", "if_clean": not args.force})
        ok = code == 200 and not data.get("error")
        out = {"ok": ok, "rev": data.get("rev"), "path": data.get("path") or os.path.abspath(args.file)} if ok else data
        res = {"ok": ok, "text": json.dumps(out, ensure_ascii=False, separators=(",", ":"))}
    elif args.cmd == "new":
        res = call(prt, "studio_new", {"folder": os.path.abspath(args.folder), "name": args.name, "kind": args.kind, "preset": args.preset,
                                       "template": args.template, "title": args.title}, args.agent)
    else:
        st = call(prt, "studio_get_state", {"path": os.path.abspath(args.file)}, args.agent)
        try:
            rev = json.loads(st.get("text") or "{}").get("rev")
        except ValueError:
            rev = None
        if rev is None:
            res = st
        else:
            op = {"op": "export_" + args.format, "to": os.path.abspath(args.to) if args.to else None, "page": args.page}
            res = call(prt, "studio_apply_ops", {"path": os.path.abspath(args.file), "base_rev": rev, "ops": [op]}, args.agent)
    text = res.get("text") or res.get("error") or ""
    sys.stdout.reconfigure(encoding="utf-8")
    print(text)
    if not res.get("ok"):
        sys.exit(3 if '"conflict":true' in text.replace(" ", "") else 1)


if __name__ == "__main__":
    main()
