# YouTube Playlist E2E Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use
> superpowers:subagent-driven-development (recommended) or
> superpowers:executing-plans to implement this plan task-by-task. Steps use
> checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a VS Code task that installs and launches the Debug app, resolves
the first two entries of a configured public YouTube playlist, casts them
sequentially, and fails unless the device proves that playback is advancing.

**Architecture:** Keep Android production code unchanged. A host-side Python
module handles Cast V2 framing/auth/playback assertions, a second module
resolves YouTube playlist entries and orchestrates ADB/logcat, and a VS Code
task composes that E2E runner with the existing Debug deploy task.

**Tech Stack:** Python 3, `unittest`, `yt-dlp 2026.12.12`, `cryptography
50.0.2`, PowerShell, ADB, Gradle 8.9, JDK 21, Android Cast V2.

## Global Constraints

- Test the physical device selected by `ANDROID_SERIAL`; do not substitute an
  emulator.
- Use
  `https://www.youtube.com/playlist?list=PLav47HAVZMjnTFVZL-aImCQIC0uLZtNCz`
  as the default `YOUTUBE_PLAYLIST_URL`.
- Set `YOUTUBE_PLAYLIST_ITEMS=2` and play the first two entries sequentially.
- Do not implement the private YouTube Cast protocol or app ID `233637DE`.
  Resolve direct media URLs on the host and send standard Cast `LOAD` messages.
- Name the VS Code task `Test/E2E YouTube Playlist/Debug`; it must depend on
  `Deploy/Install/Debug`.
- Do not print expiring stream URLs, signatures, private keys, or account
  credentials.
- Require `PLAYING` status and `currentTime` advancing by at least one second.
  A protocol response or `LOAD` alone is not success.
- Use JDK 21 and Gradle 8.9 for all Gradle-backed tasks.
- Commit every independently testable task with a focused message.

---

## File Structure

- Create `requirements-dev.txt`: pinned host-side Python dependencies.
- Create `tests/test_cast_v2_client.py`: framing, device-auth, and playback
  assertion unit tests.
- Create `scripts/cast_v2_client.py`: TLS, protobuf framing, device-auth
  verification, Cast launch/load, and status polling.
- Create `tests/test_youtube_playlist_e2e.py`: configuration, playlist
  extraction, ADB orchestration, log analysis, and sequence tests.
- Create `scripts/youtube_playlist_e2e.py`: E2E command-line entry point and
  playlist/device orchestration.
- Modify `.env.example`: public playlist configuration.
- Modify `.vscode/tasks.json`: `Test/E2E YouTube Playlist/Debug`.
- Modify `README.md`: dependency setup and E2E task usage.

### Task 1: Pin E2E Configuration and Host Dependencies

**Files:**

- Create: `requirements-dev.txt`
- Modify: `.env.example`

**Interfaces:**

- Consumes: the repository's existing `.env` loading convention used by
  `scripts/run-device-task.ps1`.
- Produces: a deterministic install command for the host-side E2E runner and
  documented playlist defaults.

- [ ] **Step 1: Add the pinned host dependencies**

Create `requirements-dev.txt` with:

```text
cryptography==50.0.2
yt-dlp==2026.12.12
```

- [ ] **Step 2: Add the non-secret playlist defaults**

Add these lines to `.env.example` after `ANDROID_SERIAL`:

```dotenv
YOUTUBE_PLAYLIST_URL=https://www.youtube.com/playlist?list=PLav47HAVZMjnTFVZL-aImCQIC0uLZtNCz
YOUTUBE_PLAYLIST_ITEMS=2
```

- [ ] **Step 3: Install and verify the manifest**

Run:

```powershell
python -m pip install -r requirements-dev.txt
python -c "import cryptography, yt_dlp; print(cryptography.__version__); print(yt_dlp.version.__version__)"
```

Expected: versions `50.0.2` and `2026.12.12`.

- [ ] **Step 4: Verify playlist metadata extraction**

Run a no-download playlist probe:

```powershell
python -m yt_dlp `
  --playlist-end 2 `
  --skip-download `
  --flat-playlist `
  --print "%(playlist_index)s %(title)s" `
  "https://www.youtube.com/playlist?list=PLav47HAVZMjnTFVZL-aImCQIC0uLZtNCz"
```

Expected: exactly two titled entries, no media file downloaded.

- [ ] **Step 5: Commit**

```powershell
git add requirements-dev.txt .env.example
git commit -m "test: configure YouTube playlist E2E dependencies" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

### Task 2: Build and Test Cast V2 Framing

**Files:**

- Create: `tests/test_cast_v2_client.py`
- Create: `scripts/cast_v2_client.py`

**Interfaces:**

- Consumes: raw Cast V2 protobuf framing and TLS sockets.
- Produces:
  - `CastFrame(source_id, destination_id, namespace, payload_text,
    payload_binary)`
  - `encode_varint(value: int) -> bytes`
  - `encode_cast_frame(frame: CastFrame) -> bytes`
  - `decode_cast_frame(encoded: bytes) -> CastFrame`

- [ ] **Step 1: Write the failing framing tests**

Create `tests/test_cast_v2_client.py` with these initial cases:

```python
import struct
import unittest

from scripts.cast_v2_client import (
    CastFrame,
    decode_cast_frame,
    encode_cast_frame,
    encode_varint,
)


class CastFrameTest(unittest.TestCase):
    def test_varint_round_trip_boundaries(self):
        for value in (0, 1, 127, 128, 16384, 2**31 - 1):
            with self.subTest(value=value):
                wire = encode_varint(value)
                self.assertGreater(len(wire), 0)
                self.assertEqual(wire[-1] & 0x80, 0)

    def test_string_frame_round_trip(self):
        original = CastFrame(
            source_id="sender-e2e",
            destination_id="receiver-0",
            namespace="urn:x-cast:com.google.cast.receiver",
            payload_text='{"type":"GET_STATUS","requestId":1}',
        )

        wire = encode_cast_frame(original)
        length = struct.unpack(">I", wire[:4])[0]
        self.assertEqual(length, len(wire) - 4)
        self.assertEqual(decode_cast_frame(wire[4:]), original)

    def test_binary_frame_round_trip(self):
        original = CastFrame(
            source_id="sender-e2e",
            destination_id="receiver-0",
            namespace="urn:x-cast:com.google.cast.tp.deviceauth",
            payload_binary=b"\x12\x03abc",
        )

        self.assertEqual(
            decode_cast_frame(encode_cast_frame(original)[4:]),
            original,
        )


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run the tests and confirm the expected failure**

Run:

```powershell
python -m unittest discover -s tests -p "test_cast_v2_client.py" -v
```

Expected: import failure because `scripts.cast_v2_client` does not exist.

- [ ] **Step 3: Implement the framing module**

Create `scripts/cast_v2_client.py` with:

```python
from dataclasses import dataclass
import struct


