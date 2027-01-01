"""Feature E - captions/subtitles: parsing, editing, timing, export, burn-in.

Transcription itself is delegated to :mod:`kartik.asr` (local backends only);
this module owns the part that must be excellent regardless of where the words
came from: timestamps, review, correction, and export.  Nothing publishes and
nothing is rendered into a final video without going through a review pass.

Hindi (Devanagari) and English are first-class: both are exercised by the test
suite, including combining-mark round-trips and per-language reading budgets.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from . import ffmpeg as ff
from . import probe as pr
from .errors import MediaError
from .workspace import require_input, unique_output

#: characters-per-second reading budgets. These are editorial guidelines
#: (Netflix/BBC style), not laws; the report calls them out as warnings.
CHARS_PER_SECOND = {"en": 17.0, "hi": 15.0, "other": 15.0}
MIN_DISPLAY = 0.5
MAX_DISPLAY = 7.0
MAX_CHARS_PER_LINE = 42
MAX_LINES = 2

_TS_SRT = re.compile(
    r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})"
)
_TS_VTT = re.compile(r"(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})\s*-->\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})[,.](\d{1,3})")
_DEVANAGARI = re.compile(r"[\u0900-\u097F]")


@dataclass
class Cue:
    start: float
    end: float
    text: str
    speaker: str = ""

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.start)

    def clean(self) -> "Cue":
        text = "\n".join(" ".join(line.split()) for line in (self.text or "").splitlines()).strip()
        return Cue(self.start, self.end, text, self.speaker.strip())

    def as_dict(self) -> dict:
        return {"start": round(self.start, 3), "end": round(self.end, 3), "text": self.text, "speaker": self.speaker}

    @classmethod
    def from_dict(cls, d: dict) -> "Cue":
        return cls(float(d["start"]), float(d["end"]), str(d.get("text", "")), str(d.get("speaker", "")))


@dataclass
class CaptionTrack:
    cues: list[Cue] = field(default_factory=list)
    language: str = "en"
    source: str = ""
    provenance: str = "unknown"  # human | local-asr | external-asr | unknown

    def sorted(self) -> "CaptionTrack":
        self.cues.sort(key=lambda c: (c.start, c.end))
        return self

    def __len__(self) -> int:
        return len(self.cues)

    def as_dict(self) -> dict:
        return {
            "language": self.language,
            "provenance": self.provenance,
            "source": self.source,
            "cue_count": len(self.cues),
            "cues": [c.as_dict() for c in self.cues],
        }


# ---------------------------------------------------------------------------
# parsing
# ---------------------------------------------------------------------------

def parse_srt(text: str, *, language: str = "en") -> CaptionTrack:
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n").strip())
    cues: list[Cue] = []
    for block in blocks:
        lines = [l for l in block.split("\n") if l.strip() != ""]
        if not lines:
            continue
        idx = 0
        if not _TS_SRT.search(lines[0]) and len(lines) > 1:
            idx = 1  # skip numeric counter line
        joined = "\n".join(lines[idx:])
        m = _TS_SRT.search(joined)
        if not m:
            continue
        start = _mk(m.group(1), m.group(2), m.group(3), m.group(4))
        end = _mk(m.group(5), m.group(6), m.group(7), m.group(8))
        body = joined[m.end() :].strip("\n")
        cues.append(Cue(start, end, body))
    return CaptionTrack(cues=cues, language=language, source="srt").sorted()


def parse_vtt(text: str, *, language: str = "en") -> CaptionTrack:
    body = text.replace("\r\n", "\n").replace("\r", "\n")
    if body.lstrip().startswith("WEBVTT"):
        body = body.split("\n\n", 1)[1] if "\n\n" in body else ""
    cues: list[Cue] = []
    for block in re.split(r"\n\s*\n", body.strip()):
        if not block.strip() or block.strip().upper().startswith("NOTE"):
            continue
        m = _TS_VTT.search(block)
        if not m:
            continue
        groups = m.groups()
        start = _mk(groups[0] or "0", groups[1], groups[2], groups[3])
        end = _mk(groups[4] or "0", groups[5], groups[6], groups[7])
        lines = block.split("\n")
        ts_index = next(i for i, l in enumerate(lines) if "-->" in l)
        speaker = ""
        text_lines: list[str] = []
        for raw in lines[ts_index + 1 :]:
            # Two speaker conventions are supported: the VTT voice span
            # "<v Kartik>text" and the SRT-ish "- Kartik: text". Tags must be
            # read before they are stripped, or the label is lost.
            vm = re.search(r"<v\s+([^>]+)>(.*)", raw)
            if vm:
                speaker = speaker or vm.group(1).strip()
                raw = vm.group(2)
            else:
                sm = re.match(r"^\s*-\s*([^:>]{1,24}):\s*(.*)$", raw)
                if sm:
                    speaker = speaker or sm.group(1).strip()
                    raw = sm.group(2)
            text_lines.append(re.sub(r"<[^>]+>", "", raw))
        cues.append(Cue(start, end, "\n".join(text_lines).strip(), speaker))
    return CaptionTrack(cues=cues, language=language, source="vtt").sorted()


def _mk(h: str, m: str, s: str, ms: str) -> float:
    """Assemble seconds from timestamp parts; tolerates missing hours and 1-3 digit ms."""
    hh = str(h or "0").strip().rstrip(":") or "0"
    mm = str(m or "0").strip().rstrip(":") or "0"
    ss = str(s or "0").strip()
    millis = str(ms or "0").strip().ljust(3, "0")[:3]
    try:
        return int(hh) * 3600 + int(mm) * 60 + int(ss) + int(millis) / 1000.0
    except ValueError as exc:
        raise MediaError(f"unparsable subtitle timestamp ({h}:{m}:{s}.{ms}): {exc}") from exc


def read(path: str | Path, *, language: str | None = None) -> CaptionTrack:
    p = require_input(path)
    text = p.read_text(encoding="utf-8-sig", errors="replace")
    lang = language or _guess_language(text)
    if p.suffix.lower() in (".vtt", ".webvtt") or text.lstrip().startswith("WEBVTT"):
        return parse_vtt(text, language=lang)
    if p.suffix.lower() == ".json":
        data = json.loads(text)
        return CaptionTrack(
            cues=[Cue.from_dict(c) for c in data.get("cues", data if isinstance(data, list) else [])],
            language=data.get("language", lang),
            provenance=data.get("provenance", "unknown"),
            source=str(p),
        )
    return parse_srt(text, language=lang)


def _guess_language(text: str) -> str:
    return "hi" if _DEVANAGARI.search(text) else "en"


# ---------------------------------------------------------------------------
# serialisation
# ---------------------------------------------------------------------------

def to_srt(track: CaptionTrack) -> str:
    out = []
    for i, cue in enumerate(track.cues, 1):
        header = f"{i}\n" if not cue.speaker else f"{i}\n[{cue.speaker}]\n"
        out.append(f"{header}{_ts(cue.start)} --> {_ts(cue.end)}\n{cue.text}\n")
    return "\n".join(out).strip() + "\n"


def to_vtt(track: CaptionTrack) -> str:
    head = "WEBVTT - Kartik Studio captions (reviewed)\n"
    if track.language:
        head += f"Language: {track.language}\n"
    if track.provenance:
        head += f"Provenance: {track.provenance}\n"
    blocks = []
    for cue in track.cues:
        label = f"<v {cue.speaker}>" if cue.speaker else ""
        blocks.append(f"{_ts(cue.start, dot='.')} --> {_ts(cue.end, dot='.')}\n{label}{cue.text}")
    return head + "\n" + "\n\n".join(blocks) + "\n"


def to_json(track: CaptionTrack) -> str:
    return json.dumps(track.as_dict(), indent=2, ensure_ascii=False)


def to_txt(track: CaptionTrack) -> str:
    return "\n".join(f"[{ff.format_hms(c.start)}] {c.text}" for c in track.cues) + "\n"


def _ts(seconds: float, dot: str = ",") -> str:
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    if ms == 1000:
        s, ms = s + 1, 0
    return f"{h:02d}:{m:02d}:{s:02d}{dot}{ms:03d}"


def write(track: CaptionTrack, path: str | Path, *, fmt: str | None = None) -> Path:
    p = Path(path).expanduser()
    p.parent.mkdir(parents=True, exist_ok=True)
    fmt = fmt or {"srt": "srt", "vtt": "vtt", "json": "json", "txt": "txt"}.get(p.suffix.lower().lstrip("."), "srt")
    text = {"srt": to_srt, "vtt": to_vtt, "json": to_json, "txt": to_txt}[fmt](track)
    p.write_text(text, encoding="utf-8")
    return p


# ---------------------------------------------------------------------------
# editing operations (all non-destructive: they return new tracks)
# ---------------------------------------------------------------------------

def shift(track: CaptionTrack, seconds: float) -> CaptionTrack:
    return CaptionTrack([Cue(c.start + seconds, c.end + seconds, c.text, c.speaker) for c in track.cues], track.language, "shift", track.provenance)


def scale(track: CaptionTrack, factor: float) -> CaptionTrack:
    if factor <= 0:
        raise MediaError("timing scale factor must be > 0")
    return CaptionTrack([Cue(c.start * factor, c.end * factor, c.text, c.speaker) for c in track.cues], track.language, "scale", track.provenance)


def split_cue(cue: Cue, max_chars: int = MAX_CHARS_PER_LINE * MAX_LINES) -> list[Cue]:
    """Split one over-long cue into proportionally timed pieces."""
    words = cue.text.split()
    if len(cue.text) <= max_chars or len(words) < 2:
        return [cue]
    chunks: list[list[str]] = []
    current: list[str] = []
    running = 0
    for w in words:
        add = len(w) + (1 if current else 0)
        if running + add > max_chars and current:
            chunks.append(current)
            current, running = [w], len(w)
        else:
            current.append(w)
            running += add
    if current:
        chunks.append(current)
    texts = [" ".join(c) for c in chunks]
    total = sum(len(t) for t in texts) or 1
    out: list[Cue] = []
    cursor = cue.start
    span = cue.end - cue.start
    for i, t in enumerate(texts):
        piece = span * (len(t) / total)
        end = cue.end if i == len(texts) - 1 else cursor + piece
        out.append(Cue(round(cursor, 3), round(max(end, cursor + MIN_DISPLAY), 3), t, cue.speaker))
        cursor = end
    return out


def split_long(track: CaptionTrack, max_chars: int = MAX_CHARS_PER_LINE * MAX_LINES) -> CaptionTrack:
    cues: list[Cue] = []
    for c in track.cues:
        cues.extend(split_cue(c, max_chars))
    return CaptionTrack(cues, track.language, track.source, track.provenance)


def merge_short(track: CaptionTrack, *, max_gap: float = 0.24, max_chars: int = MAX_CHARS_PER_LINE * MAX_LINES) -> CaptionTrack:
    cues: list[Cue] = []
    for c in track.cues:
        if cues:
            prev = cues[-1]
            gap = c.start - prev.end
            if 0 <= gap <= max_gap and len(prev.text) + len(c.text) + 1 <= max_chars and prev.speaker == c.speaker:
                cues[-1] = Cue(prev.start, c.end, f"{prev.text} {c.text}".strip(), prev.speaker)
                continue
        cues.append(c)
    return CaptionTrack(cues, track.language, track.source, track.provenance)


def fix_overlaps(track: CaptionTrack, *, min_gap: float = 0.04) -> CaptionTrack:
    cues = sorted(track.cues, key=lambda c: (c.start, c.end))
    out: list[Cue] = []
    for c in cues:
        if out and c.start < out[-1].end:
            new_end = c.start - min_gap
            prev = out[-1]
            if new_end - prev.start >= MIN_DISPLAY:
                out[-1] = Cue(prev.start, new_end, prev.text, prev.speaker)
            else:  # previous cue would become unreadably short: drop the overlap instead
                c = Cue(prev.end + min_gap, max(prev.end + min_gap, c.end), c.text, c.speaker)
        out.append(c)
    return CaptionTrack(out, track.language, track.source, track.provenance)


def snap_to_speech(track: CaptionTrack, speech: Sequence[tuple[float, float]], *, tolerance: float = 0.45) -> tuple[CaptionTrack, dict]:
    """Move cue edges to the nearest speech boundary inside ``tolerance``."""
    if not speech:
        return track, {"snapped": 0, "reason": "no speech boundaries supplied"}
    points = sorted({round(t, 3) for span in speech for t in span})
    moved = 0

    def nearest(value: float) -> float | None:
        best, dist = None, tolerance
        for p in points:
            d = abs(p - value)
            if d <= dist:
                best, dist = p, d
        return best

    cues: list[Cue] = []
    for c in track.cues:
        ns, ne = nearest(c.start), nearest(c.end)
        new = Cue(c.start, c.end, c.text, c.speaker)
        changed = False
        if ns is not None and abs(ns - c.start) > 0.02:
            new = Cue(ns, max(new.end, ns + MIN_DISPLAY), c.text, c.speaker)
            changed = True
        if ne is not None and abs(ne - c.end) > 0.02 and ne > new.start + MIN_DISPLAY:
            new = Cue(new.start, ne, c.text, c.speaker)
            changed = True
        if changed:
            moved += 1
        cues.append(new)
    return CaptionTrack(cues, track.language, track.source, track.provenance), {"snapped": moved, "tolerance": tolerance, "boundaries": len(points)}


def speech_segments(video: str | Path, *, noise_db: float = -45.0, min_gap: float = 0.25, max_seconds: float = 600.0) -> list[tuple[float, float]]:
    """Derive speech on/off intervals from silence detection (bounded decode)."""
    from . import quality as q

    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    if info.audio is None:
        return []
    silences = q.detect_silence(p, noise_db=noise_db, min_duration=min_gap, duration=info.duration)
    dur = info.duration or (max_seconds if max_seconds else 0.0)
    spans: list[tuple[float, float]] = []
    cursor = 0.0
    for s in silences:
        if s["start"] > cursor + 0.05:
            spans.append((round(cursor, 3), round(min(s["start"], cursor + max_seconds), 3)))
        cursor = max(cursor, s["end"])
    if dur and cursor < dur - 0.05:
        spans.append((round(cursor, 3), round(dur, 3)))
    return spans


# ---------------------------------------------------------------------------
# validation / review
# ---------------------------------------------------------------------------

@dataclass
class CueIssue:
    cue_index: int
    code: str
    message: str
    severity: str = "warning"

    def as_dict(self) -> dict:
        return {"cue": self.cue_index, "code": self.code, "message": self.message, "severity": self.severity}


def review_track(track: CaptionTrack, *, video_duration: float | None = None) -> dict:
    """Editorial QC pass: what a human must look at before publishing."""
    issues: list[CueIssue] = []
    budget = CHARS_PER_SECOND.get(track.language, CHARS_PER_SECOND["other"])
    for i, c in enumerate(track.cues, 1):
        if not c.text.strip():
            issues.append(CueIssue(i, "empty", "cue has no text", "error"))
            continue
        if c.end <= c.start:
            issues.append(CueIssue(i, "non_positive_duration", f"end {c.end:.3f}s is not after start {c.start:.3f}s", "error"))
        if c.duration < MIN_DISPLAY:
            issues.append(CueIssue(i, "too_short", f"display time {c.duration:.2f}s < {MIN_DISPLAY}s"))
        if c.duration > MAX_DISPLAY:
            issues.append(CueIssue(i, "too_long", f"display time {c.duration:.2f}s > {MAX_DISPLAY}s"))
        chars = len(c.text.replace("\n", " "))
        cps = chars / c.duration if c.duration > 0 else 999
        if cps > budget:
            issues.append(CueIssue(i, "reading_speed", f"{cps:.1f} chars/s exceeds the {budget:.0f} chars/s budget for '{track.language}'"))
        if chars > MAX_CHARS_PER_LINE * MAX_LINES:
            issues.append(CueIssue(i, "too_many_chars", f"{chars} characters exceeds {MAX_CHARS_PER_LINE * MAX_LINES}"))
        if len(c.text.splitlines()) > MAX_LINES:
            issues.append(CueIssue(i, "too_many_lines", f"{len(c.text.splitlines())} lines exceeds {MAX_LINES}"))
        if "<" in c.text and ">" in c.text and not c.text.strip().startswith("<v "):
            issues.append(CueIssue(i, "inline_markup", "contains markup-like tags; review before export"))
        if video_duration and c.start < -0.01:
            issues.append(CueIssue(i, "negative_start", "cue starts before the beginning of the video", "error"))
        if video_duration and c.end > video_duration + 0.5:
            issues.append(CueIssue(i, "past_end", f"cue ends {c.end - video_duration:.2f}s after the video ends"))
    gaps = [
        CueIssue(i, "gap", f"{nxt.start - cur.end:.2f}s gap between cues", "info")
        for i, (cur, nxt) in enumerate(zip(track.cues, track.cues[1:]), 1)
        if nxt.start - cur.end > 3.0
    ]
    issues.extend(gaps)
    total_chars = sum(len(c.text) for c in track.cues)
    spoken = sum(c.duration for c in track.cues)
    return {
        "language": track.language,
        "provenance": track.provenance,
        "cues": len(track.cues),
        "total_characters": total_chars,
        "covered_seconds": round(spoken, 2),
        "average_chars_per_second": round(total_chars / spoken, 2) if spoken else 0.0,
        "issues": [x.as_dict() for x in issues],
        "issues_by_code": _tally(issues),
        "requires_human_review": True,
        "review_note": (
            "Machine-generated captions are drafts. Kartik Studio never marks a track as "
            "'approved' by itself - a person has to set --reviewed when publishing."
        ),
    }


def _tally(issues: Iterable[CueIssue]) -> dict:
    out: dict[str, int] = {}
    for i in issues:
        out[i.code] = out.get(i.code, 0) + 1
    return out


# ---------------------------------------------------------------------------
# burn-in / soft-track export
# ---------------------------------------------------------------------------

STYLE_DEFAULT = "Fontname=DejaVu Sans,Fontsize=13,PrimaryColour=&H00FFFFFF,OutlineColour=&H80000000,BorderStyle=1,Outline=1,Shadow=0,Alignment=2,MarginV=22"


def burn_in(
    video: str | Path,
    track: CaptionTrack,
    *,
    out_dir: str | Path | None = None,
    style: str = STYLE_DEFAULT,
    attested: bool = False,
    font: str | Path | None = None,
    fonts_dir: str | Path | None = None,
    cancel=None,
    on_progress=None,
) -> dict:
    """Render captions into a **copy** of the video (hard subs).

    The font is checked against the actual caption text before anything is
    written.  If the chosen font cannot render every character, the export
    is refused - a video full of empty boxes is worse than no video at all.
    """
    from .policy import require_attestation as _req

    _req(attested, what="burn subtitles into this media")
    from . import fonts

    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    if info.video is None:
        raise MediaError(f"{p.name}: no video stream to subtitle")
    out = unique_output(p, out_dir=out_dir, transform="kartik", suffix=".subbed", ext=p.suffix.lower() or ".mp4")
    srt_path = out.parent / f"{p.stem}.kartik.srt"
    srt_path.write_text(to_srt(track), encoding="utf-8")
    escaped = ff.quote_filter_path(srt_path)

    # Pick a font that can actually render this caption text, and refuse to
    # export if no suitable font is installed.
    text = " ".join(cue.text for cue in track.cues)
    chosen, note, missing = _resolve_font(text, track.language, font=font, fonts_dir=fonts_dir)
    if missing:
        raise MediaError(
            "the caption text contains characters that the chosen font cannot render "
            f"({', '.join(missing[:12])}). Installing a font that covers the script is "
            "required; Kartik Studio will not export broken square boxes. "
            + note
        )

    chain = f"subtitles=filename='{escaped}'" if "." in escaped else f"subtitles={escaped}"
    effective_style = style
    if chosen is not None:
        chain += f":fontsdir='{ff.quote_filter_path(chosen.parent)}'"
        # The renderer chooses a font by *name*, so the style has to name the
        # family that was picked - otherwise it falls back to a default font
        # with no glyphs for the script and every caption becomes a box.
        effective_style = _apply_font_family(style, fonts.font_family(chosen))

    if effective_style:
        chain += f":force_style='{effective_style}'"
    args = [
        "-y", "-i", str(p),
        "-vf", chain,
        "-c:v", "libx264" if ff.has_encoder("libx264") else "mpeg4",
        "-preset", "medium", "-crf", "20", "-pix_fmt", "yuv420p",
        "-c:a", "copy", "-movflags", "+faststart", str(out),
    ]
    if not info.audio:
        args = [a for a in args if a not in ("-c:a", "copy")]
    ff.run(args, duration=info.duration or None, cancel=cancel, on_progress=on_progress)
    srt_path.unlink(missing_ok=True)
    return {
        "kind": "burn-in",
        "output": str(out),
        "original": str(p),
        "original_unchanged": True,
        "cues": len(track.cues),
        "language": track.language,
        "style": style,
        "font": str(chosen) if chosen else None,
        "font_note": note,
        "note": "Hard subtitles cannot be switched off by viewers. Prefer an uploaded sidecar caption file where the platform supports it.",
    }


def _apply_font_family(style: str, family: str) -> str:
    """Put *family* into the ASS style's Fontname entry.

    The style is a comma-separated list of ``Key=Value`` pairs.  An existing
    ``Fontname`` is replaced; otherwise the family is prepended so the
    renderer's own default does not win.
    """
    if not family:
        return style
    if not style:
        return f"Fontname={family}"
    parts = style.split(",")
    out: list[str] = []
    replaced = False
    for part in parts:
        key, sep, _value = part.partition("=")
        if sep and key.strip().lower() == "fontname":
            out.append(f"Fontname={family}")
            replaced = True
        else:
            out.append(part)
    if not replaced:
        out.insert(0, f"Fontname={family}")
    return ",".join(out)


def _resolve_font(
    text: str,
    language: str,
    *,
    font: str | Path | None = None,
    fonts_dir: str | Path | None = None,
) -> tuple[Path | None, str, list[str]]:
    """Choose a font for this caption text.

    Returns ``(path, note, missing_characters)``.  ``missing_characters`` is
    empty when the font can render everything.
    """
    from . import fonts as fontlib

    scripts = fontlib.scripts_in_text(text)
    if not scripts:
        scripts = [fontlib.LANGUAGE_SCRIPT.get(language, "latin")]

    chosen, note = fontlib.find_font(
        scripts[0], prefer=font, extra_dir=fonts_dir
    )
    if chosen is None:
        if font:
            # The operator named a font explicitly; substituting a different
            # one behind their back would be wrong.  Say why it was refused.
            return None, note, sorted({c for c in text if c not in " \n\r\t"})
        # Look for any single font that covers *all* the scripts in use.
        for p in fontlib.available_fonts(fonts_dir):
            if all(s in fontlib.font_scripts(p) for s in scripts):
                chosen, note = p, f"{p.name} (covers {' + '.join(scripts)})"
                break
    if chosen is None:
        return None, note, sorted({c for c in text if c not in " \n\r\t"})

    missing = fontlib.font_covers_text(chosen, text)
    return chosen, f"{note}; font: {chosen.name}", missing


def font_support_note(language: str) -> str:
    """Tell the truth about whether the local fonts can render the script.

    The check is on the font's *glyph coverage*, read from the font file's
    ``cmap`` table - not on its name, which says nothing about what it can
    actually draw.
    """
    from . import fonts as fontlib

    script = fontlib.LANGUAGE_SCRIPT.get(language, "latin")
    path, note = fontlib.find_font(script)
    if path is None:
        return (
            f"WARNING: no installed font covers the {script} script. {note} "
            "Hindi burn-in would render as empty boxes, so it is refused."
        )
    return f"{script}-capable font available: {path.name}"


def load_json(path: str | Path) -> CaptionTrack:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return CaptionTrack(
        cues=[Cue.from_dict(c) for c in data.get("cues", [])],
        language=data.get("language", "en"),
        provenance=data.get("provenance", "unknown"),
        source=str(path),
    )
