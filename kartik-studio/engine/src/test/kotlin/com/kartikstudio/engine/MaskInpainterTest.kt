package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MaskInpainterTest {

    private val background = 0xFF3366AA.toInt()
    private val watermark = 0xFFFFFFFF.toInt()

    @Test
    fun `inpainting removes the watermark colour from the masked area`() {
        val width = 120
        val height = 80
        val rect = NormalizedRect(0.6f, 0.05f, 0.95f, 0.25f)
        val frame = TestSignals.watermarkFrame(width, height, background, watermark, rect)
        val coverage = MaskRasterizer.rasterize(
            listOf(MaskRegion(RegionAnchor.TOP_RIGHT, 0.35f, 0.2f, 0.05f, 0.05f, 0.3f)), width, height
        )

        val changed = MaskInpainter.inpaintInPlace(frame, width, height, coverage)
        assertTrue("expected masked pixels to be processed", changed > 0)

        // No pixel inside the mask may still be the pure watermark colour.
        var remainingWhite = 0
        for (y in 0 until height) {
            for (x in 0 until width) {
                if ((coverage[y * width + x].toInt() and 0xFF) > 128 &&
                    frame[y * width + x] == watermark
                ) {
                    remainingWhite++
                }
            }
        }
        assertEquals("watermark colour should be fully replaced", 0, remainingWhite)
    }

    @Test
    fun `fill is pulled from the surrounding background`() {
        val width = 80
        val height = 80
        val rect = NormalizedRect(0.25f, 0.25f, 0.75f, 0.75f)
        val frame = TestSignals.watermarkFrame(width, height, background, watermark, rect)
        val coverage = MaskRasterizer.rasterize(
            listOf(MaskRegion(RegionAnchor.CENTER, 0.5f, 0.5f, featherFraction = 0.1f,
                shape = MaskShape.RECT)), width, height
        )
        MaskInpainter.inpaintInPlace(frame, width, height, coverage)

        val center = frame[(height / 2) * width + width / 2]
        val r = (center shr 16) and 0xFF
        val g = (center shr 8) and 0xFF
        val b = center and 0xFF
        // The fill must be close to the blue background, not white and not black.
        assertEquals("red channel", 0x33.toDouble(), r.toDouble(), 12.0)
        assertEquals("green channel", 0x66.toDouble(), g.toDouble(), 12.0)
        assertEquals("blue channel", 0xAA.toDouble(), b.toDouble(), 12.0)
    }

    @Test
    fun `pixels outside the mask are never modified`() {
        val width = 64
        val height = 64
        val frame = TestSignals.solidFrame(width, height, background)
        val original = frame.copyOf()
        val coverage = MaskRasterizer.rasterize(
            listOf(MaskRegion(RegionAnchor.BOTTOM_LEFT, 0.3f, 0.2f)), width, height
        )
        MaskInpainter.inpaintInPlace(frame, width, height, coverage)
        for (i in frame.indices) {
            if ((coverage[i].toInt() and 0xFF) == 0) {
                assertEquals("pixel $i outside the mask changed", original[i], frame[i])
            }
        }
    }

    @Test
    fun `an empty mask leaves the frame untouched`() {
        val frame = TestSignals.solidFrame(32, 32, background)
        val original = frame.copyOf()
        val changed = MaskInpainter.inpaintInPlace(frame, 32, 32, ByteArray(32 * 32))
        assertEquals(0, changed)
        assertTrue(original.contentEquals(frame))
    }

    @Test
    fun `keyframe inpainting replaces the overlay on a synthetic video`() {
        val width = 160
        val height = 90
        val rect = NormalizedRect(0.7f, 0.05f, 0.95f, 0.2f)
        val sampler = FrameSampler { _ -> TestSignals.watermarkFrame(width, height, background, watermark, rect) }
        val inpainter = KeyframeInpainter(
            regions = listOf(MaskRegion(RegionAnchor.TOP_RIGHT, 0.25f, 0.15f, 0.05f, 0.05f)),
            width = width,
            height = height,
            durationMs = 10_000,
            keyframeIntervalMs = 5_000,
        )
        val keyframes = inpainter.buildKeyframes(sampler)
        assertEquals(3, keyframes.size) // 0ms, 5000ms, 9999ms
        val destination = TestSignals.watermarkFrame(width, height, background, watermark, rect)
        KeyframeInpainter.compositeAt(destination, keyframes, inpainter.coverage, 2_500)

        val covered = (0 until width * height).count {
            (inpainter.coverage[it].toInt() and 0xFF) > 128 && destination[it] == watermark
        }
        assertEquals(0, covered)
    }

    @Test
    fun `a moving scene cross-fades between keyframe patches`() {
        val width = 60
        val height = 40
        val keyframes = listOf(
            InpaintKeyframe(0, TestSignals.solidFrame(width, height, 0xFF000000.toInt())),
            InpaintKeyframe(1_000, TestSignals.solidFrame(width, height, 0xFFFFFFFF.toInt())),
        )
        val coverage = ByteArray(width * height) { 255.toByte() }
        val destination = TestSignals.solidFrame(width, height, 0xFF00FF00.toInt())
        KeyframeInpainter.compositeAt(destination, keyframes, coverage, 500)

        val value = destination[0]
        assertNotEquals(0xFF000000.toInt(), value)
        assertNotEquals(0xFFFFFFFF.toInt(), value)
        val grey = (value shr 16) and 0xFF
        assertTrue("expected a mid-tone blend at the midpoint, got $grey", grey in 100..160)
    }
}
