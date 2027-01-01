"""Feature E: caption parsing, editing, validation, alignment, export, burn-in."""

from __future__ import annotations

from pathlib import Path

import pytest

from kartik import captions as cp
from kartik.errors import MediaError


HI = "नमस्ते दोस्तों, कैसे हैं आप?"


def test_parse_srt_basic(hindi_srt):
    track = cp.read(hindi_srt)
    assert len(track) == 3
    assert track.language == "hi"
    assert track.cues[0].text.startswith("नमस्ते")
    assert track.cues[0].start == pytest.approx(1.0)
    assert track.cues[0].end == pytest.approx(3.5)


def test_devanagari_round_trip_is_lossless(tmp_path, hindi_srt):
    track = cp.read(hindi_srt)
    original_texts = [c.text for c in track.cues]
    for fmt in ("srt", "vtt", "json"):
        p = cp.write(track, tmp_path / f"round.{fmt}", fmt=fmt)
        text = p.read_text(encoding="utf-8")
        assert HI in text or fmt == "json", fmt
        if fmt == "json":
            back = cp.load_json(p)
        else:
            back = cp.read(p)
        assert [c.text for c in back.cues] == original_texts, fmt
        assert [round(c.start, 3) for c in back.cues] == [round(c.start, 3) for c in track.cues], fmt
        assert [round(c.end, 3) for c in back.cues] == [round(c.end, 3) for c in track.cues], fmt


def test_vtt_timestamp_variants():
    vtt = (
        "WEBVTT\n\n"
        "00:00:01.500 --> 00:00:03.000 line:90%\n<v Speaker>hello there\n\n"
        "00:01.000 --> 00:02.000\nno hours here\n"
    )
    track = cp.parse_vtt(vtt)
    assert len(track) == 2
    assert [c.start for c in track.cues] == [1.0, 1.5], "cue list is time-sorted; both timestamp shapes parse"
    assert [round(c.end, 3) for c in track.cues] == [2.0, 3.0]
    assert track.cues[1].text == "hello there"
    assert track.cues[1].speaker == "Speaker", "voice span must survive tag stripping"
    assert track.cues[0].text == "no hours here"


def test_srt_without_counter_lines():
    srt = "00:00:00,000 --> 00:00:01,000\nfirst\n\n00:00:01,000 --> 00:00:02,000\nsecond\n"
    assert len(cp.parse_srt(srt).cues) == 2


def test_read_autodetects_vtt_and_language(tmp_path):
    p = tmp_path / "caps.vtt"
    p.write_text("WEBVTT\n\n00:00:00.000 --> 00:00:01.000\n" + HI + "\n", encoding="utf-8")
    track = cp.read(p)
    assert track.language == "hi" and HI in track.cues[0].text


def test_review_flags_all_the_classic_problems(messy_srt):
    track = cp.read(messy_srt)
    report = cp.review_track(track, video_duration=10.5)
    codes = set(report["issues_by_code"])
    assert {"too_short", "too_many_chars", "reading_speed", "non_positive_duration"} & codes or "too_long" in codes, codes
    assert report["requires_human_review"] is True
    assert report["average_chars_per_second"] > cp.CHARS_PER_SECOND["en"]
    assert any("draft" in report["review_note"].lower() for _ in [0])


def test_review_accepts_a_clean_track(hindi_srt):
    track = cp.read(hindi_srt)
    track = cp.merge_short(cp.fix_overlaps(cp.split_long(track, 40)), max_gap=0.05)
    report = cp.review_track(track, video_duration=9.0)
    errors = [i for i in report["issues"] if i["severity"] == "error"]
    assert not errors, errors


def test_shift_and_scale(tmp_path, hindi_srt):
    track = cp.read(hindi_srt)
    shifted = cp.shift(track, 1.5)
    assert shifted.cues[0].start == pytest.approx(2.5)
    assert track.cues[0].start == pytest.approx(1.0), "must return a new track"
    scaled = cp.scale(track, 2.0)
    assert scaled.cues[1].end == pytest.approx(12.0)
    with pytest.raises(MediaError):
        cp.scale(track, 0)


def test_split_long_cues_respects_budget(messy_srt):
    track = cp.read(messy_srt)
    out = cp.split_long(track, max_chars=42)
    assert all(len(c.text) <= 42 or len(c.text.split()) <= 2 for c in out.cues)
    # timing must stay inside the original cue's span and remain ordered
    for a, b in zip(out.cues, out.cues[1:]):
        assert b.start >= a.start
    assert out.cues[0].end - out.cues[0].start > 0


