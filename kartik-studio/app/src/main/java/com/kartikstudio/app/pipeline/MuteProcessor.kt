package com.kartikstudio.app.pipeline

import androidx.media3.common.C
import androidx.media3.common.audio.AudioProcessor
import androidx.media3.common.audio.BaseAudioProcessor
import androidx.media3.common.util.UnstableApi
import com.kartikstudio.engine.GainEnvelope
import java.nio.ByteBuffer

/**
 * Applies the copyright-music protection envelope: fades the protected passages down to silence
 * (mute/replace) or to a ducking level, and leaves everything else untouched.
 *
 * The envelope itself is built by the engine (`GainEnvelope`), so the timing of every fade is
 * verified by unit tests rather than by ear.
 */
@UnstableApi
class MuteProcessor(
    private val envelope: FloatArray,
    private val hopMs: Long,
    private val sampleRate: Int,
) : BaseAudioProcessor() {

    private var channels = 1
    private var framesProcessed = 0L

    override fun onConfigure(inputAudioFormat: AudioProcessor.AudioFormat): AudioProcessor.AudioFormat {
        if (inputAudioFormat.encoding != C.ENCODING_PCM_16BIT) {
            throw AudioProcessor.UnhandledAudioFormatException(inputAudioFormat)
        }
        channels = inputAudioFormat.channelCount.coerceAtLeast(1)
        return inputAudioFormat
    }

    override fun onFlush() {
        framesProcessed = 0L
    }

    override fun onReset() {
        framesProcessed = 0L
        channels = 1
    }

    override fun queueInput(inputBuffer: ByteBuffer) {
        val remaining = inputBuffer.remaining()
        if (remaining < 2) return
        val samples = remaining / 2
        val shorts = ShortArray(samples)
        inputBuffer.asShortBuffer().get(shorts)
        inputBuffer.position(inputBuffer.position() + samples * 2)

        val output = replaceOutputBuffer(samples * 2)
        for (i in shorts.indices) {
            if (i % channels == 0) {
                // Timestamp of this audio frame, so the envelope follows the real time axis.
                val timestampMs = framesProcessed * 1000L / sampleRate
                currentGain = GainEnvelope.gainAt(envelope, hopMs, timestampMs)
                framesProcessed++
            }
            val value = shorts[i].toFloat() * currentGain
            output.putShort(value.toInt().coerceIn(-32768, 32767).toShort())
        }
        output.flip()
    }

    private var currentGain = 1f
}
