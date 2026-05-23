"""mDNS probe for _googlecast._tcp.local — bound to a specific local
interface so it works on multihomed hosts. Records each response into
captures/mdns_<timestamp>.txt.
"""
from __future__ import annotations

import argparse
import datetime as dt
import pathlib
import socket
import struct
import sys
import time


MCAST_ADDR = "224.0.0.251"
MCAST_PORT = 5353


def build_query(service: str) -> bytes:
    # DNS header: id=0, flags=0, qdcount=1, ancount=0, nscount=0, arcount=0
    hdr = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0)
    name = b""
    for label in service.split("."):
        name += bytes([len(label)]) + label.encode()
    name += b"\x00"
    qclass = 1
    qtype = 12  # PTR
    return hdr + name + struct.pack(">HH", qtype, qclass)


def parse_name(data: bytes, off: int) -> tuple[str, int]:
    labels = []
    jumped = False
    saved = None
    while True:
        ln = data[off]
        if ln == 0:
            off += 1
            break
        if ln & 0xC0 == 0xC0:
            ptr = ((ln & 0x3F) << 8) | data[off + 1]
            if not jumped:
                saved = off + 2
            off = ptr
            jumped = True
            continue
        off += 1
        labels.append(data[off:off + ln].decode("ascii", "replace"))
        off += ln
    if jumped and saved is not None:
        off = saved
    return ".".join(labels), off


def parse_records(data: bytes, off: int, n: int) -> list[dict]:
    out = []
    for _ in range(n):
        name, off = parse_name(data, off)
        rtype, rclass, ttl, rdlen = struct.unpack_from(">HHIH", data, off)
        off += 10
        rdata = data[off:off + rdlen]
        rec = {"name": name, "type": rtype, "ttl": ttl}
        if rtype == 12:  # PTR
            rec["target"], _ = parse_name(data, off)
        elif rtype == 33:  # SRV
            prio, weight, port = struct.unpack_from(">HHH", rdata)
            tgt, _ = parse_name(data, off + 6)
            rec.update({"prio": prio, "weight": weight, "port": port, "target": tgt})
        elif rtype == 16:  # TXT
            txt = {}
            i = 0
            while i < len(rdata):
                ln = rdata[i]
                i += 1
                kv = rdata[i:i + ln].decode("utf-8", "replace")
                i += ln
                if "=" in kv:
                    k, v = kv.split("=", 1)
                    txt[k] = v
                else:
                    txt[kv] = ""
            rec["txt"] = txt
        elif rtype == 1:  # A
            rec["a"] = ".".join(str(b) for b in rdata)
        elif rtype == 28:  # AAAA
            rec["aaaa"] = ":".join(rdata[i:i + 2].hex() for i in range(0, 16, 2))
        else:
            rec["rdata"] = rdata.hex()
        out.append(rec)
        off += rdlen
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--iface", default="192.168.50.5",
                    help="local interface IP to bind to")
    ap.add_argument("--service", default="_googlecast._tcp.local")
    ap.add_argument("--wait", type=float, default=6.0)
    ap.add_argument("--out-dir", default=str(pathlib.Path(__file__).parents[1] / "captures"))
    args = ap.parse_args()

    out_dir = pathlib.Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    log_path = out_dir / f"mdns_{dt.datetime.now():%Y%m%d-%H%M%S}.txt"

    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.bind((args.iface, 0))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(args.iface))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 4)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 0)
    s.settimeout(0.5)

    q = build_query(args.service)
    s.sendto(q, (MCAST_ADDR, MCAST_PORT))
    print(f"sent query for {args.service} via {args.iface}, listening {args.wait}s")

    end = time.monotonic() + args.wait
    lines = [f"# mdns probe service={args.service} iface={args.iface} ts={dt.datetime.now().isoformat()}"]
    seen = 0
    while time.monotonic() < end:
        try:
            data, addr = s.recvfrom(65535)
        except socket.timeout:
            continue
        seen += 1
        try:
            hdr = struct.unpack_from(">HHHHHH", data)
            _id, _flags, qdc, anc, nsc, arc = hdr
            off = 12
            for _ in range(qdc):
                _, off = parse_name(data, off)
                off += 4  # type + class
            recs = parse_records(data, off, anc + nsc + arc)
        except Exception as e:
            line = f"## REPLY {seen} from {addr} parse-err: {e} raw={data.hex()[:80]}..."
            print(line); lines.append(line)
            continue
        line = f"## REPLY {seen} from {addr} an={anc} ns={nsc} ar={arc}"
        print(line); lines.append(line)
        for r in recs:
            line = "  - " + repr(r)
            print(line); lines.append(line)
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"saved {log_path} ({seen} replies)")
    return 0 if seen else 1


if __name__ == "__main__":
    sys.exit(main())
