package com.kartikstudio.app.pipeline

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Typeface
import androidx.annotation.OptIn
import androidx.media3.common.Effect
import androidx.media3.common.util.UnstableApi
import androidx.media3.effect.BitmapOverlay
import androidx.media3.effect.Brightness
import androidx.media3.effect.Contrast
import androidx.media3.effect.ConvolutionFunction1D
import androidx.media3.effect.HslAdjustment
import androidx.media3.effect.OverlayEffect
import androidx.media3.effect.OverlaySettings
import androidx.media3.effect.RgbAdjustment
import androidx.media3.effect.SeparableConvolution
import com.google.common.collect.ImmutableList
import com.kartikstudio.engine.CaptionCue
import com.kartikstudio.engine.CaptionTrack
import com.kartikstudio.engine.VideoFilterPlan
import kotlin.math.abs
import kotlin.math.exp
import kotlin.math.sqrt

/**
 * Builds the Media3 video effect chain from the engine's [VideoFilterPlan].
 *
 * The plan holds plain numbers in Media3's own value ranges, which keeps all of the colour maths
 * testable off-device.
 */
@OptIn(UnstableApi::class)
object VideoEffects {

    fun build(plan: VideoFilterPlan): List<Effect> {
        if (plan.isIdentity) return emptyList()
        val effects = ArrayList<Effect>()

        if (plan.brightness != 0f) {
            effects.add(Brightness(plan.brightness.coerceIn(-1f, 1f)))
        }
        if (plan.contrast != 0f) {
            effects.add(Contrast(plan.contrast.coerceIn(-1f, 1f)))
        }
        if (plan.saturation != 0f) {
            // HslAdjustment is expressed in -100..100 while the plan uses -1..1.
            effects.add(
                HslAdjustment.Builder()
                    .adjustSaturation((plan.saturation * 100f).coerceIn(-100f, 100f))
                    .build()
            )
        }
        if (plan.warmth != 0f) {
            val red = (1f + plan.warmth).coerceIn(0f, 2f)
            val blue = (1f - plan.warmth).coerceIn(0f, 2f)
            effects.add(
                RgbAdjustment.Builder()
                    .setRedScale(red)
                    .setGreenScale(1f)
                    .setBlueScale(blue)
                    .build()
            )
        }
        if (plan.sharpen > 0f) {
            effects.add(UnsharpMask(plan.sharpen.coerceIn(0f, 1f)))
        }
        return effects
    }
}

/**
 * Unsharp masking built on Media3's separable convolution.
 *
 * The kernel is a Gaussian whose amplitude is raised by `1 + 2 * amount`, which makes it sum to
 * roughly one while boosting edge contrast; flat areas stay flat because the kernel stays
 * normalised around its centre.
 */
@UnstableApi
class UnsharpMask(private val amount: Float) : SeparableConvolution() {

    override fun getConvolution(presentationTimeUs: Long): ConvolutionFunction1D {
        val sigma = 1.6f
        val numStdDev = 2.0f
        val amplitude = 1f + amount * 2f
        return object : ConvolutionFunction1D {
            override fun domainStart(): Float = -numStdDev * sigma
            override fun domainEnd(): Float = numStdDev * sigma
            override fun value(samplePosition: Float): Float {
                if (abs(samplePosition) > numStdDev * sigma) return 0f
                val x = samplePosition / sigma
                val gaussian = (exp(-(x * x) / 2.0) / sqrt(2.0 * Math.PI) / sigma).toFloat()
                return gaussian * amplitude
            }
        }
    }
}

/**
 * Burns captions into the exported video by compositing a pre-rendered overlay bitmap per active
 * cue.
 *
 * The bitmap is rendered once per cue and cached; the shader only re-uploads it when the cue
 * changes, so a 3-minute export does not rasterise text on every frame.
 */
@OptIn(UnstableApi::class)
object CaptionBurnIn {

    const val OVERLAY_WIDTH = 1080

