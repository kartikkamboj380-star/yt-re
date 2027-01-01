"""Feature E (ASR): honest about what is and is not installed.

Kartik Studio must never invent a transcript, and never send audio anywhere.
"""

from __future__ import annotations

import pytest

from kartik import asr
from kartik.errors import BlockedError


def test_backend_list_is_reported_not_assumed():
    infos = asr.available_backends()
    assert {i.name for i in infos} >= {"faster-whisper", "whisper.cpp", "test-stub"}
    for i in infos:
        assert i.kind in ("local", "external")
        assert i.detail
        assert i.setup_hint or i.available


def test_consent_is_required(clip, monkeypatch):
    monkeypatch.setenv("KARTIK_TEST_STUB", "1")
    with pytest.raises(BlockedError) as exc:
        asr.transcribe(clip)
    assert "consent" in str(exc.value).lower()


def test_no_backend_gives_actionable_block(clip, monkeypatch):
    monkeypatch.delenv("KARTIK_ASR_MODEL_DIR", raising=False)
    monkeypatch.delenv("KARTIK_WHISPER_CPP", raising=False)
    monkeypatch.delenv("KARTIK_TEST_STUB", raising=False)
    with pytest.raises(BlockedError) as exc:
        asr.transcribe(clip, consent=True)
    msg = str(exc.value)
    assert "pip install faster-whisper" in msg or "KARTIK_WHISPER" in msg
    assert "will not download models" in msg
    # the block must not claim transcription happened
    assert "transcribed" not in msg.lower()


def test_remote_urls_are_refused_before_any_processing():
    with pytest.raises(Exception) as exc:
        asr.transcribe("https://www.youtube.com/watch?v=aaaaaaaaaaa")
    assert "local file" in str(exc.value) or "does not download" in str(exc.value)


def test_cloud_backend_is_not_implemented(clip, monkeypatch):
    monkeypatch.setenv("KARTIK_TEST_STUB", "1")
    with pytest.raises(BlockedError) as exc:
        asr.transcribe(clip, allow_network=True)
    assert "cloud" in str(exc.value).lower() or "external" in str(exc.value).lower()


def test_language_policy_is_explicit(clip, monkeypatch):
    monkeypatch.setenv("KARTIK_TEST_STUB", "1")
    with pytest.raises(BlockedError):
        asr.transcribe(clip, language="fr")  # unvalidated for this project
    assert asr.PREFERRED_LANGUAGES == ("hi", "en")


def test_stub_backend_produces_a_reviewable_track(clip, monkeypatch, tmp_path):
    monkeypatch.setenv("KARTIK_TEST_STUB", "1")
    track, meta = asr.transcribe(clip, language="en", work_dir=tmp_path, consent=True)
    assert meta["backend"] == "test-stub"
    assert meta["network_used"] is False
    assert meta["consent_recorded"] is True
    assert "no audio left this device" in meta["notice"]
    assert track.provenance == "synthetic-test-stub"
    assert len(track) >= 1
    assert all(c.end > c.start for c in track.cues)


def test_stub_is_only_active_when_explicitly_requested(monkeypatch):
    monkeypatch.delenv("KARTIK_TEST_STUB", raising=False)
    assert not asr.StubBackend().available()


def test_no_audio_video_is_reported(tmp_path, quiet_clip, monkeypatch):
    monkeypatch.setenv("KARTIK_TEST_STUB", "1")
    with pytest.raises(Exception) as exc:
        asr.transcribe(quiet_clip, work_dir=tmp_path)
    assert "no audio" in str(exc.value).lower()


def test_faster_whisper_reported_unavailable_detail(monkeypatch):
    monkeypatch.delenv("KARTIK_ASR_MODEL_DIR", raising=False)
    info = asr.FasterWhisperBackend().info()
    assert info.available is False
    assert "not installed" in info.detail or "no model directory" in info.detail
