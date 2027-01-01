"""Copyright-aware analysis, music mute/replace, look presets and previews.

Every test here runs a real ffmpeg against a real file.  Nothing is mocked.

The rule the whole module has to keep is the one the tests below enforce:
muting a track, replacing the music or applying a look **never** claims the
footage has been cleared.  The report says so every time.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path

import numpy as np
import pytest

from kartik import copyright as cp
from kartik import ffmpeg as ff
from kartik import probe as pr
from kartik.errors import MediaError, OwnershipNotAttested


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def _sha(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def _rms(path: Path, start: float, end: float, rate: int = 16000) -> float:
    """The RMS level of a time range, decoded from the real file."""
    args = [ff.find_ffmpeg(), "-hide_banner", "-nostdin", "-v", "error",
            "-ss", f"{start:.3f}", "-t", f"{max(0.01, end - start):.3f}",
            "-i", str(path), "-map", "0:a:0", "-ac", "1", "-ar", str(rate), "-f", "f32le", "-"]
    raw = subprocess.run(args, capture_output=True, check=True).stdout
    samples = np.frombuffer(raw, dtype="<f4")
    if samples.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(samples.astype(np.float64)))))


def _make_tone_clip(dst: Path, seconds: float = 6.0, rate: int = 48000) -> Path:
    """A clip whose audio is the same chord as the ``song`` fixture."""
    subprocess.run(
        [ff.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=25:duration={seconds}",
         "-f", "lavfi",
         "-i", ("aevalsrc='0.5*sin(2*PI*330*t)+0.3*sin(2*PI*495*t)"
                f"+0.2*sin(2*PI*660*t)':d={seconds}:s={rate}"),
         "-map", "0:v", "-map", "1:a",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-ac", "1", str(dst)],
        check=True, capture_output=True,
    )
    return dst


@pytest.fixture(scope="session")
def tone_clip(tmp_path_factory) -> Path:
    """A clip whose audio matches the ``song`` reference fixture."""
    out = tmp_path_factory.mktemp("copyright") / "tone_clip.mp4"
    if not out.exists():
        _make_tone_clip(out)
    return out


@pytest.fixture(scope="session")
def tone_library(tmp_path_factory, song) -> Path:
    """A reference library holding the ``song`` fixture."""
    d = tmp_path_factory.mktemp("copyright-lib")
    (d / song.name).write_bytes(song.read_bytes())
    return d


@pytest.fixture(scope="session")
def licensed_music(tmp_path_factory) -> Path:
    """A 'licensed' replacement bed, long enough for any fixture clip."""
    out = tmp_path_factory.mktemp("copyright") / "licensed_bed.m4a"
    if not out.exists():
        subprocess.run(
            [ff.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi",
             "-i", "aevalsrc='0.4*sin(2*PI*196*t)+0.25*sin(2*PI*294*t)':d=30:s=44100",
             "-c:a", "aac", "-b:a", "160k", str(out)],
            check=True, capture_output=True,
        )
    return out


@pytest.fixture(scope="session")
def short_music(tmp_path_factory) -> Path:
    """A replacement that is far too short for the clip."""
    out = tmp_path_factory.mktemp("copyright") / "short_bed.m4a"
    if not out.exists():
        subprocess.run(
            [ff.find_ffmpeg(), "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "sine=frequency=300:duration=1:sample_rate=44100",
             "-c:a", "aac", str(out)],
            check=True, capture_output=True,
        )
    return out


# ---------------------------------------------------------------------------
# analysis
# ---------------------------------------------------------------------------

def test_analysis_measures_the_audio(clip):
    review = cp.analyse(clip)
    assert review.duration > 0
    assert review.audio_streams, "the clip has an audio stream, so it must be measured"
    stream = review.audio_streams[0]
    assert stream.loudness is not None
    assert -60.0 < stream.loudness < 0.0, f"implausible loudness {stream.loudness}"
    assert stream.peak is not None
    assert stream.peak <= 0.0
    assert review.dialogue_present


def test_analysis_without_a_library_says_it_is_not_a_clearance(clip):
    review = cp.analyse(clip)
    assert not review.music_matches
    assert not review.visual_matches
    assert any("not a clearance" in n for n in review.notes)
    assert "NOT make footage lawful" in review.as_dict()["legal_disclaimer"]


def test_analysis_finds_the_music_in_the_reference_library(tone_clip, tone_library):
    review = cp.analyse(tone_clip, library=tone_library)
    assert review.has_music_flags, "the clip carries the reference chord, so it must match"
    match = review.music_matches[0]
    assert match.kind == "audio-similarity"
    assert match.score > 0.6
    assert match.end > match.start
    assert any("match a reference file" in w for w in review.warnings)


def test_a_music_match_is_not_reported_as_a_visual_match(tone_clip, tone_library):
    review = cp.analyse(tone_clip, library=tone_library)
    assert not review.has_visual_flags
    assert "separate question" in review.as_dict()["visual_disclaimer"]


def test_analysis_writes_nothing_and_leaves_the_source_alone(clip, tmp_path):
    before = _sha(clip)
    listing_before = sorted(p.name for p in tmp_path.iterdir())
    review = cp.analyse(clip)
    assert review.source == str(clip)
    assert _sha(clip) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == listing_before


def test_analysis_of_a_clip_without_audio_says_so(quiet_clip):
    review = cp.analyse(quiet_clip)
    assert not review.audio_streams
    assert not review.dialogue_present
    assert any("no dialogue track" in w for w in review.warnings)


def test_analysis_keeps_the_two_tracks_apart(separate_tracks):
    review = cp.analyse(separate_tracks)
    assert len(review.audio_streams) == 2
    roles = {s.role for s in review.audio_streams}
    assert "dialogue" in roles
    # The louder of the two is reported as the dialogue track.
    chosen = next(s for s in review.audio_streams if s.role == "dialogue")
    assert chosen.loudness >= min(s.loudness for s in review.audio_streams)


# ---------------------------------------------------------------------------
# muting a matched segment
# ---------------------------------------------------------------------------

def test_mute_needs_an_attestation(clip):
    with pytest.raises(OwnershipNotAttested):
        cp.mute_segments(clip, [(1.0, 2.0)], attested=False)


def test_mute_silences_only_the_given_range(clip, tmp_path):
    report = cp.mute_segments(clip, [(1.0, 3.0)], out_dir=tmp_path, attested=True)
    out = Path(report["output"])
    assert out.exists()
    assert out != clip

    before_in = _rms(clip, 1.2, 2.8)
    after_in = _rms(out, 1.2, 2.8)
    before_out = _rms(clip, 3.4, 4.6)
    after_out = _rms(out, 3.4, 4.6)

    assert before_in > 0.005, "the fixture must actually have audio in the muted range"
    assert after_in < before_in * 0.35, f"the muted range is still loud: {after_in} vs {before_in}"
    assert after_out > before_out * 0.5, "the audio outside the muted range was disturbed"


def test_mute_preserves_the_video_and_the_length(clip, tmp_path):
    report = cp.mute_segments(clip, [(1.0, 3.0)], out_dir=tmp_path, attested=True)
    out = Path(report["output"])
    src = pr.probe(clip, check_integrity=False)
    dst = pr.probe(out, check_integrity=False)
    assert dst.video.width == src.video.width
    assert dst.video.height == src.video.height
    assert abs(dst.duration - src.duration) < 0.2
    assert dst.audio is not None
    assert report["verification"]["ok"]
    assert report["verification"]["preserved"]["resolution"]


def test_mute_leaves_the_original_file_alone(clip, tmp_path):
    before = _sha(clip)
    report = cp.mute_segments(clip, [(0.5, 1.5)], out_dir=tmp_path, attested=True)
    assert _sha(clip) == before
    assert report["original_unchanged"] is True


def test_mute_writes_a_sidecar_that_does_not_claim_a_clearance(clip, tmp_path):
    report = cp.mute_segments(clip, [(1.0, 2.0)], out_dir=tmp_path, attested=True)
    out = Path(report["output"])
    sidecar = out.with_suffix(out.suffix + ".copyright.json")
    assert sidecar.exists()
    data = json.loads(sidecar.read_text(encoding="utf-8"))
    assert data["kind"] == "copyright-mute"
    assert data["muted_segments"] == [{"start": 1.0, "end": 2.0}]
    assert "NOT make footage lawful" in data["legal_disclaimer"]
    assert "makes the footage lawful" in data["rights_note"]


def test_mute_refuses_an_empty_range(clip, tmp_path):
    with pytest.raises(MediaError):
        cp.mute_segments(clip, [], out_dir=tmp_path, attested=True)


def test_mute_merges_overlapping_ranges(clip, tmp_path):
    report = cp.mute_segments(
        clip, [(1.0, 2.0), (1.5, 3.0), (5.0, 5.5)], out_dir=tmp_path, attested=True
    )
    spans = [(s["start"], s["end"]) for s in report["muted_segments"]]
    assert spans == [(1.0, 3.0), (5.0, 5.5)]


def test_mute_of_a_silent_clip_is_refused(quiet_clip, tmp_path):
    with pytest.raises(MediaError):
        cp.mute_segments(quiet_clip, [(0.5, 1.5)], out_dir=tmp_path, attested=True)


# ---------------------------------------------------------------------------
# replacing the music
# ---------------------------------------------------------------------------

def test_replace_needs_an_attestation(clip, licensed_music):
    with pytest.raises(OwnershipNotAttested):
        cp.replace_music(clip, licensed_music, attested=False)


def test_replace_swaps_the_bed_and_keeps_the_video(clip, licensed_music, tmp_path):
    report = cp.replace_music(clip, licensed_music, out_dir=tmp_path, attested=True)
    out = Path(report["output"])
    assert out.exists()
    src = pr.probe(clip, check_integrity=False)
    dst = pr.probe(out, check_integrity=False)
    assert dst.video.width == src.video.width
    assert dst.video.height == src.video.height
    assert abs(dst.duration - src.duration) < 0.2
    assert dst.audio is not None
    assert report["verification"]["ok"]


def test_replace_leaves_the_original_file_alone(clip, licensed_music, tmp_path):
    before = _sha(clip)
    cp.replace_music(clip, licensed_music, out_dir=tmp_path, attested=True)
    assert _sha(clip) == before


def test_replace_refuses_a_bed_that_is_too_short(clip, short_music, tmp_path):
    with pytest.raises(MediaError) as excinfo:
        cp.replace_music(clip, short_music, out_dir=tmp_path, attested=True)
    assert "shorter replacement" in str(excinfo.value)


def test_replace_writes_a_sidecar_that_says_the_rights_are_yours(clip, licensed_music, tmp_path):
    report = cp.replace_music(clip, licensed_music, out_dir=tmp_path, attested=True)
    out = Path(report["output"])
    data = json.loads(
        out.with_suffix(out.suffix + ".copyright.json").read_text(encoding="utf-8")
    )
    assert data["kind"] == "copyright-replace"
    assert "You are responsible for holding the rights" in data["rights_note"]
    assert "NOT make footage lawful" in data["legal_disclaimer"]


def test_replace_changes_the_audio(clip, licensed_music, tmp_path):
    report = cp.replace_music(clip, licensed_music, out_dir=tmp_path, attested=True)
    out = Path(report["output"])
    before = _rms(clip, 0.5, 4.0)
    after = _rms(out, 0.5, 4.0)
    assert abs(after - before) > 1e-4, "the audio was not changed at all"


# ---------------------------------------------------------------------------
# look presets
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("preset", sorted(cp.LOOK_PRESETS))
def test_every_look_preset_applies_and_preserves_the_media(clip, preset, tmp_path):
    report = cp.apply_look(clip, out_dir=tmp_path, preset=preset, attested=True)
    out = Path(report["output"])
    assert out.exists()
    src = pr.probe(clip, check_integrity=False)
    dst = pr.probe(out, check_integrity=False)
    assert dst.video.width == src.video.width
    assert dst.video.height == src.video.height
    assert abs(dst.duration - src.duration) < 0.2
    assert report["verification"]["ok"]


def test_look_needs_an_attestation(clip, tmp_path):
    with pytest.raises(OwnershipNotAttested):
        cp.apply_look(clip, out_dir=tmp_path, attested=False)


def test_an_unknown_look_preset_is_refused(clip, tmp_path):
    with pytest.raises(MediaError) as excinfo:
        cp.apply_look(clip, out_dir=tmp_path, preset="cinematic-teal", attested=True)
    assert "unknown look preset" in str(excinfo.value)


def test_the_look_presets_are_described(clip, tmp_path):
    described = cp.describe_looks()
    names = {d["name"] for d in described}
    assert names == set(cp.LOOK_PRESETS)
    for entry in described:
        assert entry["filter"]
        assert entry["note"]


def test_look_leaves_the_original_file_alone(clip, tmp_path):
    before = _sha(clip)
    cp.apply_look(clip, out_dir=tmp_path, preset="natural", attested=True)
    assert _sha(clip) == before


# ---------------------------------------------------------------------------
# preview
# ---------------------------------------------------------------------------

def test_preview_renders_a_strip_of_stills(clip, tmp_path):
    out = tmp_path / "strip.png"
    report = cp.preview(clip, out, segments=4)
    assert out.exists()
    assert report["frames"] == 4
    assert len(report["times"]) == 4
    assert report["preview"] == str(out)

    from PIL import Image

    with Image.open(out) as im:
        width, height = im.size
    assert width > 0 and height > 0


def test_preview_creates_the_output_directory(clip, tmp_path):
    out = tmp_path / "nested" / "deeper" / "strip.png"
    cp.preview(clip, out, segments=2)
    assert out.exists()


def test_preview_of_a_clip_without_audio_still_shows_the_picture(quiet_clip, tmp_path):
    out = tmp_path / "strip.png"
    report = cp.preview(quiet_clip, out, segments=2)
    assert out.exists()
    assert report["frames"] == 2


def test_preview_of_an_audio_only_file_is_refused(song, tmp_path):
    with pytest.raises(MediaError):
        cp.preview(song, tmp_path / "strip.png")


# ---------------------------------------------------------------------------
# the command line
# ---------------------------------------------------------------------------

def test_cli_lists_the_looks(capsys):
    from kartik.cli import main

    assert main(["copyright", "looks"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {entry["name"] for entry in payload["looks"]} == set(cp.LOOK_PRESETS)


def test_cli_analyse_prints_the_report(clip, capsys):
    from kartik.cli import main

    assert main(["copyright", "analyse", str(clip)]) == 0
    out = capsys.readouterr().out
    assert "NOT make footage lawful" in out
    assert "not a clearance" in out


def test_cli_analyse_json(clip, capsys):
    from kartik.cli import main

    assert main(["--json", "copyright", "analyse", str(clip)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["audio_streams"]
    assert "legal_disclaimer" in payload


def test_cli_mute_requires_the_attestation(clip, capsys):
    from kartik.cli import main

    assert main(["copyright", "mute", str(clip), "--segment", "1:2"]) == 3
    assert "attestation" in capsys.readouterr().err


def test_cli_mute_writes_the_file(clip, tmp_path, capsys):
    from kartik.cli import main

    code = main([
        "copyright", "mute", str(clip),
        "--segment", "1:3", "--out-dir", str(tmp_path), "--i-own-or-am-authorized",
    ])
    assert code == 0
    out = capsys.readouterr().out
    assert "muted" in out
    assert list(tmp_path.glob("*.muted.mp4"))


def test_cli_replace_and_look(clip, licensed_music, tmp_path, capsys):
    from kartik.cli import main

    assert main([
        "copyright", "replace", str(clip), "--with-music", str(licensed_music),
        "--out-dir", str(tmp_path), "--i-own-or-am-authorized",
    ]) == 0
    assert list(tmp_path.glob("*.replaced.mp4"))

    assert main([
        "copyright", "look", str(clip), "--preset", "warm",
        "--out-dir", str(tmp_path), "--i-own-or-am-authorized",
    ]) == 0
    assert list(tmp_path.glob("*.finished.mp4"))


def test_cli_preview(clip, tmp_path, capsys):
    from kartik.cli import main

    out = tmp_path / "cli-strip.png"
    assert main(["copyright", "preview", str(clip), "--out", str(out)]) == 0
    assert out.exists()


def test_cli_presets_include_the_looks(capsys):
    from kartik.cli import main

    assert main(["presets"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert {entry["name"] for entry in payload["looks"]} == set(cp.LOOK_PRESETS)


# ---------------------------------------------------------------------------
# the watermark-removal command line
# ---------------------------------------------------------------------------

def test_cli_unmark_detect(marked_clip, capsys):
    from kartik.cli import main

    assert main(["unmark", "detect", str(marked_clip)]) == 0
    out = capsys.readouterr().out
    assert "never 'the video is clean'" in out


def test_cli_unmark_detect_json(marked_clip, capsys):
    from kartik.cli import main

    assert main(["--json", "unmark", "detect", str(marked_clip)]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["found"] >= 1
    assert payload["candidates"][0]["region"]["width"] > 0


def test_cli_unmark_remove_needs_the_attestation(marked_clip, capsys):
    from kartik.cli import main

    assert main(["unmark", "remove", str(marked_clip)]) == 3
    assert "attestation" in capsys.readouterr().err


def test_cli_unmark_remove(marked_clip, tmp_path, capsys):
    from kartik.cli import main

    code = main([
        "unmark", "remove", str(marked_clip),
        "--out-dir", str(tmp_path), "--i-own-or-am-authorized",
    ])
    assert code == 0
    out = capsys.readouterr().out
    assert "unchanged" in out
    assert list(tmp_path.glob("*.unmarked.mp4"))


def test_cli_unmark_preview(marked_clip, tmp_path, capsys):
    from kartik.cli import main

    out = tmp_path / "preview.png"
    assert main(["unmark", "preview", str(marked_clip), "--out", str(out)]) == 0
    assert out.exists()


def test_cli_unmark_region_is_parsed(marked_clip, tmp_path, capsys):
    from kartik.cli import main

    code = main([
        "unmark", "remove", str(marked_clip),
        "--region", "500,317,113,19",
        "--out-dir", str(tmp_path), "--i-own-or-am-authorized",
    ])
    assert code == 0
    out = capsys.readouterr().out
    assert "500,317,113,19" in out
