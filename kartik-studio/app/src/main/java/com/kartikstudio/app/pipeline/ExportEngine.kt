package com.kartikstudio.app.pipeline

import android.content.Context
import android.media.MediaMetadataRetriever
import android.net.Uri
import androidx.annotation.OptIn
import androidx.media3.common.Effect
import androidx.media3.common.MediaItem
import androidx.media3.common.MimeTypes
import androidx.media3.common.audio.AudioProcessor
import androidx.media3.common.util.UnstableApi
import androidx.media3.transformer.Composition
import androidx.media3.transformer.EditedMediaItem
import androidx.media3.transformer.EditedMediaItemSequence
import androidx.media3.transformer.Effects
import androidx.media3.transformer.ExportException
import androidx.media3.transformer.ExportResult
import androidx.media3.transformer.ProgressHolder
import androidx.media3.transformer.Transformer
import androidx.media3.transformer.TransformationRequest
import com.kartikstudio.engine.AudioEnhancer
import com.kartikstudio.engine.ExportPlan
import com.kartikstudio.engine.GainEnvelope
import com.kartikstudio.engine.InpaintKeyframe
import com.kartikstudio.engine.ProcessingConfig
import java.io.File

/**
 * Runs the export with Media3's [Transformer].
 *
 * Everything is decided beforehand by [com.kartikstudio.engine.ProcessingPipeline], so this class
 * only converts the plan into Media3 effects/processors, starts the transformation and maps
 * Media3's single 0..100 progress value onto the plan's weighted stage list.
 */
@OptIn(UnstableApi::class)
class ExportEngine(private val context: Context) {

    data class Progress(
        val stageIndex: Int,
        val stageName: String,
        val stageDetail: String,
        val overallFraction: Float,
    )

    interface Listener {
        fun onProgress(progress: Progress)
        fun onCompleted(output: File, warnings: List<String>)
        fun onFailed(error: ExportException, stageName: String)
        fun onCancelled()
    }

    private var transformer: Transformer? = null
    private var cancelled = false

