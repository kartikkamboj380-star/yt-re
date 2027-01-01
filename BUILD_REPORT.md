# BUILD_REPORT.md

**Project:** Kartik Studio 0.1.0 (added to the `kartikkamboj380-star/yt-re` fork)
**Report date:** 2026-12-31 / 2027-01-01 UTC
**Branch:** `arena/996def90-yt-re`
**Base commit:** `4ba9c8200172a5f515eeb59988e873681cbd45dd`
**Backup branch:** `backup/pre-kartik-4ba9c82` (same commit)

> Every command and every output below was actually executed in this environment. Where a step
> could not be executed, it is in the **BLOCKED** section with the evidence — it is not described
> as if it had succeeded.

---

## 1. Build environment

| Item | Value | Command used to establish it |
|---|---|---|
| OS | Debian GNU/Linux 12 (bookworm) | `cat /etc/os-release` |
| Kernel / arch | Linux x86-64 | `uname -a` |
| CPU / RAM | 2 cores / 3.8 GiB | `nproc`, `free -h` |
| Free disk | 17.5–19 GB | `df -h` |
| Python | 3.11.2 | `../.venv/bin/python --version` |
| ffmpeg | `n9.0.2-17-g2a571b6068-20260930` (static, from `imageio-ffmpeg`) | `kartik info` |
| Java | **absent** | `command -v java` → exit 1 |
| Gradle | wrapper 8.11.1 only (no system Gradle) | `cat gradle/wrapper/gradle-wrapper.properties` |
| Android SDK | **absent** (`ANDROID_HOME`/`ANDROID_SDK_ROOT` unset, no `adb`) | `echo $ANDROID_HOME` |
| System ffmpeg | **absent** | `command -v ffmpeg` → exit 1 |

### 1.1 Python environment

Created with `python3 -m venv .venv` at the repository root and **not committed**
(`.gitignore` now excludes `/.venv/`).

```
$ .venv/bin/python -m pip list
Package        Version
-------------- -------
imageio-ffmpeg 0.8.2
iniconfig      2.3.1
numpy          2.4.6
packaging      26.4
pillow         13.0.0
pip            26.3.1
pluggy         1.7.0
Pygments       2.21.1
pytest         9.2.0
scipy          1.17.1
setuptools     66.1.1
```

### 1.2 Network reachability (why the Android build cannot run here)

```
$ for h in repo.maven.apache.org services.gradle.org maven.fabricmc.net dl.google.com huggingface.co pypi.org github.com; do
    printf '%s -> %s\n' "$h" "$(curl -s -o /dev/null -w '%{http_code}' --max-time 12 https://$h/)"; done
repo.maven.apache.org -> 000
services.gradle.org   -> 000
maven.fabricmc.net    -> 000
dl.google.com         -> 000
huggingface.co        -> 000
pypi.org              -> 200
github.com            -> 200
```

`000` = the connection could not be established (blocked), not an HTTP error.

---

## 2. Build output

| Artefact | Path | Size | SHA-256 |
|---|---|---|---|
| Source tree | `kartik-studio/` | 7 518 lines of Python (16 modules + 12 test files) | see git history |
| Manifest (runtime) | `<out-dir>/KARTIK-MANIFEST.json` | produced per export | recorded inside the manifest |
| **APK** | — | — | **not produced — see §6** |

There is no compiled binary, no wheel and no APK: Kartik Studio is a pure-Python package that
runs from the source tree.

---

## 3. Test run — exact command and real output

```bash
cd /home/user/yt-re/kartik-studio
../.venv/bin/python -m pytest
```

Real output:

```
........................................................................ [ 86%]
..................................                                       [100%]
250 passed in 28.60s
```

**250 passed, 0 failed, 0 skipped, 0 errors, 0 warnings.**

### 3.1 Per-file breakdown (`--collect-only -q`)

```
tests/test_asr.py: 10
tests/test_audio.py: 26
tests/test_captions.py: 20
tests/test_cli.py: 30
tests/test_policy.py: 35
tests/test_probe.py: 15
tests/test_quality.py: 16
tests/test_rights.py: 15
tests/test_save_export.py: 20
tests/test_watermark.py: 52
tests/test_workspace.py: 11
```

### 3.2 What the tests actually exercise

They are **integration tests against the real bundled ffmpeg**, not mocks. `tests/conftest.py`
builds the fixtures with ffmpeg's `lavfi` sources: a 6 s 640×360/25 fps h264+AAC mono clip, a
4 s clip with one hard cut and gated bursts, a 14 s tone, a video-only clip, a caption library
with a rights sidecar, a Hindi SRT and a deliberately messy SRT.

