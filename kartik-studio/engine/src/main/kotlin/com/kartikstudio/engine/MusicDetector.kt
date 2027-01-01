package com.kartikstudio.engine

import kotlin.math.abs
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.roundToInt

/**
 * Per-hop audio descriptors produced by the detector's analysis front-end.
 *
 * @property timestampMs centre of the hop.
 * @property rmsDb loudness of the hop, dBFS.
 * @property spectralFlux mean absolute change of the log magnitude spectrum vs the previous hop.
 * @property harmonicRatio tonal energy / total energy (0..1).
 * @property peakCount number of prominent spectral peaks, an indicator of chords or melody.
 * @property centroid Hz, brightness of the spectrum.
 * @property tonality narrow peak energy / total energy, a noise-vs-tone discriminator.
 * @property peakPurity share of spectral peaks that persist from the previous hop.
 */
data class AudioDescriptor(
    val timestampMs: Long,
    val rmsDb: Float,
    val spectralFlux: Float,
    val harmonicRatio: Float,
    val peakCount: Int,
    val centroid: Float,
    /**
     * Share of spectral energy that sits in narrow peaks (magnitude > 4x the local mean).
     *
     * Tonal sounds (notes, chords, sung vowels) are peaky; broadband noise and fricatives spread
     * their energy evenly and score low. This is what separates music from hiss and cymbal noise.
     */
    val tonality: Float,
    /**
     * Fraction of this hop's spectral peaks that were also present (within one bin) in the previous
     * hop.
     *
     * Held notes and chords keep their partials at the same frequencies, so this is high (~1.0) for
     * music. Speech glides through pitches and syllabic noise reshuffles its peaks, so it stays low.
     */
    val peakPurity: Float,
)

/** Result of a protected-music scan. */
data class MusicDetectionReport(
    val regions: List<SuspectRegion>,
    val analysedHops: Int,
    val averageHarmonicRatio: Float,
    val averageFlux: Float,
    val averagePeakCount: Float,
    /** Honest summary of what this detector can and cannot know. */
    val method: String = METHOD_DESCRIPTION,
) {
    val hasRegions: Boolean get() = regions.isNotEmpty()

    companion object {
        const val METHOD_DESCRIPTION =
            "On-device heuristic (spectral harmonicity + onset flux). It flags music-like passages, " +
                "it does not identify copyrighted works."
    }
}

/**
 * Heuristic protector for copyrighted background music.
 *
 * **Limitation, stated plainly:** offline copyright *identification* is impossible without a
 * licensed fingerprint database (Shazam-style services are proprietary, and Content ID is
 * server-side). What this class does instead is detect passages whose spectral character matches
 * tonal, rhythmic music (high harmonic energy, steady onset flux, several simultaneous spectral
 * peaks) so that the caller can mute, duck or replace them. It will also flag held musical notes
 * in a voice (false positives), and it does not flag an unaccompanied beat without tonal content
 * (false negatives). The UI reports it as "suspected music".
 */
object MusicDetector {

    private const val FFT_SIZE = 1024
    private const val HISTORICAL_RMS_DB = -50f

    /** Below this share of peak energy a hop has no tonal content at all. */
    private const val MIN_TONALITY = 0.18f

    /** Below this share of persistent peaks a hop has no held partials either. */
    private const val MIN_PURITY = 0.5f

    // Weights sum to 1. Peak purity dominates because it is the feature that actually separates
    // sustained music from speech and from hiss; the others refine the confidence.
    private const val W_HARMONIC = 0.15f
    private const val W_FLUX = 0.10f
    private const val W_TONALITY = 0.15f
    private const val W_PURITY = 0.60f

    /** A peak counts as "the same partial" if it moved by at most this many FFT bins. */
    private const val PURITY_TOLERANCE_BINS = 1

