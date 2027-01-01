package com.kartikstudio.app.pipeline

import android.content.Context
import android.media.MediaCodec
import android.media.MediaExtractor
import android.media.MediaFormat
import android.net.Uri
import java.io.File
import java.nio.ByteOrder

/**
 * Decodes the audio track of a media file to 16-bit PCM with [android.media.MediaExtractor] and
 * [android.media.MediaCodec].
 *
 * Two consumers need this: the copyright-music detector (spectrum analysis only) and on-device
 * speech recognition (which needs the whole track). [PcmResult] carries the real sample rate and a
 * `truncated` flag so callers know when analysis covered only part of the file.
 */
object AudioPcmExtractor {

    data class PcmResult(
        val pcm16: ShortArray,
        val sampleRate: Int,
        val channels: Int,
        val durationMs: Long,
        val truncated: Boolean,
    ) {
        /** Mono float samples in -1..1; channels are averaged. */
        fun toMonoFloat(): FloatArray {
            if (channels <= 1) return FloatArray(pcm16.size) { pcm16[it] / 32768f }
            val frames = pcm16.size / channels
            return FloatArray(frames) { frame ->
                var sum = 0f
                for (channel in 0 until channels) sum += pcm16[frame * channels + channel]
                (sum / channels) / 32768f
            }
        }
    }

    fun extract(context: Context, uri: Uri, maxDurationMs: Long = 0L): PcmResult? {
        val extractor = MediaExtractor()
        return try {
            extractor.setDataSource(context, uri, null)
            decode(extractor, maxDurationMs)
        } catch (error: Exception) {
            null
        } finally {
            extractor.release()
        }
    }

    fun extractFile(file: File, maxDurationMs: Long = 0L): PcmResult? {
        val extractor = MediaExtractor()
        return try {
            extractor.setDataSource(file.absolutePath)
            decode(extractor, maxDurationMs)
        } catch (error: Exception) {
            null
        } finally {
            extractor.release()
        }
    }

    private fun decode(extractor: MediaExtractor, maxDurationMs: Long): PcmResult? {
        val trackIndex = (0 until extractor.trackCount).firstOrNull { index ->
            extractor.getTrackFormat(index).getString(MediaFormat.KEY_MIME)?.startsWith("audio/") == true
        } ?: return null

        val format = extractor.getTrackFormat(trackIndex)
        val mime = format.getString(MediaFormat.KEY_MIME) ?: return null
        extractor.selectTrack(trackIndex)

        val decoder = MediaCodec.createDecoderByType(mime)
        var sampleRate = format.getInteger(MediaFormat.KEY_SAMPLE_RATE)
        var channels = format.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
        val collected = ShortBufferBuilder()
        try {
            decoder.configure(format, null, null, 0)
            decoder.start()

            val info = MediaCodec.BufferInfo()
            var inputDone = false
            var outputDone = false
            var frames = 0L
            var maxFrames = Long.MAX_VALUE

            while (!outputDone) {
                if (frames >= maxFrames) break
                if (!inputDone) {
                    val inputIndex = decoder.dequeueInputBuffer(TIMEOUT_US)
                    if (inputIndex >= 0) {
                        val inputBuffer = decoder.getInputBuffer(inputIndex)
                        if (inputBuffer == null) {
                            decoder.queueInputBuffer(inputIndex, 0, 0, 0, 0)
                        } else {
                            val size = extractor.readSampleData(inputBuffer, 0)
                            if (size < 0) {
                                decoder.queueInputBuffer(
                                    inputIndex, 0, 0, 0, MediaCodec.BUFFER_FLAG_END_OF_STREAM
                                )
                                inputDone = true
                            } else {
                                decoder.queueInputBuffer(inputIndex, 0, size, extractor.sampleTime, 0)
                                extractor.advance()
                            }
                        }
                    }
                }

                when (val outputIndex = decoder.dequeueOutputBuffer(info, TIMEOUT_US)) {
                    MediaCodec.INFO_OUTPUT_FORMAT_CHANGED -> {
                        val outFormat = decoder.outputFormat
                        sampleRate = outFormat.getInteger(MediaFormat.KEY_SAMPLE_RATE)
                        channels = outFormat.getInteger(MediaFormat.KEY_CHANNEL_COUNT)
                    }
                    MediaCodec.INFO_TRY_AGAIN_LATER -> Unit
                    else -> if (outputIndex >= 0) {
                        if (info.size > 0) {
                            val buffer = decoder.getOutputBuffer(outputIndex)
                            if (buffer != null) {
                                buffer.position(info.offset)
                                buffer.limit(info.offset + info.size)
                                val shorts = buffer.order(ByteOrder.nativeOrder()).asShortBuffer()
                                while (shorts.hasRemaining()) collected.add(shorts.get())
                                frames += info.size / 2L
                            }
                        }
                        decoder.releaseOutputBuffer(outputIndex, false)
                        if (info.flags and MediaCodec.BUFFER_FLAG_END_OF_STREAM != 0) outputDone = true
                        if (maxFrames == Long.MAX_VALUE && maxDurationMs > 0) {
                            maxFrames = sampleRate.toLong() * maxDurationMs / 1000 * channels
                        }
                    }
                }
            }

            val pcm = collected.toArray()
            val totalFrames = pcm.size.toLong() / channels.coerceAtLeast(1)
            val durationMs = if (sampleRate > 0) totalFrames * 1000 / sampleRate else 0L
            return PcmResult(
                pcm16 = pcm,
                sampleRate = sampleRate,
                channels = channels.coerceAtLeast(1),
                durationMs = durationMs,
                truncated = maxDurationMs > 0 && durationMs >= maxDurationMs - 50,
            )
        } catch (error: Exception) {
            val pcm = collected.toArray()
            if (pcm.isEmpty()) return null
            val totalFrames = pcm.size.toLong() / channels.coerceAtLeast(1)
            return PcmResult(
                pcm16 = pcm,
                sampleRate = sampleRate.coerceAtLeast(1),
                channels = channels.coerceAtLeast(1),
                durationMs = if (sampleRate > 0) totalFrames * 1000 / sampleRate else 0L,
                truncated = true,
            )
        } finally {
            runCatching { decoder.stop() }
            decoder.release()
        }
    }

    /** Growable short buffer that avoids boxing the whole track into a List. */
    private class ShortBufferBuilder {
        private var data = ShortArray(1 shl 16)
        private var size = 0

        fun add(value: Short) {
            if (size == data.size) data = data.copyOf(data.size * 2)
            data[size++] = value
        }

        fun toArray(): ShortArray = data.copyOf(size)
    }

    private const val TIMEOUT_US = 10_000L
}
