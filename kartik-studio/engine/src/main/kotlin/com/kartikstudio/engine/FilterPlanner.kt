package com.kartikstudio.engine

/**
 * Translates a [VideoFilterPreset] plus the measured [VideoAnalysis] into concrete correction
 * numbers.
 *
 * The numbers are deliberately expressed in the same ranges Media3's GL effects expect
 * (`Brightness`/`Contrast` take -1..1, `HslAdjustment` takes -100..100 for saturation), so the app
 * layer only has to forward the plan.
 */
object FilterPlanner {

    fun plan(preset: VideoFilterPreset, analysis: VideoAnalysis, strength: Float): VideoFilterPlan {
        val s = strength.coerceIn(0f, 1f)
        if (preset == VideoFilterPreset.NONE || s <= 0f) {
            return VideoFilterPlan(0f, 0f, 0f, 0f, 0f)
        }

        return when (preset) {
            VideoFilterPreset.NONE -> VideoFilterPlan(0f, 0f, 0f, 0f, 0f)
            VideoFilterPreset.AUTO -> autoPlan(analysis, s)
            VideoFilterPreset.VIVID -> VideoFilterPlan(
                brightness = 0.04f * s,
                contrast = 0.14f * s,
                saturation = 0.28f * s,
                warmth = 0.05f * s,
                sharpen = 0.35f * s,
            )
            VideoFilterPreset.CINEMATIC -> VideoFilterPlan(
                brightness = -0.03f * s,
                contrast = 0.18f * s,
                saturation = -0.10f * s,
                warmth = -0.06f * s,
                sharpen = 0.25f * s,
            )
            VideoFilterPreset.BRIGHT -> VideoFilterPlan(
                brightness = 0.12f * s,
                contrast = 0.06f * s,
                saturation = 0.10f * s,
                warmth = 0.08f * s,
                sharpen = 0.10f * s,
            )
            VideoFilterPreset.MONO -> VideoFilterPlan(
                brightness = if (analysis.isDark) 0.08f * s else 0f,
                contrast = 0.12f * s,
                saturation = -0.95f * s,
                warmth = 0f,
                sharpen = 0.20f * s,
            )
        }
    }

    /**
     * Auto mode only corrects what is actually wrong with the footage, and corrects harder the worse
     * the measurement is. Everything is clamped to safe ranges so a mis-measured dark frame can
     * never produce a blown-out result.
     */
    fun autoPlan(analysis: VideoAnalysis, strength: Float): VideoFilterPlan {
        val s = strength.coerceIn(0f, 1f)
        if (analysis.sampledFrames == 0) {
            // No data: behave like the neutral preset rather than guessing.
            return VideoFilterPlan(0f, 0.08f * s, 0.08f * s, 0f, 0.12f * s)
        }

        val brightness = when {
            analysis.isDark -> ((0.4f - analysis.meanLuma) * 0.55f).coerceIn(0.02f, 0.22f)
            analysis.isOverBright -> -((analysis.meanLuma - 0.7f) * 0.45f).coerceIn(0.02f, 0.15f)
            else -> 0f
        }

        val contrast = if (analysis.isLowContrast) {
            ((0.3f - analysis.contrast) * 0.9f).coerceIn(0.05f, 0.25f)
        } else if (analysis.contrast > 0.42f) {
            // Very contrasty footage: soften slightly to recover shadow detail.
            -((analysis.contrast - 0.42f) * 0.8f).coerceIn(0.03f, 0.12f)
        } else {
            0.05f
        }

        val saturation = when {
            analysis.isFlat -> ((0.2f - analysis.saturation) * 1.4f).coerceIn(0.08f, 0.35f)
            analysis.saturation > 0.55f -> -((analysis.saturation - 0.55f) * 0.7f).coerceIn(0.05f, 0.2f)
            else -> 0.08f
        }

        val sharpen = if (analysis.isSoft) {
            ((0.18f - analysis.sharpness) * 2.2f).coerceIn(0.15f, 0.45f)
        } else {
            0.10f
        }

        return VideoFilterPlan(
            brightness = (brightness * s).coerceIn(-0.2f, 0.25f),
            contrast = (contrast * s).coerceIn(-0.15f, 0.3f),
            saturation = (saturation * s).coerceIn(-0.25f, 0.4f),
            warmth = 0f,
            sharpen = (sharpen * s).coerceIn(0f, 0.5f),
        )
    }
}