    fun detect(descriptors: List<AudioDescriptor>, config: MusicDetectionConfig): MusicDetectionReport {
        if (descriptors.isEmpty()) {
            return MusicDetectionReport(emptyList(), 0, 0f, 0f, 0f)
        }
        val avgHarmonic = descriptors.map { it.harmonicRatio }.average().toFloat()
        val avgFlux = descriptors.map { it.spectralFlux }.average().toFloat()
        val avgPeaks = descriptors.map { it.peakCount.toFloat() }.average().toFloat()

        if (!config.enabled) {
            return MusicDetectionReport(emptyList(), descriptors.size, avgHarmonic, avgFlux, avgPeaks)
        }

        val activeRms = descriptors.filter { it.rmsDb > HISTORICAL_RMS_DB }
        val medianRms = if (activeRms.isEmpty()) HISTORICAL_RMS_DB else
            activeRms.map { it.rmsDb }.sorted()[activeRms.size / 2]

        val hops = ArrayList<Pair<AudioDescriptor, Float>>()
        for (d in descriptors) {
            val score = score(d, medianRms)
            hops.add(d to score)
        }

        // Smooth over three hops so a single bright consonant cannot open a region on its own.
        val smoothed = FloatArray(hops.size)
        for (i in hops.indices) {
            var acc = 0f
            var n = 0
            for (j in (i - 1)..(i + 1)) {
                if (j in hops.indices) { acc += hops[j].second; n++ }
            }
            smoothed[i] = acc / n
        }

        val rawRegions = ArrayList<LongRange>()
        var start = -1
        for (i in smoothed.indices) {
            val active = smoothed[i] >= config.threshold
            if (active && start < 0) start = i
            if (!active && start >= 0) {
                rawRegions.add(gapToRange(descriptors, start, i - 1, config.hopMs))
                start = -1
            }
        }
        if (start >= 0) rawRegions.add(gapToRange(descriptors, start, descriptors.size - 1, config.hopMs))

        val merged = mergeRegions(rawRegions, config.minRegionMs)
        val regions = merged.map { range ->
            val slice = descriptors.indices.filter {
                descriptors[it].timestampMs in range.first..range.last
            }
            val confidence = if (slice.isEmpty()) 0f else
                slice.map { smoothed[it] }.average().toFloat().coerceIn(0f, 1f)
            SuspectRegion(
                startMs = range.first,
                endMs = range.last,
                confidence = confidence,
                reasons = reasonsFor(slice.map { descriptors[it] }),
            )
        }

        return MusicDetectionReport(
            regions = regions,
            analysedHops = descriptors.size,
            averageHarmonicRatio = avgHarmonic,
            averageFlux = avgFlux,
            averagePeakCount = avgPeaks,
        )
    }

    private fun gapToRange(
        descriptors: List<AudioDescriptor>,
        firstIndex: Int,
        lastIndex: Int,
        hopMs: Long,
    ): LongRange {
        val start = (descriptors[firstIndex].timestampMs - hopMs / 2).coerceAtLeast(0L)
        val end = descriptors[lastIndex].timestampMs + hopMs / 2
        return start..end
    }

    private fun mergeRegions(ranges: List<LongRange>, minRegionMs: Long): List<LongRange> {
        if (ranges.isEmpty()) return emptyList()
        val merged = ArrayList<LongRange>()
        var current = ranges.first()
        for (i in 1 until ranges.size) {
            val next = ranges[i]
            if (next.first <= current.last + 300L) {
                current = current.first..maxOf(current.last, next.last)
            } else {
                merged.add(current)
                current = next
            }
        }
        merged.add(current)
        return merged.filter { it.last - it.first >= minRegionMs }
    }