@dataclass(frozen=True)
class CastFrame:
    source_id: str
    destination_id: str
    namespace: str
    payload_text: str | None = None
    payload_binary: bytes | None = None


class CastProtocolError(ValueError):
    pass


def encode_varint(value: int) -> bytes:
    if value < 0:
        raise ValueError("varint value must be non-negative")
    output = bytearray()
    while True:
        part = value & 0x7F
        value >>= 7
        if value:
            output.append(part | 0x80)
        else:
            output.append(part)
            return bytes(output)


def decode_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    shift = 0
    while offset < len(data):
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, offset
        shift += 7
        if shift >= 70:
            raise CastProtocolError("varint is too long")
    raise CastProtocolError("truncated varint")


def encode_length_field(field_number: int, value: bytes) -> bytes:
    return (
        encode_varint((field_number << 3) | 2)
        + encode_varint(len(value))
        + value
    )


def decode_length_fields(
    data: bytes,
) -> dict[int, list[tuple[int, object]]]:
    fields: dict[int, list[tuple[int, object]]] = {}
    offset = 0
    while offset < len(data):
        tag, offset = decode_varint(data, offset)
        field_number = tag >> 3
        wire_type = tag & 7
        if wire_type == 0:
            value, offset = decode_varint(data, offset)
        elif wire_type == 2:
            length, offset = decode_varint(data, offset)
            end = offset + length
            if end > len(data):
                raise CastProtocolError("truncated length-delimited field")
            value = data[offset:end]
            offset = end
        elif wire_type in (1, 5):
            length = 8 if wire_type == 1 else 4
            end = offset + length
            if end > len(data):
                raise CastProtocolError("truncated fixed-width field")
            value = data[offset:end]
            offset = end
        else:
            raise CastProtocolError(f"unsupported wire type {wire_type}")
        fields.setdefault(field_number, []).append((wire_type, value))
    return fields


def encode_cast_frame(frame: CastFrame) -> bytes:
    if (frame.payload_text is None) == (frame.payload_binary is None):
        raise CastProtocolError("frame requires exactly one payload")
    body = encode_varint((1 << 3) | 0) + encode_varint(0)
    body += encode_length_field(2, frame.source_id.encode("utf-8"))
    body += encode_length_field(3, frame.destination_id.encode("utf-8"))
    body += encode_length_field(4, frame.namespace.encode("utf-8"))
    if frame.payload_text is not None:
        body += encode_varint((5 << 3) | 0) + encode_varint(0)
        body += encode_length_field(6, frame.payload_text.encode("utf-8"))
    else:
        body += encode_varint((5 << 3) | 0) + encode_varint(1)
        body += encode_length_field(7, frame.payload_binary or b"")
    return struct.pack(">I", len(body)) + body


def decode_cast_frame(body: bytes) -> CastFrame:
    fields = decode_length_fields(body)
    try:
        source_id = fields[2][0][1].decode("utf-8")
        destination_id = fields[3][0][1].decode("utf-8")
        namespace = fields[4][0][1].decode("utf-8")
        payload_type = fields[5][0][1]
    except (KeyError, IndexError, AttributeError) as error:
        raise CastProtocolError("missing required Cast frame field") from error
    if payload_type == 0:
        if 6 not in fields:
            raise CastProtocolError("text frame lacks payload field")
        return CastFrame(
            source_id,
            destination_id,
            namespace,
            payload_text=fields[6][0][1].decode("utf-8"),
        )
    if payload_type == 1:
        if 7 not in fields:
            raise CastProtocolError("binary frame lacks payload field")
        return CastFrame(
            source_id,
            destination_id,
            namespace,
            payload_binary=bytes(fields[7][0][1]),
        )
    raise CastProtocolError(f"unsupported payload type {payload_type}")
```

The implementation must:

- write the four-byte big-endian body length;
- encode protocol version field 1 as zero;
- encode source, destination, and namespace as length-delimited fields;
- emit payload type 0 and UTF-8 field 6 for text;
- emit payload type 1 and bytes field 7 for binary;
- reject a frame with both or neither payload;
- reject malformed/truncated wire data instead of returning partial values.

- [ ] **Step 4: Run framing tests**

Run:

```powershell
python -m unittest discover -s tests -p "test_cast_v2_client.py" -v
```

Expected: all framing tests pass.

- [ ] **Step 5: Commit**

```powershell
git add tests/test_cast_v2_client.py scripts/cast_v2_client.py
git commit -m "test: add Cast V2 framing support" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

### Task 3: Add Device-Auth and Playback Client Assertions

**Files:**

- Modify: `tests/test_cast_v2_client.py`
- Modify: `scripts/cast_v2_client.py`

**Interfaces:**

- Consumes: `CastFrame` and framing functions from Task 2.
- Produces:
  - `CastV2Client.connect(host: str, port: int, timeout: float)`
  - `CastV2Client.verify_device_auth() -> None`
  - `CastV2Client.launch(app_id: str) -> str`
  - `CastV2Client.load_and_wait(stream_url: str, content_type: str) ->
    MediaStatus`
  - `verify_playback_advances(statuses: Sequence[MediaStatus]) -> None`
  - `MediaStatus(player_state: str, current_time: float, content_id: str,
    media_session_id: int)`

- [ ] **Step 1: Add failing client tests**

Append these tests to `tests/test_cast_v2_client.py`:

