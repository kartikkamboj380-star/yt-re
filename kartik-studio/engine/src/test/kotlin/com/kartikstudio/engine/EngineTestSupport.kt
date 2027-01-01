package com.kartikstudio.engine

import kotlin.math.PI
import kotlin.math.sin

/** Synthetic test helpers so the engine can be verified without any Android dependency. */
object TestSignals {

    fun solidFrame(width: Int, height: Int, color: Int): IntArray = IntArray(width * height) { color }

    /** Frame with a bright "watermark" rectangle at the given normalised position. */
    fun watermarkFrame(
        width: Int,
        height: Int,
        background: Int,
        watermark: Int,
        rect: NormalizedRect,
    ): IntArray {
        val pixels = IntArray(width * height) { background }
        val px = rect.toPixels(width, height)
        for (y in px.top until px.bottom) {
            for (x in px.left until px.right) {
                pixels[y * width + x] = watermark
            }
        }
        return pixels
    }

    fun sine(frequency: Float, durationMs: Int, sampleRate: Int, amplitude: Float = 0.5f): FloatArray {
        val count = (durationMs / 1000.0 * sampleRate).toInt()
        return FloatArray(count) { i ->
            (amplitude * sin(2.0 * PI * frequency * i / sampleRate)).toFloat()
        }
    }

    fun mix(vararg tracks: FloatArray): FloatArray {
        val size = tracks.minOf { it.size }
        return FloatArray(size) { i ->
            var sum = 0f
            for (track in tracks) sum += track[i]
            sum
        }
    }

    /** Deterministic pseudo-random noise, i.e. the opposite of "music". */
    fun noise(durationMs: Int, sampleRate: Int, amplitude: Float = 0.25f, seed: Long = 42L): FloatArray {
        val count = (durationMs / 1000.0 * sampleRate).toInt()
        var state = seed
        return FloatArray(count) {
            state = state * 6364136223846793005L + 1442695040888963407L
            val value = ((state ushr 33) / Int.MAX_VALUE.toFloat()).coerceIn(-1f, 1f)
            value * amplitude
        }
    }

    /**
     * Speech-like signal: a glide through formant bands whose pitch changes every 60 ms, so there
     * is no steady periodicity across a 250 ms analysis hop. That is exactly what separates speech
     * from a held note, musically and acoustically.
     */
    fun speechLike(durationMs: Int, sampleRate: Int, seed: Long = 7L): FloatArray {
        val count = (durationMs / 1000.0 * sampleRate).toInt()
        val noise = noise(durationMs, sampleRate, amplitude = 0.05f, seed = seed)
        var phase = 0.0
        return FloatArray(count) { i ->
            val syllableIndex = i / (sampleRate * 60 / 1000)
            // Pseudo-random pitch per syllable: 110-220 Hz, never stable across the hop.
            val pitch = 110.0 + ((syllableIndex * 37) % 110)
            phase += 2.0 * PI * pitch / sampleRate
            val syllablePhase = (i.toDouble() / (sampleRate * 0.06)) * 2.0 * PI
            val envelope = (0.4 + 0.6 * kotlin.math.abs(sin(syllablePhase / 2.0))).coerceIn(0.0, 1.0)
            val tone = (0.25 * sin(phase) + 0.12 * sin(2.0 * phase) + 0.05 * sin(3.0 * phase))
            (tone * envelope + noise[i]).toFloat()
        }
    }

    fun toPcm16(samples: FloatArray): ShortArray = ShortArray(samples.size) {
        (samples[it].coerceIn(-1f, 1f) * 32767f).toInt().toShort()
    }
}
