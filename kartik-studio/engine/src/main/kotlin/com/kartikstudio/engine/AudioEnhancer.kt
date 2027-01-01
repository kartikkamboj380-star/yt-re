package com.kartikstudio.engine

import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.pow
import kotlin.math.sqrt

/**
 * Sample-rate aware biquad coefficients (RBJ cookbook).
 *
 * The coefficients are plain `FloatArray(5)` in transposed direct form II order
 * `[b0, b1, b2, a1, a2]`, which is the layout the on-device `AudioProcessor` consumes directly.
 */
object BiquadFactory {

    /**
     * 2nd-order Butterworth high-pass.
     *
     * The RBJ high-pass takes an unnormalised `alpha`; to get a Butterworth response the damping has
     * to be `1 / sqrt(2)`, implemented as `alpha = sin(w0) / 2 * sqrt(2)`.
     */
    fun highPass(sampleRate: Int, cutoffHz: Float): FloatArray {
        val w0 = 2.0 * Math.PI * (cutoffHz.coerceIn(20f, sampleRate / 2f - 1f) / sampleRate)
        val cosW0 = kotlin.math.cos(w0)
        val alpha = kotlin.math.sin(w0) / 2.0 * kotlin.math.sqrt(2.0)
        val a0 = 1.0 + alpha
        return floatArrayOf(
            ((1.0 + cosW0) / 2.0 / a0).toFloat(),
            (-(1.0 + cosW0) / a0).toFloat(),
            ((1.0 + cosW0) / 2.0 / a0).toFloat(),
            (-2.0 * cosW0 / a0).toFloat(),
            ((1.0 - alpha) / a0).toFloat(),
        )
    }

    fun highShelf(sampleRate: Int, cutoffHz: Float, gainDb: Float, slope: Float = 0.9f): FloatArray {
        val a = 10.0.pow(gainDb / 40.0)
        val w0 = 2.0 * Math.PI * (cutoffHz.coerceIn(20f, sampleRate / 2f - 1f) / sampleRate)
        val cosW0 = kotlin.math.cos(w0)
        val sinW0 = kotlin.math.sin(w0)
        val alpha = sinW0 / 2.0 * sqrt(((a + 1 / a) * (1 / slope - 1) + 2).coerceAtLeast(0.0001))
        val twoSqrtAalpha = 2.0 * sqrt(a) * alpha

        val a0 = (a + 1) - (a - 1) * cosW0 + twoSqrtAalpha
        return floatArrayOf(
            (a * ((a + 1) + (a - 1) * cosW0 + twoSqrtAalpha) / a0).toFloat(),
            (-2 * a * ((a - 1) + (a + 1) * cosW0) / a0).toFloat(),
            (a * ((a + 1) + (a - 1) * cosW0 - twoSqrtAalpha) / a0).toFloat(),
            (2 * ((a - 1) - (a + 1) * cosW0) / a0).toFloat(),
            ((((a + 1) - (a - 1) * cosW0 - twoSqrtAalpha)) / a0).toFloat(),
        )
    }

    fun peaking(sampleRate: Int, centerHz: Float, gainDb: Float, q: Float = 1.0f): FloatArray {
        val a = 10.0.pow(gainDb / 40.0)
        val w0 = 2.0 * Math.PI * (centerHz.coerceIn(20f, sampleRate / 2f - 1f) / sampleRate)
        val cosW0 = kotlin.math.cos(w0)
        val alpha = kotlin.math.sin(w0) / (2.0 * q)
        val a0 = 1 + alpha / a
        return floatArrayOf(
            ((1 + alpha * a) / a0).toFloat(),
            (-2 * cosW0 / a0).toFloat(),
            ((1 - alpha * a) / a0).toFloat(),
            (-2 * cosW0 / a0).toFloat(),
            ((1 - alpha / a) / a0).toFloat(),
        )
    }
}

/** A single biquad section in transposed direct form II. */
class Biquad(private val coefficients: FloatArray) {
    private var z1 = 0f
    private var z2 = 0f

    fun reset() {
        z1 = 0f; z2 = 0f
    }

