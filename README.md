# Kartik Studio — unofficial local media workflow toolkit

> **Unofficial.** Kartik Studio is an independent project. It is **not affiliated with,
> endorsed by, or sponsored by YouTube, Google LLC, or the YT-RE mapping project**, and it does
> not use any private YouTube system. "Kartik" here is the name of this local toolkit, not a
> YouTube product.

Kartik Studio is a small, offline, owner-consented media toolkit that lives **alongside** the
YT-RE mappings in this fork. YT-RE is a reverse-engineering toolkit for the YouTube *Android
app*; Kartik Studio is a *local video/audio/caption workflow* for files **you already hold**.
The two do not share code, build files, or runtime.

---

## What it does

| | Feature | Command |
|---|---|---|
| **A** | Optional `@kartikkamboj` watermark on **your own** media — placement, size, opacity, margin, safe area, PNG preview before export | `kartik watermark` |
| **B** | Legitimate "save to device": copy a local file to a destination folder, verified by SHA-256. **No downloader, no stream extraction, no DRM bypass** | `kartik save` |
| **C** | Advisory rights pre-check: audio/visual **similarity** against **reference material you supply locally**, with match type, timestamp range, confidence, source and uncertainty | `kartik rights review` |
| **C2** | Copyright-aware review and music handling: measure every audio stream, find the music that matches your library, **mute** it or **replace** it with licensed music, apply a mild **look** preset, and preview a still strip. Every report says plainly that none of this clears a copyright | `kartik copyright analyse/mute/replace/look/preview` |
| **D** | Conservative, optional audio chain (hum notch, denoise, de-ess, EQ, compression, EBU R128 loudness, limiter) with before/after measurements and an A/B preview | `kartik enhance` |
| **E** | Editable captions — SRT/VTT/JSON/TXT, timing tools, reading-speed review, sidecar export, hard burn-in with a **font that really covers the text** (Hindi included), optional local ASR | `kartik captions` |
| **F** | Non-destructive quality review — resolution, fps, DAR, duration, black frames, silence, scene cuts, clipping, missing audio, container integrity | `kartik quality` |
| **G** | Export + hand-off: one pipeline run, a `KARTIK-MANIFEST.json` that records everything, an explicit confirmation gate, and **manual** share instructions | `kartik export` / `kartik confirm` / `kartik handoff` |
| **A2** | Overlay-mark **detection and removal** on media you own: find a corner logo or preview stamp by how little it moves, then fill just that region with `delogo`, `removelogo` or a local blur — with an honest quality verdict and a preview | `kartik unmark detect/remove/preview` |

### What it will never do

* No DRM bypass, paywall circumvention, access-control bypass, or rate-limit evasion.
* No downloader, scraper, or stream extractor — `save` refuses URLs outright.
* No stripping of **someone else's** watermark or attribution. Removing a mark is only possible
  from media you own or are licensed to edit, only in explicitly named regions, and only with an
  ownership attestation; the intent check still refuses "strip the original creator's logo".
* No pitch/tempo/noise/EQ/crop/mirror tricks intended to defeat content matching.
* No uploads, no auto-publishing, no telemetry, no credential storage, no hidden network calls.
* No "Content ID clearance" claim, and no promise that a video will not receive a claim.
* No "studio quality" claims about the audio chain, and no claim that muting or replacing music
  makes a clip lawful.

---

## Requirements

* **Python 3.11+**
* **ffmpeg** — either a system install, or the static binary that `imageio-ffmpeg` installs
  (recommended; the project resolves it automatically).
* Optional: `faster-whisper` + local model weights for speech-to-text.

## Install

```bash
cd /path/to/yt-re
python3 -m venv .venv
.venv/bin/pip install -r kartik-studio/requirements.txt
```

`kartik-studio/` needs no installation — run it as a module from that directory:

```bash
cd kartik-studio
../.venv/bin/python -m kartik info
```

## Quick tour

