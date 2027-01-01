# AUDIT_REPORT.md — repository audit of `kartikkamboj380-star/yt-re`

**Audit date:** 2026-12-31 (session clock; the sandbox reports 2027-01-01 UTC)
**Auditor:** Arena.ai Agent Mode
**Scope:** the fork as found, before any Kartik-specific code was written.
**Verdict in one line:** this repository is a **mappings / reverse-engineering toolkit for the
YouTube Android app** — it contains no application source, no Android module, and no media
tooling. The requested "Kartik" product therefore had to be built as a **new, separate,
Gradle-independent local workflow** inside this repo, and the Android UI screens named in the
brief are **not buildable from this repository**.

---

## 1. Repository identity

| Fact | Value | How it was verified |
|---|---|---|
| Remote | `https://github.com/kartikkamboj380-star/yt-re.git` | `git remote -v` |
| Upstream default branch | `18.18.39` | `git branch -a` → `remotes/origin/HEAD -> origin/18.18.39` |
| Working branch | `arena/996def90-yt-re` | `git branch` |
| Start commit (base) | `4ba9c8200172a5f515eeb59988e873681cbd45dd` (`Register Gradle tasks lazily`) | `git log --oneline` |
| Commits in upstream history | 1 | `git log --oneline` |
| Working tree at audit start | clean | `git status` |
| Backup branch created | `backup/pre-kartik-4ba9c82` → `4ba9c82` | `git branch` |
| Licence | **CC0 1.0 Universal** (`LICENSE`), `HEADER` file retained | file read |
| `.gitignore` at start | Gradle/Java/IDE patterns only — **no `.venv`** | file read |

## 2. What the repository actually contains

```
yt-re/
├── build.gradle            (23 KB; the YT-RE task definitions)
├── settings.gradle         (3 tool subprojects: gitifier, enigma-plugin, stitch-plugin)
├── gradle.properties       (filament/javafx plugin versions)
├── gradlew / gradlew.bat   (wrapper → Gradle 8.11.1)
├── HEADER, LICENSE, README.md, CONVENTIONS.md
├── mappings/               804 files (AndroidX, Facebook Litho, Google/YouTube packages, …)
├── intermediaries/         18.16.39.tiny, 18.17.43.tiny, 18.18.39.tiny, counter.tiny
├── matches/                53 *.match files (release-to-release obfuscation tracking)
├── packageDocs/            decompiled package documentation
└── tools/                  gitifier, enigma-plugin, stitch-plugin (Gradle subprojects)
```

Counts verified with `find mappings -type f | wc -l` → **804**, `ls matches | wc -l` → **53**.

### 2.1 What is *not* here (verified)

* **No `app/` module, no `AndroidManifest.xml`, no Kotlin/Java application sources.**
  `settings.gradle` includes only `:tools:gitifier`, `:tools:enigma-plugin`, `:tools:stitch-plugin`.
* **No APK.** The upstream README instructs the user to place their own
  `youtube-<version>.apk` at the repo root. None is present, and **none was downloaded or
  committed** (explicitly out of scope, and the licence of the APK would not permit it here).
* **No test suite, no CI configuration, no packaging pipeline.**
* **No media-processing code** of any kind (no ffmpeg, no audio/video libraries).

### 2.2 The exact role and limits of YT-RE in this fork

YT-RE exists to make the **obfuscated YouTube Android APK** readable to reverse engineers:

* it holds a curated set of **deobfuscation mappings** (`mappings/`) naming obfuscated classes,
  methods and fields;
* it tracks how those obfuscated names **moved between YouTube releases** (`matches/*.match`,
  `intermediaries/*.tiny`);
* it wraps three Gradle tasks — `enigma`, `jadx`, `buildTinyMappingFiles`/`buildNamedJar` — plus
  a `matcher` task that diffs two releases;
* it is **source-only**. Without a user-supplied, version-matched APK, the tasks have nothing to
  process.

Consequence for this project: **the YT-RE workflow is preserved unchanged and remains the
"reverse-engineering" half of the repo, while the "Kartik" product is a separate, local,
owner-consented media toolkit that does not need, depend on, or interfere with it.**

## 3. Build environment audit (this machine)

| Component | Status | Evidence |
|---|---|---|
| OS | Debian 12 | `cat /etc/os-release` |
| CPU / RAM / free disk | 2 cores / 3.8 GiB RAM / 19 GB free | `nproc`, `free -h`, `df -h` |
| Java | **absent** — no `java`, no `javac`, no `/usr/lib/jvm`, `JAVA_HOME` unset | `command -v java` → exit 1 |
| Gradle | wrapper 8.11.1 only; no system `gradle` | `cat gradle/wrapper/gradle-wrapper.properties` |
| Android SDK | **absent** — `ANDROID_HOME` and `ANDROID_SDK_ROOT` unset, no `adb`/`sdkmanager` | `echo $ANDROID_HOME` → unset |
| System ffmpeg | **absent** — `command -v ffmpeg` → exit 1 | `command -v ffmpeg` |
| Python | 3.11.2 present (system) | `python3 --version` |
| Node | v22 present | `node --version` |

### 3.1 Network reachability (why the Android build is blocked)

```
repo.maven.apache.org -> 000   (blocked)
services.gradle.org   -> 000   (blocked)
maven.fabricmc.net    -> 000   (blocked)
dl.google.com         -> 000   (blocked)
huggingface.co        -> 000   (blocked)
pypi.org              -> 200   (reachable)
github.com            -> 200   (reachable)
```

`curl -s -o /dev/null -w "%{http_code}" https://<host>/` was used for each host.