    /** Combines harmonicity, onset flux and peak count into a 0..1 music-likelihood score. */
    private fun score(d: AudioDescriptor, medianRmsDb: Float): Float {
        // Quiet passages cannot be judged; treat near-silence as non-music.
        val loudnessGate = when {
            d.rmsDb <= HISTORICAL_RMS_DB -> return 0f
            d.rmsDb < medianRmsDb - 12f -> 0.35f
            else -> 1f
        }
        val harmonic = (d.harmonicRatio / 0.55f).coerceIn(0f, 1f)
        val flux = (d.spectralFlux / 0.35f).coerceIn(0f, 1f)
        val tonal = (d.tonality / 0.55f).coerceIn(0f, 1f)
        val purity = (d.peakPurity / 0.5f).coerceIn(0f, 1f)
        // Broadband noise can look "harmonic" to an autocorrelation every now and then, but it has
        // neither narrow spectral peaks nor stable partials. Both tests have to fail before a hop
        // is discarded: music under speech has stable peaks even when the speech moves its own.
        val broadbandNoise = d.tonality < MIN_TONALITY && d.peakPurity < MIN_PURITY
        val gate = if (broadbandNoise) 0f else 1f
        val score = W_HARMONIC * harmonic + W_FLUX * flux + W_TONALITY * tonal + W_PURITY * purity
        return (score * loudnessGate * gate).coerceIn(0f, 1f)
    }

    private fun reasonsFor(descriptors: List<AudioDescriptor>): List<String> {
        if (descriptors.isEmpty()) return emptyList()
        val reasons = ArrayList<String>()
        val harmonic = descriptors.map { it.harmonicRatio }.average()
        val flux = descriptors.map { it.spectralFlux }.average()
        val purity = descriptors.map { it.peakPurity }.average()
        val tonality = descriptors.map { it.tonality }.average()
        if (harmonic >= 0.42f) reasons.add("sustained harmonic (tonal) energy")
        if (flux >= 0.22f) reasons.add("steady rhythmic onset flux")
        if (purity >= 0.5f) reasons.add("stable spectral peaks held across hops")
        if (tonality >= 0.3f) reasons.add("narrow spectral peaks typical of notes/chords")
        return reasons
    }

    /**
     * Streaming descriptor collector.
     *
     * Export paths cannot hold a whole audio track in memory, so descriptors are produced chunk by
     * chunk as the decoder feeds PCM in. [collector] returns exactly the same descriptors as
     * [describe] would for the concatenated signals.
     */
    class DescriptorCollector(private val sampleRate: Int, private val hopMs: Long) {

        // The analysis window is the hop itself, so it must stay long enough for a meaningful
        // spectrum even when the caller asks for a short hop at a low sample rate.
        private val hopSamples = (sampleRate * hopMs / 1000.0).roundToInt().coerceAtLeast(MIN_HOP_SAMPLES)
        private val window = FloatArray(FFT_SIZE) {
            (0.5 - 0.5 * kotlin.math.cos(2.0 * Math.PI * it / (FFT_SIZE - 1))).toFloat()
        }
        private val previousSpectrum = FloatArray(FFT_SIZE / 2)
        private val carry = FloatArray(hopSamples)
        private var carrySize = 0
        private var consumedSamples = 0L
        private val output = ArrayList<AudioDescriptor>()

        /**
         * Rolling analysis window. The spectrum needs FFT_SIZE samples to be meaningful, while the
         * hop only decides how often a descriptor is produced, so the window keeps its own history.
         */
        private val analysisWindow = FloatArray(FFT_SIZE)
        private var analysisSize = 0

        /** Peak bins of the previous hop, used to measure how stable the partials are. */
        private var previousPeakBins: IntArray = IntArray(0)

        fun accept(samples: FloatArray, offset: Int = 0, length: Int = samples.size - offset) {
            var read = 0
            while (read < length) {
                val needed = hopSamples - carrySize
                val take = minOf(needed, length - read)
                System.arraycopy(samples, offset + read, carry, carrySize, take)
                carrySize += take
                read += take
                if (carrySize == hopSamples) {
                    emit()
                    carrySize = 0
                }
            }
        }

