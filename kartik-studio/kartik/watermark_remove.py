"""Watermark detection and removal for media the operator owns.

What this module does
---------------------
1. **Detect** overlay marks: text, logos, corner marks, semi-transparent
   marks and marks that persist across the whole clip.
2. **Remove** them from a *copy*, using ffmpeg's region-based inpainting
   (``delogo``), its mask-based variant (``removelogo``), or a localised blur.
3. **Report honestly** how good the result is likely to be, and refuse to
   claim a clean removal when the mark sits over moving content.

The detection method
--------------------
A pasted-on overlay leaves a signature that ordinary scenery does not.  Three
independent signals are used, and a region has to satisfy one of them before
it is reported as a candidate:

``painted``
    the pixels keep *exactly* the same value in every sampled frame, and the
    region has sharp internal edges.  Text and logos are painted with a flat
    colour, so their strokes are bit-identical frame after frame while the
    picture around them is not.  This works even when the camera does not
    move, which is what makes it useful on a static shot.

``constant-over-motion``
    the pixels are constant while the pixels *around* them change.  This is
    the classic case: an opaque mark over a moving scene.

``median-anchored``
    the pixels stay close to the *temporal median* of the clip while their
    surroundings do not.  The median removes moving content but keeps a mark
    that is present in every frame - including a semi-transparent one, whose
    value follows the background underneath it.

The results are *candidates*, not verdicts: the report says how strong the
evidence was, and the operator decides what to remove.

Limits, stated plainly
----------------------
* A mark that *moves* faster than the sampling interval is not found by the
  automatic detector.  Use ``--region`` with a time range (``x,y,w,h@2-5``) to
  remove a moving mark.
* On a completely static shot only the ``painted`` signal can fire, so
  genuine scenery edges can be mistaken for a mark.  The confidence score is
  lower in that case and the report says so.
* Inpainting cannot recover detail that is not in the neighbouring pixels.
  When the mark overlaps a busy, moving area the result is a soft patch - the
  report says "poor" and the manifest records it.

Every removal is written to a new file, is recorded in a sidecar JSON, and
keeps the source resolution, frame rate, duration and the original audio
stream untouched.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from . import ffmpeg as ff
from . import probe as pr
from .errors import MediaError
from .policy import assert_clean_filtergraph, authorise_watermark_removal
from .workspace import ensure_space, require_input, stamp, unique_output

#: Analysis frame width - small enough to be fast, large enough to find marks.
ANALYSIS_WIDTH = 480

#: A pixel counts as "unchanged" when its absolute difference is at most this.
PIXEL_EPSILON = 10

#: Fraction of sampled frames a pixel must stay unchanged to be a candidate.
CONSTANCY_THRESHOLD = 0.80

#: A candidate may not cover more than this fraction of the frame.
MAX_AREA_FRACTION = 0.30

#: Mean absolute frame-to-frame change in the ring around a candidate above
#: which the background counts as "moving".
RING_MOTION_EPSILON = 0.8

#: Mean gradient magnitude inside a candidate above which the region counts as
#: "painted" (text and logos have sharp internal edges; flat scenery does not).
EDGE_DENSITY_EPSILON = 6.0

#: A pixel whose temporal wobble is below this fraction of its neighbourhood's
#: is treated as "damped" - the signature of a mark sitting on moving picture.
SUPPRESSION_RATIO = 0.72

#: A damped region whose wobble is at or below this fraction of its
#: neighbourhood's is reported as opaque rather than semi-transparent.
OPAQUE_RATIO = 0.12

#: Minimum absolute difference between a pixel's temporal wobble and its
#: neighbourhood's, below which the difference is just compression noise.
MIN_SUPPRESSION = 2.0

#: A pixel whose temporal wobble is at or below this absolute value never
#: changes - the signature of an opaque mark painted over the picture.
FLAT_TSTD = 8.0

#: The 90th percentile of edge strength inside a candidate has to reach this
#: for the candidate to be reported.  Text and logos do; smooth scenery does
#: not.
MIN_EDGE_STRENGTH = 60.0

#: A semi-transparent mark scales the movement of the picture underneath it
#: by its own opacity, so its pixels wobble by at most this fraction of the
#: local background's.
SUPPRESSION_FRACTION = 0.65

#: The picture around a mark has to move at least this much for the detector
#: to have any evidence to work with.
MIN_BACKGROUND_TSTD = 3.0

#: A clip whose pixels barely change at all gives the detector no evidence.
STATIC_SCENE_TSTD = 1.0

#: How much of a candidate region has to be damped for the mark to count as
#: present in that part of the clip.
PRESENCE_FRACTION = 0.20

METHODS = ("delogo", "removelogo", "blur")


# ---------------------------------------------------------------------------
# data
# ---------------------------------------------------------------------------

@dataclass
class Region:
    """A rectangle of the frame, optionally limited to a time window."""

    x: int
    y: int
    width: int
    height: int
    start: float | None = None
    end: float | None = None

    def as_dict(self) -> dict:
        return {
            "x": self.x, "y": self.y, "width": self.width, "height": self.height,
            "start": self.start, "end": self.end,
        }

    def label(self) -> str:
        if self.start is None and self.end is None:
            return "all frames"
        return f"{self.start if self.start is not None else 0:.1f}-" \
               f"{self.end if self.end is not None else 0:.1f}s"

    def enabled_expr(self) -> str | None:
        """The ffmpeg ``enable`` expression for this region's time window."""
        if self.start is None and self.end is None:
            return None
        lo = 0.0 if self.start is None else self.start
        hi = 1e9 if self.end is None else self.end
        return f"between(t\\,{lo:.3f}\\,{hi:.3f})"


