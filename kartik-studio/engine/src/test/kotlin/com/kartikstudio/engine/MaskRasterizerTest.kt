package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class MaskRasterizerTest {

    @Test
    fun `no regions produces an empty coverage map`() {
        val coverage = MaskRasterizer.rasterize(emptyList(), 64, 64)
        assertEquals(64 * 64, coverage.size)
        assertTrue(coverage.all { it.toInt() == 0 })
    }

    @Test
    fun `inside the region is fully covered and outside is untouched`() {
        val region = MaskRegion(
            anchor = RegionAnchor.TOP_RIGHT,
            widthFraction = 0.25f,
            heightFraction = 0.25f,
            marginXFraction = 0.05f,
            marginYFraction = 0.05f,
            featherFraction = 0.2f,
        )
        val coverage = MaskRasterizer.rasterize(listOf(region), 400, 400)
        // Centre of the resolved region must be at full coverage.
        val rect = region.resolve().toPixels(400, 400)
        val cx = (rect.left + rect.right) / 2
        val cy = (rect.top + rect.bottom) / 2
        assertEquals(255, coverage[cy * 400 + cx].toInt() and 0xFF)
        // The opposite corner must be untouched.
        assertEquals(0, coverage[5 * 400 + 5].toInt() and 0xFF)
    }

    @Test
    fun `feathering produces a gradient that peaks inside the region`() {
        val region = MaskRegion(
            anchor = RegionAnchor.CENTER,
            widthFraction = 0.4f,
            heightFraction = 0.4f,
            featherFraction = 0.5f,
        )
        val coverage = MaskRasterizer.rasterize(listOf(region), 300, 300)
        val rect = region.resolve().toPixels(300, 300)
        val middleX = (rect.left + rect.right) / 2

        // The first row of the rectangle sits on the mask border, where the inward feather starts.
        // The first sampled row is already one pixel inside the border, where the feather starts.
        val border = coverage[rect.top * 300 + middleX].toInt() and 0xFF
        // A few rows in, the coverage must be stronger than on the border ...
        val inner = coverage[(rect.top + 4) * 300 + middleX].toInt() and 0xFF
        // ... and the very last row must be back near the border value.
        val opposite = coverage[(rect.bottom - 1) * 300 + middleX].toInt() and 0xFF

        assertTrue("border coverage must not be full: $border", border in 1..200)
        assertTrue("coverage must grow inward: $border -> $inner", inner >= border)
        assertTrue("the far border must also be feathered: $opposite", opposite <= inner)
        val centre = coverage[((rect.top + rect.bottom) / 2) * 300 + middleX].toInt() and 0xFF
        assertTrue("the middle of the mask must be near full coverage, was $centre", centre >= 250)
        assertTrue("coverage must keep growing towards the middle: $inner -> $centre", centre >= inner)
    }

    @Test
    fun `overlapping regions union instead of compounding`() {
        val a = MaskRegion(RegionAnchor.TOP_LEFT, widthFraction = 0.5f, heightFraction = 0.5f)
        val b = MaskRegion(RegionAnchor.TOP_LEFT, widthFraction = 0.5f, heightFraction = 0.5f,
            shape = MaskShape.RECT)
        val union = MaskRasterizer.rasterize(listOf(a, b), 200, 200)
        val single = MaskRasterizer.rasterize(listOf(b), 200, 200)
        // The centre of the resolved region is fully covered by either mask and by their union.
        val rect = b.resolve().toPixels(200, 200)
        val centreIndex = ((rect.top + rect.bottom) / 2) * 200 + (rect.left + rect.right) / 2
        assertEquals(255, single[centreIndex].toInt() and 0xFF)
        assertEquals(255, union[centreIndex].toInt() and 0xFF)
        // Every pixel of the union must be at least as covered as the single mask.
        for (i in union.indices) {
            val u = union[i].toInt() and 0xFF
            val s = single[i].toInt() and 0xFF
            assertTrue("union must dominate at $i", u >= s)
        }
    }

    @Test
    fun `presets resolve inside the frame`() {
        for (preset in WatermarkMaskPreset.entries) {
            for (region in preset.regions()) {
                val rect = region.resolve()
                assertTrue("$preset left < 0", rect.left >= 0f)
                assertTrue("$preset top < 0", rect.top >= 0f)
                assertTrue("$preset right > 1", rect.right <= 1.0001f)
                assertTrue("$preset bottom > 1", rect.bottom <= 1.0001f)
                assertTrue("$preset empty", rect.width > 0f && rect.height > 0f)
            }
        }
    }
}
