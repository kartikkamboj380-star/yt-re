package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.PI
import kotlin.math.abs
import kotlin.math.sin
import kotlin.math.sqrt

class AudioEnhancerTest {

    private val sampleRate = 48_000

    @Test
    fun `disabled enhancement produces no filters`() {
        assertTrue(AudioEnhancer.filterChain(sampleRate, AudioEnhancement(enabled = false)).isEmpty())
    }

    @Test
    fun `chain starts with a high pass and adds clarity stages`() {
        val chain = AudioEnhancer.filterChain(sampleRate, AudioEnhancement())
        assertTrue("expected at least the high-pass section", chain.size >= 3)
        // The high-pass must attenuate DC.
        val biquad = Biquad(chain[0])
        var last = 0f
        repeat(2000) { last = biquad.process(1f) }
        assertTrue("DC must be blocked, residual=$last", abs(last) < 0.05f)
    }

    @Test
    fun `high pass removes rumble below the cutoff and keeps the speech band`() {
        val cutoff = 400f
        // A 50 Hz sine has a steady-state RMS of amplitude / sqrt(2) = 0.495.
        val rumble = rmsAfter(sine(50f, 48_000), Biquad(BiquadFactory.highPass(sampleRate, cutoff)))
        val speech = rmsAfter(sine(1_000f, 48_000), Biquad(BiquadFactory.highPass(sampleRate, cutoff)))
        assertTrue("50 Hz must be attenuated below a quarter of its level: $rumble", rumble < 0.25f)
        assertTrue("1 kHz must pass through at unity: $speech", speech > 0.48f)
        assertTrue("speech must be far above rumble", speech > rumble * 3f)
    }

    @Test
    fun `high shelf boosts presence without touching low frequencies`() {
        // Unity gain for a sine of amplitude 0.7 is 0.495 RMS; +6 dB is a factor of ~2.
        val boosted = rmsAfter(sine(10_000f, 48_000), Biquad(BiquadFactory.highShelf(sampleRate, 6_500f, 6f)))
        val untouched = rmsAfter(sine(200f, 48_000), Biquad(BiquadFactory.highShelf(sampleRate, 6_500f, 6f)))
        assertTrue("10 kHz must be boosted well above unity: $boosted", boosted > 0.75f)
        assertEquals("200 Hz must stay at unity", UNITY_RMS, untouched, 0.02f)
    }

    @Test
    fun `peaking filter is unity gain far from the centre frequency`() {
        val peak = Biquad(BiquadFactory.peaking(sampleRate, 3_200f, 6f, q = 1.2f))
        val far = rmsAfter(sine(100f, 48_000), peak)
        assertEquals("a peaking filter must not change distant frequencies", UNITY_RMS, far, 0.02f)
    }

    @Test
    fun `limiter never exceeds the ceiling`() {
        val limiter = AudioEnhancer.GainLimiter(gain = 8f, ceiling = 0.9f, rateHz = sampleRate)
        var peak = 0f
        val source = sine(440f, 500, amplitude = 0.9f)
        for (sample in source) {
            val processed = limiter.process(sample)
            peak = maxOf(peak, abs(processed))
        }
        assertTrue("limiter overshoot: $peak", peak <= 0.9001f)
    }

    @Test
    fun `limiter applies the configured gain below the ceiling`() {
        val limiter = AudioEnhancer.GainLimiter(gain = 2f, ceiling = 1f, rateHz = sampleRate)
        val source = sine(440f, 100, amplitude = 0.1f)
        var peak = 0f
        for (sample in source) peak = maxOf(peak, abs(limiter.process(sample)))
        assertEquals(0.2f, peak, 0.02f)
    }

    @Test
    fun `gain computation targets the requested loudness`() {
        val gain = AudioEnhancer.gainForTarget(-30f, -16f)
        assertEquals(Math.pow(10.0, 14.0 / 20.0).toFloat(), gain, 0.01f)
    }

    @Test
    fun `level helpers measure pcm correctly`() {
        val full = ShortArray(1000) { 32767 }
        assertEquals(0f, AudioEnhancer.peakDb(full), 0.2f)
        val half = ShortArray(1000) { 16384 }
        assertEquals(-6.02f, AudioEnhancer.peakDb(half), 0.2f)
        assertEquals(-6.02f, AudioEnhancer.rmsDb(half), 0.2f)
    }

    @Test
    fun `the full chain raises a quiet speech-like signal to the target loudness`() {
        val config = AudioEnhancement(enabled = true, loudnessTargetDb = -16f)
        val input = TestSignals.sine(800f, 1_000, sampleRate, amplitude = 0.02f)
        val currentRmsDb = AudioEnhancer.rmsDb(TestSignals.toPcm16(input))
        val gain = AudioEnhancer.gainForTarget(currentRmsDb, config.loudnessTargetDb)
        assertTrue("quiet input needs substantial gain", gain > 3f)

        val filters = AudioEnhancer.filterChain(sampleRate, config).map { Biquad(it) }
        val limiter = AudioEnhancer.GainLimiter(gain = gain, ceiling = 0.89f, rateHz = sampleRate)
        var peak = 0f
        for (sample in input) {
            var value = sample
            for (filter in filters) value = filter.process(value)
            peak = maxOf(peak, abs(limiter.process(value)))
        }
        assertTrue("output must stay inside the ceiling: $peak", peak <= 0.89f)
        assertTrue("output must be boosted above the input: $peak", peak > 0.02f)
    }

    private companion object {
        /** RMS of a sine with amplitude 0.7, i.e. what unity gain looks like on the rms helper. */
        const val UNITY_RMS = 0.7071f * 0.7f
    }

    private fun sine(frequency: Float, count: Int, amplitude: Float = 0.7f): FloatArray =
        FloatArray(count) { i -> (amplitude * sin(2.0 * PI * frequency * i / sampleRate)).toFloat() }

    private fun rmsAfter(samples: FloatArray, filter: Biquad): Float {
        var sum = 0.0
        val skip = samples.size / 4
        var counted = 0
        for ((index, sample) in samples.withIndex()) {
            val value = filter.process(sample)
            if (index >= skip) {
                sum += value * value
                counted++
            }
        }
        return sqrt(sum / counted).toFloat()
    }
}
