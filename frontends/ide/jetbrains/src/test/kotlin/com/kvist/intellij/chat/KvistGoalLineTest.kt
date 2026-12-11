package com.kvist.intellij.chat

import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class KvistGoalLineTest {
    private fun parsed(line: String?) = JsonParser.parseString(line).asJsonObject

    @Test
    fun aGoalIsAlwaysAGoalMessage() {
        val message = parsed(goalLine("fix the build"))
        assertEquals("goal", message.get("type").asString)
        assertEquals("fix the build", message.get("text").asString)
    }

    @Test
    fun textThatLooksLikeJsonStaysTheGoalsText() {
        val message = parsed(goalLine("""{"name": "x"}"""))
        assertEquals("goal", message.get("type").asString)
        assertEquals("""{"name": "x"}""", message.get("text").asString)
    }

    @Test
    fun lineBreaksSurvive() {
        assertEquals("a\nb", parsed(goalLine("a\r\nb\n")).get("text").asString)
    }

    @Test
    fun aBlankGoalIsNotSent() {
        assertNull(goalLine("  \n"))
    }
}
