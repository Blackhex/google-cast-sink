package cz.blackhex.castreceiver.cast

import android.content.Context
import android.net.nsd.NsdManager
import android.net.nsd.NsdServiceInfo
import android.util.Log
import java.util.UUID

/**
 * Advertises this device as a Google Cast receiver via mDNS (NSD).
 * Chrome discovers Cast devices by looking for _googlecast._tcp services.
 */
class CastDiscovery(private val context: Context) {

    companion object {
        private const val TAG = "CastDiscovery"
        private const val SERVICE_TYPE = "_googlecast._tcp."
    }

    private var nsdManager: NsdManager? = null
    private var registered = false
    private var lastPort: Int = 0
    private var lastFriendlyName: String = ""

    // NsdManager keeps a map keyed by listener identity and refuses to
    // accept the same instance twice, so each register() needs a fresh
    // listener. The old listener stays alive until its unregister
    // callback fires.
    private var currentListener: NsdManager.RegistrationListener? = null
    @Volatile
    private var rebindPending = false

    // Persistent device ID (UUID without dashes)
    private val deviceId: String by lazy {
        val prefs = context.getSharedPreferences("cast_receiver", Context.MODE_PRIVATE)
        prefs.getString("device_id", null) ?: run {
            val id = UUID.randomUUID().toString().replace("-", "")
            prefs.edit().putString("device_id", id).apply()
            id
        }
    }

    fun register(port: Int, friendlyName: String) {
        nsdManager = context.getSystemService(Context.NSD_SERVICE) as NsdManager
        lastPort = port
        lastFriendlyName = friendlyName

        val serviceInfo = NsdServiceInfo().apply {
            serviceName = friendlyName
            serviceType = SERVICE_TYPE
            setPort(port)

            // TXT records that Chrome expects from a Cast device
            setAttribute("id", deviceId)
            setAttribute("cd", deviceId.take(32))
            setAttribute("ve", "05")
            setAttribute("md", friendlyName)
            setAttribute("ic", "/setup/icon.png")
            setAttribute("fn", friendlyName)
            setAttribute("ca", "4101")   // capabilities: video + audio
            setAttribute("st", "0")      // 0 = idle
            setAttribute("bs", "FA8FCA73")
            setAttribute("nf", "1")
            setAttribute("rs", "")
        }

        val listener = makeListener()
        currentListener = listener
        nsdManager?.registerService(
            serviceInfo,
            NsdManager.PROTOCOL_DNS_SD,
            listener
        )
    }

    fun unregister() {
        val listener = currentListener ?: return
        try {
            nsdManager?.unregisterService(listener)
        } catch (e: Exception) {
            Log.w(TAG, "Error unregistering service", e)
        }
        registered = false
        currentListener = null
    }

    /**
     * Re-publishes the mDNS advertisement, typically after a network
     * change (IP swap, Wi-Fi reconnect). Safe to call even if not
     * currently registered.
     */
    fun rebind() {
        if (lastPort == 0) {
            Log.d(TAG, "rebind: no prior register() call, skipping")
            return
        }
        Log.d(TAG, "rebind: re-publishing mDNS as $lastFriendlyName")
        rebindPending = true
        if (currentListener != null) {
            // unregister is async; the new register() will happen in
            // onServiceUnregistered. Don't call register() here or
            // NsdManager will reject the in-flight listener.
            unregister()
        } else {
            rebindPending = false
            register(lastPort, lastFriendlyName)
        }
    }

    private fun makeListener() = object : NsdManager.RegistrationListener {
        override fun onServiceRegistered(serviceInfo: NsdServiceInfo) {
            Log.d(TAG, "mDNS service registered: ${serviceInfo.serviceName}")
            Log.d(TAG, "  Device ID: $deviceId")
            registered = true
        }

        override fun onRegistrationFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
            Log.e(TAG, "mDNS registration failed: error=$errorCode")
        }

        override fun onServiceUnregistered(serviceInfo: NsdServiceInfo) {
            Log.d(TAG, "mDNS service unregistered")
            registered = false
            if (rebindPending) {
                rebindPending = false
                register(lastPort, lastFriendlyName)
            }
        }

        override fun onUnregistrationFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
            Log.e(TAG, "mDNS unregistration failed: error=$errorCode")
        }
    }
}
