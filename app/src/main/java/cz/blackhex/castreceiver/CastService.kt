package cz.blackhex.castreceiver

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.os.Build
import android.os.IBinder
import android.util.Log
import cz.blackhex.castreceiver.cast.CastDiscovery
import cz.blackhex.castreceiver.cast.CastProtocolHandler
import cz.blackhex.castreceiver.cast.CastV2Server

class CastService : Service() {

    companion object {
        private const val TAG = "CastService"
        private const val CHANNEL_ID = "cast_service"
        private const val CHANNEL_ID_LAUNCH = "cast_launch"
        private const val NOTIFICATION_ID = 1

        const val ACTION_MEDIA_LOAD = "cz.blackhex.castreceiver.MEDIA_LOAD"
        const val ACTION_MEDIA_PLAY = "cz.blackhex.castreceiver.MEDIA_PLAY"
        const val ACTION_MEDIA_PAUSE = "cz.blackhex.castreceiver.MEDIA_PAUSE"
        const val ACTION_MEDIA_SEEK = "cz.blackhex.castreceiver.MEDIA_SEEK"
        const val ACTION_MEDIA_STOP = "cz.blackhex.castreceiver.MEDIA_STOP"
        const val ACTION_SET_SPEED = "cz.blackhex.castreceiver.SET_SPEED"
        const val ACTION_SET_VOLUME = "cz.blackhex.castreceiver.SET_VOLUME"
        const val ACTION_SPEED_MESSAGE = "cz.blackhex.castreceiver.SPEED_MESSAGE"

        const val EXTRA_URL = "url"
        const val EXTRA_CONTENT_TYPE = "content_type"
        const val EXTRA_AUTOPLAY = "autoplay"
        const val EXTRA_CURRENT_TIME = "current_time"
        const val EXTRA_SPEED = "speed"
        const val EXTRA_VOLUME_LEVEL = "volume_level"
        const val EXTRA_VOLUME_MUTED = "volume_muted"
        const val EXTRA_MESSAGE = "message"

        var instance: CastService? = null
            private set
    }

    private var castV2Server: CastV2Server? = null
    private var castDiscovery: CastDiscovery? = null
    var protocolHandler: CastProtocolHandler? = null
        private set

    override fun onCreate() {
        super.onCreate()

        Log.d(TAG, "onCreate")

        instance = this
        createNotificationChannel()
        startForeground(NOTIFICATION_ID, buildNotification())
        startCastServer()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        Log.d(TAG, "onStartCommand: action=${intent?.action}")

        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        super.onDestroy()

        Log.d(TAG, "onDestroy")

        castDiscovery?.unregister()
        castV2Server?.stop()
        instance = null
    }

    private fun startCastServer() {
        Log.d(TAG, "startCastServer")

        val handler = CastProtocolHandler(object : CastProtocolHandler.Callback {
            override fun onMediaLoad(url: String, contentType: String?, autoplay: Boolean, currentTime: Double) {
                Log.d(TAG, "onMediaLoad: url=$url, contentType=$contentType, autoplay=$autoplay, currentTime=$currentTime")

                launchPlayer(url, contentType ?: "video/mp4", autoplay, currentTime)
            }

            override fun onMediaPlay() {
                Log.d(TAG, "onMediaPlay")

                sendBroadcast(Intent(ACTION_MEDIA_PLAY).setPackage(packageName))
            }

            override fun onMediaPause() {
                Log.d(TAG, "onMediaPause")

                sendBroadcast(Intent(ACTION_MEDIA_PAUSE).setPackage(packageName))
            }

            override fun onMediaSeek(time: Double) {
                Log.d(TAG, "onMediaSeek: time=$time")

                sendBroadcast(Intent(ACTION_MEDIA_SEEK).setPackage(packageName).apply {
                    putExtra(EXTRA_CURRENT_TIME, time)
                })
            }

            override fun onMediaStop() {
                Log.d(TAG, "onMediaStop")

                sendBroadcast(Intent(ACTION_MEDIA_STOP).setPackage(packageName))
            }

            override fun onSetPlaybackRate(rate: Float) {
                Log.d(TAG, "onSetPlaybackRate: rate=$rate")

                sendBroadcast(Intent(ACTION_SET_SPEED).setPackage(packageName).apply {
                    putExtra(EXTRA_SPEED, rate)
                })
            }

            override fun onSetVolume(level: Double, muted: Boolean) {
                Log.d(TAG, "onSetVolume: level=$level, muted=$muted")

                sendBroadcast(Intent(ACTION_SET_VOLUME).setPackage(packageName).apply {
                    putExtra(EXTRA_VOLUME_LEVEL, level)
                    putExtra(EXTRA_VOLUME_MUTED, muted)
                })
            }

            override fun getCurrentSpeed(): Float {
                Log.d(TAG, "getCurrentSpeed")

                return PlaybackSpeedManager(this@CastService).currentSpeed
            }

            override fun onSpeedMessage(message: String) {
                Log.d(TAG, "onSpeedMessage: message=$message")

                sendBroadcast(Intent(ACTION_SPEED_MESSAGE).setPackage(packageName).apply {
                    putExtra(EXTRA_MESSAGE, message)
                })
            }
        })

        protocolHandler = handler
        castV2Server = CastV2Server(this, handler).also { it.start() }

        val deviceName = Build.MODEL
        castDiscovery = CastDiscovery(this).also { it.register(8009, deviceName) }

        Log.d(TAG, "startCastServer: server started as $deviceName")
    }

    private fun launchPlayer(url: String, contentType: String, autoplay: Boolean, currentTime: Double) {
        Log.d(TAG, "launchPlayer: url=$url, autoplay=$autoplay")

        val intent = Intent(this, CastActivity::class.java).apply {
            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            putExtra(EXTRA_URL, url)
            putExtra(EXTRA_CONTENT_TYPE, contentType)
            putExtra(EXTRA_AUTOPLAY, autoplay)
            putExtra(EXTRA_CURRENT_TIME, currentTime.toFloat())
        }

        startActivity(intent)
    }

    private fun createNotificationChannel() {
        Log.d(TAG, "createNotificationChannel")

        val nm = getSystemService(Context.NOTIFICATION_SERVICE) as NotificationManager

        nm.createNotificationChannel(NotificationChannel(
            CHANNEL_ID,
            "Cast Receiver",
            NotificationManager.IMPORTANCE_LOW
        ).apply {
            description = "Cast receiver service"
            setShowBadge(false)
        })

        nm.createNotificationChannel(NotificationChannel(
            CHANNEL_ID_LAUNCH,
            "Cast Playback",
            NotificationManager.IMPORTANCE_HIGH
        ).apply {
            description = "Launches player when media is cast"
            setShowBadge(false)
            lockscreenVisibility = Notification.VISIBILITY_PUBLIC
        })
    }

    private fun buildNotification(): Notification {
        Log.d(TAG, "buildNotification")

        val pendingIntent = PendingIntent.getActivity(
            this, 0,
            Intent(this, CastActivity::class.java),
            PendingIntent.FLAG_IMMUTABLE
        )
        return Notification.Builder(this, CHANNEL_ID)
            .setContentTitle("Cast Receiver")
            .setContentText("Listening for cast connections")
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setContentIntent(pendingIntent)
            .setOngoing(true)
            .build()
    }
}
