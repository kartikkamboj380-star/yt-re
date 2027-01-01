package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MusicDetectorTest {

    private val sampleRate = 16_000
    private val hopMs = 250L

    /** Compact description of the first few analysis hops, used in failure messages. */
    private fun describe(descriptors: List<AudioDescriptor>): String {
        if (descriptors.isEmpty()) return "none"
        return descriptors.take(4).joinToString(" | ") { d ->
            "rms=${"%.1f".format(java.util.Locale.US, d.rmsDb)}" +
                " flux=${"%.3f".format(java.util.Locale.US, d.spectralFlux)}" +
                " harm=${"%.3f".format(java.util.Locale.US, d.harmonicRatio)}" +
                " peaks=${d.peakCount}" +
                " ton=${"%.3f".format(java.util.Locale.US, d.tonality)}" +
                " purity=${"%.2f".format(java.util.Locale.US, d.peakPurity)}"
        }
    }

    @Test
    fun `a sustained chord is flagged as suspected music`() {
        val chord = TestSignals.mix(
            TestSignals.sine(220f, 6_000, sampleRate, 0.3f),
            TestSignals.sine(330f, 6_000, sampleRate, 0.3f),
            TestSignals.sine(440f, 6_000, sampleRate, 0.3f),
        )
        val descriptors = MusicDetector.describe(chord, sampleRate, hopMs)
        val report = MusicDetector.detect(descriptors, MusicDetectionConfig())

        assertTrue(
            "expected at least one suspected region; descriptors=" + describe(descriptors) +
                " report=" + report.regions,
            report.hasRegions,
        )
        val region = report.regions.first()
        assertTrue("confidence ${region.confidence} should clear the threshold", region.confidence >= 0.55f)
        assertTrue("region should cover most of the clip", region.durationMs > 3_000)
        assertTrue("reasons should explain the detection", region.reasons.isNotEmpty())
    }

    @Test
    fun `white noise is not flagged as music`() {
        val noise = TestSignals.noise(6_000, sampleRate, amplitude = 0.3f)
        val descriptors = MusicDetector.describe(noise, sampleRate, hopMs)
        val report = MusicDetector.detect(descriptors, MusicDetectionConfig())
        assertFalse("noise must not be treated as music: ${report.regions}", report.hasRegions)
    }

    @Test
    fun `speech-like bursts are not flagged as music`() {
        val speech = TestSignals.speechLike(6_000, sampleRate)
        val descriptors = MusicDetector.describe(speech, sampleRate, hopMs)
        val report = MusicDetector.detect(descriptors, MusicDetectionConfig())
        assertFalse("speech must not be treated as music: ${report.regions}", report.hasRegions)
    }

    @Test
    fun `silence is never flagged`() {
        val silence = FloatArray(16_000 * 4)
        val descriptors = MusicDetector.describe(silence, sampleRate, hopMs)
        val report = MusicDetector.detect(descriptors, MusicDetectionConfig())
        assertFalse(report.hasRegions)
    }

    @Test
    fun `disabled detection returns no regions but still reports statistics`() {
        val chord = TestSignals.sine(440f, 3_000, sampleRate, 0.4f)
        val descriptors = MusicDetector.describe(chord, sampleRate, hopMs)
        val report = MusicDetector.detect(descriptors, MusicDetectionConfig(enabled = false))
        assertFalse(report.hasRegions)
        assertTrue(report.analysedHops > 0)
    }

    @Test
    fun `music playing behind speech is detected`() {
        val music = TestSignals.mix(
            TestSignals.sine(196f, 6_000, sampleRate, 0.35f),
            TestSignals.sine(294f, 6_000, sampleRate, 0.35f),
        )
        val speech = TestSignals.speechLike(6_000, sampleRate)
        val mixed = TestSignals.mix(music, speech)
        val descriptors = MusicDetector.describe(mixed, sampleRate, hopMs)
        val report = MusicDetector.detect(descriptors, MusicDetectionConfig())
        assertTrue(
            "music under speech should still be flagged; descriptors=" + describe(descriptors) +
                " report=" + report.regions,
            report.hasRegions,
        )
    }

    @Test
    fun `regions keep their timing and are ordered`() {
        val music = TestSignals.sine(300f, 4_000, sampleRate, 0.4f)
        val silence = FloatArray(16_000 * 2)
        val music2 = TestSignals.mix(
            TestSignals.sine(300f, 4_000, sampleRate, 0.4f),
            TestSignals.sine(450f, 4_000, sampleRate, 0.4f),
        )
        // 5 s of music, 2 s of silence, then 4 s of music.
        val combined = FloatArray(16_000 * 11) { index ->
            when {
                index < 16_000 * 5 -> music.getOrElse(index) { 0f }
                index < 16_000 * 7 -> silence.getOrElse(index - 16_000 * 5) { 0f }
                else -> music2.getOrElse(index - 16_000 * 7) { 0f }
            }
        }
        val descriptors = MusicDetector.describe(combined, sampleRate, hopMs)
        val report = MusicDetector.detect(descriptors, MusicDetectionConfig())
        val sorted = report.regions.sortedBy { it.startMs }
        assertEquals(report.regions, sorted)
        assertTrue(report.regions.all { it.endMs > it.startMs })
    }

    @Test
    fun `very short blips are filtered out`() {
        val descriptors = listOf(
            AudioDescriptor(1_000, -20f, 0.5f, 0.9f, 8, 900f, tonality = 0.6f, peakPurity = 0.9f),
        )
        val report = MusicDetector.detect(descriptors, MusicDetectionConfig(minRegionMs = 5_000))
        assertFalse("a 250 ms blip must not create a region", report.hasRegions)
    }

    @Test
    fun `report documents that it is a heuristic`() {
        assertTrue(MusicDetectionReport.METHOD_DESCRIPTION.contains("heuristic"))
        assertTrue(MusicDetectionReport.METHOD_DESCRIPTION.contains("does not identify"))
    }
}
