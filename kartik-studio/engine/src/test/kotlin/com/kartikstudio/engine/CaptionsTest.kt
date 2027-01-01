package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

class CaptionsTest {

    private val hindiTrack = CaptionTrack(
        language = CaptionLanguage.HINDI,
        cues = listOf(CaptionCue(0, 2_000, "कैसे हो आप", CaptionLanguage.HINDI)),
        origin = CaptionTrack.Origin.GENERATED,
    )
    /** Stands for captions that were already inside the container. */
    private val englishTrack = CaptionTrack(
        language = CaptionLanguage.ENGLISH,
        cues = listOf(CaptionCue(0, 2_000, "How are you", CaptionLanguage.ENGLISH)),
        origin = CaptionTrack.Origin.EMBEDDED,
    )

    @Test
    fun `romanizer converts devanagari to readable hinglish`() {
        assertEquals("kaise ho aap", DevanagariRomanizer.romanize("कैसे हो आप"))
        assertEquals("namaste", DevanagariRomanizer.romanize("नमस्ते"))
        assertEquals("bhaarat", DevanagariRomanizer.romanize("भारत"))
    }

    @Test
    fun `romanizer leaves latin text untouched`() {
        assertEquals("Hello dosto", DevanagariRomanizer.romanize("Hello dosto"))
        assertEquals("Subscribe karo 100%", DevanagariRomanizer.romanize("Subscribe karo 100%"))
    }

    @Test
    fun `hindi and hinglish come from the same recognition pass`() {
        val engine = SpeechRecognizerEngine {
            listOf(
                SpeechSegment(0, 2_000, "कैसे हो आप", CaptionLanguage.HINDI),
            )
        }
        val tracks = CaptionPipeline.generate(
            engine,
            samples = FloatArray(1024),
            sampleRate = 16_000,
            languages = listOf(CaptionLanguage.HINDI, CaptionLanguage.ENGLISH, CaptionLanguage.HINGLISH),
        )
        // Only Hindi is routed to the recogniser; Hinglish is derived from it.
        assertEquals(1, tracks.count { it.language == CaptionLanguage.HINDI })
        assertTrue(tracks.none { it.language == CaptionLanguage.HINGLISH })

        val built = CaptionPipeline.buildTracks(
            CaptionConfig(),
            embedded = emptyList(),
            generated = tracks,
        )
        val hinglish = built.firstOrNull { it.language == CaptionLanguage.HINGLISH }
        assertNotNull("hinglish must be derived from the hindi track", hinglish)
        assertEquals("kaise ho aap", hinglish!!.cues.single().text)
    }

    @Test
    fun `all three requested languages are produced`() {
        val engine = SpeechRecognizerEngine { request ->
            if (request.candidateLanguages.contains(CaptionLanguage.HINDI)) {
                listOf(SpeechSegment(0, 1_500, "नमस्ते दोस्तों", CaptionLanguage.HINDI))
            } else {
                listOf(SpeechSegment(0, 1_500, "Hello friends", CaptionLanguage.ENGLISH))
            }
        }
        val generated = CaptionPipeline.generate(
            engine, FloatArray(1024), 16_000,
            listOf(CaptionLanguage.HINDI, CaptionLanguage.ENGLISH, CaptionLanguage.HINGLISH),
        )
        val tracks = CaptionPipeline.buildTracks(CaptionConfig(), emptyList(), generated)
        assertEquals(3, tracks.size)
        assertEquals(
            setOf(CaptionLanguage.HINDI, CaptionLanguage.ENGLISH, CaptionLanguage.HINGLISH),
            tracks.map { it.language }.toSet(),
        )
    }

    @Test
    fun `embedded captions are used when generated ones are missing`() {
        // The default mode prefers embedded captions when the file has them.
        val tracks = CaptionPipeline.buildTracks(
            CaptionConfig(languages = listOf(CaptionLanguage.ENGLISH)),
            embedded = listOf(englishTrack),
            generated = emptyList(),
        )
        assertEquals(1, tracks.size)
        assertEquals(CaptionTrack.Origin.EMBEDDED, tracks.single().origin)

        // PREFER_GENERATED flips the priority when generated captions exist.
        val generated = CaptionTrack(
            CaptionLanguage.ENGLISH,
            listOf(CaptionCue(0, 1_000, "How are you doing", CaptionLanguage.ENGLISH)),
            CaptionTrack.Origin.GENERATED,
        )
        val preferred = CaptionPipeline.buildTracks(
            CaptionConfig(
                sourceMode = CaptionSourceMode.PREFER_GENERATED,
                languages = listOf(CaptionLanguage.ENGLISH),
            ),
            embedded = listOf(englishTrack),
            generated = listOf(generated),
        )
        assertEquals(CaptionTrack.Origin.GENERATED, preferred.single().origin)
    }

    @Test
    fun `burned in mode ignores generated captions`() {
        val tracks = CaptionPipeline.buildTracks(
            CaptionConfig(sourceMode = CaptionSourceMode.BURNED_IN_ONLY, languages = listOf(CaptionLanguage.ENGLISH)),
            embedded = emptyList(),
            generated = listOf(englishTrack),
        )
        assertTrue(tracks.isEmpty())
    }

    @Test
    fun `disabled captions produce nothing`() {
        val tracks = CaptionPipeline.buildTracks(
            CaptionConfig(enabled = false),
            embedded = listOf(englishTrack),
            generated = listOf(hindiTrack),
        )
        assertTrue(tracks.isEmpty())
    }

    @Test
    fun `wrapping respects the configured line count`() {
        val lines = CaptionPipeline.wrap(
            "ye ek lambi line hai jo screen par teen lines me tutegi",
            maxWidth = 10f,
            maxLines = 3,
        ) { it.length.toFloat() }
        assertEquals(3, lines.size)
        assertTrue(lines.all { it.length <= 12 })
    }

    @Test
    fun `srt and vtt round trip`() {
        val cues = listOf(
            CaptionCue(0, 1_500, "kaise ho aap", CaptionLanguage.HINGLISH),
            CaptionCue(1_500, 3_250, "main theek hoon", CaptionLanguage.HINGLISH),
        )
        val srt = SubtitleFormats.toSrt(cues)
        assertTrue(srt.startsWith("1\n00:00:00,000 --> 00:00:01,500"))
        val parsed = SubtitleFormats.parse(srt, CaptionLanguage.HINGLISH)
        assertEquals(2, parsed.size)
        assertEquals(cues[1].text, parsed[1].text)
        assertEquals(cues[1].startMs, parsed[1].startMs)

        val vtt = SubtitleFormats.toVtt(cues)
        assertTrue(vtt.startsWith("WEBVTT"))
        assertEquals(cues[0].text, SubtitleFormats.parse(vtt, CaptionLanguage.HINGLISH)[0].text)
    }

    @Test
    fun `time formatting pads correctly`() {
        assertEquals("01:02:03,004", SubtitleFormats.formatTime(3_723_004, ','))
        assertEquals("00:00:00.000", SubtitleFormats.formatTime(0, '.'))
    }
}