    fun process(input: Float): Float {
        val output = coefficients[0] * input + z1
        z1 = coefficients[1] * input - coefficients[3] * output + z2
        z2 = coefficients[2] * input - coefficients[4] * output
        return output
    }
}

/**
 * Builds the audio-processing chain for a [AudioEnhancement] configuration.
 *
 * The chain is: high-pass (rumble/handling noise) -> low-mid cut (mud) -> presence peak +
 * high shelf (voice clarity). Order matters: filtering before gain keeps the normaliser and limiter
 * from reacting to rumble that is about to be removed.
 */
object AudioEnhancer {

    fun filterChain(sampleRate: Int, config: AudioEnhancement): List<FloatArray> {
        val c = config.normalized()
        if (!c.enabled) return emptyList()

        val chain = ArrayList<FloatArray>()
        // Cutoff spans ~150 Hz (gentle, keeps male fundamentals) to ~400 Hz (aggressive rumble and
        // handling-noise removal) as the user raises the noise-suppression strength.
        val hpCutoff = 150f + 250f * c.noiseSuppressionStrength
        chain.add(BiquadFactory.highPass(sampleRate, hpCutoff))

        // Pull down the boxy 250-400 Hz region that small phone mics over-emphasise.
        val mudGainDb = -2.5f * c.noiseSuppressionStrength
        if (abs(mudGainDb) > 0.2f) {
            chain.add(BiquadFactory.peaking(sampleRate, 300f, mudGainDb, q = 1.1f))
        }

        val presenceDb = 3.0f * c.voiceClarity
        if (presenceDb > 0.2f) {
            chain.add(BiquadFactory.peaking(sampleRate, 3_200f, presenceDb, q = 0.9f))
            chain.add(BiquadFactory.highShelf(sampleRate, 6_500f, 1.8f * c.voiceClarity))
        }
        return chain
    }

    /**
     * Simple inline gain + limiter, applied after the biquads.
     *
     * `gain` is linear (1.0 = unity). The limiter is a soft-knee peak limiter with instant attack
     * and a 40 ms release, which is gentle enough for speech and fast enough to stop overs.
     */
    class GainLimiter(
        private val gain: Float,
        private val ceiling: Float,
        private val rateHz: Int,
    ) {
        private var envelope = 0f
        private val releaseCoefficient = exp(-1.0 / (0.04 * rateHz)).toFloat()

        fun process(sample: Float): Float {
            val boosted = sample * gain
            val magnitude = abs(boosted)
            envelope = if (magnitude > envelope) magnitude else envelope * releaseCoefficient
            if (envelope <= 0f) return 0f
            val target = if (envelope > ceiling) ceiling / envelope else 1f
            return (boosted * target).coerceIn(-ceiling, ceiling)
        }

        fun reset() {
            envelope = 0f
        }
    }

    /** Peak level of interleaved 16-bit PCM, in dBFS. Used by tests and by the normaliser. */
    fun peakDb(pcm: ShortArray): Float {
        var peak = 0
        for (sample in pcm) {
            val magnitude = abs(sample.toInt())
            if (magnitude > peak) peak = magnitude
        }
        if (peak == 0) return Float.NEGATIVE_INFINITY
        return (20.0 * kotlin.math.log10(peak / 32768.0)).toFloat()
    }

    /** RMS level of interleaved 16-bit PCM, in dBFS. */
    fun rmsDb(pcm: ShortArray): Float {
        if (pcm.isEmpty()) return Float.NEGATIVE_INFINITY
        var sum = 0.0
        for (sample in pcm) {
            val v = sample / 32768.0
            sum += v * v
        }
        val rms = sqrt(sum / pcm.size)
        if (rms <= 0.0) return Float.NEGATIVE_INFINITY
        return (20.0 * kotlin.math.log10(rms)).toFloat()
    }

    /** Linear gain needed to move [currentRmsDb] to the configured loudness target. */
    fun gainForTarget(currentRmsDb: Float, targetDb: Float): Float {
        if (currentRmsDb.isInfinite()) return 1f
        val delta = targetDb - currentRmsDb
        return 10.0.pow(delta / 20.0).toFloat().coerceIn(0.05f, 12f)
    }
}
