from datetime import datetime, timedelta, timezone
import struct
import unittest

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID

from scripts.cast_v2_client import (
    CastFrame,
    CastProtocolError,
    MediaStatus,
    decode_cast_frame,
    encode_cast_frame,
    encode_length_field,
    encode_varint,
    verify_device_auth_message,
    verify_playback_advances,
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


if __name__ == "__main__":
    unittest.main()
