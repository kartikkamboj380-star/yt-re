package com.kartikstudio.engine

/**
 * Geometry used by the watermark-removal stage.
 *
 * Every region is expressed in *normalised* frame coordinates (0..1) so that a mask computed from
 * a preview frame keeps working on the full resolution export and on any aspect ratio.
 */
enum class RegionAnchor {
    TOP_LEFT,
    TOP_CENTER,
    TOP_RIGHT,
    CENTER,
    BOTTOM_LEFT,
    BOTTOM_CENTER,
    BOTTOM_RIGHT,
}

enum class MaskShape {
    /** Axis aligned rectangle with a soft feathered border. */
    RECT,
    /** Rectangle with rounded corners, still feathered. */
    ROUNDED,
}

/**
 * A rectangle in normalised coordinates. `right`/`bottom` are exclusive bounds.
 */
data class NormalizedRect(
    val left: Float,
    val top: Float,
    val right: Float,
    val bottom: Float,
) {
    val width: Float get() = (right - left).coerceAtLeast(0f)
    val height: Float get() = (bottom - top).coerceAtLeast(0f)

    fun toPixels(frameWidth: Int, frameHeight: Int): IntRect =
        IntRect(
            left = (left * frameWidth).toInt().coerceIn(0, frameWidth),
            top = (top * frameHeight).toInt().coerceIn(0, frameHeight),
            right = (right * frameWidth).toInt().coerceIn(0, frameWidth),
            bottom = (bottom * frameHeight).toInt().coerceIn(0, frameHeight),
        )

    /** Structural intersection, used to reject accidentally overlapping masks. */
    fun intersects(other: NormalizedRect): Boolean =
        left < other.right && other.left < right && top < other.bottom && other.top < bottom

    companion object {
        val FULL = NormalizedRect(0f, 0f, 1f, 1f)
    }
}

/** Integer pixel rectangle, `right`/`bottom` exclusive. */
data class IntRect(val left: Int, val top: Int, val right: Int, val bottom: Int) {
    val width: Int get() = (right - left).coerceAtLeast(0)
    val height: Int get() = (bottom - top).coerceAtLeast(0)
    val isEmpty: Boolean get() = width <= 0 || height <= 0
}

/**
 * A single watermark mask.
 *
 * @property anchor which corner/edge the region is pinned to.
 * @property widthFraction region width as a fraction of the frame width (0..1).
 * @property heightFraction region height as a fraction of the frame height (0..1).
 * @property marginXFraction horizontal offset from the anchored edge, fraction of frame width.
 * @property marginYFraction vertical offset from the anchored edge, fraction of frame height.
 * @property featherFraction softness of the mask border as a fraction of the region's shorter side.
 * @property shape rectangle or rounded rectangle.
 */
data class MaskRegion(
    val anchor: RegionAnchor,
    val widthFraction: Float,
    val heightFraction: Float,
    val marginXFraction: Float = 0f,
    val marginYFraction: Float = 0f,
    val featherFraction: Float = 0.35f,
    val shape: MaskShape = MaskShape.ROUNDED,
) {
    /** Resolves the anchored region into absolute normalised coordinates, clamped to the frame. */
    fun resolve(): NormalizedRect {
        val w = widthFraction.coerceIn(0f, 1f)
        val h = heightFraction.coerceIn(0f, 1f)
        val mx = marginXFraction.coerceAtLeast(0f)
        val my = marginYFraction.coerceAtLeast(0f)

        val left: Float
        val top: Float
        when (anchor) {
            RegionAnchor.TOP_LEFT -> { left = mx; top = my }
            RegionAnchor.TOP_CENTER -> { left = (1f - w) / 2f; top = my }
            RegionAnchor.TOP_RIGHT -> { left = 1f - w - mx; top = my }
            RegionAnchor.CENTER -> { left = (1f - w) / 2f; top = (1f - h) / 2f }
            RegionAnchor.BOTTOM_LEFT -> { left = mx; top = 1f - h - my }
            RegionAnchor.BOTTOM_CENTER -> { left = (1f - w) / 2f; top = 1f - h - my }
            RegionAnchor.BOTTOM_RIGHT -> { left = 1f - w - mx; top = 1f - h - my }
        }
        val r = NormalizedRect(
            left = left.coerceIn(0f, 1f),
            top = top.coerceIn(0f, 1f),
            right = (left + w).coerceIn(0f, 1f),
            bottom = (top + h).coerceIn(0f, 1f),
        )
        // Degenerate regions (zero area) cannot be masked; nudge them to a 1px-ish minimum so the
        // plan never silently becomes a no-op.
        return if (r.width <= 0f || r.height <= 0f) {
            val minW = 0.02f.coerceAtMost(1f)
            val minH = 0.02f.coerceAtMost(1f)
            NormalizedRect(
                left = r.left.coerceIn(0f, 1f - minW),
                top = r.top.coerceIn(0f, 1f - minH),
                right = (r.left.coerceIn(0f, 1f - minW) + minW).coerceAtMost(1f),
                bottom = (r.top.coerceIn(0f, 1f - minH) + minH).coerceAtMost(1f),
            )
        } else {
            r
        }
    }
}

/** Ready made mask presets that cover the usual short-video watermark placements. */
enum class WatermarkMaskPreset {
    NONE,
    TOP_LEFT,
    TOP_RIGHT,
    BOTTOM_LEFT,
    BOTTOM_RIGHT,
    TOP_BAND,
    BOTTOM_BAND,
    CUSTOM;

    fun regions(): List<MaskRegion> = when (this) {
        NONE, CUSTOM -> emptyList()
        TOP_LEFT -> listOf(
            MaskRegion(RegionAnchor.TOP_LEFT, widthFraction = 0.34f, heightFraction = 0.10f,
                marginXFraction = 0.02f, marginYFraction = 0.02f)
        )
        TOP_RIGHT -> listOf(
            MaskRegion(RegionAnchor.TOP_RIGHT, widthFraction = 0.34f, heightFraction = 0.10f,
                marginXFraction = 0.02f, marginYFraction = 0.02f)
        )
        BOTTOM_LEFT -> listOf(
            MaskRegion(RegionAnchor.BOTTOM_LEFT, widthFraction = 0.34f, heightFraction = 0.10f,
                marginXFraction = 0.02f, marginYFraction = 0.03f)
        )
        BOTTOM_RIGHT -> listOf(
            MaskRegion(RegionAnchor.BOTTOM_RIGHT, widthFraction = 0.34f, heightFraction = 0.10f,
                marginXFraction = 0.02f, marginYFraction = 0.03f)
        )
        TOP_BAND -> listOf(
            MaskRegion(RegionAnchor.TOP_CENTER, widthFraction = 1f, heightFraction = 0.09f,
                marginYFraction = 0f, featherFraction = 0.5f, shape = MaskShape.RECT)
        )
        BOTTOM_BAND -> listOf(
            MaskRegion(RegionAnchor.BOTTOM_CENTER, widthFraction = 1f, heightFraction = 0.12f,
                marginYFraction = 0f, featherFraction = 0.5f, shape = MaskShape.RECT)
        )
    }
}
