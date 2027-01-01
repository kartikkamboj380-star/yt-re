package com.kartikstudio.engine

/** Writes and reads the two subtitle formats the app exports (SRT and WebVTT). */
object SubtitleFormats {

    fun toSrt(cues: List<CaptionCue>): String = buildString {
        var index = 1
        for (cue in cues) {
            append(index++).append('\n')
            append(formatTime(cue.startMs, ','))
            append(" --> ")
            append(formatTime(cue.endMs, ','))
            append('\n')
            append(cue.text.trim()).append("\n\n")
        }
    }

    fun toVtt(cues: List<CaptionCue>): String = buildString {
        append("WEBVTT\n\n")
        var index = 1
        for (cue in cues) {
            append(index++).append('\n')
            append(formatTime(cue.startMs, '.'))
            append(" --> ")
            append(formatTime(cue.endMs, '.'))
            append('\n')
            append(cue.text.trim()).append("\n\n")
        }
    }

    /**
     * Parses the plain text of a subtitle file (SRT or WebVTT).
     *
     * @return cues without language assigned; the caller attaches the language it asked for.
     */
    fun parse(text: String, language: CaptionLanguage): List<CaptionCue> {
        val cues = ArrayList<CaptionCue>()
        val blocks = text.replace("\r\n", "\n").replace('\r', '\n')
            .split(Regex("\n\\s*\n"))
            .map { it.trim() }
            .filter { it.isNotEmpty() }

        for (block in blocks) {
            if (block.startsWith("WEBVTT")) continue
            val lines = block.split('\n').map { it.trim() }.filter { it.isNotEmpty() }
            val timingIndex = lines.indexOfFirst { it.contains("-->") }
            if (timingIndex < 0) continue
            val parts = lines[timingIndex].split("-->")
            if (parts.size != 2) continue
            val start = parseTime(parts[0].trim())
            val end = parseTime(parts[1].trim().substringBefore(" ").trim())
            if (start < 0 || end < 0) continue
            val content = lines.drop(timingIndex + 1).joinToString(" ")
            if (content.isEmpty()) continue
            cues.add(CaptionCue(start, end.coerceAtLeast(start), content, language))
        }
        return cues
    }

    /** Formats milliseconds as `HH:MM:SS<sep>mmm`. */
    fun formatTime(milliseconds: Long, separator: Char): String {
        val total = milliseconds.coerceAtLeast(0L)
        val hours = total / 3_600_000
        val minutes = (total % 3_600_000) / 60_000
        val seconds = (total % 60_000) / 1000
        val millis = total % 1000
        return "%02d:%02d:%02d%c%03d".format(hours, minutes, seconds, separator, millis)
    }

    private fun parseTime(value: String): Long {
        val normalized = value.replace(',', '.')
        val parts = normalized.split(':')
        return when (parts.size) {
            3 -> {
                val h = parts[0].toLongOrNull() ?: return -1
                val m = parts[1].toLongOrNull() ?: return -1
                val s = parts[2].toDoubleOrNull() ?: return -1
                h * 3_600_000 + m * 60_000 + (s * 1000).toLong()
            }
            2 -> {
                val m = parts[0].toLongOrNull() ?: return -1
                val s = parts[1].toDoubleOrNull() ?: return -1
                m * 60_000 + (s * 1000).toLong()
            }
            else -> -1
        }
    }
}
