package com.kartikstudio.engine

/** A single timed caption. */
data class CaptionCue(
    val startMs: Long,
    val endMs: Long,
    val text: String,
    val language: CaptionLanguage,
) {
    val durationMs: Long get() = (endMs - startMs).coerceAtLeast(0L)
}

/** A caption track returned by a recogniser or parsed from the media. */
data class CaptionTrack(
    val language: CaptionLanguage,
    val cues: List<CaptionCue>,
    val origin: Origin,
) {
    enum class Origin { EMBEDDED, GENERATED }
}

/** Input handed to a speech recogniser. */
data class SpeechRequest(
    val samples: FloatArray,
    val sampleRate: Int,
    val startOffsetMs: Long,
    val candidateLanguages: List<CaptionLanguage>,
)

/** A chunk of recognised speech, in the recogniser's own timing (relative to the request). */
data class SpeechSegment(
    val startMs: Long,
    val endMs: Long,
    val text: String,
    val language: CaptionLanguage,
)

/** Pluggable on-device recogniser. Implemented with Android's `SpeechRecognizer` in the app. */
fun interface SpeechRecognizerEngine {
    fun transcribe(request: SpeechRequest): List<SpeechSegment>
}

/**
 * Builds caption tracks for the three requested languages.
 *
 * Two sources are supported:
 *  * captions already embedded in the file (CEA-608/708 or tx3g), taken from the media container;
 *  * on-device speech recognition of the audio track.
 *
 * Hinglish is produced from the Hindi transcript by romanising Devanagari with the project's own
 * transliteration table, so no extra recogniser pass is needed.
 */
object CaptionPipeline {

    fun buildTracks(
        config: CaptionConfig,
        embedded: List<CaptionTrack>,
        generated: List<CaptionTrack>,
    ): List<CaptionTrack> {
        if (!config.enabled) return emptyList()

        val result = ArrayList<CaptionTrack>()
        for (language in config.languages) {
            val preferred: CaptionTrack? = when (language) {
                CaptionLanguage.HINGLISH -> buildHinglish(generated, embedded, config)
                else -> when (config.sourceMode) {
                    CaptionSourceMode.BURNED_IN_ONLY -> embedded.firstOrNull { it.language == language }
                    CaptionSourceMode.GENERATE_FROM_AUDIO -> generated.firstOrNull { it.language == language }
                    CaptionSourceMode.PREFER_EMBEDDED ->
                        embedded.firstOrNull { it.language == language }
                            ?: generated.firstOrNull { it.language == language }
                    CaptionSourceMode.PREFER_GENERATED ->
                        generated.firstOrNull { it.language == language }
                            ?: embedded.firstOrNull { it.language == language }
                }
            }
            if (preferred != null && preferred.cues.isNotEmpty()) result.add(preferred)
        }
        return result
    }

    private fun buildHinglish(
        generated: List<CaptionTrack>,
        embedded: List<CaptionTrack>,
        config: CaptionConfig,
    ): CaptionTrack? {
        // A track that is already Hinglish (Latin-script Hindi) is used as-is.
        val direct = generated.firstOrNull { it.language == CaptionLanguage.HINGLISH }
            ?: embedded.firstOrNull { it.language == CaptionLanguage.HINGLISH }
        if (direct != null && direct.cues.isNotEmpty()) return direct

        val hindi = generated.firstOrNull { it.language == CaptionLanguage.HINDI }
            ?: embedded.firstOrNull { it.language == CaptionLanguage.HINDI }
        if (hindi == null) return null
        val romanised = hindi.cues.map { cue ->
            cue.copy(text = DevanagariRomanizer.romanize(cue.text), language = CaptionLanguage.HINGLISH)
        }
        return CaptionTrack(CaptionLanguage.HINGLISH, romanised, hindi.origin)
    }

    /** Runs the recogniser over every requested language that is not already covered. */
    fun generate(
        engine: SpeechRecognizerEngine,
        samples: FloatArray,
        sampleRate: Int,
        languages: List<CaptionLanguage>,
    ): List<CaptionTrack> {
        val tracks = ArrayList<CaptionTrack>()
        for (language in languages) {
            // Hinglish reuses the Hindi recognition pass; there is no separate Hinglish model.
            if (language == CaptionLanguage.HINGLISH) continue
            val segments = engine.transcribe(
                SpeechRequest(samples, sampleRate, startOffsetMs = 0L, candidateLanguages = listOf(language))
            )
            if (segments.isEmpty()) continue
            val cues = segments.map {
                CaptionCue(it.startMs, it.endMs, it.text.trim(), language)
            }.filter { it.text.isNotEmpty() }
            tracks.add(CaptionTrack(language, cues, CaptionTrack.Origin.GENERATED))
        }
        return tracks
    }

    /**
     * Wraps a cue's text into lines that fit the caption band.
     *
     * @param measure returns the rendered width of a string in the same units as `maxWidth`.
     */
    fun wrap(text: String, maxWidth: Float, maxLines: Int, measure: (String) -> Float): List<String> {
        val words = text.split(' ').filter { it.isNotBlank() }
        if (words.isEmpty()) return emptyList()
        val lines = ArrayList<String>()
        var current = StringBuilder()
        for (word in words) {
            val candidate = if (current.isEmpty()) word else "$current $word"
            if (measure(candidate) <= maxWidth || current.isEmpty()) {
                current = StringBuilder(candidate)
            } else {
                lines.add(current.toString())
                current = StringBuilder(word)
                if (lines.size == maxLines) break
            }
        }
        if (lines.size < maxLines && current.isNotEmpty()) lines.add(current.toString())
        return lines.take(maxLines)
    }
}
