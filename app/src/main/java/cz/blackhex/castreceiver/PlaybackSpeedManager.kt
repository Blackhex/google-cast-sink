package cz.blackhex.castreceiver

import android.content.Context
import android.content.SharedPreferences

class PlaybackSpeedManager(context: Context) {

    companion object {
        private val DEFAULT_SPEEDS = floatArrayOf(0.25f, 0.5f, 0.75f, 1.0f, 1.25f, 1.5f, 1.75f, 2.0f, 3.0f, 4.0f)
        private const val DEFAULT_SPEED = 1.0f
        private const val MIN_SPEED = 0.25f
        private const val MAX_SPEED = 4.0f
        private const val PREF_KEY = "playback_speed"
    }

    private val prefs: SharedPreferences =
        context.getSharedPreferences("cast_receiver", Context.MODE_PRIVATE)

    val availableSpeeds: FloatArray = DEFAULT_SPEEDS
    var currentSpeed: Float = prefs.getFloat(PREF_KEY, DEFAULT_SPEED)
        private set

    /**
     * Set exact speed, clamped to [MIN_SPEED, MAX_SPEED].
     * @return the actual speed value applied
     */
    fun setSpeed(speed: Float): Float {
        currentSpeed = speed.coerceIn(MIN_SPEED, MAX_SPEED)
        prefs.edit().putFloat(PREF_KEY, currentSpeed).apply()
        return currentSpeed
    }

    /**
     * Step up to the next predefined speed.
     * @return the new speed value
     */
    fun speedUp(): Float {
        val nextSpeed = availableSpeeds.firstOrNull { it > currentSpeed } ?: availableSpeeds.last()
        return setSpeed(nextSpeed)
    }

    fun speedDown(): Float {
        val prevSpeed = availableSpeeds.lastOrNull { it < currentSpeed } ?: availableSpeeds.first()
        return setSpeed(prevSpeed)
    }

    fun reset(): Float {
        return setSpeed(DEFAULT_SPEED)
    }
}
