package com.kartikstudio.app

import android.Manifest
import android.content.Intent
import android.content.pm.PackageManager
import android.net.Uri
import android.os.Bundle
import android.widget.Toast
import androidx.activity.result.contract.ActivityResultContracts
import androidx.annotation.OptIn
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import androidx.media3.common.MediaItem
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.PlayerView
import com.kartikstudio.app.databinding.ActivityMainBinding
import com.kartikstudio.engine.AudioEnhancement
import com.kartikstudio.engine.CaptionConfig
import com.kartikstudio.engine.CaptionLanguage
import com.kartikstudio.engine.CaptionSourceMode
import com.kartikstudio.engine.MusicAction
import com.kartikstudio.engine.MusicDetectionConfig
import com.kartikstudio.engine.ProcessingConfig
import com.kartikstudio.engine.VideoFilterPreset
import com.kartikstudio.engine.WatermarkConfig
import com.kartikstudio.engine.WatermarkMaskPreset
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

/**
 * The single-screen KARTIK STUDIO UI: import a video, preview it, let the app analyse it, toggle
 * the processing stages, run the export and open/share the result.
 *
 * All processing decisions come from [StudioController] and the pure-JVM engine; this activity only
 * collects input and renders state.
 */
@OptIn(UnstableApi::class)
class MainActivity : AppCompatActivity() {

    private lateinit var binding: ActivityMainBinding
    private lateinit var controller: StudioController
    private var player: ExoPlayer? = null

    private var filterPreset = VideoFilterPreset.AUTO
    private var musicAction = MusicAction.MUTE
    private var watermarkPreset = WatermarkMaskPreset.TOP_RIGHT
    private var audioEnabled = true
    private var captionsEnabled = true
    private var musicProtectionEnabled = true
    private var watermarkEnabled = true
    private var captionLanguage = CaptionLanguage.HINGLISH
    private var sourceMode = CaptionSourceMode.PREFER_GENERATED
    private var speechRequested = true
    private var selectedUri: Uri? = null

    private val pickVideo = registerForActivityResult(ActivityResultContracts.OpenDocument()) { uri ->
        uri ?: return@registerForActivityResult
        onVideoPicked(uri)
    }

    private val requestAudio = registerForActivityResult(ActivityResultContracts.RequestPermission()) { granted ->
        if (granted) {
            startAnalysis()
        } else {
            toast("Microphone permission denied: captions will be generated only if the file has embedded subtitles.")
            startAnalysis()
        }
    }

    private val requestNotifications = registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        binding = ActivityMainBinding.inflate(layoutInflater)
        setContentView(binding.root)
        controller = (application as KartikStudioApp).controller

        binding.buttonImport.setOnClickListener { pickVideo.launch(arrayOf("video/*")) }
        binding.buttonExport.setOnClickListener { startExport() }
        binding.buttonCancel.setOnClickListener { controller.cancelExport() }
        binding.buttonOpenResult.setOnClickListener { openResult() }
        binding.buttonShareResult.setOnClickListener { shareResult() }

        setupChoosers()

        controller.onStateChanged = { state -> runOnUiThread { render(state) } }
        render(controller.state)

        if (android.os.Build.VERSION.SDK_INT >= 33) {
            requestNotifications.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
    }

    override fun onStart() {
        super.onStart()
        if (player == null) {
            player = controller.player
            binding.playerView.player = player
        }
    }

    override fun onStop() {
        super.onStop()
        player?.pause()
    }

    override fun onDestroy() {
        controller.onStateChanged = null
        // The player is owned by the controller so a running export keeps playing; only detach it.
        binding.playerView.player = null
        super.onDestroy()
    }

