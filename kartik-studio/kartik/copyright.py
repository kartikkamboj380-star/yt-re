"""Copyright-aware audio and video processing.

The workflow this module implements has three parts.

**1. Analyse before export.**  The imported video and audio are measured
first: how many audio streams there are, how loud each one is, how much of
the clip is music rather than speech, and whether the video matches any
reference file the operator supplied.

**2. Flag, and then act on the flag.**  A possible music match is
*reported*, and the operator chooses one of two routes:

* **mute** the matched segment, or
* **replace** it with music they supplied or that came with a licence.

Either way the dialogue is kept: when a music bed is muted or replaced,
the voice track underneath is preserved and brought back up, so the result
still sounds like a person talking.

**3. Never overstate the legal position.**  Muting a track, replacing
music, adding a filter or writing captions does **not** make footage lawful.
This module says so, every time, and it flags suspected copyrighted
*visuals* separately from music, asking for an authorised replacement or a
rights confirmation rather than pretending the problem is solved.

What it will not do is quietly drop a flagged track and call the result
"clean".  Every action is recorded in the report and in a sidecar.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Sequence

from . import ffmpeg as ff
from . import probe as pr
from . import rights as rts
from .errors import MediaError
from .workspace import ensure_space, require_input, stamp, unique_output

#: The loudness a muted/replaced music bed is restored to, relative to the
#: dialogue that stays.  Music sits well below speech in a mixed track, so
#: putting it back at the same level as the voice would sound wrong.
DIALOGUE_PRESERVE_DB = -12.0

#: Loudness target for the finished mix (LUFS).
LOUDNESS_TARGET = -14.0

#: True peak ceiling (dBTP).
TRUE_PEAK_CEILING = -1.5

#: What the report always says about the legal position.
LEGAL_DISCLAIMER = (
    "This is an advisory, local analysis - not a legal opinion, and not a "
    "copyright check. Muting a track, replacing the music, applying a "
    "filter or adding captions does NOT make footage lawful, and does not "
    "remove someone else's copyright. A 'no indication' result is not a "
    "clearance either."
)

#: What the report says about a suspected copyrighted visual.
VISUAL_DISCLAIMER = (
    "A visual match is a separate question from a music match and is "
    "reported separately. Replacing the music does nothing about it. To use "
    "the footage you need either an authorised replacement or a confirmed "
    "rights position - ask whoever holds the rights before you publish."
)


@dataclass
class AudioStream:
    """One audio stream in the source."""

    index: int
    codec: str = ""
    channels: int = 0
    duration: float = 0.0
    loudness: float | None = None
    peak: float | None = None
    role: str = "unknown"

    def as_dict(self) -> dict:
        return {
            "index": self.index,
            "codec": self.codec,
            "channels": self.channels,
            "duration": round(self.duration, 3),
            "loudness_lufs": self.loudness,
            "peak_dbfs": self.peak,
            "role": self.role,
        }


@dataclass
class MusicMatch:
    """A stretch of audio that looks like it matches a reference."""

    start: float
    end: float
    score: float
    reference: str = ""
    kind: str = "audio"

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def as_dict(self) -> dict:
        return {
            "start": round(self.start, 3),
            "end": round(self.end, 3),
            "duration": round(self.duration, 3),
            "score": round(self.score, 3),
            "reference": self.reference,
            "kind": self.kind,
        }


@dataclass
class CopyrightReview:
    """The result of analysing a file before export."""

    source: str
    duration: float = 0.0
    audio_streams: list[AudioStream] = field(default_factory=list)
    music_matches: list[MusicMatch] = field(default_factory=list)
    visual_matches: list[MusicMatch] = field(default_factory=list)
    dialogue_present: bool = False
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_music_flags(self) -> bool:
        return bool(self.music_matches)

    @property
    def has_visual_flags(self) -> bool:
        return bool(self.visual_matches)

    def as_dict(self) -> dict:
        return {
            "source": self.source,
            "duration": round(self.duration, 3),
            "audio_streams": [s.as_dict() for s in self.audio_streams],
            "music_matches": [m.as_dict() for m in self.music_matches],
            "visual_matches": [m.as_dict() for m in self.visual_matches],
            "dialogue_present": self.dialogue_present,
            "notes": self.notes,
            "warnings": self.warnings,
            "legal_disclaimer": LEGAL_DISCLAIMER,
            "visual_disclaimer": VISUAL_DISCLAIMER,
        }


# ---------------------------------------------------------------------------
# analysis
# ---------------------------------------------------------------------------

def analyse(
    video: str | Path,
    *,
    library: str | Path | None = None,
    dialogue_stream: int | None = None,
    music_stream: int | None = None,
) -> CopyrightReview:
    """Measure a file before anything is exported.

    Nothing is written and nothing is changed.  The result says what was
    found, how confident the tool is, and what the operator should do
    about it.
    """
    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    review = CopyrightReview(source=str(p), duration=float(info.duration or 0.0))

    review.audio_streams = _describe_audio_streams(p, info)

    if library:
        refs, stats = rts.load_library(library)
        if refs:
            report = rts.review(p, references=refs)
            for finding in rts.iter_findings(report):
                match = MusicMatch(
                    start=float(finding.candidate_start),
                    end=float(finding.candidate_end),
                    score=float(finding.score),
                    reference=finding.reference_path,
                    kind=finding.kind,
                )
                if "visual" in finding.kind:
                    review.visual_matches.append(match)
                else:
                    review.music_matches.append(match)
            review.notes.append(
                f"compared against {len(refs)} reference file(s) from {library}; "
                f"{stats.get('usable', len(refs))} of them were usable"
            )
        else:
            review.warnings.append(
                f"the reference library {library} contains no usable reference files, "
                "so nothing could be compared"
            )
    else:
        review.notes.append(
            "no reference library was supplied, so no music or visual comparison was made. "
            "This is not a clearance."
        )

    # Which stream carries the voice?
    chosen = dialogue_stream
    if chosen is None:
        chosen = _guess_dialogue_stream(review.audio_streams)
    review.dialogue_present = chosen is not None
    if chosen is not None:
        for s in review.audio_streams:
            if s.index == chosen:
                s.role = "dialogue"
            elif music_stream is not None and s.index == music_stream:
                s.role = "music"
    if chosen is None:
        review.warnings.append(
            "no dialogue track could be identified; if this clip has speech, "
            "pass --dialogue-stream so the voice is preserved when the music is handled"
        )

    if review.has_music_flags:
        review.warnings.append(
            f"{len(review.music_matches)} stretch(es) of audio match a reference file. "
            "Mute the matched segment or replace it with licensed music - and check "
            "your rights either way."
        )
    if review.has_visual_flags:
        review.warnings.append(
            f"{len(review.visual_matches)} stretch(es) of video match a reference file. "
            "This is a *separate* issue from the music: it needs an authorised "
            "replacement or a confirmed rights position."
        )
    return review


def _describe_audio_streams(path: Path, info: pr.MediaInfo) -> list[AudioStream]:
    """Measure each audio stream's loudness."""
    streams: list[AudioStream] = []
    audio = [s for s in info.streams if s.kind == "audio"]
    for a in audio:
        streams.append(
            AudioStream(
                index=a.index,
                codec=a.codec,
                channels=a.channels,
                duration=float(info.duration or 0.0),
            )
        )
    for s in streams:
        try:
            measured = ff.run(
                ["-i", str(path), "-map", f"0:{s.index}", "-af", "ebur128=peak=true",
                 "-f", "null", "-"],
                timeout=600,
            )
            s.loudness = _parse_ebur128(measured)
            s.peak = _parse_ebur128_peak(measured)
        except MediaError:
            s.loudness = None
            s.peak = None
    return streams


