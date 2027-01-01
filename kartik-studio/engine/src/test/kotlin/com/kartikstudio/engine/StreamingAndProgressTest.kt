package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class StreamingAndProgressTest {

    @Test
    fun `streaming collector matches batch description exactly`() {
        val signal = TestSignals.mix(
            TestSignals.sine(220f, 4_000, 16_000, 0.3f),
            TestSignals.sine(330f, 4_000, 16_000, 0.3f),
        )
        val batch = MusicDetector.describe(signal, 16_000, 250)

        val collector = MusicDetector.DescriptorCollector(16_000, 250)
        var offset = 0
        val chunk = 977 // deliberately not a multiple of the hop size
        while (offset < signal.size) {
            val count = minOf(chunk, signal.size - offset)
            collector.accept(signal, offset, count)
            offset += count
        }
        val streamed = collector.finish()

        assertEquals(batch.size, streamed.size)
        for (i in batch.indices) {
            assertEquals("timestamp mismatch at $i", batch[i].timestampMs, streamed[i].timestampMs)
            assertEquals("peak count mismatch at $i", batch[i].peakCount, streamed[i].peakCount)
            assertEquals(batch[i].harmonicRatio, streamed[i].harmonicRatio, 1e-4f)
            assertEquals(batch[i].spectralFlux, streamed[i].spectralFlux, 1e-4f)
        }
    }

    @Test
    fun `streaming detection of a chord matches the batch result`() {
        val chord = TestSignals.sine(300f, 5_000, 16_000, 0.4f)
        val batch = MusicDetector.detect(
            MusicDetector.describe(chord, 16_000, 250), MusicDetectionConfig()
        )
        val collector = MusicDetector.DescriptorCollector(16_000, 250)
        collector.accept(chord)
        val streamed = MusicDetector.detect(collector.finish(), MusicDetectionConfig())
        assertEquals(batch.regions.size, streamed.regions.size)
    }

    @Test
    fun `stage index follows the weighted plan`() {
        val plan = ProcessingPipeline.plan(
            config = ProcessingConfig(watermark = WatermarkConfig(preset = WatermarkMaskPreset.TOP_RIGHT)),
            media = MediaInfo(30_000, 1080, 1920, hasAudio = true),
            analysis = VideoAnalysis.UNKNOWN,
            musicReport = MusicDetectionReport(
                listOf(SuspectRegion(1_000, 5_000, 0.8f, listOf("x"))), 40, 0.5f, 0.25f, 4f
            ),
            captionTracks = listOf(
                CaptionTrack(
                    CaptionLanguage.HINGLISH,
                    listOf(CaptionCue(0, 1000, "hi", CaptionLanguage.HINGLISH)),
                    CaptionTrack.Origin.GENERATED,
                )
            ),
            replacementTrackName = null,
        )
        assertEquals(0, plan.stageIndexFor(0f))
        assertEquals(plan.stages.size - 1, plan.stageIndexFor(1f))
        var previous = 0
        for (step in 0..20) {
            val index = plan.stageIndexFor(step / 20f)
            assertTrue("stage index must not go backwards", index >= previous)
            assertTrue("stage index out of range", index in plan.stages.indices)
            previous = index
        }
    }
}