    private fun setupChoosers() {
        binding.chipGroupFilter.setOnCheckedStateChangeListener { _, checkedIds ->
            filterPreset = when (checkedIds.firstOrNull()) {
                R.id.chipFilterAuto -> VideoFilterPreset.AUTO
                R.id.chipFilterVivid -> VideoFilterPreset.VIVID
                R.id.chipFilterCinematic -> VideoFilterPreset.CINEMATIC
                R.id.chipFilterBright -> VideoFilterPreset.BRIGHT
                R.id.chipFilterMono -> VideoFilterPreset.MONO
                else -> VideoFilterPreset.NONE
            }
            replan()
        }

        binding.chipGroupMusic.setOnCheckedStateChangeListener { _, checkedIds ->
            musicAction = when (checkedIds.firstOrNull()) {
                R.id.chipMusicMute -> MusicAction.MUTE
                R.id.chipMusicDuck -> MusicAction.DUCK
                R.id.chipMusicReplace -> MusicAction.REPLACE
                else -> MusicAction.NONE
            }
            replan()
        }

        binding.chipGroupWatermark.setOnCheckedStateChangeListener { _, checkedIds ->
            watermarkPreset = when (checkedIds.firstOrNull()) {
                R.id.chipWatermarkTopLeft -> WatermarkMaskPreset.TOP_LEFT
                R.id.chipWatermarkTopRight -> WatermarkMaskPreset.TOP_RIGHT
                R.id.chipWatermarkBottomLeft -> WatermarkMaskPreset.BOTTOM_LEFT
                R.id.chipWatermarkBottomRight -> WatermarkMaskPreset.BOTTOM_RIGHT
                R.id.chipWatermarkTopBand -> WatermarkMaskPreset.TOP_BAND
                R.id.chipWatermarkBottomBand -> WatermarkMaskPreset.BOTTOM_BAND
                else -> WatermarkMaskPreset.NONE
            }
            replan()
        }

        binding.chipGroupLanguage.setOnCheckedStateChangeListener { _, checkedIds ->
            captionLanguage = when (checkedIds.firstOrNull()) {
                R.id.chipLangHindi -> CaptionLanguage.HINDI
                R.id.chipLangEnglish -> CaptionLanguage.ENGLISH
                else -> CaptionLanguage.HINGLISH
            }
            replan()
        }

        binding.switchAudio.setOnCheckedChangeListener { _, checked -> audioEnabled = checked; replan() }
        binding.switchCaptions.setOnCheckedChangeListener { _, checked -> captionsEnabled = checked; replan() }
        binding.switchMusic.setOnCheckedChangeListener { _, checked -> musicProtectionEnabled = checked; replan() }
        binding.switchWatermark.setOnCheckedChangeListener { _, checked -> watermarkEnabled = checked; replan() }
        binding.switchSpeech.setOnCheckedChangeListener { _, checked -> speechRequested = checked }
        binding.sliderStrength.addOnChangeListener { _, value, _ ->
            binding.labelStrength.text = String.format(Locale.US, "Enhancement strength: %.0f%%", value * 100)
        }
        binding.sliderStrength.value = 0.7f
    }

    private fun currentConfig(): ProcessingConfig = ProcessingConfig(
        videoFilter = filterPreset,
        videoEnhanceStrength = binding.sliderStrength.value,
        audio = AudioEnhancement(enabled = audioEnabled),
        captions = CaptionConfig(
            enabled = captionsEnabled,
            sourceMode = sourceMode,
            languages = listOf(captionLanguage, CaptionLanguage.ENGLISH).distinct(),
        ),
        music = MusicDetectionConfig(enabled = musicProtectionEnabled),
        musicAction = if (musicProtectionEnabled) musicAction else MusicAction.NONE,
        watermark = WatermarkConfig(
            preset = if (watermarkEnabled) watermarkPreset else WatermarkMaskPreset.NONE,
        ),
    )

    private fun replan() {
        val config = currentConfig()
        controller.replan(config, null)
        binding.previewView.setRegions(config.watermark.activeRegions())
        binding.sliderStrength.isEnabled = true
    }