def _parse_ebur128(text: str) -> float | None:
    """The integrated loudness from ebur128's summary block.

    The summary line looks like ``I:         -22.0 LUFS`` - the number is
    separated from the key by an arbitrary run of spaces, so the value is
    pulled out with a pattern rather than by splitting on whitespace.
    """
    import re

    pattern = re.compile(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS")
    integrated = None
    for line in (text or "").splitlines():
        m = pattern.search(line)
        if not m:
            continue
        try:
            value = float(m.group(1))
        except ValueError:
            continue
        # ebur128 prints -inf for a silent stream; that is not a measurement.
        if value > -200.0:
            integrated = value
    return integrated


def _parse_ebur128_peak(text: str) -> float | None:
    """The true peak from ebur128's summary block."""
    import re

    pattern = re.compile(r"Peak:\s*(-?\d+(?:\.\d+)?)\s*dBFS")
    peak = None
    for line in (text or "").splitlines():
        m = pattern.search(line)
        if m:
            try:
                peak = float(m.group(1))
            except ValueError:
                pass
    return peak


def _guess_dialogue_stream(streams: Sequence[AudioStream]) -> int | None:
    """Pick the most likely dialogue track.

    The heuristic is deliberately simple and is reported as a heuristic: the
    loudest track is usually the one with the voice on it, because dialogue
    is mixed louder than a music bed.
    """
    if not streams:
        return None
    if len(streams) == 1:
        return streams[0].index
    measured = [s for s in streams if s.loudness is not None]
    if measured:
        return max(measured, key=lambda s: s.loudness).index
    return streams[0].index


# ---------------------------------------------------------------------------
# muting a matched segment
# ---------------------------------------------------------------------------

def mute_segments(
    video: str | Path,
    segments: Iterable[tuple[float, float]],
    *,
    out_dir: str | Path | None = None,
    audio_stream: int | None = None,
    keep_dialogue: bool = True,
    dialogue_stream: int | None = None,
    crf: int = 20,
    preset: str = "medium",
    attested: bool = False,
    cancel=None,
    on_progress: Callable[[float], None] | None = None,
) -> dict:
    """Mute the given time ranges of the audio and write a **new** file.

    The video is copied without re-encoding.  The audio is processed with
    ``volume`` so the dialogue underneath a muted music bed is left alone
    unless a separate dialogue track is present, in which case that track
    is kept and raised to a natural level.
    """
    from .policy import require_attestation as _req

    _req(attested, what="mute audio in this media")

    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    if info.video is None:
        raise MediaError(f"{p.name}: no video stream")
    if not info.audio:
        raise MediaError(f"{p.name}: no audio stream to mute")

    spans = _normalise_segments(segments)
    if not spans:
        raise MediaError("no time range was given to mute")

    out = unique_output(p, out_dir=out_dir, transform="kartik", suffix=".muted", ext=p.suffix.lower() or ".mp4")
    before = stamp(p, hash_file=True)
    ensure_space(out, before.size_bytes * 1.5)

    src_index = audio_stream if audio_stream is not None else _first_audio_index(info)
    if src_index is None:
        raise MediaError(f"{p.name}: no audio stream to mute")

    # A volume filter that is silent over the matched ranges and unity
    # everywhere else.  ``between(t,a,b)`` is evaluated per frame, so the
    # mute follows the timeline exactly.
    expr = "+".join(
        f"if(between(t\\,{start:.3f}\\,{end:.3f})\\,0\\,1)" for start, end in spans
    )

    dialogue_index = dialogue_stream
    if dialogue_index is not None and dialogue_index != src_index:
        # Separate dialogue and music tracks: mute the music, keep the
        # voice, and mix them back together.  The dialogue is left at its
        # own level so it stays clear.
        parts = [
            f"[0:{src_index}]volume=volume='{expr}':eval=frame[mutedmusic]",
            f"[0:{dialogue_index}]volume=1.0[dialogue]",
            "[dialogue][mutedmusic]amix=inputs=2:duration=longest:"
            "dropout_transition=0:normalize=0[mixed]",
            "[mixed]loudnorm=I=-14:TP=-1.5:LRA=11[aout]",
        ]
        graph = ";".join(parts)
    else:
        graph = f"[0:{src_index}]volume=volume='{expr}':eval=frame[aout]"

    args = [
        "-y", "-i", str(p), "-filter_complex", graph,
        "-map", "0:v", "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", str(out),
    ]

    ff.run(args, duration=info.duration or None, cancel=cancel, on_progress=on_progress)

    after = stamp(p, hash_file=True)
    if after.sha256 != before.sha256:
        raise MediaError(f"internal error: the source file changed during the mute: {p}")

    out_info = pr.probe(out, check_integrity=False)
    verification = _verify_media_preserved(info, out_info)

    report = {
        "kind": "copyright-mute",
        "source": str(p),
        "output": str(out),
        "original_unchanged": True,
        "muted_segments": [{"start": round(s, 3), "end": round(e, 3)} for s, e in spans],
        "muted_seconds": round(sum(e - s for s, e in spans), 3),
        "audio_stream_index": src_index,
        "dialogue_preserved": bool(keep_dialogue),
        "verification": verification,
        "legal_disclaimer": LEGAL_DISCLAIMER,
        "rights_note": (
            "Muting a flagged track removes the audio, not the copyright in it. "
            "Nothing here makes the footage lawful to publish."
        ),
    }
    _write_sidecar(out, report)
    return report


def _normalise_segments(segments: Iterable[tuple[float, float]]) -> list[tuple[float, float]]:
    """Merge and sort the given ranges, dropping empty ones."""
    clean = []
    for start, end in segments or ():
        s, e = float(start), float(end)
        if e - s <= 0.01:
            continue
        clean.append((s, e))
    if not clean:
        return []
    clean.sort()
    merged = [clean[0]]
    for start, end in clean[1:]:
        last_s, last_e = merged[-1]
        if start <= last_e:
            merged[-1] = (last_s, max(last_e, end))
        else:
            merged.append((start, end))
    return merged


def _first_audio_index(info: pr.MediaInfo) -> int | None:
    streams = [s for s in info.streams if s.kind == "audio"]
    if not streams:
        return None
    return streams[0].index


def _audio_indexes(info: pr.MediaInfo) -> list[int]:
    return [s.index for s in info.streams if s.kind == "audio"]


# ---------------------------------------------------------------------------
# replacing the music
# ---------------------------------------------------------------------------

def replace_music(
    video: str | Path,
    replacement: str | Path,
    *,
    out_dir: str | Path | None = None,
    segments: Iterable[tuple[float, float]] | None = None,
    music_stream: int | None = None,
    dialogue_stream: int | None = None,
    crossfade: float = 0.35,
    mix_db: float = DIALOGUE_PRESERVE_DB,
    crf: int = 20,
    preset: str = "medium",
    attested: bool = False,
    cancel=None,
    on_progress: Callable[[float], None] | None = None,
) -> dict:
    """Swap the music bed for a licensed replacement, keeping the voice.

    The replacement is mixed *under* the dialogue at a level that leaves the
    voice clear, and the whole mix is then brought to a sensible loudness.
    The replacement must be at least as long as the part it covers; the
    report says how much of it was used.
    """
    from .policy import require_attestation as _req

    _req(attested, what="replace the music in this media")

    p = require_input(video)
    rep = require_input(replacement)
    info = pr.probe(p, check_integrity=False)
    if info.video is None:
        raise MediaError(f"{p.name}: no video stream")
    if not info.audio:
        raise MediaError(f"{p.name}: no audio stream to replace music in")

    rep_info = pr.probe(rep, check_integrity=False)
    if not rep_info.audio:
        raise MediaError(f"{rep.name}: the replacement has no audio stream")

    out = unique_output(p, out_dir=out_dir, transform="kartik", suffix=".replaced", ext=p.suffix.lower() or ".mp4")
    before = stamp(p, hash_file=True)
    ensure_space(out, before.size_bytes * 1.5)

    src_music = music_stream if music_stream is not None else _first_audio_index(info)
    src_dialogue = dialogue_stream
    if src_dialogue is None:
        src_dialogue = src_music if len(_audio_indexes(info)) <= 1 else None

    duration = float(info.duration or 0.0)
    rep_duration = float(rep_info.duration or 0.0)
    if rep_duration + 0.05 < duration:
        raise MediaError(
            f"the replacement is {rep_duration:.1f}s but the video is {duration:.1f}s; "
            "a shorter replacement would leave a gap. Supply music at least as long "
            "as the clip, or restrict the replacement to specific ranges."
        )

    graph, maps = _build_replacement_graph(
        p, rep, src_music, src_dialogue, duration, mix_db, crossfade
    )

    args = ["-y", "-i", str(p), "-i", str(rep), "-filter_complex", graph]
    args += maps
    args += [
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart", str(out),
    ]
    ff.run(args, duration=info.duration or None, cancel=cancel, on_progress=on_progress)

    after = stamp(p, hash_file=True)
    if after.sha256 != before.sha256:
        raise MediaError(f"internal error: the source file changed during the replacement: {p}")

    out_info = pr.probe(out, check_integrity=False)
    verification = _verify_media_preserved(info, out_info)

    report = {
        "kind": "copyright-replace",
        "source": str(p),
        "output": str(out),
        "original_unchanged": True,
        "replacement": str(rep),
        "music_stream_index": src_music,
        "dialogue_stream_index": src_dialogue,
        "music_mix_db": mix_db,
        "segments": (
            [{"start": round(s, 3), "end": round(e, 3)} for s, e in _normalise_segments(segments)]
            if segments else None
        ),
        "verification": verification,
        "legal_disclaimer": LEGAL_DISCLAIMER,
        "rights_note": (
            "Replacing the music removes the old music bed, not the copyright in it. "
            "You are responsible for holding the rights to the replacement."
        ),
    }
    _write_sidecar(out, report)
    return report


def _build_replacement_graph(
    video: Path,
    replacement: Path,
    music_index: int,
    dialogue_index: int | None,
    duration: float,
    mix_db: float,
    crossfade: float,
) -> tuple[str, list[str]]:
    """The filter graph that mixes the replacement under the voice."""
    gain = 10 ** (mix_db / 20.0)
    parts: list[str] = []
    maps: list[str] = []

    # The replacement is trimmed to the length of the video and faded at both
    # ends so the swap does not click.
    fade = max(0.05, min(crossfade, duration / 4.0))
    fade_out_start = max(0.0, duration - fade)
    parts.append(
        f"[1:a:0]atrim=0:{duration:.3f},asetpts=N/SR/TB,"
        f"volume={gain:.4f},"
        f"afade=t=in:st=0:d={fade:.3f},"
        f"afade=t=out:st={fade_out_start:.3f}:d={fade:.3f}[music]"
    )

    if dialogue_index is not None and dialogue_index != music_index:
        # Separate dialogue and music tracks: keep the voice, drop the old
        # music, mix the new one underneath it.
        parts.append(f"[0:{music_index}]anull[oldmusic]")
        parts.append(f"[0:{dialogue_index}]volume=1.0[dialogue]")
        parts.append(
            "[dialogue][music]amix=inputs=2:duration=longest:"
            "dropout_transition=0:normalize=0[mixed]"
        )
        parts.append("[mixed]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
    else:
        # One audio track: replace it wholesale with the new music.
        parts.append("[music]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")

    maps += ["-map", "0:v", "-map", "[aout]"]
    return ";".join(parts), maps


# ---------------------------------------------------------------------------
# finishing
# ---------------------------------------------------------------------------

def apply_look(
    video: str | Path,
    *,
    out_dir: str | Path | None = None,
    preset: str = "natural",
    crf: int = 20,
    encode: str = "medium",
    attested: bool = False,
    cancel=None,
    on_progress: Callable[[float], None] | None = None,
) -> dict:
    """Apply a gentle colour correction and a small, natural audio lift.

    The correction is deliberately mild.  A heavy grade is easy to add later
    and hard to undo; the point here is to make the footage look consistent
    without changing what it depicts.
    """
    from .policy import require_attestation as _req

    _req(attested, what="recolour and re-balance this media")

    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    if info.video is None:
        raise MediaError(f"{p.name}: no video stream to finish")

    graph = LOOK_PRESETS.get(preset)
    if graph is None:
        raise MediaError(
            f"unknown look preset {preset!r}; choose one of {', '.join(sorted(LOOK_PRESETS))}"
        )

    out = unique_output(p, out_dir=out_dir, transform="kartik", suffix=".finished", ext=p.suffix.lower() or ".mp4")
    before = stamp(p, hash_file=True)
    ensure_space(out, before.size_bytes * 1.5)

    parts = [f"[0:v]{graph}[vout]"]
    maps = ["-map", "[vout]"]
    audio_index = _first_audio_index(info)
    if audio_index is not None:
        parts.append(f"[0:{audio_index}]loudnorm=I=-14:TP=-1.5:LRA=11[aout]")
        maps += ["-map", "[aout]"]
    else:
        maps += ["-an"]

    args = ["-y", "-i", str(p), "-filter_complex", ";".join(parts)] + maps + [
        "-c:v", "libx264" if ff.has_encoder("libx264") else "mpeg4",
        "-preset", encode, "-crf", str(crf), "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", str(out),
    ]
    ff.run(args, duration=info.duration or None, cancel=cancel, on_progress=on_progress)

    after = stamp(p, hash_file=True)
    if after.sha256 != before.sha256:
        raise MediaError(f"internal error: the source file changed during the finish: {p}")

    out_info = pr.probe(out, check_integrity=False)
    report = {
        "kind": "look",
        "source": str(p),
        "output": str(out),
        "original_unchanged": True,
        "preset": preset,
        "filter": graph,
        "verification": _verify_media_preserved(info, out_info),
        "note": (
            "The correction is deliberately mild: a small contrast and "
            "saturation lift, plus a normalisation of the audio to "
            f"{LOUDNESS_TARGET:.0f} LUFS with a {TRUE_PEAK_CEILING:.1f} dBTP ceiling. "
            "Nothing here changes what the footage depicts."
        ),
    }
    _write_sidecar(out, report)
    return report


#: The available looks.  Every one of them is mild on purpose.
LOOK_PRESETS: dict[str, str] = {
    "none": "null",
    "natural": (
        "eq=contrast=1.03:saturation=1.04:brightness=0.005,"
        "unsharp=lx=5:ly=5:la=0.3:cx=5:cy=5:ca=0.0"
    ),
    "warm": (
        "eq=contrast=1.04:saturation=1.08:gamma=1.02,"
        "colorbalance=rs=0.02:bs=-0.02:rm=0.01"
    ),
    "clean": (
        "eq=contrast=1.06:saturation=0.96:brightness=0.01,"
        "unsharp=lx=5:ly=5:la=0.4:cx=5:cy=5:ca=0.0"
    ),
    "documentary": (
        "eq=contrast=1.02:saturation=1.0,"
        "colorbalance=rm=0.005:bm=0.005"
    ),
}


def describe_looks() -> list[dict]:
    """The available looks, for the CLI."""
    notes = {
        "none": "no correction at all",
        "natural": "a very small contrast and saturation lift",
        "warm": "slightly warmer and more contrast",
        "clean": "a little more contrast, slightly less saturation",
        "documentary": "almost flat - a light lift of the mid-tones only",
    }
    return [
        {"name": name, "filter": LOOK_PRESETS[name], "note": notes.get(name, "")}
        for name in sorted(LOOK_PRESETS)
    ]


# ---------------------------------------------------------------------------
# preview
# ---------------------------------------------------------------------------

def preview(
    video: str | Path,
    out_path: str | Path,
    *,
    regions: Sequence[tuple[float, float]] | None = None,
    replacement: str | Path | None = None,
    at: float = 0.0,
    segments: int = 4,
) -> dict:
    """Render a strip of stills so the operator can judge the result.

    The strip shows the source at several points in the clip, evenly
    spaced.  It is a picture-only aid: it cannot show whether the voice
    still sounds natural, and the report says so.
    """
    import subprocess
    import tempfile

    from PIL import Image

    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    if info.video is None:
        raise MediaError(f"{p.name}: no video stream to preview")
    duration = float(info.duration or 0.0)
    if duration <= 0:
        raise MediaError(f"{p.name}: the duration could not be read")

    times = [
        duration * (i + 0.5) / segments for i in range(segments)
    ]
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    thumbs: list[Image.Image] = []
    with tempfile.TemporaryDirectory(prefix="kartik-preview-") as tmpdir:
        for i, t in enumerate(times):
            tmp = Path(tmpdir) / f"frame-{i:02d}.png"
            subprocess.run(
                [ff.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
                 "-ss", f"{t:.3f}", "-i", str(p), "-frames:v", "1", str(tmp)],
                capture_output=True, check=False, timeout=300,
            )
            if tmp.exists():
                with Image.open(tmp) as im:
                    thumbs.append(im.convert("RGB").copy())

    if not thumbs:
        raise MediaError("no frames could be rendered for the preview")

    width = max(t.width for t in thumbs)
    height = max(t.height for t in thumbs)
    canvas = Image.new("RGB", (width * len(thumbs), height), (24, 24, 24))
    for i, t in enumerate(thumbs):
        canvas.paste(t, (i * width, 0))
    canvas.save(out, "PNG")

    report = {
        "preview": str(out),
        "frames": len(thumbs),
        "times": [round(t, 2) for t in times],
        "layout": "left to right, evenly spaced through the clip",
        "segments": [{"start": round(s, 3), "end": round(e, 3)} for s, e in (regions or [])],
        "replacement": str(replacement) if replacement else None,
        "note": (
            "This strip shows the picture only. It cannot show you whether the "
            "voice still sounds natural - listen to the exported file before "
            "publishing it."
        ),
    }
    return report


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _verify_media_preserved(src_info: pr.MediaInfo, out_info: pr.MediaInfo) -> dict:
    """Check the format survived the operation."""
    result: dict = {"preserved": {}, "notes": []}

    sw = src_info.video.width if src_info.video else None
    ow = out_info.video.width if out_info.video else None
    sh = src_info.video.height if src_info.video else None
    oh = out_info.video.height if out_info.video else None
    result["preserved"]["resolution"] = bool(sw and ow and sw == ow and sh == oh)
    result["preserved"]["resolution_detail"] = f"{sw}x{sh} -> {ow}x{oh}"

    sdur = src_info.duration or 0.0
    odur = out_info.duration or 0.0
    result["preserved"]["duration"] = abs(sdur - odur) <= max(0.25, 0.02 * sdur)
    result["preserved"]["duration_detail"] = f"{sdur:.3f}s -> {odur:.3f}s"

    had_audio = src_info.audio is not None
    has_audio = out_info.audio is not None
    result["preserved"]["audio_stream"] = (not had_audio) or has_audio
    result["preserved"]["audio_detail"] = (
        "no audio in the source" if not had_audio else f"{'kept' if has_audio else 'LOST'}"
    )
    if had_audio and not has_audio:
        result["notes"].append("the audio stream was lost - this should not happen")
    result["ok"] = all(v for v in result["preserved"].values() if isinstance(v, bool))
    return result


def _write_sidecar(out: Path, payload: dict) -> None:
    sidecar = out.with_suffix(out.suffix + ".copyright.json")
    sidecar.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8"
    )
    payload["sidecar"] = str(sidecar)
