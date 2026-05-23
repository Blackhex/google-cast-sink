"""Connect to the receiver's TLS control port and dump the full server
certificate chain (no verification). Saves each cert as PEM under
castreceiver/cert/server_chain_<n>_<cn>.pem.
"""
from __future__ import annotations

import argparse
import pathlib
import re
import socket
import ssl
import sys


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="192.168.50.132")
    ap.add_argument("--port", type=int, default=8010)
    ap.add_argument("--out-dir", default=str(pathlib.Path(__file__).parents[2] / "cert"))
    args = ap.parse_args()

    out = pathlib.Path(args.out_dir)
    out.mkdir(parents=True, exist_ok=True)

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    ctx.set_ciphers("ALL:@SECLEVEL=0")

    raw = socket.create_connection((args.host, args.port), timeout=5)
    s = ctx.wrap_socket(raw, server_hostname=args.host, do_handshake_on_connect=True)
    chain = s.get_verified_chain() if hasattr(s, "get_verified_chain") else None
    if not chain:
        chain = s.get_unverified_chain() if hasattr(s, "get_unverified_chain") else None
    print("negotiated:", s.version(), s.cipher())
    if not chain:
        peer = s.getpeercert(binary_form=True)
        if peer:
            chain = [type("F", (), {"public_bytes": staticmethod(lambda fmt: ssl.DER_cert_to_PEM_cert(peer).encode())})]
        else:
            raise SystemExit("no peer cert obtainable")

    from cryptography import x509
    written = []
    for i, c in enumerate(chain, 1):
        if hasattr(c, "public_bytes"):
            der = c.public_bytes(ssl.Purpose.SERVER_AUTH) if False else None
        # SSLSocket.get_verified_chain returns ssl._sslobj; call .public_bytes(ssl.Encoding.PEM)
        # Newer cpython returns ssl.Certificate objects
        try:
            pem = c.public_bytes(ssl.Encoding.PEM)  # type: ignore[attr-defined]
        except Exception:
            der = bytes(c)
            pem = ssl.DER_cert_to_PEM_cert(der).encode()
        cert = x509.load_pem_x509_certificate(pem)
        cn_parts = [a.value for a in cert.subject if a.oid._name == "commonName"]
        cn = (cn_parts[0] if cn_parts else "noCN").replace(" ", "_")
        cn = re.sub(r"[^A-Za-z0-9_\-\.]", "", cn)[:60]
        path = out / f"server_chain_{i:02d}_{cn}.pem"
        path.write_bytes(pem)
        print(f"  [{i}] subject={cert.subject.rfc4514_string()}")
        print(f"      issuer ={cert.issuer.rfc4514_string()}")
        print(f"      saved {path}")
        written.append(path)
    s.close()
    return 0 if written else 1


if __name__ == "__main__":
    sys.exit(main())
