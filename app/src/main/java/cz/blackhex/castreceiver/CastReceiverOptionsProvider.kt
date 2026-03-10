package cz.blackhex.castreceiver

import android.content.Context
import android.util.Log
import com.google.android.gms.cast.tv.CastReceiverOptions

class CastReceiverOptionsProvider : com.google.android.gms.cast.tv.ReceiverOptionsProvider {

    companion object {
        private const val TAG = "CastReceiver"
        const val CAST_APP_ID = "94D6EAF4"
        const val SPEED_NAMESPACE = "urn:x-cast:cz.blackhex.castreceiver.speed"
    }

    override fun getOptions(context: Context): CastReceiverOptions {
        Log.d(TAG, "getOptions: appId=$CAST_APP_ID, customNamespace=$SPEED_NAMESPACE, package=${context.packageName}")
        return CastReceiverOptions.Builder(context)
            .setCastAppId(CAST_APP_ID)
            .setCustomNamespaces(
                listOf(SPEED_NAMESPACE)
            )
            .setStatusText("Cast Receiver Ready")
            .build()
    }
}
