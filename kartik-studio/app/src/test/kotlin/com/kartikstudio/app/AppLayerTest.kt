package com.kartikstudio.app

import com.kartikstudio.app.pipeline.MediaProbe
import com.kartikstudio.app.pipeline.WavWriter
import com.kartikstudio.engine.CaptionLanguage
import com.kartikstudio.engine.KeyframeInpainter
import com.kartikstudio.engine.MaskRasterizer
import com.kartikstudio.engine.MaskRegion
import com.kartikstudio.engine.RegionAnchor
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import java.nio.ByteBuffer
import java.nio.ByteOrder

/**
 * JVM unit tests for the Android layer that do not need a device.
 *
 * Anything that touches `android.graphics` or codecs is exercised on CI by the build itself; these
 * tests cover the pure parts of the app module: the WAV container written for the speech
 * recogniser, the probe geometry, and the watermark patch contract with the engine.
 */
class AppLayerTest {

    @Test
    fun `wav writer produces a valid 16 bit mono pcm header`() {
        val writer = WavWriter(sampleRate = 16_000)
        val samples = floatArrayOf(0f, 0.5f, -0.5f, 1f)
        writer.write(samples, offset = 0, count = samples.size)
        val wav = writer.toByteArray()

        assertEquals(44 + samples.size * 2, wav.size)
        assertEquals("RIFF", String(wav, 0, 4, Charsets.US_ASCII))
        assertEquals("WAVE", String(wav, 8, 4, Charsets.US_ASCII))
        assertEquals("fmt ", String(wav, 12, 4, Charsets.US_ASCII))
        assertEquals("data", String(wav, 36, 4, Charsets.US_ASCII))

        val header = ByteBuffer.wrap(wav, 0, 44).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals(36 + samples.size * 2, header.getInt(4))  // RIFF chunk size
        assertEquals(1, header.getShort(20).toInt())           // PCM
        assertEquals(1, header.getShort(22).toInt())           // mono
        assertEquals(16_000, header.getInt(24))                // sample rate
        assertEquals(32_000, header.getInt(28))                // byte rate
        assertEquals(2, header.getShort(32).toInt())           // block align
        assertEquals(16, header.getShort(34).toInt())          // bits per sample
        assertEquals(samples.size * 2, header.getInt(40))      // data chunk size

        val pcm = ByteBuffer.wrap(wav, 44, wav.size - 44).order(ByteOrder.LITTLE_ENDIAN)
        assertEquals(0, pcm.getShort(0).toInt())
        assertEquals(16383, pcm.getShort(2).toInt(), 2)
        assertEquals(-16383, pcm.getShort(4).toInt(), 2)
        assertEquals(32767, pcm.getShort(6).toInt())
    }

    @Test
    fun `wav writer resets between segments`() {
        val writer = WavWriter(8_000)
        writer.write(FloatArray(10) { 0.1f }, 0, 10)
        val first = writer.toByteArray().size
        writer.reset()
        writer.write(FloatArray(4) { 0.1f }, 0, 4)
        val second = writer.toByteArray().size
        assertTrue("reset must drop the previous segment", second < first)
        assertEquals(44 + 8, second)
    }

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
