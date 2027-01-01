# SECURITY_AND_PRIVACY.md

**Scope:** Kartik Studio (`kartik-studio/`), the local media workflow added to this repository.
The upstream YT-RE mapping toolkit is a separate concern and is described at the end.

**Kartik Studio is an unofficial project.** It is not affiliated with, endorsed by, or sponsored
by YouTube, Google LLC, or any rights holder, and it never contacts a private YouTube system.

---

## 1. Threat model in one paragraph

The realistic risks for this tool are: (a) it modifies or destroys media the user cares about;
(b) it uploads or leaks content without permission; (c) it collects credentials or telemetry;
(d) it is used to infringe, or to defeat content matching; (e) it misleads the user about what
it checked. The design below addresses each of these directly.

---

## 2. Permissions

**Kartik Studio is a command-line program. It declares no OS permissions, ships no manifest,
registers no services, and opens no ports.**

| Access | When | Why |
|---|---|---|
| Read a file the user names on the command line | every command | the input media |
| Write inside the output directory the user names | every mutating command | the produced copy |
| Write inside `~/.cache/kartik-studio` (override with `KARTIK_CACHE_DIR`) | transiently | badge PNGs, 16 kHz PCM, ASR working files, scene-score scratch files |
| Spawn `ffmpeg` | every media command | the only external process it starts |
| Network | **never** | — |

### 2.1 No Android permissions, because there is no Android app

There is no `AndroidManifest.xml` and no app module in this repository (see `AUDIT_REPORT.md`).
Consequently there is no `READ_EXTERNAL_STORAGE`, `WRITE_EXTERNAL_STORAGE`,
`READ_MEDIA_VIDEO`, `READ_MEDIA_AUDIO`, `POST_NOTIFICATIONS`, `INTERNET` or `FOREGROUND_SERVICE`
declaration to review. When the Android app is built elsewhere, the expected set is limited to
media read/write on scoped storage and **no** `INTERNET` permission for the processing features.

## 3. Network use

**Kartik Studio performs no network I/O at all.**

* There is **no** `socket`, `ssl`, `urllib`, `http`, `requests`, `httpx` or `aiohttp` import in
  `kartik/`. Verified with:

  ```bash
  grep -rnE "^\s*(import|from)\s+(socket|ssl|urllib|http|requests|httpx|aiohttp)" kartik-studio/kartik/
  # (no matches)
  ```

* A test enforces it: `tests/test_rights.py::test_network_is_never_touched` monkey-patches
  `socket.socket.connect` and `socket.create_connection` to raise, then runs a full rights
  review. Any attempt to open a connection fails the test.

* No DNS lookup, no telemetry beacon, no crash reporting, no update check, no analytics.

### 3.1 The one deliberate exception, and why it is safe

The **optional** ASR backends are local programs:

* `faster-whisper` — a local Python model. Weights must already exist on the machine
  (`$KARTIK_ASR_MODEL_DIR`). Kartik Studio **never downloads models** and says so in the error
  message when no backend is present.
* `whisper.cpp` — a local binary (`$KARTIK_WHISPER_CPP`) plus a local GGML model
  (`$KARTIK_WHISPER_MODEL`).

There is **no cloud transcription path**. `asr.transcribe()` raises `BlockedError` if
`allow_network=True` is passed, and the consent flag is mandatory even for the local backends so
that the manifest records the acknowledgement.

### 3.2 The rights review is offline by construction

The rights module compares your export against files **you** put in a directory you choose. It
does not query, and cannot query, Content ID or any other matching service. The disclaimer it
prints says exactly that.

## 4. Data handling

| Data | Where it goes | Retention |
|---|---|---|
| input media | read only | you keep it; the tool never deletes or overwrites it |
| processed media | the output directory you name | you keep it |
| hashes (SHA-256) | in memory, and in the manifest / sidecar JSON | with the output |
| PCM for analysis | `~/.cache/kartik-studio` (or `$KARTIK_CACHE_DIR`) | temporary; deleted when the job ends |
| badge PNG, scene-score files | same cache | temporary |
| caption text | the output directory you name | you keep it |
| ASR intermediate WAV | same cache | deleted after the run |

**Nothing is written to a location the user did not name**, apart from the cache directory,
whose location is documented and overridable.

### 4.1 Originals are protected structurally, not just by convention

1. every mutating command requires `--i-own-or-am-authorized`;
2. the input is hashed (SHA-256) and sized **before** any work starts;
3. the output is always a **new** file with a `.kartik.*` name — never the input path;
4. the input is re-hashed **afterwards**; if a single byte changed, the run aborts with
   `SAFETY VIOLATION: original was modified during export`;
5. the export pipeline deletes its intermediate renders from `<out_dir>/.kartik-work` when it
   finishes, and the directory is removed even if the run fails.

Tests: `tests/test_workspace.py` (including `test_verify_detects_deleted_original`),
`tests/test_save_export.py::test_export_runs_full_pipeline_and_writes_manifest`.

### 4.2 Disk space

