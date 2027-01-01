"""Watermark detection and removal.

Every test here runs a real ffmpeg against a real file.  Nothing is mocked.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

import numpy as np
import pytest

from kartik import ffmpeg as ff
from kartik import watermark_remove as wrm
from kartik.errors import MediaError, PolicyViolation


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _gray_frames(path: Path, width: int = 640, height: int = 360) -> np.ndarray:
    raw = subprocess.run(
        [ff.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-i", str(path),
         "-vf", f"scale={width}:{height}", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        capture_output=True, check=True,
    ).stdout
    n = len(raw) // (width * height)
    return np.frombuffer(raw[: n * width * height], dtype=np.uint8).reshape(n, height, width)


# ---------------------------------------------------------------------------
# detection
# ---------------------------------------------------------------------------

def test_detects_opaque_corner_mark(marked_clip):
    candidates = wrm.detect(marked_clip, samples=24)
    assert candidates, "the burned-in SAMPLE mark was not detected"
    top = candidates[0]
    r = top.region
    # The mark sits in the bottom-right of the frame.
    assert r.x > 480, f"expected the mark on the right, got x={r.x}"
    assert r.y > 280, f"expected the mark at the bottom, got y={r.y}"
    assert top.kind == "opaque-overlay"
    assert top.confidence > 0.7
    assert top.evidence["segments_seen"] == top.evidence["segments_total"]


def test_detects_mark_in_top_left(marked_clip_tl):
    candidates = wrm.detect(marked_clip_tl, samples=24)
    assert candidates
    r = candidates[0].region
    assert r.x < 120, f"expected the mark on the left, got x={r.x}"
    assert r.y < 120, f"expected the mark at the top, got y={r.y}"


def test_detects_semi_transparent_mark(marked_clip_center):
    candidates = wrm.detect(marked_clip_center, samples=24)
    assert candidates, "the semi-transparent PREVIEW mark was not detected"
    r = candidates[0].region
    assert 150 < r.x < 420, f"expected the mark near the centre, got x={r.x}"
    assert candidates[0].kind == "semi-transparent-overlay"


def test_clean_video_yields_no_candidates(moving_clip):
    assert wrm.detect(moving_clip, samples=24) == []


def test_detection_reports_evidence_and_quality(marked_clip):
    candidate = wrm.detect(marked_clip, samples=24)[0]
    assert candidate.evidence["signal"]
    assert candidate.evidence["tstd_ratio"] < wrm.SUPPRESSION_RATIO
    assert candidate.quality in {"good", "fair", "poor"}
    assert candidate.notes, "a candidate must explain itself"


def test_static_shot_reports_no_evidence(flat_video):
    """A completely still picture gives the detector nothing to work with."""
    assert wrm.detect(flat_video, samples=12) == []


def test_detect_rejects_a_missing_file(tmp_path):
    with pytest.raises(MediaError):
        wrm.detect(tmp_path / "nope.mp4")


# ---------------------------------------------------------------------------
# regions
# ---------------------------------------------------------------------------

def test_parse_region_plain():
    r = wrm.parse_region("10,20,30,40")
    assert (r.x, r.y, r.width, r.height) == (10, 20, 30, 40)
    assert r.start is None and r.end is None


def test_parse_region_with_time_window():
    r = wrm.parse_region("10,20,30,40@2.5-7")
    assert r.start == pytest.approx(2.5)
    assert r.end == pytest.approx(7.0)
    assert r.enabled_expr() == r"between(t\,2.500\,7.000)"


@pytest.mark.parametrize("bad", ["10,20,30", "a,b,c,d", "10,20,0,40", "-1,20,30,40", "10,20,30,40@bad"])
def test_parse_region_rejects_nonsense(bad):
    with pytest.raises(MediaError):
        wrm.parse_region(bad)


def test_plan_rejects_a_region_outside_the_frame(clip):
    with pytest.raises(MediaError):
        wrm.plan(clip, regions=[wrm.Region(x=0, y=0, width=10, height=10)], method="delogo") \
            if False else wrm.plan(
                clip,
                regions=[wrm.Region(x=630, y=0, width=100, height=10)],
                method="delogo",
            )


def test_plan_rejects_an_unknown_method(clip):
    with pytest.raises(MediaError):
        wrm.plan(clip, regions=[wrm.Region(x=1, y=1, width=5, height=5)], method="magic")


def test_plan_flags_a_large_region(clip):
    the_plan = wrm.plan(
        clip, regions=[wrm.Region(x=10, y=10, width=500, height=300)], method="delogo"
    )
    assert the_plan.worst_quality == "poor"
    assert any("covers" in w for w in the_plan.warnings)


# ---------------------------------------------------------------------------
# removal
# ---------------------------------------------------------------------------

def test_removal_requires_an_attestation(marked_clip, tmp_path):
    with pytest.raises(PolicyViolation):
        wrm.remove(marked_clip, out_dir=tmp_path, method="delogo", attested=False)


def test_removal_keeps_the_source_untouched(marked_clip, tmp_path):
    before = _sha(marked_clip)
    report = wrm.remove(marked_clip, out_dir=tmp_path, method="delogo", attested=True)
    assert _sha(marked_clip) == before
    assert report["original_unchanged"] is True
    assert Path(report["output"]).exists()
    assert Path(report["output"]) != marked_clip


def test_removal_preserves_resolution_fps_and_duration(marked_clip, tmp_path):
    report = wrm.remove(marked_clip, out_dir=tmp_path, method="delogo", attested=True)
    preserved = report["verification"]["preserved"]
    assert preserved["resolution"] is True
    assert preserved["frame_rate"] is True
    assert preserved["duration"] is True
    assert preserved["audio_stream"] is True


def test_removal_actually_removes_the_mark(marked_clip, tmp_path):
    """The white text must be gone from the rendered frames."""
    report = wrm.remove(marked_clip, out_dir=tmp_path, method="delogo", attested=True)
    out = Path(report["output"])
    region = report["regions"][0]
    box = (region["x"], region["y"], region["x"] + region["width"], region["y"] + region["height"])

    def white_fraction(path: Path) -> float:
        arr = _gray_frames(path)
        crop = arr[:, box[1]:box[3], box[0]:box[2]]
        return float((crop > 240).mean())

    assert white_fraction(marked_clip) > 0.05, "the fixture should contain white text"
    assert white_fraction(out) < 0.01, "the white mark survived the removal"


def test_removal_writes_a_sidecar(marked_clip, tmp_path):
    report = wrm.remove(marked_clip, out_dir=tmp_path, method="delogo", attested=True)
    sidecar = Path(report["sidecar"])
    assert sidecar.exists()
    import json

    data = json.loads(sidecar.read_text(encoding="utf-8"))
    assert data["kind"] == "watermark-removal"
    assert data["regions"]
    assert "honesty" in data and "rights_note" in data


def test_removal_refuses_when_nothing_is_found(moving_clip, tmp_path):
    with pytest.raises(MediaError) as exc:
        wrm.remove(moving_clip, out_dir=tmp_path, method="delogo", attested=True)
    assert "nothing to remove" in str(exc.value).lower()


def test_blur_method_also_produces_a_playable_file(marked_clip, tmp_path):
    report = wrm.remove(marked_clip, out_dir=tmp_path, method="blur", attested=True)
    out = Path(report["output"])
    assert out.exists() and out.stat().st_size > 0
    assert report["verification"]["preserved"]["resolution"] is True


def test_removelogo_method_uses_a_mask(marked_clip, tmp_path):
    report = wrm.remove(marked_clip, out_dir=tmp_path, method="removelogo", attested=True)
    out = Path(report["output"])
    assert out.exists() and out.stat().st_size > 0
    # The temporary mask must not be left behind.
    assert not list(out.parent.glob("*.removelogo-mask.png"))


def test_removal_with_an_explicit_region(clip, tmp_path):
    report = wrm.remove(
        clip,
        out_dir=tmp_path,
        regions=[wrm.Region(x=100, y=100, width=60, height=40)],
        method="delogo",
        attested=True,
    )
    assert report["regions"][0]["x"] == 100
    assert report["candidates"][0]["kind"] == "user-specified"


def test_removal_respects_a_time_window(marked_clip, tmp_path):
    report = wrm.remove(
        marked_clip,
        out_dir=tmp_path,
        regions=[wrm.Region(x=499, y=317, width=110, height=40, start=1.0, end=2.0)],
        method="delogo",
        attested=True,
    )
    assert report["regions"][0]["start"] == pytest.approx(1.0)


def test_delogo_region_is_pulled_inside_the_frame():
    reg = wrm.Region(x=600, y=300, width=40, height=60)
    fixed = wrm._delogo_region(reg, 640, 360)
    assert fixed.x + fixed.width < 640
    assert fixed.y + fixed.height < 360


def test_delogo_region_rejects_an_impossible_area():
    # A region that leaves no usable border at all cannot be inpainted.
    with pytest.raises(MediaError):
        wrm._delogo_region(wrm.Region(x=0, y=0, width=1, height=1), 640, 360)


# ---------------------------------------------------------------------------
# preview
# ---------------------------------------------------------------------------

def test_preview_writes_a_before_and_after_still(marked_clip, tmp_path):
    out = tmp_path / "preview.png"
    report = wrm.preview(marked_clip, out, method="delogo")
    assert out.exists()
    from PIL import Image

    with Image.open(out) as im:
        assert im.height > im.width, "the preview stacks two frames vertically"
    assert report["mean_pixel_difference"] > 0.0


def test_preview_needs_something_to_show(moving_clip, tmp_path):
    with pytest.raises(MediaError):
        wrm.preview(moving_clip, tmp_path / "p.png", method="delogo")


# ---------------------------------------------------------------------------
# policy
# ---------------------------------------------------------------------------

def test_raw_filter_graphs_cannot_inject_delogo():
    from kartik.policy import assert_clean_filtergraph

    with pytest.raises(PolicyViolation):
        assert_clean_filtergraph("delogo=x=10:y=10:w=20:h=20")


def test_authorised_watermark_removal_allows_delogo():
    from kartik.policy import assert_clean_filtergraph

    assert_clean_filtergraph("delogo=x=10:y=10:w=20:h=20", authorised_watermark_removal=True)
