from collections.abc import Sequence
from dataclasses import dataclass
import json
import math
import socket
import ssl
import struct
import time

from cryptography import x509
from cryptography.exceptions import InvalidSignature, UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa


@dataclass(frozen=True)
class CastFrame:
    source_id: str
    destination_id: str
    namespace: str
    payload_text: str | None = None
    payload_binary: bytes | None = None


@dataclass(frozen=True)
class MediaStatus:
    player_state: str
    current_time: float
    content_id: str
    media_session_id: int


class CastProtocolError(ValueError):
    pass


def recv_exact(
    sock,
    length: int,
    deadline: float | None = None,
) -> bytes:
    chunks = []
    remaining = length
    while remaining:
        if deadline is not None:
            timeout = deadline - time.monotonic()
            if timeout <= 0:
                raise socket.timeout("Cast frame deadline exceeded")
            sock.settimeout(timeout)
        chunk = sock.recv(remaining)
        if deadline is not None and time.monotonic() > deadline:
            raise socket.timeout("Cast frame deadline exceeded")
        if not chunk:
            raise CastProtocolError("Cast socket closed during a frame")
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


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
        if shift == 63 and byte > 1:
            raise CastProtocolError("varint exceeds uint64")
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
        if field_number == 0:
            raise CastProtocolError("invalid protobuf field number 0")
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

    def required_field(field_number: int, wire_type: int) -> object:
        try:
            actual_wire_type, value = fields[field_number][0]
        except (KeyError, IndexError) as error:
            raise CastProtocolError(
                "missing required Cast frame field"
            ) from error
        if actual_wire_type != wire_type:
            raise CastProtocolError(
                f"field {field_number} has wire type {actual_wire_type}, "
                f"expected {wire_type}"
            )
        return value

    if len(fields.get(1, [])) != 1:
        raise CastProtocolError(
            "protocol version field must appear exactly once"
        )
    protocol_version = required_field(1, 0)
    if protocol_version != 0:
        raise CastProtocolError(
            f"unsupported protocol version {protocol_version}"
        )
    source_value = required_field(2, 2)
    destination_value = required_field(3, 2)
    namespace_value = required_field(4, 2)
    payload_type = required_field(5, 0)
    try:
        source_id = source_value.decode("utf-8")
        destination_id = destination_value.decode("utf-8")
        namespace = namespace_value.decode("utf-8")
    except (AttributeError, UnicodeDecodeError) as error:
        raise CastProtocolError("invalid UTF-8 Cast frame field") from error
    if payload_type == 0:
        if 6 not in fields:
            raise CastProtocolError("text frame lacks payload field")
        payload = required_field(6, 2)
        try:
            payload_text = payload.decode("utf-8")
        except (AttributeError, UnicodeDecodeError) as error:
            raise CastProtocolError("invalid UTF-8 text payload") from error
        return CastFrame(
            source_id,
            destination_id,
            namespace,
            payload_text=payload_text,
        )
    if payload_type == 1:
        if 7 not in fields:
            raise CastProtocolError("binary frame lacks payload field")
        payload = required_field(7, 2)
        return CastFrame(
            source_id,
            destination_id,
            namespace,
            payload_binary=bytes(payload),
        )
    raise CastProtocolError(f"unsupported payload type {payload_type}")


