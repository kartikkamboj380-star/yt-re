package com.kartikstudio.engine

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class MusicProtectionTest {

    private fun report(vararg regions: SuspectRegion) = MusicDetectionReport(
        regions = regions.toList(),
        analysedHops = 40,
        averageHarmonicRatio = 0.6f,
        averageFlux = 0.3f,
        averagePeakCount = 5f,
    )

    @Test
    fun `action none leaves the plan empty`() {
        val plan = MusicProtection.plan(
            report(SuspectRegion(1_000, 4_000, 0.9f, listOf("x"))),
            MusicAction.NONE, null, 10_000,
        )
        assertFalse(plan.hasWork)
        assertEquals(0L, plan.mutedMs)
    }

    @Test
    fun `mute action silences every detected region`() {
        val plan = MusicProtection.plan(
            report(
                SuspectRegion(1_000, 4_000, 0.9f, listOf("x")),
                SuspectRegion(6_000, 8_000, 0.8f, listOf("y")),
            ),
            MusicAction.MUTE, null, 10_000,
        )
        assertEquals(2, plan.actions.size)
        assertEquals(5_000L, plan.mutedMs)
        assertTrue(plan.actions.all { it.action == MusicAction.MUTE })
    }

    @Test
    fun `overlapping regions are merged`() {
        val plan = MusicProtection.plan(
            report(
                SuspectRegion(1_000, 4_000, 0.9f, listOf("x")),
                SuspectRegion(4_100, 6_000, 0.8f, listOf("y")),
            ),
            MusicAction.MUTE, null, 10_000,
        )
        assertEquals(1, plan.actions.size)
        assertEquals(1_000L, plan.actions[0].region.startMs)
        assertEquals(6_000L, plan.actions[0].region.endMs)
    }

    @Test
    fun `regions are clamped to the media duration`() {
        val plan = MusicProtection.plan(
            report(SuspectRegion(9_000, 12_000, 0.9f, listOf("x"))),
            MusicAction.MUTE, null, 10_000,
        )
        assertEquals(10_000L, plan.actions.single().region.endMs)
    }

    @Test
    fun `replace action carries the replacement track name`() {
        val plan = MusicProtection.plan(
            report(SuspectRegion(1_000, 4_000, 0.9f, listOf("x"))),
            MusicAction.REPLACE, "my_beats.m4a", 10_000,
        )
        assertEquals("my_beats.m4a", plan.replacementTrackName)
        assertEquals(MusicAction.REPLACE, plan.actions.single().action)
    }

    @Test
    fun `envelope is unity outside protected regions`() {
        val plan = MusicProtection.plan(
            report(SuspectRegion(2_000, 4_000, 0.9f, listOf("x"))),
            MusicAction.MUTE, null, 8_000,
        )
        val envelope = GainEnvelope.build(8_000, 100, plan)
        assertEquals(1f, GainEnvelope.gainAt(envelope, 100, 500), 0.001f)
        assertEquals(0f, GainEnvelope.gainAt(envelope, 100, 3_000), 0.001f)
        assertEquals(1f, GainEnvelope.gainAt(envelope, 100, 7_500), 0.001f)
    }

    @Test
    fun `envelope fades in and out instead of clicking`() {
        val plan = MusicProtection.plan(
            report(SuspectRegion(2_000, 4_000, 0.9f, listOf("x"))),
            MusicAction.MUTE, null, 8_000,
        )
        val envelope = GainEnvelope.build(8_000, 100, plan)
        val before = GainEnvelope.gainAt(envelope, 100, 1_850)
        val edge = GainEnvelope.gainAt(envelope, 100, 2_000)
        val middle = GainEnvelope.gainAt(envelope, 100, 3_000)
        assertTrue("fade must start before the region: $before", before in 0.05f..0.99f)
        assertTrue("edge must be part-way down: $edge", edge <= before)
        assertEquals(0f, middle, 0.001f)
    }

    @Test
    fun `duck action attenuates instead of silencing`() {
        val plan = MusicProtection.plan(
            report(SuspectRegion(2_000, 4_000, 0.9f, listOf("x"))),
            MusicAction.DUCK, null, 8_000,
        )
        val envelope = GainEnvelope.build(8_000, 100, plan)
        val gain = GainEnvelope.gainAt(envelope, 100, 3_000)
        assertTrue("duck gain should be around -18 dB: $gain", gain in 0.08f..0.2f)
    }

    @Test
    fun `replacement behaves like mute for the original audio`() {
        val plan = MusicProtection.plan(
            report(SuspectRegion(2_000, 4_000, 0.9f, listOf("x"))),
            MusicAction.REPLACE, "track.m4a", 8_000,
        )
        val envelope = GainEnvelope.build(8_000, 100, plan)
        assertEquals(0f, GainEnvelope.gainAt(envelope, 100, 3_000), 0.001f)
    }
}
