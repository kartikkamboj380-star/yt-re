# KARTIK STUDIO

KARTIK STUDIO is the Android app for this repository. It imports a video, previews it, analyses
it, processes it automatically and exports a new MP4 — with automatic video filters, audio
enhancement, Hindi/English/Hinglish captions, copyright-music protection and watermark removal.

It is a normal Android application (`:app`, Kotlin + Material 3 + Media3) that depends on a pure
Kotlin/JVM processing module (`:engine`) so that every non-trivial decision the app makes is
unit-tested without a device.

```
kartik-studio/
├── engine/   pure Kotlin/JVM: masks, inpainting, filter planning, audio DSP, music detection,
│             caption pipeline, Devanagari romanisation, export planning  (unit-tested on CI)
└── app/      Android: Media3 export pipeline, audio processors, GL video effects, speech
              recognition, caption extraction, single-screen Material 3 UI
```

## How it relates to the existing YT-RE repository

`kartik-studio/` is a **buildable, independent Gradle project inside this repository**. It does
not modify, depend on or regenerate anything in the YT-RE Gradle build (`build.gradle`,
`settings.gradle`, `mappings/`, `matches/`, `intermediaries/`, `tools/`).

That separation is deliberate and necessary, not a shortcut:

| Existing YT-RE asset | Why it cannot be reused directly in an Android APK |
| --- | --- |
| `mappings/` (731 Enigma `.mapping` files), `matches/`, `intermediaries/` | They describe YouTube 18.18.39 (a *different* app) for reverse engineering. They are data for the YT-RE tooling, not video-processing logic; shipping them in an APK would add 1.4 MB of unrelated reference data. |
| `tools/enigma-plugin`, `tools/gitifier`, `tools/stitch-plugin` | They are Java 17 **desktop** tools that depend on the Enigma/Stitch/JGit classpath and run under the Gradle JVM. Android cannot load JVM-targeted jars that use desktop APIs, and none of them perform video or audio processing. |
| Root `build.gradle` tasks (`enigma`, `jadx`, `matcher`, …) | They need the YouTube APK (`youtube_apk_md5 = d6ab108cc5836c8035b1b66e12027af3`) and a desktop JDK; they are reverse-engineering tasks, not an app engine. |
| `checkstyle.xml`, `CONVENTIONS.md` | Followed in spirit (naming, Javadoc/KDoc style) but checkstyle is wired to the root `allprojects` block, so applying it to the Android module would force Android sources through the Java-tooling rules. |

There is **no existing video-processing engine, no Python code, no Android code and no app tests**
anywhere in the repository (verified by inspecting every tracked file). "Use the existing code
wherever possible" therefore means: the App is built inside the existing repository, preserves its
build and history untouched, and adopts its conventions — while the processing engine itself had to
be written, and it was written as a tested Kotlin module rather than a stub.

## Features

### Video — automatic filters and enhancement
`engine/FilterPlanner.kt` measures the footage (`FrameAnalyzer`: mean luma, contrast, saturation,
sharpness, scene-change rate over 8 sampled frames) and produces a `VideoFilterPlan` with only the
corrections the footage actually needs, clamped to safe ranges. Presets: `AUTO`, `VIVID`,
`CINEMATIC`, `BRIGHT`, `MONO`, plus a 0-100% strength slider that scales every number.

Applied on device by `app/pipeline/VideoEffects.kt` as Media3 GL effects: `Brightness`, `Contrast`,
`HslAdjustment` (saturation), `RgbAdjustment` (warmth) and `UnsharpMask`, a separable convolution
(`getConvolution`) whose Gaussian amplitude is raised by `1 + 2*amount`.

### Audio — enhancement
`engine/AudioEnhancer.kt` designs an RBJ biquad chain (high-pass for rumble/handling noise, a
low-mid cut for phone-mic mud, a presence peak and a high shelf for speech clarity) plus a measured
gain stage and a soft-knee peak limiter with a 40 ms release.
`app/pipeline/AudioProcessors.kt` (`AudioEnhanceProcessor`) and `LevelProcessor` apply that chain to
the decoded PCM inside Media3's audio pipeline, per channel, so stereo imaging is preserved.

### Captions — Hindi / English / Hinglish
`app/pipeline/CaptionExtractor.kt` first reads timed text that is already embedded in the container
(tx3g/`mov_text`, WebVTT, SRT, simple TTML) — exact, free and offline.
`app/pipeline/SpeechRecognizerImpl.kt` then generates captions with Android's platform
`SpeechRecognizer`; Hinglish is derived from the Hindi transcript by
`engine/DevanagariRomanizer.kt` (कैसे हो आप → "kaise ho aap"), so no second recogniser pass is
needed. Captions are burned in by `CaptionBurnIn` (a `BitmapOverlay` per language, anchored in the
bottom caption band, visibility driven by `alphaScale` so cues do not thrash the GL texture) and can
also be exported as SRT/VTT (`engine/SubtitleFormats.kt`).

### Copyright music — detection and automatic muting/replacement
`engine/MusicDetector.kt` computes per-hop descriptors (RMS, log spectral flux, autocorrelation
harmonicity, spectral peak count, centroid) and scores each hop for music-likeness, smoothing over
three hops and merging regions. `engine/MusicProtection.kt` turns regions into actions — `MUTE`,
`DUCK` (-18 dB) or `REPLACE` — and `GainEnvelope` renders the per-hop gain with 250 ms fades so the
cut is not audible as a click. `app/pipeline/MuteProcessor.kt` applies that envelope during export.

