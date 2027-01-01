package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class FrameAnalyzerTest {

    @Test
    fun `a mid grey frame has mid luma and no contrast`() {
        val frame = TestSignals.solidFrame(40, 40, 0xFF808080.toInt())
        val stats = FrameAnalyzer.analyze(frame, 40, 40)
        assertEquals(0.5f, stats.meanLuma, 0.02f)
        assertEquals(0f, stats.contrast, 0.02f)
        assertEquals(0f, stats.saturation, 0.02f)
    }

    @Test
    fun `dark and bright frames are measured correctly`() {
        val dark = FrameAnalyzer.analyze(TestSignals.solidFrame(32, 32, 0xFF101010.toInt()), 32, 32)
        val bright = FrameAnalyzer.analyze(TestSignals.solidFrame(32, 32, 0xFFF0F0F0.toInt()), 32, 32)
        assertTrue(dark.meanLuma < 0.15f)
        assertTrue(bright.meanLuma > 0.85f)
    }

    @Test
    fun `saturated colour has high saturation and sharp edges raise sharpness`() {
        val color = FrameAnalyzer.analyze(TestSignals.solidFrame(32, 32, 0xFFFF0000.toInt()), 32, 32)
        assertTrue("pure red is fully saturated: ${color.saturation}", color.saturation > 0.9f)

        val stripes = IntArray(40 * 40) { i ->
            val x = i % 40
            if (x % 2 == 0) 0xFF000000.toInt() else 0xFFFFFFFF.toInt()
        }
        val sharp = FrameAnalyzer.analyze(stripes, 40, 40, sampleStep = 1)
        assertTrue("stripes must read as sharp: ${sharp.sharpness}", sharp.sharpness > 0.4f)
    }

    @Test
    fun `aggregate detects flat dark soft footage`() {
        val stats = FrameStats(meanLuma = 0.2f, contrast = 0.1f, saturation = 0.05f, sharpness = 0.05f)
        val analysis = FrameAnalyzer.aggregate((0..10).map { it * 1_000L to stats })
        assertTrue(analysis.isDark)
        assertTrue(analysis.isLowContrast)
        assertTrue(analysis.isFlat)
        assertTrue(analysis.isSoft)
        assertEquals(11, analysis.sampledFrames)
    }

    @Test
    fun `aggregate counts scene changes`() {
        val stats = (0..10).map { i ->
            val luma = if (i % 2 == 0) 0.1f else 0.9f
            i * 1_000L to FrameStats(luma, 0.3f, 0.3f, 0.3f)
        }
        val analysis = FrameAnalyzer.aggregate(stats)
        assertTrue("expected scene change rate, was ${analysis.sceneChangeRate}",
            analysis.sceneChangeRate > 0.8f)
    }

    @Test
    fun `empty input yields the unknown analysis`() {
        assertEquals(VideoAnalysis.UNKNOWN, FrameAnalyzer.aggregate(emptyList()))
    }
}
