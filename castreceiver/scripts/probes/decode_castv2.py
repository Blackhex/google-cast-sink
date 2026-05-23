"""Decode CASTV2 frames captured by run_cast_tls_sniff.py.

Each frame on the wire is `uint32be length | <CastMessage protobuf>`.
The Frida hook delivers SSL_read/SSL_write payloads. For SSL_write we
get the entire frame including the 4-byte length prefix; for SSL_read
the device performs two reads (4-byte length, then body) so we get the
prefix and body in separate files.

This script walks one capture directory and prints decoded frames.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import struct
import sys


# Minimal protobuf wire-format reader for CastMessage:
#   1 protocol_version varint
#   2 source_id        string
#   3 destination_id   string
#   4 namespace        string
#   5 payload_type     varint (0=STRING, 1=BINARY)
#   6 payload_utf8     string
#   7 payload_binary   bytes
FIELDS = {
    1: ("protocol_version", "varint"),
    2: ("source_id", "string"),
    3: ("destination_id", "string"),
    4: ("namespace", "string"),
    5: ("payload_type", "varint"),
    6: ("payload_utf8", "string"),
    7: ("payload_binary", "bytes"),
}


def read_varint(buf: bytes, off: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[off]
        off += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, off
        shift += 7


def parse(buf: bytes) -> dict:
    off = 0
    out: dict = {}
    while off < len(buf):
        tag, off = read_varint(buf, off)
        field_no = tag >> 3
        wire = tag & 7
        name, expected = FIELDS.get(field_no, (f"field_{field_no}", "skip"))
        if wire == 0:
            v, off = read_varint(buf, off)
            out[name] = v
        elif wire == 2:
            ln, off = read_varint(buf, off)
            chunk = buf[off:off + ln]
            off += ln
            if expected == "string":
                try:
                    out[name] = chunk.decode("utf-8")
                except UnicodeDecodeError:
                    out[name] = chunk.hex()
            else:
                out[name] = chunk
        else:
            raise ValueError(f"unsupported wire={wire} at {off}")
    return out


def strip_prefix(buf: bytes) -> bytes:
    if len(buf) >= 4:
        n = struct.unpack(">I", buf[:4])[0]
        if n == len(buf) - 4:
            return buf[4:]
    return buf


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("capture_dir")
    ap.add_argument("--limit", type=int, default=200)
    args = ap.parse_args()

    cap = pathlib.Path(args.capture_dir)
    meta = [json.loads(line) for line in (cap / "meta.jsonl").read_text(encoding="utf-8").splitlines()]
    ssl_events = [m for m in meta if m["tag"] in ("ssl_read", "ssl_write")]
    print(f"meta records: {len(meta)}, ssl events: {len(ssl_events)}")

    # Pair consecutive 4-byte reads with the subsequent body read on same ssl handle.
    pending = {}
    paired = []
    by_n = sorted(ssl_events, key=lambda m: m["_ts"])
    for idx, ev in enumerate(by_n, 1):
        bin_path = cap / f"ssl_{idx:04d}_{ev['tag'].split('_')[1]}.bin"
        data = bin_path.read_bytes()
        if ev["tag"] == "ssl_write":
            paired.append(("send", strip_prefix(data)))
            continue
        ssl = ev["ssl"]
        if len(data) == 4 and ssl not in pending:
            pending[ssl] = data
            continue
        if ssl in pending:
            pending.pop(ssl)
        paired.append(("recv", data))

    print(f"paired frames: {len(paired)}")
    for direction, body in paired[: args.limit]:
        try:
            msg = parse(body)
        except Exception as e:
            print(f"{direction:4s} PARSE-ERR len={len(body)}: {e} head={body[:16].hex()}")
            continue
        ns = msg.get("namespace", "")
        src = msg.get("source_id", "")
        dst = msg.get("destination_id", "")
        payload = msg.get("payload_utf8")
        if isinstance(payload, bytes):
            payload = payload.hex()
        print(f"{direction:4s} {src:10s} -> {dst:10s} ns={ns}")
        if payload:
            head = payload if len(payload) < 240 else payload[:240] + "..."
            print(f"     payload: {head}")
        elif "payload_binary" in msg:
            pb = msg["payload_binary"]
            print(f"     payload_binary({len(pb)}) hex_head={pb[:32].hex()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