def verify_device_auth_message(payload: bytes, peer_cert_der: bytes) -> None:
    def required_length_field(
        fields: dict[int, list[tuple[int, object]]],
        field_number: int,
        name: str,
    ) -> bytes:
        values = fields.get(field_number, [])
        if not values:
            raise CastProtocolError(f"{name} is missing")
        wire_type, value = values[0]
        if wire_type != 2 or not isinstance(value, bytes):
            raise CastProtocolError(f"{name} must be length-delimited")
        return value

    outer = decode_length_fields(payload)
    response = decode_length_fields(
        required_length_field(outer, 2, "device-auth response")
    )
    signature = required_length_field(
        response,
        1,
        "device-auth signature",
    )
    response_cert_der = required_length_field(
        response,
        2,
        "device-auth certificate",
    )
    if response_cert_der != peer_cert_der:
        raise CastProtocolError("device-auth certificate differs from TLS cert")
    try:
        certificate = x509.load_der_x509_certificate(response_cert_der)
        public_key = certificate.public_key()
    except (ValueError, UnsupportedAlgorithm) as error:
        raise CastProtocolError("invalid device-auth certificate") from error
    if not isinstance(public_key, rsa.RSAPublicKey):
        raise CastProtocolError("device-auth certificate is not RSA")
    try:
        public_key.verify(
            signature,
            peer_cert_der,
            padding.PKCS1v15(),
            hashes.SHA256(),
        )
    except InvalidSignature as error:
        raise CastProtocolError("invalid device-auth signature") from error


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
        and status.media_session_id == playing.media_session_id
        and status.current_time - playing.current_time >= 1.0
        for status in matching
        if status is not playing
    ):
        raise AssertionError("media currentTime did not advance")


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

    def _receive_frame(self, deadline: float | None = None) -> CastFrame:
        length = struct.unpack(
            ">I",
            recv_exact(self._socket, 4, deadline),
        )[0]
        if length <= 0 or length > 1_048_576:
            raise CastProtocolError(f"invalid Cast frame length {length}")
        return decode_cast_frame(
            recv_exact(self._socket, length, deadline)
        )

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
        source_id: str,
        namespace: str,
        request_id: int,
        timeout: float,
    ) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                frame = self._receive_frame(deadline)
            except socket.timeout:
                continue
            if (
                frame.namespace != namespace
                or frame.source_id != source_id
                or frame.destination_id != self._sender_id
            ):
                continue
            if frame.payload_text is None:
                raise CastProtocolError("expected a text Cast response")
            try:
                payload = json.loads(frame.payload_text)
            except (ValueError, RecursionError) as error:
                raise CastProtocolError("invalid Cast JSON response") from error
            if not isinstance(payload, dict):
                raise CastProtocolError("Cast JSON response is not an object")
            reply_id = payload.get("requestId")
            if type(reply_id) is int and reply_id == request_id:
                return payload
        raise TimeoutError(
            f"timed out waiting for requestId={request_id} on {namespace}"
        )

    @classmethod
    def connect(
        cls,
        host: str,
        port: int,
        timeout: float = 10.0,
    ) -> "CastV2Client":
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
            try:
                frame = self._receive_frame(deadline)
            except socket.timeout:
                continue
            if (
                frame.namespace
                == "urn:x-cast:com.google.cast.tp.deviceauth"
                and frame.source_id == self._receiver_id
                and frame.destination_id == self._sender_id
            ):
                if frame.payload_binary is None:
                    raise CastProtocolError("expected a binary device-auth response")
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
        status = self._wait_json(
            self._receiver_id,
            "urn:x-cast:com.google.cast.receiver",
            status_request_id,
            5.0,
        )
        self._receiver_status(status, "GET_STATUS")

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
            self._receiver_id,
            "urn:x-cast:com.google.cast.receiver",
            launch_request_id,
            5.0,
        )
        applications = self._receiver_status(launch, "LAUNCH").get("applications", [])
        if not isinstance(applications, list) or any(
            not isinstance(item, dict) for item in applications
        ):
            raise CastProtocolError("invalid receiver application list")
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
        transport_id = application.get("transportId")
        if not isinstance(transport_id, str) or not transport_id:
            raise CastProtocolError(
                f"LAUNCH did not report transportId for {app_id}"
            )
        self._transport_id = transport_id
        self._send_json(
            self._transport_id,
            "urn:x-cast:com.google.cast.tp.connection",
            {"type": "CONNECT", "origin": {}},
        )
        return self._transport_id

    @staticmethod
    def _receiver_status(payload: dict, command: str) -> dict:
        if payload.get("type") != "RECEIVER_STATUS":
            raise CastProtocolError(f"{command} did not return RECEIVER_STATUS")
        status = payload.get("status")
        if not isinstance(status, dict):
            raise CastProtocolError("invalid receiver status")
        return status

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
            self._transport_id,
            "urn:x-cast:com.google.cast.media",
            load_request_id,
            start_timeout,
        )
        # LOAD can be acknowledged before playback has started; only polls are evidence.
        self._parse_statuses(load_reply, stream_url, "LOAD")
        playing_samples: list[MediaStatus] = []
        deadline = time.monotonic() + start_timeout + advance_timeout
        while time.monotonic() < deadline:
            request_id = self._next_request_id()
            self._send_json(
                self._transport_id,
                "urn:x-cast:com.google.cast.media",
                {"type": "GET_STATUS", "requestId": request_id},
            )
            reply = self._wait_json(
                self._transport_id,
                "urn:x-cast:com.google.cast.media",
                request_id,
                min(5.0, deadline - time.monotonic()),
            )
            samples = self._parse_statuses(reply, stream_url, "GET_STATUS")
            # Count at most one PLAYING sample per request, from the same session.
            sample = next((
                status for status in samples
                if status.player_state == "PLAYING"
                and (
                    not playing_samples
                    or status.media_session_id == playing_samples[0].media_session_id
                )
            ), None)
            if sample is not None:
                playing_samples.append(sample)
                try:
                    verify_playback_advances(playing_samples, stream_url)
                except AssertionError:
                    pass
                else:
                    return sample
            time.sleep(min(0.5, max(0.0, deadline - time.monotonic())))
        verify_playback_advances(playing_samples, stream_url)
        raise CastProtocolError("unreachable playback assertion")

    @staticmethod
    def _parse_statuses(payload: dict, content_id: str, command: str) -> list[MediaStatus]:
        if payload.get("type") != "MEDIA_STATUS":
            raise CastProtocolError(f"{command} did not return MEDIA_STATUS")
        entries = payload.get("status")
        if not isinstance(entries, list):
            raise CastProtocolError("invalid media status list")
        statuses = []
        for status in entries:
            if not isinstance(status, dict):
                raise CastProtocolError("invalid media status entry")
            media = status.get("media", {})
            if not isinstance(media, dict):
                raise CastProtocolError("invalid media status metadata")
            if media.get("contentId") != content_id:
                continue
            state = status.get("playerState")
            position = status.get("currentTime")
            session_id = status.get("mediaSessionId")
            if (
                not isinstance(state, str)
                or type(position) not in (int, float)
                or type(session_id) is not int
                or session_id <= 0
            ):
                raise CastProtocolError("invalid media status fields")
            try:
                current_time = float(position)
            except OverflowError as error:
                raise CastProtocolError("invalid media status currentTime") from error
            if not math.isfinite(current_time) or current_time < 0:
                raise CastProtocolError("invalid media status currentTime")
            statuses.append(MediaStatus(state, current_time, content_id, session_id))
        return statuses

    def close(self) -> None:
        self._socket.close()