        fun finish(): List<AudioDescriptor> = output

        /** Appends the current hop to the analysis window and returns a copy of it. */
        private fun slidingAnalysis(): FloatArray {
            val incoming = minOf(hopSamples, FFT_SIZE)
            if (analysisSize + incoming <= FFT_SIZE) {
                System.arraycopy(carry, 0, analysisWindow, analysisSize, incoming)
                analysisSize += incoming
            } else {
                // Slide: drop the oldest samples, append the new ones at the tail.
                val shift = analysisSize + incoming - FFT_SIZE
                System.arraycopy(analysisWindow, shift, analysisWindow, 0, analysisSize - shift)
                System.arraycopy(carry, 0, analysisWindow, analysisSize - shift, incoming)
                analysisSize = FFT_SIZE
            }
            return analysisWindow
        }

        private companion object {
            const val MIN_HOP_SAMPLES = 256
        }

        private fun emit() {
            val hop = carry.copyOf(hopSamples)
            var sumSq = 0.0
            for (value in hop) sumSq += value * value
            val rms = kotlin.math.sqrt(sumSq / hopSamples)
            val rmsDb = if (rms <= 1e-9) -120f else (20.0 * log10(rms)).toFloat()
            // slidingAnalysis() appends this hop to the window, so it must be called exactly once.
            val analysis = slidingAnalysis()
            val harmony = Autocorrelation.harmonicity(analysis, sampleRate)

            // Complex pairs need two floats per bin, so the interleaved buffer is 2 * FFT_SIZE.
            val buffer = FloatArray(2 * FFT_SIZE)
            for (i in 0 until FFT_SIZE) {
                buffer[2 * i] = analysis[i] * window[i]
            }
            // Transform in place: without this the "magnitudes" below are just time-domain samples.
            Fft.forward(buffer)
            val magnitudes = FloatArray(FFT_SIZE / 2)
            for (k in 1 until FFT_SIZE / 2) {
                val re = buffer[2 * k]
                val im = buffer[2 * k + 1]
                magnitudes[k] = kotlin.math.sqrt(re * re + im * im)
            }

            val flux = spectralFlux(magnitudes, previousSpectrum)
            val peaks = peakCount(magnitudes)
            val centroid = centroid(magnitudes, sampleRate)
            val tonal = tonality(magnitudes)
            val currentPeaks = peakBins(magnitudes)
            val purity = peakPurity(currentPeaks, previousPeakBins)
            previousPeakBins = currentPeaks
            System.arraycopy(magnitudes, 0, previousSpectrum, 0, FFT_SIZE / 2)

            val timestampMs = consumedSamples * 1000L / sampleRate + hopSamples * 500L / sampleRate
            consumedSamples += hopSamples
            output.add(
                AudioDescriptor(
                    timestampMs = timestampMs,
                    rmsDb = rmsDb,
                    spectralFlux = flux,
                    harmonicRatio = harmony,
                    peakCount = peaks,
                    centroid = centroid,
                    tonality = tonal,
                    peakPurity = purity,
                )
            )
        }
    }

    /**
     * Turns a mono PCM buffer into [AudioDescriptor]s.
     *
     * @param pcm mono float samples in -1..1.
     * @param sampleRate PCM sample rate.
     * @param hopMs analysis hop; it must match the value in the config passed to [detect].
     */
    fun describe(pcm: FloatArray, sampleRate: Int, hopMs: Long): List<AudioDescriptor> {
        val collector = DescriptorCollector(sampleRate, hopMs)
        collector.accept(pcm)
        return collector.finish()
    }

    private fun spectralFlux(current: FloatArray, previous: FloatArray): Float {
        var sum = 0f
        var count = 0
        for (k in 1 until current.size) {
            val a = log10((current[k] + 1e-6f).toDouble()).toFloat()
            val b = log10((previous[k] + 1e-6f).toDouble()).toFloat()
            sum += abs(a - b)
            count++
        }
        return if (count == 0) 0f else (sum / count).coerceIn(0f, 2f)
    }

