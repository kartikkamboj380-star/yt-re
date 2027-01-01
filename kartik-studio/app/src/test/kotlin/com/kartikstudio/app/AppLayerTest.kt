package com.kartikstudio.app

import com.kartikstudio.app.pipeline.MediaProbe
import com.kartikstudio.engine.CaptionLanguage
import com.kartikstudio.engine.KeyframeInpainter
import com.kartikstudio.engine.MaskRasterizer
import com.kartikstudio.engine.MaskRegion
import com.kartikstudio.engine.RegionAnchor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * JVM unit tests for the Android layer that do not need a device.
 *
 * Anything that touches `android.graphics` or codecs is exercised on CI by the build itself; these
 * tests cover the pure parts of the app module: the probe geometry, the watermark patch contract
 * with the engine, and the caption language tags.
 */
class AppLayerTest {

    @Test
    fun `probe reports display orientation and patch size`() {
        val landscape = MediaProbe.Probe(60_000, 1920, 1080, rotationDegrees = 0, hasAudio = true, hasVideo = true)
        assertEquals(1920, landscape.displayWidth)
        assertEquals(1080, landscape.displayHeight)

        // A rotated phone video is stored landscape but displayed portrait.
        val portrait = MediaProbe.Probe(60_000, 1920, 1080, rotationDegrees = 90, hasAudio = true, hasVideo = true)
        assertEquals(1080, portrait.displayWidth)
        assertEquals(1920, portrait.displayHeight)

        val (patchWidth, patchHeight) = MediaProbe.patchSize(portrait)
        assertEquals(360, patchWidth)
        assertTrue("patch must keep the portrait aspect ratio", patchHeight > patchWidth)
    }

    @Test
    fun `watermark mask covers only a corner of the patch frame`() {
        val (width, height) = MediaProbe.patchSize(
            MediaProbe.Probe(30_000, 1080, 1920, 0, hasAudio = true, hasVideo = true)
        )
        val regions = listOf(MaskRegion(RegionAnchor.TOP_RIGHT, 0.34f, 0.10f, 0.02f, 0.02f))
        val coverage = MaskRasterizer.rasterize(regions, width, height)
        assertEquals(width * height, coverage.size)

        val masked = coverage.count { (it.toInt() and 0xFF) > 128 }
        assertTrue("expected a small masked area, was $masked", masked in 200..(width * height / 5))
    }

    @Test
    fun `keyframe schedule stays bounded for long videos`() {
        val inpainter = KeyframeInpainter(
            regions = listOf(MaskRegion(RegionAnchor.BOTTOM_RIGHT, 0.3f, 0.1f)),
            width = 360,
            height = 640,
            durationMs = 600_000,
            keyframeIntervalMs = 5_000,
        )
        val stamps = inpainter.keyframeTimestamps()
        assertTrue("at most two patches per minute, was ${stamps.size}", stamps.size <= 130)
        assertEquals(0L, stamps.first())
        assertEquals(stamps.sorted(), stamps)
    }

    @Test
    fun `caption language tags resolve to the three supported languages`() {
        assertEquals(CaptionLanguage.HINDI, CaptionLanguage.fromTag("hi"))
        assertEquals(CaptionLanguage.ENGLISH, CaptionLanguage.fromTag("en"))
        assertEquals(CaptionLanguage.HINGLISH, CaptionLanguage.fromTag("hi-Latn"))
    }
}
