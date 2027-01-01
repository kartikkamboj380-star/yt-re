package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class ProcessingPipelineTest {

    private val media = MediaInfo(
        durationMs = 30_000,
        width = 1080,
        height = 1920,
        hasAudio = true,
    )

    private val musicReport = MusicDetectionReport(
        regions = listOf(SuspectRegion(5_000, 12_000, 0.8f, listOf("sustained harmonic energy"))),
        analysedHops = 120,
        averageHarmonicRatio = 0.5f,
        averageFlux = 0.25f,
        averagePeakCount = 4.5f,
    )

    private val captionTrack = CaptionTrack(
        language = CaptionLanguage.HINGLISH,
        cues = listOf(CaptionCue(0, 2_000, "kaise ho aap", CaptionLanguage.HINGLISH)),
        origin = CaptionTrack.Origin.GENERATED,
    )

    @Test
    fun `a full configuration enables every processing stage`() {
        val plan = ProcessingPipeline.plan(
            config = ProcessingConfig(
                videoFilter = VideoFilterPreset.AUTO,
                watermark = WatermarkConfig(preset = WatermarkMaskPreset.TOP_RIGHT),
            ),
            media = media,
            analysis = VideoAnalysis.UNKNOWN,
            musicReport = musicReport,
            captionTracks = listOf(captionTrack),
            replacementTrackName = null,
        )
        // Every stage of the pipeline must be planned; check them by index so no stage name can be
        // silently dropped while its detail text changes.
        assertEquals(7, plan.stages.size)
        assertTrue("decode stage", plan.stages[0].enabled)
        assertTrue("video filter stage", plan.stages[1].enabled)
        assertTrue("watermark stage", plan.stages[2].enabled)
        assertTrue("audio stage", plan.stages[3].enabled)
        assertTrue("music protection stage", plan.stages[4].enabled)
        assertTrue("caption stage", plan.stages[5].enabled)
        assertTrue("mux stage", plan.stages[6].enabled)
        assertEquals(1, plan.watermarkRegions.size)
        assertEquals(1, plan.musicProtection.actions.size)
    }

    @Test
    fun `a minimal configuration skips the expensive stages`() {
        val plan = ProcessingPipeline.plan(
            config = ProcessingConfig(
                videoFilter = VideoFilterPreset.NONE,
                audio = AudioEnhancement(enabled = false),
                captions = CaptionConfig(enabled = false),
                music = MusicDetectionConfig(enabled = false),
                musicAction = MusicAction.NONE,
                watermark = WatermarkConfig(preset = WatermarkMaskPreset.NONE),
            ),
            media = media,
            analysis = VideoAnalysis.UNKNOWN,
            musicReport = MusicDetectionReport(emptyList(), 0, 0f, 0f, 0f),
            captionTracks = emptyList(),
            replacementTrackName = null,
        )
        assertTrue("decode stage always runs", plan.stages[0].enabled)
        assertFalse("watermark stage must be skipped", plan.stages[2].enabled)
        assertFalse("audio stage must be skipped", plan.stages[3].enabled)
        assertFalse("music protection must be skipped", plan.stages[4].enabled)
        assertFalse("caption stage must be skipped", plan.stages[5].enabled)
        assertTrue("mux stage always runs", plan.stages[6].enabled)
    }

    @Test
    fun `progress weights add up to one across enabled stages`() {
        val plan = ProcessingPipeline.plan(
            config = ProcessingConfig(),
            media = media,
            analysis = VideoAnalysis.UNKNOWN,
            musicReport = musicReport,
            captionTracks = listOf(captionTrack),
            replacementTrackName = null,
        )
        assertEquals(0f, plan.progressAfter(0), 0.001f)
        assertEquals(1f, plan.progressAfter(plan.stages.size), 0.001f)
        val mid = plan.progressAfter(plan.stages.size / 2)
        assertTrue("mid progress should be between 0 and 1, was $mid", mid in 0.2f..0.8f)
    }

    @Test
    fun `replacement without a track degrades to mute and warns`() {
        val plan = ProcessingPipeline.plan(
            config = ProcessingConfig(musicAction = MusicAction.REPLACE),
            media = media,
            analysis = VideoAnalysis.UNKNOWN,
            musicReport = musicReport,
            captionTracks = emptyList(),
            replacementTrackName = null,
        )
        assertTrue(plan.warnings.any { it.contains("no replacement track") })
    }

    @Test
    fun `missing audio disables audio stages and warns`() {
        val silent = media.copy(hasAudio = false)
        val plan = ProcessingPipeline.plan(
            config = ProcessingConfig(),
            media = silent,
            analysis = VideoAnalysis.UNKNOWN,
            musicReport = musicReport,
            captionTracks = listOf(captionTrack),
            replacementTrackName = null,
        )
        assertFalse("audio stage needs audio", plan.stages[3].enabled)
        assertFalse("music protection needs audio", plan.stages[4].enabled)
        assertFalse("captions need audio", plan.stages[5].enabled)
        assertTrue(plan.warnings.any { it.contains("no audio track") })
    }

    @Test
    fun `watermark removal always states its limitation`() {
        val plan = ProcessingPipeline.plan(
            config = ProcessingConfig(watermark = WatermarkConfig(preset = WatermarkMaskPreset.BOTTOM_RIGHT)),
            media = media,
            analysis = VideoAnalysis.UNKNOWN,
            musicReport = musicReport,
            captionTracks = emptyList(),
            replacementTrackName = null,
        )
        assertTrue(plan.warnings.any { it.contains("cannot restore") })
    }

    @Test
    fun `custom mask regions are combined with the preset`() {
        val plan = ProcessingPipeline.plan(
            config = ProcessingConfig(
                watermark = WatermarkConfig(
                    preset = WatermarkMaskPreset.TOP_LEFT,
                    customRegions = listOf(MaskRegion(RegionAnchor.BOTTOM_CENTER, 0.5f, 0.1f)),
                )
            ),
            media = media,
            analysis = VideoAnalysis.UNKNOWN,
            musicReport = musicReport,
            captionTracks = emptyList(),
            replacementTrackName = null,
        )
        assertEquals(2, plan.watermarkRegions.size)
    }
}
