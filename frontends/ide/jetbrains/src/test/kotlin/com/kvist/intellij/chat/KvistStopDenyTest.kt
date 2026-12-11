package com.kvist.intellij.chat

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class KvistStopDenyTest {
    @Test
    fun stoppingNeverAnswersTheForeignStateQuestion() {
        assertFalse(deniedOnStop("foreign_state"))
    }

    @Test
    fun otherRequestsAreStillDeniedOnStop() {
        assertTrue(deniedOnStop(null))
        assertTrue(deniedOnStop("tool_approval"))
    }
}
