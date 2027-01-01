package com.kartikstudio.app.pipeline

import androidx.media3.common.C
import androidx.media3.common.audio.AudioProcessor
import androidx.media3.common.audio.BaseAudioProcessor
import androidx.media3.common.util.UnstableApi
import com.kartikstudio.engine.AudioEnhancer
import java.nio.ByteBuffer

/**
 * Applies a fixed linear gain followed by the engine's soft-knee peak limiter.
 *
 * The gain is measured once, before export, from a short PCM probe of the source audio so that the
 * normaliser is deterministic (a streaming AGC would drift between preview and export).
 */
@UnstableApi
class LevelProcessor(
    private val linearGain: Float,
    private val ceiling: Float,
    private val sampleRate: Int,
) : BaseAudioProcessor() {

    private var channels = 1
    private var limiters: List<AudioEnhancer.GainLimiter> = emptyList()

    override fun onConfigure(inputAudioFormat: AudioProcessor.AudioFormat): AudioProcessor.AudioFormat {
        if (inputAudioFormat.encoding != C.ENCODING_PCM_16BIT) {
            throw AudioProcessor.UnhandledAudioFormatException(inputAudioFormat)
        }
        channels = inputAudioFormat.channelCount.coerceAtLeast(1)
        limiters = createLimiters()
        return inputAudioFormat
    }

    override fun onFlush() {
        limiters = createLimiters()
    }

    override fun onReset() {
        limiters = emptyList()
        channels = 1
    }

    private fun createLimiters(): List<AudioEnhancer.GainLimiter> = List(channels) {
        AudioEnhancer.GainLimiter(linearGain, ceiling, sampleRate)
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
            val value = shorts[i].toFloat() / 32768f
            val processed = limiters[i % channels].process(value)
            output.putShort((processed.coerceIn(-1f, 1f) * 32767f).toInt().toShort())
        }
        output.flip()
    }
}
