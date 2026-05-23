"""Print a per-namespace summary of decoded CASTV2 frames in a capture
directory, plus a per-sender / per-destination tally, plus a chronological
list of the first few device-auth / receiver / media frames (with frame
numbers usable as doc citations)."""
from __future__ import annotations

import collections
import json
import pathlib
import struct
import sys

CAPTURE = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else None


def read_varint(b: bytes, off: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while off < len(b):
        c = b[off]
        off += 1
        val |= (c & 0x7F) << shift
        if not (c & 0x80):
            return val, off
        shift += 7
    raise ValueError("varint")


def parse_castv2(buf: bytes) -> dict:
    out = {}
    off = 0
    while off < len(buf):
        tag, off = read_varint(buf, off)
        fn = tag >> 3
        wt = tag & 7
        if wt == 0:
            v, off = read_varint(buf, off)
            out[fn] = v
        elif wt == 2:
            ln, off = read_varint(buf, off)
            data = buf[off:off + ln]
            off += ln
            try:
                out[fn] = data.decode("utf-8")
            except Exception:
                out[fn] = data
        elif wt == 5:
            out[fn] = buf[off:off + 4]
            off += 4
        elif wt == 1:
            out[fn] = buf[off:off + 8]
            off += 8
        else:
            raise ValueError(f"wt {wt}")
    return out


def main() -> int:
    assert CAPTURE, "give capture dir"
    meta = (CAPTURE / "meta.jsonl").read_text("utf-8").splitlines()
    # Reassemble SSL_read into frames (length-prefix + body pairs per handle).
    pending: dict[str, bytes] = {}
    frames: list[dict] = []
    for line in meta:
        ev = json.loads(line)
        if ev.get("tag") not in ("ssl_read", "ssl_write"):
            continue
        idx = ev["idx"]
        path = CAPTURE / f"ssl_{idx:04d}_{ev['tag'].split('_')[1]}.bin"
        if not path.exists():
            continue
        data = path.read_bytes()
        handle = f"{ev['tag']}-{ev.get('ssl', 0)}"
        if ev["tag"] == "ssl_write":
            # Writes carry the length prefix in-band.
            if len(data) < 4:
                continue
            ln = struct.unpack(">I", data[:4])[0]
            body = data[4:4 + ln]
            if len(body) != ln:
                continue
            try:
                fr = parse_castv2(body)
            except Exception:
                continue
            frames.append({"idx": idx, "dir": "out", "fr": fr})
            continue
        # ssl_read: pair length prefix with body
        if handle in pending:
            ln = struct.unpack(">I", pending[handle])[0]
            body = data
            if len(body) != ln:
                # Header may have come together with body in one read.
                if len(data) >= 4 + struct.unpack(">I", data[:4])[0]:
                    ln2 = struct.unpack(">I", data[:4])[0]
                    body = data[4:4 + ln2]
                else:
                    del pending[handle]
                    continue
            del pending[handle]
            try:
                fr = parse_castv2(body)
            except Exception:
                continue
            frames.append({"idx": idx, "dir": "in", "fr": fr})
        else:
            if len(data) == 4:
                pending[handle] = data
            elif len(data) >= 4:
                ln = struct.unpack(">I", data[:4])[0]
                body = data[4:4 + ln]
                if len(body) == ln:
                    try:
                        fr = parse_castv2(body)
                    except Exception:
                        continue
                    frames.append({"idx": idx, "dir": "in", "fr": fr})

    print(f"# capture: {CAPTURE.name}  total frames decoded: {len(frames)}")

    ns_count = collections.Counter()
    src_count = collections.Counter()
    dst_count = collections.Counter()
    type_per_ns = collections.defaultdict(collections.Counter)
    for f in frames:
        ns = f["fr"].get(4, "?")
        src = f["fr"].get(2, "?")
        dst = f["fr"].get(3, "?")
        payload = f["fr"].get(6)
        ns_count[ns] += 1
        src_count[src] += 1
        dst_count[dst] += 1
        if isinstance(payload, str) and payload.startswith("{"):
            try:
                j = json.loads(payload)
                t = j.get("type") or j.get("responseType") or "?"
                type_per_ns[ns][t] += 1
            except Exception:
                type_per_ns[ns]["<malformed>"] += 1
        else:
            type_per_ns[ns]["<binary>"] += 1

    print("\n## per-namespace tally")
    for ns, c in ns_count.most_common():
        print(f"  {c:5d}  {ns}")
        for t, n in type_per_ns[ns].most_common():
            print(f"           {n:5d}  type={t}")

    print("\n## senders")
    for s, c in src_count.most_common():
        print(f"  {c:5d}  src={s}")

    print("\n## destinations")
    for d, c in dst_count.most_common():
        print(f"  {c:5d}  dst={d}")

    print("\n## device-auth frame indices")
    for f in frames:
        if f["fr"].get(4) == "urn:x-cast:com.google.cast.tp.deviceauth":
            print(f"  idx={f['idx']:04d}  dir={f['dir']}  src={f['fr'].get(2)}  dst={f['fr'].get(3)}")

    print("\n## receiver namespace (first 20)")
    n = 0
    for f in frames:
        if f["fr"].get(4) == "urn:x-cast:com.google.cast.receiver" and n < 20:
            n += 1
            p = f["fr"].get(6, "")
            short = p[:120] if isinstance(p, str) else "<bin>"
            print(f"  idx={f['idx']:04d}  dir={f['dir']}  src={f['fr'].get(2)}  dst={f['fr'].get(3)}  {short}")

    print("\n## media namespace (all)")
    for f in frames:
        if f["fr"].get(4) == "urn:x-cast:com.google.cast.media":
            p = f["fr"].get(6, "")
            short = p[:160] if isinstance(p, str) else "<bin>"
            print(f"  idx={f['idx']:04d}  dir={f['dir']}  src={f['fr'].get(2)}  dst={f['fr'].get(3)}  {short}")

    print("\n## setup namespace (all)")
    for f in frames:
        if f["fr"].get(4, "").endswith("setup"):
            p = f["fr"].get(6, "")
            short = p[:160] if isinstance(p, str) else "<bin>"
            print(f"  idx={f['idx']:04d}  dir={f['dir']}  src={f['fr'].get(2)}  dst={f['fr'].get(3)}  {short}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
