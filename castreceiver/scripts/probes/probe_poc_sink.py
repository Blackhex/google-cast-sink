"""End-to-end probe of the running PoC sink."""
from __future__ import annotations

import json
import socket
import ssl
import struct
import sys
import time
import urllib.request

from zeroconf import Zeroconf, ServiceBrowser


HOST = sys.argv[1] if len(sys.argv) > 1 else "192.168.50.5"
HTTP_PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 18008
TLS_PORT = int(sys.argv[3]) if len(sys.argv) > 3 else 18009


def vint(n):
    out = bytearray()
    while True:
        b = n & 0x7f
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def field(fno, wt, val):
    tag = (fno << 3) | wt
    if wt == 0:
        return vint(tag) + vint(val)
    return vint(tag) + vint(len(val)) + val


def cast_frame(src, dst, ns, payload_utf8=None, payload_bin=None):
    body = field(1, 0, 0) + field(2, 2, src.encode()) + field(3, 2, dst.encode()) + field(4, 2, ns.encode())
    if payload_bin is not None:
        body += field(5, 0, 1) + field(7, 2, payload_bin)
    else:
        body += field(5, 0, 0) + field(6, 2, (payload_utf8 or "{}").encode())
    return struct.pack(">I", len(body)) + body


def recv_frame(sock):
    hdr = b""
    while len(hdr) < 4:
        chunk = sock.recv(4 - len(hdr))
        if not chunk:
            return None
        hdr += chunk
    ln = struct.unpack(">I", hdr)[0]
    body = b""
    while len(body) < ln:
        chunk = sock.recv(ln - len(body))
        if not chunk:
            break
        body += chunk
    return body


class Listener:
    def __init__(self):
        self.hits = []

    def add_service(self, zc, t, n):
        info = zc.get_service_info(t, n, timeout=2000)
        if info and "PoC" in n:
            self.hits.append({
                "name": n,
                "port": info.port,
                "addr": socket.inet_ntoa(info.addresses[0]),
                "txt": {k.decode(): (v.decode() if v else "") for k, v in info.properties.items()},
            })

    def update_service(self, *a):
        pass

    def remove_service(self, *a):
        pass


def main():
    print(f"=== probing {HOST} (http={HTTP_PORT} tls={TLS_PORT}) ===")

    print("\n--- HTTP /setup/eureka_info ---")
    r = urllib.request.urlopen(f"http://{HOST}:{HTTP_PORT}/setup/eureka_info", timeout=3)
    data = json.loads(r.read())
    print(f"  name = {data.get('name')}")
    print(f"  ssdp_udn = {data['device_info']['ssdp_udn']}")
    print(f"  mac = {data['device_info']['mac_address']}")
    print(f"  pubkey head = {data['device_info']['public_key'][:42]}...")

    print("\n--- mDNS browse on _googlecast._tcp.local. ---")
    zc = Zeroconf(interfaces=[HOST])
    listener = Listener()
    ServiceBrowser(zc, "_googlecast._tcp.local.", listener)
    time.sleep(3)
    zc.close()
    print(f"  hits = {len(listener.hits)}")
    for h in listener.hits:
        print(f"  {h['name']}")
        print(f"    addr = {h['addr']}:{h['port']}")
        for k, v in sorted(h["txt"].items()):
            print(f"    {k}={v}")

    print("\n--- TLS + CONNECT + PING + GET_STATUS ---")
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    try:
        ctx.set_ciphers("ALL:@SECLEVEL=0")
    except Exception:
        pass
    sock = ctx.wrap_socket(socket.create_connection((HOST, TLS_PORT), timeout=5),
                           server_hostname=HOST)
    print(f"  TLS = {sock.version()} {sock.cipher()[0]}")

    sock.sendall(cast_frame("sender-0", "receiver-0",
                            "urn:x-cast:com.google.cast.tp.connection",
                            payload_utf8='{"type":"CONNECT"}'))
    body = recv_frame(sock)
    print(f"  CONNECT reply ({len(body)}b) head={body[:80].hex()}")

    sock.sendall(cast_frame("sender-0", "receiver-0",
                            "urn:x-cast:com.google.cast.tp.heartbeat",
                            payload_utf8='{"type":"PING"}'))
    body = recv_frame(sock)
    print(f"  PING reply ({len(body)}b) head={body[:80].hex()}")

    sock.sendall(cast_frame("sender-0", "receiver-0",
                            "urn:x-cast:com.google.cast.receiver",
                            payload_utf8='{"type":"GET_STATUS","requestId":1}'))
    body = recv_frame(sock)
    print(f"  GET_STATUS reply ({len(body)}b)")
    try:
        start = body.index(b"{")
        print(f"    json head = {body[start:start+220].decode('utf-8', 'replace')}")
    except ValueError:
        pass

    sock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
