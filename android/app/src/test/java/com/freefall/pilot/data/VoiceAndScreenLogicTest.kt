package com.freefall.pilot.data

import org.junit.Assert.*
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

class VoiceAndScreenLogicTest {

    @Test
    fun fullscreenNeverOverridesManualQuality() {
        assertEquals("auto", VoiceAndScreenLogic.resolveFullscreenQuality("auto"))
        assertEquals("smooth", VoiceAndScreenLogic.resolveFullscreenQuality("smooth"))
        assertEquals("hd", VoiceAndScreenLogic.resolveFullscreenQuality("hd"))
        assertEquals("native", VoiceAndScreenLogic.resolveFullscreenQuality("native"))
        assertEquals("turbo", VoiceAndScreenLogic.resolveFullscreenQuality("turbo"))
    }

    @Test
    fun parseFfp2HeaderAndDropStaleQualityGenFrames() {
        val jpeg = byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 0x11, 0x22, 0xFF.toByte(), 0xD9.toByte())
        val buf = ByteBuffer.allocate(16 + jpeg.size).order(ByteOrder.BIG_ENDIAN)
        buf.put("FFP2".toByteArray(Charsets.US_ASCII))
        buf.putInt(42)         // seq
        buf.putShort(3)        // qualityGen
        buf.put(3)             // tierCode = hd
        buf.put(1)             // flags = settle crisp
        buf.putShort(11)       // encodeMs
        buf.putShort(25)       // captureMs
        buf.put(jpeg)

        val pkt = VoiceAndScreenLogic.parseFfp2Packet(buf.array())
        assertTrue(pkt.isProto2)
        assertEquals(42, pkt.seq)
        assertEquals(3, pkt.qualityGen)
        assertEquals("hd", pkt.tier)
        assertTrue(pkt.isSettleCrisp)
        assertEquals(11, pkt.encodeMs)
        assertEquals(25, pkt.captureMs)
        assertArrayEquals(jpeg, pkt.jpegBytes)

        // Matching qualityGen accepted; stale qualityGen dropped!
        assertTrue(VoiceAndScreenLogic.shouldAcceptFrame(pkt, expectedQualityGen = 3))
        assertFalse(VoiceAndScreenLogic.shouldAcceptFrame(pkt, expectedQualityGen = 4))

        // Proto=1 raw JPEG remains backward compatible
        val legacy = VoiceAndScreenLogic.parseFfp2Packet(jpeg)
        assertFalse(legacy.isProto2)
        assertTrue(VoiceAndScreenLogic.shouldAcceptFrame(legacy, expectedQualityGen = 99))
    }

    @Test
    fun rapidAgentSwitchesAdoptOnlyLatestConfirmation() {
        // Request 1 returns late after Request 3 already dispatched -> MUST ignore!
        assertFalse(
            VoiceAndScreenLogic.shouldApplySwitchConfirmation(
                requestToken = 1,
                latestRequestToken = 3,
                incomingServerVersion = 5,
                lastAppliedServerVersion = 4,
            ),
        )
        // Latest request with higher version -> accepted!
        assertTrue(
            VoiceAndScreenLogic.shouldApplySwitchConfirmation(
                requestToken = 3,
                latestRequestToken = 3,
                incomingServerVersion = 7,
                lastAppliedServerVersion = 4,
            ),
        )
        // Lower server version even on same token -> rejected!
        assertFalse(
            VoiceAndScreenLogic.shouldApplySwitchConfirmation(
                requestToken = 3,
                latestRequestToken = 3,
                incomingServerVersion = 3,
                lastAppliedServerVersion = 7,
            ),
        )
    }

    @Test
    fun voiceCallbackZeroMisrouteGuardForcesDraftOnAnyTargetDrift() {
        val snap = VoiceRecordingSnapshot(
            voiceSessionId = "vs-1",
            hostBaseUrl = "http://192.168.1.10:8790",
            deviceName = "PC-A",
            pcDirect = false,
            targetAgent = "codex",
            replyTargetTask = null,
            requestedModel = null,
            selectionVersion = 5,
        )

        // Exact match -> AllowSend
        assertEquals(
            VoiceDeliveryDecision.AllowSend,
            VoiceAndScreenLogic.evaluateVoiceCallbackTarget(
                snapshot = snap,
                activeVoiceSessionId = "vs-1",
                currentHostBaseUrl = "http://192.168.1.10:8790",
                currentAgent = "codex",
                currentReplyTaskId = null,
                currentTab = 0,
                currentSelectionVersion = 5,
                estopLocked = false,
            ),
        )

        // Agent switched mid-transcription -> MUST keep in draft (ZERO misroute!)
        val switched = VoiceAndScreenLogic.evaluateVoiceCallbackTarget(
            snapshot = snap,
            activeVoiceSessionId = "vs-1",
            currentHostBaseUrl = "http://192.168.1.10:8790",
            currentAgent = "doubao",
            currentReplyTaskId = null,
            currentTab = 0,
            currentSelectionVersion = 6,
            estopLocked = false,
        )
        assertTrue(switched is VoiceDeliveryDecision.KeepInDraft)

        // E-Stop tripped mid-transcription -> MUST keep in draft!
        val stopped = VoiceAndScreenLogic.evaluateVoiceCallbackTarget(
            snapshot = snap,
            activeVoiceSessionId = "vs-1",
            currentHostBaseUrl = "http://192.168.1.10:8790",
            currentAgent = "codex",
            currentReplyTaskId = null,
            currentTab = 0,
            currentSelectionVersion = 5,
            estopLocked = true,
        )
        assertTrue(stopped is VoiceDeliveryDecision.KeepInDraft)

        // Voice session cancelled/superseded -> MUST keep in draft!
        val staleSession = VoiceAndScreenLogic.evaluateVoiceCallbackTarget(
            snapshot = snap,
            activeVoiceSessionId = "vs-2",
            currentHostBaseUrl = "http://192.168.1.10:8790",
            currentAgent = "codex",
            currentReplyTaskId = null,
            currentTab = 0,
            currentSelectionVersion = 5,
            estopLocked = false,
        )
        assertTrue(staleSession is VoiceDeliveryDecision.KeepInDraft)
    }

    @Test
    fun staleScreenTimerDetectsFreezeAboveThreshold() {
        assertEquals(0, VoiceAndScreenLogic.staleSeconds(1000L, 2500L, thresholdMs = 2000L))
        assertEquals(2, VoiceAndScreenLogic.staleSeconds(1000L, 3200L, thresholdMs = 2000L))
        assertEquals(5, VoiceAndScreenLogic.staleSeconds(1000L, 6100L, thresholdMs = 2000L))
    }
}