    /**
     * Share of the spectral energy that lives in narrow peaks.
     *
     * The local baseline is a moving average over +/- 8 bins; anything more than four times that
     * baseline counts as a peak. White noise stays under ~0.1, a sine or a chord goes above ~0.7.
     */
    private fun tonality(magnitudes: FloatArray): Float {
        val size = magnitudes.size
        if (size < 32) return 0f
        var total = 0.0
        var peakEnergy = 0.0
        for (k in 2 until size - 1) {
            val value = magnitudes[k]
            val energy = value * value
            total += energy
            var baseline = 0f
            var count = 0
            for (j in maxOf(1, k - 8)..minOf(size - 1, k + 8)) {
                baseline += magnitudes[j]
                count++
            }
            val mean = if (count == 0) 0f else baseline / count
            if (value > mean * 4f && value > magnitudes[k - 1] && value >= magnitudes[k + 1]) {
                peakEnergy += energy
            }
        }
        if (total <= 1e-9) return 0f
        return (peakEnergy / total).toFloat().coerceIn(0f, 1f)
    }

    /**
     * Bins that hold a prominent local maximum.
     *
     * A peak has to clear 15% of the loudest bin in the frame, and peaks closer than three bins
     * apart are merged so a window main lobe is not counted twice.
     */
    private fun peakBins(magnitudes: FloatArray): IntArray {
        var max = 0f
        for (value in magnitudes) if (value > max) max = value
        if (max <= 1e-9f) return IntArray(0)
        val threshold = max * 0.15f
        val bins = ArrayList<Int>()
        for (k in 2 until magnitudes.size - 1) {
            val value = magnitudes[k]
            if (value > threshold && value > magnitudes[k - 1] && value >= magnitudes[k + 1]) {
                if (bins.isNotEmpty() && k - bins[bins.size - 1] < 3) continue
                bins.add(k)
            }
        }
        return bins.toIntArray()
    }

    /** Share of [current] peaks that also appeared in [previous] (within the tolerance). */
    private fun peakPurity(current: IntArray, previous: IntArray): Float {
        if (current.isEmpty() || previous.isEmpty()) return 0f
        var matched = 0
        for (bin in current) {
            for (other in previous) {
                if (abs(bin - other) <= PURITY_TOLERANCE_BINS) {
                    matched++
                    break
                }
            }
        }
        return matched.toFloat() / current.size
    }

    private fun peakCount(magnitudes: FloatArray): Int {
        if (magnitudes.isEmpty()) return 0
        var peak = 0f
        for (m in magnitudes) if (m > peak) peak = m
        if (peak <= 1e-9f) return 0
        val threshold = peak * 0.25f
        var count = 0
        for (k in 2 until magnitudes.size - 1) {
            val m = magnitudes[k]
            if (m > threshold && m > magnitudes[k - 1] && m >= magnitudes[k + 1]) {
                // Reject sidelobes of an already counted peak.
                val previous = if (k >= 4) magnitudes[k - 4] else 0f
                if (m >= previous) count++
            }
        }
        return count
    }

    private fun centroid(magnitudes: FloatArray, sampleRate: Int): Float {
        var num = 0f
        var den = 0f
        for (k in 1 until magnitudes.size) {
            num += magnitudes[k] * k
            den += magnitudes[k]
        }
        if (den <= 1e-9f) return 0f
        return (num / den) * (sampleRate / 2f / magnitudes.size)
    }
}

/**
 * Autocorrelation based pitch-periodicity measure.
 *
 * A sustained note or chord repeats at a fixed period, so its normalised autocorrelation has a
 * strong peak inside the 60-1000 Hz lag window. Speech inside a 250 ms hop changes pitch constantly
 * and therefore scores much lower. This is what separates "music is playing" from "someone is
 * talking" without a neural model.
 */
