package com.kartikstudio.engine

import kotlin.math.abs
import kotlin.math.min

/**
 * Turns [MaskRegion]s into coverage masks.
 *
 * The output is a single-channel coverage map: `0` means "source pixel is untouched", `255` means
 * "this pixel is fully inside the watermark region". Intermediate values form the feathered edge
 * which keeps the blend seam invisible after the neighbouring pixels have been smeared over it.
 */
object MaskRasterizer {

    /**
     * Rasterises every region into one combined coverage map of `width * height` bytes.
     *
     * Regions are unioned with `max()` so overlapping masks stay neutral rather than compounding.
     */
    fun rasterize(
        regions: List<MaskRegion>,
        width: Int,
        height: Int,
    ): ByteArray {
        require(width > 0 && height > 0) { "frame must be non-empty" }
        val coverage = ByteArray(width * height)
        if (regions.isEmpty()) return coverage

        for (region in regions) {
            val rect = region.resolve().toPixels(width, height)
            if (rect.isEmpty) continue
            stampRegion(coverage, width, height, rect, region.featherFraction, region.shape)
        }
        return coverage
    }

    private fun stampRegion(
        coverage: ByteArray,
        width: Int,
        height: Int,
        rect: IntRect,
        featherFraction: Float,
        shape: MaskShape,
    ) {
        val minSide = min(rect.width, rect.height).coerceAtLeast(1)
        val featherPx = (minSide * featherFraction.coerceIn(0f, 0.95f)).coerceAtLeast(1f)
        val halfW = rect.width / 2f
        val halfH = rect.height / 2f
        val centerX = rect.left + halfW
        val centerY = rect.top + halfH
        val cornerRadius = if (shape == MaskShape.ROUNDED) min(halfW, halfH) * 0.5f else 0f

        val xStart = rect.left.coerceIn(0, width)
        val xEnd = rect.right.coerceIn(0, width)
        val yStart = rect.top.coerceIn(0, height)
        val yEnd = rect.bottom.coerceIn(0, height)

        for (y in yStart until yEnd) {
            for (x in xStart until xEnd) {
                // Signed distance to the (rounded) rectangle: negative inside, 0 on the border.
                val dx = abs(x + 0.5f - centerX) - (halfW - cornerRadius)
                val dy = abs(y + 0.5f - centerY) - (halfH - cornerRadius)
                val outside = kotlin.math.sqrt(
                    maxOf(dx, 0f) * maxOf(dx, 0f) + maxOf(dy, 0f) * maxOf(dy, 0f)
                )
                val distance = outside + min(maxOf(dx, dy), 0f) - cornerRadius

                // The feather runs inward from the border so that a mask is always strongest at its
                // edges: that is where a burned-in logo is most visible.
                val alpha = (-distance / featherPx).coerceIn(0f, 1f)
                val value = (alpha * 255f).toInt()
                if (value <= 0) continue

                val index = y * width + x
                val existing = coverage[index].toInt() and 0xFF
                if (value > existing) coverage[index] = value.toByte()
            }
        }
    }

}
