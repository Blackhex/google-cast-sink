"""Attach Frida to com.softmedia.receiver.castapp and capture:

* cleartext CASTV2 frames (SSL_read/SSL_write)
* RSA private key DER bytes loaded into the TLS context
* cert/key loader call traces

Outputs go under castreceiver/scripts/captures/<run_id>/:
  meta.jsonl              — every status message from the hook
  ssl_<n>_<dir>.bin       — per-call cleartext payloads (binary)
  ssl_<n>_<dir>.hex.txt   — same payloads, hex+ascii for quick inspection
  evp_priv_<n>.der        — DER private key (PKCS#8 wrapped if from EVP_*)
  rsa_priv_<n>.der        — DER private key (raw RSAPrivateKey)

Usage (frida-server on device, exposed via `adb -s <serial> forward
tcp:27042 tcp:27042`):

    python run_cast_tls_sniff.py [--duration SECONDS]

The script discovers the cast app PID through frida-python's USB
device by default, falling back to TCP if --tcp is given.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import pathlib
import subprocess
import sys
import time

import frida


SCRIPT = pathlib.Path(__file__).with_name("frida") / "cast_tls_sniff.js"
CAPTURES = pathlib.Path(__file__).with_name("captures")
PACKAGE = "com.softmedia.receiver.castapp"


def hexdump(data: bytes, width: int = 16) -> str:
    out = []
    for i in range(0, len(data), width):
        chunk = data[i:i + width]
        hexpart = " ".join(f"{b:02x}" for b in chunk).ljust(width * 3)
        asciipart = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        out.append(f"{i:08x}  {hexpart}  {asciipart}")
    return "\n".join(out)


def resolve_pid(adb_serial: str | None, package: str) -> int:
    cmd = ["adb"]
    if adb_serial:
        cmd += ["-s", adb_serial]
    cmd += ["shell", "pidof", package]
    out = subprocess.check_output(cmd, text=True).strip().split()
    if not out:
        raise SystemExit(f"package {package} not running on device")
    return int(out[0])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--duration", type=int, default=180,
                    help="seconds to keep the hook live (default 180)")
    ap.add_argument("--tcp", action="store_true",
                    help="connect to frida-server via 127.0.0.1:27042 instead of USB")
    ap.add_argument("--package", default=PACKAGE)
    ap.add_argument("--pid", type=int, default=None,
                    help="override pid (skip pidof lookup)")
    ap.add_argument("--serial", default=None, help="adb -s SERIAL")
    args = ap.parse_args()

    if args.tcp:
        dev = frida.get_device_manager().add_remote_device("127.0.0.1:27042")
    else:
        dev = frida.get_usb_device(timeout=5)

    pid = args.pid if args.pid is not None else resolve_pid(args.serial, args.package)
    print(f"target {args.package} pid={pid}")

    run_id = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    out_dir = CAPTURES / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    meta_fp = (out_dir / "meta.jsonl").open("w", encoding="utf-8")

    counter = {"ssl": 0, "evp_priv": 0, "rsa_priv": 0}

    def on_message(message, data):
        if message["type"] != "send":
            print("PAYLOAD-EVT:", message)
            return
        payload = message["payload"]
        tag = payload.get("tag")
        rec = dict(payload)
        rec["_ts"] = time.time()
        if data:
            rec["_data_len"] = len(data)
        meta_fp.write(json.dumps(rec) + "\n")
        meta_fp.flush()

        if tag == "ssl_read" or tag == "ssl_write":
            counter["ssl"] += 1
            n = counter["ssl"]
            direction = tag.split("_")[1]
            (out_dir / f"ssl_{n:04d}_{direction}.bin").write_bytes(data or b"")
            (out_dir / f"ssl_{n:04d}_{direction}.hex.txt").write_text(
                hexdump(data or b""), encoding="utf-8")
            head = (data or b"")[:24]
            print(f"[{n:04d}] {direction:5s} n={payload.get('n')} head={head.hex()}")
        elif tag == "evp_priv_der":
            counter["evp_priv"] += 1
            n = counter["evp_priv"]
            (out_dir / f"evp_priv_{n:02d}.der").write_bytes(data or b"")
            print(f"  >> evp_priv #{n} len={len(data or b'')} src={payload.get('source')}")
        elif tag == "rsa_priv_der":
            counter["rsa_priv"] += 1
            n = counter["rsa_priv"]
            (out_dir / f"rsa_priv_{n:02d}.der").write_bytes(data or b"")
            print(f"  >> rsa_priv #{n} len={len(data or b'')} src={payload.get('source')}")
        elif tag in ("ready", "info", "warn", "err"):
            print(f"[{tag}] {payload.get('msg') or payload}")
        else:
            print("[unk]", payload)

    session = dev.attach(pid)
    script = session.create_script(SCRIPT.read_text(encoding="utf-8"))
    script.on("message", on_message)
    script.load()
    print(f"hook loaded; capturing for {args.duration}s -> {out_dir}")
    try:
        time.sleep(args.duration)
    except KeyboardInterrupt:
        print("interrupt -> tearing down")
    finally:
        try:
            script.unload()
        except Exception:
            pass
        try:
            session.detach()
        except Exception:
            pass
        meta_fp.close()
    print(f"done. captures in {out_dir}")
    print(f"counts: {counter}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