**Exact limitation.** Offline **identification** of copyrighted works is not possible: it needs a
licensed fingerprint database (Shazam-style services are proprietary and server-side, and YouTube
Content ID is not available to third-party apps). What ships is a clearly-labelled **heuristic
music detector** that flags music-like passages so they can be muted, ducked or replaced. It can
false-positive on held notes in speech and false-negative on an unaccompanied beat. The UI says
"suspected music"; the engine reports its method string with every result, and the plan carries the
same warning into the export summary.

### Watermark removal
`engine/MaskRasterizer.kt` turns a preset or custom anchored region into a feathered coverage map.
`engine/MaskInpainter.kt` fills the masked pixels with a **push-pull pyramid inpaint** (Gopinath &
Goyal) that diffuses the ring of pixels around the overlay inwards, so the result is not a flat blur
patch. `engine/KeyframeInpainter.kt` inpaints a few anchor frames and cross-fades between them, and
`app/pipeline/WatermarkOverlay.kt` composites those patches as `BitmapOverlay`s whose alpha channel
is the mask, with complementary alpha between neighbours so the masked pixels always sum the same.

**Exact limitation.** This is content-aware *filling*, not reconstruction: whatever was underneath a
burned-in logo cannot be recovered. A logo over a moving object leaves a plausible smear, and
because the patch is a still image, fast motion inside the mask is not reproduced. The export plan
states this in its warnings, and the preview overlays the exact region that will be inpainted.

## UI

One screen (`app/src/main/res/layout/activity_main.xml`): import, an ExoPlayer preview with the
watermark mask drawn on top (`VideoPreviewView`), filter/music/watermark/language chips, switches
for each stage, a strength slider, a real progress bar, a per-stage progress list, and open/share
buttons for the result. `StudioController` lives in the `Application` so a running export survives
rotation; `ExportEngine` maps Media3's single 0-100 progress onto the plan's weighted stage list,
which is why the progress bar and the stage list agree.

Permissions: `RECORD_AUDIO` (only for on-device caption generation via acoustic loopback),
`POST_NOTIFICATIONS`, and a `FileProvider` for opening/sharing the export.

## Verified results

Last verified run on `arena/9fc4ddc8-yt-re` (GitHub Actions, `ubuntu-latest`, JDK 17, Android SDK 34):

| Check | Result |
| --- | --- |
| `:engine:test` + `:app:testDebugUnitTest` | **76 tests, 0 failures, 0 errors, 0 skipped** |
| `:app:assembleDebug` | **BUILD SUCCESSFUL** |
| APK artifact | `kartik-studio-debug-apk` (7.92 MB zipped, 9.19 MB APK) |
| Test report artifact | `android-test-reports` |

Suites: `AppLayerTest` 4, `AudioEnhancerTest`10, `CaptionsTest` 10, `FilterPlannerTest` 7,
`FrameAnalyzerTest` 6, `MaskInpainterTest` 6, `MaskRasterizerTest` 5, `MusicDetectorTest` 9,
`MusicProtectionTest` 9, `ProcessingPipelineTest` 7, `StreamingAndProgressTest` 3.

## Build and test

```bash
cd kartik-studio
./gradlew :engine:test            # pure-JVM engine tests
./gradlew :app:testDebugUnitTest  # Android-layer unit tests
./gradlew :app:assembleDebug      # -> app/build/outputs/apk/debug/app-debug.apk
```

Requirements: JDK 17 and the Android SDK (compileSdk 34, build-tools 34.0.0). Both workflows in
`.github/workflows/` do exactly this on every push to `kartik-studio/**`:

* `engine-tests.yml` — `:engine:test`, publishes the JUnit report.
* `android-build.yml` — `:app:testDebugUnitTest :engine:test`, then `:app:assembleDebug`, uploads
  `kartik-studio-debug-apk` and the test reports as artifacts.

Both workflows also write machine-readable results to `kartik-studio/ci-diagnostics/`
(`*-tests.json`, `android-apk.json`) and force-add them (the YT-RE `.gitignore` contains `build/`,
so anything named `android-build.md` would be ignored).

## What is verified and what is not

Verified on CI (automated, reproducible):

* every engine algorithm (mask geometry, inpainting, filter planning, biquad design, music
  detection, caption pipeline, Devanagari romanisation, export planning) against synthetic signals;
* the app module compiles, its unit tests pass, and a debug APK is produced and uploaded.

**Not** verified in this environment, because no Android device or emulator was available:

* on-device end-to-end export of a real video through Media3 (the code paths are written against
  Media3 1.4.1's public API and compile, but a real encode/decode round trip has not been executed
  here);
* the acoustic-loopback speech recognition, which needs `RECORD_AUDIO` and a device with a speech
  service;
* how a given device's GL driver renders the unsharp mask and the caption/watermark overlays.

The first thing to run on real hardware is: import a 10 s clip, enable every stage, export, and
compare the result with the plan shown in the stage list.

## Privacy

All processing happens on the device. The only network use is whatever the platform speech service
does when it transcribes audio; if you do not want that, leave "Generate captions on-device"
switched off and only embedded subtitles will be used.

## CI diagnostics

Each workflow publishes machine-readable results into `kartik-studio/ci-diagnostics/`
(`engine-tests.json`, `android-build.json`, `android-apk.json`) and force-adds them, because the
YT-RE `.gitignore` contains `build/` (see `kartik-studio/ci-diagnostics/README.md`).