```python
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from scripts.cast_v2_client import (
    MediaStatus,
    encode_length_field,
    verify_device_auth_message,
    verify_playback_advances,
)


class PlaybackAssertionsTest(unittest.TestCase):
    def test_device_auth_signature_matches_tls_certificate(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        now = datetime.now(timezone.utc)
        cert = (
            x509.CertificateBuilder()
            .subject_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "E2E")])
            )
            .issuer_name(
                x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "E2E")])
            )
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=1))
            .not_valid_after(now + timedelta(days=1))
            .sign(key, hashes.SHA256())
        )
        cert_der = cert.public_bytes(serialization.Encoding.DER)
        signature = key.sign(cert_der, padding.PKCS1v15(), hashes.SHA256())
        auth_body = (
            encode_length_field(1, signature)
            + encode_length_field(2, cert_der)
        )
        auth_response = encode_length_field(2, auth_body)

        verify_device_auth_message(auth_response, cert_der)

    def test_playback_must_enter_playing_and_advance(self):
        statuses = [
            MediaStatus("BUFFERING", 0.0, "stream", 1),
            MediaStatus("PLAYING", 0.0, "stream", 1),
            MediaStatus("PLAYING", 1.6, "stream", 1),
        ]

        verify_playback_advances(statuses, "stream")

    def test_playback_rejects_non_advancing_status(self):
        statuses = [
            MediaStatus("PLAYING", 4.0, "stream", 1),
            MediaStatus("PLAYING", 4.0, "stream", 1),
        ]

        with self.assertRaises(AssertionError):
            verify_playback_advances(statuses, "stream")
```

- [ ] **Step 2: Run the client tests and confirm the new failures**

Run:

```powershell
python -m unittest discover -s tests -p "test_cast_v2_client.py" -v
```

Expected: import failures for `MediaStatus`,
`verify_device_auth_message`, and `verify_playback_advances`.

- [ ] **Step 3: Implement exact socket reads and protocol assertions**

In `scripts/cast_v2_client.py`:

```python
def recv_exact(sock, length: int) -> bytes:
    chunks = []
    remaining = length
    while remaining:
        chunk = sock.recv(remaining)
        if not chunk:
            raise CastProtocolError("Cast socket closed during a frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


@dataclass(frozen=True)
class MediaStatus:
    player_state: str
    current_time: float
    content_id: str
    media_session_id: int


def verify_device_auth_message(payload: bytes, peer_cert_der: bytes) -> None:
    outer = decode_length_fields(payload)
    if 2 not in outer:
        raise CastProtocolError("device-auth response is missing")
    response = decode_length_fields(bytes(outer[2][0][1]))
    signature = bytes(response[1][0][1])
    response_cert_der = bytes(response[2][0][1])
    if response_cert_der != peer_cert_der:
        raise CastProtocolError("device-auth certificate differs from TLS cert")
    certificate = x509.load_der_x509_certificate(response_cert_der)
    public_key = certificate.public_key()
    if not isinstance(public_key, rsa.RSAPublicKey):
        raise CastProtocolError("device-auth certificate is not RSA")
    public_key.verify(
        signature,
        peer_cert_der,
        padding.PKCS1v15(),
        hashes.SHA256(),
    )


def verify_playback_advances(
    statuses: Sequence[MediaStatus],
    content_id: str,
) -> None:
    matching = [status for status in statuses if status.content_id == content_id]
    playing = next(
        (status for status in matching if status.player_state == "PLAYING"),
        None,
    )
    if playing is None:
        raise AssertionError("media never entered PLAYING")
    if not any(
        status.player_state == "PLAYING"
        and status.current_time >= playing.current_time + 1.0
        for status in matching
        if status is not playing
    ):
        raise AssertionError("media currentTime did not advance")
```

- [ ] **Step 4: Implement CastV2Client**

Extend the imports with:

```python
import json
import socket
import ssl
import time
from collections.abc import Sequence

from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
```

Then add:

