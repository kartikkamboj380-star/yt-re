"""Feature C - advisory pre-publication rights review.

What this is: a *similarity* check.  It compares the audio fingerprint
(Chromaprint/AcoustID-style) and sampled visual hashes of the user's own export
against **reference material the user supplied locally** - their own masters,
licensed library files, or a label-supplied reference.

What this is deliberately not:

* it is not YouTube Content ID and cannot query it (private server-side system,
  no access, no attempt);
* it never uploads anything anywhere - the whole module is offline;
* it produces no verdict of "clear to publish", only matches / no indications /
  inconclusive, each with a score, a timestamp range and an uncertainty note;
* its remediation list contains no evasion options - a similarity alert must
  never be answered with pitch/tempo/crop/noise tricks.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable

from . import ffmpeg as ff
from . import probe as pr
from .errors import BlockedError, MediaError
from .policy import DISCLAIMER_RIGHTS, assert_local_input
from .workspace import require_input

MEDIA_SUFFIXES = {".mp4", ".mov", ".mkv", ".webm", ".m4a", ".mp3", ".wav", ".aac", ".flac", ".ogg", ".opus"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}

#: AcoustID-style tolerance: sub-fingerprints differing by <=6 bits are "the same".
BITS_TOLERANCE = 6
#: A candidate window needs this fraction of matching sub-fingerprints to count.
WINDOW_MATCH_RATIO = 0.62
VISUAL_HAMMING_LIMIT = 10
DISCLAIMER = DISCLAIMER_RIGHTS


@dataclass
class Reference:
    """One lawfully-held reference work, with the metadata the owner provided."""

    id: str
    path: str
    kind: str  # audio-video | audio | image
    fingerprint: str = ""
    windows: list = field(default_factory=list)  # [(start, end, fp), ...]
    visual: list = field(default_factory=list)  # [(time_or_none, hash_int), ...]
    title: str = ""
    owner: str = ""
    licence: str = ""
    licence_url: str = ""
    acquired: str = ""
    notes: str = ""

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "path": self.path,
            "kind": self.kind,
            "title": self.title,
            "owner": self.owner,
            "licence": self.licence,
            "licence_url": self.licence_url,
            "acquired": self.acquired,
            "notes": self.notes,
            "fingerprint_chars": len(self.fingerprint),
            "windows": len(self.windows),
            "visual_samples": len(self.visual),
        }


@dataclass
class Finding:
    reference_id: str
    reference_path: str
    kind: str  # audio-similarity | visual-similarity
    candidate_start: float
    candidate_end: float
    reference_start: float | None
    score: float
    method: str
    interpretation: str
    reference_meta: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        return {
            "reference_id": self.reference_id,
            "reference": self.reference_path,
            "match_type": self.kind,
            "candidate_time_range": [round(self.candidate_start, 2), round(self.candidate_end, 2)],
            "reference_time_range_start": round(self.reference_start, 2) if self.reference_start else None,
            "score": round(self.score, 3),
            "method": self.method,
            "explanation_of_uncertainty": self.interpretation,
            "reference_metadata": self.reference_meta,
        }


# ---------------------------------------------------------------------------
# fingerprint primitives
# ---------------------------------------------------------------------------

def decode_fingerprint(b64: str) -> list[int]:
    """Chromaprint base64 payload -> list of 32-bit sub-fingerprints."""
    import base64
    import struct

    if not b64:
        return []
    try:
        raw = base64.b64decode(b64.strip(), validate=False)
    except Exception as exc:  # noqa: BLE001
        raise MediaError(f"undecodable chromaprint fingerprint: {exc}") from exc
    if len(raw) % 4:
        raise MediaError(
            f"chromaprint payload is {len(raw)} bytes, not a whole number of 32-bit sub-fingerprints"
        )
    n = len(raw) // 4
    return [struct.unpack(">I", raw[i * 4 : i * 4 + 4])[0] for i in range(n)]


def bits_different(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


def similarity(candidate: str, reference: str, *, tolerance: int = BITS_TOLERANCE) -> dict:
    """Best-shift sub-fingerprint alignment between two fingerprints."""
    cand = decode_fingerprint(candidate)
    ref = decode_fingerprint(reference)
    if not cand or not ref:
        return {"matched": 0, "score": 0.0, "offset": 0, "reason": "empty fingerprint"}
    if len(cand) > len(ref):
        cand, ref = ref, cand  # keep candidate as the shorter probe
    best_offset, best_matched = 0, 0
    for off in range(0, max(1, len(ref) - len(cand) + 1), 1):
        matched = 0
        for i, c in enumerate(cand):
            if off + i >= len(ref):
                break
            if bits_different(c, ref[off + i]) <= tolerance:
                matched += 1
        if matched > best_matched:
            best_offset, best_matched = off, matched
    ratio = best_matched / max(1, len(cand))
    return {
        "matched": best_matched,
        "candidate_subfingerprints": len(cand),
        "reference_subfingerprints": len(ref),
        "score": round(ratio, 4),
        "offset": best_offset,
        "offset_seconds": round(best_offset / 2.0, 2),  # ~2 sub-fingerprints/second
        "duration_seconds": round(len(cand) / 2.0, 2),
    }


def visual_hash(image_path: str | Path) -> int | None:
    """64-bit difference hash (grayscale 9x8 -> adjacent-pixel gradients)."""
    from PIL import Image

    p = Path(image_path)
    if not p.is_file():
        return None
    with Image.open(p) as im:
        small = im.convert("L").resize((9, 8), Image.BILINEAR)
    px = list(small.getdata())
    value = 0
    for row in range(8):
        for col in range(8):
            left = px[row * 9 + col]
            right = px[row * 9 + col + 1]
            value = (value << 1) | (1 if left > right else 0)
    return value


def visual_similarity(a: int, b: int) -> int:
    return bin(a ^ b).count("1")


# ---------------------------------------------------------------------------
# extraction
# ---------------------------------------------------------------------------

def chromaprint(path: str | Path, *, start: float | None = None, duration: float | None = None) -> str:
    """Fingerprint a file (or one window of it) with the Chromaprint muxer.

    ffmpeg's Chromaprint muxer offers three output formats.  The default
    ("base64") writes the *compressed* Chromaprint payload, which is a
    delta-coded stream and cannot be compared sub-fingerprint by
    sub-fingerprint.  This module compares sub-fingerprints, so it asks for
    ``fp_format=raw``: one big-endian 32-bit value per fingerprint frame.
    The raw bytes are then base64-encoded by us, so the value is storable in
    JSON and comparable frame by frame.
    """
    if not ff.has_muxer("chromaprint"):
        raise BlockedError("this ffmpeg build has no Chromaprint support; audio similarity checks are blocked")
    p = require_input(path)
    args: list[str] = []
    if start is not None:
        args += ["-ss", f"{start:.3f}"]
    args += ["-i", str(p)]
    if duration is not None:
        args += ["-t", f"{duration:.3f}"]
    args += ["-vn", "-map", "0:a:0"]
    if "fp_format" in ff.muxer_options("chromaprint"):
        args += ["-fp_format", "raw"]
    args += ["-f", "chromaprint", "-"]
    raw = ff.capture_binary(args, timeout=600)
    if not raw:
        raise MediaError(f"chromaprint produced no fingerprint for {p.name}")
    import base64

    return base64.b64encode(raw).decode("ascii")


def fingerprint_windows(path: str | Path, *, window: float = 12.0, step: float = 6.0, max_seconds: float = 900.0) -> tuple[list, dict]:
    """Slide a fixed window over the audio so partial reuse is still detectable."""
    p = require_input(path)
    info = pr.probe(p, check_integrity=False)
    if info.audio is None:
        return [], {"reason": "no audio stream", "covered_seconds": 0.0}
    dur = min(info.duration or 0.0, max_seconds)
    if dur <= 0:
        return [], {"reason": "unknown duration", "covered_seconds": 0.0}
    windows: list = []
    t = 0.0
    while t < dur:
        span = min(window, dur - t)
        if span < 3.0:
            break
        try:
            fp = chromaprint(p, start=t, duration=span)
        except MediaError:
            break
        windows.append((round(t, 3), round(t + span, 3), fp))
        t += step
    capped = bool(info.duration and info.duration > max_seconds)
    return windows, {
        "covered_seconds": round(dur, 2),
        "windows": len(windows),
        "truncated_analysis": capped,
        "note": f"first {round(dur)} s analysed at {window:g}s windows / {step:g}s step"
        + (" - analysis capped, so absence of findings is NOT clearance" if capped else ""),
    }


def sample_frames(path: str | Path, *, every: float = 2.0, max_frames: int = 120, out_dir: str | Path | None = None) -> list:
    """Grab visual hashes of sampled frames (bounded work for long files)."""
    p = require_input(path)
    info = pr.probe(p, check_integrity=False)
    if info.video is None:
        return []
    work = Path(out_dir) if out_dir else Path.home() / ".cache" / "kartik-studio" / "visual"
    work.mkdir(parents=True, exist_ok=True)
    out = work / f"{p.stem}-%04d.png"
    dur = info.duration or 0.0
    count = max(1, min(max_frames, int((dur / every) if every else 1) or 1))
    pattern = f"select='not(mod(n\\,{max(1, int(every * (info.video.fps or 25)))}))',scale=64:36"
    ff.run(["-y", "-i", str(p), "-vf", pattern, "-frames:v", str(count), str(out)], duration=dur or None)
    samples: list = []
    for i, png in enumerate(sorted(work.glob(f"{p.stem}-*.png"))):
        h = visual_hash(png)
        if h is not None:
            samples.append((round(i * every, 3), h))
        png.unlink(missing_ok=True)
    return samples


# ---------------------------------------------------------------------------
# reference library
# ---------------------------------------------------------------------------

def load_library(library_dir: str | Path, *, windows: bool = True, max_seconds: float = 600.0) -> tuple[list[Reference], dict]:
    """Index locally supplied reference material.  Metadata sidecars are honoured.

    A sidecar ``<name>.rights.json`` next to a reference may record
    ``owner``/``licence``/``acquired``/``notes`` so a later reviewer can see
    *why* a match is expected (e.g. "my own master, released 2026").
    """
    root = Path(library_dir).expanduser()
    if not root.is_dir():
        raise BlockedError(f"reference library directory not found: {root}")
    refs: list[Reference] = []
    skipped: list[dict] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        suffix = path.suffix.lower()
        if suffix in (".rights.json", ".json"):
            continue
        meta = _read_sidecar(path)
        if suffix in IMAGE_SUFFIXES:
            h = visual_hash(path)
            refs.append(
                Reference(
                    id=path.name, path=str(path), kind="image",
                    visual=[(None, h)] if h is not None else [], **meta,
                )
            )
            continue
        if suffix not in MEDIA_SUFFIXES:
            continue
        try:
            fp = chromaprint(path)
        except (MediaError, BlockedError) as exc:
            skipped.append({"path": str(path), "reason": str(exc)[:180]})
            fp = ""
        win = []
        if windows and fp:
            try:
                win, _ = fingerprint_windows(path, window=12.0, step=12.0, max_seconds=max_seconds)
            except MediaError as exc:
                skipped.append({"path": str(path), "reason": f"windowing failed: {exc}"[:180]})
        visual = sample_frames(path, every=4.0, max_frames=24) if suffix in MEDIA_SUFFIXES and _has_video(path) else []
        refs.append(Reference(id=path.name, path=str(path), kind="audio-video" if visual else "audio",
                              fingerprint=fp, windows=win, visual=visual, **meta))
    stats = {
        "library": str(root),
        "references": len(refs),
        "fingerprinted": sum(1 for r in refs if r.fingerprint),
        "skipped": skipped,
        "warning": "" if refs else "reference library is empty - a rights review cannot clear anything",
    }
    return refs, stats


def _has_video(path: Path) -> bool:
    try:
        return pr.probe(path, check_integrity=False).video is not None
    except MediaError:
        return False


def _read_sidecar(path: Path) -> dict:
    for cand in (path.with_suffix(path.suffix + ".rights.json"), path.with_suffix(".rights.json")):
        if cand.is_file():
            try:
                data = json.loads(cand.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                return {}
            return {
                k: str(data.get(k, ""))
                for k in ("title", "owner", "licence", "licence_url", "acquired", "notes")
                if data.get(k) is not None
            }
    return {}


# ---------------------------------------------------------------------------
# review
# ---------------------------------------------------------------------------

REMEDIATION = [
    "Confirm you own this segment or hold written permission from the rights holder; record the evidence "
    "(licence file, release form, project session) alongside the export.",
    "Obtain a licence from the rights holder (or use the licence you already purchased for this purpose) "
    "and attach it as a .rights.json sidecar so future reviews show the basis.",
    "Replace the flagged segment with properly licensed material from a library whose licence covers this use.",
    "Re-record the segment yourself so the performance and master are yours.",
    "Mute or remove the flagged segment - Kartik Studio will render a preview of that cut first and never "
    "applies it to the original file.",
    "If the alert is a false positive (common with short clips, silence, or generic sound effects), note the "
    "reason in the review log rather than altering the audio to slip past matching.",
]

NOT_ALLOWED = [
    "Do not change pitch, tempo, or speed to defeat matching.",
    "Do not add noise, EQ, mirroring, cropping, frame drops, or overlays to defeat matching.",
    "Do not strip, cover, or replace another creator's attribution or watermark.",
    "Do not treat a low score here as proof that a claim will not happen.",
]


def review(
    candidate: str | Path,
    library_dir: str | Path | None = None,
    *,
    references: list[Reference] | None = None,
    window: float = 12.0,
    step: float = 6.0,
    max_seconds: float = 600.0,
    threshold: float = WINDOW_MATCH_RATIO,
    visual: bool = True,
    on_progress: Callable[[str, float], None] | None = None,
) -> dict:
    """Compare one export against the user's own reference library."""
    assert_local_input(str(candidate))
    p = require_input(candidate)
    refs = references if references is not None else load_library(library_dir or Path.cwd())[0]
    if not refs:
        return _report(p, [], {"references": 0, "warning": "no reference material supplied"}, "inconclusive",
                       extra_note="Nothing was compared, so this result says nothing about YouTube's own review.")

    if on_progress:
        on_progress("candidate audio fingerprint", 0.1)
    windows, cand_stats = fingerprint_windows(p, window=window, step=step, max_seconds=max_seconds)
    findings: list[Finding] = []

    for ref in refs:
        if not ref.fingerprint and not ref.windows:
            continue
        best: Finding | None = None
        for (c_start, c_end, c_fp) in windows:
            target = ref.windows and ref.windows or [(0.0, 0.0, ref.fingerprint)]
            for (r_start, _r_end, r_fp) in target:
                sim = similarity(c_fp, r_fp)
                if sim["score"] >= threshold:
                    f = Finding(
                        reference_id=ref.id,
                        reference_path=ref.path,
                        kind="audio-similarity",
                        candidate_start=c_start,
                        candidate_end=c_end,
                        reference_start=r_start,
                        score=sim["score"],
                        method=f"chromaprint alignment ({sim['matched']}/{sim['candidate_subfingerprints']} sub-fingerprints within {BITS_TOLERANCE} bits)",
                        interpretation=_uncertainty("audio", sim["score"]),
                        reference_meta=ref.as_dict(),
                    )
                    if best is None or f.score > best.score:
                        best = f
                    break
            if best:
                break
        if best:
            findings.append(best)

    if visual:
        if on_progress:
            on_progress("candidate visual hashes", 0.6)
        cand_visual = sample_frames(p, every=4.0, max_frames=24)
        for ref in refs:
            if not ref.visual:
                continue
            hits = 0
            times: list[float] = []
            for (t, h) in cand_visual:
                for (rt, rh) in ref.visual:
                    if h is not None and rh is not None and visual_similarity(h, rh) <= VISUAL_HAMMING_LIMIT:
                        hits += 1
                        times.append(t)
                        break
            if hits and hits >= max(2, int(0.3 * len(cand_visual))):
                score = hits / max(1, len(cand_visual))
                findings.append(
                    Finding(
                        reference_id=ref.id,
                        reference_path=ref.path,
                        kind="visual-similarity",
                        candidate_start=min(times) if times else 0.0,
                        candidate_end=max(times) if times else 0.0,
                        reference_start=None,
                        score=score,
                        method=f"dHash 64-bit, {hits}/{len(cand_visual)} sampled frames within {VISUAL_HAMMING_LIMIT} bits",
                        interpretation=_uncertainty("visual", score),
                        reference_meta=ref.as_dict(),
                    )
                )

    status = "matches-found" if findings else "no-indications"
    if cand_stats.get("truncated_analysis") or cand_stats.get("windows", 0) == 0:
        status = "inconclusive"
    if on_progress:
        on_progress("done", 1.0)
    return _report(p, findings, {**cand_stats, "references": len(refs)}, status)


