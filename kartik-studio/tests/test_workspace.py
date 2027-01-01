"""Workspace guarantees: originals survive, names don't collide, space is checked."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from kartik import workspace as w
from kartik.errors import MediaError, StorageError


def test_stamp_and_verify_detect_modification(tmp_path, clip):
    copy = tmp_path / "subject.mp4"  # never mutate the shared session fixture
    copy.write_bytes(clip.read_bytes())
    ws = w.Workspace(tmp_path / "cache")
    original = ws.protect(copy)
    assert original.size_bytes == copy.stat().st_size
    assert len(original.sha256) == 64
    ws.verify()  # untouched -> fine

    with open(copy, "ab") as fh:
        fh.write(b"junk")
    with pytest.raises(MediaError):
        ws.verify()


def test_verify_detects_deleted_original(tmp_path, clip):
    copy = tmp_path / "doomed.mp4"
    copy.write_bytes(clip.read_bytes())
    ws = w.Workspace(tmp_path / "cache-del", keep_temp=True)
    ws.protect(copy)
    copy.unlink()
    with pytest.raises(MediaError, match="disappeared"):
        ws.verify()


def test_unique_output_never_overwrites(tmp_path, clip):
    first = w.unique_output(clip, out_dir=tmp_path, transform="kartik", suffix=".watermarked")
    first.write_bytes(b"x")
    second = w.unique_output(clip, out_dir=tmp_path, transform="kartik", suffix=".watermarked")
    assert first != second
    assert first.name == f"{clip.stem}.kartik.watermarked.mp4"
    assert second.name.endswith("-002.mp4")
    assert clip.name not in (first.name, second.name)


def test_output_name_is_marked_and_source_untouched(tmp_path, clip):
    before = clip.stat().st_mtime_ns
    out = w.unique_output(clip, out_dir=tmp_path, transform="kartik", ext=".mp4")
    out.write_bytes(b"rendered")
    assert clip.stat().st_mtime_ns == before
    assert "kartik" in out.name


def test_require_input_rejects_missing_empty_and_dirs(tmp_path):
    with pytest.raises(MediaError):
        w.require_input(tmp_path / "nope.mp4")
    with pytest.raises(MediaError):
        w.require_input(tmp_path)
    tiny = tmp_path / "tiny.mp4"
    tiny.write_bytes(b"")
    with pytest.raises(MediaError):
        w.require_input(tiny)
    tiny.write_bytes(b"ftypisom")  # 8 bytes: too small for a real container
    with pytest.raises(MediaError):
        w.require_input(tiny)


def test_ensure_space_reports_numbers(tmp_path):
    free = w.free_bytes(tmp_path)
    assert free > 0
    assert w.ensure_space(tmp_path, 1024) >= 1024
    with pytest.raises(StorageError) as exc:
        w.ensure_space(tmp_path, free * 10)
    assert "not enough free space" in str(exc.value)
    assert "MB" in str(exc.value) or "GB" in str(exc.value)


def test_fmt_bytes():
    assert w.fmt_bytes(512) == "512 B"
    assert w.fmt_bytes(2048).startswith("2.0 KB")
    assert w.fmt_bytes(3 * 1024**3).startswith("3.0 GB")


def test_copy_streamed_verifies_and_cleans_on_cancel(tmp_path, clip):
    done = {"frac": 0.0}
    res = w.copy_streamed(clip, tmp_path / "copy.mp4", on_progress=lambda f: done.__setitem__("frac", f))
    assert res["verified"] and res["sha256"] == res["source_sha256"]
    assert done["frac"] == pytest.approx(1.0)
    assert clip.read_bytes()  # original still readable

    class Cancel:
        def is_set(self):
            return True

    with pytest.raises(MediaError):
        w.copy_streamed(clip, tmp_path / "cancel.mp4", chunk=1024, cancel=Cancel())
    assert not (tmp_path / "cancel.mp4").exists()  # partial output removed


def test_workspace_removes_temp_files(tmp_path, clip):
    root = tmp_path / "cache"
    with w.Workspace(root) as ws:
        ws.protect(clip)
        tmp = ws.temp("stage.wav")
        tmp.write_bytes(b"audio")
        assert tmp.exists()
        session = ws.session
    assert not session.exists()


def test_workspace_keeps_temp_when_asked(tmp_path, clip):
    ws = w.Workspace(tmp_path / "cache2", keep_temp=True)
    tmp = ws.temp("keep.wav")
    tmp.write_bytes(b"x")
    ws.close()
    assert tmp.exists()


def test_safe_stem_sanitises_crazy_names():
    assert w._safe_stem("normal name") == "normal name"
    assert w._safe_stem("") == "media"
    for raw in ("../../etc/passwd", "a;b|c&d", "tab\nname", "emoji\U0001f4a5"):
        cleaned = w._safe_stem(raw)
        assert "/" not in cleaned and "\\" not in cleaned and "\n" not in cleaned
        assert ";" not in cleaned and "|" not in cleaned and "&" not in cleaned
        assert cleaned
    assert len(w._safe_stem("x" * 200)) <= 80