```python
class CastV2Client:
    def __init__(self, sock, peer_cert_der: bytes):
        self._socket = sock
        self._peer_cert_der = peer_cert_der
        self._request_id = 1
        self._sender_id = "sender-e2e"
        self._receiver_id = "receiver-0"
        self._transport_id = ""

    def _next_request_id(self) -> int:
        request_id = self._request_id
        self._request_id += 1
        return request_id

    def _send(self, frame: CastFrame) -> None:
        self._socket.sendall(encode_cast_frame(frame))

    def _receive_frame(self) -> CastFrame:
        length = struct.unpack(">I", recv_exact(self._socket, 4))[0]
        if length <= 0 or length > 1_048_576:
            raise CastProtocolError(f"invalid Cast frame length {length}")
        return decode_cast_frame(recv_exact(self._socket, length))

    def _send_json(self, destination: str, namespace: str, payload: dict) -> None:
        self._send(
            CastFrame(
                self._sender_id,
                destination,
                namespace,
                payload_text=json.dumps(payload, separators=(",", ":")),
            )
        )

    def _wait_json(
        self,
        namespace: str,
        request_id: int,
        timeout: float,
    ) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._socket.settimeout(max(0.1, deadline - time.monotonic()))
            try:
                frame = self._receive_frame()
            except socket.timeout:
                continue
            if frame.namespace != namespace or frame.payload_text is None:
                continue
            payload = json.loads(frame.payload_text)
            if payload.get("requestId") == request_id:
                return payload
        raise TimeoutError(
            f"timed out waiting for requestId={request_id} on {namespace}"
        )

    @classmethod
    def connect(cls, host: str, port: int, timeout: float = 10.0) -> "CastV2Client":
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        raw = socket.create_connection((host, port), timeout=timeout)
        sock = context.wrap_socket(raw, server_hostname=host)
        sock.settimeout(timeout)
        return cls(sock, sock.getpeercert(binary_form=True))

    def verify_device_auth(self) -> None:
        nonce = b"playlist-e2e-nonce"
        challenge = (
            encode_varint((1 << 3) | 0)
            + encode_varint(1)
            + encode_length_field(2, nonce)
            + encode_varint((3 << 3) | 0)
            + encode_varint(1)
        )
        self._send(
            CastFrame(
                self._sender_id,
                self._receiver_id,
                "urn:x-cast:com.google.cast.tp.deviceauth",
                payload_binary=encode_length_field(1, challenge),
            )
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            frame = self._receive_frame()
            if (
                frame.namespace
                == "urn:x-cast:com.google.cast.tp.deviceauth"
                and frame.payload_binary is not None
            ):
                verify_device_auth_message(
                    frame.payload_binary,
                    self._peer_cert_der,
                )
                return
        raise TimeoutError("timed out waiting for device-auth response")

    def launch(self, app_id: str = "94D6EAF4") -> str:
        self._send_json(
            self._receiver_id,
            "urn:x-cast:com.google.cast.tp.connection",
            {"type": "CONNECT", "origin": {}},
        )
        status_request_id = self._next_request_id()
        self._send_json(
            self._receiver_id,
            "urn:x-cast:com.google.cast.receiver",
            {"type": "GET_STATUS", "requestId": status_request_id},
        )
        self._wait_json(
            "urn:x-cast:com.google.cast.receiver",
            status_request_id,
            5.0,
        )

        launch_request_id = self._next_request_id()
        self._send_json(
            self._receiver_id,
            "urn:x-cast:com.google.cast.receiver",
            {
                "type": "LAUNCH",
                "requestId": launch_request_id,
                "appId": app_id,
            },
        )
        launch = self._wait_json(
            "urn:x-cast:com.google.cast.receiver",
            launch_request_id,
            5.0,
        )
        applications = launch.get("status", {}).get("applications", [])
        application = next(
            (
                item
                for item in applications
                if item.get("appId") == app_id
            ),
            None,
        )
        if application is None:
            raise CastProtocolError(
                f"LAUNCH did not report application {app_id}"
            )
        self._transport_id = str(application["transportId"])
        self._send_json(
            self._transport_id,
            "urn:x-cast:com.google.cast.tp.connection",
            {"type": "CONNECT", "origin": {}},
        )
        return self._transport_id

    def load_and_wait(
        self,
        stream_url: str,
        content_type: str,
        start_timeout: float = 30.0,
        advance_timeout: float = 10.0,
    ) -> MediaStatus:
        if not self._transport_id:
            raise CastProtocolError("LAUNCH must run before LOAD")
        load_request_id = self._next_request_id()
        self._send_json(
            self._transport_id,
            "urn:x-cast:com.google.cast.media",
            {
                "type": "LOAD",
                "requestId": load_request_id,
                "autoplay": True,
                "currentTime": 0.0,
                "media": {
                    "contentId": stream_url,
                    "contentType": content_type,
                    "streamType": "BUFFERED",
                },
            },
        )
        load_reply = self._wait_json(
            "urn:x-cast:com.google.cast.media",
            load_request_id,
            start_timeout,
        )
        statuses = self._parse_statuses(load_reply, stream_url)
        deadline = time.monotonic() + start_timeout + advance_timeout
        while time.monotonic() < deadline:
            request_id = self._next_request_id()
            self._send_json(
                self._transport_id,
                "urn:x-cast:com.google.cast.media",
                {"type": "GET_STATUS", "requestId": request_id},
            )
            reply = self._wait_json(
                "urn:x-cast:com.google.cast.media",
                request_id,
                min(5.0, max(0.1, deadline - time.monotonic())),
            )
            statuses.extend(self._parse_statuses(reply, stream_url))
            try:
                verify_playback_advances(statuses, stream_url)
                return statuses[-1]
            except AssertionError:
                time.sleep(0.5)
        verify_playback_advances(statuses, stream_url)
        raise CastProtocolError("unreachable playback assertion")

    @staticmethod
    def _parse_statuses(payload: dict, content_id: str) -> list[MediaStatus]:
        statuses = []
        for status in payload.get("status", []):
            media = status.get("media", {})
            if media.get("contentId") != content_id:
                continue
            statuses.append(
                MediaStatus(
                    str(status.get("playerState", "")),
                    float(status.get("currentTime", 0.0)),
                    str(media["contentId"]),
                    int(status.get("mediaSessionId", 0)),
                )
            )
        return statuses

    def close(self) -> None:
        self._socket.close()
```

Implementation requirements:

- `connect` uses `ssl.SSLContext(PROTOCOL_TLS_CLIENT)`,
  `check_hostname=False`, `CERT_NONE`, and records the peer certificate DER.
- `verify_device_auth` sends a binary AuthChallenge, receives the binary
  response, and verifies the RSA signature with the included leaf certificate
  and the peer TLS certificate exactly as `DeviceAuthHandler` signs it.
- `launch` waits for `RECEIVER_STATUS` with the same request ID, validates
  `appId`, and returns `transportId`.
- `launch` sends the transport `CONNECT` once and then returns.
- `load_and_wait` sends `LOAD`, polls `GET_STATUS`, and calls
  `verify_playback_advances`.
- All JSON waits ignore unrelated frames and fail only after the caller's
  bounded timeout.

- [ ] **Step 5: Run the unit tests**

Run:

```powershell
python -m unittest discover -s tests -p "test_cast_v2_client.py" -v
```

Expected: framing, auth, and playback assertion tests pass.

- [ ] **Step 6: Commit**

```powershell
git add tests/test_cast_v2_client.py scripts/cast_v2_client.py
git commit -m "test: add Cast E2E playback client" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

### Task 4: Resolve Playlist Entries and Parse E2E Configuration

**Files:**

- Create: `tests/test_youtube_playlist_e2e.py`
- Create: `scripts/youtube_playlist_e2e.py`

**Interfaces:**

- Consumes: `.env`, command-line overrides, and `yt_dlp`.
- Produces:
  - `E2EConfig(serial, host, playlist_url, item_count, repo_root)`
  - `PlaylistItem(index, title, stream_url, content_type)`
  - `load_e2e_config(args: argparse.Namespace) -> E2EConfig`
  - `resolve_playlist(url: str, item_count: int) -> list[PlaylistItem]`

- [ ] **Step 1: Write the failing configuration and resolver tests**

Create `tests/test_youtube_playlist_e2e.py`:

```python
import tempfile
import unittest
from subprocess import CompletedProcess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.youtube_playlist_e2e import (
    E2EConfigurationError,
    PlaylistResolutionError,
    load_dotenv,
    load_e2e_config,
    resolve_playlist,
)