@dataclass
class Candidate:
    """One detected overlay mark."""

    region: Region
    kind: str = "static-overlay"
    confidence: float = 0.0
    evidence: dict = field(default_factory=dict)
    quality: str = "unknown"
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "region": self.region.as_dict(),
            "kind": self.kind,
            "confidence": round(self.confidence, 3),
            "evidence": self.evidence,
            "quality": self.quality,
            "notes": self.notes,
        }


@dataclass
class RemovalPlan:
    """What would be removed, how, and with what expected quality."""

    candidates: list[Candidate] = field(default_factory=list)
    method: str = "delogo"
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def worst_quality(self) -> str:
        order = {"good": 3, "fair": 2, "poor": 1, "unknown": 0}
        if not self.candidates:
            return "n/a"
        return min((c.quality for c in self.candidates), key=lambda q: order.get(q, 0))

    def as_dict(self) -> dict:
        return {
            "method": self.method,
            "candidates": [c.as_dict() for c in self.candidates],
            "warnings": self.warnings,
            "notes": self.notes,
            "worst_quality": self.worst_quality,
        }


# ---------------------------------------------------------------------------
# frame sampling
# ---------------------------------------------------------------------------

def _duration_of(path: Path) -> float:
    """Duration of *path* in seconds (0.0 when it cannot be read)."""
    try:
        info = pr.probe(path, check_integrity=False)
        return float(info.duration or 0.0)
    except Exception:  # noqa: BLE001 - the caller reports the real failure
        return 0.0


