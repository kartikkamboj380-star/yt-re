# IMPLEMENTATION_PLAN.md — Kartik Studio

**Scope:** turn the `yt-re` fork into an unofficial, local, owner-consented media workflow
("Kartik") covering features **A–G**, while leaving the YT-RE reverse-engineering toolkit
untouched and working.

**Status:** implemented and tested. See `BUILD_REPORT.md` for the commands and real output, and
`FINAL_SUMMARY.md` for the honest IMPLEMENTED / PARTIALLY IMPLEMENTED / NOT IMPLEMENTED /
BLOCKED split.

---

## 1. Architecture

```
kartik-studio/                     <- new, self-contained, Gradle-independent
├── kartik/
│   ├── errors.py     typed errors + one human-readable describe()
│   ├── policy.py     the single source of safety truth (attestation, evasion ban, disclaimers)
│   ├── ffmpeg.py     ffmpeg discovery, capability probing, cancellable runs, loudnorm parser
│   ├── workspace.py  hashing, safe names, unique outputs, free-space guard, temp workspaces
│   ├── probe.py      ffmpeg -i parsing + pure-Python MP4/Matroska structural integrity walk
│   ├── quality.py    feature F: resolution/fps/DAR/black/silence/scene/clipping/loudness report
│   ├── watermark.py  feature A: @kartikkamboj badge, geometry, preview, apply
│   ├── audio.py      feature D: conservative chain, hum detection, before/after measurement
│   ├── captions.py   feature E: SRT/VTT parse+write, timing edits, review, burn-in
│   ├── asr.py        feature E: faster-whisper / whisper.cpp adapters + consent gate
│   ├── rights.py     feature C: Chromaprint + dHash similarity review (advisory only)
│   ├── save.py       feature B: local "save to device", offline policy note
│   ├── handoff.py    feature G: export pipeline, manifest, confirmation gate, hand-off
│   ├── cli.py        argparse front end, 13 sub-commands, --json everywhere
│   └── __main__.py   `python -m kartik`
├── tests/            250 tests, all against the real bundled ffmpeg
├── pytest.ini
└── README.md
```

### 1.1 The one hard rule

**`policy.py` is the only place that decides what is allowed.** Every other module calls into it.
That makes the safety rules auditable in one file and impossible to bypass accidentally:

| Guard | Where it is enforced |
|---|---|
| Ownership attestation before any mutating render | `policy.require_attestation` → watermark / audio / captions / export |
| Local files only (no URLs, no stream extraction) | `policy.assert_local_input` → captions / asr / rights / save |
| No evasion filter tokens in any generated graph | `policy.assert_not_evasion` → audio chain, quality |
| No credits/attribution stripping | `policy.CREDIT_STRIP_PATTERNS` |
| Unofficial notice on every artefact | `policy.DISCLAIMER_UNOFFICIAL` → manifest, CLI output |

### 1.2 Why the Android app could not be the delivery vehicle

The brief asks for eight named UI screens. This repository has **no app module**, no
`AndroidManifest.xml`, no Kotlin sources, no JDK, no Android SDK, and five blocked Maven hosts
(evidence in `AUDIT_REPORT.md` §3.1). Rather than fake an app, the eight screens are reproduced
as **eight CLI sub-commands in the same order**, and the mapping table is published in
`kartik-studio/README.md`:

| Brief screen | CLI equivalent | Feature |
|---|---|---|
| Home | `kartik info` | environment, capabilities, policy |
| Select Video | `kartik inspect <file>` | probe + integrity |
| Analysis | `kartik quality <file>` | F |
| Audio | `kartik enhance <file>` | D |
| Captions | `kartik captions <action> <file>` | E |
| Watermark | `kartik watermark <file>` | A |
| Export / Save | `kartik export <file>` / `kartik save <src> <dest>` | G / B |
| Review | `kartik rights review` + `kartik manifest` + `kartik confirm` | C / G |

## 2. Dependencies

