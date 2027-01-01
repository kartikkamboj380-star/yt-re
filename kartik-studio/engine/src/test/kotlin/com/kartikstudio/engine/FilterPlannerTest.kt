package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class FilterPlannerTest {

    @Test
    fun `disabled preset and zero strength are identity`() {
        val plan = FilterPlanner.plan(VideoFilterPreset.NONE, VideoAnalysis.UNKNOWN, 1f)
        assertTrue(plan.isIdentity)
        val weak = FilterPlanner.plan(VideoFilterPreset.VIVID, VideoAnalysis.UNKNOWN, 0f)
        assertTrue(weak.isIdentity)
    }

    @Test
    fun `auto mode brightens dark footage and leaves contrast alone when it is fine`() {
        val dark = VideoAnalysis(meanLuma = 0.15f, contrast = 0.3f, saturation = 0.3f,
            sharpness = 0.4f, sampledFrames = 12, sceneChangeRate = 0.1f)
        val plan = FilterPlanner.plan(VideoFilterPreset.AUTO, dark, 1f)
        assertTrue("dark footage must be brightened, was ${plan.brightness}", plan.brightness > 0.05f)
        assertTrue("brightness must be clamped", plan.brightness <= 0.25f)
        assertTrue("already good contrast must not be pushed hard", plan.contrast <= 0.06f)
    }

    @Test
    fun `auto mode darkens over-bright footage`() {
        val bright = VideoAnalysis(meanLuma = 0.95f, contrast = 0.35f, saturation = 0.3f,
            sharpness = 0.4f, sampledFrames = 12, sceneChangeRate = 0.1f)
        val plan = FilterPlanner.plan(VideoFilterPreset.AUTO, bright, 1f)
        assertTrue("over-bright footage must be darkened", plan.brightness < 0f)
    }

    @Test
    fun `auto mode boosts saturation for flat footage and sharpening for soft footage`() {
        val flat = VideoAnalysis(meanLuma = 0.5f, contrast = 0.4f, saturation = 0.05f,
            sharpness = 0.05f, sampledFrames = 12, sceneChangeRate = 0.1f)
        val plan = FilterPlanner.plan(VideoFilterPreset.AUTO, flat, 1f)
        assertTrue(plan.saturation >= 0.08f)
        assertTrue(plan.sharpen >= 0.15f)
    }

    @Test
    fun `auto mode without measurements falls back to a neutral correction`() {
        val plan = FilterPlanner.plan(VideoFilterPreset.AUTO, VideoAnalysis.UNKNOWN, 1f)
        assertEquals(0f, plan.brightness, 0.0001f)
        assertTrue(plan.contrast > 0f)
        assertTrue(plan.saturation > 0f)
    }

    @Test
    fun `strength scales every preset proportionally`() {
        val analysis = VideoAnalysis.UNKNOWN
        val full = FilterPlanner.plan(VideoFilterPreset.VIVID, analysis, 1f)
        val half = FilterPlanner.plan(VideoFilterPreset.VIVID, analysis, 0.5f)
        assertEquals(full.contrast / 2f, half.contrast, 0.0001f)
        assertEquals(full.saturation / 2f, half.saturation, 0.0001f)
    }

    @Test
    fun `mono removes colour`() {
        val plan = FilterPlanner.plan(VideoFilterPreset.MONO, VideoAnalysis.UNKNOWN, 1f)
        assertTrue(plan.saturation <= -0.9f)
    }
}
