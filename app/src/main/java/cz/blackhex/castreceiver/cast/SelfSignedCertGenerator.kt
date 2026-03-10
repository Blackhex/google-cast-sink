package cz.blackhex.castreceiver.cast

import java.io.ByteArrayOutputStream
import java.math.BigInteger
import java.security.KeyPair
import java.security.Signature
import java.security.cert.CertificateFactory
import java.security.cert.X509Certificate
import java.util.Calendar

/**
 * Generates a self-signed X.509 v3 certificate using raw DER/ASN.1 encoding.
 * No dependency on sun.security or BouncyCastle.
 */
object SelfSignedCertGenerator {

    fun generate(keyPair: KeyPair): X509Certificate {
        val now = Calendar.getInstance()
        val notBefore = now.time
        now.add(Calendar.YEAR, 100)
        val notAfter = now.time

        val serial = BigInteger.valueOf(System.currentTimeMillis())

        // SHA256withRSA OID: 1.2.840.113549.1.1.11
        val signatureAlgoOid = byteArrayOf(
            0x06, 0x09,
            0x2A.toByte(), 0x86.toByte(), 0x48, 0x86.toByte(), 0xF7.toByte(),
            0x0D, 0x01, 0x01, 0x0B
        )
        val signatureAlgo = derSequence(signatureAlgoOid + derNull())

        // DN: CN=CastReceiver
        val dn = derSequence(
            derSet(
                derSequence(
                    derOid(byteArrayOf(0x55, 0x04, 0x03)) + // OID 2.5.4.3 (CN)
                    derUtf8String("CastReceiver")
                )
            )
        )

        val validity = derSequence(
            derUtcTime(notBefore) + derUtcTime(notAfter)
        )

        val publicKeyDer = keyPair.public.encoded // SubjectPublicKeyInfo in DER

        val tbsCertificate = derSequence(
            derExplicit(0, derInteger(BigInteger.valueOf(2))) + // v3
            derInteger(serial) +
            signatureAlgo +
            dn + // issuer
            validity +
            dn + // subject
            publicKeyDer
        )

        // Sign the TBS certificate
        val signer = Signature.getInstance("SHA256withRSA")
        signer.initSign(keyPair.private)
        signer.update(tbsCertificate)
        val signatureBytes = signer.sign()

        // Wrap in a BIT STRING
        val signatureBitString = derBitString(signatureBytes)

        // Full certificate
        val certificate = derSequence(tbsCertificate + signatureAlgo + signatureBitString)

        // Parse with CertificateFactory
        val cf = CertificateFactory.getInstance("X.509")
        return cf.generateCertificate(certificate.inputStream()) as X509Certificate
    }

    private fun derNull(): ByteArray = byteArrayOf(0x05, 0x00)

    private fun derOid(oidBytes: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(0x06)
        writeLength(out, oidBytes.size)
        out.write(oidBytes)
        return out.toByteArray()
    }

    private fun derInteger(value: BigInteger): ByteArray {
        val bytes = value.toByteArray()
        val out = ByteArrayOutputStream()
        out.write(0x02)
        writeLength(out, bytes.size)
        out.write(bytes)
        return out.toByteArray()
    }

    private fun derUtf8String(s: String): ByteArray {
        val bytes = s.toByteArray(Charsets.UTF_8)
        val out = ByteArrayOutputStream()
        out.write(0x0C)
        writeLength(out, bytes.size)
        out.write(bytes)
        return out.toByteArray()
    }

    private fun derBitString(data: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(0x03)
        writeLength(out, data.size + 1) // +1 for unused bits byte
        out.write(0x00) // 0 unused bits
        out.write(data)
        return out.toByteArray()
    }

    @Suppress("SimpleDateFormat")
    private fun derUtcTime(date: java.util.Date): ByteArray {
        val fmt = java.text.SimpleDateFormat("yyMMddHHmmss'Z'")
        fmt.timeZone = java.util.TimeZone.getTimeZone("UTC")
        val s = fmt.format(date)
        val bytes = s.toByteArray(Charsets.US_ASCII)
        val out = ByteArrayOutputStream()
        out.write(0x17)
        writeLength(out, bytes.size)
        out.write(bytes)
        return out.toByteArray()
    }

    private fun derSequence(content: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(0x30)
        writeLength(out, content.size)
        out.write(content)
        return out.toByteArray()
    }

    private fun derSet(content: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(0x31)
        writeLength(out, content.size)
        out.write(content)
        return out.toByteArray()
    }

    private fun derExplicit(tag: Int, content: ByteArray): ByteArray {
        val out = ByteArrayOutputStream()
        out.write(0xA0 + tag)
        writeLength(out, content.size)
        out.write(content)
        return out.toByteArray()
    }

    private fun writeLength(out: ByteArrayOutputStream, length: Int) {
        if (length < 128) {
            out.write(length)
        } else if (length < 256) {
            out.write(0x81)
            out.write(length)
        } else if (length < 65536) {
            out.write(0x82)
            out.write(length shr 8)
            out.write(length and 0xFF)
        } else {
            out.write(0x83)
            out.write(length shr 16)
            out.write((length shr 8) and 0xFF)
            out.write(length and 0xFF)
        }
    }
}
