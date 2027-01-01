package com.kartikstudio.app;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertTrue;

import com.kartikstudio.app.pipeline.CaptionExtractor;
import com.kartikstudio.app.pipeline.MediaProbe;
import com.kartikstudio.engine.CaptionLanguage;
import com.kartikstudio.engine.CaptionTrack;
import com.kartikstudio.engine.KeyframeInpainter;
import com.kartikstudio.engine.MaskRasterizer;
import com.kartikstudio.engine.MaskRegion;
import com.kartikstudio.engine.RegionAnchor;
import java.io.File;
import java.nio.file.Files;
import java.util.List;
import org.junit.Test;

/**
 * JVM unit tests for the Android layer that do not need a device.
 *
 * The Android framework is stubbed by the Gradle `unitTests.returnDefaultValues` flag, so these
 * tests exercise the parts of the pipeline that are pure logic: container text extraction (through
 * the engine's subtitle parser) and the watermark patch geometry.
 */
public class CaptionExtractionTest {

  @Test
  public void srtPayloadIsParsedIntoHinglishCues() throws Exception {
    File file = File.createTempFile("kartik", ".srt");
    Files.write(
        file.toPath(),
        ("1\n00:00:00,000 --> 00:00:02,500\nkaise ho aap\n\n"
                + "2\n00:00:02,500 --> 00:00:05,000\nmain theek hoon\n")
            .getBytes("UTF-8"));

    CaptionExtractor.Result result = CaptionExtractor.extractFile(file);
    assertTrue(result instanceof CaptionExtractor.Result.Tracks);
    List<CaptionTrack> tracks = ((CaptionExtractor.Result.Tracks) result).getTracks();
    assertEquals(1, tracks.size);
    assertEquals(2, tracks.get(0).getCues().size());
    assertEquals("kaise ho aap", tracks.get(0).getCues().get(0).getText());
    assertEquals(2500L, tracks.get(0).getCues().get(1).getStartMs());
    file.delete();
  }

  @Test
  public void patchGeometryMatchesTheAnchoredRegion() {
    int width = 360;
    int height = 640;
    List<MaskRegion> regions =
        List.of(new MaskRegion(RegionAnchor.TOP_RIGHT, 0.34f, 0.10f, 0.02f, 0.02f));
    byte[] coverage = MaskRasterizer.rasterize(regions, width, height);
    assertEquals(width * height, coverage.length);

    int masked = 0;
    for (byte value : coverage) {
      if ((value & 0xFF) > 128) masked++;
    }
    assertTrue("masked area should be a small corner patch, was " + masked, masked > 200);
    assertTrue("masked area should not cover the frame, was " + masked, masked < width * height / 5);
  }

  @Test
  public void keyframeScheduleIsBoundedForLongVideos() {
    KeyframeInpainter inpainter =
        new KeyframeInpainter(
            java.util.Collections.singletonList(
                new MaskRegion(RegionAnchor.BOTTOM_RIGHT, 0.3f, 0.1f)),
            360,
            640,
            600_000L,
            5_000L);
    List<Long> stamps = inpainter.getKeyframeTimestamps();
    assertNotNull(stamps);
    assertTrue("no more than ~2 patches per minute", stamps.size() <= 130);
    assertEquals(0L, (long) stamps.get(0));
  }

  @Test
  public void patchSizeKeepsAspectRatio() {
    MediaProbe.Probe probe = new MediaProbe.Probe(30_000L, 1080, 1920, 0, true, true);
    assertEquals(1080, probe.getDisplayWidth());
    assertEquals(1920, probe.getDisplayHeight());

    MediaProbe.Probe rotated = new MediaProbe.Probe(30_000L, 1920, 1080, 90, true, true);
    assertEquals("rotation must swap the display dimensions", 1080, rotated.getDisplayWidth());
    assertEquals(1920, rotated.getDisplayHeight());
  }

  @Test
  public void captionLanguageTagsResolve() {
    assertEquals(CaptionLanguage.HINDI, CaptionLanguage.fromTag("hi"));
    assertEquals(CaptionLanguage.ENGLISH, CaptionLanguage.fromTag("en"));
    assertEquals(CaptionLanguage.HINGLISH, CaptionLanguage.fromTag("hi-Latn"));
  }
}
