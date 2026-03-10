package cz.blackhex.castreceiver.cast

import android.os.Build
import android.util.Log
import org.json.JSONArray
import org.json.JSONObject
import java.util.UUID

/**
 * Handles the CastV2 protocol namespaces:
 * - Connection (CONNECT/CLOSE)
 * - Heartbeat (PING/PONG)
 * - Receiver (GET_STATUS, LAUNCH, STOP)
 * - Media (LOAD, PLAY, PAUSE, SEEK, STOP, GET_STATUS, SET_PLAYBACK_RATE)
 * - Custom speed namespace
 */
class CastProtocolHandler(private val callback: Callback) {

    companion object {
        private const val TAG = "CastProtocol"

        const val NS_CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
        const val NS_HEARTBEAT = "urn:x-cast:com.google.cast.tp.heartbeat"
        const val NS_RECEIVER = "urn:x-cast:com.google.cast.receiver"
        const val NS_MEDIA = "urn:x-cast:com.google.cast.media"
        const val NS_SPEED = "urn:x-cast:cz.blackhex.castreceiver.speed"
    }

    interface Callback {
        fun onMediaLoad(url: String, contentType: String?, autoplay: Boolean, currentTime: Double)
        fun onMediaPlay()
        fun onMediaPause()
        fun onMediaSeek(time: Double)
        fun onMediaStop()
        fun onSetPlaybackRate(rate: Float)
        fun onSetVolume(level: Double, muted: Boolean)
        fun getCurrentSpeed(): Float
        fun onSpeedMessage(message: String)
    }

    data class MediaStatusInfo(
        val contentId: String,
        val contentType: String,
        val duration: Double,
        val currentTime: Double,
        val playerState: String, // IDLE, BUFFERING, PLAYING, PAUSED
        val playbackRate: Float
    )

    private val sessionId = UUID.randomUUID().toString()
    private val transportId = "transport-0"
    private var mediaSessionId = 1
    private var appLaunched = false

    @Volatile
    var cachedMediaStatus: MediaStatusInfo? = null

    /**
     * Process an incoming CastMessage and return response messages.
     */
    fun handleMessage(msg: CastMessage): List<CastMessage> {
        val responses = mutableListOf<CastMessage>()

        when (msg.namespace) {
            NS_CONNECTION -> handleConnection(msg, responses)
            NS_HEARTBEAT -> handleHeartbeat(msg, responses)
            NS_RECEIVER -> handleReceiver(msg, responses)
            NS_MEDIA -> handleMedia(msg, responses)
            NS_SPEED -> handleSpeed(msg, responses)
            else -> Log.d(TAG, "Unknown namespace: ${msg.namespace}")
        }

        return responses
    }

    private fun handleConnection(msg: CastMessage, responses: MutableList<CastMessage>) {
        val json = JSONObject(msg.payloadUtf8)
        val type = json.optString("type")
        Log.d(TAG, "Connection: $type from ${msg.sourceId} to ${msg.destinationId}")

        when (type) {
            "CONNECT" -> {
                // No response needed, connection is established
            }
            "CLOSE" -> {
                // Sender disconnected
            }
        }
    }

    private fun handleHeartbeat(msg: CastMessage, responses: MutableList<CastMessage>) {
        val json = JSONObject(msg.payloadUtf8)
        if (json.optString("type") == "PING") {
            responses.add(CastMessage(
                sourceId = msg.destinationId,
                destinationId = msg.sourceId,
                namespace = NS_HEARTBEAT,
                payloadUtf8 = """{"type":"PONG"}"""
            ))
        }
    }

    private fun handleReceiver(msg: CastMessage, responses: MutableList<CastMessage>) {
        val json = JSONObject(msg.payloadUtf8)
        val type = json.optString("type")
        val requestId = json.optInt("requestId", 0)

        Log.d(TAG, "Receiver: $type (requestId=$requestId)")

        when (type) {
            "GET_STATUS" -> {
                responses.add(makeReceiverStatus(msg.sourceId, msg.destinationId, requestId))
            }
            "LAUNCH" -> {
                appLaunched = true
                Log.d(TAG, "LAUNCH appId=${json.optString("appId")}")
                responses.add(makeReceiverStatus(msg.sourceId, msg.destinationId, requestId))
            }
            "STOP" -> {
                appLaunched = false
                callback.onMediaStop()
                responses.add(makeReceiverStatus(msg.sourceId, msg.destinationId, requestId))
            }
            "SET_VOLUME" -> {
                val volume = json.optJSONObject("volume")
                if (volume != null) {
                    callback.onSetVolume(
                        volume.optDouble("level", 1.0),
                        volume.optBoolean("muted", false)
                    )
                }
                responses.add(makeReceiverStatus(msg.sourceId, msg.destinationId, requestId))
            }
        }
    }

