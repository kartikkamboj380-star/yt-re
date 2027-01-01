"""Feature C: advisory rights review.

The suite proves the *honesty* properties: no network, user-supplied references
only, uncertainty stated, and no evasion offered.  Self-matching is used as the
positive control because it is the one case that is guaranteed reproducible
offline.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from kartik import rights as ri
from kartik.errors import BlockedError


def test_chromaprint_available_and_decodable(song):
    fp = ri.chromaprint(song)
    assert fp and len(fp) > 16
    ints = ri.decode_fingerprint(fp)
    assert len(ints) > 10
    assert all(0 <= v < 2**32 for v in ints)


def test_similarity_of_identical_audio_is_perfect(song):
    fp = ri.chromaprint(song)
    sim = ri.similarity(fp, fp)
    assert sim["score"] == pytest.approx(1.0)
    assert sim["offset"] == 0


def test_similarity_of_unrelated_audio_is_low(song, clip):
    sim = ri.similarity(ri.chromaprint(song), ri.chromaprint(clip))
    assert sim["score"] < 0.5, sim


def test_fingerprint_windows_are_bounded(clip):
    windows, stats = ri.fingerprint_windows(clip, window=6.0, step=6.0, max_seconds=12.0)
    assert windows, stats
    assert all(w[0] < w[1] for w in windows)
    assert stats["covered_seconds"] <= 12.0 + 1e-6
    assert not stats["truncated_analysis"]


def test_window_cap_marks_the_result_inconclusive(tmp_path, clip, song):
    lib = tmp_path / "lib"
    lib.mkdir()
    shutil.copy(song, lib / song.name)
    report = ri.review(clip, lib, window=4.0, step=4.0, max_seconds=2.0, visual=False)
    # analysis truncated -> must not claim "no indications"
    assert report["status"] == "inconclusive", report["statistics"]
    assert "NOT clearance" in json.dumps(report)


def test_library_index_reads_licence_sidecars(library):
    refs, stats = ri.load_library(library, windows=True, max_seconds=20.0)
    assert stats["references"] >= 1
    ref = refs[0]
    assert ref.owner == "Fixture Records" and ref.licence == "CC0"
    assert ref.fingerprint and ref.windows


def test_empty_library_is_inconclusive_not_clear(tmp_path, clip):
    empty = tmp_path / "nothing"
    empty.mkdir()
    report = ri.review(clip, empty, visual=False)
    assert report["status"] == "inconclusive"
    assert report["finding_count"] == 0
    assert "Nothing was compared" in report["note"]


def test_missing_library_directory_is_blocked(tmp_path, clip):
    with pytest.raises(BlockedError):
        ri.review(clip, tmp_path / "does-not-exist")


def test_self_match_is_detected_as_aFinding(tmp_path, song):
    """Positive control: the candidate IS the reference material."""
    lib = tmp_path / "lib"
    lib.mkdir()
    shutil.copy(song, lib / "master.m4a")
    (lib / "master.m4a.rights.json").write_text(
        json.dumps({"owner": "Me", "licence": "self"}), encoding="utf-8")
    report = ri.review(song, lib, window=6.0, step=6.0, max_seconds=20.0, visual=False)
    assert report["status"] == "matches-found", report
    f = report["findings"][0]
    assert f["match_type"] == "audio-similarity"
    assert f["score"] >= 0.62
    assert f["candidate_time_range"][1] > f["candidate_time_range"][0]
    assert f["reference_metadata"]["owner"] == "Me"
    assert "acoustic content" in f["explanation_of_uncertainty"]
    assert "not a legal conclusion" in f["explanation_of_uncertainty"]


def test_unrelated_candidate_reports_no_indications(tmp_path, clip, song):
    lib = tmp_path / "lib"
    lib.mkdir()
    shutil.copy(song, lib / "other-song.m4a")
    report = ri.review(clip, lib, window=6.0, step=6.0, max_seconds=20.0, visual=False)
    assert report["status"] == "no-indications", report["findings"]
    # ...and it still refuses to promise anything
    assert report["prediction_of_youtube_outcome"] is None
    assert report["advisory_only"] is True


def test_report_contains_disclaimer_and_compliant_remediation(tmp_path, song):
    lib = tmp_path / "lib"
    lib.mkdir()
    shutil.copy(song, lib / "master.m4a")
    report = ri.review(song, lib, window=6.0, step=6.0, max_seconds=14.0, visual=False)
    d = report["disclaimer"].lower()
    assert "advisory" in d and "content id" in d and "cannot predict" in d
    joined = " ".join(report["remediation_options"]).lower()
    assert "permission" in joined and "licence" in joined or "license" in joined
    assert "mute or remove" in joined
    for line in report["prohibited_responses"]:
        low = line.lower()
        assert "do not" in low
    banned = " ".join(report["remediation_options"] + report["prohibited_responses"]).lower()
    for evasion in ("speed it up", "pitch shift to avoid", "mirror the video", "add noise to break"):
        assert evasion not in banned


def test_visual_hash_behaviour(tmp_path):
    from PIL import Image
    import numpy as np

    a = tmp_path / "a.png"
    b = tmp_path / "b.png"
    c = tmp_path / "c.png"
    rng = np.random.default_rng(3)
    base = (rng.random((320, 180)) * 120 + 40).astype("uint8")
    Image.fromarray(base, "L").convert("RGB").save(a)
    Image.fromarray(base, "L").convert("RGB").resize((160, 90)).resize((320, 180)).save(b)
    Image.fromarray((255 - base), "L").convert("RGB").save(c)
    ha, hb, hc = ri.visual_hash(a), ri.visual_hash(b), ri.visual_hash(c)
    assert ri.visual_similarity(ha, hb) <= ri.VISUAL_HAMMING_LIMIT, "a scaled copy must still match"
    assert ri.visual_similarity(ha, hc) > ri.VISUAL_HAMMING_LIMIT, "an inverted image must not match"


def test_review_refuses_remote_candidates(tmp_path, song):
    with pytest.raises(Exception) as exc:
        ri.review("https://www.youtube.com/watch?v=aaaaaaaaaaa", tmp_path)
    assert "local file" in str(exc.value) or "does not download" in str(exc.value)


def test_report_is_written_as_json(tmp_path, clip, library):
    report = ri.review(clip, library, window=6.0, step=6.0, max_seconds=8.0, visual=False)
    p = ri.write_report(report, tmp_path)
    assert p.is_file()
    loaded = json.loads(p.read_text(encoding="utf-8"))
    assert loaded["kind"] == "rights-review"
    assert "status" in loaded and "findings" in loaded
    lines = ri.summary_lines(report)
    assert any("RIGHTS REVIEW" in l.upper() for l in lines)


def test_network_is_never_touched(tmp_path, clip, library, monkeypatch):
    """Any socket use would be a policy violation - assert it cannot happen."""
    import socket

    def boom(*a, **k):
        raise AssertionError("network access attempted during rights review")

    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket, "create_connection", boom)
    ri.review(clip, library, window=6.0, step=6.0, max_seconds=6.0, visual=False)
