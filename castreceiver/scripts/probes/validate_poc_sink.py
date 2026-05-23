"""End-to-end PoC validation: CONNECT, device-auth, LAUNCH, LOAD,
   timeline tick, PAUSE, PLAY, SEEK, STOP."""
from __future__ import annotations

import argparse
import hashlib
import json
import socket
import ssl
import struct
import subprocess
import sys
import time
import threading
import urllib.request
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding


# ---------- protobuf walker ----------

def _vint(n):
    out = bytearray()
    while True:
        b = n & 0x7f
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_vint(buf, off):
    v = 0; s = 0
    while True:
        b = buf[off]; off += 1
        v |= (b & 0x7F) << s
        if not (b & 0x80):
            return v, off
        s += 7


def _field(fno, wt, val):
    tag = (fno << 3) | wt
    if wt == 0:
        return _vint(tag) + _vint(val)
    return _vint(tag) + _vint(len(val)) + val


def _parse_pb(buf):
    """Walk all fields; return dict[int -> list[(wt, value)]]."""
    out = {}
    off = 0
    while off < len(buf):
        tag, off = _read_vint(buf, off)
        fno = tag >> 3; wt = tag & 0x7
        if wt == 0:
            val, off = _read_vint(buf, off)
        elif wt == 2:
            ln, off = _read_vint(buf, off)
            val = bytes(buf[off:off + ln]); off += ln
        elif wt == 5:
            val = bytes(buf[off:off + 4]); off += 4
        elif wt == 1:
            val = bytes(buf[off:off + 8]); off += 8
        else:
            raise ValueError(f"wt={wt}")
        out.setdefault(fno, []).append((wt, val))
    return out


def cast_frame(src, dst, ns, payload_utf8=None, payload_bin=None):
    body  = _field(1, 0, 0)
    body += _field(2, 2, src.encode())
    body += _field(3, 2, dst.encode())
    body += _field(4, 2, ns.encode())
    if payload_bin is not None:
        body += _field(5, 0, 1) + _field(7, 2, payload_bin)
    else:
        body += _field(5, 0, 0) + _field(6, 2, (payload_utf8 or "{}").encode())
    return struct.pack(">I", len(body)) + body


def parse_cast_frame(buf):
    pb = _parse_pb(buf)
    src = pb[2][0][1].decode()
    dst = pb[3][0][1].decode()
    ns  = pb[4][0][1].decode()
    pt  = pb[5][0][1] if 5 in pb else 0
    if pt == 1 and 7 in pb:
        return {"src": src, "dst": dst, "ns": ns, "bin": pb[7][0][1]}
    txt = pb[6][0][1].decode() if 6 in pb else ""
    return {"src": src, "dst": dst, "ns": ns, "txt": txt}


# ---------- framed socket I/O with shared receive queue ----------

class FramedClient:
    def __init__(self, sock):
        self.sock = sock
        self.lock = threading.Lock()
        self.frames = []
        self.cond = threading.Condition()
        self.alive = True
        self.reader = threading.Thread(target=self._read_loop, daemon=True)
        self.reader.start()

    def _read_loop(self):
        buf = b""
        try:
            while self.alive:
                while len(buf) < 4:
                    chunk = self.sock.recv(4096)
                    if not chunk:
                        return
                    buf += chunk
                (ln,) = struct.unpack(">I", buf[:4])
                while len(buf) < 4 + ln:
                    chunk = self.sock.recv(4096)
                    if not chunk:
                        return
                    buf += chunk
                frame = parse_cast_frame(buf[4:4 + ln])
                buf = buf[4 + ln:]
                with self.cond:
                    self.frames.append((time.monotonic(), frame))
                    self.cond.notify_all()
        except Exception:
            pass
        finally:
            self.alive = False

    def send(self, src, dst, ns, payload_utf8=None, payload_bin=None):
        with self.lock:
            self.sock.sendall(cast_frame(src, dst, ns, payload_utf8, payload_bin))

    def wait_for(self, predicate, timeout=5.0, label=""):
        deadline = time.monotonic() + timeout
        with self.cond:
            cursor = 0
            while True:
                while cursor < len(self.frames):
                    ts, fr = self.frames[cursor]; cursor += 1
                    if predicate(fr):
                        return fr
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"wait_for({label}) timed out after {timeout}s")
                self.cond.wait(timeout=remaining)

    def collect(self, predicate, duration):
        deadline = time.monotonic() + duration
        hits = []
        with self.cond:
            cursor = len(self.frames)
            while time.monotonic() < deadline:
                while cursor < len(self.frames):
                    ts, fr = self.frames[cursor]; cursor += 1
                    if predicate(fr):
                        hits.append((ts, fr))
                self.cond.wait(timeout=max(0.05, deadline - time.monotonic()))
        return hits

    def close(self):
        self.alive = False
        try:
            self.sock.close()
        except Exception:
            pass


