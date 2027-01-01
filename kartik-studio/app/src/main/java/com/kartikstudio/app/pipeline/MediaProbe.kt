package com.kartikstudio.app.pipeline

import android.content.Context
import android.media.MediaMetadataRetriever
import android.net.Uri
import com.kartikstudio.engine.MediaInfo
import java.io.File

/** Reads the media properties the pipeline needs before it can plan anything. */
object MediaProbe {

    data class Probe(
        val durationMs: Long,
        val width: Int,
        val height: Int,
        val rotationDegrees: Int,
        val hasAudio: Boolean,
        val hasVideo: Boolean,
    ) {
        /**
         * Frame size in display orientation.
         *
         * Media3 applies the rotation metadata before running effects, so every normalised mask
         * coordinate the user picks on the preview matches what the effect sees.
         */
        val displayWidth: Int get() = if (rotationDegrees % 180 == 90) height else width
        val displayHeight: Int get() = if (rotationDegrees % 180 == 90) width else height

        fun toMediaInfo(embeddedTracks: List<com.kartikstudio.engine.CaptionTrack>) = MediaInfo(
            durationMs = durationMs,
            width = displayWidth,
            height = displayHeight,
            hasAudio = hasAudio,
            embeddedTracks = embeddedTracks,
        )
    }

    fun probe(context: Context, uri: Uri): Probe? = withRetriever { retriever ->
        retriever.setDataSource(context, uri)
        read(retriever)
    }

    fun probeFile(file: File): Probe? = withRetriever { retriever ->
        retriever.setDataSource(file.absolutePath)
        read(retriever)
    }

    private fun withRetriever(block: (MediaMetadataRetriever) -> Probe?): Probe? {
        val retriever = MediaMetadataRetriever()
        return try {
            block(retriever)
        } catch (error: Exception) {
            null
        } finally {
            runCatching { retriever.release() }
        }
    }

    private fun read(retriever: MediaMetadataRetriever): Probe? {
        val duration = retriever.extractLong(MediaMetadataRetriever.METADATA_KEY_DURATION)
        val width = retriever.extractLong(MediaMetadataRetriever.METADATA_KEY_VIDEO_WIDTH).toInt()
        val height = retriever.extractLong(MediaMetadataRetriever.METADATA_KEY_VIDEO_HEIGHT).toInt()
        val rotation = retriever.extractLong(MediaMetadataRetriever.METADATA_KEY_VIDEO_ROTATION).toInt()
        val hasAudio = retriever.extractLong(MediaMetadataRetriever.METADATA_KEY_HAS_AUDIO) == 1L
        val hasVideo = retriever.extractLong(MediaMetadataRetriever.METADATA_KEY_HAS_VIDEO) == 1L
        if (duration <= 0L || (width <= 0 && !hasAudio)) return null
        return Probe(
            durationMs = duration,
            width = width.coerceAtLeast(1),
            height = height.coerceAtLeast(1),
            rotationDegrees = rotation,
            hasAudio = hasAudio,
            hasVideo = hasVideo,
        )
    }

    private fun MediaMetadataRetriever.extractLong(key: Int): Long =
        runCatching { extractMetadata(key)?.toLongOrNull() ?: 0L }.getOrDefault(0L)

    /** Frame size used for watermark patch rendering: small enough to composite cheaply. */
    fun patchSize(probe: Probe): Pair<Int, Int> {
        val width = 360
        val aspect = probe.displayHeight.toFloat() / probe.displayWidth.toFloat().coerceAtLeast(1f)
        val height = (width * aspect).toInt().coerceIn(64, 1280)
        return width to height
    }
}
