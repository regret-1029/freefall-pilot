package com.freefall.pilot.data

import java.nio.ByteBuffer
import java.nio.ByteOrder

data class ParsedFfp2Frame(
    val isProto2: Boolean,
    val seq: Int,
    val qualityGen: Int,
    val tier: String,
    val isSettleCrisp: Boolean,
    val encodeMs: Int,
    val captureMs: Int,
    val jpegBytes: ByteArray,
)

sealed class VoiceDeliveryDecision {
    data object AllowSend : VoiceDeliveryDecision()
    data class KeepInDraft(val reason: String) : VoiceDeliveryDecision()
}

/**
 * Pure, framework-free P0/P1 client invariants so every screen-quality, switch-version,
 * and zero-misroute voice guarantee is directly verified by fast JVM unit tests.
 */
object VoiceAndScreenLogic {
    private val TIER_BY_CODE = mapOf(
        1 to "turbo",
        2 to "smooth",
        3 to "hd",
        4 to "native",
    )

    fun tierFromCode(code: Int): String = TIER_BY_CODE[code] ?: "smooth"

    fun normalizeQuality(quality: String?): String = when (quality?.trim()?.lowercase()) {
        "turbo" -> "turbo"
        "smooth" -> "smooth"
        "hd" -> "hd"
        "native", "ultra" -> "native"
        else -> "auto"
    }

    fun nextQualityCycle(current: String): String = when (normalizeQuality(current)) {
        "auto" -> "hd"
        "hd" -> "native"
        "native" -> "smooth"
        "smooth" -> "turbo"
        else -> "auto"
    }

    /** Fullscreen ONLY changes layout — it MUST NEVER force-override the user's chosen quality tier! */
    fun resolveFullscreenQuality(currentQuality: String): String = normalizeQuality(currentQuality)

    /** Parse `FFP2` 16-byte header (`!4sIHBBHH`) or fall back cleanly to raw proto=1 JPEG bytes. */
    fun parseFfp2Packet(raw: ByteArray): ParsedFfp2Frame {
        if (raw.size > 16 &&
            raw[0] == 'F'.code.toByte() &&
            raw[1] == 'F'.code.toByte() &&
            raw[2] == 'P'.code.toByte() &&
            raw[3] == '2'.code.toByte()
        ) {
            val bb = ByteBuffer.wrap(raw, 4, 12).order(ByteOrder.BIG_ENDIAN)
            val seq = bb.int
            val qualityGen = bb.short.toInt() and 0xFFFF
            val tierCode = bb.get().toInt() and 0xFF
            val flags = bb.get().toInt() and 0xFF
            val encodeMs = bb.short.toInt() and 0xFFFF
            val captureMs = bb.short.toInt() and 0xFFFF
            val jpeg = raw.copyOfRange(16, raw.size)
            return ParsedFfp2Frame(
                isProto2 = true,
                seq = seq,
                qualityGen = qualityGen,
                tier = tierFromCode(tierCode),
                isSettleCrisp = (flags and 1) != 0,
                encodeMs = encodeMs,
                captureMs = captureMs,
                jpegBytes = jpeg,
            )
        }
        return ParsedFfp2Frame(
            isProto2 = false,
            seq = 0,
            qualityGen = 0,
            tier = "unknown",
            isSettleCrisp = false,
            encodeMs = 0,
            captureMs = 0,
            jpegBytes = raw,
        )
    }

    /** Drop frames encoded for a previous quality generation so quality switches never flash old-tier frames. */
    fun shouldAcceptFrame(packet: ParsedFfp2Frame, expectedQualityGen: Int): Boolean {
        if (!packet.isProto2) return true
        return packet.qualityGen == (expectedQualityGen and 0xFFFF)
    }

    /** Only adopt the newest agent-switch confirmation; stale/out-of-order responses are discarded. */
    fun shouldApplySwitchConfirmation(
        requestToken: Int,
        latestRequestToken: Int,
        incomingServerVersion: Int,
        lastAppliedServerVersion: Int,
    ): Boolean {
        if (requestToken < latestRequestToken) return false
        if (incomingServerVersion > 0 && incomingServerVersion < lastAppliedServerVersion) return false
        return true
    }

    /**
     * Zero-misroute voice guard: compares the immutable snapshot captured at mic-press against live UI state.
     * Any drift (agent switched, reply target changed, E-Stop tripped, host changed, newer voice session)
     * forces the late transcript into the draft input box instead of auto-sending to the wrong agent!
     */
    fun evaluateVoiceCallbackTarget(
        snapshot: VoiceRecordingSnapshot,
        activeVoiceSessionId: String,
        currentHostBaseUrl: String,
        currentAgent: String,
        currentReplyTaskId: Int?,
        currentTab: Int,
        currentSelectionVersion: Int,
        estopLocked: Boolean,
    ): VoiceDeliveryDecision {
        if (estopLocked) {
            return VoiceDeliveryDecision.KeepInDraft("急停已触发，语音文字已保留在草稿箱（未发送）")
        }
        if (snapshot.voiceSessionId != activeVoiceSessionId) {
            return VoiceDeliveryDecision.KeepInDraft("语音已过期或被取消，文字已保留在草稿箱")
        }
        if (snapshot.hostBaseUrl != currentHostBaseUrl) {
            return VoiceDeliveryDecision.KeepInDraft("已切换电脑连接，语音文字已保留在草稿箱")
        }
        val curPcDirect = currentTab == 1
        if (snapshot.pcDirect != curPcDirect) {
            return VoiceDeliveryDecision.KeepInDraft("已切换控制模式，语音文字已保留在草稿箱")
        }
        if (!snapshot.pcDirect) {
            if (snapshot.targetAgent != currentAgent || snapshot.selectionVersion != currentSelectionVersion) {
                return VoiceDeliveryDecision.KeepInDraft("识别期间已切换助手，语音文字已保留在草稿箱（防止错投）")
            }
            if (snapshot.replyTargetTask?.localId != currentReplyTaskId) {
                return VoiceDeliveryDecision.KeepInDraft("回复目标已变更，语音文字已保留在草稿箱")
            }
        }
        return VoiceDeliveryDecision.AllowSend
    }

    /** Compute screen freeze duration in whole seconds (0 when fresh). */
    fun staleSeconds(lastFrameMonoMs: Long, nowMonoMs: Long, thresholdMs: Long = 2000L): Int {
        if (lastFrameMonoMs <= 0L) return 0
        val diff = nowMonoMs - lastFrameMonoMs
        return if (diff >= thresholdMs) (diff / 1000L).toInt() else 0
    }
}