object Autocorrelation {
    fun harmonicity(samples: FloatArray, sampleRate: Int): Float {
        if (samples.size < 256) return 0f

        // Decimate so the lag search stays cheap: ~4 kHz gives 4..66 sample lags for 60-1000 Hz.
        val factor = (sampleRate / TARGET_SAMPLE_RATE).coerceAtLeast(1)
        val decimated = FloatArray(samples.size / factor)
        if (decimated.size < 64) return 0f
        for (i in decimated.indices) {
            var acc = 0f
            for (j in 0 until factor) acc += samples[i * factor + j]
            decimated[i] = acc / factor
        }

        val effectiveRate = sampleRate / factor
        val lagMin = (effectiveRate / 1000).coerceAtLeast(2)
        val lagMax = (effectiveRate / 60).coerceAtMost(decimated.size / 2)
        if (lagMax <= lagMin) return 0f

        var energy = 0.0
        for (s in decimated) energy += s * s
        if (energy <= 1e-9) return 0f

        val windowSize = minOf(decimated.size - lagMax, MAX_WINDOW_SAMPLES)
        var best = 0.0
        for (lag in lagMin..lagMax) {
            var num = 0.0
            var den = 0.0
            for (i in 0 until windowSize) {
                val a = decimated[i]
                num += a * decimated[i + lag]
                den += a * a
            }
            if (den > 1e-9) {
                val correlation = num / kotlin.math.sqrt(den * (energy / decimated.size) * windowSize)
                if (correlation > best) best = correlation
            }
        }
        return best.toFloat().coerceIn(0f, 1f)
    }

    private const val TARGET_SAMPLE_RATE = 4_000
    private const val MAX_WINDOW_SAMPLES = 600
}

/** Minimal in-place iterative radix-2 FFT over complex pairs stored as `[re0, im0, re1, im1, ...]`. */
object Fft {
    fun forward(buffer: FloatArray) {
        val n = buffer.size / 2
        require(n and (n - 1) == 0) { "FFT size must be a power of two" }

        // Bit-reversal permutation.
        var j = 0
        for (i in 1 until n) {
            var bit = n shr 1
            while (j and bit != 0) {
                j = j xor bit
                bit = bit shr 1
            }
            j = j xor bit
            if (i < j) {
                val tr = buffer[2 * i]; buffer[2 * i] = buffer[2 * j]; buffer[2 * j] = tr
                val ti = buffer[2 * i + 1]; buffer[2 * i + 1] = buffer[2 * j + 1]; buffer[2 * j + 1] = ti
            }
        }

        var length = 2
        while (length <= n) {
            val angle = -2.0 * Math.PI / length
            val wReal = kotlin.math.cos(angle).toFloat()
            val wImag = kotlin.math.sin(angle).toFloat()
            var i = 0
            while (i < n) {
                var curReal = 1f
                var curImag = 0f
                for (k in 0 until length / 2) {
                    val uReal = buffer[2 * (i + k)]
                    val uImag = buffer[2 * (i + k) + 1]
                    val vReal = buffer[2 * (i + k + length / 2)] * curReal -
                        buffer[2 * (i + k + length / 2) + 1] * curImag
                    val vImag = buffer[2 * (i + k + length / 2)] * curImag +
                        buffer[2 * (i + k + length / 2) + 1] * curReal
                    buffer[2 * (i + k)] = uReal + vReal
                    buffer[2 * (i + k) + 1] = uImag + vImag
                    buffer[2 * (i + k + length / 2)] = uReal - vReal
                    buffer[2 * (i + k + length / 2) + 1] = uImag - vImag
                    val nextReal = curReal * wReal - curImag * wImag
                    curImag = curReal * wImag + curImag * wReal
                    curReal = nextReal
                }
                i += length
            }
            length = length shl 1
        }
    }
}