def _uncertainty(kind: str, score: float) -> str:
    if kind == "audio":
        band = "strong" if score >= 0.85 else "moderate" if score >= 0.7 else "weak"
        return (
            f"{band} audio similarity (score {score:.2f}). Chromaprint matches acoustic content, not ownership: "
            "a hit can mean the same song was re-recorded, licensed to both parties, sampled, or that a short/quiet "
            "segment coincidentally aligned. A miss can mean the reference was louder/quieter, re-encoded, or that the "
            "matching material was never in your library. This is an alert, not a legal conclusion."
        )
    return (
        f"visual similarity on {score * 100:.0f}% of sampled frames. dHash is coarse: stock footage, screen "
        "recordings, static slides, and re-encodes all collide. It proves neither ownership nor infringement."
    )


def _report(path: Path, findings: list[Finding], stats: dict, status: str, *, extra_note: str = "") -> dict:
    return {
        "kind": "rights-review",
        "candidate": str(path),
        "status": status,
        "disclaimer": DISCLAIMER,
        "findings": [f.as_dict() for f in findings],
        "finding_count": len(findings),
        "statistics": stats,
        "remediation_options": REMEDIATION,
        "prohibited_responses": NOT_ALLOWED,
        "advisory_only": True,
        "prediction_of_youtube_outcome": None,
        "note": extra_note
        or "Compare only against reference material you lawfully hold. No network service was contacted.",
    }