A render refuses to start if the destination cannot hold the result
(`workspace.ensure_space`, with a 15 % safety margin). Long-file work is bounded rather than
unbounded: audio analysis stops at 600 s, rights fingerprinting at 600 s, frame sampling at 120
frames.

## 5. Secrets

* Kartik Studio **never asks for, reads, stores, logs, or transmits** passwords, cookies,
  OAuth tokens, API keys, signing keys, or device credentials. There is no credential store, no
  keychain integration, and no `.env` reading.
* The ASR module reads two **environment variables that point at local files**
  (`KARTIK_ASR_MODEL_DIR`, `KARTIK_WHISPER_CPP`, `KARTIK_WHISPER_MODEL`). Their *values* are
  paths, never secrets.
* The `.gitignore` excludes `.venv/` and cache directories, so the local virtualenv (which
  contains the downloaded ffmpeg binary) cannot be committed by accident.

## 6. Logging and error reporting

* All diagnostics go to **stderr**; machine-readable output goes to **stdout** as JSON.
* No file is written to a log directory. Errors are printed once, with the exception type and a
  plain-language message.
* ffmpeg's own stderr is captured, not streamed to a log file, and only the tail is included in
  an error message.
* Nothing from the media (metadata, tags, paths) is transmitted anywhere.

## 7. Export order and integrity

The MP4 and Matroska structural checks are implemented in pure Python inside this repository
(`kartik/probe.py`) — no third-party parser, no shelling out to `unzip`/`mkvextract`, no
dependency on an external binary that could be swapped out.

The ffmpeg binary is resolved from, in order: the `KARTIK_FFMPEG` environment variable, a system
`ffmpeg` on `PATH`, and finally the `imageio-ffmpeg` wheel's bundled static build. Every filter,
encoder and muxer it uses is **probed at runtime** (`ffmpeg.has_filter`, `has_encoder`,
`has_muxer`), so the tool degrades with a clear message instead of emitting an invalid command.

## 8. Known risks and honest limitations

| Risk | Status |
|---|---|
| **Users may treat the rights review as a clearance check.** | Mitigated in wording, but still a real risk. The report, the CLI output and the manifest all state that it is a local similarity check, not Content ID, not a legal opinion, and that it cannot predict a claim. `no-indications` never becomes "cleared". |
| **A similarity score can be wrong in both directions.** | Documented per finding. A hit can mean a re-record, a licence, a sample, or coincidence; a miss can mean the reference was re-encoded or never in your library. |
| **The tool could be misused to alter media in order to dodge matching.** | The remediation list contains no such option; `policy.py` bans evasion filter tokens in generated graphs and asserts it after every chain is built; `rights.py` explicitly forbids them in its "not offered by this tool" list. |
| **ASR output can be wrong.** | Captions are always marked `requires_human_review`, and `confirm_for_publish` refuses to proceed until a human passes `--captions-reviewed`. |
| **Audio processing can degrade the source.** | The chain is conservative and switchable stage by stage; the original is always kept; the tool reports speech-ratio loss and a noise-floor rise; `--keep-original-audio` skips the chain entirely; an A/B preview is available. |
| **Burned-in subtitles cannot be switched off.** | Stated in the output of every burn-in, and sidecar captions are preferred. |
| **A Hindi burn-in renders boxes without a Devanagari font.** | Detected and reported before rendering. |
| **The bundled ffmpeg binary is a third-party binary with its own licence.** | It is not vendored into the repository; it is installed by `pip` into the ignored virtualenv, and its licence (LGPL/GPL as built) is unaffected by this project's CC0 grant. |
| **No sandboxing.** | The tool runs with the user's own permissions on the user's own files, exactly like `ffmpeg` does. It does not elevate privileges. |
| **Python dependency supply chain.** | Four direct dependencies (`imageio-ffmpeg`, `numpy`, `scipy`, `pillow`); all are widely used, permissively licensed, and installed from PyPI. `requirements.txt` is provided for pinning. |

## 9. What is *not* in this project, by design

No DRM bypass, no paywall or access-control circumvention, no stream extraction or downloader,
no scraping, no private-API usage, no upload automation, no telemetry, no credential collection,
no obfuscated code, no hidden behaviour, no ad-fraud or spam logic, and no attribution or
watermark stripping.

---

## 10. The upstream YT-RE toolkit

YT-RE is a reverse-engineering toolkit for the YouTube Android app. It is a **build-time** tool:
it deobfuscates a user-supplied APK locally with Enigma/JADX and produces mappings. It performs
no network access as part of its own operation beyond Gradle dependency resolution, it holds no
credentials, and it ships no APK.

Two points specific to this fork:

1. **No APK is included.** The upstream README asks the user to download a version-matched YouTube
   APK themselves and place it at the repo root. That was **not** done here, nothing was
   downloaded, and no APK is committed. `.gitignore` already excludes `/*.apk`.
2. **YT-RE's own network use is Gradle's.** When it is built, Gradle resolves Fabric Filament,
   Enigma and JADX from `maven.fabricmc.net` and Maven Central. Those are build-time dependency
   fetches for open-source libraries, not media downloads and not credentialed calls.
