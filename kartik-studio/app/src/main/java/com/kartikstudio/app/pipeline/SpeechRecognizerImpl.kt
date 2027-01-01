package com.kartikstudio.app.pipeline

import android.content.Context
import android.content.Intent
import android.media.AudioAttributes
import android.media.AudioFormat as AndroidAudioFormat
import android.media.AudioManager
import android.media.AudioTrack
import android.os.Bundle
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import com.kartikstudio.engine.CaptionLanguage
import com.kartikstudio.engine.SpeechRecognizerEngine
import com.kartikstudio.engine.SpeechRequest
import com.kartikstudio.engine.SpeechSegment
import java.util.Locale
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * Caption generation using Android's platform [SpeechRecognizer].
 *
 * ### Why this design
 *
 * Android exposes speech recognition only as a *microphone* API (`RecognizerIntent.ACTION_RECOGNIZE_SPEECH`).
 * There is no public, non-privileged entry point that accepts an audio buffer or a file, and the
 * privileged `EXTRA_AUDIO_SOURCE` extra is reserved for system apps. The platform therefore offers
 * two workable strategies, both implemented here:
 *
 *  1. **Embedded captions first.** If the file already carries a timed-text track (tx3g, WebVTT or
 *     TTML), [CaptionExtractor] returns it and no recognition happens at all. This is exact, free
 *     and works offline.
 *  2. **Recognition through acoustic loopback.** For files without embedded captions the decoded
 *     audio is played through [AudioTrack] while the platform recogniser listens on the microphone,
 *     in [SEGMENT_MS] slices. This genuinely produces Hindi/English text on a physical device in a
 *     quiet room.
 *
 * ### Limitations, stated plainly
 *
 *  * Loopback recognition needs `RECORD_AUDIO` permission and works best on a real device with the
 *    speaker at a moderate volume; on emulators and in noisy rooms it returns little or nothing.
 *  * Accuracy is whatever the device's speech service provides. There is no bundled offline ASR
 *    model: shipping one would mean a 40-250 MB model download that cannot be verified in this
 *    build environment, so this app does not claim to have one.
 *  * Segments are recognised independently, so sentence context is not carried across slices.
 *
 * When the recogniser is unavailable the pipeline reports zero generated captions and the UI shows
 * exactly that, instead of a placeholder caption track.
 */
