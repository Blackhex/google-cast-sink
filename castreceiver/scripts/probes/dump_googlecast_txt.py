"""Resolve a specific _googlecast._tcp.local instance and dump its TXT + SRV +
HTTP /setup/eureka_info response. Use for side-by-side comparison."""
import json
import socket
import sys
import urllib.request

from zeroconf import ServiceBrowser, Zeroconf

WANT = sys.argv[1] if len(sys.argv) > 1 else None  # substring filter


class Listener:
    def __init__(self):
        self.results = []

    def add_service(self, zc, type_, name):
        info = zc.get_service_info(type_, name, timeout=3000)
        if not info:
            return
        if WANT and WANT.lower() not in name.lower():
            return
        txt = {
            (k.decode() if isinstance(k, bytes) else k): (
                v.decode("latin1") if isinstance(v, (bytes, bytearray)) else v
            )
            for k, v in (info.properties or {}).items()
        }
        addr = (
            socket.inet_ntoa(info.addresses[0])
            if info.addresses
            else "?"
        )
        self.results.append(
            {
                "name": name,
                "server": info.server,
                "address": addr,
                "port": info.port,
                "txt": txt,
            }
        )

    def update_service(self, *a, **k):
        pass

    def remove_service(self, *a, **k):
        pass


zc = Zeroconf()
listener = Listener()
ServiceBrowser(zc, "_googlecast._tcp.local.", listener)
import time

time.sleep(4)
zc.close()

for r in listener.results:
    print("=" * 70)
    print(f"NAME: {r['name']}")
    print(f"  server  : {r['server']}")
    print(f"  address : {r['address']}:{r['port']}")
    print(f"  TXT     :")
    for k, v in sorted(r["txt"].items()):
        print(f"    {k} = {v!r}")
    # Try HTTP /setup/eureka_info on port 8008 (Chromecast convention).
    for proto, port in (("http", 8008), ("https", 8009)):
        url = f"{proto}://{r['address']}:{port}/setup/eureka_info?options=detail"
        try:
            import ssl

            ctx = ssl._create_unverified_context() if proto == "https" else None
            req = urllib.request.Request(url, headers={"User-Agent": "GoogleCast/1.0"})
            with urllib.request.urlopen(req, timeout=2.5, context=ctx) as resp:
                body = resp.read()[:1500]
                ct = resp.headers.get("Content-Type", "")
                print(f"  HTTP {url} -> {resp.status} {ct} ({len(body)}B)")
                if "json" in ct:
                    try:
                        pretty = json.dumps(json.loads(body), indent=2)[:1200]
                        print("    " + pretty.replace("\n", "\n    "))
                    except Exception:
                        print("    " + body.decode("latin1", "replace"))
                else:
                    print("    " + body[:300].decode("latin1", "replace"))
        except Exception as e:
            print(f"  HTTP {url} -> {type(e).__name__}: {e}")
print(f"\n[{len(listener.results)} device(s) matched]")