```bash
# What is installed, what is missing, and what the policy is
../.venv/bin/python -m kartik info

# Presets: watermark placements, EQ curves, caption budgets
../.venv/bin/python -m kartik presets

# Container, streams and structural integrity (read-only)
../.venv/bin/python -m kartik inspect my-video.mp4

# Feature F - quality/content review, read-only, never changes the file
../.venv/bin/python -m kartik quality my-video.mp4

# Feature A - look before you leap: render one composited frame
../.venv/bin/python -m kartik watermark my-video.mp4 --preview /tmp/wm.png

# Feature A - apply to a NEW file (the original is never touched)
../.venv/bin/python -m kartik watermark my-video.mp4 --out-dir ./out \
    --i-own-or-am-authorized

# Feature D - conservative audio chain on a copy, with measurements
../.venv/bin/python -m kartik enhance my-video.mp4 --out-dir ./out \
    --i-own-or-am-authorized

# Feature E - review and edit an existing caption file
../.venv/bin/python -m kartik captions review captions.srt
../.venv/bin/python -m kartik captions shift  my-video.mp4 --input captions.srt \
    --seconds 0.4 --output fixed.srt

# Feature C - similarity review against YOUR OWN reference files
../.venv/bin/python -m kartik rights review --file my-video.mp4 --library ./my-library

# Feature C2 - measure the audio, then act on what you find
../.venv/bin/python -m kartik copyright analyse my-video.mp4 --library ./my-library
../.venv/bin/python -m kartik copyright mute my-video.mp4 --segment 12:19 \
    --out-dir ./out --i-own-or-am-authorized
../.venv/bin/python -m kartik copyright replace my-video.mp4 --with-music licensed-bed.m4a \
    --out-dir ./out --i-own-or-am-authorized
../.venv/bin/python -m kartik copyright look my-video.mp4 --preset natural \
    --out-dir ./out --i-own-or-am-authorized

# Feature A2 - find an overlay mark on your own footage, then clean just that region
../.venv/bin/python -m kartik unmark detect my-video.mp4
../.venv/bin/python -m kartik unmark preview my-video.mp4 --out /tmp/unmark.png
../.venv/bin/python -m kartik unmark remove my-video.mp4 --region 500,317,113,19 \
    --out-dir ./out --i-own-or-am-authorized

# Feature G - full pipeline + manifest, then explicit confirmation
../.venv/bin/python -m kartik export my-video.mp4 --out-dir ./out \
    --watermark --audio --captions captions.srt --i-own-or-am-authorized
../.venv/bin/python -m kartik confirm ./out/KARTIK-MANIFEST.json \
    --i-own-or-am-authorized --captions-reviewed

# Feature B - copy a local file to a destination folder
../.venv/bin/python -m kartik save my-video.mp4 ~/Downloads
```

Every command supports `--json` for machine-readable output.

---

## The eight screens

The brief for this project names eight screens. There is **no Android app module in this
repository**, and no JDK, no Android SDK, and no reachable Maven hosts — so a real Android UI
cannot be built here (evidence: `AUDIT_REPORT.md`). The same eight screens are delivered as
eight CLI sub-commands, in the same order:

| Screen | Command | What it shows |
|---|---|---|
| **Home** | `kartik info` | tool versions, feature availability, ASR backends, the policy list |
| **Select Video** | `kartik inspect <file>` | container, streams, duration, bitrate, integrity walk |
| **Analysis** | `kartik quality <file>` | feature F report: issues, suggestions, scene/timeline |
| **Audio** | `kartik enhance <file>` | chain preview (`--audit`), before/after metrics, A/B render |
| **Captions** | `kartik captions <action> <file>` | review, shift, scale, split, merge, snap, burn, transcribe |
| **Watermark** | `kartik watermark <file>` | geometry plan, PNG preview, then apply |
| **Rights** | `kartik copyright analyse <file>` | stream loudness, music/visual matches, and what to do about them |
| **Review** | `kartik rights review`, `kartik manifest`, `kartik confirm` | similarity findings, manifest summary, publish gate |
| **Export / Save** | `kartik export` / `kartik save` | pipeline + manifest, or a verified local copy |