| Dependency | Why | Version used | Licence |
|---|---|---|---|
| Python | runtime | 3.11.2 | — |
| `imageio-ffmpeg` | ships a **static** ffmpeg binary, so no system install is needed | 0.8.2 (ffmpeg n9.0.2) | BSD-2 / ffmpeg LGPL/GPL as built |
| `numpy` | PCM analysis (peak, clipping, noise floor, Welch PSD for hum) | 2.4.6 | BSD-3 |
| `scipy` | signal helpers | 1.17.1 | BSD-3 |
| `pillow` | watermark badge rendering (RGBA PNG) | 13.0.0 | MIT-CMU |
| `pytest` | test runner | 9.2.0 | MIT |

No API keys, no tokens, no accounts, no telemetry, no network calls at runtime. Optional ASR
backends (`faster-whisper`, `whisper.cpp`) are **not** installed and are not required.

## 3. Phase-by-phase plan (as executed)

### Phase 0 — Repository audit → `AUDIT_REPORT.md`
Facts recorded with the commands that produced them; risks listed; blockers stated up front.

### Phase 1 — Safe foundation
* Backup branch `backup/pre-kartik-4ba9c82` at the start hash `4ba9c82…`.
* Feature branch `arena/996def90-yt-re`; **no history rewriting**, no force pushes.
* New `kartik-studio/` package with `policy.py` as the safety spine.
* `.gitignore` extended with `/.venv/`, `__pycache__/`, `.pytest_cache/`.
* Baseline: `pytest` green before any feature work.

### Phase 2 — Local media workflow
* `probe.py` — container/streams/tags + **structural integrity** by walking the MP4 box tree and
  the Matroska EBML tree in pure Python (no ffprobe dependency), reporting truncation.
* `watermark.py` — nine placements, safe-area rectangles (`player-ui`, `title-safe`,
  `action-safe`, `none`), badge rendered with PIL, `--preview` PNG before any export, applied
  output written to a **new** `*.kartik.watermarked.*` file plus a JSON sidecar.
* `captions.py` — SRT/VTT/JSON/TXT read+write, shift/scale/split/merge/overlap-fix, snap to real
  speech boundaries, review report with reading-speed budgets, `subtitles=` burn-in.
* `save.py` — copy a local file to a destination directory, verify by SHA-256, never overwrite
  silently, refuse URLs, print the offline policy note.

### Phase 3 — Audio and video processing
* `audio.py` — high-pass → optional mains-hum notches → denoise → de-ess → EQ → compression →
  two-pass `loudnorm` → limiter, all intensity-scaled and all individually switchable.
  * `detect_hum()` uses a Welch PSD with a two-sided guarded median reference and a −70 dB
    significance floor, which is what stops a 440 Hz tone from being reported as 60 Hz hum.
  * `measure_source()` vs `measure_first_pass()`: the before/after comparison always uses the
    *untouched* source measurement, so the numbers are honest.
  * `--keep-original-audio` keeps the original track; no "studio quality" claim is made.
* `quality.py` — resolution/fps/DAR/duration/black frames/silence/scene cuts/clipping/missing
  audio/integrity. **Every issue carries a suggestion; nothing is ever auto-applied.**
  Scene detection writes `metadata=print` to a *file* (piping it to stdout loses the data).

### Phase 4 — Rights review
* `rights.py` — Chromaprint sub-fingerprint alignment (raw `fp_format=raw`, because ffmpeg's
  default base64 output is the *compressed* payload and cannot be compared frame by frame) plus
  dHash visual similarity.
* References are **only** what the user put in the library folder, optionally annotated by a
  `<name>.rights.json` sidecar.
* Output states: `matches-found` / `no-indications` / `inconclusive`, each finding carries match
  type, timestamp range, score, source file, metadata and an **uncertainty paragraph**.
* The remediation list contains only lawful options; the prohibited list explicitly forbids
  pitch/tempo/noise/crop/mirror tricks.
