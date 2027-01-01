package com.kartikstudio.engine

import kotlin.math.abs

/** Summary of a single sampled frame. All values are normalised to 0..1. */
data class FrameStats(
    val meanLuma: Float,
    val contrast: Float,
    val saturation: Float,
    val sharpness: Float,
)

/** Aggregate analysis of the whole video, driving the "auto" enhancement preset. */
data class VideoAnalysis(
    val meanLuma: Float,
    val contrast: Float,
    val saturation: Float,
    val sharpness: Float,
    val sampledFrames: Int,
    val sceneChangeRate: Float,
) {
    val isDark: Boolean get() = meanLuma < 0.38f
    val isOverBright: Boolean get() = meanLuma > 0.72f
    val isLowContrast: Boolean get() = contrast < 0.28f
    val isFlat: Boolean get() = saturation < 0.18f
    val isSoft: Boolean get() = sharpness < 0.16f

    companion object {
        val UNKNOWN = VideoAnalysis(0.5f, 0.3f, 0.3f, 0.3f, 0, 0f)
    }
}

/**
 * Cheap frame statistics used to decide how strongly the automatic enhancement should be applied.
 *
 * Everything here is pure arithmetic on ARGB pixel arrays, so it runs on any sampling source.
 */
object FrameAnalyzer {

    fun analyze(pixels: IntArray, width: Int, height: Int, sampleStep: Int = 3): FrameStats {
        require(width > 0 && height > 0) { "frame must be non-empty" }
        val step = sampleStep.coerceAtLeast(1)

        var sum = 0.0
        var sumSq = 0.0
        var satSum = 0.0
        var count = 0
        var edgeSum = 0.0
        var edgeCount = 0

        var y = 0
        while (y < height) {
            var x = 0
            while (x < width) {
                val index = y * width + x
                val luma = lumaAt(pixels, index)
                sum += luma
                sumSq += luma * luma
                satSum += saturationAt(pixels, index)
                count++
                if (x + step < width) {
                    val right = lumaAt(pixels, y * width + x + step)
                    edgeSum += abs(luma - right)
                    edgeCount++
                }
                x += step
            }
            y += step
        }

        if (count == 0) return FrameStats(0.5f, 0f, 0f, 0f)
        val mean = sum / count
        val variance = (sumSq / count - mean * mean).coerceAtLeast(0.0)
        return FrameStats(
            meanLuma = mean.toFloat().coerceIn(0f, 1f),
            contrast = kotlin.math.sqrt(variance).toFloat().coerceIn(0f, 0.5f) * 2f,
            saturation = (satSum / count).toFloat().coerceIn(0f, 1f),
            sharpness = if (edgeCount == 0) 0f else (edgeSum / edgeCount).toFloat().coerceIn(0f, 1f),
        )
    }

    /** Aggregates per-frame stats into a single analysis; later frames are compared for scene cuts. */
    fun aggregate(statsByTimestamp: List<Pair<Long, FrameStats>>): VideoAnalysis {
        if (statsByTimestamp.isEmpty()) return VideoAnalysis.UNKNOWN
        val mean = statsByTimestamp.sumOf { it.second.meanLuma.toDouble() } / statsByTimestamp.size
        val contrast = statsByTimestamp.sumOf { it.second.contrast.toDouble() } / statsByTimestamp.size
        val saturation = statsByTimestamp.sumOf { it.second.saturation.toDouble() } / statsByTimestamp.size
        val sharpness = statsByTimestamp.sumOf { it.second.sharpness.toDouble() } / statsByTimestamp.size

        var changes = 0
        for (i in 1 until statsByTimestamp.size) {
            val delta = abs(statsByTimestamp[i].second.meanLuma - statsByTimestamp[i - 1].second.meanLuma)
            if (delta > 0.18f) changes++
        }
        val rate = if (statsByTimestamp.size <= 1) 0f else changes.toFloat() / (statsByTimestamp.size - 1)

        return VideoAnalysis(
            meanLuma = mean.toFloat(),
            contrast = contrast.toFloat(),
            saturation = saturation.toFloat(),
            sharpness = sharpness.toFloat(),
            sampledFrames = statsByTimestamp.size,
            sceneChangeRate = rate,
        )
    }

    private fun lumaAt(pixels: IntArray, index: Int): Double {
        val p = pixels[index]
        val r = (p shr 16) and 0xFF
        val g = (p shr 8) and 0xFF
        val b = p and 0xFF
        return (0.2126 * r + 0.7152 * g + 0.0722 * b) / 255.0
    }

    private fun saturationAt(pixels: IntArray, index: Int): Double {
        val p = pixels[index]
        val r = (p shr 16) and 0xFF
        val g = (p shr 8) and 0xFF
        val b = p and 0xFF
        val max = maxOf(r, g, b)
        val min = minOf(r, g, b)
        return if (max == 0) 0.0 else (max - min).toDouble() / max
    }
}