---

## Permissions, data and privacy

**Kartik Studio is a desktop CLI. It requests no OS permissions and has no manifest.**

* It reads only the files you name on the command line.
* It writes only to the output directory you name, plus a cache under
  `~/.cache/kartik-studio` (temporary PCM, badge images, ASR working files).
* It makes **no network connections**. There is no `socket`, `urllib`, `requests` or `httpx`
  import anywhere in `kartik/`; a test asserts that a rights review raises if a socket connect
  is attempted.
* It stores **no credentials, tokens, API keys or cookies**, and asks for none.
* It sends **no telemetry**. Nothing is reported anywhere.
* Optional ASR backends run **locally**. There is no cloud transcription path, and
  `--allow-network` is not offered for transcription.

Full detail: [`SECURITY_AND_PRIVACY.md`](SECURITY_AND_PRIVACY.md).

## Originals are never modified

Every mutating command:

1. requires `--i-own-or-am-authorized` (the attestation that you own the media or are
   authorised to edit it);
2. records the input's SHA-256 and size before starting;
3. writes its output to a **new** file (`*.kartik.watermarked.*`, `*.kartik.audio.*`,
   `*.kartik.subbed.*`, `*.kartik.export.*`, `*.kartik.muted.*`, `*.kartik.replaced.*`,
   `*.kartik.finished.*`, `*.kartik.unmarked.*`);
4. re-reads the input afterwards and **aborts with a safety error** if a single byte changed.

## Limits worth knowing

* **Rights review ≠ clearance.** It compares your export against reference files *you* supply.
  It is not YouTube Content ID, it is not a legal opinion, and a low score does not mean a claim
  will not happen.
* **Muting music ≠ clearance.** `kartik copyright mute` and `kartik copyright replace` remove or
  swap an audio bed. They do not remove the copyright in it, and they do not make the footage
  lawful to publish. Every report says so, and a *visual* match is reported separately from a
  music match — swapping the music does nothing about it.
* **A removed mark is a filled patch.** `kartik unmark` interpolates over the region it was told
  to clean. Where the mark covered moving content the result is soft and visible; the tool
  grades its own work (good/fair/poor) and tells you which it was.
* **ASR needs weights.** Without `faster-whisper` + a local model directory, `kartik captions
  transcribe` stops with an actionable message. It never invents a transcript.
* **Hindi burn-in needs a Devanagari font.** `fontpkg-noto-sans-devanagari` (installed with
  `requirements.txt`) provides one. Without a font that really covers the script, libass renders
  boxes — the tool now reads the font's own coverage table and refuses to export rather than
  burning in tofu.
* **No VMAF.** The bundled ffmpeg has no `--enable-libvmaf`, so the quality report uses
  measurable proxies instead of a perceptual score.
* **Long files are bounded.** Audio analysis is capped at 600 s / 16 kHz mono; the rights
  review caps at 600 s and marks the result `inconclusive` when it truncates.

## Repository layout

```
yt-re/                     upstream YT-RE mappings toolkit (untouched)
├── mappings/ intermediaries/ matches/ tools/   <- YT-RE, unchanged
└── kartik-studio/         <- this project
    ├── kartik/            the package
    ├── tests/             359 tests
    └── README.md          detail for this sub-project
```

## Tests

```bash
cd kartik-studio
../.venv/bin/python -m pytest -q
```

See `BUILD_REPORT.md` for the environment, the exact command, and the real result.

## Licence and attribution

YT-RE is CC0 1.0 and its `HEADER` notice is retained. Kartik Studio is original work in this
same repository and is released under the repository's CC0 1.0 licence. The bundled ffmpeg
binary keeps its own licence (LGPL/GPL as built); no ffmpeg source is copied into this
repository.

**Third-party notices:** ffmpeg (via `imageio-ffmpeg`), NumPy (BSD-3), SciPy (BSD-3),
Pillow (MIT-CMU). No third-party code is vendored into the repository.
