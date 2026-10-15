package io.ccw100.sandbox.androidsmoke

import org.junit.Assert.assertEquals
import org.junit.Test

class SmokeUnitTest {
    @Test
    fun fixtureIdentityIsStable() {
        assertEquals("android-smoke", listOf("android", "smoke").joinToString("-"))
    }
}