* The disclaimer says in plain words that this **is not Content ID** and cannot predict a claim.

### Phase 5 — Platform integration
* No private YouTube API is used or invented. Upload is a **manual** step.
* `handoff.py` writes `KARTIK-MANIFEST.json` (schema `kartik.manifest/1`) with the source
  checksum, the output checksum, every stage's status, tool versions, and the network statement
  `"used": false`.
* `confirm_for_publish()` refuses to mark an export publishable until the attestation is given,
  unacknowledged rights findings are resolved, and captions have been read by a human.
* Hand-off output: reveal-in-file-manager command, `adb push` line, and Android `ACTION_SEND`
  sample code — all marked as manual, none executed automatically.

### Phase 6 — QA and release readiness
* 250 automated tests, all green, all against the real ffmpeg.
* Scripted end-to-end smoke run covering all thirteen sub-commands; output quoted verbatim in
  `BUILD_REPORT.md`.
* Negative-path tests: no attestation, unreadable/missing file, empty reference library,
  truncated analysis, insufficient space, cancellation, URL input, unknown command.
* **No APK is produced** — there is no app module to build, and publishing is not requested.

## 4. Acceptance criteria → where each is proven

| Acceptance criterion | Proof |
|---|---|
| YT-RE functionality still works | No upstream file edited; `git diff` vs `4ba9c82` touches only `.gitignore` and new paths. Android build unverifiable here (documented). |
| No original media overwritten or deleted | `workspace.stamp`/`sha256_file` before and after every stage; `handoff._run` raises `SAFETY VIOLATION` if the source changed; `tests/test_workspace.py`, `tests/test_save_export.py` |
| Watermarking opt-in and ownership-limited | `--i-own-or-am-authorized` gate, per-file spec, `--preview` before export, new output file only; `tests/test_watermark.py`, `tests/test_cli.py` |
| Download/save respects platform rules | `save` refuses URLs; offline policy note points at the official offline feature; `tests/test_save_export.py::test_save_refuses_a_url` |
| Copyright check is advisory and uses authorised references | `rights` requires a local library directory, states the non-Content-ID disclaimer, offers no evasion; `tests/test_rights.py` (15 tests) |
| Audio enhancement preserves intelligibility, keeps an original fallback | speech-ratio regression check in `audio.compare`; `--keep-original-audio`; A/B preview; `tests/test_audio.py` |
| Captions editable and reviewable before publishing | SRT/VTT/JSON/TXT edit + `review_track` + `requires_human_review` gate in `confirm_for_publish`; `tests/test_captions.py` |
| No DRM/access-control/detection-evasion features | `policy.EVASION_OPERATIONS`, `EVASION_FILTER_TOKENS`, `EVASION_COMBOS` asserted in `tests/test_policy.py`; rights remediation list checked to contain no evasion wording |
| No telemetry, credentials, auto-publish or background transfers | No `socket`/`urllib`/`requests` import in `kartik/`; `tests/test_rights.py::test_network_is_never_touched` monkeypatches `socket.connect` to explode; manifest records `"network": {"used": false}` |
| All builds/tests reported were really run | `BUILD_REPORT.md` quotes the commands and their real output |

## 5. Known limitations (planned, not discovered by accident)

1. **No Android UI** — impossible from this repository (see §1.2).
2. **No real ASR** — the adapters are complete but no model weights could be fetched
   (`huggingface.co` unreachable). The CLI raises an actionable error naming the exact install
   and model steps. Captions remain fully usable for authored/imported text.
3. **No Devanagari font in this container** — a Hindi burn-in renders tofu boxes here. The tool
   detects this and warns before rendering. Installing `fonts-noto-devanagari` fixes it.
4. **VMAF score is unavailable** — the bundled ffmpeg lacks `--enable-libvmaf`. The quality
   report uses measurable proxies (resolution, fps, black frames, clipping, loudness) instead.
5. **Rights review is a similarity check, not a claim predictor** — by design, and stated so.
