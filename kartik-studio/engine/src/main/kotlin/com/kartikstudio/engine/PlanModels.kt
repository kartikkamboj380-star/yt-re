package com.kartikstudio.engine

/** Which audiovisual look the automatic video filter stage should apply. */
enum class VideoFilterPreset {
    /** No video filter at all. */
    NONE,
    /** Neutral automatic correction: exposure, contrast, saturation and mild sharpening. */
    AUTO,
    /** Punchy social-media look. */
    VIVID,
    /** Cool, high-clarity corporate look. */
    CINEMATIC,
    /** Brightens and warms for talking-head footage. */
    BRIGHT,
    /** Desaturates everything except mid tones. */
    MONO,
}

/** Strengths for the audio enhancement chain. */
data class AudioEnhancement(
    val enabled: Boolean = true,
    /** Cuts rumble/handling noise below ~180 Hz. */
    val noiseSuppressionStrength: Float = 0.7f,
    /** Normalises speech to a target level. */
    val loudnessTargetDb: Float = -16f,
    /** Gentle peak limiter to stop clipping after normalisation. */
    val limiterCeilingDb: Float = -1f,
    /** Non-intrusive high shelf so speech stays intelligible. */
    val voiceClarity: Float = 0.45f,
) {
    fun normalized(): AudioEnhancement = copy(
        noiseSuppressionStrength = noiseSuppressionStrength.coerceIn(0f, 1f),
        loudnessTargetDb = loudnessTargetDb.coerceIn(-30f, -6f),
        limiterCeilingDb = limiterCeilingDb.coerceIn(-6f, 0f),
        voiceClarity = voiceClarity.coerceIn(0f, 1f),
    )
}

/** Normalised caption region: a band at the bottom of the frame by default. */
data class CaptionBand(
    val topFraction: Float = 0.74f,
    val bottomFraction: Float = 0.93f,
    val leftFraction: Float = 0.04f,
    val rightFraction: Float = 0.96f,
)

/** Which audio/speech pipeline the captions come from. */
enum class CaptionSourceMode {
    /** Only use captions already embedded in the media (CEA-608/708, tx3g). */
    BURNED_IN_ONLY,
    /** Only generate captions from the audio track with on-device speech recognition. */
    GENERATE_FROM_AUDIO,
    /** Use embedded captions when the file has them, otherwise generate them from the audio. */
    PREFER_EMBEDDED,
    /** Prefer generated captions, fall back to embedded ones. */
    PREFER_GENERATED,
}

data class CaptionConfig(
    val enabled: Boolean = true,
    val sourceMode: CaptionSourceMode = CaptionSourceMode.PREFER_GENERATED,
    /** Preferred language order, e.g. ["hi", "en"]. Hinglish uses "hi" with Latin script. */
    val languages: List<CaptionLanguage> = listOf(CaptionLanguage.HINDI, CaptionLanguage.ENGLISH, CaptionLanguage.HINGLISH),
    val band: CaptionBand = CaptionBand(),
    val textColor: Int = 0xFFFFFFFF.toInt(),
    val backgroundColor: Int = 0xB3000000.toInt(),
    val textSizeFraction: Float = 0.055f,
    val maxLines: Int = 3,
)

enum class CaptionLanguage(val tag: String, val displayName: String, val isLatinScript: Boolean) {
    HINDI("hi", "हिन्दी", false),
    ENGLISH("en", "English", true),
    HINGLISH("hi-Latn", "Hinglish", true);

    companion object {
        fun fromTag(tag: String): CaptionLanguage? = entries.firstOrNull {
            it.tag.equals(tag, ignoreCase = true) ||
                (it == HINGLISH && tag.equals("hi", ignoreCase = true)) ||
                (it == HINDI && tag.equals("hi-IN", ignoreCase = true))
        }
    }
}

/** What to do when a protected-music region is detected. */
enum class MusicAction {
    /** Leave the original audio untouched. */
    NONE,
    /** Fade the detected region to silence. */
    MUTE,
    /** Lower the detected region to a ducking level instead of silencing it. */
    DUCK,
    /** Replace the detected region with the user's own replacement audio track. */
    REPLACE,
}

/** One detected region that likely contains protected music. */
data class SuspectRegion(
    val startMs: Long,
    val endMs: Long,
    val confidence: Float,
    val reasons: List<String>,
) {
    val durationMs: Long get() = (endMs - startMs).coerceAtLeast(0L)
}

/** Controls the monophonic spectral signature check. */
data class MusicDetectionConfig(
    val enabled: Boolean = true,
    /** Minimum confidence before a region is acted upon. */
    val threshold: Float = 0.55f,
    /** Regions shorter than this are ignored (they are usually speech transients). */
    val minRegionMs: Long = 800L,
    /** Hop size for the on-device spectral analysis. */
    val hopMs: Long = 250L,
    /** Optional precomputed reference fingerprints (spectral peak pairs) for the user's own tracks. */
    val referenceFingerprints: List<String> = emptyList(),
)

/** Controls the watermark removal stage. */
data class WatermarkConfig(
    val preset: WatermarkMaskPreset = WatermarkMaskPreset.NONE,
    val customRegions: List<MaskRegion> = emptyList(),
    /** How strongly the inpainted patch replaces the masked pixels (0..1). */
    val strength: Float = 1f,
    /** Anchor interval for inpainted reference frames. */
    val keyframeIntervalMs: Long = KeyframeInpainter.DEFAULT_INTERVAL_MS,
) {
    fun activeRegions(): List<MaskRegion> =
        (preset.regions() + customRegions).map { it }

    val isEnabled: Boolean get() = activeRegions().isNotEmpty()
}

/** Everything the user chose on the processing screen. */
data class ProcessingConfig(
    val videoFilter: VideoFilterPreset = VideoFilterPreset.AUTO,
    val videoEnhanceStrength: Float = 0.7f,
    val audio: AudioEnhancement = AudioEnhancement(),
    val captions: CaptionConfig = CaptionConfig(),
    val music: MusicDetectionConfig = MusicDetectionConfig(),
    val musicAction: MusicAction = MusicAction.MUTE,
    val watermark: WatermarkConfig = WatermarkConfig(),
) {
    fun normalized(): ProcessingConfig = copy(
        videoEnhanceStrength = videoEnhanceStrength.coerceIn(0f, 1f),
        audio = audio.normalized(),
    )
}

/** Resolved video filter numbers after auto-analysis, ready to be mapped onto GL effects. */
data class VideoFilterPlan(
    val brightness: Float,
    val contrast: Float,
    val saturation: Float,
    val warmth: Float,
    val sharpen: Float,
) {
    val isIdentity: Boolean
        get() = brightness == 0f && contrast == 0f && saturation == 0f &&
            warmth == 0f && sharpen == 0f
}