def write_report(report: dict, out_dir: str | Path, name: str = "rights-review") -> Path:
    d = Path(out_dir)
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{name}.json"
    p.write_text(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return p


def summary_lines(report: dict) -> list[str]:
    lines = [
        f"rights review: {report['status'].upper()}",
        f"references compared: {report.get('statistics', {}).get('references', 0)}",
        f"candidate analysed: {report.get('statistics', {}).get('covered_seconds', 0)} s "
        f"({report.get('statistics', {}).get('windows', 0)} window(s))",
    ]
    for f in report.get("findings", []):
        rng = f["candidate_time_range"]
        lines.append(f"  ! {f['match_type']} vs {Path(f['reference']).name} at {rng[0]:.1f}-{rng[1]:.1f}s, score {f['score']}")
        lines.append(f"    {f['method']}")
    if not report.get("findings"):
        lines.append("  no similarity indications against the supplied references")
    lines.append(f"  note: {report['disclaimer'][:180]}...")
    return lines


def iter_findings(report: dict) -> Iterable[Finding]:
    for f in report.get("findings", []):
        yield Finding(
            reference_id=f["reference_id"],
            reference_path=f["reference"],
            kind=f["match_type"],
            candidate_start=f["candidate_time_range"][0],
            candidate_end=f["candidate_time_range"][1],
            reference_start=f.get("reference_time_range_start"),
            score=f["score"],
            method=f["method"],
            interpretation=f["explanation_of_uncertainty"],
            reference_meta=f.get("reference_metadata", {}),
        )
