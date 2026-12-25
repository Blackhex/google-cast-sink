package cz.blackhex.castreceiver

internal class MediaStatusUpdater(
    private val schedule: (Runnable, Long) -> Unit,
    private val cancel: (Runnable) -> Unit,
    private val updateStatus: () -> Unit
) {
    private companion object {
        const val UPDATE_INTERVAL_MS = 250L
    }

    private val task = object : Runnable {
        override fun run() {
            updateStatus()
            schedule(this, UPDATE_INTERVAL_MS)
        }
    }

    fun start() {
        cancel(task)
        task.run()
    }

    fun stop() {
        cancel(task)
    }
}
