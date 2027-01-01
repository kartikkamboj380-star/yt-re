"""Feature A - optional Kartik branding watermark.

Design rules, enforced in code:

* the watermark is **opt-in, per video**, and needs an ownership/authorisation
  attestation;
* it is burned into a **locally rendered copy** - the original file is never
  rewritten, and the output filename is explicitly labelled;
* geometry is computed once (:func:`resolve_geometry`) and shared by the
  preview and the render, so *what you preview is what you get*;
* presets keep the badge inside a safe area, and it never needs to cover,
  remove, or replace anyone else's attribution (see :mod:`kartik.policy`).
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from . import ffmpeg as ff
from . import probe as pr
from .errors import MediaError
from .policy import require_attestation, validate_attribution_text
from .workspace import ensure_space, require_input, stamp, unique_output

DEFAULT_TEXT = "@kartikkamboj"

#: anchor name -> (horizontal anchor, vertical anchor) in 0..1 of the *safe* rect
PLACEMENTS: dict[str, tuple[float, float]] = {
    "top-left": (0.0, 0.0),
    "top-center": (0.5, 0.0),
    "top-right": (1.0, 0.0),
    "center-left": (0.0, 0.5),
    "center": (0.5, 0.5),
    "center-right": (1.0, 0.5),
    "bottom-left": (0.0, 1.0),
    "bottom-center": (0.5, 1.0),
    "bottom-right": (1.0, 1.0),
}

#: insets as fractions of frame size: (left, right, top, bottom)
SAFE_AREAS: dict[str, tuple[float, float, float, float]] = {
    "none": (0.0, 0.0, 0.0, 0.0),
    # Legacy broadcast guide-lines, useful on TV-sized playback.
    "action-safe": (0.05, 0.05, 0.05, 0.05),
    "title-safe": (0.10, 0.10, 0.10, 0.10),
    # Approximate reserves for a mobile/web player UI: scrubber + time chip on
    # the bottom-right, captions above them, info row on top.  Documented in
    # the README as an approximation, not a guarantee about any real client.
    "player-ui": (0.02, 0.22, 0.10, 0.16),
}


@dataclass
class WatermarkSpec:
    """Every knob the user gets, with conservative defaults."""

    text: str = DEFAULT_TEXT
    placement: str = "bottom-right"
    #: badge width as a fraction of frame width (0.04..0.30 makes sense)
    size: float = 0.16
    #: 0..1 alpha multiplier
    opacity: float = 0.85
    #: distance from the safe-area edge, as a fraction of frame height
    margin: float = 0.035
    safe_area: str = "player-ui"
    #: draw a translucent plate + stroke behind the text for contrast
    plate: bool = True
    font_size_ratio: float = 0.055  # of frame height
    color: str = "#FFFFFF"
    plate_color: str = "#0B0B0B"

    def validated(self) -> "WatermarkSpec":
        self.text = validate_attribution_text(self.text)
        if self.placement not in PLACEMENTS:
            raise MediaError(f"unknown placement {self.placement!r}; choose one of {', '.join(sorted(PLACEMENTS))}")
        if self.safe_area not in SAFE_AREAS:
            raise MediaError(f"unknown safe area {self.safe_area!r}; choose one of {', '.join(sorted(SAFE_AREAS))}")
        if not 0.02 <= self.size <= 0.60:
            raise MediaError("watermark --size must be between 0.02 and 0.60 (fraction of frame width)")
        if not 0.05 <= self.opacity <= 1.0:
            raise MediaError("watermark --opacity must be between 0.05 and 1.0")
        if not 0.0 <= self.margin <= 0.40:
            raise MediaError("watermark --margin must be between 0.0 and 0.40 (fraction of frame height)")
        return self


@dataclass
class Geometry:
    frame_w: int
    frame_h: int
    badge_w: int
    badge_h: int
    x: int
    y: int
    safe_rect: tuple[int, int, int, int]
    placement: str
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return asdict(self)


def safe_rect(frame_w: int, frame_h: int, safe_area: str) -> tuple[int, int, int, int]:
    l, r, t, b = SAFE_AREAS.get(safe_area, SAFE_AREAS["none"])
    x0 = int(round(frame_w * l))
    y0 = int(round(frame_h * t))
    x1 = frame_w - int(round(frame_w * r))
    y1 = frame_h - int(round(frame_h * b))
    return (x0, y0, max(x0 + 1, x1), max(y0 + 1, y1))


def resolve_geometry(frame_w: int, frame_h: int, badge_w: int, badge_h: int, spec: WatermarkSpec) -> Geometry:
    """Place the badge inside the safe rect with margins; shrink if it cannot fit."""
    notes: list[str] = []
    sx0, sy0, sx1, sy1 = safe_rect(frame_w, frame_h, spec.safe_area)
    margin_px = int(round(frame_h * spec.margin))
    ax, ay = PLACEMENTS[spec.placement]

    inner_w = max(1, sx1 - sx0 - 2 * margin_px)
    inner_h = max(1, sy1 - sy0 - 2 * margin_px)
    w, h = badge_w, badge_h
    if w > inner_w or h > inner_h:
        scale = min(inner_w / w, inner_h / h)
        w, h = max(1, int(w * scale)), max(1, int(h * scale))
        notes.append(f"badge scaled by {scale:.3f} to stay inside the {spec.safe_area} safe area")
    x = int(round(sx0 + margin_px + (inner_w - w) * ax))
    y = int(round(sy0 + margin_px + (inner_h - h) * ay))
    x = min(max(x, sx0), max(sx0, sx1 - w))
    y = min(max(y, sy0), max(sy0, sy1 - h))
    return Geometry(frame_w, frame_h, w, h, x, y, (sx0, sy0, sx1, sy1), spec.placement, notes)


# ---------------------------------------------------------------------------
# badge rendering (PIL)
# ---------------------------------------------------------------------------

_FONT_CANDIDATES = (
    "/usr/share/fonts/truetype/dejavu/DejavuSansBold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "C:/Windows/Fonts/arialbd.ttf",
)

_DEVANAGARI_HINTS = ("devanagari", "notosansdevanagari", "mangal", "lohit")


def available_fonts() -> list[str]:
    roots = (Path("/usr/share/fonts"), Path.home() / ".fonts", Path("C:/Windows/Fonts"))
    found: list[str] = []
    for root in roots:
        if not root.is_dir():
            continue
        for ext in ("*.ttf", "*.otf", "*.ttc"):
            found.extend(str(p) for p in root.rglob(ext))
    return sorted(found)


def pick_font(prefer: str | None = None) -> tuple[str | None, str]:
    """Return (path, note).  Falls back to PIL's bitmap font if nothing is found."""
    fonts = available_fonts()
    if prefer:
        target = Path(prefer).expanduser()
        if target.is_file():
            return str(target), "explicit font"
        hit = next((f for f in fonts if Path(f).stem.lower() == prefer.lower()), None)
        if hit:
            return hit, f"matched font name {prefer!r}"
        return None, f"requested font {prefer!r} not installed; falling back"
    for cand in _FONT_CANDIDATES:
        if Path(cand).is_file():
            return cand, "system font"
    return (fonts[0], "first installed font") if fonts else (None, "no TrueType font found; using PIL default bitmap font")


