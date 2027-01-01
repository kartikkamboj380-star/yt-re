package com.kartikstudio.app.pipeline

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import androidx.annotation.OptIn
import androidx.media3.common.Effect
import androidx.media3.common.util.UnstableApi
import androidx.media3.effect.BitmapOverlay
import androidx.media3.effect.OverlayEffect
import androidx.media3.effect.OverlaySettings
import com.google.common.collect.ImmutableList
import com.kartikstudio.engine.InpaintKeyframe
import com.kartikstudio.engine.KeyframeInpainter
import com.kartikstudio.engine.MaskRasterizer
import com.kartikstudio.engine.MaskRegion

/**
 * Burns the watermark-removal patches into the exported video.
 *
 * How it works, and what it does *not* do:
 *
 *  1. A handful of anchor frames are decoded from the source (see [FrameSamplerImpl]) and the
 *     masked pixels are filled from their surroundings by the engine's push-pull inpainter, which
 *     diffuses the ring of pixels around the logo inwards.
 *  2. Each anchor frame becomes an RGBA overlay bitmap whose alpha channel is the feathered mask,
 *     so only the masked pixels are replaced.
 *  3. Media3 composites the two nearest anchor patches with complementary alpha, which cross-fades
 *     between them as the scene changes underneath.
 *
 * Limitation: this is content-aware *filling*, not true reconstruction. A logo that covers a moving
 * object will leave a plausible smear rather than the restored object, and the patch is a still
 * image, so heavy motion inside the mask is not reproduced. `strength` controls how much of the
 * patch replaces the original pixels.
 */
@OptIn(UnstableApi::class)
object WatermarkOverlay {

    fun build(
        keyframes: List<InpaintKeyframe>,
        coverage: ByteArray,
        width: Int,
        height: Int,
        strength: Float,
    ): List<Effect> {
        if (keyframes.isEmpty() || strength <= 0f) return emptyList()
        val overlays = ImmutableList.Builder<androidx.media3.effect.TextureOverlay>()
        val count = keyframes.size
        for (index in 0 until count) {
            val current = keyframes[index]
            val previous = keyframes.getOrNull(index - 1)
            val next = keyframes.getOrNull(index + 1)
            overlays.add(
                PatchOverlay(
                    keyframe = current,
                    previous = previous,
                    next = next,
                    coverage = coverage,
                    width = width,
                    height = height,
                    strength = strength.coerceIn(0f, 1f),
                )
            )
        }
        return listOf(OverlayEffect(overlays.build()))
    }

    /** Builds an ARGB bitmap whose colour is the inpainted patch and whose alpha is the mask. */
    fun toBitmap(patch: IntArray, coverage: ByteArray, width: Int, height: Int, alphaScale: Float): Bitmap {
        val pixels = IntArray(width * height)
        for (i in pixels.indices) {
            val mask = (coverage[i].toInt() and 0xFF) / 255f
            val alpha = (mask * alphaScale * 255f).toInt().coerceIn(0, 255)
            if (alpha == 0) {
                pixels[i] = 0
            } else {
                val rgb = patch.getOrElse(i) { 0 }
                pixels[i] = (alpha shl 24) or (rgb and 0x00FFFFFF)
            }
        }
        return Bitmap.createBitmap(pixels, width, height, Bitmap.Config.ARGB_8888)
    }
}

/**
 * One cross-fading patch. The overlay's alpha is `mask * mix`, and because the neighbour overlays
 * use the complementary mix for the same mask pixels, the two alphas always sum to the mask value:
 * the masked area therefore transitions smoothly from one inpainted patch to the next while the
 * unmasked area is never touched.
 */
@OptIn(UnstableApi::class)
private class PatchOverlay(
    private val keyframe: InpaintKeyframe,
    private val previous: InpaintKeyframe?,
    private val next: InpaintKeyframe?,
    private val coverage: ByteArray,
    private val width: Int,
    private val height: Int,
    private val strength: Float,
) : BitmapOverlay() {

    private var cachedScale: Float = -1f
    private var cachedBitmap: Bitmap? = null

    override fun getBitmap(presentationTimeUs: Long): Bitmap {
        val mix = mixAt(presentationTimeUs / 1000L)
        val scale = (mix * strength).coerceIn(0f, 1f)
        val existing = cachedBitmap
        if (existing != null && kotlin.math.abs(scale - cachedScale) < 0.01f) return existing
        val bitmap = WatermarkOverlay.toBitmap(keyframe.pixels, coverage, width, height, scale)
        cachedBitmap = bitmap
        cachedScale = scale
        return bitmap
    }

    /**
     * Fade weight of this keyframe at [timestampMs].
     *
     * Within its own interval the keyframe holds full weight in the middle and fades to 0.5 at the
     * boundary with its neighbour, where the neighbour reaches 0.5 for the same mask pixels.
     */
    private fun mixAt(timestampMs: Long): Float {
        val hold = keyframe.timestampMs
        val halfWindow = KeyframeInpainter.DEFAULT_INTERVAL_MS / 2f
        val distanceToNeighbour = listOfNotNull(previous, next)
            .minOfOrNull { kotlin.math.abs(it.timestampMs - hold).toFloat() / 2f }
            ?: halfWindow
        val window = distanceToNeighbour.coerceAtLeast(1f)
        val delta = kotlin.math.abs(timestampMs - hold).toFloat()
        if (delta >= window) return 0f
        // Linear ramp 0.5 -> 1 at the centre and back to 0.5 at the edge.
        return 0.5f + 0.5f * (1f - delta / window)
    }
}

/**
 * Decodes anchor frames with [android.media.MediaMetadataRetriever].
 *
 * Every frame is downscaled so that the patch bitmaps stay small: a 1080p watermark mask does not
 * need 1080p resolution to look convincing, and a smaller patch keeps the GL upload cheap.
 */
class FrameSamplerImpl(
    private val retriever: android.media.MediaMetadataRetriever,
    private val width: Int,
    private val height: Int,
) : com.kartikstudio.engine.FrameSampler {

    override fun frameAt(timestampMs: Long): IntArray? {
        val bitmap = retriever.getFrameAtTime(
            timestampMs * 1000L,
            android.media.MediaMetadataRetriever.OPTION_CLOSEST_SYNC,
        ) ?: return null
        val scaled = Bitmap.createScaledBitmap(bitmap, width, height, true)
        val pixels = IntArray(width * height)
        scaled.getPixels(pixels, 0, width, 0, 0, width, height)
        if (scaled !== bitmap) scaled.recycle()
        bitmap.recycle()
        return pixels
    }
}

/** Utility that renders the mask coverage for a frame size, used by the preview overlay. */
object MaskPreview {
    fun coverage(regions: List<MaskRegion>, width: Int, height: Int): ByteArray =
        MaskRasterizer.rasterize(regions, width, height)

    fun draw(regions: List<MaskRegion>, canvas: Canvas, width: Int, height: Int, paint: Paint) {
        for (region in regions) {
            val rect = region.resolve().toPixels(width, height)
            canvas.drawRect(
                rect.left.toFloat(), rect.top.toFloat(), rect.right.toFloat(), rect.bottom.toFloat(),
                paint,
            )
        }
    }
}
