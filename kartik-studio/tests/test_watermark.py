"""Feature A: opt-in branding, geometry, preview fidelity, original safety."""

from __future__ import annotations

from pathlib import Path

import pytest

from kartik import watermark as wm
from kartik.errors import MediaError, OwnershipNotAttested, PolicyViolation
from kartik import probe as pr


def test_default_spec_is_bottom_right_kartik():
    s = wm.WatermarkSpec().validated()
    assert s.text == "@kartikkamboj"
    assert s.placement == "bottom-right"
    assert s.opacity <= 1.0


@pytest.mark.parametrize("placement", sorted(wm.PLACEMENTS))
@pytest.mark.parametrize("safe", sorted(wm.SAFE_AREAS))
def test_every_placement_stays_inside_safe_area(placement, safe):
    spec = wm.WatermarkSpec(placement=placement, safe_area=safe, size=0.2, margin=0.03).validated()
    geo = wm.resolve_geometry(1920, 1080, 300, 60, spec)
    assert wm.fits_in_safe_area(geo), geo.as_dict()
    assert geo.x >= 0 and geo.y >= 0
    assert geo.x + geo.badge_w <= 1920 and geo.y + geo.badge_h <= 1080


def test_bottom_right_is_anchored_to_the_corner():
    spec = wm.WatermarkSpec(placement="bottom-right", safe_area="none", margin=0.0).validated()
    geo = wm.resolve_geometry(1920, 1080, 200, 40, spec)
    assert (geo.x, geo.y) == (1720, 1040)


def test_top_left_and_center_anchoring():
    tl = wm.WatermarkSpec(placement="top-left", safe_area="none", margin=0.0).validated()
    g = wm.resolve_geometry(1280, 720, 100, 20, tl)
    assert (g.x, g.y) == (0, 0)
    c = wm.WatermarkSpec(placement="center", safe_area="none", margin=0.0).validated()
    g = wm.resolve_geometry(1280, 720, 100, 20, c)
    assert (g.x, g.y) == (590, 350)


def test_margin_and_opacity_are_bounded():
    for bad in ({"opacity": 0.01}, {"opacity": 1.5}, {"size": 0.9}, {"margin": 5.0}):
        with pytest.raises(MediaError):
            wm.WatermarkSpec(**bad).validated()


def test_unknown_placement_rejected():
    with pytest.raises(MediaError):
        wm.WatermarkSpec(placement="middle-elsewhere").validated()
    with pytest.raises(MediaError):
        wm.WatermarkSpec(safe_area="crt-safe").validated()


def test_player_ui_safe_area_reserves_the_control_zone():
    l, r, t, b = wm.SAFE_AREAS["player-ui"]
    assert r > 0.15 and b > 0.10  # time chip / scrubber + caption band
    rect = wm.safe_rect(1920, 1080, "player-ui")
    assert rect[0] >= 0 and rect[2] <= 1920 and rect[3] < 1080


def test_badge_rendering_with_alpha_and_opacity(tmp_path):
    spec = wm.WatermarkSpec(opacity=0.5, plate=True).validated()
    res = wm.render_badge(spec, 720, tmp_path / "badge.png")
    from PIL import Image

    img = Image.open(res["path"])
    assert img.mode == "RGBA"
    assert img.width >= 40 and img.height >= 12
    alphas = img.getchannel("A").getdata()
    assert max(alphas) <= 128 + 8, "opacity 0.5 must halve the badge alpha"
    assert min(alphas) == 0, "badge must have transparent surroundings for overlay"


def test_badge_is_transparent_when_plate_disabled(tmp_path):
    spec = wm.WatermarkSpec(plate=False, opacity=1.0).validated()
    res = wm.render_badge(spec, 480, tmp_path / "badge2.png")
    from PIL import Image

    img = Image.open(res["path"])
    corners = [img.getpixel((0, 0)), img.getpixel((img.width - 1, img.height - 1))]
    assert all(p[3] == 0 for p in corners)


def test_preview_frame_composites_the_badge(tmp_path, clip):
    spec = wm.WatermarkSpec(placement="bottom-right", size=0.3)
    out = tmp_path / "preview.png"
    res = wm.preview_frame(clip, out, spec=spec, at=1.0)
    assert out.is_file() and out.stat().st_size > 5000
    g = res["geometry"]
    assert g["frame_w"] == 640 and g["frame_h"] == 360
    assert g["x"] + g["badge_w"] <= 640


