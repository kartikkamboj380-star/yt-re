package com.kartikstudio.engine

/**
 * Fills watermark-covered pixels with the surrounding image content.
 *
 * This is a *push-pull* (Gopinath & Goyal, 2001) pyramid inpaint: the frame is repeatedly halved
 * while accumulating alpha, giving a coarser image at every level; the pyramid is then walked back
 * from coarse to fine, blending coarse (already filled) colour into the areas that have no data at
 * the current level. The result diffuses the ring of pixels around the mask inwards, which removes
 * a burned-in logo without leaving a flat grey rectangle behind it.
 *
 * The inpainter is pure JVM code, so it is unit-testable and reusable from any sampling backend.
 */
object MaskInpainter {

    /** Coverage values at or below this are treated as "no mask" to avoid needless work. */
    const val COVERAGE_THRESHOLD = 8

    /**
     * Inpaints `source` in place.
     *
     * @param source ARGB pixels, `width * height` entries.
     * @param coverage per-pixel mask coverage (0..255), same size as `source`.
     * @return the number of pixels that were actually modified.
     */
    fun inpaintInPlace(source: IntArray, width: Int, height: Int, coverage: ByteArray): Int {
        require(source.size >= width * height) { "pixel buffer is smaller than the frame" }
        require(coverage.size >= width * height) { "coverage buffer is smaller than the frame" }

        var masked = 0
        for (i in 0 until width * height) {
            if ((coverage[i].toInt() and 0xFF) > COVERAGE_THRESHOLD) masked++
        }
        if (masked == 0) return 0

        val filled = pushPullFill(source, width, height, coverage)

        for (i in 0 until width * height) {
            val a = (coverage[i].toInt() and 0xFF) / 255f
            if (a <= 0f) continue
            source[i] = blend(source[i], filled[i], a)
        }
        return masked
    }

    private fun pushPullFill(
        source: IntArray,
        width: Int,
        height: Int,
        coverage: ByteArray,
    ): IntArray {
        val levelsColor = ArrayList<FloatArray>()
        val levelsWeight = ArrayList<FloatArray>()
        val levelsWidth = ArrayList<Int>()
        val levelsHeight = ArrayList<Int>()

        // Level 0: colour premultiplied by trust (1 = trustworthy source pixel, 0 = hole).
        // Masked pixels are excluded from the pyramid entirely (binary weight) rather than blended
        // in. Feathering a bright logo into its own replacement would leak the logo colour back
        // into the fill; the soft edge is applied later, when the fill is composited.
        val baseWeight = FloatArray(width * height) {
            if ((coverage[it].toInt() and 0xFF) > COVERAGE_THRESHOLD) 0f else 1f
        }
        var color = FloatArray(width * height * 3) {
            val pixel = source[it / 3]
            val channel = it % 3
            val value = when (channel) {
                0 -> (pixel shr 16) and 0xFF
                1 -> (pixel shr 8) and 0xFF
                else -> pixel and 0xFF
            }
            (value / 255f) * baseWeight[it / 3]
        }
        var weight = baseWeight
        var w = width
        var h = height

        levelsColor.add(color); levelsWeight.add(weight); levelsWidth.add(w); levelsHeight.add(h)

        while (w > 4 || h > 4) {
            val nw = (w + 1) / 2
            val nh = (h + 1) / 2
            val nextColor = FloatArray(nw * nh * 3)
            val nextWeight = FloatArray(nw * nh)
            for (y in 0 until nh) {
                for (x in 0 until nw) {
                    var accWeight = 0f
                    var accR = 0f
                    var accG = 0f
                    var accB = 0f
                    var count = 0
                    for (dy in 0..1) {
                        val sy = minOf(y * 2 + dy, h - 1)
                        for (dx in 0..1) {
                            val sx = minOf(x * 2 + dx, w - 1)
                            val si = sy * w + sx
                            val sw = weight[si]
                            accWeight += sw
                            accR += color[si * 3]
                            accG += color[si * 3 + 1]
                            accB += color[si * 3 + 2]
                            count++
                        }
                    }
                    val di = y * nw + x
                    nextWeight[di] = accWeight / count
                    nextColor[di * 3] = accR / count
                    nextColor[di * 3 + 1] = accG / count
                    nextColor[di * 3 + 2] = accB / count
                }
            }
            color = nextColor
            weight = nextWeight
            w = nw
            h = nh
            levelsColor.add(color); levelsWeight.add(weight); levelsWidth.add(w); levelsHeight.add(h)
        }

        // Coarsest level: divide out the accumulated alpha; pure holes fall back to mid grey.
        val top = levelsColor.size - 1
        run {
            val c = levelsColor[top]
            val wt = levelsWeight[top]
            for (i in c.indices step 3) {
                val ww = wt[i / 3]
                if (ww > 0.0001f) {
                    c[i] /= ww; c[i + 1] /= ww; c[i + 2] /= ww
                } else {
                    c[i] = 0.5f; c[i + 1] = 0.5f; c[i + 2] = 0.5f
                }
            }
        }

        // Walk back up, compositing coarse fill under the finer level's data.
        for (level in top - 1 downTo 0) {
            val c = levelsColor[level]
            val wt = levelsWeight[level]
            val lw = levelsWidth[level]
            val lh = levelsHeight[level]
            val up = bilinearUpsample(
                levelsColor[level + 1], levelsWidth[level + 1], levelsHeight[level + 1], lw, lh
            )
            for (i in c.indices step 3) {
                val ww = wt[i / 3].coerceIn(0f, 1f)
                val inv = 1f - ww
                val normalized = if (ww > 0.0001f) 1f / ww else 0f
                c[i] = (c[i] * normalized) * ww + up[i] * inv
                c[i + 1] = (c[i + 1] * normalized) * ww + up[i + 1] * inv
                c[i + 2] = (c[i + 2] * normalized) * ww + up[i + 2] * inv
            }
        }

        val finest = levelsColor[0]
        val out = IntArray(width * height)
        for (i in 0 until width * height) {
            val r = (finest[i * 3].coerceIn(0f, 1f) * 255f + 0.5f).toInt()
            val g = (finest[i * 3 + 1].coerceIn(0f, 1f) * 255f + 0.5f).toInt()
            val b = (finest[i * 3 + 2].coerceIn(0f, 1f) * 255f + 0.5f).toInt()
            out[i] = (0xFF shl 24) or (r shl 16) or (g shl 8) or b
        }
        return out
    }