# ---------- validation steps ----------

class Validator:
    def __init__(self, host, tls_port, http_port, cert_dir):
        self.host = host
        self.tls_port = tls_port
        self.http_port = http_port
        self.cert_dir = Path(cert_dir)
        self.results = []
        self.sender_id = "sender-validator-0"
        self.recv_id = "receiver-0"

    def check(self, name, cond, detail=""):
        verdict = "PASS" if cond else "FAIL"
        self.results.append((verdict, name, detail))
        prefix = "[OK]  " if cond else "[FAIL]"
        print(f"  {prefix} {name}" + (f" — {detail}" if detail else ""))
        return cond

    # ---- HTTP ----
    def step_http(self):
        print("\n[step] HTTP /setup/eureka_info")
        r = urllib.request.urlopen(f"http://{self.host}:{self.http_port}/setup/eureka_info", timeout=3)
        data = json.loads(r.read())
        self.check("HTTP eureka_info returns name", "name" in data, data.get("name"))
        self.check("HTTP eureka_info has ssdp_udn (flat)", bool(data.get("ssdp_udn")))
        self.check("HTTP eureka_info has setup_state=60 (flat)",
                   data.get("setup_state") == 60, data.get("setup_state"))
        self.check("HTTP eureka_info has public_key (flat raw RSA b64)",
                   bool(data.get("public_key"))
                   and not data["public_key"].startswith("-----BEGIN"))

    # ---- TLS + CONNECT ----
    def open_tls(self):
        print("\n[step] TLS handshake")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        try:
            ctx.set_ciphers("ALL:@SECLEVEL=0")
        except Exception:
            pass
        raw = socket.create_connection((self.host, self.tls_port), timeout=5)
        sock = ctx.wrap_socket(raw, server_hostname=self.host)
        der = sock.getpeercert(binary_form=True)
        self.check("TLS handshake succeeded", sock.version() in ("TLSv1.2", "TLSv1.3"),
                   f"{sock.version()} {sock.cipher()[0]}")
        self.tls_cert_der = der
        return FramedClient(sock)

    def step_connect(self, fc):
        print("\n[step] tp.connection CONNECT")
        fc.send(self.sender_id, self.recv_id,
                "urn:x-cast:com.google.cast.tp.connection",
                payload_utf8='{"type":"CONNECT"}')
        # The sink replies with a connection echo on tp.connection
        fr = fc.wait_for(lambda f: f.get("ns") == "urn:x-cast:com.google.cast.tp.connection",
                         timeout=3, label="CONNECT reply")
        self.check("CONNECT reply received", "txt" in fr, fr.get("txt", "")[:40])

    def step_ping(self, fc):
        print("\n[step] tp.heartbeat PING")
        fc.send(self.sender_id, self.recv_id,
                "urn:x-cast:com.google.cast.tp.heartbeat",
                payload_utf8='{"type":"PING"}')
        fr = fc.wait_for(lambda f: f.get("ns") == "urn:x-cast:com.google.cast.tp.heartbeat",
                         timeout=3, label="PONG")
        try:
            payload = json.loads(fr.get("txt", "{}"))
            self.check("PING gets PONG", payload.get("type") == "PONG", payload.get("type"))
        except json.JSONDecodeError:
            self.check("PING gets PONG", False, "non-JSON reply")

    # ---- device-auth ----
    def step_devauth(self, fc):
        print("\n[step] tp.deviceauth challenge/response")
        nonce = b"validator-nonce--12345678901234567890"[:32]
        # CHALLENGE = {1: signature_algorithm=1, 2: sender_nonce, 3: hash_algorithm=1}
        chal_body = _field(1, 0, 1) + _field(2, 2, nonce) + _field(3, 0, 1)
        # DeviceAuthMessage = {1: challenge=...}
        dam = _field(1, 2, chal_body)
        fc.send(self.sender_id, self.recv_id,
                "urn:x-cast:com.google.cast.tp.deviceauth",
                payload_bin=dam)
        fr = fc.wait_for(lambda f: f.get("ns") == "urn:x-cast:com.google.cast.tp.deviceauth" and "bin" in f,
                         timeout=5, label="devauth RESPONSE")
        pb = _parse_pb(fr["bin"])
        self.check("devauth RESPONSE returned (DAM field 2)", 2 in pb)
        if 2 not in pb:
            return
        resp_pb = _parse_pb(pb[2][0][1])
        self.check("RESPONSE has signature (f1)", 1 in resp_pb,
                   f"{len(resp_pb[1][0][1])} bytes" if 1 in resp_pb else "missing")
        self.check("RESPONSE has client_auth_certificate (f2)", 2 in resp_pb,
                   f"{len(resp_pb[2][0][1])} bytes" if 2 in resp_pb else "missing")
        if 1 not in resp_pb or 2 not in resp_pb:
            return
        signature = resp_pb[1][0][1]
        leaf_der  = resp_pb[2][0][1]
        leaf_cert = x509.load_der_x509_certificate(leaf_der)
        print(f"        leaf subject: {leaf_cert.subject.rfc4514_string()}")
        # Verify signature: SHA256(tls_server_cert_der) || sender_nonce, PKCS1v15+SHA256
        sig_input = hashlib.sha256(self.tls_cert_der).digest() + nonce
        try:
            leaf_cert.public_key().verify(
                signature, sig_input, padding.PKCS1v15(), hashes.SHA256())
            self.check("device-auth signature verifies against leaf pubkey", True)
        except Exception as e:
            self.check("device-auth signature verifies against leaf pubkey", False, str(e))

    # ---- receiver namespace ----
    def step_launch(self, fc):
        print("\n[step] receiver LAUNCH")
        fc.send(self.sender_id, self.recv_id,
                "urn:x-cast:com.google.cast.receiver",
                payload_utf8=json.dumps({"type": "LAUNCH", "requestId": 100, "appId": "CC1AD845"}))
        fr = fc.wait_for(lambda f: f.get("ns") == "urn:x-cast:com.google.cast.receiver"
                         and json.loads(f.get("txt", "{}")).get("type") == "RECEIVER_STATUS",
                         timeout=5, label="LAUNCH RECEIVER_STATUS")
        st = json.loads(fr["txt"])["status"]
        apps = st.get("applications", [])
        self.check("LAUNCH produced 1 application", len(apps) == 1, f"{len(apps)} apps")
        if not apps:
            return None, None
        app = apps[0]
        self.check("App appId == CC1AD845", app.get("appId") == "CC1AD845", app.get("appId"))
        self.check("App has sessionId", bool(app.get("sessionId")))
        self.check("App has transportId", bool(app.get("transportId")))
        ns_names = [n["name"] for n in app.get("namespaces", [])]
        self.check("App advertises media namespace",
                   "urn:x-cast:com.google.cast.media" in ns_names, ", ".join(ns_names))
        return app["sessionId"], app["transportId"]

    # ---- media namespace ----
    def step_load(self, fc, transport_id):
        print("\n[step] tp.connection CONNECT to app transport")
        fc.send(self.sender_id, transport_id,
                "urn:x-cast:com.google.cast.tp.connection",
                payload_utf8='{"type":"CONNECT"}')
        # No mandatory reply

        print("\n[step] media LOAD")
        load = {
            "type": "LOAD", "requestId": 200,
            "media": {
                "contentId": "http://example.invalid/test.mp4",
                "contentType": "video/mp4",
                "streamType": "BUFFERED",
            },
            "autoplay": True, "currentTime": 0.0,
        }
        fc.send(self.sender_id, transport_id,
                "urn:x-cast:com.google.cast.media",
                payload_utf8=json.dumps(load))
        fr = fc.wait_for(lambda f: f.get("ns") == "urn:x-cast:com.google.cast.media"
                         and json.loads(f.get("txt", "{}")).get("type") == "MEDIA_STATUS",
                         timeout=5, label="LOAD MEDIA_STATUS")
        status = json.loads(fr["txt"])["status"][0]
        self.check("LOAD -> playerState PLAYING",
                   status.get("playerState") == "PLAYING", status.get("playerState"))
        self.check("LOAD -> media.contentId echoed",
                   status.get("media", {}).get("contentId") == "http://example.invalid/test.mp4")
        return status.get("mediaSessionId", 1)

    def step_timeline(self, fc):
        print("\n[step] timeline broadcast (~3s)")
        hits = fc.collect(
            lambda f: f.get("ns") == "urn:x-cast:com.google.cast.media"
            and json.loads(f.get("txt", "{}")).get("type") == "MEDIA_STATUS",
            duration=3.5)
        times = [json.loads(fr["txt"])["status"][0]["currentTime"] for _, fr in hits]
        self.check("received >= 2 timeline MEDIA_STATUS frames", len(hits) >= 2, f"{len(hits)} frames")
        if len(times) >= 2:
            self.check("currentTime is advancing", times[-1] > times[0],
                       f"{times[0]:.2f} -> {times[-1]:.2f}")
        return times

    def step_pause(self, fc, transport_id):
        print("\n[step] media PAUSE")
        fc.send(self.sender_id, transport_id,
                "urn:x-cast:com.google.cast.media",
                payload_utf8=json.dumps({"type": "PAUSE", "requestId": 300, "mediaSessionId": 1}))
        fr = fc.wait_for(lambda f: f.get("ns") == "urn:x-cast:com.google.cast.media"
                         and json.loads(f.get("txt", "{}")).get("requestId") == 300,
                         timeout=3, label="PAUSE reply")
        status = json.loads(fr["txt"])["status"][0]
        self.check("PAUSE -> playerState PAUSED",
                   status.get("playerState") == "PAUSED", status.get("playerState"))

    def step_play(self, fc, transport_id):
        print("\n[step] media PLAY")
        fc.send(self.sender_id, transport_id,
                "urn:x-cast:com.google.cast.media",
                payload_utf8=json.dumps({"type": "PLAY", "requestId": 301, "mediaSessionId": 1}))
        fr = fc.wait_for(lambda f: f.get("ns") == "urn:x-cast:com.google.cast.media"
                         and json.loads(f.get("txt", "{}")).get("requestId") == 301,
                         timeout=3, label="PLAY reply")
        status = json.loads(fr["txt"])["status"][0]
        self.check("PLAY -> playerState PLAYING",
                   status.get("playerState") == "PLAYING", status.get("playerState"))

    def step_seek(self, fc, transport_id, target=120.0):
        print(f"\n[step] media SEEK to {target}")
        fc.send(self.sender_id, transport_id,
                "urn:x-cast:com.google.cast.media",
                payload_utf8=json.dumps({"type": "SEEK", "requestId": 302,
                                          "mediaSessionId": 1, "currentTime": target}))
        fr = fc.wait_for(lambda f: f.get("ns") == "urn:x-cast:com.google.cast.media"
                         and json.loads(f.get("txt", "{}")).get("requestId") == 302,
                         timeout=3, label="SEEK reply")
        status = json.loads(fr["txt"])["status"][0]
        ct = status.get("currentTime", -1)
        self.check("SEEK -> currentTime ~ target",
                   abs(ct - target) < 1.0, f"got {ct}")

    def step_stop(self, fc, transport_id):
        print("\n[step] media STOP")
        fc.send(self.sender_id, transport_id,
                "urn:x-cast:com.google.cast.media",
                payload_utf8=json.dumps({"type": "STOP", "requestId": 303, "mediaSessionId": 1}))
        fr = fc.wait_for(lambda f: f.get("ns") == "urn:x-cast:com.google.cast.media"
                         and json.loads(f.get("txt", "{}")).get("requestId") == 303,
                         timeout=3, label="STOP reply")
        status = json.loads(fr["txt"])["status"][0]
        self.check("STOP -> playerState IDLE",
                   status.get("playerState") == "IDLE", status.get("playerState"))
        self.check("STOP -> idleReason CANCELLED",
                   status.get("idleReason") == "CANCELLED", status.get("idleReason"))

    def run(self):
        self.step_http()
        fc = self.open_tls()
        try:
            self.step_connect(fc)
            self.step_ping(fc)
            self.step_devauth(fc)
            session_id, transport_id = self.step_launch(fc)
            if transport_id:
                self.step_load(fc, transport_id)
                self.step_timeline(fc)
                self.step_pause(fc, transport_id)
                self.step_play(fc, transport_id)
                self.step_seek(fc, transport_id)
                self.step_stop(fc, transport_id)
        finally:
            fc.close()

        passed = sum(1 for r in self.results if r[0] == "PASS")
        failed = sum(1 for r in self.results if r[0] == "FAIL")
        print(f"\n=== RESULT: {passed} PASS, {failed} FAIL ===")
        if failed:
            for v, n, d in self.results:
                if v == "FAIL":
                    print(f"  FAIL: {n} — {d}")
        return 0 if failed == 0 else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--tls-port", type=int, default=18009)
    ap.add_argument("--http-port", type=int, default=18008)
    ap.add_argument("--cert-dir", default="castreceiver/cert")
    ap.add_argument("--spawn", action="store_true",
                    help="Spawn the sink as a subprocess for the test run")
    ap.add_argument("--iface", default="127.0.0.1",
                    help="Sink iface IP (only used with --spawn)")
    args = ap.parse_args()

    proc = None
    if args.spawn:
        repo = Path(__file__).resolve().parents[2]
        cmd = [sys.executable, str(repo / "scripts" / "poc_cast_sink.py"),
               "--iface", args.iface, "--tls-port", str(args.tls_port),
               "--http-port", str(args.http_port), "--name", "ValidPoCCast"]
        print(f"[spawn] {' '.join(cmd)}")
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        # Wait until log line indicates ready
        ready = False
        t0 = time.monotonic()
        while time.monotonic() - t0 < 8:
            line = proc.stdout.readline()
            if not line:
                break
            print(f"  [sink] {line.rstrip()}")
            if "PoC Cast sink ready" in line:
                ready = True
                break
        if not ready:
            print("[spawn] sink did not become ready")
            proc.kill()
            return 2
        time.sleep(0.3)

    try:
        v = Validator(args.host, args.tls_port, args.http_port, args.cert_dir)
        rc = v.run()
    finally:
        if proc:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
    return rc


if __name__ == "__main__":
    sys.exit(main())