package cz.blackhex.castreceiver.cast

import java.io.ByteArrayOutputStream

/**
 * Manual protobuf encoder/decoder for the CastV2 CastMessage protocol buffer.
 *
 * CastMessage proto:
 *   required ProtocolVersion protocol_version = 1; // enum, 0 = CASTV2_1_0
 *   required string source_id = 2;
 *   required string destination_id = 3;
 *   required string namespace = 4;
 *   required PayloadType payload_type = 5; // enum, 0 = STRING, 1 = BINARY
 *   optional string payload_utf8 = 6;
 *   optional bytes payload_binary = 7;
 */
data class CastMessage(
    val sourceId: String,
    val destinationId: String,
    val namespace: String,
    val payloadUtf8: String = "",
    val payloadBinary: ByteArray? = null,
    val payloadType: Int = 0 // 0 = STRING, 1 = BINARY
) {
    fun encode(): ByteArray {
        val buf = ByteArrayOutputStream()

        // Field 1: protocol_version = 0 (CASTV2_1_0)
        buf.write(0x08)
        writeVarint(buf, 0)

        // Field 2: source_id
        buf.write(0x12)
        writeString(buf, sourceId)

        // Field 3: destination_id
        buf.write(0x1A)
        writeString(buf, destinationId)

        // Field 4: namespace
        buf.write(0x22)
        writeString(buf, namespace)

        // Field 5: payload_type
        buf.write(0x28)
        writeVarint(buf, payloadType)

        if (payloadType == 1 && payloadBinary != null) {
            // Field 7: payload_binary
            buf.write(0x3A)
            writeVarint(buf, payloadBinary.size)
            buf.write(payloadBinary)
        } else {
            // Field 6: payload_utf8
            buf.write(0x32)
            writeString(buf, payloadUtf8)
        }

        return buf.toByteArray()
    }

    companion object {
        fun decode(data: ByteArray): CastMessage {
            var pos = 0
            var sourceId = ""
            var destId = ""
            var namespace = ""
            var payloadUtf8 = ""
            var payloadBinary: ByteArray? = null
            var payloadType = 0

            while (pos < data.size) {
                val tagResult = readVarint(data, pos)
                val tag = tagResult.first.toInt()
                pos = tagResult.second

                val fieldNumber = tag ushr 3
                val wireType = tag and 0x07

                when (wireType) {
                    0 -> { // varint
                        val valueResult = readVarint(data, pos)
                        pos = valueResult.second
                        when (fieldNumber) {
                            5 -> payloadType = valueResult.first.toInt()
                        }
                    }
                    2 -> { // length-delimited
                        val lenResult = readVarint(data, pos)
                        val len = lenResult.first.toInt()
                        pos = lenResult.second
                        val bytes = data.copyOfRange(pos, pos + len)
                        pos += len
                        when (fieldNumber) {
                            2 -> sourceId = String(bytes, Charsets.UTF_8)
                            3 -> destId = String(bytes, Charsets.UTF_8)
                            4 -> namespace = String(bytes, Charsets.UTF_8)
                            6 -> payloadUtf8 = String(bytes, Charsets.UTF_8)
                            7 -> payloadBinary = bytes
                        }
                    }
                    else -> break // unknown wire type
                }
            }

            return CastMessage(sourceId, destId, namespace, payloadUtf8, payloadBinary, payloadType)
        }

        private fun readVarint(data: ByteArray, startPos: Int): Pair<Long, Int> {
            var result = 0L
            var shift = 0
            var pos = startPos
            while (pos < data.size) {
                val b = data[pos].toInt() and 0xFF
                result = result or ((b.toLong() and 0x7F) shl shift)
                pos++
                if (b and 0x80 == 0) break
                shift += 7
            }
            return Pair(result, pos)
        }
    }
}

private fun writeVarint(out: ByteArrayOutputStream, value: Int) {
    var v = value
    while (true) {
        if (v and 0x7F.inv() == 0) {
            out.write(v)
            return
        }
        out.write((v and 0x7F) or 0x80)
        v = v ushr 7
    }
}

private fun writeString(out: ByteArrayOutputStream, s: String) {
    val bytes = s.toByteArray(Charsets.UTF_8)
    writeVarint(out, bytes.size)
    out.write(bytes)
}
