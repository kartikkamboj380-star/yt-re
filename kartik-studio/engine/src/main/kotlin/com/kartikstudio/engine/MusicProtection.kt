package com.kartikstudio.engine

/** What the audio chain should do with one protected region. */
data class ProtectionAction(
    val region: SuspectRegion,
    val action: MusicAction,
    /** Fade in/out length around the region so the cut is not audible as a click. */
    val fadeMs: Long = 250L,
    /** Attenuation applied when [action] is [MusicAction.DUCK], in dB (negative). */
    val duckDb: Float = -18f,
)

/** Result of planning the protection stage. */
data class MusicProtectionPlan(
    val actions: List<ProtectionAction>,
    val report: MusicDetectionReport,
    val replacementTrackName: String?,
) {
    val mutedMs: Long get() = actions.filter {
        it.action == MusicAction.MUTE || it.action == MusicAction.REPLACE
    }.sumOf { it.region.durationMs }

    val hasWork: Boolean get() = actions.any { it.action != MusicAction.NONE }
}

/**
 * Converts detected regions into concrete audio actions.
 *
 * Regions are kept away from the very start/end of the file and merged when they overlap after
 * fades have been applied, so the resulting chain never contains contradictory instructions.
 */
object MusicProtection {

    fun plan(
        report: MusicDetectionReport,
        action: MusicAction,
        replacementTrackName: String?,
        durationMs: Long,
    ): MusicProtectionPlan {
        if (action == MusicAction.NONE || !report.hasRegions) {
            return MusicProtectionPlan(emptyList(), report, replacementTrackName)
        }
        val actions = report.regions
            .map { region ->
                val start = (region.startMs).coerceIn(0L, durationMs.coerceAtLeast(region.endMs))
                val end = (region.endMs).coerceIn(start, durationMs.coerceAtLeast(region.endMs))
                ProtectionAction(
                    region = SuspectRegion(start, end, region.confidence, region.reasons),
                    action = action,
                )
            }
            .filter { it.region.durationMs > 0 }
            .sortedBy { it.region.startMs }
            .fold(ArrayList<ProtectionAction>()) { acc, next ->
                val previous = acc.lastOrNull()
                if (previous != null && next.region.startMs <= previous.region.endMs + 400L) {
                    val merged = SuspectRegion(
                        startMs = previous.region.startMs,
                        endMs = maxOf(previous.region.endMs, next.region.endMs),
                        confidence = maxOf(previous.region.confidence, next.region.confidence),
                        reasons = (previous.region.reasons + next.region.reasons).distinct(),
                    )
                    acc[acc.size - 1] = previous.copy(region = merged)
                } else {
                    acc.add(next)
                }
                acc
            }

        return MusicProtectionPlan(actions, report, replacementTrackName)
    }
}

/**
 * Renders the mute/duck/replace decision as a per-hop gain envelope.
 *
 * The envelope is what the on-device `AudioProcessor` actually consumes: one gain value per hop of
 * audio, linearly interpolated in between. Keeping it a plain array makes it unit-testable and
 * keeps the Android layer free of scheduling logic.
 */
object GainEnvelope {

    fun build(
        durationMs: Long,
        hopMs: Long,
        plan: MusicProtectionPlan,
    ): FloatArray {
        require(hopMs > 0) { "hopMs must be positive" }
        val hopCount = ((durationMs + hopMs - 1) / hopMs).toInt().coerceAtLeast(1)
        val gains = FloatArray(hopCount) { 1f }
        for (entry in plan.actions) {
            val duck = Math.pow(10.0, (entry.duckDb / 20f).toDouble()).toFloat()
            val target = when (entry.action) {
                MusicAction.NONE -> 1f
                MusicAction.DUCK -> duck
                MusicAction.MUTE -> 0f
                MusicAction.REPLACE -> 0f
            }
            val start = entry.region.startMs
            val end = entry.region.endMs
            val fade = entry.fadeMs.coerceAtLeast(1L)
            for (i in 0 until hopCount) {
                val t = i * hopMs
                val gain = when {
                    t < start - fade || t > end + fade -> 1f
                    t < start -> 1f - (1f - target) * ((t - (start - fade)).toFloat() / (2f * fade))
                    t <= end -> target
                    else -> target + (1f - target) * ((t - end).toFloat() / (2f * fade))
                }
                if (gain < gains[i]) gains[i] = gain
            }
        }
        return gains
    }

    /** Envelope value at an arbitrary timestamp, linearly interpolated between hops. */
    fun gainAt(envelope: FloatArray, hopMs: Long, timestampMs: Long): Float {
        if (envelope.isEmpty()) return 1f
        val exact = timestampMs.toDouble() / hopMs
        val lower = exact.toInt().coerceIn(0, envelope.size - 1)
        val upper = (lower + 1).coerceAtMost(envelope.size - 1)
        val t = (exact - lower).toFloat().coerceIn(0f, 1f)
        return envelope[lower] * (1f - t) + envelope[upper] * t
    }
}
