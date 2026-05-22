package cz.blackhex.castreceiver

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiManager
import android.os.Build
import android.os.IBinder
import android.util.Log
import cz.blackhex.castreceiver.cast.CastDiscovery
import cz.blackhex.castreceiver.cast.CastProtocolHandler
import cz.blackhex.castreceiver.cast.CastV2Server
import java.net.Inet4Address
import java.net.InetAddress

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

    // Wi-Fi keep-alive: high-power radio so AirPlay/Cast latency doesn't
    // spike when the screen sleeps, plus multicast lock so mDNS / SSDP
    // packets keep being delivered (Android drops multicast in power-save
    // by default). Mirrors AirReceiver's `AirReceiverService.c()`.
    private var wifiLock: WifiManager.WifiLock? = null
    private var multicastLock: WifiManager.MulticastLock? = null

    // Dynamic network-change re-bind (AirReceiver's NetworkStateReceiver
    // pattern). Tracks the active IP and re-publishes mDNS whenever it
    // changes, so the receiver survives 2.4 <-> 5 GHz roaming, tethering
    // switches, etc.
    private var connectivityManager: ConnectivityManager? = null
    private var networkCallback: ConnectivityManager.NetworkCallback? = null
    @Volatile
    private var lastIp: String? = null

    override fun onCreate() {
        super.onCreate()

        Log.d(TAG, "onCreate")

        instance = this
        createNotificationChannel()
        startInForeground()
        acquireWifiLocks()
        startCastServer()
        registerNetworkCallback()
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        Log.d(TAG, "onStartCommand: action=${intent?.action}")

        return START_STICKY
    }

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onDestroy() {
        super.onDestroy()

        Log.d(TAG, "onDestroy")

        unregisterNetworkCallback()
        releaseWifiLocks()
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

    private fun startInForeground() {
        // On Android 10+ we must declare the foreground service type at
        // start time so the OS knows this is a media-playback service
        // and exempts us from background-execution limits. On 14+ this
        // is enforced and matches FOREGROUND_SERVICE_MEDIA_PLAYBACK.
        val notification = buildNotification()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            startForeground(
                NOTIFICATION_ID, notification,
                ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK
            )
        } else {
            startForeground(NOTIFICATION_ID, notification)
        }
    }

    private fun acquireWifiLocks() {
        val wifi = applicationContext.getSystemService(Context.WIFI_SERVICE)
                as? WifiManager ?: return
        // Multicast lock so mDNS / SSDP keep being delivered with the
        // screen off (Android drops multicast in power-save by default).
        multicastLock = wifi.createMulticastLock("CastReceiver").apply {
            setReferenceCounted(false)
            acquire()
        }
        // High-perf Wi-Fi lock: keeps the radio out of power-save so
        // streaming latency stays low. WIFI_MODE_FULL_HIGH_PERF is
        // deprecated; on API 29+ use WIFI_MODE_FULL_LOW_LATENCY.
        val mode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.Q) {
            WifiManager.WIFI_MODE_FULL_LOW_LATENCY
        } else {
            @Suppress("DEPRECATION")
            WifiManager.WIFI_MODE_FULL_HIGH_PERF
        }
        wifiLock = wifi.createWifiLock(mode, "CastReceiver").apply {
            setReferenceCounted(false)
            acquire()
        }
        Log.d(TAG, "Acquired multicast + Wi-Fi locks (mode=$mode)")
    }

    private fun releaseWifiLocks() {
        try { multicastLock?.takeIf { it.isHeld }?.release() } catch (_: Exception) {}
        try { wifiLock?.takeIf { it.isHeld }?.release() } catch (_: Exception) {}
        multicastLock = null
        wifiLock = null
    }

    private fun registerNetworkCallback() {
        val cm = applicationContext.getSystemService(Context.CONNECTIVITY_SERVICE)
                as? ConnectivityManager ?: return
        connectivityManager = cm
        val request = NetworkRequest.Builder()
            .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
            .addTransportType(NetworkCapabilities.TRANSPORT_ETHERNET)
            .build()
        val cb = object : ConnectivityManager.NetworkCallback() {
            override fun onLinkPropertiesChanged(network: Network, lp: LinkProperties) {
                val ip = pickIPv4(lp) ?: return
                val prev = lastIp
                if (prev == null) {
                    // First fire after registerNetworkCallback() — just
                    // seed lastIp. mDNS is already published on the
                    // current interface so no rebind needed.
                    Log.d(TAG, "Initial network IP: $ip")
                    lastIp = ip
                    return
                }
                if (ip != prev) {
                    Log.d(TAG, "Network IP changed: $prev -> $ip; rebinding mDNS")
                    lastIp = ip
                    castDiscovery?.rebind()
                }
            }

            override fun onLost(network: Network) {
                Log.d(TAG, "Network lost: $network")
            }
        }
        networkCallback = cb
        try {
            cm.registerNetworkCallback(request, cb)
        } catch (e: Exception) {
            Log.w(TAG, "registerNetworkCallback failed", e)
        }
    }

    private fun unregisterNetworkCallback() {
        val cb = networkCallback ?: return
        try { connectivityManager?.unregisterNetworkCallback(cb) } catch (_: Exception) {}
        networkCallback = null
        connectivityManager = null
    }

    private fun pickIPv4(lp: LinkProperties): String? {
        for (la in lp.linkAddresses) {
            val addr: InetAddress = la.address
            if (addr is Inet4Address && !addr.isLoopbackAddress) {
                return addr.hostAddress
            }
        }
        return null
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