Notable negative-path coverage (each one asserts the *failure*):

| Test | Asserts |
|---|---|
| `test_policy.py` | evasion filter tokens and attribution-stripping patterns are rejected |
| `test_workspace.py::test_verify_detects_deleted_original` | the original guard notices a missing/changed original |
| `test_watermark.py` | badge geometry, safe-area containment, opacity, and that the output is a **new** file |
| `test_audio.py` | the hum detector does **not** invent 60 Hz hum from a 440 Hz tone or from noise; normalisation can be switched off |
| `test_quality.py` | every rule is a pure function; no issue is ever auto-applied; odd dimensions are detected as a rule (ffmpeg silently rounds them) |
| `test_captions.py` | Devanagari round-trips losslessly through SRT/VTT/JSON; VTT voice spans survive; burn-in leaves the original untouched |
| `test_asr.py` | with no backend the tool raises an actionable error and **claims no transcript**; cloud transcription is refused |
| `test_rights.py` | a self-match is detected; an unrelated file reports "no indications"; the remediation text contains **no** evasion wording; `socket.connect` is monkey-patched to explode and the review still passes |
| `test_save_export.py` | originals stay byte-identical; the manifest records `network.used == false`; the confirmation gate refuses unacknowledged findings and unread captions |
| `test_cli.py` | all thirteen sub-commands, `--json` mode, exit code 3 on a policy violation, and the usage error for an unknown command |

---

## 4. End-to-end smoke run

```bash
cd /home/user/yt-re/kartik-studio
./scripts/smoke.sh /tmp/kartik-smoke
```

The script builds synthetic media with `lavfi`, runs every sub-command against it, asserts that
the confirmation gate *refuses* an unacknowledged rights finding, and finally checks that the
source file is byte-identical to the start of the run. **Exit code 0.**

Real output (excerpts; the full run is 713 lines):

