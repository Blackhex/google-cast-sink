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

        nsdManager?.registerService(
            serviceInfo,
            NsdManager.PROTOCOL_DNS_SD,
            registrationListener
        )
    }

    fun unregister() {
        if (registered) {
            try {
                nsdManager?.unregisterService(registrationListener)
            } catch (e: Exception) {
                Log.w(TAG, "Error unregistering service", e)
            }
            registered = false
        }
    }

    private val registrationListener = object : NsdManager.RegistrationListener {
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
        }

        override fun onUnregistrationFailed(serviceInfo: NsdServiceInfo, errorCode: Int) {
            Log.e(TAG, "mDNS unregistration failed: error=$errorCode")
        }
    }
}
