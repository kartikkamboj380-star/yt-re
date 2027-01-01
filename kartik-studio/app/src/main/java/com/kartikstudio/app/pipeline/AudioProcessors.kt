package com.kartikstudio.app.pipeline

import androidx.media3.common.C
import androidx.media3.common.audio.AudioProcessor
import androidx.media3.common.audio.BaseAudioProcessor
import androidx.media3.common.util.UnstableApi
import com.kartikstudio.engine.Biquad
import com.kartikstudio.engine.GainEnvelope
import java.nio.ByteBuffer

/**
 * Applies the engine's biquad chain (rumble removal, mud cut, presence lift) to 16-bit PCM.
 *
 * The filter design lives in the pure-JVM engine module; this class is only the Media3 adapter, so
 * the same coefficients can be unit-tested off-device.
 */
@UnstableApi
class AudioEnhanceProcessor(
    private val coefficients: List<FloatArray>,
) : BaseAudioProcessor() {

    private var channels = 1
    private var filters: List<Biquad> = emptyList()

    override fun onConfigure(inputAudioFormat: AudioProcessor.AudioFormat): AudioProcessor.AudioFormat {
        if (inputAudioFormat.encoding != C.ENCODING_PCM_16BIT) {
            throw AudioProcessor.UnhandledAudioFormatException(inputAudioFormat)
        }
        channels = inputAudioFormat.channelCount.coerceAtLeast(1)
        filters = createFilters()
        return inputAudioFormat
    }

    override fun onFlush() {
        filters = createFilters()
    }

    override fun onReset() {
        filters = emptyList()
        channels = 1
    }

    private fun createFilters(): List<Biquad> =
        coefficients.flatMap { section -> List(channels) { Biquad(section) } }

    override fun queueInput(inputBuffer: ByteBuffer) {
        val remaining = inputBuffer.remaining()
        if (remaining < 2) return
        val samples = remaining / 2
        val shorts = ShortArray(samples)
        inputBuffer.asShortBuffer().get(shorts)
        inputBuffer.position(inputBuffer.position() + samples * 2)

        val output = replaceOutputBuffer(samples * 2)
        for (i in shorts.indices) {
            var value = shorts[i].toFloat() / 32768f
            val channel = i % channels
            for (section in coefficients.indices) {
                // One biquad state per channel per section keeps stereo channels independent.
                value = filters[section * channels + channel].process(value)
            }
            output.putShort((value.coerceIn(-1f, 1f) * 32767f).toInt().toShort())
        }
        output.flip()
    }
}
