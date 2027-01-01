package com.kartikstudio.engine

/**
 * Supplies decoded frames to the watermark stage.
 *
 * Implemented on device with `MediaMetadataRetriever`; tests use a synthetic implementation so the
 * planning and blending logic can be verified without any hardware codec.
 */
fun interface FrameSampler {
    /** Returns ARGB pixels for the frame closest to [timestampMs], or null if unavailable. */
    fun frameAt(timestampMs: Long): IntArray?
}

/** One inpainted reference frame of the watermark stage. */
class InpaintKeyframe(
    val timestampMs: Long,
    /** Fully inpainted frame, ready to be composited over the real video. */
    val pixels: IntArray,
)

/**
 * Builds a small number of inpainted reference frames ("patches") and cross-fades between them
 * during export.
 *
 * A watermark is static within a shot but the pixels *around* it move. Inpainting a handful of
 * anchor frames and blending them keeps the cost proportional to the shot length instead of the
 * frame count, while a feathered alpha mask hides the seam against the live video underneath.
 */
class KeyframeInpainter(
    private val regions: List<MaskRegion>,
    private val width: Int,
    private val height: Int,
    private val durationMs: Long,
    private val keyframeIntervalMs: Long = DEFAULT_INTERVAL_MS,
) {

    /** Coverage mask, identical for every keyframe because the watermark does not move. */
    val coverage: ByteArray by lazy { MaskRasterizer.rasterize(regions, width, height) }

    /** Timestamps of the anchor frames that will be sampled. */
    fun keyframeTimestamps(): List<Long> {
        if (durationMs <= 0L) return listOf(0L)
        val interval = keyframeIntervalMs.coerceAtLeast(MIN_INTERVAL_MS)
        val stamps = ArrayList<Long>()
        var t = 0L
        while (t < durationMs) {
            stamps.add(t)
            t += interval
        }
        stamps.add((durationMs - 1).coerceAtLeast(0L))
        return stamps.distinct().sorted()
    }

    /**
     * Samples and inpaints every anchor frame.
     *
     * Frames that the sampler cannot provide are skipped; if nothing can be sampled an empty list is
     * returned and the caller falls back to "no watermark stage".
     */
    fun buildKeyframes(sampler: FrameSampler): List<InpaintKeyframe> {
        val result = ArrayList<InpaintKeyframe>()
        for (timestamp in keyframeTimestamps()) {
            val frame = sampler.frameAt(timestamp) ?: continue
            if (frame.size < width * height) continue
            val copy = frame.copyOf(width * height)
            MaskInpainter.inpaintInPlace(copy, width, height, coverage)
            result.add(InpaintKeyframe(timestamp, copy))
        }
        return result
    }

    companion object {
        const val DEFAULT_INTERVAL_MS = 3_000L
        const val MIN_INTERVAL_MS = 250L

        /**
         * Composites the right patch for [timestampMs] onto [destination], in place.
         *
         * Between two keyframes the patches are linearly cross-faded, which keeps the area under a
         * moving watermark stable while the surrounding pixels change.
         */
        fun compositeAt(
            destination: IntArray,
            keyframes: List<InpaintKeyframe>,
            coverage: ByteArray,
            timestampMs: Long,
        ) {
            if (keyframes.isEmpty()) return
            val frameCount = destination.size.coerceAtMost(coverage.size)
            if (keyframes.size == 1) {
                blend(destination, keyframes[0].pixels, coverage, frameCount, 1f)
                return
            }

            var lower = keyframes[0]
            var upper = keyframes[keyframes.size - 1]
            for (i in 0 until keyframes.size - 1) {
                if (timestampMs >= keyframes[i].timestampMs && timestampMs <= keyframes[i + 1].timestampMs) {
                    lower = keyframes[i]
                    upper = keyframes[i + 1]
                    break
                }
            }
            if (timestampMs <= lower.timestampMs && lower !== keyframes[0]) {
                // Before the first anchor: use the first one.
                lower = keyframes[0]
                upper = keyframes[0]
            }
            if (timestampMs >= keyframes[keyframes.size - 1].timestampMs) {
                lower = keyframes[keyframes.size - 1]
                upper = lower
            }

            val span = (upper.timestampMs - lower.timestampMs).toFloat()
            val t = if (span <= 0f) 0f else ((timestampMs - lower.timestampMs) / span).coerceIn(0f, 1f)

            if (t <= 0f || lower === upper) {
                blend(destination, lower.pixels, coverage, frameCount, 1f)
            } else if (t >= 1f) {
                blend(destination, upper.pixels, coverage, frameCount, 1f)
            } else {
                for (i in 0 until frameCount) {
                    val cov = (coverage[i].toInt() and 0xFF) / 255f
                    if (cov <= 0f) continue
                    val a = (lower.pixels[i] shr 16 and 0xFF) * (1f - t) + (upper.pixels[i] shr 16 and 0xFF) * t
                    val g = (lower.pixels[i] shr 8 and 0xFF) * (1f - t) + (upper.pixels[i] shr 8 and 0xFF) * t
                    val b = (lower.pixels[i] and 0xFF) * (1f - t) + (upper.pixels[i] and 0xFF) * t
                    destination[i] = blendPixel(
                        destination[i],
                        (0xFF shl 24) or
                            (a.toInt().coerceIn(0, 255) shl 16) or
                            (g.toInt().coerceIn(0, 255) shl 8) or
                            b.toInt().coerceIn(0, 255),
                        cov,
                    )
                }
            }
        }

        private fun blend(
            destination: IntArray,
            patch: IntArray,
            coverage: ByteArray,
            frameCount: Int,
            strength: Float,
        ) {
            for (i in 0 until frameCount) {
                val cov = ((coverage[i].toInt() and 0xFF) / 255f) * strength
                if (cov <= 0f) continue
                destination[i] = blendPixel(destination[i], patch[i], cov)
            }
        }

        private fun blendPixel(base: Int, overlay: Int, alpha: Float): Int {
            val inv = 1f - alpha
            val a = (base ushr 24) and 0xFF
            val r = (((base shr 16) and 0xFF) * inv + ((overlay shr 16) and 0xFF) * alpha).toInt()
            val g = (((base shr 8) and 0xFF) * inv + ((overlay shr 8) and 0xFF) * alpha).toInt()
            val b = ((base and 0xFF) * inv + (overlay and 0xFF) * alpha).toInt()
            return (a shl 24) or (r shl 16) or (g shl 8) or b
        }
    }
}
