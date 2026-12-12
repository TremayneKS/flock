"""A stand-in for the tailscale CLI, for tools/test_phone.py. Never touches the real Tailscale.

Its whole world is the JSON file FAKE_TAILSCALE_STATE names:
    backend      "Running" | "Stopped" | "NeedsLogin" | "NeedsMachineAuth"
    dns, login   this computer's MagicDNS name and the signed-in account
    tagged       a tagged device (no user login)        magicdns   MagicDNS on
    https        HTTPS certificates allowed             consent    `serve` prints an approval link and waits
    deny         `serve` changes are refused (Linux without --operator)
    funnel_on_add  Funnel is turned on for any port `serve` adds (to prove the app takes it back off)
    serve        the Serve config, the shape `tailscale serve status --json` prints
    calls        every command run, appended
`funnel` and `serve reset` always fail: the app must never run them."""
import json
import os
import sys
import time

PATH = os.environ["FAKE_TAILSCALE_STATE"]


def load():
    with open(PATH, encoding="utf-8") as f:
        return json.load(f)


def save(s):
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(s, f, indent=1)


def main(argv):
    s = load()
    s.setdefault("calls", []).append(argv)
    save(s)
    if not argv:
        return 2
    if argv[0] == "funnel" or argv[:2] == ["serve", "reset"]:
        print("fake tailscale: this command is forbidden in tests")
        return 9
    dns = s.get("dns", "pc.tail1234.ts.net")
    if argv[:2] == ["status", "--json"]:
        caps = {"https": None} if s.get("https", True) else {}
        out = {"BackendState": s.get("backend", "Running"), "AuthURL": s.get("auth_url", ""),
               "CertDomains": [dns] if s.get("https", True) else None,
               "CurrentTailnet": {"Name": "example", "MagicDNSSuffix": dns.split(".", 1)[-1],
                                  "MagicDNSEnabled": s.get("magicdns", True)},
               "Self": {"DNSName": dns + "." if s.get("magicdns", True) else "", "UserID": 7, "CapMap": caps,
                        "Tags": ["tag:server"] if s.get("tagged") else None},
               "User": {"7": {"ID": 7, "LoginName": "tagged-devices" if s.get("tagged") else s.get("login", "me@example.com")}}}
        print(json.dumps(out))
        return 0
    if argv[:3] == ["serve", "status", "--json"]:
        print(json.dumps(s.get("serve") or {}))
        return 0
    if argv[0] == "serve":
        flags = {a.split("=", 1)[0]: (a.split("=", 1)[1] if "=" in a else True) for a in argv[1:] if a.startswith("--")}
        rest = [a for a in argv[1:] if not a.startswith("--")]
        port = str(flags.get("--https", "443"))
        path = flags.get("--set-path", "/")
        if s.get("deny"):
            print("Access denied: serve config denied\nUse 'sudo tailscale serve' or 'sudo tailscale set --operator=$USER'")
            return 1
        if not s.get("https", True) and rest != ["off"]:
            if s.get("consent"):
                print("Serve is not enabled on your tailnet.\nTo enable, visit:\n\n    https://login.tailscale.com/f/serve?node=nFAKE\n",
                      flush=True)
                time.sleep(60)
                return 1
            print("error: HTTPS is not enabled for your tailnet")
            return 1
        sc = s.setdefault("serve", {})
        hp = f"{dns}:{port}"
        if rest == ["off"]:
            web = (sc.get("Web") or {}).get(hp)
            if not web or path not in (web.get("Handlers") or {}):
                print("error: handler does not exist")
                return 1
            del web["Handlers"][path]
            if not web["Handlers"]:
                del sc["Web"][hp]
                (sc.get("TCP") or {}).pop(port, None)
                (sc.get("AllowFunnel") or {}).pop(hp, None)
            save(s)
            return 0
        tcp = (sc.get("TCP") or {}).get(port)
        if tcp and not tcp.get("HTTPS"):
            print(f"error: port {port} is already serving TCP")
            return 1
        sc.setdefault("TCP", {})[port] = {"HTTPS": True}
        sc.setdefault("Web", {}).setdefault(hp, {"Handlers": {}})["Handlers"][path] = {"Proxy": rest[0]}
        if s.get("funnel_on_add"):
            sc.setdefault("AllowFunnel", {})[hp] = True
        save(s)
        print(f"Available within your tailnet:\n\nhttps://{dns}{'' if port == '443' else ':' + port}/\n|-- proxy {rest[0]}")
        return 0
    print("fake tailscale: unknown command " + " ".join(argv))
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