```
=== inspect ===
$ ... -m kartik inspect /tmp/kartik-smoke2/source.mp4
file        : source.mp4
container   : mov
size        : 1.8 MB
duration    : 00:00:08.000 (8.000 s)
overall rate: 1883 kb/s
            - video #0, h264, 640x360, DAR 16:9, 25 fps, yuv420p
            - audio #1, aac, 48000 Hz, mono
integrity   : ok (mp4/mov)

=== quality ===
$ ... -m kartik quality /tmp/kartik-smoke2/source.mp4
source.mp4: 640x360 (16:9), 00:00:08.000, 1.8 MB, 1883 kb/s
video: h264 @ 25 fps, frames=200
audio: aac 48000 Hz mono
audio levels: peak -12.7 dBFS, clipped 0.000 %, noise floor 0.0 dBFS, speech-like 0 %
loudness: input -21.84 LUFS, LRA 0.0 LU, true peak -12.73 dBTP; linear-mode output would be -14.03 LUFS (EBU R128 measurement, target -14.0 LUFS)
  WARNING  low_resolution: height 360p is below the recommended 480p
           -> re-encode to a supported profile only if the source truly allows it; upscaling does not add detail
  WARNING  too_quiet: integrated loudness -21.8 LUFS is well below the -14 LUFS delivery target
  note: audio is mono; stereo imaging controls are skipped
verdict: warning

=== watermark preview ===
preview written: /tmp/kartik-smoke2/out/preview.png
geometry: {"badge_h": 17, "badge_w": 102, "frame_h": 360, "frame_w": 640, "notes": [], "placement": "bottom-right", "safe_rect": [13, 36, 499, 302], "x": 384, "y": 272}

=== watermark apply ===
output   : /tmp/kartik-smoke2/out/source.kartik.watermarked.mp4 (883.0 KB)
badge    : 102x17 px at (384,272) in 640x360
safe rect: (13, 36, 499, 302) (player-ui)
original : /tmp/kartik-smoke2/source.mp4 unchanged (sha256 38ef78736500…)
label    : watermark applied to a locally rendered copy - the original file was not modified

=== enhance ===
output : /tmp/kartik-smoke2/out/source.kartik.audio.mp4 (1.9 MB)
hum    : {'hz': None, 'mode': 'auto'}
stages : high-pass, noise-reduction, de-ess, eq, eq, eq, eq, compression, loudness-normalise, limiter
levels : peak -12.73 -> -9.06 dBFS | clip 0.000 -> 0.000 % | noise floor -21.14 -> -13.27 dBFS
LUFS   : source -21.84 -> output -14.01 (target -14.0) | TP -12.73 -> -9.06
         normaliser solved for -13.65 LUFS (post pre-chain)
original: /tmp/kartik-smoke2/source.mp4 unchanged

=== captions review ===
{
  "average_chars_per_second": 11.88,
  "covered_seconds": 6.9,
  "cues": 3,
  "issues": [
    { "code": "reading_speed", "cue": 3,
      "message": "17.5 chars/s exceeds the 15 chars/s budget for 'hi'",
      "severity": "warning" }
  ],
  "requires_human_review": true,
  "review_note": "Machine-generated captions are drafts. Kartik Studio never marks a track as 'approved' by itself - a person has to set --reviewed when publishing."
}

=== captions burn ===
{
  "cues": 3,
  "font_note": "WARNING: no Devanagari-capable font found on this system. Hindi burn-in may render as boxes. Install a Noto Sans Devanagari / equivalent font, or ship soft (sidecar) captions instead.",
  "kind": "burn-in",
  "output": "/tmp/kartik-smoke2/out/source.kartik.subbed.mp4",
  "original_unchanged": true
}

=== rights review ===
rights review: MATCHES-FOUND
references compared: 1
candidate analysed: 8.0 s (1 window(s))
  ! audio-similarity vs my-track.m4a at 0.0-8.0s, score 1.0
    chromaprint alignment (43/43 sub-fingerprints within 6 bits)
  note: This rights review is an advisory similarity check against reference files you supplied locally. It is not YouTube Content ID, it is not a legal opinion, and it cannot predict whet...

compliant next steps:
  1. Confirm you own this segment or hold written permission from the rights holder; ...
  5. Mute or remove the flagged segment - Kartik Studio will render a preview of that cut first and never applies it to the original file.

not offered by this tool:
  - Do not change pitch, tempo, or speed to defeat matching.
  - Do not add noise, EQ, mirroring, cropping, frame drops, or overlays to defeat matching.
  - Do not strip, cover, or replace another creator's attribution or watermark.
  - Do not treat a low score here as proof that a claim will not happen.

=== save ===
file_name             : source.mp4
destination           : /tmp/kartik-smoke2/device/source.mp4
sha256                : 38ef787365008ebabb3d8037bf8c62a01dac3cbf6edb07286dbee32486d25ce2
verified_against_source: True
policy                : Kartik Studio only saves files you already hold locally. Offline playback of platform content must come from that platform's own offline feature ... No stream extraction, DRM bypass, or scraping is implemented, and none will be added.

=== export ===
input      : source.mp4 (1.8 MB) sha256=38ef78736500…
original   : verified unchanged (yes)
output     : source.kartik.export.mp4 (954.7 KB) sha256=6775f51f21a5…
pipeline   : audio processed (copy), watermark '@kartikkamboj' at bottom-right
captions   : supplied, needs human review
rights     : matches-found
publish    : not confirmed - nothing was uploaded
network    : no uploads, no telemetry, no downloads performed

=== confirm (unacknowledged - must be refused) ===
OK: refused as expected (exit 3)

=== confirm ===
{
  "confirmation": {
    "by": "Kartik",
    "captions_reviewed": true,
    "confirmed_utc": "2027-01-01T03:21:26Z",
    "meaning": "The operator confirmed this file may be published. Kartik Studio performed no upload.",
    "rights_warnings_acknowledged": true
  },
  "publish_confirmed": true,
  "upload_performed": false
}

=== invariants ===
source sha256 : 38ef787365008ebabb3d8037bf8c62a01dac3cbf6edb07286dbee32486d25ce2
OK: the original file is byte-identical to the start of the run
OK: manifest invariants hold and the work directory was cleaned up

SMOKE TEST PASSED
```

### 4.1 Visual confirmation of the rendered output

Two frames were extracted from the produced files and inspected:

* `watermark --preview` → the `@kartikkamboj` badge is composited bottom-right inside the
  `player-ui` safe rectangle, with the translucent plate, at 102×17 px on a 640×360 frame.
* `captions burn` → the English cue renders as text through ffmpeg's real `subtitles=`/libass
  filter (`This is a burn-in test`); the Hindi cue renders as **tofu boxes**, exactly as the
  tool's own `font_note` warned, because this container has no Devanagari font
  (`fc-list :lang=hi` returns nothing; only the DejaVu family is installed).

