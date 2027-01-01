# CHANGELOG.md

All notable changes to this repository. The upstream **YT-RE** mapping toolkit is not modified by
the Kartik work; entries below it describe changes to the repository as a whole.

Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); the project uses
semantic versioning for `kartik-studio` (`0.1.0`).

---

## [Unreleased] — Kartik Studio 0.1.0

The fork now contains a second, independent project: **Kartik Studio**, an unofficial local
media workflow toolkit. YT-RE keeps working exactly as before.

### Added — `kartik-studio/` (new, self-contained, Gradle-independent)

* **`kartik/policy.py`** — the single source of safety truth: ownership attestation, local-input
  enforcement, evasion-filter and attribution-stripping bans, disclaimer strings.
* **`kartik/ffmpeg.py`** — ffmpeg discovery (system or the static `imageio-ffmpeg` binary),
  runtime capability probing for every filter/encoder/muxer used, cancellable runs with progress
  reporting, and a shared EBU R128 `loudnorm` parser.
* **`kartik/workspace.py`** — SHA-256 stamping, filesystem-safe output names, collision-free
  output allocation, free-space preconditions, bounded temporary workspaces.
* **`kartik/probe.py`** — media probing plus a pure-Python structural walk of the MP4 box tree
  and the Matroska EBML tree, reporting truncation and other integrity findings.
* **`kartik/quality.py`** (feature F) — non-destructive review: resolution/fps/DAR/duration,
  black frames, silence, scene cuts, clipping, missing audio, container integrity. Every issue
  carries a suggestion; **nothing is auto-applied**.
* **`kartik/watermark.py`** (feature A) — the optional `@kartikkamboj` badge: nine placements,
  four safe-area presets, adjustable size/opacity/margin, a PNG **preview** before any export,
  and an apply step that writes a new `*.kartik.watermarked.*` file plus a JSON sidecar.
* **`kartik/audio.py`** (feature D) — a conservative, intensity-scaled chain (high-pass, mains
  hum notch, denoise, de-ess, EQ, compression, two-pass loudness normalisation, limiter) with
  Welch-PSD hum detection, honest before/after measurements, an A/B preview, and a
  keep-the-original-audio option.
* **`kartik/captions.py`** (feature E) — SRT/VTT read and write, JSON/TXT export, timing tools
  (shift, scale, split, merge, overlap fix, snap to real speech boundaries), a reading-speed
  review report, and `subtitles=` hard burn-in.
* **`kartik/asr.py`** (feature E) — faster-whisper and whisper.cpp adapters, a deterministic test
  stub, an explicit consent gate, and an actionable error when no engine is installed. It never
  fabricates a transcript and never uploads audio.
* **`kartik/rights.py`** (feature C) — advisory **similarity** review against reference material
  the user supplies locally: Chromaprint sub-fingerprint alignment plus dHash visual matching,
  with match type, timestamp range, score, source, metadata and an uncertainty paragraph per
  finding, and a remediation list containing only lawful options.
* **`kartik/copyright.py`** (feature C2) — rights-aware analysis and music handling: per-stream
  loudness and peak measurement, a music/visual match report that keeps the two questions
  apart, **mute** of a matched segment that keeps the dialogue, **replace** with a licensed bed
  mixed under the voice, mild **look** presets, a still-strip **preview**, a preservation check
  (resolution, duration, audio) and a `*.copyright.json` sidecar. Every report carries the same
  disclaimer: none of this makes footage lawful.
* **`kartik/watermark_remove.py`** (feature A2) — detection and removal of an overlay mark on
  media the operator owns: a mark painted over the picture damps how much those pixels move,
  which is what the detector measures, and the ratio of damped to moving pixels says whether
  the mark is opaque or semi-transparent. Removal is region-scoped (`delogo`, `removelogo` or a
  localised blur), always to a new file, with resolution/fps/duration/audio verification, a
  sidecar and an honest good/fair/poor quality verdict.
* **`kartik/fonts.py`** — a direct sfnt parser: the `cmap` table (formats 4/6/12) says what a
  font can really draw and the `name` table says what it is called, so caption burn-in can pick
  a font that covers the text and point libass at it by family name.
* **`kartik/save.py`** (feature B) — verified local copy to a destination folder; refuses URLs;
  prints the offline-playback policy note.
* **`kartik/handoff.py`** (feature G) — the export pipeline, `KARTIK-MANIFEST.json`
  (`kartik.manifest/1`), the explicit publish-confirmation gate, and manual hand-off
  instructions (reveal-in-folder, `adb push`, Android `ACTION_SEND` sample code).
* **`kartik/cli.py`** — fifteen sub-commands: `info`, `presets`, `inspect`, `quality`,
  `watermark`, `unmark`, `enhance`, `captions`, `rights`, `copyright`, `save`, `export`,
  `confirm`, `manifest`, `handoff`. Every command supports `--json`; every mutating command
  requires `--i-own-or-am-authorized`.
* **`tests/`** — 359 tests over the real ffmpeg (`tests/conftest.py` builds synthetic media
  fixtures with `lavfi`), covering policy, workspace, probe, quality, watermark, watermark
  removal, fonts, audio, captions, ASR, rights, copyright, save/export/handoff, and the CLI end
  to end.

### Added — documentation

* `AUDIT_REPORT.md` — repository facts, environment audit, network-reachability evidence, risks,
  blockers, and the implementation proposal.
* `IMPLEMENTATION_PLAN.md` — phases, architecture, dependencies, and the acceptance-criterion
  → proof mapping.
* `README.md` — accurate setup, feature, permission, privacy, and limitation documentation,
  including the screen-by-screen mapping of the brief's eight screens onto CLI commands.
* `SECURITY_AND_PRIVACY.md` — permissions, data handling, network use, secrets, known risks.
* `BUILD_REPORT.md` — build environment, tool versions, exact commands, real output, and
  reproducibility notes.
* `FINAL_SUMMARY.md` — the honest IMPLEMENTED / PARTIALLY IMPLEMENTED / NOT IMPLEMENTED /
  BLOCKED split.
* `kartik-studio/README.md` — sub-project detail.

### Changed

* `.gitignore` — added `/.venv/`, `/kartik-studio/.venv/`, `__pycache__/`, `*.py[cod]`,
  `.pytest_cache/`, `/kartik-studio/.kartik-work/`. The virtualenv and the bundled ffmpeg
  binary are **not** committed.
* **`kartik/policy.py`** — `delogo`/`removelogo` moved to the authorised-only filter list, so a
  raw user filter graph still cannot inject them; `authorise_watermark_removal()` requires an
  ownership attestation and still refuses evasion-framed purposes, and third-party mark
  references ("their watermark", "the creator's logo") are refused while the operator's own
  mark is allowed.
* **`kartik/captions.py`** — burn-in now picks a font that covers the caption text, sets its
  family in the ASS style, and refuses to export when a glyph would be missing.
* **`requirements.txt`** — added `fontpkg-noto-sans-devanagari` (SIL OFL 1.1) so Hindi
  burn-in has a font that really covers Devanagari.

### Not changed

* `mappings/`, `intermediaries/`, `matches/`, `packageDocs/`, `tools/`, `build.gradle`,
  `settings.gradle`, `gradle.properties`, `gradlew`, `CONVENTIONS.md`, `HEADER`, `LICENSE` — the
  YT-RE toolkit is untouched and keeps its original behaviour.

### Not produced

* **No APK.** This repository has no Android application module, no JDK, no Android SDK, and the
  Maven/Gradle hosts it needs are unreachable from the build environment. Nothing was published,
  released, or uploaded.