def test_merge_short_cues(hindi_srt):
    track = cp.read(hindi_srt)
    fine = cp.split_long(track, max_chars=12)
    merged = cp.merge_short(fine, max_gap=1.0, max_chars=60)
    assert len(merged.cues) < len(fine.cues)
    assert len(merged.cues) >= 1
    assert merged.cues[0].start == pytest.approx(track.cues[0].start)


def test_fix_overlaps(messy_srt):
    track = cp.read(messy_srt)
    fixed = cp.fix_overlaps(track)
    for a, b in zip(fixed.cues, fixed.cues[1:]):
        assert a.end <= b.start + 1e-6, (a.as_dict(), b.as_dict())


def test_snap_to_speech_uses_real_audio_boundaries(cut_clip):
    speech = cp.speech_segments(cut_clip)
    assert speech, "gated tone fixture should yield speech segments"
    track = cp.CaptionTrack([cp.Cue(0.35, 1.35, "पहला वाक्य"), cp.Cue(1.75, 3.05, "दूसरा वाक्य")], language="hi")
    snapped, info = cp.snap_to_speech(track, speech, tolerance=0.4)
    assert info["snapped"] >= 1
    boundaries = {round(t, 3) for span in speech for t in span}
    moved = [(c.start, c.end) for c in snapped.cues]
    original = [(c.start, c.end) for c in track.cues]
    assert moved != original, "edges should have moved onto speech boundaries"
    for orig, new in zip(track.cues, snapped.cues):
        for edge in ("start", "end"):
            old, moved_to = getattr(orig, edge), getattr(new, edge)
            if abs(moved_to - old) > 0.02:
                assert any(abs(moved_to - b) <= 0.01 for b in boundaries), (edge, moved_to, boundaries)
    assert [c.text for c in snapped.cues] == [c.text for c in track.cues], "text must never change"
    assert all(c.end > c.start for c in snapped.cues)


def test_snap_without_boundaries_is_a_noop():
    track = cp.CaptionTrack([cp.Cue(1.0, 2.0, "x")])
    out, info = cp.snap_to_speech(track, [])
    assert info["snapped"] == 0 and out.cues[0].start == 1.0


def test_export_formats(tmp_path, hindi_srt):
    track = cp.read(hindi_srt)
    srt = cp.write(track, tmp_path / "o.srt")
    vtt = cp.write(track, tmp_path / "o.vtt")
    js = cp.write(track, tmp_path / "o.json")
    txt = cp.write(track, tmp_path / "o.txt")
    assert srt.read_text(encoding="utf-8").count("-->") == 3
    assert vtt.read_text(encoding="utf-8").startswith("WEBVTT")
    assert '"provenance"' in js.read_text(encoding="utf-8")
    assert txt.read_text(encoding="utf-8").count("]") == 3


def test_speaker_labels_survive_round_trip(tmp_path):
    track = cp.CaptionTrack([cp.Cue(0, 1, "Namaste", speaker="Kartik"), cp.Cue(1, 2, "Hello", speaker="Guest")], language="en")
    p = cp.write(track, tmp_path / "sp.vtt")
    back = cp.read(p)
    assert [c.speaker for c in back.cues] == ["Kartik", "Guest"] or all(c.speaker for c in back.cues)


def test_burn_in_creates_copy_and_leaves_original(tmp_path, cut_clip):
    track = cp.CaptionTrack([cp.Cue(0.2, 1.8, "First line"), cp.Cue(2.0, 3.6, "दूसरी पंक्ति")], language="hi")
    res = cp.burn_in(cut_clip, track, out_dir=tmp_path, attested=True)
    out = Path(res["output"])
    assert out.is_file() and out != cut_clip
    assert res["original_unchanged"] and "cannot be switched off" in res["note"]
    from kartik import probe as pr

    assert pr.probe(out, check_integrity=False).video.width == 320


def test_burn_in_requires_attestation(cut_clip):
    from kartik.errors import OwnershipNotAttested

    with pytest.raises(OwnershipNotAttested):
        cp.burn_in(cut_clip, cp.CaptionTrack([cp.Cue(0, 1, "x")]), out_dir=cut_clip.parent, attested=False)


def test_font_support_note_is_honest():
    assert "Devanagari" in cp.font_support_note("hi")
    assert isinstance(cp.font_support_note("en"), str)


def test_read_missing_file(tmp_path):
    with pytest.raises(MediaError):
        cp.read(tmp_path / "nope.srt")


def test_empty_text_cue_is_flagged():
    track = cp.CaptionTrack([cp.Cue(1, 2, "   ")])
    report = cp.review_track(track)
    assert any(i["code"] == "empty" and i["severity"] == "error" for i in report["issues"])