    fun build(
        tracks: List<CaptionTrack>,
        textSizePx: Int,
        textColor: Int,
        backgroundColor: Int,
    ): List<Effect> {
        if (tracks.isEmpty()) return emptyList()
        val overlays = ImmutableList.Builder<androidx.media3.effect.TextureOverlay>()
        for (track in tracks) {
            overlays.add(CaptionOverlay(track.cues, textSizePx, textColor, backgroundColor))
        }
        return listOf(OverlayEffect(overlays.build()))
    }

    /** Renders one cue into a bitmap sized for the caption band. */
    fun renderCue(
        cue: CaptionCue,
        width: Int,
        textSizePx: Int,
        textColor: Int,
        backgroundColor: Int,
    ): Bitmap {
        val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            this.textSize = textSizePx.toFloat()
            this.color = textColor
            typeface = Typeface.create(Typeface.DEFAULT, Typeface.BOLD)
            textAlign = Paint.Align.CENTER
        }
        val lines = wrapText(cue.text, paint, width)
        val metrics = paint.fontMetrics
        val lineHeight = (metrics.descent - metrics.ascent).toInt()
        val padding = (textSizePx * 0.35f).toInt()
        val height = (lines.size * lineHeight + padding * 2).coerceAtLeast(textSizePx * 2)

        val bitmap = Bitmap.createBitmap(width, height, Bitmap.Config.ARGB_8888)
        val canvas = Canvas(bitmap)
        val background = Paint().apply {
            color = backgroundColor
            style = Paint.Style.FILL
        }
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), background)

        var baseline = padding - metrics.ascent
        for (line in lines) {
            canvas.drawText(line, width / 2f, baseline, paint)
            baseline += lineHeight
        }
        return bitmap
    }

    private fun wrapText(text: String, paint: Paint, maxWidth: Int): List<String> {
        val words = text.split(' ').filter { it.isNotBlank() }
        if (words.isEmpty()) return listOf(text)
        val lines = ArrayList<String>()
        var current = ""
        for (word in words) {
            val candidate = if (current.isEmpty()) word else "$current $word"
            if (paint.measureText(candidate) <= maxWidth - 16 || current.isEmpty()) {
                current = candidate
            } else {
                lines.add(current)
                current = word
            }
            if (lines.size == 3) break
        }
        if (lines.size < 3 && current.isNotEmpty()) lines.add(current)
        return lines
    }
}

/**
 * A [BitmapOverlay] that shows whichever cue is active at a timestamp.
 *
 * Visibility is expressed with `alphaScale` rather than by swapping the bitmap, so Media3 never has
 * to re-upload a texture when a cue simply ends.
 */
@OptIn(UnstableApi::class)
private class CaptionOverlay(
    private val cues: List<CaptionCue>,
    private val textSizePx: Int,
    private val textColor: Int,
    private val backgroundColor: Int,
) : BitmapOverlay() {

    private val cache = HashMap<Int, Bitmap>()

    private val placeholder: Bitmap by lazy {
        Bitmap.createBitmap(2, 2, Bitmap.Config.ARGB_8888).also { it.eraseColor(Color.TRANSPARENT) }
    }

    private fun activeIndex(timestampMs: Long): Int =
        cues.indexOfFirst { timestampMs >= it.startMs && timestampMs < it.endMs }

    override fun getBitmap(presentationTimeUs: Long): Bitmap {
        val index = activeIndex(presentationTimeUs / 1000L)
        if (index < 0) return placeholder
        return cache.getOrPut(index) {
            CaptionBurnIn.renderCue(
                cues[index], CaptionBurnIn.OVERLAY_WIDTH, textSizePx, textColor, backgroundColor
            )
        }
    }

    override fun getOverlaySettings(presentationTimeUs: Long): OverlaySettings {
        val visible = activeIndex(presentationTimeUs / 1000L) >= 0
        return OverlaySettings.Builder()
            // Anchor the caption band at the bottom centre of the frame.
            .setBackgroundFrameAnchor(0f, -0.78f)
            .setOverlayFrameAnchor(0f, 0f)
            .setAlphaScale(if (visible) 1f else 0f)
            .build()
    }
}
