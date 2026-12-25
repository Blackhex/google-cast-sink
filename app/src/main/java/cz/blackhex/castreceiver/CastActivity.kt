package cz.blackhex.castreceiver

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.KeyEvent
import android.view.View
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackParameters
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.PlayerView
import cz.blackhex.castreceiver.cast.CastProtocolHandler

class CastActivity : AppCompatActivity() {

    companion object {
        private const val TAG = "CastActivity"
    }

    private var player: ExoPlayer? = null
    private lateinit var playerView: PlayerView
    private lateinit var speedOverlay: TextView
    private lateinit var speedManager: PlaybackSpeedManager

    private val mainHandler = Handler(Looper.getMainLooper())
    private val mediaStatusUpdater = MediaStatusUpdater(
        schedule = { task, delay -> mainHandler.postDelayed(task, delay) },
        cancel = { task -> mainHandler.removeCallbacks(task) },
        updateStatus = ::updateCachedMediaStatus
    )

    private var currentContentId: String = ""
    private var currentContentType: String = "video/mp4"

    private val mediaReceiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) {
            Log.d(TAG, "onReceive: action=${intent.action}")

            when (intent.action) {
                CastService.ACTION_MEDIA_PLAY -> {
                    Log.d(TAG, "onReceive: PLAY")
                    player?.playWhenReady = true
                }
                CastService.ACTION_MEDIA_PAUSE -> {
                    Log.d(TAG, "onReceive: PAUSE")
                    player?.playWhenReady = false
                }
                CastService.ACTION_MEDIA_SEEK -> {
                    val time = intent.getDoubleExtra(CastService.EXTRA_CURRENT_TIME, 0.0)
                    Log.d(TAG, "onReceive: SEEK to $time")
                    player?.seekTo((time * 1000).toLong())
                }
                CastService.ACTION_MEDIA_STOP -> {
                    Log.d(TAG, "onReceive: STOP")
                    player?.stop()
                    currentContentId = ""
                    finish()
                }
                CastService.ACTION_SET_SPEED -> {
                    val speed = intent.getFloatExtra(CastService.EXTRA_SPEED, 1.0f)
                    Log.d(TAG, "onReceive: SET_SPEED $speed")
                    setPlaybackSpeed(speed)
                }
                CastService.ACTION_SET_VOLUME -> {
                    val level = intent.getDoubleExtra(CastService.EXTRA_VOLUME_LEVEL, 1.0)
                    val muted = intent.getBooleanExtra(CastService.EXTRA_VOLUME_MUTED, false)
                    Log.d(TAG, "onReceive: SET_VOLUME level=$level muted=$muted")
                    player?.volume = if (muted) 0f else level.toFloat()
                }
                CastService.ACTION_SPEED_MESSAGE -> {
                    val message = intent.getStringExtra(CastService.EXTRA_MESSAGE) ?: return
                    Log.d(TAG, "onReceive: SPEED_MESSAGE message=$message")
                    handleSpeedMessage(message)
                }
            }
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        Log.d(TAG, "onCreate: intent=${intent} action=${intent?.action}")

        setContentView(R.layout.activity_main)

        playerView = findViewById(R.id.player_view)
        speedOverlay = findViewById(R.id.speed_overlay)
        speedManager = PlaybackSpeedManager(this)

        initializePlayer()
        ensureServiceRunning()
        handleIncomingIntent(intent)
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)

        Log.d(TAG, "onNewIntent: intent=${intent} action=${intent.action}")

        setIntent(intent)
        handleIncomingIntent(intent)
    }

    private fun handleIncomingIntent(intent: Intent?) {
        Log.d(TAG, "handleIncomingIntent: intent=${intent} action=${intent?.action}")

        if (intent == null) {
            Log.d(TAG, "handleIncomingIntent: empty intent, ignoring")
            return
        }

        val url = intent.getStringExtra(CastService.EXTRA_URL)
        if (url == null) {
            Log.e(TAG, "handleIncomingIntent: URL is null, aborting")
            return
        }

        val contentType = intent.getStringExtra(CastService.EXTRA_CONTENT_TYPE) ?: "video/mp4"
        val autoplay = intent.getBooleanExtra(CastService.EXTRA_AUTOPLAY, true)
        val currentTime = intent.getFloatExtra(CastService.EXTRA_CURRENT_TIME, 0.0f).toDouble()

        Log.d(TAG, "handleIncomingIntent: Intent LOAD: url=$url autoplay=$autoplay")

        currentContentId = url
        currentContentType = contentType
        loadMedia(url)
        player?.playWhenReady = autoplay
        if (currentTime > 0) {
            player?.seekTo((currentTime * 1000).toLong())
        }
    }

    private fun ensureServiceRunning() {
        Log.d(TAG, "ensureServiceRunning: instance=${CastService.instance != null}")

        if (CastService.instance == null) {
            Log.d(TAG, "ensureServiceRunning: starting CastService")

            startForegroundService(Intent(this, CastService::class.java))
        }
    }

    private fun initializePlayer() {
        Log.d(TAG, "initializePlayer")

        player = ExoPlayer.Builder(this).build().also { exoPlayer ->
            playerView.player = exoPlayer
            exoPlayer.playbackParameters = PlaybackParameters(speedManager.currentSpeed)

            exoPlayer.addListener(object : Player.Listener {
                override fun onPlaybackStateChanged(playbackState: Int) {
                    updateCachedMediaStatus()
                }
                override fun onIsPlayingChanged(isPlaying: Boolean) {
                    updateCachedMediaStatus()
                }
                override fun onPlaybackParametersChanged(params: PlaybackParameters) {
                    showSpeedOverlay(params.speed)
                    updateCachedMediaStatus()
                }
            })
        }
    }

    private fun loadMedia(url: String) {
        Log.d(TAG, "loadMedia: url=$url")

        player?.let { exoPlayer ->
            val mediaItem = MediaItem.fromUri(Uri.parse(url))
            exoPlayer.setMediaItem(mediaItem)
            exoPlayer.prepare()
        }
    }

    private fun handleSpeedMessage(message: String) {
        Log.d(TAG, "handleSpeedMessage: message=$message")

        try {
            val json = org.json.JSONObject(message)
            when (json.optString("type")) {
                "SET_SPEED" -> {
                    val speed = json.getDouble("speed").toFloat()
                    setPlaybackSpeed(speed)
                }
                "SPEED_UP" -> setPlaybackSpeed(speedManager.speedUp())
                "SPEED_DOWN" -> setPlaybackSpeed(speedManager.speedDown())
            }
        } catch (e: Exception) {
            Log.e(TAG, "Error handling speed message: $message", e)
        }
    }

    fun setPlaybackSpeed(speed: Float) {
        Log.d(TAG, "setPlaybackSpeed: speed=$speed")

        val clampedSpeed = speedManager.setSpeed(speed)
        player?.playbackParameters = PlaybackParameters(clampedSpeed)
    }

    private fun updateCachedMediaStatus() {
        val handler = CastService.instance?.protocolHandler ?: return
        val exo = player ?: return
        val state = when {
            exo.playbackState == Player.STATE_BUFFERING -> "BUFFERING"
            exo.playbackState == Player.STATE_READY && exo.isPlaying -> "PLAYING"
            exo.playbackState == Player.STATE_READY && !exo.isPlaying -> "PAUSED"
            else -> "IDLE"
        }
        handler.cachedMediaStatus = CastProtocolHandler.MediaStatusInfo(
            contentId = currentContentId,
            contentType = currentContentType,
            duration = (exo.duration / 1000.0).coerceAtLeast(0.0),
            currentTime = exo.currentPosition / 1000.0,
            playerState = state,
            playbackRate = speedManager.currentSpeed
        )
    }

    private fun showSpeedOverlay(speed: Float) {
        speedOverlay.text = "${speed}x"
        speedOverlay.visibility = View.VISIBLE
        speedOverlay.alpha = 1f
        speedOverlay.animate()
            .alpha(0f)
            .setStartDelay(1500)
            .setDuration(500)
            .withEndAction { speedOverlay.visibility = View.GONE }
            .start()
    }

    override fun onKeyDown(keyCode: Int, event: KeyEvent?): Boolean {
        return when (keyCode) {
            KeyEvent.KEYCODE_MEDIA_FAST_FORWARD -> {
                setPlaybackSpeed(speedManager.speedUp())
                true
            }
            KeyEvent.KEYCODE_MEDIA_REWIND -> {
                setPlaybackSpeed(speedManager.speedDown())
                true
            }
            else -> super.onKeyDown(keyCode, event)
        }
    }

    override fun onStart() {
        super.onStart()

        Log.d(TAG, "onStart")

        val filter = IntentFilter().apply {
            addAction(CastService.ACTION_MEDIA_PLAY)
            addAction(CastService.ACTION_MEDIA_PAUSE)
            addAction(CastService.ACTION_MEDIA_SEEK)
            addAction(CastService.ACTION_MEDIA_STOP)
            addAction(CastService.ACTION_SET_SPEED)
            addAction(CastService.ACTION_SET_VOLUME)
            addAction(CastService.ACTION_SPEED_MESSAGE)
        }
        registerReceiver(mediaReceiver, filter, RECEIVER_NOT_EXPORTED)
        mediaStatusUpdater.start()
    }

    override fun onStop() {
        mediaStatusUpdater.stop()
        super.onStop()

        Log.d(TAG, "onStop")

        unregisterReceiver(mediaReceiver)
    }

    override fun onDestroy() {
        super.onDestroy()

        Log.d(TAG, "onDestroy")

        player?.release()
        player = null
    }
}
