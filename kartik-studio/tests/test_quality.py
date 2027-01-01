"""Feature F: quality/content review, and the feature-D audio statistics report."""

from __future__ import annotations

from pathlib import Path

import pytest

from kartik import quality as qu


def test_review_reports_streams_and_levels(clip):
    rep = qu.review(clip, analyze_audio=True, measure_lufs=True, scene_threshold=0.95)
    assert rep.info.video.width == 640
    assert rep.audio_stats, rep.as_dict()
    for key in ("peak_dbfs", "clip_ratio", "noise_floor_dbfs", "speech_ratio", "dc_offset"):
        assert key in rep.audio_stats
    assert rep.loudness.get("available") is True
    assert isinstance(rep.loudness["input_i"], float)
    assert rep.original["size_bytes"] == Path(clip).stat().st_size


def test_review_flags_missing_audio(quiet_clip):
    rep = qu.review(quiet_clip, analyze_audio=False, measure_lufs=False)
    assert rep.has("no_audio")
    issue = next(i for i in rep.issues if i.code == "no_audio")
    assert issue.suggestion
    assert not rep.has("clipping")


def test_review_detects_low_resolution(cut_clip):
    rep = qu.review(cut_clip, analyze_audio=False, measure_lufs=False, scene_threshold=0.98)
    assert rep.has("low_resolution"), [i.code for i in rep.issues]


def test_scene_detection_finds_the_hard_cut(cut_clip):
    from kartik import quality as q2

    scenes = q2.detect_scenes(cut_clip, threshold=0.25)
    assert scenes, "red->blue cut must register"
    assert any(1.6 <= s["time"] <= 2.4 for s in scenes), scenes
    assert all(s["score"] > 0 for s in scenes)


def test_scene_cuts_are_reported_not_removed(cut_clip):
    rep = qu.review(cut_clip, analyze_audio=False, measure_lufs=False, scene_threshold=0.25)
    assert len(rep.scenes) >= 1, rep.as_dict()
    near_cut = [s for s in rep.scenes if 1.7 <= s["time"] <= 2.3]
    assert near_cut, rep.scenes
    cut_issue = next((i for i in rep.issues if i.code == "scene_cuts"), None)
    assert cut_issue is not None
    assert cut_issue.automatic is False
    assert "without your approval" in cut_issue.suggestion


def test_suggested_fixes_are_never_applied(clip):
    """Acceptance criterion: every issue must carry an opt-in suggestion only."""
    rep = qu.review(clip, analyze_audio=True, measure_lufs=True, scene_threshold=0.25)
    assert rep.issues
    assert all(not i.automatic for i in rep.issues)
    assert all(i.severity in ("info", "warning", "error", "critical") for i in rep.issues)


def test_black_frame_detection(tmp_path, ffmpeg_exe):
    import subprocess

    p = tmp_path / "black.mp4"
    subprocess.run([ffmpeg_exe, "-hide_banner", "-y", "-f", "lavfi",
                    "-i", "color=c=black:s=320x180:r=25:d=2", "-f", "lavfi", "-i",
                    "color=c=white:s=320x180:r=25:d=2",
                    "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]", "-map", "[v]",
                    "-c:v", "libx264", "-preset", "ultrafast", str(p)], check=True, capture_output=True)
    rep = qu.review(p, analyze_audio=False, measure_lufs=False)
    assert rep.black_intervals, rep.as_dict()
    assert any(i.code == "black_segment" and i.time_range for i in rep.issues)
    assert all(not i.automatic for i in rep.issues)


def test_silence_detection(cut_clip):
    sil = qu.detect_silence(cut_clip, noise_db=-45.0, min_duration=0.4)
    assert sil, "gated fixture should contain silence"
    assert all(s["end"] > s["start"] for s in sil)


def test_clipping_detection(tmp_path, ffmpeg_exe):
    import numpy as np
    import subprocess

    wav = tmp_path / "clip.wav"
    sr = 16000
    t = np.arange(sr * 2) / sr
    x = np.clip(3.0 * np.sin(2 * np.pi * 200 * t), -1.0, 1.0)
    (wav).write_bytes(
        b"RIFF" + (0).to_bytes(4, "little") + b"WAVEfmt " + (16).to_bytes(4, "little")
        + (1).to_bytes(2, "little") + (1).to_bytes(2, "little") + (sr).to_bytes(4, "little")
        + (sr * 2).to_bytes(4, "little") + (2).to_bytes(2, "little") + (16).to_bytes(2, "little")
        + b"data" + (len(x) * 2).to_bytes(4, "little") + (x * 32767).astype("<i2").tobytes()
    )
    stats = qu.analyze_audio_samples(np.frombuffer((x * 32767).astype("<i2").tobytes(), dtype="<i2").astype("float32") / 32767.0, sr)
    assert stats["clip_ratio"] > 0.1, stats
    assert stats["peak_dbfs"] > -0.2