    private fun onVideoPicked(uri: Uri) {
        selectedUri = uri
        runCatching {
            contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        binding.playerView.player?.let { player ->
            player.setMediaItem(MediaItem.fromUri(uri))
            player.prepare()
            player.playWhenReady = false
        }
        speechRequested = true
        if (needsMicrophone()) {
            requestAudio.launch(Manifest.permission.RECORD_AUDIO)
        } else {
            startAnalysis()
        }
    }

    private fun needsMicrophone(): Boolean =
        ContextCompat.checkSelfPermission(this, Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED

    private fun startAnalysis() {
        val uri = selectedUri ?: return
        controller.load(uri, currentConfig(), speechRequested = speechRequested)
    }

    private fun startExport() {
        controller.state as? StudioController.State.Ready ?: return
        val directory = File(getExternalFilesDir(null), "exports").apply { mkdirs() }
        val stamp = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
        val output = File(directory, "KARTIK_STUDIO_$stamp.mp4")
        controller.export(currentConfig(), null, output)
    }

    private fun openResult() {
        val done = controller.state as? StudioController.State.Done ?: return
        val intent = Intent(Intent.ACTION_VIEW).apply {
            setDataAndType(androidx.core.content.FileProvider.getUriForFile(
                this@MainActivity, "${packageName}.fileprovider", done.output
            ), "video/mp4")
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        runCatching { startActivity(intent) }.onFailure { toast("No video player available.") }
    }

    private fun shareResult() {
        val done = controller.state as? StudioController.State.Done ?: return
        val uri = androidx.core.content.FileProvider.getUriForFile(
            this@MainActivity, "${packageName}.fileprovider", done.output
        )
        val intent = Intent(Intent.ACTION_SEND).apply {
            type = "video/mp4"
            putExtra(Intent.EXTRA_STREAM, uri)
            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
        }
        startActivity(Intent.createChooser(intent, "Share exported video"))
    }

    private fun render(state: StudioController.State) {
        when (state) {
            StudioController.State.Idle -> {
                binding.progressBar.visibility = android.view.View.GONE
                binding.statusText.text = getString(R.string.status_idle)
                binding.buttonExport.isEnabled = false
                binding.buttonCancel.visibility = android.view.View.GONE
            }
            is StudioController.State.Analysing -> {
                binding.progressBar.visibility = android.view.View.VISIBLE
                binding.progressBar.indeterminate = false
                binding.progressBar.progress = (state.fraction * 100).toInt()
                binding.statusText.text = "Analysing: ${state.stage}"
                binding.buttonExport.isEnabled = false
                binding.buttonCancel.visibility = android.view.View.GONE
            }
            is StudioController.State.Ready -> renderReady(state)
            is StudioController.State.Exporting -> {
                binding.progressBar.visibility = android.view.View.VISIBLE
                binding.progressBar.indeterminate = false
                binding.progressBar.progress = (state.overallFraction * 100).toInt()
                binding.statusText.text = String.format(
                    Locale.US, "%s — %s (%.0f%%)",
                    state.stageName, state.stageDetail, state.overallFraction * 100,
                )
                binding.buttonExport.isEnabled = false
                binding.buttonCancel.visibility = android.view.View.VISIBLE
                binding.stageList.text = buildString {
                    for ((index, stage) in state.plan.stages.withIndex()) {
                        if (!stage.enabled) continue
                        val marker = when {
                            index < state.stageIndex -> "✓"
                            index == state.stageIndex -> "▶"
                            else -> "•"
                        }
                        appendLine("$marker ${stage.name} — ${stage.detail}")
                    }
                }
            }
            is StudioController.State.Done -> {
                binding.progressBar.progress = 100
                binding.statusText.text = "Exported: ${state.output.name}"
                binding.buttonExport.isEnabled = true
                binding.buttonCancel.visibility = android.view.View.GONE
                binding.buttonOpenResult.visibility = android.view.View.VISIBLE
                binding.buttonShareResult.visibility = android.view.View.VISIBLE
                binding.stageList.text = state.warnings.joinToString("\n") { "• $it" }
            }
            is StudioController.State.Failed -> {
                binding.progressBar.visibility = android.view.View.GONE
                binding.statusText.text = "Failed${state.stage?.let { " in $it" } ?: ""}: ${state.message}"
                binding.buttonExport.isEnabled = true
                binding.buttonCancel.visibility = android.view.View.GONE
            }
        }
    }

    private fun renderReady(state: StudioController.State.Ready) {
        binding.progressBar.visibility = android.view.View.GONE
        binding.buttonExport.isEnabled = true
        binding.buttonCancel.visibility = android.view.View.GONE
        binding.buttonOpenResult.visibility = android.view.View.GONE
        binding.buttonShareResult.visibility = android.view.View.GONE
        binding.sliderStrength.isEnabled = true

        val analysis = state.analysis
        val music = state.music
        binding.mediaInfo.text = String.format(
            Locale.US,
            "%dx%d • %.1fs • %s • %s",
            state.probe.displayWidth,
            state.probe.displayHeight,
            state.probe.durationMs / 1000f,
            if (state.probe.hasAudio) "audio" else "no audio",
            if (state.probe.hasVideo) "video" else "audio only",
        )
        binding.analysisInfo.text = buildString {
            appendLine(String.format(
                Locale.US,
                "Exposure %.0f%% • contrast %.0f%% • saturation %.0f%% • sharpness %.0f%%",
                analysis.meanLuma * 100, analysis.contrast * 100,
                analysis.saturation * 100, analysis.sharpness * 100,
            ))
            appendLine(
                if (state.loudnessDb.isFinite()) {
                    String.format(
                        Locale.US, "Audio loudness %.1f dBFS → %.1f dB target",
                        state.loudnessDb, state.plan.audio.loudnessTargetDb,
                    )
                } else {
                    "Audio loudness unavailable"
                }
            )
            appendLine(
                if (music.hasRegions)
                    "Suspected music in ${music.regions.size} passage(s) " +
                        "(heuristic; offline copyright identification is not possible)"
                else "No music-like passages detected (heuristic)"
            )
            val captionLabel = state.plan.captionTracks
                .joinToString(", ") { it.language.displayName }
                .ifEmpty { "none" }
            appendLine("Captions: $captionLabel")
        }

        binding.stageList.text = buildString {
            for (stage in state.plan.stages) {
                appendLine("${if (stage.enabled) "✓" else "–"} ${stage.name} — ${stage.detail}")
            }
            if (state.notes.isNotEmpty()) {
                appendLine()
                state.notes.forEach { appendLine("• $it") }
            }
            if (state.plan.warnings.isNotEmpty()) {
                appendLine()
                state.plan.warnings.forEach { appendLine("! $it") }
            }
        }
        binding.statusText.text = getString(R.string.status_ready)
        binding.previewView.setRegions(state.plan.watermarkRegions)
    }

    private fun toast(message: String) {
        Toast.makeText(this, message, Toast.LENGTH_LONG).show()
    }
}
