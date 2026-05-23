"""One-shot mDNS query for _googlecast._tcp.local. Lists replies seen."""
import re
import socket
import struct
import sys
import time

IFACE = sys.argv[1] if len(sys.argv) > 1 else "192.168.50.5"

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind((IFACE, 0))
s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(IFACE))
s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)


def make_query(name):
    out = b""
    for label in name.split("."):
        if label:
            out += bytes([len(label)]) + label.encode()
    out += b"\x00"
    return out


txn = struct.pack(">HHHHHH", 0x1234, 0, 1, 0, 0, 0)  # 1 question
qname = make_query("_googlecast._tcp.local")
query = txn + qname + struct.pack(">HH", 12, 1)  # PTR, IN
print(f"sending mDNS query ({len(query)}B) -> 224.0.0.251:5353 from {IFACE}")
s.sendto(query, ("224.0.0.251", 5353))

s.settimeout(3.0)
hits = 0
t0 = time.monotonic()
seen_addrs = set()
while time.monotonic() - t0 < 4.0:
    try:
        data, addr = s.recvfrom(4096)
    except socket.timeout:
        break
    if b"_googlecast" not in data:
        continue
    hits += 1
    names = set(re.findall(rb"[A-Za-z][A-Za-z0-9_\-]{2,40}", data))
    interesting = sorted({n.decode("latin1") for n in names if n != b"local" and len(n) > 3})
    seen_addrs.add(addr[0])
    print(f"  reply from {addr[0]} ({len(data)}B); names: {interesting[:12]}")
print(f"mDNS replies seen: {hits} from {len(seen_addrs)} addrs ({sorted(seen_addrs)})")