    private fun handleMedia(msg: CastMessage, responses: MutableList<CastMessage>) {
        val json = JSONObject(msg.payloadUtf8)
        val type = json.optString("type")
        val requestId = json.optInt("requestId", 0)

        Log.d(TAG, "Media: $type (requestId=$requestId)")

        when (type) {
            "LOAD" -> {
                appLaunched = true
                mediaSessionId++
                val media = json.optJSONObject("media")
                val contentId = media?.optString("contentId") ?: media?.optString("contentUrl") ?: ""
                val contentType = media?.optString("contentType")
                val autoplay = json.optBoolean("autoplay", true)
                val currentTime = json.optDouble("currentTime", 0.0)
                callback.onMediaLoad(contentId, contentType, autoplay, currentTime)
                responses.add(makeMediaStatus(msg.sourceId, msg.destinationId, requestId))
            }
            "PLAY" -> {
                callback.onMediaPlay()
                responses.add(makeMediaStatus(msg.sourceId, msg.destinationId, requestId))
            }
            "PAUSE" -> {
                callback.onMediaPause()
                responses.add(makeMediaStatus(msg.sourceId, msg.destinationId, requestId))
            }
            "SEEK" -> {
                val currentTime = json.optDouble("currentTime", 0.0)
                callback.onMediaSeek(currentTime)
                responses.add(makeMediaStatus(msg.sourceId, msg.destinationId, requestId))
            }
            "STOP" -> {
                callback.onMediaStop()
                responses.add(makeMediaStatus(msg.sourceId, msg.destinationId, requestId))
            }
            "SET_PLAYBACK_RATE" -> {
                val rate = json.optDouble("playbackRate", 1.0).toFloat()
                callback.onSetPlaybackRate(rate)
                responses.add(makeMediaStatus(msg.sourceId, msg.destinationId, requestId))
            }
            "GET_STATUS" -> {
                responses.add(makeMediaStatus(msg.sourceId, msg.destinationId, requestId))
            }
        }
    }

    private fun handleSpeed(msg: CastMessage, responses: MutableList<CastMessage>) {
        Log.d(TAG, "Speed message: ${msg.payloadUtf8}")
        callback.onSpeedMessage(msg.payloadUtf8)

        // Respond with current speed
        val response = JSONObject().apply {
            put("type", "SPEED_CHANGED")
            put("speed", callback.getCurrentSpeed().toDouble())
        }
        responses.add(CastMessage(
            sourceId = msg.destinationId,
            destinationId = msg.sourceId,
            namespace = NS_SPEED,
            payloadUtf8 = response.toString()
        ))
    }

    private fun makeReceiverStatus(srcId: String, dstId: String, requestId: Int): CastMessage {
        val status = JSONObject().apply {
            put("isActiveInput", true)
            put("isStandBy", false)
            put("volume", JSONObject().apply {
                put("controlType", "attenuation")
                put("level", 1.0)
                put("muted", false)
                put("stepInterval", 0.05)
            })
            if (appLaunched) {
                put("applications", JSONArray().put(JSONObject().apply {
                    put("appId", "94D6EAF4")
                    put("displayName", Build.MODEL)
                    put("isIdleScreen", false)
                    put("sessionId", sessionId)
                    put("statusText", "Ready")
                    put("transportId", transportId)
                    put("namespaces", JSONArray().apply {
                        put(JSONObject().put("name", NS_MEDIA))
                        put(JSONObject().put("name", NS_SPEED))
                    })
                }))
            }
        }

        val payload = JSONObject().apply {
            put("requestId", requestId)
            put("type", "RECEIVER_STATUS")
            put("status", status)
        }

        return CastMessage(
            sourceId = dstId,
            destinationId = srcId,
            namespace = NS_RECEIVER,
            payloadUtf8 = payload.toString()
        )
    }

    fun makeMediaStatus(srcId: String, dstId: String, requestId: Int): CastMessage {
        val statusArray = JSONArray()
        val info = cachedMediaStatus

        if (info != null) {
            statusArray.put(JSONObject().apply {
                put("mediaSessionId", mediaSessionId)
                put("playbackRate", info.playbackRate.toDouble())
                put("playerState", info.playerState)
                put("currentTime", info.currentTime)
                put("supportedMediaCommands", 274447)
                put("volume", JSONObject().apply {
                    put("level", 1.0)
                    put("muted", false)
                })
                if (info.contentId.isNotEmpty()) {
                    put("media", JSONObject().apply {
                        put("contentId", info.contentId)
                        put("contentType", info.contentType)
                        put("streamType", "BUFFERED")
                        if (info.duration > 0) put("duration", info.duration)
                    })
                }
            })
        }

        val payload = JSONObject().apply {
            put("requestId", requestId)
            put("type", "MEDIA_STATUS")
            put("status", statusArray)
        }

        return CastMessage(
            sourceId = dstId,
            destinationId = srcId,
            namespace = NS_MEDIA,
            payloadUtf8 = payload.toString()
        )
    }

    fun getTransportId(): String = transportId
}
