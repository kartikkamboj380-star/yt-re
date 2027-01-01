"""Container probing + structural integrity (pure Python, no ffprobe needed)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from kartik import probe as pr
from kartik.errors import MediaError


def test_probe_reads_streams(clip):
    info = pr.probe(clip)
    assert info.video is not None and info.audio is not None
    assert (info.video.width, info.video.height) == (640, 360)
    assert info.video.codec == "h264"
    assert info.audio.codec == "aac"
    assert info.audio.sample_rate == 48000
    assert pytest.approx(info.duration, abs=0.2) == 6.0
    assert info.aspect() == "16:9"
    assert info.container in ("mov", "mp4", "matroska")
    assert info.bit_rate_kbps > 0
    assert "file" in "\n".join(pr.summary_lines(info))


def test_probe_video_only(quiet_clip):
    info = pr.probe(quiet_clip)
    assert info.audio is None
    assert any("NONE TRACK" in line for line in pr.summary_lines(info))


def test_probe_missing_file(tmp_path):
    with pytest.raises(MediaError):
        pr.probe(tmp_path / "ghost.mp4")


def test_probe_rejects_url_like_input():
    from kartik.errors import PolicyViolation

    with pytest.raises(PolicyViolation):
        pr.probe("https://www.youtube.com/watch?v=aaaaaaaaaaa")


def test_integrity_ok_on_real_file(clip):
    info = pr.probe(clip)
    assert info.integrity is not None
    assert info.integrity.ok, info.integrity.findings
    assert info.integrity.faststart is False  # fixture was written without +faststart
    assert "moov" in info.integrity.boxes and "mdat" in info.integrity.boxes


def test_truncated_file_is_detected(tmp_path, clip):
    cut = tmp_path / "broken.mp4"
    data = clip.read_bytes()
    cut.write_bytes(data[: int(len(data) * 0.45)])
    check = pr.check_container(cut)
    assert not check.ok
    codes = {f["code"] for f in check.findings}
    assert "truncated" in codes or "missing_moov" in codes or "missing_mdat" in codes, check.findings


def test_missing_moov_detected(tmp_path, clip):
    """Strip the moov box by rebuilding a header-only file."""
    fake = tmp_path / "no-moov.mp4"
    data = clip.read_bytes()
    idx = data.find(b"ftyp")
    assert idx == 4
    size = int.from_bytes(data[idx - 4:idx], "big")
    fake.write_bytes(data[: size - 4 + 8])  # ftyp box only
    check = pr.check_container(fake)
    assert not check.ok
    assert any(f["code"] in ("missing_moov", "structure") for f in check.findings), check.findings


def test_faststart_flag(tmp_path, clip, ffmpeg_exe):
    import subprocess

    out = tmp_path / "fast.mp4"
    subprocess.run([ffmpeg_exe, "-hide_banner", "-y", "-i", str(clip), "-c", "copy",
                    "-movflags", "+faststart", str(out)], check=True, capture_output=True)
    check = pr.check_container(out)
    assert check.faststart is True


def test_encrypted_container_is_flagged(tmp_path, clip):
    """Inject a Common-Encryption 'sinf' marker to prove we refuse protected media."""
    data = bytearray(clip.read_bytes())
    i = data.find(b"moov") + 4  # inside moov: add a sinf box (4cc 'sinf', len 8)
    box = (12).to_bytes(4, "big") + b"sinf" + b"\x00" * 4
    data[i:i] = bytes(box)
    p = tmp_path / "protected.mp4"
    p.write_bytes(bytes(data))
    check = pr.check_container(p)
    assert check.protected is True
    assert any(f["code"] == "protected_media" and f["severity"] == "critical" for f in check.findings)
    assert "DRM" in " ".join(f["message"] for f in check.findings)


def test_count_frames(clip):
    res = pr.count_frames(clip)
    assert res["frames"] >= 140  # ~6 s at 25 fps
    assert 24 <= res["measured_fps"] <= 26


def test_extract_pcm_is_bounded(clip):
    samples = pr.extract_pcm(clip, sample_rate=16000, limit_seconds=2.0)
    assert samples.dtype.str == "<f4"
    assert samples.size == pytest.approx(32000, rel=0.05)
    big = pr.extract_pcm(clip, sample_rate=16000, limit_seconds=600.0)
    assert big.size <= 600 * 16000 + 16000


def test_extract_pcm_no_audio(quiet_clip):
    with pytest.raises(MediaError):
        pr.extract_pcm(quiet_clip)


def test_matroska_probe(tmp_path, clip, ffmpeg_exe):
    import subprocess

    out = tmp_path / "clip.mkv"
    subprocess.run([ffmpeg_exe, "-hide_banner", "-y", "-i", str(clip), "-c", "copy", str(out)],
                   check=True, capture_output=True)
    info = pr.probe(out)
    assert info.duration > 0 and info.video.width == 640
    assert info.integrity.format == "matroska/webm"
    assert info.integrity.ok
    assert info.integrity.declared_end > 0


def test_truncated_matroska(tmp_path, clip, ffmpeg_exe):
    import subprocess

    out = tmp_path / "cut.mkv"
    subprocess.run([ffmpeg_exe, "-hide_banner", "-y", "-i", str(clip), "-c", "copy", str(out)],
                   check=True, capture_output=True)
    data = out.read_bytes()
    out.write_bytes(data[: int(len(data) * 0.4)])
    check = pr.check_container(out)
    assert not check.ok or any(f["code"] in ("truncated", "ebml") for f in check.findings)
