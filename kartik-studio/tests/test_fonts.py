"""Font coverage, discovery and caption rendering.

The point of these tests is simple: a Hindi export must contain real
Devanagari glyphs, never the empty squares that a font without the script
produces.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest

from kartik import captions as cap
from kartik import fonts as fontlib
from kartik import ffmpeg as ff
from kartik.errors import MediaError

HINDI_TEXT = "नमस्ते दोस्तों, कैसे हैं आप?"
DEVANAGARI_FONT = Path(
    "/home/user/yt-re/.venv/lib/python3.11/site-packages/fontpkg_noto_sans_devanagari"
    "/files/NotoSansDevanagari[wdth,wght].ttf"
)


def _have_devanagari_font() -> bool:
    if DEVANAGARI_FONT.is_file():
        return True
    path, _note = fontlib.find_font("devanagari")
    return path is not None


needs_devanagari = pytest.mark.skipif(
    not _have_devanagari_font(),
    reason="no Devanagari-capable font installed (pip install fontpkg-noto-sans-devanagari)",
)


# ---------------------------------------------------------------------------
# cmap parsing
# ---------------------------------------------------------------------------

@needs_devanagari
def test_cmap_parser_finds_the_devanagari_range():
    ranges = fontlib.covered_ranges(DEVANAGARI_FONT)
    assert fontlib._in_ranges(0x0915, ranges), "KA (U+0915) must be covered"
    assert fontlib._in_ranges(0x093F, ranges), "vowel sign I (U+093F) must be covered"
    assert fontlib._in_ranges(0x094D, ranges), "virama (U+094D) must be covered"


@needs_devanagari
def test_font_reports_the_scripts_it_can_render():
    scripts = fontlib.font_scripts(DEVANAGARI_FONT)
    assert "devanagari" in scripts
    assert "latin" in scripts


def test_a_font_without_the_script_is_reported_as_missing():
    """A Latin-only font must not be claimed to cover Devanagari."""
    latin_only = None
    for p in fontlib.available_fonts():
        scripts = fontlib.font_scripts(p)
        if "latin" in scripts and "devanagari" not in scripts:
            latin_only = p
            break
    if latin_only is None:
        pytest.skip("no Latin-only font installed")
    missing = fontlib.font_covers_text(latin_only, HINDI_TEXT)
    assert missing, "a Latin-only font must report Devanagari characters as missing"
    assert fontlib.font_covers_text(latin_only, "Hello") == []


def test_font_covers_text_ignores_whitespace():
    path, _note = fontlib.find_font("latin")
    assert path is not None
    assert fontlib.font_covers_text(path, "a b\nc\td") == []


def test_parsing_a_non_font_raises():
    from kartik.fonts import FontError

    with pytest.raises(FontError):
        fontlib.covered_ranges(Path(__file__))


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------

def test_available_fonts_is_not_empty():
    assert fontlib.available_fonts(), "at least one system font should be found"


def test_find_font_reports_a_useful_note_when_nothing_matches():
    path, note = fontlib.find_font("cjk")
    if path is None:
        assert "no installed font covers" in note.lower()
    else:
        assert "cjk" in note.lower()


def test_find_font_refuses_an_explicit_font_that_lacks_the_script():
    latin_only = None
    for p in fontlib.available_fonts():
        scripts = fontlib.font_scripts(p)
        if "latin" in scripts and "devanagari" not in scripts:
            latin_only = p
            break
    if latin_only is None:
        pytest.skip("no Latin-only font installed")
    path, note = fontlib.find_font("devanagari", prefer=latin_only)
    assert path is None
    assert "does not contain devanagari" in note.lower()


@needs_devanagari
def test_font_family_is_read_from_the_name_table():
    family = fontlib.font_family(DEVANAGARI_FONT)
    assert family == "Noto Sans Devanagari"


def test_scripts_in_text_detects_devanagari():
    assert "devanagari" in fontlib.scripts_in_text(HINDI_TEXT)
    assert "latin" in fontlib.scripts_in_text("Hello world")


# ---------------------------------------------------------------------------
# caption burn-in
# ---------------------------------------------------------------------------

def test_apply_font_family_replaces_the_existing_entry():
    style = "Fontname=DejaVu Sans,Fontsize=13,Outline=1"
    out = cap._apply_font_family(style, "Noto Sans Devanagari")
    assert "Fontname=Noto Sans Devanagari" in out
    assert "DejaVu Sans" not in out
    assert "Fontsize=13" in out
    assert "Outline=1" in out


def test_apply_font_family_adds_the_entry_when_missing():
    out = cap._apply_font_family("Fontsize=13", "Noto Sans Devanagari")
    assert out.startswith("Fontname=Noto Sans Devanagari")
    assert "Fontsize=13" in out


def test_apply_font_family_with_no_style():
    assert cap._apply_font_family("", "X") == "Fontname=X"


def test_font_support_note_is_honest_about_missing_fonts(monkeypatch):
    monkeypatch.setattr(fontlib, "find_font", lambda script, **kw: (None, "nothing installed"))
    note = cap.font_support_note("hi")
    assert "WARNING" in note
    assert "refused" in note


@needs_devanagari
def test_burn_in_uses_a_devanagari_capable_font(tmp_path, clip):
    srt = tmp_path / "hi.srt"
    srt.write_text(
        f"1\n00:00:01,000 --> 00:00:03,500\n{HINDI_TEXT}\n", encoding="utf-8"
    )
    track = cap.read(srt)
    res = cap.burn_in(clip, track, out_dir=tmp_path, attested=True)
    assert Path(res["output"]).exists()
    assert res["font"], "a font must be recorded in the report"
    assert "devanagari" in fontlib.font_scripts(res["font"])


@needs_devanagari
def test_burn_in_renders_real_glyphs_not_tofu_boxes(tmp_path, clip):
    """The rendered caption must not be a row of empty squares."""
    srt = tmp_path / "hi.srt"
    srt.write_text(
        f"1\n00:00:01,000 --> 00:00:03,500\n{HINDI_TEXT}\n", encoding="utf-8"
    )
    track = cap.read(srt)
    res = cap.burn_in(clip, track, out_dir=tmp_path, attested=True)
    frame = _grab_frame(Path(res["output"]), at=2.0)
    boxes = _count_tofu_boxes(frame)
    assert boxes == 0, f"{boxes} tofu boxes were rendered instead of Devanagari glyphs"


@needs_devanagari
def test_burn_in_refuses_a_font_that_cannot_render_the_text(tmp_path, clip):
    latin_only = None
    for p in fontlib.available_fonts():
        scripts = fontlib.font_scripts(p)
        if "latin" in scripts and "devanagari" not in scripts:
            latin_only = p
            break
    if latin_only is None:
        pytest.skip("no Latin-only font installed")

    srt = tmp_path / "hi.srt"
    srt.write_text(
        f"1\n00:00:01,000 --> 00:00:03,500\n{HINDI_TEXT}\n", encoding="utf-8"
    )
    track = cap.read(srt)
    with pytest.raises(MediaError) as exc:
        cap.burn_in(clip, track, out_dir=tmp_path, attested=True, font=latin_only)
    assert "cannot render" in str(exc.value)


def test_burn_in_requires_an_attestation(tmp_path, clip):
    srt = tmp_path / "hi.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,500\nHello\n", encoding="utf-8")
    track = cap.read(srt)
    from kartik.errors import PolicyViolation

    with pytest.raises(PolicyViolation):
        cap.burn_in(clip, track, out_dir=tmp_path, attested=False)


def test_burn_in_keeps_the_source_untouched(tmp_path, clip):
    before = clip.read_bytes()
    srt = tmp_path / "en.srt"
    srt.write_text("1\n00:00:01,000 --> 00:00:03,500\nHello there\n", encoding="utf-8")
    track = cap.read(srt)
    cap.burn_in(clip, track, out_dir=tmp_path, attested=True)
    assert clip.read_bytes() == before


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _grab_frame(video: Path, at: float, width: int = 640, height: int = 360) -> np.ndarray:
    raw = subprocess.run(
        [ff.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-ss", f"{at}",
         "-i", str(video), "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
        capture_output=True, check=True,
    ).stdout
    return np.frombuffer(raw[: width * height], dtype=np.uint8).reshape(height, width)


def _count_tofu_boxes(frame: np.ndarray) -> int:
    """Count hollow rectangles in the lower third - the missing-glyph shape.

    A missing glyph is drawn as an empty rectangle: a bright outline with a
    dark middle.  The test therefore looks for a bright *border* around a
    dark *interior*, rather than for filled pixels.
    """
    from scipy import ndimage

    band = frame[int(frame.shape[0] * 0.70) :, :]
    bright = band > 200
    labelled, count = ndimage.label(bright)
    boxes = 0
    for slc in ndimage.find_objects(labelled):
        if slc is None:
            continue
        ys, xs = slc
        h = ys.stop - ys.start
        w = xs.stop - xs.start
        if not (8 <= h <= 30 and 6 <= w <= 30) or h < 4 or w < 4:
            continue
        patch = bright[ys.start : ys.stop, xs.start : xs.stop]
        border = np.zeros_like(patch)
        border[0, :] = border[-1, :] = True
        border[:, 0] = border[:, -1] = True
        interior = ~border
        border_fill = float(patch[border].mean())
        interior_fill = float(patch[interior].mean()) if interior.any() else 1.0
        # A tofu glyph is an outline around a completely empty middle.  Real
        # letters have ink inside their outline - "O" has a counter, "H" has
        # a gap - so an empty interior is the distinguishing feature.
        if h > 0 and not (0.3 <= w / h <= 1.6):
            continue
        if border_fill >= 0.55 and interior_fill <= 0.06:
            boxes += 1
    return boxes
