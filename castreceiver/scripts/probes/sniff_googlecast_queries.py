"""Sniff mDNS PTR queries for _googlecast._tcp.local. and its subtypes.

Listens on UDP 5353 multicast (224.0.0.251) and dumps every PTR question
whose qname mentions _googlecast._tcp. Useful for figuring out which
Cast app-id subtypes a sender (YouTube, PodcastAddict, Google Home,
etc.) actually queries — without that PTR being advertised, the device
is silently filtered out of that app's Cast picker.

Usage:
    python sniff_googlecast_queries.py [--iface 192.168.50.5] [--seconds 60]

Output rows look like:
    [12:15:33.412] 192.168.50.125:5353  Q  _CC1AD845._sub._googlecast._tcp.local. PTR

No write to the network: pure read-only socket join on the mDNS group.
"""
from __future__ import annotations
import argparse, socket, struct, sys, time

MCAST = "224.0.0.251"
PORT = 5353


def _parse_name(buf: bytes, off: int) -> tuple[str, int]:
    parts: list[str] = []
    jumped = False
    end_off = off
    safety = 0
    while True:
        safety += 1
        if safety > 256:
            raise ValueError("name decompression loop")
        if off >= len(buf):
            raise ValueError("name overrun")
        length = buf[off]
        if length == 0:
            off += 1
            if not jumped:
                end_off = off
            break
        if length & 0xC0 == 0xC0:
            ptr = ((length & 0x3F) << 8) | buf[off + 1]
            if not jumped:
                end_off = off + 2
            off = ptr
            jumped = True
            continue
        off += 1
        parts.append(buf[off:off + length].decode("ascii", "replace"))
        off += length
    return ".".join(parts) + ".", end_off


def parse_questions(pkt: bytes) -> list[tuple[str, int]]:
    if len(pkt) < 12:
        return []
    qd = struct.unpack_from("!H", pkt, 4)[0]
    out: list[tuple[str, int]] = []
    off = 12
    for _ in range(qd):
        try:
            name, off = _parse_name(pkt, off)
            qtype, _qclass = struct.unpack_from("!HH", pkt, off)
            off += 4
            out.append((name, qtype))
        except Exception:
            break
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iface", default="0.0.0.0",
                    help="local interface IP to bind multicast join (default 0.0.0.0)")
    ap.add_argument("--seconds", type=int, default=120)
    args = ap.parse_args()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    except (AttributeError, OSError):
        pass
    sock.bind(("", PORT))
    mreq = struct.pack("=4s4s", socket.inet_aton(MCAST), socket.inet_aton(args.iface))
    sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
    sock.settimeout(1.0)

    print(f"[sniff] listening on {args.iface}:{PORT} for {args.seconds}s; "
          f"showing PTR questions touching _googlecast._tcp.local.")
    seen: dict[tuple[str, str], int] = {}
    deadline = time.time() + args.seconds
    while time.time() < deadline:
        try:
            pkt, peer = sock.recvfrom(65535)
        except socket.timeout:
            continue
        flags = struct.unpack_from("!H", pkt, 2)[0] if len(pkt) >= 4 else 0
        is_query = (flags & 0x8000) == 0
        if not is_query:
            continue
        for name, qtype in parse_questions(pkt):
            if "_googlecast._tcp" not in name:
                continue
            qname_kind = {12: "PTR", 33: "SRV", 16: "TXT", 1: "A", 255: "ANY"}.get(qtype, str(qtype))
            ts = time.strftime("%H:%M:%S")
            key = (peer[0], name)
            seen[key] = seen.get(key, 0) + 1
            print(f"[{ts}] {peer[0]:>15}:{peer[1]:<5}  Q  {name}  {qname_kind}  (#{seen[key]})")

    print("\n[sniff] summary by (sender IP, qname):")
    for (ip, name), count in sorted(seen.items()):
        print(f"  {ip:>15}  x{count:<4}  {name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