class DotenvTest(unittest.TestCase):
    def test_loads_quoted_values_and_ignores_comments(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                "ANDROID_SERIAL=\"192.168.50.132:5555\"\\n"
                "# comment\\n"
                "YOUTUBE_PLAYLIST_ITEMS=2\\n",
                encoding="utf-8",
            )

            self.assertEqual(
                load_dotenv(env_file),
                {
                    "ANDROID_SERIAL": "192.168.50.132:5555",
                    "YOUTUBE_PLAYLIST_ITEMS": "2",
                },
            )

    def test_rejects_missing_playlist_url(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                "ANDROID_SERIAL=192.168.50.132:5555\n",
                encoding="utf-8",
            )
            args = SimpleNamespace(
                env_file=str(env_file),
                serial=None,
                host=None,
                playlist=None,
                items=None,
            )

            with self.assertRaisesRegex(
                E2EConfigurationError,
                "YOUTUBE_PLAYLIST_URL",
            ):
                load_e2e_config(args)

    def test_rejects_non_positive_playlist_item_count(self):
        with tempfile.TemporaryDirectory() as directory:
            env_file = Path(directory) / ".env"
            env_file.write_text(
                "ANDROID_SERIAL=192.168.50.132:5555\n"
                "YOUTUBE_PLAYLIST_URL=https://youtube.invalid/list\n"
                "YOUTUBE_PLAYLIST_ITEMS=0\n",
                encoding="utf-8",
            )
            args = SimpleNamespace(
                env_file=str(env_file),
                serial=None,
                host=None,
                playlist=None,
                items=None,
            )

            with self.assertRaisesRegex(
                E2EConfigurationError,
                "greater than zero",
            ):
                load_e2e_config(args)


class PlaylistResolverTest(unittest.TestCase):
    def test_resolves_requested_number_of_progressive_entries(self):
        fake_result = {
            "entries": [
                {
                    "title": "Spring",
                    "url": "https://media.invalid/spring.mp4?sig=secret-one",
                    "ext": "mp4",
                    "vcodec": "h264",
                    "acodec": "aac",
                },
                {
                    "title": "Sintel",
                    "url": "https://media.invalid/sintel.mp4?sig=secret-two",
                    "ext": "mp4",
                    "vcodec": "h264",
                    "acodec": "aac",
                },
            ]
        }

        with patch(
            "scripts.youtube_playlist_e2e.YoutubeDL"
        ) as downloader_type:
            downloader_type.return_value.__enter__.return_value.extract_info.return_value = (
                fake_result
            )
            items = resolve_playlist("https://youtube.invalid/playlist", 2)

        self.assertEqual([item.title for item in items], ["Spring", "Sintel"])
        self.assertEqual([item.content_type for item in items], [
            "video/mp4",
            "video/mp4",
        ])

    def test_rejects_too_few_playable_entries(self):
        with patch(
            "scripts.youtube_playlist_e2e.YoutubeDL"
        ) as downloader_type:
            downloader_type.return_value.__enter__.return_value.extract_info.return_value = {
                "entries": [{"title": "Unavailable", "url": None}]
            }

            with self.assertRaises(PlaylistResolutionError):
                resolve_playlist("https://youtube.invalid/playlist", 2)

    def test_reports_missing_yt_dlp_dependency(self):
        with patch("scripts.youtube_playlist_e2e.YoutubeDL", None):
            with self.assertRaisesRegex(
                PlaylistResolutionError,
                "requirements-dev.txt",
            ):
                resolve_playlist("https://youtube.invalid/playlist", 2)
```

- [ ] **Step 2: Run the tests and confirm the module is missing**

Run:

```powershell
python -m unittest discover -s tests -p "test_youtube_playlist_e2e.py" -v
```

Expected: import failure because
`scripts.youtube_playlist_e2e` does not exist.

- [ ] **Step 3: Implement `.env` parsing and required configuration**

Create `scripts/youtube_playlist_e2e.py` with explicit configuration
exceptions:

```python
import argparse
import re
import ssl
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

try:
    from yt_dlp import YoutubeDL
except ModuleNotFoundError:
    YoutubeDL = None

from scripts.cast_v2_client import (
    CastProtocolError,
    CastV2Client,
)


@dataclass(frozen=True)
class E2EConfig:
    serial: str
    host: str
    playlist_url: str
    item_count: int
    repo_root: Path


@dataclass(frozen=True)
class PlaylistItem:
    index: int
    title: str
    stream_url: str
    content_type: str


class E2EConfigurationError(RuntimeError):
    pass


class PlaylistResolutionError(RuntimeError):
    pass


def load_dotenv(path: Path) -> dict[str, str]:
    if not path.is_file():
        raise E2EConfigurationError(f"missing environment file: {path}")
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(
        path.read_text(encoding="utf-8").splitlines(),
        start=1,
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise E2EConfigurationError(
                f"{path}:{line_number}: expected KEY=VALUE"
            )
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key.replace("_", "a").isalnum():
            raise E2EConfigurationError(
                f"{path}:{line_number}: invalid key {key!r}"
            )
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key] = value
    return values


def load_e2e_config(args) -> E2EConfig:
    env = load_dotenv(Path(args.env_file))
    serial = args.serial or env.get("ANDROID_SERIAL", "")
    playlist_url = args.playlist or env.get("YOUTUBE_PLAYLIST_URL", "")
    raw_item_count = args.items or env.get("YOUTUBE_PLAYLIST_ITEMS", "2")
    if not serial:
        raise E2EConfigurationError("ANDROID_SERIAL is required")
    if not playlist_url:
        raise E2EConfigurationError("YOUTUBE_PLAYLIST_URL is required")
    try:
        item_count = int(raw_item_count)
    except ValueError as error:
        raise E2EConfigurationError(
            "YOUTUBE_PLAYLIST_ITEMS must be an integer"
        ) from error
    if item_count <= 0:
        raise E2EConfigurationError(
            "YOUTUBE_PLAYLIST_ITEMS must be greater than zero"
        )
    host = args.host
    if not host:
        serial_host, separator, serial_port = serial.rpartition(":")
        if not separator or not serial_port.isdigit() or not serial_host:
            raise E2EConfigurationError(
                "ANDROID_SERIAL is not a host:port target; pass --host"
            )
        host = serial_host
    return E2EConfig(
        serial=serial,
        host=host,
        playlist_url=playlist_url,
        item_count=item_count,
        repo_root=Path(__file__).resolve().parents[1],
    )