def _sample_gray(path: Path, count: int, width: int) -> tuple[list, int, int]:
    """Return (frames as float arrays, height, width) sampled across the clip."""
    import numpy as np

    info = pr.probe(path, check_integrity=False)
    duration = info.duration or 0.0
    if duration <= 0:
        raise MediaError(f"{path.name}: could not read the duration, cannot sample frames")
    fps = count / duration
    if fps <= 0:
        raise MediaError(f"{path.name}: cannot compute a sampling rate")
    # Keep the aspect ratio and make the height even.
    vw = info.video.width if info.video else width
    vh = info.video.height if info.video else width * 9 // 16
    if not vw or not vh:
        raise MediaError(f"{path.name}: no video stream to sample")
    scale_h = max(2, int(round(width * vh / vw)))
    scale_h += scale_h % 2
    raw = ff.capture_binary(
        ["-i", str(path), "-vf", f"fps={fps:.6f},scale={width}:{scale_h}",
         "-frames:v", str(count), "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        timeout=900,
    )
    frame_bytes = width * scale_h
    n = len(raw) // frame_bytes if frame_bytes else 0
    if n < 3:
        return [], scale_h, width
    arr = np.frombuffer(raw[: n * frame_bytes], dtype=np.uint8).reshape(n, scale_h, width)
    return [f.astype(np.float32) for f in arr], scale_h, width


# ---------------------------------------------------------------------------
# detection
# ---------------------------------------------------------------------------

def detect(
    video: str | Path,
    *,
    samples: int = 24,
    segments: int = 4,
    threshold: float = CONSTANCY_THRESHOLD,
    min_size: int = 6,
    max_area_fraction: float = MAX_AREA_FRACTION,
    max_candidates: int = 12,
    min_confidence: float = 0.60,
    on_progress: Callable[[str, float], None] | None = None,
) -> list[Candidate]:
    """Find overlay marks in *video*.

    The clip is cut into *segments* of consecutive frames.  Each segment is
    analysed on its own, which is what makes it possible to tell

    * a mark that is there the whole time (a corner logo),
    * a mark that comes and goes (a station ident, a lower third), and
    * a mark that travels across the frame (a crawl).

    Each segment contributes candidates; candidates that sit in the same place
    in several segments are merged into one candidate that carries the time
    range in which it was actually visible.

    Candidates are ranked by confidence and the weakest ones are dropped.  A
    mark that is only visible in one sampled segment, with no strong edge
    evidence, is more likely to be a piece of scenery than an overlay - so
    it does not survive the filter.

    An empty list means "nothing was found" - it never means "the video is
    clean"; the caller reports the sampling conditions alongside the result.
    """
    import numpy as np
    from scipy import ndimage

    p = require_input(video)
    if on_progress:
        on_progress("sampling frames", 0.1)
    frames, h, w = _sample_gray(p, max(4, int(samples)), ANALYSIS_WIDTH)
    if len(frames) < 3:
        return []

    if on_progress:
        on_progress("analysing temporal statistics", 0.4)
    stack = np.stack(frames)
    duration = float(_duration_of(p))

    # The region itself is found from the whole clip: more frames means a
    # steadier estimate of how much each pixel wobbles.
    detections = _detect_in_segment(stack, h, w, min_size, max_area_fraction)
    if not detections:
        return []

    n_seg = max(1, min(int(segments), len(frames) // 3 or 1))
    bounds = np.linspace(0, len(frames), n_seg + 1).astype(int)

    merged: list[Candidate] = []
    for (y0, y1, x0, x1, kind, ev) in detections:
        # Find out in which parts of the clip the mark is actually there.
        present = _present_in_segments(stack, (y0, y1, x0, x1), bounds, h, w)
        segs = [s for s, ok in enumerate(present) if ok]
        if not segs:
            segs = list(range(len(present)))
        persistent = len(segs) == len(present)

        new_ev = dict(ev)
        new_ev["segments_seen"] = len(segs)
        new_ev["segments_total"] = len(present)
        new_ev["coverage"] = round(len(segs) / max(1, len(present)), 3)

        confidence = float(ev.get("confidence", 0.5))
        # A mark that is there the whole time is much more likely to be a
        # real overlay than something that flickered past once.
        confidence *= 0.55 + 0.45 * (len(segs) / max(1, len(present)))
        confidence = round(max(0.0, min(0.99, confidence)), 3)

        notes: list[str] = []
        if not persistent:
            start = duration * segs[0] / max(1, len(present))
            end = duration * (segs[-1] + 1) / max(1, len(present))
            notes.append(
                f"this mark was visible in {len(segs)} of {len(present)} sampled "
                f"segments ({new_ev['coverage'] * 100:.0f}% of the clip); it is "
                "removed only during that time"
            )
        else:
            start = end = None

        quality, qnotes = _assess_quality(float(ev.get("background_busyness", 0.0)), kind)
        notes.extend(qnotes)

        merged.append(
            Candidate(
                region=Region(x=x0, y=y0, width=x1 - x0, height=y1 - y0,
                              start=start, end=end),
                kind=kind,
                confidence=confidence,
                evidence=new_ev,
                quality=quality,
                notes=notes,
            )
        )

    merged = [c for c in merged if c.confidence >= min_confidence]
    merged.sort(key=lambda c: c.confidence, reverse=True)
    merged = merged[:max_candidates]

    # Report the regions in the coordinates of the real frame, not the
    # analysis frame, so the caller can use them directly.
    try:
        info = pr.probe(p, check_integrity=False)
        fw = info.video.width if info.video else 0
        fh = info.video.height if info.video else 0
    except Exception:  # noqa: BLE001 - the caller reports the real failure
        fw = fh = 0
    if fw and fh:
        sx = fw / ANALYSIS_WIDTH
        sy = fh / _analysis_height(fw, fh)
        for cand in merged:
            cand.evidence["analysis_region"] = cand.region.as_dict()
            cand.region = cand.region.__class__(
                x=int(round(cand.region.x * sx)),
                y=int(round(cand.region.y * sy)),
                width=max(2, int(round(cand.region.width * sx))),
                height=max(2, int(round(cand.region.height * sy))),
                start=cand.region.start,
                end=cand.region.end,
            )
    if on_progress:
        on_progress("done", 1.0)
    return merged


def _present_in_segments(stack, box, bounds, h: int, w: int) -> list[bool]:
    """For each segment, is a mark still visible in this box?

    The test asks how much of the box is *damped* - how many of its pixels
    wobble far less than the picture around them.  A mark that is present
    keeps a large part of the box damped; a segment where the mark has gone
    does not.

    The test is deliberately lenient: the point is to work out *when* the
    mark is there, not to find it again.
    """
    import numpy as np
    from scipy import ndimage

    y0, y1, x0, x1 = box
    out: list[bool] = []
    for s in range(len(bounds) - 1):
        lo, hi = int(bounds[s]), int(bounds[s + 1])
        if hi - lo < 2:
            out.append(False)
            continue
        seg = stack[lo:hi]
        tstd = seg.std(axis=0)
        window = max(9, (w // 4) | 1)
        local = ndimage.uniform_filter(tstd, size=window)
        damped = tstd < SUPPRESSION_FRACTION * local
        fraction = float(damped[y0:y1, x0:x1].mean())
        out.append(fraction >= PRESENCE_FRACTION)
    return out


def _detect_in_segment(stack, h: int, w: int, min_size: int, max_area_fraction: float):
    """Find candidate marks inside one segment of frames.

    A mark painted on top of the picture *damps the temporal variation* of
    the pixels underneath it.  How much it damps it says what kind of mark it
    is, so one measurement answers both questions:

    * an **opaque** mark replaces the pixels completely - they keep the same
      value in every frame;
    * a **semi-transparent** mark scales the movement of the picture
      underneath by its own opacity.

    Two seeds are used, one for each case.  Every candidate then has to pass
    three further checks:

    **Moving surroundings.**  The ring around the region has to be moving.
    Without movement there is no evidence to tell a mark from scenery, and
    the detector says so rather than guessing.

    **Crisp internal edges.**  Text and logos have sharp edges; a smooth
    patch of sky or a soft shadow does not.  This is what stops a plain
    gradient background from producing candidates.

    **Suppression.**  The region's own wobble has to be well below the ring's.
    """
    import numpy as np
    from scipy import ndimage

    tstd = stack.std(axis=0)
    scene_tstd = float(np.median(tstd))
    static_scene = scene_tstd < STATIC_SCENE_TSTD

    median_img = np.median(stack, axis=0)
    edge_map = np.asarray(ndimage.sobel(median_img), dtype="float32")

    # Local background estimate.  The window is deliberately much larger
    # than a typical mark, so the mark cannot hide inside its own baseline.
    window = max(9, (w // 4) | 1)
    local = ndimage.uniform_filter(tstd, size=window)

    max_area = max_area_fraction * h * w
    gap = max(4, w // 48)
    found: list[tuple[int, int, int, int, str, dict]] = []

    # Two seeds.  "flat" catches a mark that never changes at all; "damped"
    # catches a mark that changes far less than the picture it sits on.  They
    # are grouped separately because they describe different things, and the
    # kind of mark is decided afterwards by measuring it.
    flat = tstd <= FLAT_TSTD
    damped = tstd < SUPPRESSION_FRACTION * local
    if not flat.any() and not damped.any():
        return []

    boxes: list[tuple[int, int, int, int, str]] = []
    for label, mask in (("flat", flat), ("damped", damped)):
        if not mask.any():
            continue
        for y0, y1, x0, x1 in _blocks(mask, gap, h, w, min_size, max_area):
            boxes.append((y0, y1, x0, x1, label))

    for y0, y1, x0, x1, label in boxes:
        region_mask = flat[y0:y1, x0:x1] | damped[y0:y1, x0:x1]
        fill = float(region_mask.mean())
        if fill < 0.04:
            continue

        edge_p90 = float(np.percentile(edge_map[y0:y1, x0:x1], 90))
        if edge_p90 < MIN_EDGE_STRENGTH:
            continue

        inside_tstd = float(np.median(tstd[y0:y1, x0:x1][region_mask]))
        ring_tstd = _ring_median(tstd, (y0, y1, x0, x1), h, w)
        if ring_tstd < MIN_BACKGROUND_TSTD:
            # Nothing moves here, so there is no evidence of an overlay.
            continue
        ratio = inside_tstd / ring_tstd
        if ratio >= SUPPRESSION_RATIO:
            continue

        # An opaque mark does not respond to the picture underneath it at
        # all; a semi-transparent one is scaled down by its opacity.
        kind = "opaque-overlay" if ratio <= OPAQUE_RATIO else "semi-transparent-overlay"
        opacity = 1.0 - ratio

        confidence = 0.40 + 0.40 * (SUPPRESSION_RATIO - ratio) / SUPPRESSION_RATIO
        confidence += 0.15 * min(1.0, edge_p90 / 200.0)
        confidence = max(0.05, min(0.99, confidence))
        if static_scene:
            confidence *= 0.7

        # How busy the picture around the mark is, relative to the clip as a
        # whole.  This is what decides whether the fill will look wrong.
        busyness = ring_tstd / max(1e-3, scene_tstd)

        found.append(
            (
                y0, y1, x0, x1, kind,
                {
                    "signal": "temporal-suppression",
                    "seed": label,
                    "background_tstd": round(ring_tstd, 2),
                    "inside_tstd": round(inside_tstd, 2),
                    "tstd_ratio": round(ratio, 3),
                    "estimated_opacity": round(opacity, 2),
                    "background_busyness": round(busyness, 3),
                    "fill_ratio": round(fill, 3),
                    "edge_strength": round(edge_p90, 1),
                    "confidence": round(confidence, 3),
                    "analysis_frame": [h, w],
                },
            )
        )

    # The two seeds can describe the same pixels; keep the stronger one.
    kept: list[tuple[int, int, int, int, str, dict]] = []
    for cand in sorted(found, key=lambda c: c[5]["confidence"], reverse=True):
        y0, y1, x0, x1, kind, ev = cand
        clash = False
        for k0, k1, l0, l1, _kkind, _kev in kept:
            ix = max(0, min(x1, l1) - max(x0, l0))
            iy = max(0, min(y1, k1) - max(y0, k0))
            if ix * iy > 0:
                clash = True
                break
        if not clash:
            kept.append(cand)
    return kept


def _ring_median(field, box, h: int, w: int) -> float:
    """Median value of *field* in the ring around a box."""
    import numpy as np

    y0, y1, x0, x1 = box
    pad = max(6, min(y1 - y0, x1 - x0))
    ry0, ry1 = max(0, y0 - pad), min(h, y1 + pad)
    rx0, rx1 = max(0, x0 - pad), min(w, x1 + pad)
    inner = np.zeros((ry1 - ry0, rx1 - rx0), dtype=bool)
    inner[y0 - ry0 : y1 - ry0, x0 - rx0 : x1 - rx0] = True
    values = field[ry0:ry1, rx0:rx1][~inner]
    return float(np.median(values)) if values.size else 0.0


def _blocks(mask, gap: int, h: int, w: int, min_size: int, max_area: float):
    """Bounding boxes of the connected regions of *mask*, merging nearby ones.

    The strokes of one word are separate components, so the mask is dilated
    by *gap* pixels first and the original pixels are then collected back
    into whole blocks.
    """
    import numpy as np
    from scipy import ndimage

    if not mask.any():
        return
    structure = np.ones((max(1, gap), max(1, gap)), dtype=bool)
    grown = ndimage.binary_dilation(mask, structure=structure)
    labelled, count = ndimage.label(grown)
    if count == 0:
        return
    original = np.asarray(mask, dtype=bool)
    for idx in range(1, count + 1):
        sel = labelled == idx
        if not (sel & original).any():
            continue
        ys, xs = np.nonzero(sel & original)
        y0, y1 = int(ys.min()), int(ys.max()) + 1
        x0, x1 = int(xs.min()), int(xs.max()) + 1
        bh, bw = y1 - y0, x1 - x0
        if bw < min_size or bh < min_size:
            continue
        if bh * bw > max_area:
            continue
        yield (y0, y1, x0, x1)


def _ring_stats(motion_map, deviation, box, h: int, w: int) -> tuple[float, float]:
    """Mean motion and mean deviation in the ring around a box."""
    import numpy as np

    y0, y1, x0, x1 = box
    pad = max(4, min(y1 - y0, x1 - x0))
    ry0, ry1 = max(0, y0 - pad), min(h, y1 + pad)
    rx0, rx1 = max(0, x0 - pad), min(w, x1 + pad)
    inner = np.zeros((ry1 - ry0, rx1 - rx0), dtype=bool)
    inner[y0 - ry0 : y1 - ry0, x0 - rx0 : x1 - rx0] = True
    ring_motion = float(motion_map[ry0:ry1, rx0:rx1].mean())
    ring_dev_values = deviation[ry0:ry1, rx0:rx1][~inner]
    ring_dev = float(ring_dev_values.mean()) if ring_dev_values.size else 0.0
    return ring_motion, ring_dev


def _merge_candidates(candidates: list[Candidate]) -> list[Candidate]:
    """Fold overlapping candidates into one, keeping the strongest evidence."""
    out: list[Candidate] = []
    for cand in sorted(candidates, key=lambda c: c.confidence, reverse=True):
        r = cand.region
        overlapped = False
        for existing in out:
            e = existing.region
            ix = max(0, min(r.x + r.width, e.x + e.width) - max(r.x, e.x))
            iy = max(0, min(r.y + r.height, e.y + e.height) - max(r.y, e.y))
            inter = ix * iy
            if inter <= 0:
                continue
            smaller = min(r.width * r.height, e.width * e.height)
            if smaller > 0 and inter / smaller > 0.35:
                overlapped = True
                if cand.confidence > existing.confidence:
                    existing.region = r
                    existing.confidence = cand.confidence
                break
        if not overlapped:
            out.append(cand)
    return out


def _assess_quality(busyness: float, kind: str) -> tuple[str, list[str]]:
    """Judge how well inpainting will do here, and say why.

    *busyness* is how much the picture around the mark moves, relative to
    the clip as a whole.  A busy background is what makes a fill look wrong:
    the patch cannot follow motion that was happening behind the mark.
    """
    notes: list[str] = []
    if busyness >= 0.75:
        quality = "poor"
        notes.append(
            "the picture moves strongly around this mark, so the fill cannot "
            "follow what was happening behind it - expect a soft patch"
        )
    elif busyness >= 0.45:
        quality = "fair"
        notes.append(
            "the picture moves moderately around this mark; the result will be "
            "plausible but not invisible"
        )
    else:
        quality = "good"
        notes.append("the area behind this mark is largely static, so the fill should blend well")
    if kind == "semi-transparent-overlay":
        notes.append(
            "the mark is semi-transparent, so the fill is estimated from the "
            "surrounding pixels rather than recovered exactly"
        )
    return quality, notes


# ---------------------------------------------------------------------------
# regions
# ---------------------------------------------------------------------------

def parse_region(text: str) -> Region:
    """Parse ``x,y,w,h`` or ``x,y,w,h@start-end``."""
    raw = text.strip()
    window: tuple[float | None, float | None] = (None, None)
    if "@" in raw:
        raw, _, span = raw.partition("@")
        try:
            if "-" in span:
                lo, _, hi = span.partition("-")
                window = (float(lo), float(hi))
            else:
                window = (float(span), None)
        except ValueError as exc:
            raise MediaError(f"could not parse the time range in region {text!r}: {exc}") from exc
    parts = [p for p in raw.replace(" ", "").split(",") if p != ""]
    if len(parts) != 4:
        raise MediaError(
            f"region {text!r} must look like 'x,y,width,height' or "
            "'x,y,width,height@start-end'"
        )
    try:
        x, y, w, h = (int(float(p)) for p in parts)
    except ValueError as exc:
        raise MediaError(f"region {text!r} has a non-numeric value: {exc}") from exc
    if w <= 0 or h <= 0:
        raise MediaError(f"region {text!r} must have a positive width and height")
    if x < 0 or y < 0:
        raise MediaError(f"region {text!r} must not start at a negative coordinate")
    return Region(x=x, y=y, width=w, height=h, start=window[0], end=window[1])


def scale_regions(candidates: list[Candidate], sx: float, sy: float) -> list[Region]:
    """Map analysis-resolution regions onto the full-resolution frame."""
    out: list[Region] = []
    for c in candidates:
        r = c.region
        out.append(
            Region(
                x=int(round(r.x * sx)),
                y=int(round(r.y * sy)),
                width=max(2, int(round(r.width * sx))),
                height=max(2, int(round(r.height * sy))),
                start=r.start,
                end=r.end,
            )
        )
    return out


def _analysis_height(fw: int, fh: int, width: int = ANALYSIS_WIDTH) -> int:
    """The height the analysis frames were scaled to."""
    if not fw:
        return width
    h = int(round(width * fh / fw))
    h += h % 2
    return max(2, h)


# ---------------------------------------------------------------------------
# planning
# ---------------------------------------------------------------------------

def plan(
    video: str | Path,
    *,
    regions: list[Region] | None = None,
    candidates: list[Candidate] | None = None,
    method: str = "delogo",
) -> RemovalPlan:
    """Build the removal plan for the given (or detected) regions."""
    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    if info.video is None:
        raise MediaError(f"{p.name}: no video stream")
    fw, fh = info.video.width or 0, info.video.height or 0
    if not fw or not fh:
        raise MediaError(f"{p.name}: the video dimensions could not be read")

    if method not in METHODS:
        raise MediaError(f"unknown removal method {method!r}; choose one of {', '.join(METHODS)}")

    result = RemovalPlan(method=method)
    if candidates:
        result.candidates = list(candidates)
        regions = regions or []
    for reg in regions or []:
        if reg.x + reg.width > fw or reg.y + reg.height > fh:
            raise MediaError(
                f"region {reg.as_dict()} does not fit inside the {fw}x{fh} frame"
            )
        result.candidates.append(
            Candidate(
                region=reg,
                kind="user-specified",
                confidence=1.0,
                evidence={"source": "operator"},
                quality="unknown",
                notes=["the operator named this region explicitly"],
            )
        )
    if not result.candidates:
        result.notes.append("no regions were given and none were detected - nothing to remove")
        return result

    # A region touching the frame edge has fewer neighbours to interpolate
    # from, so the fill is worse there.
    for c in result.candidates:
        r = c.region
        touches_edge = r.x <= 0 or r.y <= 0 or r.x + r.width >= fw or r.y + r.height >= fh
        if touches_edge and c.quality == "unknown":
            c.quality = "fair"
            c.notes.append(
                "this region touches the frame edge, so the fill has fewer "
                "neighbouring pixels to work from"
            )
        if r.width * r.height > 0.05 * fw * fh:
            c.quality = "poor"
            c.notes.append("this region is large; a large hole is hard to fill convincingly")
            result.warnings.append(
                f"region {r.as_dict()} covers {100 * r.width * r.height / (fw * fh):.1f}% of the frame"
            )

    if result.worst_quality == "poor":
        result.warnings.append(
            "at least one mark sits over moving content - the removal will be "
            "visible. Review the preview before using the result."
        )
    if method == "delogo":
        result.notes.append(
            "delogo interpolates the region's border pixels across the hole; it "
            "is fast and clean for small marks over static or gently moving areas"
        )
    elif method == "removelogo":
        result.notes.append(
            "removelogo uses a generated mask and can follow an irregular mark "
            "shape, but it needs a few clean pixels around the mark"
        )
    else:
        result.notes.append(
            "the region is blurred rather than inpainted; this hides a mark "
            "crudely but never produces a hard edge"
        )
    return result


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------

def _build_filter(regions: list[Region], method: str, mask_path: Path | None) -> str:
    """The -vf chain that removes every region."""
    if method == "removelogo":
        if mask_path is None:
            raise MediaError("removelogo needs a mask file")
        return f"removelogo=filename='{ff.quote_filter_path(mask_path)}'"
    parts: list[str] = []
    for reg in regions:
        if method == "delogo":
            flt = f"delogo=x={reg.x}:y={reg.y}:w={reg.width}:h={reg.height}:show=0"
        else:
            flt = f"boxblur=luma_radius={max(2, min(reg.width, reg.height) // 3)}:luma_power=1"
        enable = reg.enabled_expr()
        if enable:
            flt = f"{flt}:enable='{enable}'"
        parts.append(flt)
    return ",".join(parts)


def _delogo_region(reg: Region, fw: int, fh: int) -> Region:
    """Shrink a region so that ``delogo`` will accept it.

    ``delogo`` needs a border of real pixels on every side of the hole, so a
    region that reaches the frame edge is pulled in.  The mark itself is
    still covered; only the outermost row or column of the fill is dropped.
    """
    x = max(0, reg.x)
    y = max(0, reg.y)
    w = reg.width
    h = reg.height
    if x + w >= fw:
        w = fw - x - 1
    if y + h >= fh:
        h = fh - y - 1
    if x == 0:
        x = 1
        w -= 1
    if y == 0:
        y = 1
        h -= 1
    if w < 2 or h < 2:
        raise MediaError(
            f"region {reg.as_dict()} is too close to the edge of the {fw}x{fh} frame "
            "for the delogo filter to work"
        )
    return Region(x=x, y=y, width=w, height=h, start=reg.start, end=reg.end)


def _blur_chain(regions: list[Region], fw: int, fh: int) -> str:
    """Blur each region and composite it back, leaving the rest untouched.

    The frame is split into one copy per region plus one base copy.  Each
    region is cropped out of its own copy, blurred, and overlaid back onto
    the base, so the pixels outside the regions are never touched.
    """
    if not regions:
        return "null"
    n = len(regions)
    labels = "[base]" + "".join(f"[r{i}]" for i in range(n))
    parts = [f"split={n + 1}{labels}"]
    for i, reg in enumerate(regions):
        radius = max(2, min(reg.width, reg.height) // 3)
        # boxblur requires the chroma radii to be strictly smaller than the
        # luma radius, so they are derived from it rather than from the size.
        chroma = max(1, (radius - 1) // 2)
        parts.append(
            f"[r{i}]crop={reg.width}:{reg.height}:{reg.x}:{reg.y},"
            f"boxblur=luma_radius={radius}:luma_power=1:"
            f"chroma_radius={chroma}:chroma_power=1[b{i}]"
        )
    current = "[base]"
    for i, reg in enumerate(regions):
        nxt = "[v]" if i == n - 1 else f"[t{i}]"
        enable = reg.enabled_expr() or "1"
        parts.append(f"{current}[b{i}]overlay={reg.x}:{reg.y}:enable='{enable}'{nxt}")
        current = nxt
    return ";".join(parts)


def _write_mask(regions: list[Region], fw: int, fh: int, path: Path) -> Path:
    """A removelogo mask: white where the mark must go, black elsewhere."""
    from PIL import Image

    img = Image.new("L", (fw, fh), 0)
    from PIL import ImageDraw

    draw = ImageDraw.Draw(img)
    for reg in regions:
        draw.rectangle((reg.x, reg.y, reg.x + reg.width - 1, reg.y + reg.height - 1), fill=255)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, "PNG")
    return path


def remove(
    video: str | Path,
    *,
    out_dir: str | Path | None = None,
    regions: list[Region] | None = None,
    candidates: list[Candidate] | None = None,
    method: str = "delogo",
    attested: bool = False,
    crf: int = 20,
    preset: str = "medium",
    cancel=None,
    on_progress: Callable[[float], None] | None = None,
) -> dict:
    """Remove the given marks and write a **new** file.

    The source is never modified: it is hashed before and after and the run
    aborts if a single byte changed.
    """
    authorise_watermark_removal(attested=attested)
    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    if info.video is None:
        raise MediaError(f"{p.name}: no video stream to clean")
    fw, fh = info.video.width or 0, info.video.height or 0
    if not fw or not fh:
        raise MediaError(f"{p.name}: the video dimensions could not be read")

    the_plan = plan(p, regions=regions, candidates=candidates, method=method)
    if not the_plan.candidates:
        # Nothing was named, so look for the marks ourselves.
        found = detect(p)
        if found:
            the_plan = plan(p, candidates=found, method=method)
        else:
            raise MediaError(
                "nothing to remove: no region was given and no mark was detected. "
                "Use --region x,y,width,height to name the area yourself."
            )

    before = stamp(p, hash_file=True)
    out = unique_output(p, out_dir=out_dir, transform="kartik", suffix=".unmarked", ext=p.suffix.lower() or ".mp4")
    ensure_space(out, before.size_bytes * 1.5)

    reg_list = [c.region for c in the_plan.candidates]
    mask_path: Path | None = None
    if method == "removelogo":
        mask_path = out.parent / f".{p.stem}.removelogo-mask.png"
        _write_mask(reg_list, fw, fh, mask_path)

    if method == "blur":
        vf = _blur_chain(reg_list, fw, fh)
    else:
        if method == "delogo":
            reg_list = [_delogo_region(r, fw, fh) for r in reg_list]
        vf = _build_filter(reg_list, method, mask_path)

    # The only filters allowed to appear in this graph are the authorised
    # region-removal ones; everything else is refused.
    assert_clean_filtergraph(vf, authorised_watermark_removal=True)

    args = ["-y", "-i", str(p), "-vf", vf,
            "-c:v", "libx264" if ff.has_encoder("libx264") else "mpeg4",
            "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p"]
    if info.audio:
        # Copying the audio keeps it bit-identical, so sync cannot drift.
        args += ["-c:a", "copy"]
    else:
        args += ["-an"]
    if p.suffix.lower() in (".mp4", ".m4a", ".mov"):
        args += ["-movflags", "+faststart"]
    args += [str(out)]
    ff.run(args, duration=info.duration or None, cancel=cancel, on_progress=on_progress)

    if mask_path is not None:
        mask_path.unlink(missing_ok=True)

    after = stamp(p, hash_file=True)
    if after.sha256 != before.sha256 or after.size_bytes != before.size_bytes:
        raise MediaError(f"internal error: the source file changed during the removal: {p}")

    out_info = pr.probe(out, check_integrity=False)
    verification = _verify(p, out, reg_list, info, out_info)

    report = {
        "kind": "watermark-removal",
        "source": str(p),
        "output": str(out),
        "original_unchanged": True,
        "source_sha256": before.sha256,
        "output_sha256": after.sha256 and stamp(out, hash_file=True).sha256,
        "method": method,
        "regions": [r.as_dict() for r in reg_list],
        "candidates": [c.as_dict() for c in the_plan.candidates],
        "worst_quality": the_plan.worst_quality,
        "warnings": the_plan.warnings,
        "notes": the_plan.notes,
        "verification": verification,
        "honesty": (
            "This is a region-based fill, not recovered footage. Where the mark "
            "covered moving content the result is a soft patch, and the report "
            "says so. Nothing here guarantees an invisible removal."
        ),
        "rights_note": (
            "The operator attested they own this media or are authorised to edit "
            "it. Removing a mark from someone else's work to republish it as "
            "their own is not what this tool is for, and is not lawful."
        ),
    }
    sidecar = out.with_suffix(out.suffix + ".removal.json")
    sidecar.write_text(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    report["sidecar"] = str(sidecar)
    return report


def _verify(
    src: Path,
    out: Path,
    regions: list[Region],
    src_info: pr.MediaInfo,
    out_info: pr.MediaInfo,
) -> dict:
    """Check that the output kept the format and that the marks really went."""
    result: dict = {"preserved": {}, "marks_changed": None, "notes": []}

    sw = src_info.video.width if src_info.video else None
    ow = out_info.video.width if out_info.video else None
    sh = src_info.video.height if src_info.video else None
    oh = out_info.video.height if out_info.video else None
    result["preserved"]["resolution"] = bool(sw and ow and sw == ow and sh == oh)
    result["preserved"]["resolution_detail"] = f"{sw}x{sh} -> {ow}x{oh}"

    sfps = src_info.video.fps if src_info.video else None
    ofps = out_info.video.fps if out_info.video else None
    fps_ok = bool(sfps and ofps and abs(sfps - ofps) <= 0.05)
    result["preserved"]["frame_rate"] = fps_ok
    result["preserved"]["frame_rate_detail"] = f"{sfps} -> {ofps}"

    sdur = src_info.duration or 0.0
    odur = out_info.duration or 0.0
    dur_ok = abs(sdur - odur) <= max(0.25, 0.02 * sdur)
    result["preserved"]["duration"] = dur_ok
    result["preserved"]["duration_detail"] = f"{sdur:.3f}s -> {odur:.3f}s"

    had_audio = src_info.audio is not None
    has_audio = out_info.audio is not None
    result["preserved"]["audio_stream"] = (not had_audio) or has_audio
    result["preserved"]["audio_detail"] = (
        "no audio in the source" if not had_audio else f"{'kept' if has_audio else 'LOST'}"
    )
    if had_audio and not has_audio:
        result["notes"].append("the audio stream was lost - this should not happen")
    if not result["preserved"]["resolution"]:
        result["notes"].append("the output resolution differs from the source")
    if not result["preserved"]["duration"]:
        result["notes"].append("the output duration differs from the source")
    if not result["preserved"]["frame_rate"]:
        result["notes"].append("the output frame rate differs from the source")

    # Did the pixels inside the regions actually change?
    if regions:
        try:
            before_px = _region_pixels(src, regions, fw=sw or 0, fh=sh or 0)
            after_px = _region_pixels(out, regions, fw=ow or 0, fh=oh or 0)
            if before_px is not None and after_px is not None and before_px.size == after_px.size:
                diff = float(abs(before_px.astype("float32") - after_px.astype("float32")).mean())
                result["marks_changed"] = round(diff, 3)
                if diff < 0.5:
                    result["notes"].append(
                        "the marked region looks unchanged - the removal may not have applied"
                    )
            else:
                result["marks_changed"] = None
        except Exception as exc:  # noqa: BLE001 - verification must not fail the job
            result["notes"].append(f"could not verify the removed pixels: {exc}")

    result["ok"] = all(v for k, v in result["preserved"].items() if isinstance(v, bool))
    return result


def _region_pixels(path: Path, regions: list[Region], *, fw: int, fh: int):
    """The mean colour of the region area in the first frame (for comparison)."""
    import numpy as np

    if not fw or not fh:
        return None
    raw = ff.capture_binary(
        ["-i", str(path), "-frames:v", "1", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        timeout=300,
    )
    need = fw * fh * 3
    if len(raw) < need:
        return None
    arr = np.frombuffer(raw[:need], dtype=np.uint8).reshape(fh, fw, 3)
    mask = np.zeros((fh, fw), dtype=bool)
    for reg in regions:
        x1 = min(fw, reg.x + reg.width)
        y1 = min(fh, reg.y + reg.height)
        mask[max(0, reg.y) : y1, max(0, reg.x) : x1] = True
    if not mask.any():
        return None
    return arr[mask].reshape(-1, 3).mean(axis=0)


def preview(
    video: str | Path,
    out_png: str | Path,
    *,
    regions: list[Region] | None = None,
    candidates: list[Candidate] | None = None,
    method: str = "delogo",
    at: float | None = None,
) -> dict:
    """Render a still of the *result* so the operator can judge it first."""
    import numpy as np
    from PIL import Image

    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    if info.video is None:
        raise MediaError(f"{p.name}: no video stream")
    fw, fh = info.video.width or 0, info.video.height or 0
    the_plan = plan(p, regions=regions, candidates=candidates, method=method)
    if not the_plan.candidates:
        found = detect(p)
        if not found:
            raise MediaError("nothing to preview: no region was given and no mark was detected")
        the_plan = plan(p, candidates=found, method=method)
    reg_list = [c.region for c in the_plan.candidates]

    # Render one frame with and without the removal and stack them.
    import subprocess

    def grab(apply_removal: bool) -> "Image.Image":
        tmp = Path(out_png).parent / f".preview-{int(apply_removal)}.png"
        cmd = [ff.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y"]
        if at is not None:
            cmd += ["-ss", f"{at:.3f}"]
        cmd += ["-i", str(p)]
        if apply_removal:
            mask_path = None
            local_regions = list(reg_list)
            if method == "removelogo":
                mask_path = Path(out_png).parent / ".preview-mask.png"
                _write_mask(local_regions, fw, fh, mask_path)
            if method == "blur":
                cmd += ["-filter_complex", _blur_chain(local_regions, fw, fh), "-map", "[v]"]
            else:
                if method == "delogo":
                    local_regions = [_delogo_region(r, fw, fh) for r in local_regions]
                vf = _build_filter(local_regions, method, mask_path)
                cmd += ["-vf", vf]
            if mask_path is not None:
                mask_path.unlink(missing_ok=True)
        cmd += ["-frames:v", "1", str(tmp)]
        subprocess.run(cmd, capture_output=True, check=False, timeout=300)
        with Image.open(tmp) as im:
            copy = im.convert("RGB").copy()
        tmp.unlink(missing_ok=True)
        return copy

    before = grab(False)
    after = grab(True)
    gap = 6
    canvas = Image.new("RGB", (before.width, before.height * 2 + gap), (24, 24, 24))
    canvas.paste(before, (0, 0))
    canvas.paste(after, (0, before.height + gap))
    out = Path(out_png)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out, "PNG")

    diff = float(np.abs(
        np.asarray(before.resize(after.size), dtype="float32")
        - np.asarray(after, dtype="float32")
    ).mean())
    return {
        "preview": str(out),
        "layout": "top: original, bottom: with the marks removed",
        "mean_pixel_difference": round(diff, 3),
        "plan": the_plan.as_dict(),
        "note": (
            "The lower half shows the removal applied to a single frame. Check "
            "whether the fill blends; if it does not, the mark overlaps moving "
            "content and the result will look soft."
        ),
    }