---

## 5. Reproducibility notes

```bash
# 1. environment
cd /path/to/yt-re
python3 -m venv .venv
.venv/bin/pip install imageio-ffmpeg numpy scipy pillow pytest

# 2. tests
cd kartik-studio
../.venv/bin/python -m pytest            # -> 250 passed

# 3. end-to-end
./scripts/smoke.sh /tmp/kartik-smoke     # -> SMOKE TEST PASSED
```

Notes:

* The ffmpeg binary is **not** vendored; `imageio-ffmpeg` downloads it into the ignored
  virtualenv. The version used here is `n9.0.2-17-g2a571b6068-20260930`. Different ffmpeg builds
  expose different filters — every filter, encoder and muxer the code uses is **probed at
  runtime** and the tool degrades with an explicit message instead of emitting an invalid
  command.
* The tests are deterministic: the fixtures are generated by ffmpeg's `lavfi` sources with fixed
  parameters, and no test depends on wall-clock time, the network, or an installed ASR model.
* `KARTIK_TEST_STUB=1` enables the deterministic ASR stub used by `tests/test_asr.py`. It is
  **off by default** and labels its output `provenance: "synthetic-test-stub"` everywhere.
* Nothing in the repository requires a network connection at test time.

---

## 6. BLOCKED — what could not be built or run here, and why

| Item | Status | Evidence |
|---|---|---|
| **Android APK** | **not produced** | The repository has **no app module, no `AndroidManifest.xml`, no Kotlin/Java application sources** (`settings.gradle` includes only `:tools:gitifier`, `:tools:enigma-plugin`, `:tools:stitch-plugin`). There is also no JDK (`command -v java` → exit 1), no Android SDK (`ANDROID_HOME` unset), and `maven.fabricmc.net`, `repo.maven.apache.org`, `services.gradle.org` and `dl.google.com` are all unreachable (§1.2). `settings.gradle` additionally hard-fails below Java 17. |
| **YT-RE Gradle tasks** (`enigma`, `jadx`, `buildTinyMappingFiles`, `buildNamedJar`, `matcher`) | **not run** | Same toolchain and network blockers. The tasks and all mapping data are **unmodified**; they will run unchanged wherever a JDK 17+ and the Maven hosts are available. |
| **YT-RE's own APK** | **not downloaded** | The upstream README asks the *user* to supply a version-matched APK. Downloading one here would breach its terms; none was fetched, none is committed, and `.gitignore` already excludes `/*.apk`. |
| **Real speech-to-text** | **blocked** | `huggingface.co` is unreachable (§1.2) and the bundled ffmpeg is built `--disable-whisper`. The `faster-whisper` / `whisper.cpp` adapters are complete and unit-tested against a deterministic stub, but **no real transcription was performed and none is claimed**. |
| **VMAF perceptual score** | **unavailable** | The bundled ffmpeg lacks `--enable-libvmaf`. The quality report uses measurable proxies instead. |
| **Hindi burn-in with correct glyphs** | **environment-limited** | No Devanagari font installed (`fc-list :lang=hi` → empty). Rendering is verified to work; the glyphs are boxes, and the tool says so. Installing `fonts-noto-devanagari` resolves it. |
| **Publishing / release / APK upload** | **not done** | Not requested, and not possible here. Nothing was published, released, or uploaded. |

---

## 7. Change footprint

```
$ git diff --stat 4ba9c82 -- .gitignore
 .gitignore | 9 +++++++++
 1 file changed, 9 insertions(+)
```

Everything else is **new**: `kartik-studio/` (source, tests, `pytest.ini`, `scripts/smoke.sh`,
`README.md`) and the six root documents (`AUDIT_REPORT.md`, `IMPLEMENTATION_PLAN.md`,
`README.md`, `CHANGELOG.md`, `SECURITY_AND_PRIVACY.md`, `BUILD_REPORT.md`, `FINAL_SUMMARY.md`).

**Not modified:** `mappings/`, `intermediaries/`, `matches/`, `packageDocs/`, `tools/`,
`build.gradle`, `settings.gradle`, `gradle.properties`, `gradlew`, `gradlew.bat`,
`CONVENTIONS.md`, `HEADER`, `LICENSE`.

**Not committed:** `.venv/` (including the downloaded ffmpeg binary), `__pycache__/`,
`.pytest_cache/`, `.kartik-work/`, any APK.