def test_analyze_audio_samples_sanity(clip):
    from kartik import probe as pr

    stats = qu.analyze_audio_samples(pr.extract_pcm(clip, sample_rate=16000, limit_seconds=6.0), 16000)
    assert stats["samples"] > 0
    assert -60 < stats["peak_dbfs"] <= 0.5
    assert stats["noise_floor_dbfs"] <= stats["peak_dbfs"]
    assert 0.0 <= stats["speech_ratio"] <= 1.0


def test_report_dict_is_serialisable(clip):
    import json

    rep = qu.review(clip, analyze_audio=True, measure_lufs=False, scene_threshold=0.95)
    text = json.dumps(rep.as_dict(), default=str)
    assert "verdict" in text and len(text) > 500
    assert rep.verdict() in ("clean", "info", "warning", "error", "critical")


def test_summary_lines_human_readable(clip, capsys):
    rep = qu.review(clip, analyze_audio=True, measure_lufs=True, scene_threshold=0.95)
    lines = rep.summary_lines()
    joined = "\n".join(lines)
    assert "audio levels" in joined
    assert "loudness:" in joined
    assert joined.startswith("talk.mp4")


def test_review_does_not_modify_input(clip):
    before = Path(clip).read_bytes()
    qu.review(clip, analyze_audio=True, measure_lufs=True, scene_threshold=0.25)
    assert Path(clip).read_bytes() == before


def test_analysis_is_bounded_on_long_media(tmp_path, clip, ffmpeg_exe):
    import subprocess

    long_file = tmp_path / "long.mp4"
    subprocess.run([ffmpeg_exe, "-hide_banner", "-y", "-stream_loop", "4", "-i", str(clip),
                    "-c", "copy", str(long_file)], check=True, capture_output=True)
    rep = qu.review(long_file, analyze_audio=True, measure_lufs=False, max_analysis_seconds=3.0)
    assert rep.audio_stats["seconds"] <= 3.5
    assert any("bound memory/time" in n or "audio analysis covered" in n for n in rep.limitations), rep.limitations


def test_odd_dimensions_rule():
    """Unit test of the rule: ffmpeg silently rounds odd crops to even."""
    from kartik.probe import MediaInfo, Stream

    def fake(w, h, dar="", fps=25.0, sr=48000):
        return MediaInfo(
            path="x.mp4", size_bytes=1000, sha256="", container="mp4", duration=10.0,
            streams=[Stream(0, "video", codec="h264", width=w, height=h, dar=dar, fps=fps),
                     Stream(1, "audio", codec="aac", sample_rate=sr, channel_layout="mono", channels=1)],
        )

    codes = [i.code for i in qu.video_findings(fake(321, 181))]
    assert "odd_dimensions" in codes, codes
    assert "odd_dimensions" not in [i.code for i in qu.video_findings(fake(320, 180))]
    assert "low_resolution" in [i.code for i in qu.video_findings(fake(320, 180))]
    assert "oversized_height" in [i.code for i in qu.video_findings(fake(7680, 4320))]
    assert "very_large_frame" in [i.code for i in qu.video_findings(fake(7680, 4320))]
    assert "high_fps" in [i.code for i in qu.video_findings(fake(1280, 720, fps=120.0))]
    assert "unusual_aspect" in [i.code for i in qu.video_findings(fake(1000, 700, dar="10:7"))]
    for issue in qu.video_findings(fake(321, 181)):
        assert issue.automatic is False, "no rule may self-apply a change"


def test_audio_rules():
    from kartik.probe import MediaInfo, Stream

    silent = MediaInfo(path="x.mp4", size_bytes=10, sha256="", streams=[Stream(0, "video", width=640, height=360)])
    assert any(i.code == "no_audio" for i in qu.audio_findings(silent))
    low = MediaInfo(path="x.mp4", size_bytes=10, sha256="", streams=[
        Stream(0, "video", width=640, height=360),
        Stream(1, "audio", codec="aac", sample_rate=22050, channel_layout="mono", channels=1)])
    assert any(i.code == "low_sample_rate" for i in qu.audio_findings(low))
    ok = MediaInfo(path="x.mp4", size_bytes=10, sha256="", streams=[
        Stream(0, "video", width=1920, height=1080, dar="16:9", fps=30.0),
        Stream(1, "audio", codec="aac", sample_rate=48000, channel_layout="stereo", channels=2)])
    assert qu.audio_findings(ok) == []
    assert qu.video_findings(ok) == []


def test_quality_review_refuses_protected_media(tmp_path, clip):
    from kartik import quality as qu
    from kartik.errors import KartikError

    data = bytearray(clip.read_bytes())
    i = data.find(b"moov") + 4
    data[i:i] = (12).to_bytes(4, "big") + b"sinf" + b"\x00" * 4
    p = tmp_path / "protected2.mp4"
    p.write_bytes(bytes(data))
    with pytest.raises(KartikError, match="DRM|encrypted"):
        qu.review(p, analyze_audio=False, measure_lufs=False)