```

Rules:

- command-line values override `.env`;
- `ANDROID_SERIAL` and `YOUTUBE_PLAYLIST_URL` are required;
- `YOUTUBE_PLAYLIST_ITEMS` must be an integer greater than zero;
- derive `host` from a network serial such as `192.168.50.132:5555`;
- reject a USB-only serial with a clear instruction to pass `--host`;
- accept exactly matching keys but do not parse or execute shell syntax.

- [ ] **Step 4: Implement playlist resolution**

Use:

```python
from yt_dlp import YoutubeDL

FORMAT = (
    "best[ext=mp4][vcodec!=none][acodec!=none]/"
    "best[ext=webm][vcodec!=none][acodec!=none]"
)

def resolve_playlist(url: str, item_count: int) -> list[PlaylistItem]:
    if YoutubeDL is None:
        raise PlaylistResolutionError(
            "yt-dlp is unavailable; install requirements-dev.txt"
        )
    options = {
        "format": FORMAT,
        "skip_download": True,
        "quiet": True,
        "no_warnings": True,
        "playlistend": item_count,
    }
    try:
        with YoutubeDL(options) as downloader:
            result = downloader.extract_info(url, download=False)
    except Exception as error:
        raise PlaylistResolutionError(
            "yt-dlp could not extract the configured playlist"
        ) from error

    entries = result.get("entries") if isinstance(result, dict) else None
    if entries is None:
        entries = [result]
    items: list[PlaylistItem] = []
    for index, entry in enumerate(entries, start=1):
        if entry is None:
            raise PlaylistResolutionError(
                f"playlist entry {index} is unavailable"
            )
        if (
            not entry.get("url")
            or not entry.get("title")
            or entry.get("vcodec") in (None, "none")
            or entry.get("acodec") in (None, "none")
        ):
            raise PlaylistResolutionError(
                f"playlist entry {index} has no progressive A/V stream"
            )
        extension = str(entry.get("ext", "")).lower()
        content_types = {
            "mp4": "video/mp4",
            "webm": "video/webm",
        }
        if extension not in content_types:
            raise PlaylistResolutionError(
                f"playlist entry {index} uses unsupported format {extension}"
            )
        items.append(
            PlaylistItem(
                index=index,
                title=str(entry["title"]),
                stream_url=str(entry["url"]),
                content_type=content_types[extension],
            )
        )
        if len(items) == item_count:
            break
    if len(items) != item_count:
        raise PlaylistResolutionError(
            f"playlist yielded {len(items)} playable entries; "
            f"expected {item_count}"
        )
    return items
```

Do not include `stream_url` in exception messages or normal output.

- [ ] **Step 5: Run the configuration and resolver tests**

Run:

```powershell
python -m unittest discover -s tests -p "test_youtube_playlist_e2e.py" -v
```

Expected: all configuration and resolver tests pass.

- [ ] **Step 6: Commit**

```powershell
git add tests/test_youtube_playlist_e2e.py scripts/youtube_playlist_e2e.py
git commit -m "test: resolve YouTube playlists for E2E" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

### Task 5: Orchestrate Device Launch, Playback, and Log Verification

**Files:**

- Modify: `tests/test_youtube_playlist_e2e.py`
- Modify: `scripts/youtube_playlist_e2e.py`

**Interfaces:**

- Consumes: `E2EConfig`, `PlaylistItem`, `CastV2Client`.
- Produces:
  - `run_adb(serial: str, *args: str) -> str`
  - `prepare_device(config: E2EConfig) -> None`
  - `assert_no_fatal_logs(logs: str) -> None`
  - `run_e2e(config: E2EConfig) -> None`
  - command-line `main() -> int`

- [ ] **Step 1: Add failing device orchestration tests**

Append:

```python
from unittest.mock import Mock, call

from scripts.youtube_playlist_e2e import (
    E2EConfig,
    E2EDeviceError,
    PlaylistItem,
    assert_no_fatal_logs,
    connect_device,
    run_e2e,
)


class DeviceEvidenceTest(unittest.TestCase):
    def test_clean_logcat_has_no_fatal_events(self):
        assert_no_fatal_logs(
            "D/CastV2Server: Client connected\\n"
            "D/CastProtocol: Media: LOAD\\n"
        )

    def test_logcat_rejects_exoplayer_failure(self):
        with self.assertRaises(AssertionError):
            assert_no_fatal_logs(
                "12-25 15:00:00.000 "
                "E/ExoPlayerImplInternal( 8731): Playback error\\n"
            )


class DeviceConnectionTest(unittest.TestCase):
    def test_rejects_an_unauthorized_adb_target(self):
        with patch(
            "scripts.youtube_playlist_e2e.subprocess.run",
            return_value=CompletedProcess(
                ["adb", "connect"], 0, "connected\n", ""
            ),
        ), patch(
            "scripts.youtube_playlist_e2e.run_adb",
            return_value="unauthorized",
        ):
            with self.assertRaisesRegex(E2EDeviceError, "not authorized"):
                connect_device("192.168.50.132:5555")


class E2ERunTest(unittest.TestCase):
    def test_builds_cast_sequence_for_each_playlist_item(self):
        config = E2EConfig(
            serial="192.168.50.132:5555",
            host="192.168.50.132",
            playlist_url="https://youtube.invalid/playlist",
            item_count=2,
            repo_root=Path("."),
        )
        items = [
            PlaylistItem(1, "First", "https://media.invalid/1.mp4", "video/mp4"),
            PlaylistItem(2, "Second", "https://media.invalid/2.mp4", "video/mp4"),
        ]
        client = Mock()
        client.launch.return_value = "transport-0"

        with patch(
            "scripts.youtube_playlist_e2e.run_adb"
        ) as adb, patch(
            "scripts.youtube_playlist_e2e.connect_device"
        ) as connect_device, patch(
            "scripts.youtube_playlist_e2e.resolve_playlist",
            return_value=items,
        ), patch(
            "scripts.youtube_playlist_e2e.CastV2Client.connect",
            return_value=client,
        ), patch(
            "scripts.youtube_playlist_e2e.collect_device_logs",
            return_value="D/CastProtocol: Media: LOAD\\n",
        ):
            run_e2e(config)

        self.assertEqual(client.load_and_wait.call_count, 2)
        client.load_and_wait.assert_has_calls(
            [
                call("https://media.invalid/1.mp4", "video/mp4"),
                call("https://media.invalid/2.mp4", "video/mp4"),
            ]
        )
        connect_device.assert_called_once_with(config.serial)
        client.verify_device_auth.assert_called_once_with()
        client.launch.assert_called_once_with("94D6EAF4")
        self.assertIn(
            call("192.168.50.132:5555", "shell", "am", "force-stop",
                 "cz.blackhex.castreceiver"),
            adb.mock_calls,
        )
```

