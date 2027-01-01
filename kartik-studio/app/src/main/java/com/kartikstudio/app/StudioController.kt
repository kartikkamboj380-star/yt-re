package com.kartikstudio.app

import android.content.Context
import android.media.MediaMetadataRetriever
import android.net.Uri
import androidx.media3.common.MediaItem
import androidx.media3.exoplayer.ExoPlayer
import com.kartikstudio.app.pipeline.AudioPcmExtractor
import com.kartikstudio.app.pipeline.CaptionExtractor
import com.kartikstudio.app.pipeline.ExportEngine
import com.kartikstudio.app.pipeline.FrameSamplerImpl
import com.kartikstudio.app.pipeline.MediaProbe
import com.kartikstudio.app.pipeline.MediaVolume
import com.kartikstudio.app.pipeline.SpeechRecognizerImpl
import com.kartikstudio.engine.AudioEnhancer
import com.kartikstudio.engine.CaptionConfig
import com.kartikstudio.engine.CaptionPipeline
import com.kartikstudio.engine.CaptionTrack
import com.kartikstudio.engine.ExportPlan
import com.kartikstudio.engine.FilterPlanner
import com.kartikstudio.engine.FrameAnalyzer
import com.kartikstudio.engine.KeyframeInpainter
import com.kartikstudio.engine.MaskRasterizer
import com.kartikstudio.engine.MaskRegion
import com.kartikstudio.engine.MediaInfo
import com.kartikstudio.engine.MusicDetectionConfig
import com.kartikstudio.engine.MusicDetectionReport
import com.kartikstudio.engine.MusicDetector
import com.kartikstudio.engine.ProcessingConfig
import com.kartikstudio.engine.ProcessingPipeline
import com.kartikstudio.engine.SpeechRequest
import com.kartikstudio.engine.VideoAnalysis
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import java.io.File

/**
 * Owns the whole "import -> analyse -> process -> export" flow.
 *
 * It lives in the Application object so a running export survives configuration changes and screen
 * rotation. Every decision it makes goes through the pure-JVM engine module, which is why the
 * expensive logic is unit-tested off-device.
 */
class StudioController(private val context: Context) {

    sealed class State {
        object Idle : State()
        data class Analysing(val stage: String, val fraction: Float) : State()
        data class Ready(
            val probe: MediaProbe.Probe,
            val analysis: VideoAnalysis,
            val music: MusicDetectionReport,
            val generatedCaptions: List<CaptionTrack>,
            val embeddedCaptions: List<CaptionTrack>,
            val loudnessDb: Float,
            val plan: ExportPlan,
            val audioGain: Float,
            val notes: List<String>,
        ) : State()

        data class Exporting(
            val stageIndex: Int,
            val stageName: String,
            val stageDetail: String,
            val overallFraction: Float,
            val plan: ExportPlan,
        ) : State()

