"""Decode CASTV2 tp.deviceauth messages.

DeviceAuthMessage proto (standard Google Cast receiver):
  1 AuthChallenge challenge
  2 AuthResponse  response
  3 AuthError     error

AuthChallenge:
  1 signature_algorithm (varint, 1=RSASSA_PKCS1v15, 2=RSASSA_PSS)
  2 sender_nonce (bytes)
  3 hash_algorithm (varint, 0=SHA1, 1=SHA256)

AuthResponse:
  1 signature (bytes)
  2 client_auth_certificate (bytes, DER X509)
  3 intermediate_certificate (bytes, DER X509, repeated)
  4 signature_algorithm (varint)
  5 sender_nonce (bytes)
  6 hash_algorithm (varint)
  7 crl (bytes)

Walks a capture directory, finds CastMessages on the
tp.deviceauth namespace, and pretty-prints the decoded contents
plus saves DER cert chain to castreceiver/cert/devauth_<n>_<role>.der.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import struct
import sys

CERT_DIR = pathlib.Path(__file__).resolve().parents[2] / "cert"


def read_varint(buf, off):
    val = 0
    shift = 0
    while True:
        b = buf[off]; off += 1
        val |= (b & 0x7F) << shift
        if not b & 0x80:
            return val, off
        shift += 7


def parse_message(buf, schema):
    off = 0
    out: dict = {}
    while off < len(buf):
        tag, off = read_varint(buf, off)
        fno = tag >> 3
        wire = tag & 7
        name, typ = schema.get(fno, (f"f{fno}", "skip"))
        if wire == 0:
            v, off = read_varint(buf, off)
            out.setdefault(name, []).append(v) if typ == "repeated_varint" else out.__setitem__(name, v)
        elif wire == 2:
            ln, off = read_varint(buf, off)
            chunk = buf[off:off + ln]; off += ln
            if typ == "repeated_bytes":
                out.setdefault(name, []).append(chunk)
            elif typ == "string":
                out[name] = chunk.decode("utf-8", "replace")
            elif typ == "message":
                out[name] = chunk  # parse upstream
            else:
                out[name] = chunk
        else:
            raise ValueError(f"unsupported wire={wire} at {off}")
    return out


CAST_MSG_SCHEMA = {
    1: ("protocol_version", "varint"),
    2: ("source_id", "string"),
    3: ("destination_id", "string"),
    4: ("namespace", "string"),
    5: ("payload_type", "varint"),
    6: ("payload_utf8", "string"),
    7: ("payload_binary", "bytes"),
}
DEVAUTH_SCHEMA = {1: ("challenge", "message"), 2: ("response", "message"), 3: ("error", "message")}
CHAL_SCHEMA = {1: ("signature_algorithm", "varint"), 2: ("sender_nonce", "bytes"), 3: ("hash_algorithm", "varint")}
RESP_SCHEMA = {1: ("signature", "bytes"), 2: ("client_auth_certificate", "bytes"),
               3: ("intermediate_certificate", "repeated_bytes"), 4: ("signature_algorithm", "varint"),
               5: ("sender_nonce", "bytes"), 6: ("hash_algorithm", "varint"), 7: ("crl", "bytes")}


def strip_prefix(buf):
    if len(buf) >= 4:
        n = struct.unpack(">I", buf[:4])[0]
        if n == len(buf) - 4:
            return buf[4:]
    return buf


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("capture_dir")
    args = ap.parse_args()
    cap = pathlib.Path(args.capture_dir)
    CERT_DIR.mkdir(parents=True, exist_ok=True)
    meta = [json.loads(line) for line in (cap / "meta.jsonl").read_text(encoding="utf-8").splitlines()]
    ssl_events = [m for m in meta if m["tag"] in ("ssl_read", "ssl_write")]

    # Reassemble frames the way decode_castv2.py does
    pending = {}
    paired = []
    for idx, ev in enumerate(ssl_events, 1):
        bin_path = cap / f"ssl_{idx:04d}_{ev['tag'].split('_')[1]}.bin"
        data = bin_path.read_bytes()
        if ev["tag"] == "ssl_write":
            paired.append(("send", strip_prefix(data))); continue
        ssl = ev["ssl"]
        if len(data) == 4 and ssl not in pending:
            pending[ssl] = data; continue
        if ssl in pending:
            pending.pop(ssl)
        paired.append(("recv", data))

    saved = 0
    for i, (direction, body) in enumerate(paired):
        try:
            msg = parse_message(body, CAST_MSG_SCHEMA)
        except Exception:
            continue
        if msg.get("namespace") != "urn:x-cast:com.google.cast.tp.deviceauth":
            continue
        pb = msg.get("payload_binary")
        if not isinstance(pb, (bytes, bytearray)):
            continue
        dam = parse_message(pb, DEVAUTH_SCHEMA)
        print(f"\n=== frame #{i+1} {direction} {msg['source_id']} -> {msg['destination_id']} ===")
        if "challenge" in dam:
            chal = parse_message(dam["challenge"], CHAL_SCHEMA)
            sig_alg = chal.get("signature_algorithm", 1)
            hash_alg = chal.get("hash_algorithm", 0)
            nonce = chal.get("sender_nonce", b"")
            print(f"  CHALLENGE sig_alg={sig_alg} hash_alg={hash_alg} nonce({len(nonce)})={nonce.hex()}")
        if "response" in dam:
            rsp = parse_message(dam["response"], RESP_SCHEMA)
            sig = rsp.get("signature", b"")
            leaf = rsp.get("client_auth_certificate", b"")
            interm = rsp.get("intermediate_certificate", [])
            sig_alg = rsp.get("signature_algorithm", 1)
            hash_alg = rsp.get("hash_algorithm", 0)
            nonce = rsp.get("sender_nonce", b"")
            print(f"  RESPONSE  sig_alg={sig_alg} hash_alg={hash_alg} sig_len={len(sig)} leaf_len={len(leaf)} "
                  f"intermediates={len(interm)} sender_nonce={nonce.hex() if nonce else '(none)'}")
            if leaf and saved < 4:
                # Parse with cryptography to label
                from cryptography import x509
                try:
                    c = x509.load_der_x509_certificate(leaf)
                    cn = next((a.value for a in c.subject if a.oid._name == "commonName"), "noCN").replace(" ", "_")
                    pem = c.public_bytes(__import__("cryptography").hazmat.primitives.serialization.Encoding.PEM)
                    pleaf = CERT_DIR / f"devauth_leaf_{cn}.pem"
                    pleaf.write_bytes(pem)
                    print(f"    leaf  subject = {c.subject.rfc4514_string()}")
                    print(f"    leaf  issuer  = {c.issuer.rfc4514_string()}")
                    print(f"    leaf  pubkey  = {c.public_key().__class__.__name__} {getattr(c.public_key(),'key_size','?')}b")
                    print(f"    leaf  saved -> {pleaf}")
                    pub_n = c.public_key().public_numbers().n
                    print(f"    leaf  n head = {hex(pub_n)[2:18]}")
                    for j, inter in enumerate(interm, 1):
                        ic = x509.load_der_x509_certificate(inter)
                        icn = next((a.value for a in ic.subject if a.oid._name == "commonName"), "noCN").replace(" ", "_")
                        ipem = ic.public_bytes(__import__("cryptography").hazmat.primitives.serialization.Encoding.PEM)
                        pinter = CERT_DIR / f"devauth_intermediate_{j:02d}_{icn}.pem"
                        pinter.write_bytes(ipem)
                        print(f"    int{j} subject = {ic.subject.rfc4514_string()}")
                        print(f"    int{j} issuer  = {ic.issuer.rfc4514_string()}")
                        print(f"    int{j} saved   -> {pinter}")
                except Exception as e:
                    print(f"    cert parse err: {e}")
                saved += 1
        if "error" in dam:
            err = parse_message(dam["error"], {1: ("error_type", "varint")})
            print(f"  ERROR     type={err.get('error_type')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