- [ ] **Step 2: Run the tests and confirm orchestration is missing**

Run:

```powershell
python -m unittest discover -s tests -p "test_youtube_playlist_e2e.py" -v
```

Expected: import failures for the device orchestration interfaces.

- [ ] **Step 3: Implement ADB and device setup**

Add:

```python
class E2EDeviceError(RuntimeError):
    pass


class E2EPlaybackFailure(RuntimeError):
    def __init__(self, phase: str, detail: str):
        self.phase = phase
        super().__init__(detail)


def run_adb(serial: str, *args: str) -> str:
    completed = subprocess.run(
        ["adb", "-s", serial, *args],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise E2EDeviceError(
            f"adb {' '.join(args)} failed: {output[:300]}"
        )
    return completed.stdout.strip()


def connect_device(serial: str) -> None:
    completed = subprocess.run(
        ["adb", "connect", serial],
        check=False,
        capture_output=True,
        text=True,
        timeout=15,
    )
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise E2EDeviceError(f"cannot connect to {serial}: {output[:200]}")
    state = run_adb(serial, "get-state")
    if state != "device":
        raise E2EDeviceError(
            f"{serial} is not authorized and ready; state={state!r}"
        )


def prepare_device(config: E2EConfig) -> None:
    connect_device(config.serial)
    run_adb(config.serial, "logcat", "-c")
    run_adb(
        config.serial,
        "shell",
        "am",
        "force-stop",
        "cz.blackhex.castreceiver",
    )
    run_adb(
        config.serial,
        "shell",
        "am",
        "start",
        "-n",
        "cz.blackhex.castreceiver/.CastActivity",
    )


def connect_cast_client(config: E2EConfig) -> CastV2Client:
    deadline = time.monotonic() + 30.0
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            return CastV2Client.connect(config.host, 8009, timeout=3.0)
        except (OSError, TimeoutError, ssl.SSLError) as error:
            last_error = error
            time.sleep(0.5)
    raise E2EDeviceError(
        f"Cast port 8009 did not become ready: {last_error}"
    )
```

`run_adb` must:

- run `adb connect <serial>` before serial-specific commands;
- require `get-state` to return `device`;
- print actionable authorization/connection errors;
- never use name-based device selection.

`prepare_device` must execute in this order:

1. connect and verify the target;
2. `logcat -c`;
3. force-stop `cz.blackhex.castreceiver`;
4. start `cz.blackhex.castreceiver/.CastActivity`.

After device preparation, `connect_cast_client` retries only socket/TLS
connection failures for 30 seconds.

- [ ] **Step 4: Implement playback and evidence verification**

Add:

```python
def collect_device_logs(serial: str) -> str:
    return run_adb(
        serial,
        "logcat",
        "-d",
        "-v",
        "time",
        "CastService:D",
        "CastDiscovery:D",
        "CastV2Server:D",
        "CastActivity:D",
        "CastProtocol:D",
        "DeviceAuth:D",
        "ExoPlayerImplInternal:E",
        "AndroidRuntime:E",
        "*:S",
    )


FATAL_LOG_PATTERNS = (
    r"E/CastV2Server.*Server error",
    r"E/ExoPlayerImplInternal.*Playback error",
    r"FATAL EXCEPTION",
    r"Process cz\.blackhex\.castreceiver has died",
)


def assert_no_fatal_logs(logs: str) -> None:
    matches = [
        pattern
        for pattern in FATAL_LOG_PATTERNS
        if re.search(pattern, logs)
    ]
    if matches:
        raise AssertionError(
            "fatal device log detected: " + ", ".join(matches)
        )


def run_e2e(config: E2EConfig) -> None:
    try:
        items = resolve_playlist(config.playlist_url, config.item_count)
    except PlaylistResolutionError as error:
        raise E2EPlaybackFailure("playlist", str(error)) from error

    try:
        prepare_device(config)
        client = connect_cast_client(config)
    except (E2EDeviceError, OSError, TimeoutError, ssl.SSLError) as error:
        raise E2EPlaybackFailure("device", str(error)) from error

    try:
        try:
            client.verify_device_auth()
            client.launch("94D6EAF4")
        except (
            AssertionError,
            CastProtocolError,
            OSError,
            TimeoutError,
            ssl.SSLError,
        ) as error:
            raise E2EPlaybackFailure("protocol", str(error)) from error
        for item in items:
            print(
                f"[{item.index}/{len(items)}] {item.title}",
                flush=True,
            )
            try:
                client.load_and_wait(item.stream_url, item.content_type)
            except (AssertionError, CastProtocolError, TimeoutError) as error:
                raise E2EPlaybackFailure(
                    f"item-{item.index}",
                    str(error),
                ) from error
        try:
            assert_no_fatal_logs(collect_device_logs(config.serial))
        except (AssertionError, E2EDeviceError) as error:
            raise E2EPlaybackFailure("device-logs", str(error)) from error
    finally:
        client.close()
```

- [ ] **Step 5: Implement command-line entry point**

Add these arguments:

```python
--env-file
--serial
--host
--playlist
--items
```

Implement:

