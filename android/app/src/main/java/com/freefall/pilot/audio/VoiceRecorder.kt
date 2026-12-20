package com.freefall.pilot.audio

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import kotlin.concurrent.thread
import kotlin.math.min
import kotlin.math.sqrt

/**
 * Native 16 kHz / 16-bit / Mono PCM recorder that works cleanly over LAN HTTP
 * without browser HTTPS microphone restrictions. Outputs standard RIFF WAV bytes.
 */
class VoiceRecorder {
    private val sampleRate = 16000
    private var recorder: AudioRecord? = null
    private var pcmBuffer = ByteArrayOutputStream()
    @Volatile private var recording = false
    private var worker: Thread? = null

    @SuppressLint("MissingPermission")
    fun start(onAmplitude: (Float) -> Unit): Boolean {
        if (recording) return false
        val minBuf = AudioRecord.getMinBufferSize(
            sampleRate,
            AudioFormat.CHANNEL_IN_MONO,
            AudioFormat.ENCODING_PCM_16BIT,
        ).coerceAtLeast(4096)

        val rec = try {
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                sampleRate,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                minBuf * 2,
            )
        } catch (_: Exception) {
            AudioRecord(
                MediaRecorder.AudioSource.MIC,
                sampleRate,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                minBuf * 2,
            )
        }

        if (rec.state != AudioRecord.STATE_INITIALIZED) {
            rec.release()
            return false
        }

        pcmBuffer = ByteArrayOutputStream(sampleRate * 2 * 5)
        recorder = rec
        recording = true
        rec.startRecording()

        worker = thread(name = "pilot-voice-rec", isDaemon = true) {
            val shortBuf = ShortArray(minBuf / 2)
            val byteBuf = ByteArray(shortBuf.size * 2)
            while (recording) {
                val read = rec.read(shortBuf, 0, shortBuf.size)
                if (read > 0) {
                    var sumSq = 0.0
                    for (i in 0 until read) {
                        val s = shortBuf[i].toInt()
                        byteBuf[i * 2] = (s and 0xFF).toByte()
                        byteBuf[i * 2 + 1] = ((s shr 8) and 0xFF).toByte()
                        val norm = s / 32768.0
                        sumSq += norm * norm
                    }
                    synchronized(pcmBuffer) {
                        pcmBuffer.write(byteBuf, 0, read * 2)
                    }
                    val rms = sqrt(sumSq / read).toFloat()
                    onAmplitude(min(1f, rms * 5f))
                }
            }
        }
        return true
    }

    fun stopAndBuildWav(): ByteArray? {
        if (!recording) return null
        recording = false
        try {
            worker?.join(600)
        } catch (_: InterruptedException) {}
        try {
            recorder?.stop()
        } catch (_: Exception) {}
        try {
            recorder?.release()
        } catch (_: Exception) {}
        recorder = null
        worker = null

        val pcm = synchronized(pcmBuffer) { pcmBuffer.toByteArray() }
        // Require at least ~0.2s of audio
        if (pcm.size < sampleRate * 2 / 5) return null
        return wrapWav(pcm, sampleRate, 1, 16)
    }

    fun cancel() {
        recording = false
        try { recorder?.stop() } catch (_: Exception) {}
        try { recorder?.release() } catch (_: Exception) {}
        recorder = null
    }

    private fun wrapWav(pcm: ByteArray, sampleRate: Int, channels: Int, bitsPerSample: Int): ByteArray {
        val byteRate = sampleRate * channels * bitsPerSample / 8
        val blockAlign = channels * bitsPerSample / 8
        val header = ByteBuffer.allocate(44).order(ByteOrder.LITTLE_ENDIAN)
        header.put("RIFF".toByteArray(Charsets.US_ASCII))
        header.putInt(36 + pcm.size)
        header.put("WAVE".toByteArray(Charsets.US_ASCII))
        header.put("fmt ".toByteArray(Charsets.US_ASCII))
        header.putInt(16)
        header.putShort(1) // PCM
        header.putShort(channels.toShort())
        header.putInt(sampleRate)
        header.putInt(byteRate)
        header.putShort(blockAlign.toShort())
        header.putShort(bitsPerSample.toShort())
        header.put("data".toByteArray(Charsets.US_ASCII))
        header.putInt(pcm.size)

        val out = ByteArray(44 + pcm.size)
        System.arraycopy(header.array(), 0, out, 0, 44)
        System.arraycopy(pcm, 0, out, 44, pcm.size)
        return out
    }
}
