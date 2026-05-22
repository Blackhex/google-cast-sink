package cz.blackhex.castreceiver

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log

class CastBootReceiver : BroadcastReceiver() {

    companion object {
        private const val TAG = "CastBootReceiver"
    }

    override fun onReceive(context: Context, intent: Intent) {
        Log.d(TAG, "onReceive: action=${intent.action}")

        val action = intent.action
        if (action == Intent.ACTION_BOOT_COMPLETED
            || action == Intent.ACTION_MY_PACKAGE_REPLACED
        ) {
            Log.d(TAG, "onReceive: $action \u2014 starting CastService")

            try {
                val serviceIntent = Intent(context, CastService::class.java)
                context.startForegroundService(serviceIntent)

                Log.d(TAG, "onReceive: startForegroundService called successfully")
            } catch (e: Exception) {
                Log.e(TAG, "onReceive: failed to start CastService", e)
            }
        }
    }
}
