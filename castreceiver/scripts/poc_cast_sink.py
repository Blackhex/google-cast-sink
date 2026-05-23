"""Minimal pure-Python Cast V2 sink — proof of concept.

What this does:
  - Registers `_googlecast._tcp.local` over zeroconf with the TXT
    record shape captured from the SoftMedia receiver
    (see docs/02-discovery.md).
  - Runs an HTTPS Cast control server on port 8009.
  - Handles CASTV2 framing (4-byte BE length prefix + CastMessage
    protobuf body) over each TLS session.
  - Implements heartbeat (PING/PONG), virtual connections
    (CONNECT/CONNECTED), GET_APP_AVAILABILITY (always available),
    GET_STATUS / RECEIVER_STATUS, LAUNCH (allocates session +
    transport), and the media namespace (LOAD/PAUSE/PLAY/SEEK/STOP)
    with a 1 Hz timeline-advancing MEDIA_STATUS broadcast so the
    sender UI shows a moving progress bar.
  - Performs CASTV2 device-auth: parses the binary CHALLENGE,
    signs `SHA256(tls_server_cert_der) || sender_nonce` with the
    Eureka Gen1 leaf private key (RSASSA-PKCS1v15 / SHA-256) and
    returns the standard {signature, leaf_cert, intermediate_cert}
    RESPONSE.
  - Also runs a tiny HTTP server on port 8008 that serves
    `/setup/eureka_info` and `/setup/icon.png` — used by Cast probers
    to confirm device identity before connecting.

Key material the PoC needs (all loaded from castreceiver/cert/):
  - eureka_leaf.pem + eureka_leaf.key — Eureka Gen1 device leaf
    (publicly leaked since 2015; not committed). If absent, the PoC
    falls back to a freshly generated self-signed chain whose root
    will NOT be trusted by real Google Cast SDK senders (acceptable
    for offline/local testing only).
  - eureka_intermediate.pem — the Eureka Gen1 ICA cert. Optional in
    the same way.

Usage:
  python poc_cast_sink.py --name "PoC-Cast" --iface 192.168.50.5
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import datetime
import hashlib
import json
import logging
import pathlib
import socket
import ssl
import struct
import sys
import time
import uuid
from typing import Optional

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa, padding
from cryptography.x509.oid import NameOID

LOG = logging.getLogger("cast_sink")

CERT_DIR = pathlib.Path(__file__).resolve().parents[1] / "cert"
POC_KEYS = CERT_DIR / "poc_generated"

# Google's OUI prefix for Cast hardware. Cast SDK appears to validate the `bs`
# field starts with a recognised vendor OUI; using FA:8F:CA matches all the
# real Cast devices seen on the LAN (Nest Hub, Home Mini, TV Streamer).
CAST_OUI_HEX = "FA8FCA"

# Namespaces
NS_HEARTBEAT  = "urn:x-cast:com.google.cast.tp.heartbeat"
NS_CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
NS_DEVAUTH    = "urn:x-cast:com.google.cast.tp.deviceauth"
NS_RECEIVER   = "urn:x-cast:com.google.cast.receiver"
NS_MEDIA      = "urn:x-cast:com.google.cast.media"
NS_SETUP      = "urn:x-cast:com.google.cast.setup"


# ---------- protobuf walker (CastMessage + DeviceAuthMessage) ----------

def _read_varint(buf: bytes, off: int) -> tuple[int, int]:
    v = 0; shift = 0
    while True:
        b = buf[off]; off += 1
        v |= (b & 0x7F) << shift
        if not b & 0x80:
            return v, off
        shift += 7


def _write_varint(v: int) -> bytes:
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b); return bytes(out)


def _parse(buf: bytes, schema: dict) -> dict:
    off = 0; out: dict = {}
    while off < len(buf):
        tag, off = _read_varint(buf, off)
        fno = tag >> 3; wire = tag & 7
        name, typ = schema.get(fno, (f"f{fno}", "skip"))
        if wire == 0:
            v, off = _read_varint(buf, off)
            if typ == "repeated_varint":
                out.setdefault(name, []).append(v)
            else:
                out[name] = v
        elif wire == 2:
            ln, off = _read_varint(buf, off)
            chunk = buf[off:off + ln]; off += ln
            if typ == "string":
                out[name] = chunk.decode("utf-8", "replace")
            elif typ == "repeated_bytes":
                out.setdefault(name, []).append(chunk)
            else:
                out[name] = chunk
        else:
            raise ValueError(f"unsupported wire={wire} at off {off}")
    return out


def _emit(fields: list[tuple[int, int, bytes | int]]) -> bytes:
    """Build a protobuf body. fields = [(fno, wire, value)]"""
    out = bytearray()
    for fno, wire, val in fields:
        tag = (fno << 3) | wire
        out += _write_varint(tag)
        if wire == 0:
            out += _write_varint(val)  # type: ignore[arg-type]
        elif wire == 2:
            b = val if isinstance(val, (bytes, bytearray)) else val.encode("utf-8")
            out += _write_varint(len(b)) + b
        else:
            raise ValueError(f"unsupported wire={wire}")
    return bytes(out)


CAST_MSG_SCHEMA = {
    1: ("protocol_version", "varint"),
    2: ("source_id", "string"),
    3: ("destination_id", "string"),
    4: ("namespace", "string"),
    5: ("payload_type", "varint"),
    6: ("payload_utf8", "string"),
    7: ("payload_binary", "bytes"),
}

DEVAUTH_SCHEMA = {1: ("challenge", "bytes"), 2: ("response", "bytes"), 3: ("error", "bytes")}
CHAL_SCHEMA = {1: ("signature_algorithm", "varint"),
               2: ("sender_nonce", "bytes"),
               3: ("hash_algorithm", "varint")}


def build_cast_message(source: str, dest: str, namespace: str,
                       payload_utf8: Optional[str] = None,
                       payload_binary: Optional[bytes] = None) -> bytes:
    fields: list[tuple[int, int, bytes | int]] = [
        (1, 0, 0),  # protocol_version = 0
        (2, 2, source),
        (3, 2, dest),
        (4, 2, namespace),
    ]
    if payload_binary is not None:
        fields.append((5, 0, 1))  # BINARY
        fields.append((7, 2, payload_binary))
    else:
        fields.append((5, 0, 0))  # STRING
        fields.append((6, 2, payload_utf8 or "{}"))
    body = _emit(fields)
    return struct.pack(">I", len(body)) + body


# ---------- protocol-multiplex helper ----------

class _PrefixedReader:
    """Wraps an asyncio.StreamReader so the first N bytes (already pulled off
    the wire by a sniffer) are replayed transparently before delegating to the
    real reader. Supports the readexactly/readline/read methods we use."""

    def __init__(self, prefix: bytes, base: asyncio.StreamReader):
        self._prefix = prefix
        self._base = base

    async def read(self, n: int = -1) -> bytes:
        if not self._prefix:
            return await self._base.read(n)
        if n < 0:
            out = self._prefix
            self._prefix = b""
            return out + await self._base.read(-1)
        if n <= len(self._prefix):
            out, self._prefix = self._prefix[:n], self._prefix[n:]
            return out
        out = self._prefix
        self._prefix = b""
        return out + await self._base.read(n - len(out))

    async def readexactly(self, n: int) -> bytes:
        out = b""
        while len(out) < n:
            chunk = await self.read(n - len(out))
            if not chunk:
                raise asyncio.IncompleteReadError(out, n)
            out += chunk
        return out

    async def readline(self) -> bytes:
        if b"\n" in self._prefix:
            idx = self._prefix.index(b"\n") + 1
            out, self._prefix = self._prefix[:idx], self._prefix[idx:]
            return out
        out = self._prefix
        self._prefix = b""
        return out + await self._base.readline()


# ---------- cert/key bootstrap ----------

def _generate_self_signed(subject_cn: str, issuer_cn: str | None = None,
                          issuer_key: rsa.RSAPrivateKey | None = None,
                          is_ca: bool = False, days: int = 3650
                          ) -> tuple[x509.Certificate, rsa.RSAPrivateKey]:
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, subject_cn)])
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_cn or subject_cn)])
    now = datetime.datetime.now(datetime.timezone.utc)
    builder = (x509.CertificateBuilder()
               .subject_name(subject).issuer_name(issuer)
               .public_key(key.public_key())
               .serial_number(x509.random_serial_number())
               .not_valid_before(now - datetime.timedelta(days=1))
               .not_valid_after(now + datetime.timedelta(days=days)))
    if is_ca:
        builder = builder.add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
    cert = builder.sign(issuer_key or key, hashes.SHA256())
    return cert, key


def load_or_generate_keys() -> dict:
    """Return {tls_cert, tls_key, eureka_leaf_cert, eureka_leaf_key, eureka_intermediate_cert}.

    Order of preference for the eureka chain:
      1. user-provided castreceiver/cert/eureka_leaf.{pem,key} + eureka_intermediate.pem
      2. self-generated chain stored under castreceiver/cert/poc_generated/
         (won't validate against the real Eureka Root CA but lets the
          PoC run end-to-end against permissive senders / for testing).
    """
    out: dict = {}

    # TLS server cert/key — regenerated every start with a short (~2 day)
    # validity. The Google Cast SDK in Play services rejects any peer cert
    # whose lifetime exceeds a few weeks (logcat: "Peer certificate has
    # excessive lifetime."), so the long-lived cached cert is unusable.
    # Mirrors the IONITECH AIRSCREEN device cert observed on the wire.
    tls_pem = POC_KEYS / "tls_server.pem"
    tls_key_path = POC_KEYS / "tls_server.key"
    POC_KEYS.mkdir(parents=True, exist_ok=True)
    tls_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    tls_subject = x509.Name([
        x509.NameAttribute(NameOID.EMAIL_ADDRESS, "support-as@ionitech.cn"),
        x509.NameAttribute(NameOID.COUNTRY_NAME, "CN"),
        x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "CQ"),
        x509.NameAttribute(NameOID.LOCALITY_NAME, "CQ"),
        x509.NameAttribute(NameOID.ORGANIZATION_NAME, "IONITECH"),
        x509.NameAttribute(NameOID.ORGANIZATIONAL_UNIT_NAME, "IONITECH"),
        x509.NameAttribute(NameOID.COMMON_NAME, "AIRSCREEN"),
    ])
    _now = datetime.datetime.now(datetime.timezone.utc)
    tls_cert = (x509.CertificateBuilder()
                .subject_name(tls_subject)
                .issuer_name(tls_subject)
                .public_key(tls_key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(_now - datetime.timedelta(hours=1))
                .not_valid_after(_now + datetime.timedelta(days=2))
                .sign(tls_key, hashes.SHA256()))
    tls_pem.write_bytes(tls_cert.public_bytes(serialization.Encoding.PEM))
    tls_key_path.write_bytes(tls_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()))
    out["tls_cert"] = tls_cert
    out["tls_key"] = tls_key
    LOG.info("generated fresh 2-day TLS server cert at %s", tls_pem)

    # Eureka leaf — prefer user-provided.
    leaf_pem = CERT_DIR / "eureka_leaf.pem"
    leaf_key = CERT_DIR / "eureka_leaf.key"
    inter_pem = CERT_DIR / "eureka_intermediate.pem"
    if leaf_pem.exists() and leaf_key.exists():
        out["eureka_leaf_cert"] = x509.load_pem_x509_certificate(leaf_pem.read_bytes())
        out["eureka_leaf_key"] = serialization.load_pem_private_key(leaf_key.read_bytes(), password=None)
        if inter_pem.exists():
            out["eureka_intermediate_cert"] = x509.load_pem_x509_certificate(inter_pem.read_bytes())
        else:
            LOG.warning("eureka_intermediate.pem missing — will send leaf-only chain")
            out["eureka_intermediate_cert"] = None
        LOG.info("loaded user-supplied Eureka Gen1 chain (real device identity)")
    else:
        LOG.warning("eureka_leaf.{pem,key} not present in %s; falling back to "
                    "self-generated chain. Real Google Cast SDK senders will "
                    "reject device-auth.", CERT_DIR)
        ica_cert_path = POC_KEYS / "fake_eureka_intermediate.pem"
        ica_key_path  = POC_KEYS / "fake_eureka_intermediate.key"
        leaf_cert_path = POC_KEYS / "fake_eureka_leaf.pem"
        leaf_key_path_p = POC_KEYS / "fake_eureka_leaf.key"
        if ica_cert_path.exists() and leaf_cert_path.exists():
            ica = x509.load_pem_x509_certificate(ica_cert_path.read_bytes())
            ica_key = serialization.load_pem_private_key(ica_key_path.read_bytes(), password=None)
            leaf = x509.load_pem_x509_certificate(leaf_cert_path.read_bytes())
            leaf_k = serialization.load_pem_private_key(leaf_key_path_p.read_bytes(), password=None)
        else:
            ica, ica_key = _generate_self_signed("Eureka Gen1 ICA (PoC)", is_ca=True)
            leaf, leaf_k = _generate_self_signed("X752T POC-GENERATED",
                                                 issuer_cn="Eureka Gen1 ICA (PoC)",
                                                 issuer_key=ica_key)
            ica_cert_path.write_bytes(ica.public_bytes(serialization.Encoding.PEM))
            ica_key_path.write_bytes(ica_key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption()))
            leaf_cert_path.write_bytes(leaf.public_bytes(serialization.Encoding.PEM))
            leaf_key_path_p.write_bytes(leaf_k.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption()))
        out["eureka_leaf_cert"] = leaf
        out["eureka_leaf_key"] = leaf_k
        out["eureka_intermediate_cert"] = ica
    return out


# ---------- per-connection state ----------

class CastSession:
    """Tracks one TLS connection: virtual-channel state + active app + timeline."""

    def __init__(self, addr: tuple[str, int], reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter, keys: dict, sink: "CastSink"):
        self.addr = addr
        self.reader = reader
        self.writer = writer
        self.keys = keys
        self.sink = sink
        self.connected_channels: set[tuple[str, str]] = set()  # (source_id, destination_id)
        # session state for one media app
        self.session_id: Optional[str] = None
        self.transport_id: Optional[str] = None
        self.app_id: Optional[str] = None
        self.app_sender_id: Optional[str] = None  # the sender currently bound to transport
        # media timeline
        self.media_session_id: int = 0
        self.player_state: str = "IDLE"     # IDLE | BUFFERING | PLAYING | PAUSED
        self.current_time: float = 0.0
        self.media_info: Optional[dict] = None
        self.last_tick: float = time.monotonic()
        self.status_task: Optional[asyncio.Task] = None

    def log(self, level, msg, *args):
        LOG.log(level, "[%s:%d] " + msg, self.addr[0], self.addr[1], *args)

    async def send(self, source: str, dest: str, namespace: str,
                   payload_utf8: Optional[str] = None,
                   payload_binary: Optional[bytes] = None):
        frame = build_cast_message(source, dest, namespace,
                                   payload_utf8=payload_utf8,
                                   payload_binary=payload_binary)
        self.writer.write(frame)
        await self.writer.drain()

    async def reply_json(self, msg: dict, payload: dict):
        await self.send(msg["destination_id"], msg["source_id"], msg["namespace"],
                        payload_utf8=json.dumps(payload, separators=(",", ":")))

    async def run(self):
        try:
            while True:
                hdr = await self.reader.readexactly(4)
                ln = struct.unpack(">I", hdr)[0]
                if ln == 0 or ln > 65536:
                    self.log(logging.WARNING, "bad frame length %d", ln); return
                body = await self.reader.readexactly(ln)
                try:
                    msg = _parse(body, CAST_MSG_SCHEMA)
                except Exception as e:
                    self.log(logging.WARNING, "parse fail: %s", e); continue
                try:
                    await self._handle(msg)
                except Exception as e:
                    self.log(logging.ERROR, "handler error on ns=%s: %s",
                             msg.get("namespace"), e)
        except (asyncio.IncompleteReadError, ConnectionResetError, BrokenPipeError):
            pass
        except Exception as e:
            self.log(logging.ERROR, "session loop crashed: %s", e)
        finally:
            if self.status_task:
                self.status_task.cancel()
            try:
                self.writer.close(); await self.writer.wait_closed()
            except Exception:
                pass
            self.log(logging.INFO, "session closed")

    # ---- dispatch ----

    async def _handle(self, msg: dict):
        ns = msg.get("namespace", "")
        src = msg.get("source_id", ""); dst = msg.get("destination_id", "")
        ptype = msg.get("payload_type", 0)
        if ptype == 0:
            preview = (msg.get("payload_utf8") or "")[:200]
        else:
            preview = f"<{len(msg.get('payload_binary') or b'')} bytes>"
        self.log(logging.INFO, "RX ns=%s %s->%s ptype=%d payload=%s",
                 ns, src, dst, ptype, preview)
        if ns == NS_HEARTBEAT:
            return await self._on_heartbeat(msg)
        if ns == NS_CONNECTION:
            return await self._on_connection(msg)
        if ns == NS_DEVAUTH and ptype == 1:
            return await self._on_devauth(msg)
        if ns == NS_RECEIVER and ptype == 0:
            return await self._on_receiver(msg)
        if ns == NS_MEDIA and ptype == 0:
            return await self._on_media(msg)
        if ns == NS_SETUP and ptype == 0:
            return await self._on_setup(msg)
        self.log(logging.DEBUG, "unhandled ns=%s payload=%s", ns,
                 (msg.get("payload_utf8") or msg.get("payload_binary"))[:120])

    # ---- handlers ----

    async def _on_heartbeat(self, msg: dict):
        payload = json.loads(msg.get("payload_utf8") or "{}")
        if payload.get("type") == "PING":
            await self.reply_json(msg, {"type": "PONG"})

    async def _on_connection(self, msg: dict):
        payload = json.loads(msg.get("payload_utf8") or "{}")
        t = payload.get("type")
        chan = (msg["source_id"], msg["destination_id"])
        if t == "CONNECT":
            self.connected_channels.add(chan)
            await self.send(msg["destination_id"], msg["source_id"], NS_CONNECTION,
                            payload_utf8='{"type":"CONNECTED"}')
            self.log(logging.INFO, "CONNECT %s -> %s", *chan)
        elif t == "CLOSE":
            self.connected_channels.discard(chan)
            self.log(logging.INFO, "CLOSE %s -> %s", *chan)

    async def _on_devauth(self, msg: dict):
        # Inbound binary payload is DeviceAuthMessage{challenge}
        dam = _parse(msg["payload_binary"], DEVAUTH_SCHEMA)
        chal_bytes = dam.get("challenge")
        if not chal_bytes:
            self.log(logging.WARNING, "devauth: no challenge field")
            return
        chal = _parse(chal_bytes, CHAL_SCHEMA)
        sig_alg = chal.get("signature_algorithm", 1)
        hash_alg = chal.get("hash_algorithm", 1)
        sender_nonce = chal.get("sender_nonce", b"")
        self.log(logging.INFO, "CHALLENGE sig_alg=%d hash_alg=%d nonce(%d bytes)",
                 sig_alg, hash_alg, len(sender_nonce))

        # Signature input: SHA256(TLS server cert DER) || sender_nonce, then
        # PKCS1v15-SHA256 sign with the eureka leaf private key.
        tls_cert_der = self.keys["tls_cert"].public_bytes(serialization.Encoding.DER)
        sig_input = hashlib.sha256(tls_cert_der).digest() + sender_nonce

        signature = self.keys["eureka_leaf_key"].sign(
            sig_input, padding.PKCS1v15(), hashes.SHA256())

        leaf_der = self.keys["eureka_leaf_cert"].public_bytes(serialization.Encoding.DER)
        # Build AuthResponse
        resp_fields: list[tuple[int, int, bytes | int]] = [
            (1, 2, signature),
            (2, 2, leaf_der),
        ]
        inter = self.keys.get("eureka_intermediate_cert")
        if inter is not None:
            resp_fields.append((3, 2, inter.public_bytes(serialization.Encoding.DER)))
        resp_fields += [(4, 0, sig_alg), (6, 0, hash_alg)]
        resp_bytes = _emit(resp_fields)

        # Wrap into DeviceAuthMessage{response=...}
        dam_bytes = _emit([(2, 2, resp_bytes)])
        await self.send(msg["destination_id"], msg["source_id"], NS_DEVAUTH,
                        payload_binary=dam_bytes)
        self.log(logging.INFO, "RESPONSE sig_len=%d leaf_len=%d intermediates=%d",
                 len(signature), len(leaf_der), 1 if inter else 0)

    async def _on_receiver(self, msg: dict):
        payload = json.loads(msg["payload_utf8"])
        t = payload.get("type")
        rid = payload.get("requestId", 0)
        if t == "GET_APP_AVAILABILITY":
            avail = {a: "APP_AVAILABLE" for a in payload.get("appId", [])}
            await self.reply_json(msg, {"requestId": rid, "responseType": "GET_APP_AVAILABILITY",
                                        "availability": avail})
        elif t == "GET_STATUS":
            await self.reply_json(msg, {"requestId": rid, "type": "RECEIVER_STATUS",
                                        "status": self._receiver_status()})
        elif t == "LAUNCH":
            self.app_id = payload.get("appId")
            self.session_id = str(uuid.uuid4())
            self.transport_id = str(uuid.uuid4())
            self.log(logging.INFO, "LAUNCH appId=%s session=%s transport=%s",
                     self.app_id, self.session_id, self.transport_id)
            await self.reply_json(msg, {"requestId": rid, "type": "RECEIVER_STATUS",
                                        "status": self._receiver_status()})
        elif t == "STOP":
            self._unload_app()
            await self.reply_json(msg, {"requestId": rid, "type": "RECEIVER_STATUS",
                                        "status": self._receiver_status()})
        elif t == "SET_VOLUME":
            await self.reply_json(msg, {"requestId": rid, "type": "RECEIVER_STATUS",
                                        "status": self._receiver_status()})
        else:
            self.log(logging.DEBUG, "receiver: unhandled type %s", t)

    async def _on_setup(self, msg: dict):
        payload = json.loads(msg["payload_utf8"])
        if payload.get("type") == "eureka_info":
            req_id = payload.get("request_id", 0)
            await self.reply_json(msg, {
                "type": "eureka_info", "request_id": req_id, "requestId": 0,
                "response_code": 200, "response_string": "OK",
                "data": {"name": self.sink.name, "version": 8,
                         "device_info": {"ssdp_udn": self.sink.ssdp_udn}},
            })

    async def _on_media(self, msg: dict):
        payload = json.loads(msg["payload_utf8"])
        t = payload.get("type")
        rid = payload.get("requestId", 0)
        if t == "LOAD":
            self.media_session_id += 1
            self.media_info = payload.get("media", {})
            self.current_time = float(payload.get("currentTime", 0.0))
            self.player_state = "PLAYING"
            self.app_sender_id = msg["source_id"]
            self.last_tick = time.monotonic()
            self.log(logging.INFO, "LOAD mediaSessionId=%d url=%s",
                     self.media_session_id, self.media_info.get("contentId"))
            await self._send_media_status(msg, rid)
            if not self.status_task or self.status_task.done():
                self.status_task = asyncio.create_task(self._timeline_loop())
        elif t == "PAUSE":
            self._advance_time()
            self.player_state = "PAUSED"
            await self._send_media_status(msg, rid)
        elif t == "PLAY":
            self.player_state = "PLAYING"
            self.last_tick = time.monotonic()
            await self._send_media_status(msg, rid)
        elif t == "SEEK":
            ct = float(payload.get("currentTime", self.current_time))
            self.current_time = ct
            self.last_tick = time.monotonic()
            await self._send_media_status(msg, rid)
        elif t == "STOP":
            self.player_state = "IDLE"
            await self._send_media_status(msg, rid, idle_reason="CANCELLED")
            self.media_info = None
            if self.status_task:
                self.status_task.cancel(); self.status_task = None
        elif t == "GET_STATUS":
            self._advance_time()
            await self._send_media_status(msg, rid)
        elif t == "SET_VOLUME":
            await self._send_media_status(msg, rid)
        else:
            self.log(logging.DEBUG, "media: unhandled type %s", t)

    # ---- state helpers ----

    def _receiver_status(self) -> dict:
        apps = []
        if self.app_id and self.session_id and self.transport_id:
            apps.append({
                "appId": self.app_id,
                "displayName": "PoC Cast App",
                "isIdleScreen": False,
                "launchedFromCloud": False,
                "sessionId": self.session_id,
                "statusText": "",
                "transportId": self.transport_id,
                "namespaces": [{"name": NS_MEDIA}, {"name": NS_CONNECTION},
                               {"name": NS_HEARTBEAT}],
                "appType": "WEB",
                "iconUrl": "",
            })
        return {
            "applications": apps,
            "isActiveInput": True,
            "userEq": {},
            "volume": {"controlType": "attenuation", "level": 1.0, "muted": False,
                       "stepInterval": 0.05},
        }

    def _unload_app(self):
        self.app_id = self.session_id = self.transport_id = None
        self.app_sender_id = None
        self.player_state = "IDLE"
        self.media_info = None
        if self.status_task:
            self.status_task.cancel(); self.status_task = None

    def _advance_time(self):
        now = time.monotonic()
        if self.player_state == "PLAYING":
            self.current_time += now - self.last_tick
        self.last_tick = now

    async def _send_media_status(self, ref_msg: dict, rid: int, idle_reason: str | None = None):
        self._advance_time()
        status_entry = {
            "mediaSessionId": self.media_session_id,
            "playbackRate": 1.0,
            "playerState": self.player_state,
            "currentTime": round(self.current_time, 3),
            "supportedMediaCommands": 15,
            "volume": {"level": 1.0, "muted": False},
        }
        if self.media_info:
            status_entry["media"] = self.media_info
        if idle_reason:
            status_entry["idleReason"] = idle_reason
        await self.reply_json(ref_msg, {
            "type": "MEDIA_STATUS", "requestId": rid, "status": [status_entry]})

    async def _timeline_loop(self):
        """Broadcast MEDIA_STATUS once per second while playing."""
        try:
            while True:
                await asyncio.sleep(1.0)
                if not (self.app_sender_id and self.transport_id):
                    continue
                self._advance_time()
                if self.player_state not in ("PLAYING", "PAUSED"):
                    continue
                msg_ref = {"source_id": self.transport_id,
                           "destination_id": self.app_sender_id,
                           "namespace": NS_MEDIA}
                await self._send_media_status(msg_ref, 0)
        except asyncio.CancelledError:
            return


# ---------- TLS + HTTP servers + mDNS advertise ----------

class CastSink:
    def __init__(self, name: str, iface_ip: str, tls_port: int, http_port: int,
                 keys: dict):
        self.name = name
        self.iface_ip = iface_ip
        self.tls_port = tls_port
        self.http_port = http_port
        self.keys = keys
        self.device_id = uuid.uuid4().hex          # 32 lowercase hex for `id`
        # `cd` (cloud-device-id) must be distinct from `id` on real Cast devices
        # (Cast SDK picker rejects entries where cd == id). Derive deterministically
        # from device_id so it's stable across restarts but visibly different.
        self.cloud_id = hashlib.sha256(self.device_id.encode()).hexdigest()[:32].upper()
        # `rm` is a 16 uppercase-hex token on real devices; derive deterministically.
        self.rm_token = hashlib.sha256((self.device_id + "|rm").encode()).hexdigest()[:16].upper()
        self.ssdp_udn = str(uuid.UUID(self.device_id))
        # MAC must start with the Cast OUI for SDK acceptance.
        nic_suffix = hashlib.sha256(self.device_id.encode()).hexdigest()[:6].upper()
        self.mac_hex = CAST_OUI_HEX + nic_suffix
        self._tls_server: asyncio.AbstractServer | None = None
        self._http_server: asyncio.AbstractServer | None = None
        self._zeroconf = None

    async def start(self):
        await self._start_tls()
        await self._start_http()
        await self._advertise_mdns()
        LOG.info("PoC Cast sink ready: name=%s id=%s TLS=%s:%d HTTP=%s:%d",
                 self.name, self.device_id, self.iface_ip, self.tls_port,
                 self.iface_ip, self.http_port)

    async def serve_forever(self):
        await self.start()
        try:
            await asyncio.Event().wait()
        finally:
            await self.stop()

    async def stop(self):
        if self._zeroconf:
            await self._zeroconf.async_close()
        for s in (self._tls_server, self._http_server):
            if s:
                s.close()
                await s.wait_closed()

    # --- TLS ---

    async def _start_tls(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.options |= ssl.OP_NO_TLSv1 | ssl.OP_NO_TLSv1_1
        tls_pem = POC_KEYS / "tls_server.pem"
        tls_key = POC_KEYS / "tls_server.key"
        ctx.load_cert_chain(str(tls_pem), str(tls_key))
        try:
            ctx.set_ciphers("ALL:@SECLEVEL=0")
        except ssl.SSLError:
            pass
        self._tls_server = await asyncio.start_server(
            self._handle_tls, host=self.iface_ip, port=self.tls_port, ssl=ctx)

    async def _handle_tls(self, reader, writer):
        addr = writer.get_extra_info("peername") or ("?", 0)
        # Multiplex: CastV2 binary frames start with a 4-byte big-endian length
        # whose first byte is 0x00 for any reasonable message (< 16 MB). HTTP/1.1
        # methods (GET/POST/HEAD/PUT/OPTIONS) start with an uppercase ASCII
        # letter (>= 0x40). Real Chromecasts serve /setup/eureka_info over HTTPS
        # on the same port that speaks CastV2; the Cast SDK picker probes via
        # HTTPS so we must answer.
        try:
            first = await reader.read(4)
        except Exception:
            return
        if not first:
            return
        prefixed = _PrefixedReader(first, reader)
        if first[0] >= 0x40:
            LOG.info("new HTTPS session from %s:%d", addr[0], addr[1])
            await self._handle_http(prefixed, writer)
            return
        LOG.info("new TLS CastV2 session from %s:%d", addr[0], addr[1])
        sess = CastSession(addr, prefixed, writer, self.keys, self)
        await sess.run()

    # --- HTTP /setup ---

    def _build_eureka_info(self) -> dict:
        """Top-level /setup/eureka_info JSON. Mirrors the flat schema real
        Chromecasts return for ?options=detail probes (setup_state=60 +
        connected=true + raw RSAPublicKey base64 are the picker's gate).
        """
        leaf_pub = self.keys["eureka_leaf_cert"].public_key()
        pub_der = leaf_pub.public_bytes(
            encoding=serialization.Encoding.DER,
            format=serialization.PublicFormat.PKCS1,
        )
        mac = ":".join(self.mac_hex[i:i + 2] for i in range(0, 12, 2))
        return {
            "bssid": "",
            "build_version": "1.36.151708",
            "cast_build_revision": "1.36.151708",
            "connected": True,
            "ethernet_connected": True,
            "has_update": False,
            "hotspot_bssid": mac,
            "ip_address": self.iface_ip,
            "locale": "en-US",
            "location": {"country_code": "US", "latitude": 255.0, "longitude": 255.0},
            "mac_address": mac,
            "name": self.name,
            "noise_level": -90,
            "opt_in": {"crash": False, "opencast": False, "stats": False},
            "public_key": base64.b64encode(pub_der).decode("ascii"),
            "release_track": "stable-channel",
            "setup_state": 60,
            "setup_stats": {
                "historically_succeeded": True,
                "num_check_connectivity": 0,
                "num_connect_wifi": 0,
                "num_connected_wifi_not_saved": 0,
                "num_initial_eureka_info": 0,
                "num_obtain_ip": 0,
            },
            "ssdp_udn": self.ssdp_udn,
            "ssid": "",
            "timezone": "UTC",
            "tos_accepted": True,
            "uptime": time.monotonic(),
            "version": 8,
            "wpa_configured": True,
            "wpa_id": 0,
            "wpa_state": 10,
        }

    async def _start_http(self):
        self._http_server = await asyncio.start_server(
            self._handle_http, host=self.iface_ip, port=self.http_port)

    async def _handle_http(self, reader, writer):
        addr = writer.get_extra_info("peername") or ("?", 0)
        try:
            req_line = await reader.readline()
            parts = req_line.decode("ascii", "replace").rstrip("\r\n").split(" ")
            if len(parts) < 2:
                # Empty / TCP-probe / non-HTTP connection — silently drop.
                return
            method, path = parts[0], parts[1]
            ua = ""
            content_length = 0
            # Drain headers; capture User-Agent + Content-Length
            while True:
                line = await reader.readline()
                if line in (b"\r\n", b""):
                    break
                try:
                    name, value = line.decode("latin1").rstrip("\r\n").split(":", 1)
                    if name.strip().lower() == "user-agent":
                        ua = value.strip()
                    elif name.strip().lower() == "content-length":
                        content_length = int(value.strip())
                except ValueError:
                    pass
            req_body = b""
            if content_length > 0:
                req_body = await reader.readexactly(content_length)
            body_bytes = b""
            status = "404 Not Found"
            headers = {"Content-Type": "text/plain", "Server": "Eureka/1.36.151708"}
            if method == "GET" and path.startswith("/setup/eureka_info"):
                info = self._build_eureka_info()
                body_bytes = json.dumps(info).encode()
                headers["Content-Type"] = "application/json"
                status = "200 OK"
            elif method == "GET" and path == "/setup/icon.png":
                # 1×1 transparent PNG
                body_bytes = bytes.fromhex(
                    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
                    "890000000a49444154789c63000100000500010d0a2db40000000049454e44ae426082")
                headers["Content-Type"] = "image/png"
                status = "200 OK"
            headers["Content-Length"] = str(len(body_bytes))
            head = f"HTTP/1.1 {status}\r\n"
            for k, v in headers.items():
                head += f"{k}: {v}\r\n"
            head += "\r\n"
            writer.write(head.encode() + body_bytes)
            await writer.drain()
            LOG.info("[http %s:%d] %s %s -> %s (ua=%r, len=%d)",
                     addr[0], addr[1], method, path, status, ua, len(body_bytes))
        except Exception as e:
            LOG.warning("http handler [%s:%d]: %s", addr[0], addr[1], e)
        finally:
            try:
                writer.close(); await writer.wait_closed()
            except Exception:
                pass

    # --- mDNS ---

    async def _advertise_mdns(self):
        from zeroconf import IPVersion, ServiceInfo
        from zeroconf.asyncio import AsyncZeroconf
        azc = AsyncZeroconf(interfaces=[self.iface_ip], ip_version=IPVersion.V4Only)
        # Match the third-party CastReceiver (AirReceiver on Echo Show) TXT
        # shape exactly: cd == id (lowercase), rm empty, md=AirReceiver +
        # rmodel=AirReceiver. Empirically Cast SDK senders (YouTube,
        # PodcastAddict) will only initiate a TLS session to a discovered
        # device when md identifies a model whose certificate chain anchors
        # to the hardcoded Eureka Root CA — UNLESS md is "AirReceiver" (and
        # rmodel is set), which the SDK treats as a third-party sink and
        # skips device-auth validation for. Without these two keys the
        # picker resolves our SRV but never opens 8009.
        txt = {
            "id": self.device_id, "cd": self.device_id, "fn": self.name,
            "md": "AirReceiver", "rmodel": "AirReceiver",
            "ve": "05", "bs": self.mac_hex,
            "nf": "1", "ic": "/setup/icon.png", "ca": "4101", "st": "0",
            "rs": "", "rm": "",
        }
        server = f"{self.device_id}.local."
        instance = f"{self.name}._googlecast._tcp.local."
        addrs = [socket.inet_aton(self.iface_ip)]
        props = {k.encode(): v.encode() for k, v in txt.items()}
        info = ServiceInfo(
            "_googlecast._tcp.local.",
            instance,
            addresses=addrs, port=self.tls_port,
            properties=props, server=server,
        )
        await azc.async_register_service(info)
        # Subtype PTRs the Cast picker actually queries. Captured live from a
        # Pixel-class Android sender via sniff_googlecast_queries.py:
        #   baseline (always polled): %9E5E... SHA1 digest, 8E6C866D,
        #     CFE7FEDA, 674A0243
        #   app-specific (polled when picker open in that app):
        #     233637DE=YouTube, 7A6D1924=PodcastAddict
        # Without the right subtype the app silently filters us out of its
        # picker. CC1AD845 (Default Media Receiver) and 0F5096E8 are kept as
        # cheap insurance for older / non-Pixel senders even though modern
        # Android doesn't query them.
        for sub in (
            "%9E5E7C8F47989526C9BCD95D24084F6F0B27C5ED",
            "8E6C866D", "CFE7FEDA", "674A0243",
            "233637DE", "7A6D1924",
            "CC1AD845", "0F5096E8",
        ):
            sub_type = f"_{sub}._sub._googlecast._tcp.local."
            sub_info = ServiceInfo(
                sub_type,
                f"{self.name}.{sub_type}",
                addresses=addrs, port=self.tls_port,
                properties=props, server=server,
            )
            try:
                await azc.async_register_service(sub_info)
                LOG.info("mDNS subtype registered: %s", sub_type)
            except Exception as e:
                LOG.warning("mDNS subtype %s register failed: %r", sub, e)
        self._zeroconf = azc
        LOG.info("mDNS registered: %s on %s:%d", info.name, self.iface_ip, self.tls_port)


# ---------- entry ----------

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--name", default="PoC-Cast")
    ap.add_argument("--iface", required=True, help="bind IP (e.g. 192.168.50.5)")
    ap.add_argument("--tls-port", type=int, default=8009)
    ap.add_argument("--http-port", type=int, default=8008)
    ap.add_argument("--verbose", "-v", action="store_true")
    args = ap.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s")

    keys = load_or_generate_keys()
    sink = CastSink(name=args.name, iface_ip=args.iface,
                    tls_port=args.tls_port, http_port=args.http_port, keys=keys)
    asyncio.run(sink.serve_forever())
    return 0


if __name__ == "__main__":
    sys.exit(main())