**Why this blocks the Android build:** `settings.gradle` applies the Fabric Filament plugin from
`maven.fabricmc.net`, and `build.gradle` resolves Enigma/JADX from Maven Central. Both hosts are
unreachable, and no JDK or Android SDK is installed. Even with network access, `settings.gradle`
**hard-fails below Java 17**:

```groovy
if (!JavaVersion.current().isCompatibleWith(JavaVersion.VERSION_17)) {
    throw new UnsupportedOperationException("YT-RE requires Java 17 or higher.")
}
```

### 3.2 The ffmpeg that *is* available

`imageio-ffmpeg` ships a static binary; it is used instead of a system install:

```
/home/user/yt-re/.venv/lib/python3.11/site-packages/imageio_ffmpeg/binaries/ffmpeg-linux-x86_64-v9.0.2
version: n9.0.2-17-g2a571b6068-20260930
```

Feature probes against that binary (this is the **only** ffmpeg the code may rely on):

* filters present: `drawtext`, `overlay`, `loudnorm`, `afftdn`, `anlmdn`, `deesser`,
  `acompressor`, `alimiter`, `adeclip`, `highpass`, `lowpass`, `equalizer`, `pan`, `aresample`,
  `blackdetect`, `silencedetect`, `volumedetect`, `select`, `subtitles`;
* encoders present: `libx264`, `aac`;
* muxers present: `mp4`, `matroska`, `webm`, `wav`, `srt`, `webvtt`, **`chromaprint`**;
* **absent**: `--enable-libvmaf`, `--enable-whisper` (so no VMAF score and no built-in ASR).

Every filter/encoder/muxer used by the code is probed at runtime; nothing is assumed.

## 4. Risks and findings

| # | Finding | Severity | Handling |
|---|---|---|---|
| R1 | No JDK/Gradle/Android SDK and five blocked Maven hosts | **blocker for Android** | The Android app module is **not** built. Work is delivered as a local CLI toolkit (`kartik-studio/`) that is Gradle-independent and does not touch the YT-RE build. |
| R2 | No APK present; obtaining one would need a licence-encumbered download | blocker for YT-RE tasks | No APK downloaded, no APK committed. YT-RE tasks remain **exactly as upstream** and still need the user's own version-matched APK. |
| R3 | `settings.gradle` fails hard below Java 17 | medium (pre-existing) | Not modified — the upstream workflow must keep working. Documented in README/BUILD_REPORT. |
| R4 | "YouTube app" branding invites a trademark/offical-impression claim | **high** | Every artefact carries the unofficial notice; no Google/YouTube identity, icon, package name, or signing identity is used. |
| R5 | Feature areas (A–G) include watermark/audio editing on user media | medium | Every mutating command requires `--i-own-or-am-authorized`; the original is hashed before and after every operation and the tool aborts if it changed. |
| R6 | "Copyright check" phrasing could be read as a Content ID clearance service | **high** | The rights module is explicitly a **local similarity check against user-supplied references**; it never says "Content ID", never promises clearance, and its remediation list contains no evasion options. |
| R7 | "Save to device" could be read as a downloader | **high** | The save command accepts **local files only** and refuses URLs; the policy text points users at the platform's own offline feature. |
| R8 | `huggingface.co` blocked ⇒ no ASR weights | blocker for transcription | The ASR layer ships **adapters plus full timing/format machinery** and raises an actionable `BlockedError`; it never fabricates a transcript. |
| R9 | No Devanagari font in this container | medium (environment) | The caption layer reports font support honestly and warns before a Hindi burn-in renders tofu boxes. |
| R10 | `.venv/` was not git-ignored | low | Added `/.venv/`, `__pycache__/`, `.pytest_cache/` to `.gitignore`. |

## 5. Realistic implementation proposal (as executed)

1. **Keep YT-RE exactly as it is.** No mapping, intermediary, match file, or Gradle file was
   edited. The `tools/` subprojects still build in an environment that has Java 17 + network.
2. **Add a self-contained `kartik-studio/` package** — pure Python, no Gradle, no Android — that
   provides the A–G feature set against a locally bundled ffmpeg, offline, with an explicit
   ownership attestation on every mutating operation.
3. **Document the boundary.** The eight UI screens of the brief (Home, Select Video, Analysis,
   Audio, Captions, Watermark, Export/Save, Review) are reproduced as **CLI sub-commands with
   the same names and the same order**, and the mapping is written out in `README.md`. A real
   Android UI is impossible from this repository (no app module, no SDK, blocked Maven).
4. **Ship evidence, not claims.** 250 automated tests over the real ffmpeg, plus a scripted
   end-to-end smoke run whose real output is quoted in `BUILD_REPORT.md`.

## 6. What remains genuinely blocked

* Building, signing, or installing an **Android APK** — no app module, no JDK, no SDK, blocked
  Maven hosts. No APK was produced and none is claimed.
* Running the **YT-RE Gradle tasks** (`enigma`, `jadx`, `buildTinyMappingFiles`, `buildNamedJar`,
  `matcher`) — same reason. They are untouched and still work wherever the prerequisites exist.
* **Speech recognition** with a real engine — `huggingface.co` is blocked and the bundled ffmpeg
  is built `--disable-whisper`. The adapters are complete and testable; the model weights are not
  present.
* **Downloading media from a platform** — deliberately not implemented and not permitted.
* **Any upload/publish automation** — deliberately not implemented. The hand-off is manual.

---

*Everything in this document was produced by running the commands quoted in it against this
working copy. Where a capability could not be exercised, it is listed as blocked rather than
described as working.*