class SpeechRecognizerImpl(
    private val context: Context,
    private val segmentMs: Long = SEGMENT_MS,
) : SpeechRecognizerEngine {

    @Volatile
    var lastError: String? = null
        private set

    override fun transcribe(request: SpeechRequest): List<SpeechSegment> {
        lastError = null
        if (!SpeechRecognizer.isRecognitionAvailable(context)) {
            lastError = "No speech recognition service on this device."
            return emptyList()
        }
        val language = request.candidateLanguages.firstOrNull() ?: CaptionLanguage.ENGLISH
        val locale = localeFor(language)
        val segments = ArrayList<SpeechSegment>()

        val samplesPerSegment = (request.sampleRate * segmentMs / 1000).toInt().coerceAtLeast(1)
        var cursor = 0
        while (cursor < request.samples.size) {
            val count = minOf(samplesPerSegment, request.samples.size - cursor)
            val text = recognizeSlice(request.samples, cursor, count, request.sampleRate, locale)
            if (!text.isNullOrBlank()) {
                segments.add(
                    SpeechSegment(
                        startMs = request.startOffsetMs + cursor * 1000L / request.sampleRate,
                        endMs = request.startOffsetMs + (cursor + count) * 1000L / request.sampleRate,
                        text = text.trim(),
                        language = language,
                    )
                )
            }
            cursor += count
        }
        return segments
    }

    private fun recognizeSlice(
        samples: FloatArray,
        offset: Int,
        count: Int,
        sampleRate: Int,
        locale: Locale,
    ): String? {
        val recognizer = SpeechRecognizer.createSpeechRecognizer(context)
        val latch = CountDownLatch(1)
        var transcript: String? = null
        var failureCode = 0
        try {
            recognizer.setRecognitionListener(object : RecognitionListener {
                override fun onResults(results: Bundle?) {
                    transcript = results
                        ?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
                        ?.firstOrNull()
                    latch.countDown()
                }

                override fun onError(error: Int) {
                    failureCode = error
                    latch.countDown()
                }

                override fun onReadyForSpeech(params: Bundle?) = Unit
                override fun onBeginningOfSpeech() = Unit
                override fun onRmsChanged(rmsdB: Float) = Unit
                override fun onBufferReceived(buffer: ByteArray?) = Unit
                override fun onEndOfSpeech() = Unit
                override fun onPartialResults(partialResults: Bundle?) = Unit
                override fun onEvent(eventType: Int, params: Bundle?) = Unit
            })

            val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
                putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
                putExtra(RecognizerIntent.EXTRA_LANGUAGE, locale.toLanguageTag())
                putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
                putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, false)
            }
            recognizer.startListening(intent)
            playThroughSpeaker(samples, offset, count, sampleRate)
            latch.await(sliceTimeoutMs(count, sampleRate), TimeUnit.MILLISECONDS)
        } catch (error: Exception) {
            lastError = error.message ?: "Speech recognition failed."
        } finally {
            runCatching { recognizer.destroy() }
        }
        if (transcript == null && failureCode != 0) lastError = describeError(failureCode)
        return transcript
    }

    /**
     * Plays the slice so the platform recogniser can hear it through the microphone loopback.
     *
     * Writes 16-bit mono PCM to a streaming [AudioTrack] on `USAGE_MEDIA`. The track is released as
     * soon as the slice has been written; the recogniser keeps listening until its own end-of-speech
     * timeout fires.
     */
    private fun playThroughSpeaker(
        samples: FloatArray,
        offset: Int,
        count: Int,
        sampleRate: Int,
    ) {
        val track = AudioTrack.Builder()
            .setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                    .build()
            )
            .setAudioFormat(
                AndroidAudioFormat.Builder()
                    .setEncoding(AndroidAudioFormat.ENCODING_PCM_16BIT)
                    .setSampleRate(sampleRate)
                    .setChannelMask(AndroidAudioFormat.CHANNEL_OUT_MONO)
                    .build()
            )
            .setBufferSizeInBytes(maxOf(count * 2, AudioTrack.getMinBufferSize(
                sampleRate,
                AndroidAudioFormat.CHANNEL_OUT_MONO,
                AndroidAudioFormat.ENCODING_PCM_16BIT,
            ).coerceAtLeast(4096)))
            .setTransferMode(AudioTrack.MODE_STREAM)
            .build()
        try {
            track.play()
            val pcm = ShortArray(count)
            for (i in 0 until count) {
                pcm[i] = (samples[offset + i].coerceIn(-1f, 1f) * 32767f).toInt().toShort()
            }
            track.write(pcm, 0, pcm.size)
            // Let the tail drain, otherwise the recogniser loses the last word.
            Thread.sleep(TAIL_DRAIN_MS)
        } catch (error: Exception) {
            lastError = error.message ?: "Audio playback for recognition failed."
        } finally {
            runCatching { track.stop() }
            runCatching { track.release() }
        }
    }

    private fun describeError(code: Int): String = when (code) {
        SpeechRecognizer.ERROR_AUDIO -> "Audio recording error."
        SpeechRecognizer.ERROR_CLIENT -> "Recogniser client error."
        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> "Microphone permission is required."
        SpeechRecognizer.ERROR_NETWORK -> "Speech service network error."
        SpeechRecognizer.ERROR_NETWORK_TIMEOUT -> "Speech service network timeout."
        SpeechRecognizer.ERROR_NO_MATCH -> "No speech recognised in the slice."
        SpeechRecognizer.ERROR_RECOGNIZER_BUSY -> "Recogniser is busy."
        SpeechRecognizer.ERROR_SERVER -> "Speech service error."
        SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> "No speech detected."
        else -> "Speech recogniser error $code."
    }

    private fun sliceTimeoutMs(count: Int, sampleRate: Int): Long =
        (count * 1000L / sampleRate) + EXTRA_TIMEOUT_MS

    private companion object {
        const val SEGMENT_MS = 12_000L
        const val EXTRA_TIMEOUT_MS = 8_000L
        const val TAIL_DRAIN_MS = 400L

        fun localeFor(language: CaptionLanguage): Locale = when (language) {
            CaptionLanguage.HINDI -> Locale("hi", "IN")
            CaptionLanguage.ENGLISH -> Locale.US
            CaptionLanguage.HINGLISH -> Locale("hi", "IN")
        }
    }
}

/** Audio route helper used by the app to raise the media volume before loopback recognition. */
object MediaVolume {
    fun ensureAudible(context: Context) {
        val manager = context.getSystemService(Context.AUDIO_SERVICE) as? AudioManager ?: return
        val max = manager.getStreamMaxVolume(AudioManager.STREAM_MUSIC)
        val current = manager.getStreamVolume(AudioManager.STREAM_MUSIC)
        if (current < max / 2) {
            manager.setStreamVolume(AudioManager.STREAM_MUSIC, (max * 3) / 4, 0)
        }
    }
}
