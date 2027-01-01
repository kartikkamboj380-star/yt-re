package com.kartikstudio.app.pipeline

import android.content.Context
import android.media.MediaExtractor
import android.media.MediaFormat
import android.net.Uri
import com.kartikstudio.engine.CaptionCue
import com.kartikstudio.engine.CaptionLanguage
import com.kartikstudio.engine.CaptionTrack
import com.kartikstudio.engine.SubtitleFormats
import java.io.File
import java.nio.ByteBuffer

/**
 * Reads timed-text tracks that are already embedded in the media container.
 *
 * Supported payloads: WebVTT, SubRip, and QuickTime text (tx3g, used by MP4 `mov_text` tracks).
 * TTML/IMSC tracks are decoded as raw XML only when they contain simple `<p>` cues; anything else
 * is reported as unsupported rather than silently producing an empty caption file.
 */
object CaptionExtractor {

    sealed class Result {
        data class Tracks(val tracks: List<CaptionTrack>) : Result()
        data class Unsupported(val reason: String) : Result()
        object None : Result()
    }

    fun extract(context: Context, uri: Uri): Result = runExtract {
        val extractor = MediaExtractor()
        try {
            extractor.setDataSource(context, uri, null)
            read(extractor)
        } finally {
            extractor.release()
        }
    }

    fun extractFile(file: File): Result = runExtract {
        val extractor = MediaExtractor()
        try {
            extractor.setDataSource(file.absolutePath)
            read(extractor)
        } finally {
            extractor.release()
        }
    }

    private fun runExtract(block: () -> Result): Result = try {
        block()
    } catch (error: Exception) {
        Result.Unsupported(error.message ?: "could not read subtitle tracks")
    }

    private fun read(extractor: MediaExtractor): Result {
        val tracks = ArrayList<CaptionTrack>()
        val unsupported = ArrayList<String>()

        for (index in 0 until extractor.trackCount) {
            val format = extractor.getTrackFormat(index)
            val mime = format.getString(MediaFormat.KEY_MIME) ?: continue
            if (!mime.startsWith("text/") && !mime.startsWith("application/") &&
                !mime.contains("ttml") && !mime.contains("subrip") && !mime.contains("tx3g")
            ) {
                continue
            }

            val payload = ByteBuffer.allocateDirect(1 shl 20)
            val declaredSize = format.getInteger(MediaFormat.KEY_MAX_INPUT_SIZE).coerceAtLeast(1 shl 16)
            val buffer = if (declaredSize > payload.capacity()) ByteBuffer.allocateDirect(declaredSize) else payload
            val text = StringBuilder()

            extractor.selectTrack(index)
            while (true) {
                val size = extractor.readSampleData(buffer, 0)
                if (size < 0) break
                buffer.position(0)
                buffer.limit(size)
                text.append(decodeChunk(mime, buffer, size))
                if (!extractor.advance()) break
            }
            extractor.unselectTrack(index)

            val raw = text.toString()
            val languageTag = runCatching {
                format.getString(MediaFormat.KEY_LANGUAGE)
            }.getOrNull()

            val parsed = parsePayload(mime, raw, languageTag)
            if (parsed == null) {
                unsupported.add(mime)
            } else if (parsed.isNotEmpty()) {
                tracks.add(
                    CaptionTrack(
                        language = languageFromTag(languageTag),
                        cues = parsed,
                        origin = CaptionTrack.Origin.EMBEDDED,
                    )
                )
            }
        }

        return when {
            tracks.isNotEmpty() -> Result.Tracks(tracks)
            unsupported.isNotEmpty() ->
                Result.Unsupported("embedded subtitle format not supported: ${unsupported.distinct().joinToString()}")
            else -> Result.None
        }
    }

    private fun decodeChunk(mime: String, buffer: ByteBuffer, size: Int): String {
        val bytes = ByteArray(size)
        buffer.get(bytes)
        return if (mime.contains("tx3g")) decodeTx3g(bytes) else String(bytes, Charsets.UTF_8)
    }

    /** tx3g samples are a 2-byte big-endian text length followed by the text. */
    private fun decodeTx3g(bytes: ByteArray): String {
        if (bytes.size < 2) return ""
        val length = ((bytes[0].toInt() and 0xFF) shl 8) or (bytes[1].toInt() and 0xFF)
        val textLength = minOf(length, bytes.size - 2)
        return String(bytes, 2, textLength, Charsets.UTF_8) + "\n\n"
    }

    private fun parsePayload(mime: String, raw: String, languageTag: String?): List<CaptionCue>? {
        if (raw.isBlank()) return emptyList()
        if (mime.contains("ttml") || raw.trimStart().startsWith("<?xml") || raw.contains("<tt ")) {
            return parseTtml(raw)
        }
        val language = languageFromTag(languageTag)
        val cues = SubtitleFormats.parse(raw, language)
        return if (cues.isEmpty() && raw.contains("-->")) null else cues
    }

    /** Very small TTML reader: `<p begin=".." end="..">text</p>`. */
    private fun parseTtml(xml: String): List<CaptionCue>? {
        val pattern = Regex("<p[^>]*begin=\"([^\"]+)\"[^>]*end=\"([^\"]+)\"[^>]*>(.*?)</p>", RegexOption.DOT_MATCHES_ALL)
        val cues = ArrayList<CaptionCue>()
        for (match in pattern.findAll(xml)) {
            val start = parseTtmlTime(match.groupValues[1]) ?: continue
            val end = parseTtmlTime(match.groupValues[2]) ?: continue
            val text = match.groupValues[3]
                .replace(Regex("<[^>]+>"), "")
                .replace("&amp;", "&")
                .replace("&lt;", "<")
                .replace("&gt;", ">")
                .trim()
            if (text.isNotEmpty()) {
                cues.add(CaptionCue(start, end, text, CaptionLanguage.ENGLISH))
            }
        }
        return if (cues.isEmpty()) null else cues
    }

    private fun parseTtmlTime(value: String): Long? {
        var text = value.trim()
        var multiplier = 1L
        if (text.endsWith("ms")) {
            text = text.dropLast(2)
        } else if (text.endsWith("s")) {
            text = text.dropLast(1)
            multiplier = 1000L
        }
        return text.toDoubleOrNull()?.let { (it * multiplier).toLong() }
    }

    private fun languageFromTag(tag: String?): CaptionLanguage {
        if (tag.isNullOrBlank()) return CaptionLanguage.ENGLISH
        return CaptionLanguage.fromTag(tag) ?: if (tag.startsWith("hi")) {
            CaptionLanguage.HINDI
        } else {
            CaptionLanguage.ENGLISH
        }
    }
}