def test_preview_pixels_actually_change(tmp_path, clip):
    """The watermarked preview must differ from the raw frame (and be visible)."""
    from PIL import Image, ImageChops
    import numpy as np
    from kartik import ffmpeg as ff

    spec = wm.WatermarkSpec(placement="bottom-right", size=0.35, opacity=1.0, safe_area="none", margin=0.02)
    prev = tmp_path / "p.png"
    res = wm.preview_frame(clip, prev, spec=spec, at=1.0)
    raw = tmp_path / "raw.png"
    ff.run(["-y", "-ss", "1.0", "-i", str(clip), "-frames:v", "1", str(raw)])
    a, b = np.asarray(Image.open(prev).convert("RGB"), dtype=int), np.asarray(Image.open(raw).convert("RGB"), dtype=int)
    g = res["geometry"]
    window = b[g["y"]: g["y"] + g["badge_h"], g["x"]: g["x"] + g["badge_w"]]
    window_prev = a[g["y"]: g["y"] + g["badge_h"], g["x"]: g["x"] + g["badge_w"]]
    assert window.shape == window_prev.shape and window.size > 0
    diff = abs(window - window_prev).mean()
    assert diff > 3.0, f"badge did not visibly change the frame (mean diff {diff})"
    # outside the badge the frames must be identical (no full-frame re-tint)
    outside = abs(a - b).mean()
    assert outside < diff, "overlay must be local to the badge area"


def test_watermark_requires_attestation(tmp_path, clip):
    with pytest.raises(OwnershipNotAttested):
        wm.apply(clip, out_dir=tmp_path, spec=wm.WatermarkSpec(), attested=False)


def test_watermark_creates_new_file_and_keeps_original(tmp_path, clip):
    before = (clip.read_bytes(), clip.stat().st_mtime_ns)
    res = wm.apply(clip, out_dir=tmp_path, spec=wm.WatermarkSpec(size=0.25), attested=True, crf=28, preset="ultrafast")
    out = Path(res["output"])
    assert out.is_file() and out != clip
    assert "watermark" in out.name and clip.stem in out.name and out.name != clip.name
    assert (clip.read_bytes(), clip.stat().st_mtime_ns) == before, "original was modified"
    assert res["original_unchanged"] is True
    assert out.stat().st_size > 1000
    assert Path(str(out) + ".watermark.json").is_file()

    info = pr.probe(out)
    assert info.video.width == 640 and info.audio is not None, "audio must be carried over"
    assert res["audio_stream"].startswith("copied")


def test_watermark_geometry_matches_request(tmp_path, clip):
    spec = wm.WatermarkSpec(placement="bottom-right", size=0.2, safe_area="none", margin=0.05).validated()
    res = wm.apply(clip, out_dir=tmp_path, spec=spec, attested=True, crf=30, preset="ultrafast")
    g = res["geometry"]
    assert g["frame_w"] == 640 and g["frame_h"] == 360
    assert g["x"] + g["badge_w"] <= 640 and g["y"] + g["badge_h"] <= 360
    # bottom-right: closest corner among placements
    left = wm.apply(clip, out_dir=tmp_path, spec=wm.WatermarkSpec(placement="bottom-left", size=0.2, safe_area="none", margin=0.05),
                    attested=True, crf=30, preset="ultrafast")["geometry"]
    assert left["x"] < g["x"]


def test_watermark_rejects_invalid_text(tmp_path, clip):
    with pytest.raises(PolicyViolation):
        wm.apply(clip, out_dir=tmp_path, spec=wm.WatermarkSpec(text="remove their watermark"), attested=True)


def test_plan_does_not_touch_media(tmp_path, clip):
    before = clip.read_bytes()
    plan = wm.plan(clip, spec=wm.WatermarkSpec(), cache_dir=tmp_path)
    assert plan["geometry"]["frame_w"] == 640
    assert clip.read_bytes() == before
    assert not list(tmp_path.glob("*.badge.png")), "badge scratch file must be cleaned up"


def test_second_watermark_does_not_overwrite_first(tmp_path, clip):
    r1 = wm.apply(clip, out_dir=tmp_path, spec=wm.WatermarkSpec(), attested=True, crf=34, preset="ultrafast")
    r2 = wm.apply(clip, out_dir=tmp_path, spec=wm.WatermarkSpec(), attested=True, crf=34, preset="ultrafast")
    assert r1["output"] != r2["output"]
    assert Path(r1["output"]).is_file() and Path(r2["output"]).is_file()
