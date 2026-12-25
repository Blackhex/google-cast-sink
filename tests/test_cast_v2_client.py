from datetime import datetime, timedelta, timezone
import json
import socket
import struct
import unittest
from unittest.mock import patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from scripts.cast_v2_client import (
    CastFrame,
    CastProtocolError,
    CastV2Client,
    MediaStatus,
    decode_cast_frame,
    encode_cast_frame,
    encode_length_field,
    encode_varint,
    verify_device_auth_message,
    verify_playback_advances,
)


class _FakeClock:
    def __init__(self):
        self.now = 0.0

    def monotonic(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class _ScriptedSocket:
    def __init__(
        self,
        incoming: bytes,
        *,
        clock: _FakeClock | None = None,
        chunk_delay: float = 0.0,
        max_chunk: int | None = None,
    ):
        self._incoming = incoming
        self._offset = 0
        self._clock = clock
        self._chunk_delay = chunk_delay
        self._max_chunk = max_chunk
        self.timeout = None
        self.sent = []

    def settimeout(self, timeout):
        self.timeout = timeout

    def recv(self, length):
        if self._offset == len(self._incoming):
            return b""
        if self._clock is not None:
            if self.timeout is not None and self._chunk_delay > self.timeout:
                self._clock.advance(self.timeout)
                raise socket.timeout()
            self._clock.advance(self._chunk_delay)
        if self._max_chunk is not None:
            length = min(length, self._max_chunk)
        end = min(self._offset + length, len(self._incoming))
        chunk = self._incoming[self._offset:end]
        self._offset = end
        return chunk

    def sendall(self, data):
        self.sent.append(data)

    def close(self):
        pass


def _wire_frame(
    *,
    payload_text=None,
    payload_binary=None,
    namespace=None,
    source_id="receiver-0",
    destination_id="sender-e2e",
):
    return encode_cast_frame(
        CastFrame(
            source_id=source_id,
            destination_id=destination_id,
            namespace=namespace or (
                "urn:x-cast:com.google.cast.receiver"
                if payload_text is not None
                else "urn:x-cast:com.google.cast.tp.deviceauth"
            ),
            payload_text=payload_text,
            payload_binary=payload_binary,
        )
    )


def _playing(position, *, session_id=7, content_id="stream"):
    return {
        "playerState": "PLAYING",
        "mediaSessionId": session_id,
        "currentTime": position,
        "media": {"contentId": content_id},
    }


def _media_reply(request_id, *statuses, kind="MEDIA_STATUS", **address):
    return _wire_frame(
        source_id=address.pop("source_id", "transport-0"),
        namespace="urn:x-cast:com.google.cast.media",
        payload_text=json.dumps({
            "type": kind, "requestId": request_id, "status": statuses,
        }),
        **address,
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

    def test_encode_requires_exactly_one_payload(self):
        frame_fields = {
            "source_id": "sender-e2e",
            "destination_id": "receiver-0",
            "namespace": "urn:x-cast:com.google.cast.receiver",
        }

        for frame in (
            CastFrame(**frame_fields),
            CastFrame(**frame_fields, payload_text="{}", payload_binary=b"x"),
        ):
            with self.subTest(frame=frame):
                with self.assertRaisesRegex(
                    CastProtocolError,
                    "exactly one payload",
                ):
                    encode_cast_frame(frame)

    def test_decode_rejects_truncated_frame(self):
        frame = CastFrame(
            source_id="sender-e2e",
            destination_id="receiver-0",
            namespace="urn:x-cast:com.google.cast.receiver",
            payload_text="{}",
        )
        body = encode_cast_frame(frame)[4:]

        with self.assertRaisesRegex(CastProtocolError, "truncated"):
            decode_cast_frame(body[:-1])

    def test_decode_requires_protocol_version_zero(self):
        frame = CastFrame(
            source_id="sender-e2e",
            destination_id="receiver-0",
            namespace="urn:x-cast:com.google.cast.receiver",
            payload_text="{}",
        )
        body = encode_cast_frame(frame)[4:]
        invalid_versions = {
            "missing": body[2:],
            "nonzero": body[:1] + b"\x01" + body[2:],
        }

        for case, malformed_body in invalid_versions.items():
            with self.subTest(case=case):
                with self.assertRaises(CastProtocolError):
                    decode_cast_frame(malformed_body)

    def test_decode_rejects_duplicate_protocol_version(self):
        frame = CastFrame(
            source_id="sender-e2e",
            destination_id="receiver-0",
            namespace="urn:x-cast:com.google.cast.receiver",
            payload_text="{}",
        )
        body = encode_cast_frame(frame)[4:]

        with self.assertRaisesRegex(CastProtocolError, "protocol version"):
            decode_cast_frame(body + b"\x08\x01")

    def test_decode_rejects_field_zero(self):
        frame = CastFrame(
            source_id="sender-e2e",
            destination_id="receiver-0",
            namespace="urn:x-cast:com.google.cast.receiver",
            payload_text="{}",
        )
        body = encode_cast_frame(frame)[4:]

        with self.assertRaises(CastProtocolError):
            decode_cast_frame(body + b"\x00\x00")

    def test_decode_rejects_overflowed_varint(self):
        frame = CastFrame(
            source_id="sender-e2e",
            destination_id="receiver-0",
            namespace="urn:x-cast:com.google.cast.receiver",
            payload_text="{}",
        )
        body = encode_cast_frame(frame)[4:]
        overflowed_uint64 = b"\x80" * 9 + b"\x02"

        with self.assertRaises(CastProtocolError):
            decode_cast_frame(body + b"\x40" + overflowed_uint64)

    def test_decode_rejects_binary_payload_with_wrong_wire_type(self):
        payload = b"\x12\x03abc"
        frame = CastFrame(
            source_id="sender-e2e",
            destination_id="receiver-0",
            namespace="urn:x-cast:com.google.cast.tp.deviceauth",
            payload_binary=payload,
        )
        body = bytearray(encode_cast_frame(frame)[4:])
        body[-len(payload) - 2] = 0x38

        with self.assertRaisesRegex(CastProtocolError, "wire type"):
            decode_cast_frame(bytes(body))


class PlaybackAssertionsTest(unittest.TestCase):
    def test_partial_frames_cannot_extend_wait_deadlines(self):
        scenarios = (
            (
                "json",
                _wire_frame(
                    payload_text=json.dumps(
                        {"type": "RECEIVER_STATUS", "requestId": 1}
                    )
                ),
                1.0,
            ),
            (
                "device-auth",
                _wire_frame(payload_binary=b"x" * 100),
                10.0,
            ),
        )

        for operation, incoming, timeout in scenarios:
            with self.subTest(operation=operation):
                clock = _FakeClock()
                sock = _ScriptedSocket(
                    incoming,
                    clock=clock,
                    chunk_delay=0.2,
                    max_chunk=1,
                )
                client = CastV2Client(sock, b"")
                with patch(
                    "scripts.cast_v2_client.time.monotonic",
                    side_effect=clock.monotonic,
                ):
                    with self.assertRaises(TimeoutError):
                        if operation == "json":
                            client._wait_json(
                                "receiver-0",
                                "urn:x-cast:com.google.cast.receiver",
                                1,
                                timeout,
                            )
                        else:
                            client.verify_device_auth()
                self.assertLessEqual(clock.now, timeout)

    def test_launch_requires_receiver_status_and_transport_id(self):
        app_id = "94D6EAF4"
        valid_initial = {
            "type": "RECEIVER_STATUS",
            "requestId": 1,
            "status": {"applications": []},
        }
        valid_application = {
            "appId": app_id,
            "transportId": "transport-1",
        }
        valid_launch = {
            "type": "RECEIVER_STATUS",
            "requestId": 2,
            "status": {"applications": [valid_application]},
        }
        cases = (
            (
                "initial response type",
                {**valid_initial, "type": "LAUNCH_ERROR"},
                valid_launch,
            ),
            (
                "launch response type",
                valid_initial,
                {**valid_launch, "type": "LAUNCH_ERROR"},
            ),
            (
                "missing transportId",
                valid_initial,
                {
                    **valid_launch,
                    "status": {"applications": [{"appId": app_id}]},
                },
            ),
            (
                "null transportId",
                valid_initial,
                {
                    **valid_launch,
                    "status": {
                        "applications": [
                            {"appId": app_id, "transportId": None}
                        ]
                    },
                },
            ),
        )

        for case, initial, launch in cases:
            with self.subTest(case=case):
                incoming = b"".join(
                    _wire_frame(payload_text=json.dumps(payload))
                    for payload in (initial, launch)
                )
                client = CastV2Client(_ScriptedSocket(incoming), b"")

                with self.assertRaises(CastProtocolError):
                    client.launch(app_id)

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

        corrupted = bytes([signature[0] ^ 1]) + signature[1:]
        invalid_response = encode_length_field(
            2, encode_length_field(1, corrupted) + encode_length_field(2, cert_der)
        )
        with self.assertRaises(CastProtocolError):
            verify_device_auth_message(invalid_response, cert_der)

    def test_device_auth_rejects_missing_or_wrong_wire_type_fields(self):
        huge_varint = encode_varint(2**64 - 1)
        signature_as_varint = encode_varint((1 << 3) | 0) + huge_varint
        certificate_as_varint = encode_varint((2 << 3) | 0) + huge_varint
        cases = (
            (
                "response wrong wire type",
                encode_varint((2 << 3) | 0) + huge_varint,
            ),
            (
                "missing signature",
                encode_length_field(
                    2,
                    encode_length_field(2, b"peer"),
                ),
            ),
            (
                "missing certificate",
                encode_length_field(
                    2,
                    encode_length_field(1, b"signature"),
                ),
            ),
            (
                "signature wrong wire type",
                encode_length_field(
                    2,
                    signature_as_varint
                    + encode_length_field(2, b"peer"),
                ),
            ),
            (
                "certificate wrong wire type",
                encode_length_field(
                    2,
                    encode_length_field(1, b"signature")
                    + certificate_as_varint,
                ),
            ),
        )

        for case, payload in cases:
            with self.subTest(case=case):
                with self.assertRaises(CastProtocolError):
                    verify_device_auth_message(payload, b"peer")

    def test_playback_must_enter_playing_and_advance(self):
        statuses = [
            MediaStatus("BUFFERING", 0.0, "stream", 1),
            MediaStatus("PLAYING", 0.0, "stream", 1),
            MediaStatus("PLAYING", 1.6, "stream", 1),
        ]

        verify_playback_advances(statuses, "stream")

    def test_playback_rejects_non_advancing_status(self):
        for position in (4.0, 1e20):
            with self.subTest(position=position):
                statuses = [
                    MediaStatus("PLAYING", position, "stream", 1),
                    MediaStatus("PLAYING", position, "stream", 1),
                ]
                with self.assertRaises(AssertionError):
                    verify_playback_advances(statuses, "stream")

    def test_playback_rejects_advancement_from_a_different_session(self):
        statuses = [
            MediaStatus("PLAYING", 0.0, "stream", 1),
            MediaStatus("PLAYING", 1.5, "stream", 2),
        ]

        with self.assertRaises(AssertionError):
            verify_playback_advances(statuses, "stream")


class MediaRequestTest(unittest.TestCase):
    def load(self, *replies):
        sock = _ScriptedSocket(b"".join(replies))
        client = CastV2Client(sock, b"")
        client._transport_id = "transport-0"
        clock = _FakeClock()
        with (
            patch("scripts.cast_v2_client.time.monotonic", clock.monotonic),
            patch("scripts.cast_v2_client.time.sleep", clock.advance),
        ):
            status = client.load_and_wait("stream", "video/mp4", 0.75, 0)
        requests = [json.loads(decode_cast_frame(wire[4:]).payload_text) for wire in sock.sent]
        return status, requests

    def test_rejected_load_cannot_pass_even_if_status_like_data_advances(self):
        with self.assertRaisesRegex(CastProtocolError, "LOAD.*MEDIA_STATUS"):
            self.load(
                _media_reply(1, _playing(0), kind="LOAD_FAILED"),
                _media_reply(2, _playing(2)),
                _media_reply(3, _playing(3)),
            )

    def test_load_reply_does_not_count_as_a_playback_sample(self):
        status, requests = self.load(
            _media_reply(1, _playing(0)),
            _media_reply(2, _playing(2)),
            _media_reply(3, _playing(3)),
        )
        self.assertEqual(status.current_time, 3.0)
        self.assertEqual([request["type"] for request in requests], [
            "LOAD", "GET_STATUS", "GET_STATUS",
        ])

    def test_same_reply_or_mismatched_content_or_session_cannot_prove_advancement(self):
        for unrelated in (
            _playing(6, session_id=8),
            _playing(6, content_id="previous-item"),
        ):
            with self.subTest(unrelated=unrelated), self.assertRaisesRegex(
                AssertionError, "did not advance"
            ):
                self.load(
                    _media_reply(1),
                    _media_reply(2, _playing(0), _playing(5)),
                    _media_reply(3, unrelated),
                )

    def test_ignores_media_replies_not_addressed_to_this_exchange(self):
        for address in ({"source_id": "receiver-0"}, {"destination_id": "sender-other"}):
            with self.subTest(address=address):
                status, _ = self.load(
                    _media_reply(1, kind="LOAD_FAILED", **address),
                    _media_reply(1),  # The receiver can acknowledge before its player starts.
                    _media_reply(2, _playing(0)),
                    _media_reply(3, _playing(99), **address),
                    _media_reply(3, _playing(1.5)),
                )
                self.assertEqual(status.current_time, 1.5)

    def test_get_status_must_return_media_status(self):
        with self.assertRaisesRegex(CastProtocolError, "GET_STATUS.*MEDIA_STATUS"):
            self.load(
                _media_reply(1),
                _media_reply(2, _playing(0)),
                _media_reply(3, _playing(2), kind="INVALID_REQUEST"),
            )

    def test_rejects_invalid_matching_media_fields(self):
        for invalid in (
            {"mediaSessionId": None},
            {"mediaSessionId": True},
            {"currentTime": "not-a-position"},
            {"currentTime": float("inf")},
        ):
            with self.subTest(field=list(invalid)), self.assertRaises(CastProtocolError):
                self.load(
                    _media_reply(1),
                    _media_reply(2, {**_playing(0), **invalid}),
                    _media_reply(3, _playing(2)),
                )


if __name__ == "__main__":
    unittest.main()
