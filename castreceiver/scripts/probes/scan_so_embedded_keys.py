"""Scan libAirReceiver.so for embedded PEM-encoded private keys / certs and
raw DER RSAPrivateKey structures. Emits hits as files under
castreceiver/cert/embedded/.
"""
from __future__ import annotations

import pathlib
import re
import struct
import sys

SO = pathlib.Path(__file__).resolve().parents[2] / "src" / "native" / "libAirReceiver.so"
OUT = pathlib.Path(__file__).resolve().parents[2] / "cert" / "embedded"


def scan_pem(data: bytes) -> list[tuple[int, str, bytes]]:
    hits = []
    for m in re.finditer(rb"-----BEGIN ([A-Z ]+?)-----.*?-----END \1-----", data, re.DOTALL):
        hits.append((m.start(), m.group(1).decode(), m.group(0)))
    return hits


def scan_der_rsa(data: bytes) -> list[tuple[int, int]]:
    # PKCS#1 RSAPrivateKey starts SEQUENCE | length | INTEGER 0 | INTEGER n | ...
    # ASN.1 SEQUENCE = 0x30, then long-form length 0x82 LL LL
    # First inner field is INTEGER 0 (version): 02 01 00
    hits = []
    for m in re.finditer(rb"\x30\x82(.{2})\x02\x01\x00\x02\x82(.{2})", data, re.DOTALL):
        outer = struct.unpack(">H", m.group(1))[0]
        total = m.start() + 4 + outer
        if 1100 < outer < 2400 and total <= len(data):
            hits.append((m.start(), 4 + outer))
    return hits


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    data = SO.read_bytes()
    print(f"file size: {len(data)}")
    pems = scan_pem(data)
    print(f"PEM blocks: {len(pems)}")
    for i, (off, label, block) in enumerate(pems, 1):
        head = block[:60].replace(b"\n", b"\\n").decode()
        print(f"  [{i}] off=0x{off:x} label={label} len={len(block)} head={head}")
        outp = OUT / f"pem_{i:02d}_{label.replace(' ', '_')}.pem"
        outp.write_bytes(block)
    der = scan_der_rsa(data)
    print(f"DER RSAPrivateKey candidates: {len(der)}")
    for i, (off, ln) in enumerate(der, 1):
        outp = OUT / f"der_{i:02d}.bin"
        outp.write_bytes(data[off:off + ln])
        print(f"  [{i}] off=0x{off:x} len={ln} saved {outp.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
