package com.freefall.pilot.data

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class TrackpadMathTest {
    @Test
    fun subpixelMicroMovementsAccumulateInsteadOfDroppingToZero() {
        val acc = TrackpadAccumulator()
        var totalX = 0
        repeat(10) {
            val (dx, dy) = acc.accumulate(0.5f, 0f, sensitivityLevel = 1)
            totalX += dx
            assertEquals(0, dy)
        }
        // 10 * 0.5 * 0.55 = 2.75 -> at least 2px emitted instead of 0!
        assertTrue("Expected micro-movements to accumulate, got $totalX", totalX >= 2)
    }

    @Test
    fun fastSwipeHasHigherGainThanSlowMicroAim() {
        val slowAcc = TrackpadAccumulator()
        val fastAcc = TrackpadAccumulator()

        val (slowDx, _) = slowAcc.accumulate(2.0f, 0f, sensitivityLevel = 1)
        val (fastDx, _) = fastAcc.accumulate(20.0f, 0f, sensitivityLevel = 1)

        val slowRatio = slowDx.toFloat() / 2.0f
        val fastRatio = fastDx.toFloat() / 20.0f
        assertTrue("Expected fast ratio ($fastRatio) > slow ratio ($slowRatio)", fastRatio > slowRatio * 1.8f)
    }

    @Test
    fun sensitivityLevelsScalePredictably() {
        val fine = TrackpadAccumulator().accumulate(10f, 0f, sensitivityLevel = 0).first
        val std = TrackpadAccumulator().accumulate(10f, 0f, sensitivityLevel = 1).first
        val fast = TrackpadAccumulator().accumulate(10f, 0f, sensitivityLevel = 2).first
        assertTrue("Expected fine ($fine) < std ($std) < fast ($fast)", fine < std && std < fast)
    }

    @Test
    fun wasdStepAndDirectionMapping() {
        assertEquals(2, TrackpadAccumulator.wasdStepPx(0))
        assertEquals(8, TrackpadAccumulator.wasdStepPx(1))
        assertEquals(24, TrackpadAccumulator.wasdStepPx(2))

        assertEquals(0 to -8, TrackpadAccumulator.wasdDirectionVector("w", 8))
        assertEquals(0 to 8, TrackpadAccumulator.wasdDirectionVector("s", 8))
        assertEquals(-8 to 0, TrackpadAccumulator.wasdDirectionVector("a", 8))
        assertEquals(8 to 0, TrackpadAccumulator.wasdDirectionVector("d", 8))

        assertEquals("w", TrackpadAccumulator.wasdKeyForMode("w", "wasd"))
        assertEquals("up", TrackpadAccumulator.wasdKeyForMode("w", "arrows"))
        assertEquals("left", TrackpadAccumulator.wasdKeyForMode("a", "arrows"))
        assertEquals("down", TrackpadAccumulator.wasdKeyForMode("s", "arrows"))
        assertEquals("right", TrackpadAccumulator.wasdKeyForMode("d", "arrows"))
    }
}