```python
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("--env-file", default=".env")
    parser.add_argument("--serial")
    parser.add_argument("--host")
    parser.add_argument("--playlist")
    parser.add_argument("--items", type=int)
    return parser


def main() -> int:
    parser = build_parser()
    try:
        config = load_e2e_config(parser.parse_args())
        run_e2e(config)
    except (E2EConfigurationError, E2EPlaybackFailure) as error:
        phase = getattr(error, "phase", "configuration")
        print(f"E2E FAILED: {phase}: {error}", file=sys.stderr)
        return 1
    print(
        f"E2E PASSED: {config.item_count} playlist items advanced "
        f"on {config.serial}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

The output must never include `stream_url` or `yt-dlp` request signatures.

- [ ] **Step 6: Run the full unit suite**

Run:

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
```

Expected: all host-side tests pass.

- [ ] **Step 7: Commit**

```powershell
git add tests/test_youtube_playlist_e2e.py scripts/youtube_playlist_e2e.py
git commit -m "test: add YouTube playlist device E2E runner" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

### Task 6: Add the VS Code Task and User Documentation

**Files:**

- Modify: `.vscode/tasks.json`
- Modify: `README.md`

**Interfaces:**

- Consumes: `Deploy/Install/Debug` and
  `scripts/youtube_playlist_e2e.py`.
- Produces: `Test/E2E YouTube Playlist/Debug` in the task palette.

- [ ] **Step 1: Add the E2E task**

Append this task to `.vscode/tasks.json`:

```json
{
  "label": "Test/E2E YouTube Playlist/Debug",
  "type": "shell",
  "command": "python",
  "args": [
    "${workspaceFolder}\\scripts\\youtube_playlist_e2e.py"
  ],
  "options": {
    "cwd": "${workspaceFolder}"
  },
  "dependsOrder": "sequence",
  "dependsOn": "Deploy/Install/Debug",
  "problemMatcher": [],
  "group": {
    "kind": "test"
  }
}
```

The dependent `Deploy/Install/Debug` task continues to pin JDK 21. No Android
source or Gradle task is duplicated in the E2E task.

- [ ] **Step 2: Document setup and failure semantics**

Add a README section under build/test/install that contains:

```powershell
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
```

Document:

- `ANDROID_SERIAL`;
- `YOUTUBE_PLAYLIST_URL`;
- `YOUTUBE_PLAYLIST_ITEMS`;
- the `Test/E2E YouTube Playlist/Debug` task;
- that the test uses direct URLs and not the YouTube sender app;
- that the task leaves the final playlist item playing.

- [ ] **Step 3: Validate task configuration**

Run:

```powershell
$tasks = Get-Content -Raw .vscode/tasks.json | ConvertFrom-Json
$e2e = $tasks.tasks | Where-Object label -eq 'Test/E2E YouTube Playlist/Debug'
if (-not $e2e) { throw 'E2E task missing' }
if ($e2e.dependsOn -ne 'Deploy/Install/Debug') { throw 'Wrong dependency' }
if ($e2e.label.Split('/').Count -ne 3) { throw 'Task naming mismatch' }
python -m unittest discover -s tests -p "test_*.py" -v
```

Expected: task JSON checks and all host-side tests pass.

- [ ] **Step 4: Commit**

```powershell
git add .vscode/tasks.json README.md
git commit -m "chore: add YouTube playlist E2E task" -m "Co-authored-by: Copilot <223556219+Copilot@users.noreply.github.com>"
```

### Task 7: Verify the Real Echo Show E2E Run

**Files:**

- No new committed files required.
- May modify the files from Tasks 2-6 only when the device test exposes a
  reproducible bug.

**Interfaces:**

- Consumes: the committed VS Code task, physical `ANDROID_SERIAL`, installed
  dev dependencies, and public Blender playlist.
- Produces: a passing device run with exact protocol and playback evidence.

- [ ] **Step 1: Prepare local configuration without committing it**

Ensure the gitignored `.env` has:

```dotenv
ANDROID_SERIAL=<authorized Echo Show ADB serial>
YOUTUBE_PLAYLIST_URL=https://www.youtube.com/playlist?list=PLav47HAVZMjnTFVZL-aImCQIC0uLZtNCz
YOUTUBE_PLAYLIST_ITEMS=2
```

Do not add `.env` to Git.

- [ ] **Step 2: Run the VS Code-equivalent task chain**

Run:

```powershell
python -m unittest discover -s tests -p "test_*.py" -v
pwsh -NoProfile -File scripts/run-device-task.ps1 -Operation Install -Variant Debug
python scripts/youtube_playlist_e2e.py
```

Expected:

- Gradle installs the Debug APK on exactly one authorized device.
- the receiver process starts;
- `yt-dlp` resolves two entries;
- each title is printed once without its stream URL;
- each item reaches `PLAYING`;
- each item's `currentTime` advances by at least one second;
- the final line is `E2E PASSED: 2 playlist items advanced on <serial>`.

- [ ] **Step 3: Independently verify device evidence**

Run:

```powershell
$serial = (Get-Content .env |
  Where-Object { $_ -match '^ANDROID_SERIAL=' } |
  Select-Object -First 1).Split('=', 2)[1]
adb -s $serial shell pidof cz.blackhex.castreceiver
adb -s $serial shell dumpsys activity activities |
  Select-String 'cz.blackhex.castreceiver/.CastActivity'
adb -s $serial logcat -d -v time `
  CastService:D CastDiscovery:D CastV2Server:D CastActivity:D `
  CastProtocol:D DeviceAuth:D ExoPlayerImplInternal:E AndroidRuntime:E *:S
```

Verify exact evidence:

- `CastV2 TLS server listening on port 8009`;
- `TLS handshake completed`;
- two `Media: LOAD` log lines;
- two `Intent LOAD` log lines;
- no `Playback error`, `Server error`, `FATAL EXCEPTION`, or dead process.

- [ ] **Step 4: Fix only a device-proven root cause**

If the real run fails, do not weaken the assertions. Reproduce the exact
failure, trace it through playlist extraction, Cast protocol, ExoPlayer, or
ADB, add the smallest regression test possible, implement one fix, rerun the
unit suite, rerun the device E2E, and commit that fix separately.

- [ ] **Step 5: Final verification and status**

Run:

```powershell
git --no-pager diff --check
python -m unittest discover -s tests -p "test_*.py" -v
git --no-pager status --short --branch
```

Expected: unit tests pass and the worktree contains no uncommitted files after
all feature commits.
