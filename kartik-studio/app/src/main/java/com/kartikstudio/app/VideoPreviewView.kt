package com.kartikstudio.app

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.util.AttributeSet
import android.view.View
import com.kartikstudio.engine.MaskRegion

/**
 * Draws the watermark mask rectangles on top of the preview so the user can see exactly which
 * pixels are going to be inpainted before running a full export.
 */
class VideoPreviewView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null,
) : View(context, attrs) {

    private var regions: List<MaskRegion> = emptyList()
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.argb(70, 255, 176, 0)
        style = Paint.Style.FILL
    }
    private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.argb(230, 255, 176, 0)
        style = Paint.Style.STROKE
        strokeWidth = 3f
    }
    private val label = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = Color.WHITE
        textSize = 28f
    }

    fun setRegions(newRegions: List<MaskRegion>) {
        regions = newRegions
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        if (regions.isEmpty()) return
        val width = width.toFloat()
        val height = height.toFloat()
        for (region in regions) {
            val rect = region.resolve()
            val left = rect.left * width
            val top = rect.top * height
            val right = rect.right * width
            val bottom = rect.bottom * height
            canvas.drawRect(left, top, right, bottom, fill)
            canvas.drawRect(left, top, right, bottom, stroke)
            canvas.drawText("watermark", left + 8f, top + 34f, label)
        }
    }
}
