package com.freefall.pilot.data

import kotlin.math.hypot
import kotlin.math.roundToInt

/**
 * Precision touchpad pointer math with velocity-based acceleration and sub-pixel
 * remainder accumulation so slow micro-aiming never loses tiny movements to `.toInt()` truncation.
 */
class TrackpadAccumulator {
    private var remX = 0f
    private var remY = 0f

    /** Convert raw touch delta (px) into exact integer desktop pixel delta. */
    fun accumulate(dx: Float, dy: Float, sensitivityLevel: Int): Pair<Int, Int> {
        val sensScale = when (sensitivityLevel) {
            0 -> 0.55f // 精细微调
            2 -> 1.60f // 快速大范围
            else -> 1.00f // 标准
        }
        val speed = hypot(dx.toDouble(), dy.toDouble()).toFloat()
        val accel = when {
            speed < 2.5f -> 0.55f
            speed < 14f -> 0.55f + (speed - 2.5f) / 11.5f * 1.15f
            else -> (1.70f + (speed - 14f) * 0.055f).coerceAtMost(2.85f)
        }
        val gain = sensScale * accel
        remX += dx * gain
        remY += dy * gain

        val ix = remX.toInt()
        val iy = remY.toInt()
        remX -= ix
        remY -= iy
        return ix to iy
    }

    fun reset() {
        remX = 0f
        remY = 0f
    }

    companion object {
        fun wasdStepPx(level: Int): Int = when (level) {
            0 -> 2   // 极细 2px
            2 -> 24  // 快速 24px
            else -> 8 // 精准 8px
        }

        fun wasdDirectionVector(dir: String, stepPx: Int): Pair<Int, Int> = when (dir.lowercase()) {
            "w" -> 0 to -stepPx
            "s" -> 0 to stepPx
            "a" -> -stepPx to 0
            "d" -> stepPx to 0
            else -> 0 to 0
        }

        fun wasdKeyForMode(dir: String, wasdMode: String): String = when (wasdMode) {
            "arrows" -> when (dir.lowercase()) {
                "w" -> "up"
                "s" -> "down"
                "a" -> "left"
                "d" -> "right"
                else -> dir.lowercase()
            }
            else -> dir.lowercase()
        }
    }
}
