package cz.blackhex.castreceiver.cast

import android.util.Log
import java.io.ByteArrayOutputStream
import java.security.PrivateKey
import java.security.Signature
import java.security.cert.X509Certificate
import javax.net.ssl.SSLSocket

/**
 * Handles the urn:x-cast:com.google.cast.tp.deviceauth namespace.
 *
 * Chrome sends an AuthChallenge (protobuf) and expects an AuthResponse
 * containing the server certificate and a signature over the peer's certificate.
 *
 * DeviceAuthMessage protobuf:
 *   field 1 (AuthChallenge) - sent by sender
 *   field 2 (AuthResponse)  - sent by receiver
 *
 * AuthResponse protobuf:
 *   field 1: bytes signature
 *   field 2: bytes client_auth_certificate (server cert DER)
 */
object DeviceAuthHandler {

    private const val TAG = "DeviceAuth"

    fun handleAuthChallenge(
        msg: CastMessage,
        serverCert: X509Certificate,
        privateKey: PrivateKey,
        clientSocket: SSLSocket
    ): CastMessage {
        Log.d(TAG, "Handling device auth challenge from ${msg.sourceId}")

        val certDer = serverCert.encoded

        // Get peer certificate from TLS session for signing
        val peerCerts = try {
            clientSocket.session.peerCertificates
        } catch (e: Exception) {
            null
        }

        // Sign: if we have peer certs, sign them; otherwise sign our own cert
        val dataToSign = if (peerCerts != null && peerCerts.isNotEmpty()) {
            peerCerts[0].encoded
        } else {
            certDer
        }

        val signer = Signature.getInstance("SHA256withRSA")
        signer.initSign(privateKey)
        signer.update(dataToSign)
        val signatureBytes = signer.sign()

        // Build AuthResponse protobuf
        val authResponse = ByteArrayOutputStream()
        // Field 1: signature (bytes)
        authResponse.write(0x0A)
        writeBytes(authResponse, signatureBytes)
        // Field 2: client_auth_certificate (bytes)
        authResponse.write(0x12)
        writeBytes(authResponse, certDer)

        val authResponseBytes = authResponse.toByteArray()

        // Build DeviceAuthMessage protobuf
        // Field 2: AuthResponse (embedded message)
        val deviceAuthMessage = ByteArrayOutputStream()
        deviceAuthMessage.write(0x12)
        writeBytes(deviceAuthMessage, authResponseBytes)

        val payload = deviceAuthMessage.toByteArray()

        Log.d(TAG, "Auth response: cert=${certDer.size} bytes, sig=${signatureBytes.size} bytes")

        return CastMessage(
            sourceId = msg.destinationId,
            destinationId = msg.sourceId,
            namespace = "urn:x-cast:com.google.cast.tp.deviceauth",
            payloadBinary = payload,
            payloadType = 1
        )
    }

    private fun writeBytes(out: ByteArrayOutputStream, data: ByteArray) {
        writeVarint(out, data.size)
        out.write(data)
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
}
