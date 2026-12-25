package cz.blackhex.castreceiver

import org.junit.Assert.assertEquals
import org.junit.Assert.assertSame
import org.junit.Test

class MediaStatusUpdaterTest {

    @Test
    fun refreshesStatusRepeatedlyWhileRunning() {
        var updateCount = 0
        val scheduled = mutableListOf<Pair<Runnable, Long>>()
        val updater = MediaStatusUpdater(
            schedule = { task, delay -> scheduled += task to delay },
            cancel = {},
            updateStatus = { updateCount++ }
        )

        updater.start()

        assertEquals(1, updateCount)
        assertEquals(250L, scheduled.single().second)

        val scheduledTask = scheduled.single().first
        scheduled.clear()
        scheduledTask.run()

        assertEquals(2, updateCount)
        assertEquals(250L, scheduled.single().second)
        assertSame(scheduledTask, scheduled.single().first)
    }
}