    /**
     * @param watermarkPatches inpainted anchor frames, empty when watermark removal is off.
     * @param watermarkCoverage mask coverage that belongs to those patches.
     * @param audioGain linear gain computed from the source loudness measurement.
     */
    fun export(
        input: File,
        output: File,
        plan: ExportPlan,
        config: ProcessingConfig,
        watermarkPatches: List<InpaintKeyframe>,
        watermarkCoverage: ByteArray?,
        watermarkSize: Pair<Int, Int>,
        audioGain: Float,
        listener: Listener,
    ) {
        cancelled = false
        val mediaItem = MediaItem.fromUri(Uri.fromFile(input))

        val videoEffects = ArrayList<Effect>()
        videoEffects.addAll(VideoEffects.build(plan.videoFilter))

        if (watermarkPatches.isNotEmpty() && watermarkCoverage != null) {
            videoEffects.addAll(
                WatermarkOverlay.build(
                    keyframes = watermarkPatches,
                    coverage = watermarkCoverage,
                    width = watermarkSize.first,
                    height = watermarkSize.second,
                    strength = config.watermark.strength,
                )
            )
        }

        if (config.captions.enabled && plan.captionTracks.isNotEmpty()) {
            val textSizePx = (config.captions.textSizeFraction.coerceIn(0.03f, 0.12f) *
                CaptionBurnIn.OVERLAY_WIDTH).toInt().coerceAtLeast(24)
            videoEffects.addAll(
                CaptionBurnIn.build(
                    tracks = plan.captionTracks,
                    textSizePx = textSizePx,
                    textColor = config.captions.textColor,
                    backgroundColor = config.captions.backgroundColor,
                )
            )
        }

        val audioProcessors = ArrayList<AudioProcessor>()
        val sampleRate = audioSampleRate(input)
        if (plan.audio.enabled && plan.media.hasAudio) {
            val filters = AudioEnhancer.filterChain(sampleRate, plan.audio)
            if (filters.isNotEmpty()) audioProcessors.add(AudioEnhanceProcessor(filters))
            audioProcessors.add(
                LevelProcessor(
                    linearGain = audioGain,
                    ceiling = dbToLinear(plan.audio.limiterCeilingDb),
                    sampleRate = sampleRate,
                )
            )
        }
        if (plan.musicProtection.hasWork && plan.media.hasAudio) {
            val hopMs = config.music.hopMs
            val envelope = GainEnvelope.build(plan.media.durationMs, hopMs, plan.musicProtection)
            audioProcessors.add(MuteProcessor(envelope, hopMs, sampleRate))
        }

        val editedMediaItem = EditedMediaItem.Builder(mediaItem)
            .setRemoveAudio(!plan.media.hasAudio)
            .setRemoveVideo(false)
            .build()

        val composition = Composition.Builder(EditedMediaItemSequence(editedMediaItem))
            .setEffects(Effects(audioProcessors, videoEffects))
            .build()

        val warnings = ArrayList(plan.warnings)
        val enabledStages = plan.enabledStages
        val transformer = Transformer.Builder(context)
            .setVideoMimeType(MimeTypes.VIDEO_H264)
            .setAudioMimeType(MimeTypes.AUDIO_AAC)
            .addListener(object : Transformer.Listener {
                override fun onCompleted(composition: Composition, exportResult: ExportResult) {
                    if (cancelled) {
                        // Media3 still reports the cancelled output; delete the partial file so the
                        // user is never left with a truncated video.
                        runCatching { if (output.exists()) output.delete() }
                        listener.onCancelled()
                    } else {
                        listener.onCompleted(output, warnings)
                    }
                }

                override fun onError(
                    composition: Composition,
                    exportResult: ExportResult,
                    exception: ExportException,
                ) {
                    if (cancelled) {
                        runCatching { if (output.exists()) output.delete() }
                        listener.onCancelled()
                    } else {
                        listener.onFailed(exception, enabledStages.firstOrNull()?.name ?: "Export")
                    }
                }

                override fun onFallbackApplied(
                    composition: Composition,
                    originalTransformationRequest: TransformationRequest,
                    fallbackTransformationRequest: TransformationRequest,
                ) {
                    val requested = originalTransformationRequest.videoMimeType ?: "the requested format"
                    val actual = fallbackTransformationRequest.videoMimeType ?: "a supported format"
                    val message = "This device could not encode $requested, so the export fell back " +
                        "to $actual."
                    if (!warnings.contains(message)) warnings.add(message)
                }
            })
            .build()
        this.transformer = transformer

        Thread {
            val holder = ProgressHolder()
            val startedAt = System.currentTimeMillis()
            while (!cancelled && !Thread.currentThread().isInterrupted) {
                val state = runCatching { transformer.getProgress(holder) }
                    .getOrDefault(Transformer.PROGRESS_STATE_UNAVAILABLE)
                if (state == Transformer.PROGRESS_STATE_UNAVAILABLE) break
                if (state == Transformer.PROGRESS_STATE_NOT_STARTED &&
                    System.currentTimeMillis() - startedAt > 8_000
                ) {
                    break
                }
                if (state == Transformer.PROGRESS_STATE_AVAILABLE) {
                    val overall = holder.progress.coerceIn(0, 100) / 100f
                    val index = plan.stageIndexFor(overall)
                    val stage = enabledStages.getOrNull(index)
                    listener.onProgress(
                        Progress(
                            stageIndex = index,
                            stageName = stage?.name ?: "Export",
                            stageDetail = stage?.detail ?: "",
                            overallFraction = overall,
                        )
                    )
                }
                runCatching { Thread.sleep(200) }
            }
        }.apply { isDaemon = true; name = "kartik-export-progress" }.start()

        transformer.start(composition, output.absolutePath)
    }

    fun cancel() {
        cancelled = true
        runCatching { transformer?.cancel() }
    }

    private fun audioSampleRate(file: File): Int {
        val retriever = MediaMetadataRetriever()
        return try {
            retriever.setDataSource(file.absolutePath)
            runCatching {
                retriever.extractMetadata(MediaMetadataRetriever.METADATA_KEY_SAMPLERATE)?.toIntOrNull()
            }.getOrNull()?.takeIf { it > 0 } ?: DEFAULT_SAMPLE_RATE
        } catch (error: Exception) {
            DEFAULT_SAMPLE_RATE
        } finally {
            runCatching { retriever.release() }
        }
    }

    private fun dbToLinear(db: Float): Float = Math.pow(10.0, db / 20.0).toFloat()

    private companion object {
        const val DEFAULT_SAMPLE_RATE = 48_000
    }
}
