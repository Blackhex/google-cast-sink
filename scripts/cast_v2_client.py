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