    private fun bilinearUpsample(
        source: FloatArray,
        sw: Int,
        sh: Int,
        dw: Int,
        dh: Int,
    ): FloatArray {
        val dest = FloatArray(dw * dh * 3)
        val scaleX = sw.toFloat() / dw
        val scaleY = sh.toFloat() / dh
        for (y in 0 until dh) {
            val fy = ((y + 0.5f) * scaleY - 0.5f).coerceIn(0f, sh - 1f)
            val y0 = fy.toInt()
            val y1 = minOf(y0 + 1, sh - 1)
            val ty = fy - y0
            for (x in 0 until dw) {
                val fx = ((x + 0.5f) * scaleX - 0.5f).coerceIn(0f, sw - 1f)
                val x0 = fx.toInt()
                val x1 = minOf(x0 + 1, sw - 1)
                val tx = fx - x0
                val i00 = (y0 * sw + x0) * 3
                val i01 = (y0 * sw + x1) * 3
                val i10 = (y1 * sw + x0) * 3
                val i11 = (y1 * sw + x1) * 3
                val di = (y * dw + x) * 3
                for (channel in 0..2) {
                    val top = source[i00 + channel] * (1 - tx) + source[i01 + channel] * tx
                    val bottom = source[i10 + channel] * (1 - tx) + source[i11 + channel] * tx
                    dest[di + channel] = top * (1 - ty) + bottom * ty
                }
            }
        }
        return dest
    }

    private fun blend(original: Int, replacement: Int, alpha: Float): Int {
        val inv = 1f - alpha
        val a = (original ushr 24) and 0xFF
        val r = (((original shr 16) and 0xFF) * inv + ((replacement shr 16) and 0xFF) * alpha).toInt()
        val g = (((original shr 8) and 0xFF) * inv + ((replacement shr 8) and 0xFF) * alpha).toInt()
        val b = ((original and 0xFF) * inv + (replacement and 0xFF) * alpha).toInt()
        return (a shl 24) or (r.coerceIn(0, 255) shl 16) or (g.coerceIn(0, 255) shl 8) or
            b.coerceIn(0, 255)
    }
}