        data class Done(val output: File, val warnings: List<String>) : State()
        data class Failed(val message: String, val stage: String?) : State()
    }

    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)

    var state: State = State.Idle
        private set

    var onStateChanged: ((State) -> Unit)? = null

    private var sourceFile: File? = null
    private var exportEngine: ExportEngine? = null
    private var cachedKeyframes: Pair<Long, Pair<List<com.kartikstudio.engine.InpaintKeyframe>, ByteArray>>? = null
    private var cachedAnalysis: Pair<Long, VideoAnalysis>? = null

    /** Keeps one ExoPlayer for preview, shared across the activity lifecycle. */
    val player: ExoPlayer by lazy {
        ExoPlayer.Builder(context).build()
    }

    fun load(uri: Uri, config: ProcessingConfig, runSpeech: Boolean) {
        publish(State.Analysing("Reading file", 0.02f))
        scope.launch {
            val file = copyToCache(uri)
            if (file == null) {
                publish(State.Failed("Could not read the selected file.", null))
                return@launch
            }
            sourceFile = file
            cachedKeyframes = null
            cachedAnalysis = null

            val probe = MediaProbe.probeFile(file)
            if (probe == null) {
                publish(State.Failed("Unsupported or unreadable media file.", null))
                return@launch
            }

            val notes = ArrayList<String>()
            val embedded = when (val result = CaptionExtractor.extractFile(file)) {
                is CaptionExtractor.Result.Tracks -> result.tracks.also {
                    notes.add("Found ${it.size} embedded caption track(s).")
                }
                is CaptionExtractor.Result.Unsupported -> emptyList<CaptionTrack>().also {
                    notes.add("Embedded subtitles: ${result.reason}")
                }
                CaptionExtractor.Result.None -> emptyList()
            }

            publish(State.Analysing("Measuring exposure & sharpness", 0.15f))
            val analysis = analyseVideo(file, probe)

            var musicReport = MusicDetectionReport(emptyList(), 0, 0f, 0f, 0f)
            var loudnessDb = Float.NEGATIVE_INFINITY
            var generated = emptyList<CaptionTrack>()

            if (probe.hasAudio) {
                publish(State.Analysing("Scanning audio for music", 0.35f))
                val pcm = AudioPcmExtractor.extractFile(file)
                if (pcm == null) {
                    notes.add("The audio track could not be decoded, so audio analysis was skipped.")
                } else {
                    val mono = pcm.toMonoFloat()
                    loudnessDb = AudioEnhancer.rmsDb(pcm.pcm16)
                    val descriptors = MusicDetector.describe(mono, pcm.sampleRate, config.music.hopMs)
                    musicReport = MusicDetector.detect(descriptors, config.music)

                    if (runSpeech && config.captions.enabled &&
                        config.captions.sourceMode != com.kartikstudio.engine.CaptionSourceMode.BURNED_IN_ONLY
                    ) {
                        publish(State.Analysing("Generating captions on-device", 0.6f))
                        MediaVolume.ensureAudible(context)
                        val recognizer = SpeechRecognizerImpl(context)
                        generated = withContext(Dispatchers.Main) {
                            CaptionPipeline.generate(
                                recognizer, mono, pcm.sampleRate, config.captions.languages
                            )
                        }
                        recognizer.lastError?.let { notes.add("Speech recognition: $it") }
                        if (generated.isEmpty() && embedded.isEmpty()) {
                            notes.add(
                                "Captions could not be generated on this device. Embedded captions " +
                                    "are used when present; otherwise export without captions."
                            )
                        }
                    }
                }
            }

            publish(State.Analysing("Building the processing plan", 0.9f))
            val plan = buildPlan(probe, analysis, musicReport, generated, embedded, config, null)
            val gain = if (loudnessDb.isFinite()) {
                AudioEnhancer.gainForTarget(loudnessDb, config.audio.loudnessTargetDb)
            } else {
                1f
            }

            publish(
                State.Ready(
                    probe = probe,
                    analysis = analysis,
                    music = musicReport,
                    generatedCaptions = generated,
                    embeddedCaptions = embedded,
                    loudnessDb = loudnessDb,
                    plan = plan,
                    audioGain = gain,
                    notes = notes,
                )
            )
        }
    }

    /** Recomputes the plan when the user changes a switch (no re-analysis needed). */
    fun replan(config: ProcessingConfig, replacementName: String?) {
        val current = state as? State.Ready ?: return
        val plan = buildPlan(
            current.probe, current.analysis, current.music,
            current.generatedCaptions, current.embeddedCaptions, config, replacementName,
        )
        publish(
            current.copy(
                plan = plan,
                audioGain = if (current.loudnessDb.isFinite()) {
                    AudioEnhancer.gainForTarget(current.loudnessDb, config.audio.loudnessTargetDb)
                } else 1f,
            )
        )
    }

    fun export(config: ProcessingConfig, replacementName: String?, output: File) {
        val ready = state as? State.Ready ?: return
        val file = sourceFile ?: return
        val plan = buildPlan(
            ready.probe, ready.analysis, ready.music,
            ready.generatedCaptions, ready.embeddedCaptions, config, replacementName,
        )
        publish(State.Exporting(0, "Preparing", "inpainting watermark patches", 0f, plan))

        scope.launch {
            val keyframes = if (config.watermark.isEnabled) prepareWatermark(file, ready.probe, config) else null
            withContext(Dispatchers.Main) {
                val engine = ExportEngine(context)
                exportEngine = engine
                engine.export(
                    input = file,
                    output = output,
                    plan = plan,
                    config = config,
                    watermarkPatches = keyframes?.first ?: emptyList(),
                    watermarkCoverage = keyframes?.second,
                    watermarkSize = MediaProbe.patchSize(ready.probe),
                    audioGain = ready.audioGain,
                    listener = object : ExportEngine.Listener {
                        override fun onProgress(progress: ExportEngine.Progress) {
                            publish(
                                State.Exporting(
                                    progress.stageIndex,
                                    progress.stageName,
                                    progress.stageDetail,
                                    progress.overallFraction,
                                    plan,
                                )
                            )
                        }

                        override fun onCompleted(output: File, warnings: List<String>) {
                            publish(State.Done(output, warnings))
                        }

                        override fun onFailed(error: androidx.media3.transformer.ExportException, stageName: String) {
                            publish(State.Failed(describeExportError(error), stageName))
                        }

                        override fun onCancelled() {
                            publish(State.Ready(
                                ready.probe, ready.analysis, ready.music,
                                ready.generatedCaptions, ready.embeddedCaptions,
                                ready.loudnessDb, plan, ready.audioGain, ready.notes,
                            ))
                        }
                    },
                )
            }
        }
    }

    fun cancelExport() {
        exportEngine?.cancel()
    }

    private fun buildPlan(
        probe: MediaProbe.Probe,
        analysis: VideoAnalysis,
        music: MusicDetectionReport,
        generated: List<CaptionTrack>,
        embedded: List<CaptionTrack>,
        config: ProcessingConfig,
        replacementName: String?,
    ): ExportPlan {
        val media = probe.toMediaInfo(embedded)
        val captions = if (config.captions.enabled) {
            CaptionPipeline.buildTracks(config.captions, embedded, generated)
        } else {
            emptyList()
        }
        return ProcessingPipeline.plan(config, media, analysis, music, captions, replacementName)
    }

    private fun analyseVideo(file: File, probe: MediaProbe.Probe): VideoAnalysis {
        val retriever = MediaMetadataRetriever()
        return try {
            retriever.setDataSource(file.absolutePath)
            val width = probe.displayWidth
            val height = probe.displayHeight
            val stats = ArrayList<Pair<Long, com.kartikstudio.engine.FrameStats>>()
            val step = (probe.durationMs / SAMPLES).coerceAtLeast(250L)
            var timestamp = 0L
            while (timestamp < probe.durationMs) {
                val bitmap = retriever.getFrameAtTime(
                    timestamp * 1000L, MediaMetadataRetriever.OPTION_CLOSEST_SYNC
                )
                if (bitmap != null) {
                    val pixels = IntArray(bitmap.width * bitmap.height)
                    bitmap.getPixels(pixels, 0, bitmap.width, 0, 0, bitmap.width, bitmap.height)
                    bitmap.recycle()
                    stats.add(timestamp to FrameAnalyzer.analyze(pixels, width.coerceAtLeast(1), height.coerceAtLeast(1)))
                }
                timestamp += step
            }
            FrameAnalyzer.aggregate(stats)
        } catch (error: Exception) {
            VideoAnalysis.UNKNOWN
        } finally {
            runCatching { retriever.release() }
        }
    }

    private suspend fun prepareWatermark(
        file: File,
        probe: MediaProbe.Probe,
        config: ProcessingConfig,
    ): Pair<List<com.kartikstudio.engine.InpaintKeyframe>, ByteArray>? {
        val (patchWidth, patchHeight) = MediaProbe.patchSize(probe)
        val regions: List<MaskRegion> = config.watermark.activeRegions()
        if (regions.isEmpty()) return null
        val retriever = MediaMetadataRetriever()
        return try {
            retriever.setDataSource(file.absolutePath)
            val inpainter = KeyframeInpainter(
                regions = regions,
                width = patchWidth,
                height = patchHeight,
                durationMs = probe.durationMs,
                keyframeIntervalMs = config.watermark.keyframeIntervalMs,
            )
            val sampler = FrameSamplerImpl(retriever, patchWidth, patchHeight)
            val keyframes = withContext(Dispatchers.IO) { inpainter.buildKeyframes(sampler) }
            if (keyframes.isEmpty()) null else keyframes to MaskRasterizer.rasterize(regions, patchWidth, patchHeight)
        } catch (error: Exception) {
            null
        } finally {
            runCatching { retriever.release() }
        }
    }

    private fun copyToCache(uri: Uri): File? {
        return try {
            val directory = File(context.cacheDir, "source").apply { mkdirs() }
            val target = File(directory, "input_${System.currentTimeMillis()}.mp4")
            val stream = context.contentResolver.openInputStream(uri) ?: return null
            stream.use { input ->
                target.outputStream().use { output -> input.copyTo(output) }
            }
            target
        } catch (error: Exception) {
            null
        }
    }

    private fun describeExportError(error: androidx.media3.transformer.ExportException): String = when (error.errorCode) {
        androidx.media3.transformer.ExportException.ERROR_CODE_DECODING_FORMAT_UNSUPPORTED ->
            "This device cannot decode the video's format."
        androidx.media3.transformer.ExportException.ERROR_CODE_ENCODING_FORMAT_UNSUPPORTED ->
            "This device has no encoder for H.264/AAC at this resolution."
        androidx.media3.transformer.ExportException.ERROR_CODE_IO_FILE_NOT_FOUND ->
            "The source file disappeared during export."
        androidx.media3.transformer.ExportException.ERROR_CODE_IO_NO_PERMISSION ->
            "Storage permission was denied for the output location."
        androidx.media3.transformer.ExportException.ERROR_CODE_DECODER_INIT_FAILED ->
            "This device could not start the video decoder."
        androidx.media3.transformer.ExportException.ERROR_CODE_ENCODER_INIT_FAILED ->
            "This device could not start the H.264/AAC encoder."
        androidx.media3.transformer.ExportException.ERROR_CODE_VIDEO_FRAME_PROCESSING_FAILED ->
            "A video effect failed while rendering a frame."
        androidx.media3.transformer.ExportException.ERROR_CODE_AUDIO_PROCESSING_FAILED ->
            "An audio effect failed while rendering."
        androidx.media3.transformer.ExportException.ERROR_CODE_DECODING_FAILED ->
            "The source video could not be decoded."
        androidx.media3.transformer.ExportException.ERROR_CODE_ENCODING_FAILED ->
            "The video could not be re-encoded."
        androidx.media3.transformer.ExportException.ERROR_CODE_MUXING_FAILED ->
            "The final MP4 could not be written."
        else -> error.message ?: "Export failed (code ${error.errorCode})."
    }

    private fun publish(newState: State) {
        state = newState
        onStateChanged?.invoke(newState)
    }

    private companion object {
        const val SAMPLES = 8
    }
}