def render_badge(spec: WatermarkSpec, frame_h: int, out_path: str | Path, *, font_path: str | None = None) -> dict:
    """Render the watermark artwork to a PNG with alpha.

    Sizing is driven by the frame height so the badge scales with resolution;
    ``spec.size`` then caps the width relative to the frame.
    """
    from PIL import Image, ImageDraw, ImageFont

    frame_h = max(120, int(frame_h))
    size_px = max(12, int(round(frame_h * spec.font_size_ratio)))
    path, note = pick_font(font_path)
    try:
        font = ImageFont.truetype(path, size_px) if path else ImageFont.load_default(size_px)
    except Exception:  # noqa: BLE001 - missing/broken font should not kill the job
        font = ImageFont.load_default()
        note = "PIL default font (TrueType load failed)"

    probe_img = Image.new("RGBA", (8, 8))
    d = ImageDraw.Draw(probe_img)
    try:
        box = d.textbbox((0, 0), spec.text, font=font, stroke_width=max(1, size_px // 24))
    except Exception:  # noqa: BLE001
        box = (0, 0, size_px * len(spec.text) // 2, size_px)
    tw, th = max(1, box[2] - box[0]), max(1, box[3] - box[1])

    pad_x, pad_y = (int(size_px * 0.55), int(size_px * 0.34)) if spec.plate else (0, 0)
    radius = int(size_px * 0.45) if spec.plate else 0
    w, h = tw + 2 * pad_x, th + 2 * pad_y
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    if spec.plate:
        pr_, pg_, pb_ = _rgb(spec.plate_color)
        draw.rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=(pr_, pg_, pb_, 140))
    r, g, b = _rgb(spec.color)
    stroke = max(1, size_px // 20)
    draw.text((pad_x - box[0], pad_y - box[1]), spec.text, font=font, fill=(r, g, b, 255), stroke_width=stroke, stroke_fill=(0, 0, 0, 190))

    alpha = int(round(255 * max(0.0, min(1.0, spec.opacity))))
    a = img.getchannel("A").point(lambda v: int(v * alpha / 255))
    img.putalpha(a)

    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    img.save(out, "PNG")
    return {"path": str(out), "width": w, "height": h, "font": path or "pil-default", "font_note": note, "text": spec.text}


def _rgb(color: str) -> tuple[int, int, int]:
    text = (color or "#FFFFFF").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    try:
        return tuple(int(text[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]
    except ValueError:
        return (255, 255, 255)


# ---------------------------------------------------------------------------
# public API
# ---------------------------------------------------------------------------

def plan(
    video: str | Path,
    *,
    spec: WatermarkSpec | None = None,
    font_path: str | None = None,
    cache_dir: str | Path | None = None,
) -> dict:
    """Compute geometry + badge without touching the media."""
    p = require_input(video)
    spec = (spec or WatermarkSpec()).validated()
    info = pr.probe(p, check_integrity=False)
    v = info.video
    if not v or not v.width:
        raise MediaError(f"{p.name}: no video stream to brand")
    badge_target_w = max(16, int(round(v.width * spec.size)))
    out_dir = Path(cache_dir or Path(p).parent)
    badge_path = out_dir / f".{p.stem}.badge.png"
    badge = render_badge(spec, v.height, badge_path, font_path=font_path)
    scale = min(badge_target_w / badge["width"], 1.0) if badge_target_w < badge["width"] else 1.0
    # Re-render at the exact pixel size we will overlay, so preview == output.
    if scale != 1.0:
        spec_h = max(6, int(v.height * spec.font_size_ratio * scale))
        spec2 = WatermarkSpec(**{**asdict(spec), "font_size_ratio": spec_h / max(1, v.height)})
        badge = render_badge(spec2, v.height, badge_path, font_path=font_path)
    geometry = resolve_geometry(v.width, v.height, badge["width"], badge["height"], spec)
    if Path(badge["path"]).exists():
        Path(badge["path"]).unlink()
    return {"spec": asdict(spec), "badge": badge, "geometry": geometry.as_dict(), "video": info.as_dict()}


def preview_frame(
    video: str | Path,
    out_png: str | Path,
    *,
    spec: WatermarkSpec | None = None,
    at: float | None = None,
    font_path: str | None = None,
    cache_dir: str | Path | None = None,
) -> dict:
    """Render one composited frame so the user can confirm before exporting.

    The composite is done with PIL using :func:`resolve_geometry`, the exact
    same function the ffmpeg overlay uses, so this preview is faithful.
    """
    from PIL import Image

    p = require_input(video)
    spec = (spec or WatermarkSpec()).validated()
    info = pr.probe(p, check_integrity=False)
    v = info.video
    if not v:
        raise MediaError(f"{p.name}: no video stream to preview")
    t = min(max(0.0, at if at is not None else min(1.0, (info.duration or 2.0) / 3), 0.0), max(0.0, (info.duration or 1.0) - 0.04))

    tmp = Path(out_png).parent / f".{Path(out_png).stem}.raw.png"
    Path(out_png).parent.mkdir(parents=True, exist_ok=True)
    ff.run(["-y", "-ss", f"{t:.3f}", "-i", str(p), "-frames:v", "1", str(tmp)])
    frame = Image.open(tmp).convert("RGBA")
    badge_dir = Path(cache_dir or Path(out_png).parent)
    badge = render_badge(spec, frame.height, badge_dir / f".{p.stem}.badge.png", font_path=font_path)
    badge_target_w = max(16, int(round(frame.width * spec.size)))
    scale = badge_target_w / badge["width"] if badge_target_w < badge["width"] else 1.0
    mark = Image.open(badge["path"]).convert("RGBA")
    if scale != 1.0 and scale > 0:
        mark = mark.resize((max(1, int(mark.width * scale)), max(1, int(mark.height * scale))), Image.LANCZOS)
    geo = resolve_geometry(frame.width, frame.height, mark.width, mark.height, spec)
    frame.alpha_composite(mark, (geo.x, geo.y))
    frame.convert("RGB").save(out_png, "PNG")
    tmp.unlink(missing_ok=True)
    Path(badge["path"]).unlink(missing_ok=True)
    return {"preview": str(out_png), "at_seconds": round(t, 3), "geometry": geo.as_dict(), "badge": {"width": mark.width, "height": mark.height}}


def apply(
    video: str | Path,
    *,
    out_dir: str | Path | None = None,
    spec: WatermarkSpec | None = None,
    attested: bool = False,
    font_path: str | None = None,
    crf: int = 20,
    preset: str = "medium",
    cancel=None,
    on_progress: Callable[[float], None] | None = None,
    overwrite: bool = False,
) -> dict:
    """Burn the watermark into a **new** file, leaving the original untouched."""
    require_attestation(attested, what="burn a watermark into this media")
    spec = (spec or WatermarkSpec()).validated()
    p = require_input(video)
    before = stamp(p, hash_file=True)

    out = unique_output(p, out_dir=out_dir, transform="kartik", suffix=".watermarked", ext=p.suffix.lower() or ".mp4")
    if overwrite and out.exists():
        out = out.with_name(out.stem + "-x" + out.suffix)
    ensure_space(out, p.stat().st_size * 1.6)

    info = pr.probe(p, check_integrity=False)
    v = info.video
    if not v or not v.width:
        raise MediaError(f"{p.name}: nothing to brand")

    badge_dir = out.parent
    badge = render_badge(spec, v.height, badge_dir / f".{p.stem}.badge.png", font_path=font_path)
    target_w = max(16, int(round(v.width * spec.size)))
    scale = target_w / badge["width"] if badge["width"] > target_w else 1.0
    badge_path = Path(badge["path"])
    if scale != 1.0:
        from PIL import Image

        with Image.open(badge_path) as im:
            im.convert("RGBA").resize(
                (max(1, int(badge["width"] * scale)), max(1, int(badge["height"] * scale))), Image.LANCZOS
            ).save(badge_path, "PNG")
        badge["width"], badge["height"] = max(1, int(badge["width"] * scale)), max(1, int(badge["height"] * scale))
    geo = resolve_geometry(v.width, v.height, badge["width"], badge["height"], spec)

    graph = f"[0:v][1:v]overlay=x={geo.x}:y={geo.y}:format=auto:shortest=0[v]"
    args = [
        "-y",
        "-i", str(p),
        "-i", str(badge_path),
        "-filter_complex", graph,
        "-map", "[v]",
        "-map", "0:a?" if info.audio else "",
        "-c:v", "libx264" if ff.has_encoder("libx264") else "mpeg4",
        "-preset", preset,
        "-crf", str(crf),
        "-pix_fmt", "yuv420p",
        "-movflags", "+faststart",
    ]
    args = [a for a in args if a]
    if info.audio:
        args += ["-c:a", "copy"]
    args += [str(out)]
    try:
        ff.run(args, duration=info.duration or None, cancel=cancel, on_progress=on_progress)
    finally:
        badge_path.unlink(missing_ok=True)

    after = stamp(p, hash_file=True)
    if after.size_bytes != before.size_bytes or after.sha256 != before.sha256:
        raise MediaError(f"internal error: original changed during watermarking: {p}")

    result = {
        "kind": "watermark",
        "original": before.as_dict(),
        "original_unchanged": True,
        "output": str(out),
        "output_bytes": out.stat().st_size,
        "spec": asdict(spec),
        "geometry": geo.as_dict(),
        "badge": badge,
        "audio_stream": "copied without re-encoding" if info.audio else "none",
        "label": "watermark applied to a locally rendered copy - the original file was not modified",
        "notice": "Opt-in per video. Only brand media you own or are authorised to edit; this tool will not remove or replace another creator's attribution.",
    }
    Path(out).with_suffix(Path(out).suffix + ".watermark.json").write_text(
        _json_dumps(result), encoding="utf-8"
    )
    return result


def _json_dumps(obj) -> str:
    import json

    return json.dumps(obj, indent=2, ensure_ascii=False, sort_keys=True, default=str)


def fits_in_safe_area(geometry: Geometry) -> bool:
    x0, y0, x1, y1 = geometry.safe_rect
    return geometry.x >= x0 and geometry.y >= y0 and geometry.x + geometry.badge_w <= x1 and geometry.y + geometry.badge_h <= y1


def describe_presets() -> list[dict]:
    """Used by the CLI so users can see what the knobs actually do."""
    out = []
    for name, (ax, ay) in PLACEMENTS.items():
        out.append({"placement": name, "anchor": [ax, ay], "safe_areas": list(SAFE_AREAS)})
    out.sort(key=lambda d: d["placement"])
    return out


def estimate_reencode_cost(seconds: float, pixels: int, fps: float) -> dict:
    """Rough encode-time estimate so long jobs are not a surprise."""
    mpixels = max(1, pixels * max(1.0, fps) / 1e6)
    base = seconds * (1.0 + math.log1p(mpixels)) / 6.0
    return {"estimated_seconds": round(base, 1), "basis": "heuristic on mobile/desktop x264 speed; not a measurement"}
