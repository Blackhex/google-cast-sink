package cz.blackhex.castreceiver.cast

import android.content.Context
import android.util.Log
import java.io.DataInputStream
import java.io.DataOutputStream
import java.io.IOException
import java.net.ServerSocket
import java.math.BigInteger
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.Signature
import java.security.cert.Certificate
import java.security.cert.X509Certificate
import java.security.PrivateKey
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.util.Date
import javax.net.ssl.KeyManagerFactory
import javax.net.ssl.SSLContext
import javax.net.ssl.SSLServerSocket
import javax.net.ssl.SSLSocket

/**
 * CastV2 TLS server on port 8009.
 * Accepts connections from Cast senders (Chrome, Google Home, etc.)
 * and handles the CastV2 protocol (protobuf-framed JSON messages).
 */
class CastV2Server(
    private val context: Context,
    private val handler: CastProtocolHandler
) {
    companion object {
        private const val TAG = "CastV2Server"
        private const val PORT = 8009
    }

    private var serverSocket: SSLServerSocket? = null
    private var serverThread: Thread? = null
    private val clientThreads = mutableListOf<Thread>()
    private val clientSockets = mutableListOf<SSLSocket>()

    @Volatile
    private var running = false

    private var serverCert: X509Certificate? = null
    private var serverPrivateKey: PrivateKey? = null

    fun start() {
        if (running) return
        running = true

        serverThread = Thread({
            try {
                val sslContext = createSSLContext()
                val factory = sslContext.serverSocketFactory
                serverSocket = (factory.createServerSocket(PORT) as SSLServerSocket).apply {
                    needClientAuth = false
                    enabledProtocols = arrayOf("TLSv1.2", "TLSv1.3")
                }

                Log.d(TAG, "CastV2 TLS server listening on port $PORT")

                while (running) {
                    try {
                        val client = serverSocket?.accept() as? SSLSocket ?: break
                        Log.d(TAG, "Client connected: ${client.remoteSocketAddress}")

                        synchronized(clientSockets) { clientSockets.add(client) }

                        val clientThread = Thread({
                            handleClient(client)
                        }, "CastV2-Client-${client.remoteSocketAddress}")
                        clientThread.isDaemon = true

                        synchronized(clientThreads) { clientThreads.add(clientThread) }
                        clientThread.start()
                    } catch (e: IOException) {
                        if (running) Log.e(TAG, "Error accepting client", e)
                    }
                }
            } catch (e: Exception) {
                Log.e(TAG, "Server error", e)
            }
        }, "CastV2-Server")
        serverThread?.isDaemon = true
        serverThread?.start()
    }

    fun stop() {
        running = false

        synchronized(clientSockets) {
            clientSockets.forEach { it.closeSafely() }
            clientSockets.clear()
        }

        try {
            serverSocket?.close()
        } catch (_: Exception) {}

        synchronized(clientThreads) {
            clientThreads.forEach { it.interrupt() }
            clientThreads.clear()
        }

        serverThread?.interrupt()
        serverThread = null

        Log.d(TAG, "CastV2 server stopped")
    }

    private fun handleClient(socket: SSLSocket) {
        try {
            socket.startHandshake()
            val input = DataInputStream(socket.inputStream)
            val output = DataOutputStream(socket.outputStream)

            Log.d(TAG, "TLS handshake completed with ${socket.remoteSocketAddress}")

            while (running && !socket.isClosed) {
                // Read 4-byte big-endian message length
                val length = input.readInt()
                if (length <= 0 || length > 1_000_000) {
                    Log.w(TAG, "Invalid message length: $length")
                    break
                }

                // Read message bytes
                val data = ByteArray(length)
                input.readFully(data)

                // Decode protobuf
                val msg = CastMessage.decode(data)
                Log.d(TAG, "\u2190 [${msg.namespace}] ${msg.sourceId}\u2192${msg.destinationId}: ${if (msg.payloadType == 1) "<binary ${msg.payloadBinary?.size ?: 0} bytes>" else msg.payloadUtf8.take(200)}")

                // Handle device auth separately (needs socket + cert)
                if (msg.namespace == "urn:x-cast:com.google.cast.tp.deviceauth") {
                    val cert = serverCert
                    val key = serverPrivateKey
                    if (cert != null && key != null) {
                        val authResponse = DeviceAuthHandler.handleAuthChallenge(msg, cert, key, socket)
                        sendMessage(output, authResponse)
                    } else {
                        Log.e(TAG, "Cannot handle device auth: cert or key is null")
                    }
                    continue
                }

                // Process and get responses
                val responses = handler.handleMessage(msg)

                // Send responses
                for (response in responses) {
                    sendMessage(output, response)
                }
            }
        } catch (e: java.io.EOFException) {
            Log.d(TAG, "Client disconnected: ${socket.remoteSocketAddress}")
        } catch (e: IOException) {
            if (running) Log.d(TAG, "Client I/O error: ${e.message}")
        } catch (e: Exception) {
            Log.e(TAG, "Client handler error", e)
        } finally {
            socket.closeSafely()
            synchronized(clientSockets) { clientSockets.remove(socket) }
        }
    }

    private fun sendMessage(output: DataOutputStream, msg: CastMessage) {
        val data = msg.encode()
        Log.d(TAG, "→ [${msg.namespace}] ${msg.sourceId}→${msg.destinationId}: ${msg.payloadUtf8.take(200)}")
        synchronized(output) {
            output.writeInt(data.size)
            output.write(data)
            output.flush()
        }
    }

    /**
     * Broadcast a message to all connected clients.
     */
    fun broadcast(msg: CastMessage) {
        synchronized(clientSockets) {
            for (socket in clientSockets.toList()) {
                try {
                    if (!socket.isClosed) {
                        val output = DataOutputStream(socket.outputStream)
                        sendMessage(output, msg)
                    }
                } catch (e: Exception) {
                    Log.w(TAG, "Error broadcasting to client", e)
                }
            }
        }
    }

    private fun createSSLContext(): SSLContext {
        val keyPairGenerator = KeyPairGenerator.getInstance("RSA")
        keyPairGenerator.initialize(2048)
        val keyPair = keyPairGenerator.generateKeyPair()

        val cert = SelfSignedCertGenerator.generate(keyPair)

        serverCert = cert
        serverPrivateKey = keyPair.private

        val keyStore = KeyStore.getInstance(KeyStore.getDefaultType())
        keyStore.load(null, null)
        keyStore.setKeyEntry("cast", keyPair.private, CharArray(0), arrayOf<Certificate>(cert))

        val kmf = KeyManagerFactory.getInstance(KeyManagerFactory.getDefaultAlgorithm())
        kmf.init(keyStore, CharArray(0))

        val sslContext = SSLContext.getInstance("TLS")
        sslContext.init(kmf.keyManagers, null, null)
        return sslContext
    }

    private fun SSLSocket.closeSafely() {
        try { close() } catch (_: Exception) {}
    }
}
