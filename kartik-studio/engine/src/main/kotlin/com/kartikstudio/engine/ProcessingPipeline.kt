package com.kartikstudio.engine

/** What a single pipeline stage needs to know about the media being processed. */
data class MediaInfo(
    val durationMs: Long,
    val width: Int,
    val height: Int,
    val hasAudio: Boolean,
    val embeddedTracks: List<CaptionTrack> = emptyList(),
)

/** A stage of the export pipeline. The app renders it as one row of the progress list. */
data class StagePlan(
    val name: String,
    val weight: Float,
    val enabled: Boolean,
    val detail: String,
)

/** Everything the export needs, computed up front so the UI can show an honest progress bar. */
data class ExportPlan(
    val media: MediaInfo,
    val stages: List<StagePlan>,
    val videoFilter: VideoFilterPlan,
    val audio: AudioEnhancement,
    val captions: CaptionConfig,
    val captionTracks: List<CaptionTrack>,
    val musicProtection: MusicProtectionPlan,
    val watermarkRegions: List<MaskRegion>,
    val warnings: List<String>,
) {
    val enabledStages: List<StagePlan> get() = stages.filter { it.enabled }

    /** Index of the stage that overall progress [overall] (0..1) falls into. */
    fun stageIndexFor(overall: Float): Int {
        val total = stages.filter { it.enabled }.sumOf { it.weight.toDouble() }.toFloat()
        if (total <= 0f) return 0
        var accumulated = 0f
        var lastEnabled = 0
        for ((index, stage) in stages.withIndex()) {
            if (!stage.enabled) continue
            lastEnabled = index
            accumulated += stage.weight / total
            if (overall <= accumulated) return index
        }
        return lastEnabled
    }

    /** Fraction of total work done after the first [completed] stages. */
    fun progressAfter(completed: Int): Float {
        val total = stages.filter { it.enabled }.sumOf { it.weight.toDouble() }
        if (total <= 0.0) return 1f
        val done = stages.take(completed).filter { it.enabled }.sumOf { it.weight.toDouble() }
        return (done / total).toFloat().coerceIn(0f, 1f)
    }
}

/**
 * Decides, before any heavy work starts, exactly what will happen during export.
 *
 * Doing the planning up front means the UI can display the real stage list and an accurate
 * progress weighting, and it means every decision is unit-testable without a codec.
 */
object ProcessingPipeline {

    fun plan(
        config: ProcessingConfig,
        media: MediaInfo,
        analysis: VideoAnalysis,
        musicReport: MusicDetectionReport,
        captionTracks: List<CaptionTrack>,
        replacementTrackName: String?,
    ): ExportPlan {
        val normalized = config.normalized()
        val warnings = ArrayList<String>()

        val filterPlan = FilterPlanner.plan(
            normalized.videoFilter, analysis, normalized.videoEnhanceStrength
        )

        if (normalized.videoFilter == VideoFilterPreset.NONE) {
            warnings.add("Video filter disabled by the user.")
        }

        val protection = MusicProtection.plan(
            report = musicReport,
            action = normalized.musicAction,
            replacementTrackName = replacementTrackName,
            durationMs = media.durationMs,
        )
        if (!normalized.music.enabled) {
            warnings.add("Music protection is off: nothing will be muted or replaced.")
        } else if (musicReport.hasRegions && normalized.musicAction == MusicAction.NONE) {
            warnings.add(
                "${musicReport.regions.size} passage(s) look like music, but the action is set to " +
                    "'none', so they will stay in the export."
            )
        }
        if (normalized.musicAction == MusicAction.REPLACE && replacementTrackName == null) {
            warnings.add("Replacement audio selected but no replacement track was provided; " +
                "those passages will be muted instead.")
        }
        if (!media.hasAudio) {
            warnings.add("This file has no audio track: audio enhancement, music protection and " +
                "speech recognition are skipped.")
        }

        val activeCaptions = if (normalized.captions.enabled && media.hasAudio) {
            CaptionPipeline.buildTracks(normalized.captions, media.embeddedTracks, captionTracks)
        } else {
            emptyList()
        }
        if (normalized.captions.enabled && activeCaptions.isEmpty()) {
            warnings.add("No captions could be produced: no embedded captions were found and on-device " +
                "speech recognition returned nothing.")
        }

        val watermarkRegions = normalized.watermark.activeRegions()
        if (normalized.watermark.isEnabled) {
            warnings.add(
                "Watermark removal is a best-effort content-aware fill; it cannot restore the " +
                    "original detail that was behind the overlay."
            )
        }

        val stages = listOf(
            StagePlan(
                name = "Decode & import",
                weight = 0.5f,
                enabled = true,
                detail = "${media.durationMs / 1000}s • ${media.width}x${media.height}",
            ),
            StagePlan(
                name = "Video filter & enhancement",
                weight = if (filterPlan.isIdentity) 0.5f else 2.0f,
                enabled = true,
                detail = if (filterPlan.isIdentity) "no colour correction"
                else "brightness ${fmt(filterPlan.brightness)}, contrast ${fmt(filterPlan.contrast)}, " +
                    "saturation ${fmt(filterPlan.saturation)}, sharpen ${fmt(filterPlan.sharpen)}",
            ),
            StagePlan(
                name = "Watermark removal",
                weight = if (watermarkRegions.isEmpty()) 0f else 2.0f,
                enabled = watermarkRegions.isNotEmpty(),
                detail = if (watermarkRegions.isEmpty()) "no mask selected"
                else "${watermarkRegions.size} mask region(s) inpainted",
            ),
            StagePlan(
                name = "Audio enhancement",
                weight = if (!normalized.audio.enabled || !media.hasAudio) 0f else 1.5f,
                enabled = normalized.audio.enabled && media.hasAudio,
                detail = if (normalized.audio.enabled)
                    "noise cut ${fmt(normalized.audio.noiseSuppressionStrength)}, " +
                        "loudness ${normalized.audio.loudnessTargetDb.toInt()} dB"
                else "disabled",
            ),
            StagePlan(
                name = "Copyright-music protection",
                weight = if (!protection.hasWork || !media.hasAudio) 0f else 1.5f,
                enabled = protection.hasWork && media.hasAudio,
                detail = when {
                    !protection.hasWork -> "no regions to act on"
                    normalized.musicAction == MusicAction.REPLACE ->
                        "${protection.actions.size} region(s) replaced by $replacementTrackName"
                    else -> "${protection.actions.size} region(s) " +
                        normalized.musicAction.name.lowercase() + "d"
                },
            ),
            StagePlan(
                name = "Captions",
                weight = if (activeCaptions.isEmpty()) 0f else 1.5f,
                enabled = activeCaptions.isNotEmpty(),
                detail = if (activeCaptions.isEmpty()) "no captions"
                else activeCaptions.joinToString(", ") { it.language.displayName },
            ),
            StagePlan(
                name = "Mux & export",
                weight = 1.0f,
                enabled = true,
                detail = "H.264 + AAC MP4",
            ),
        )

        return ExportPlan(
            media = media,
            stages = stages,
            videoFilter = filterPlan,
            audio = normalized.audio,
            captions = normalized.captions,
            captionTracks = activeCaptions,
            musicProtection = protection,
            watermarkRegions = watermarkRegions,
            warnings = warnings,
        )
    }

    private fun fmt(value: Float): String = String.format(java.util.Locale.US, "%.2f", value)
}
