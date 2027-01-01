"""End-to-end CLI behaviour: exit codes, JSON output, policy gates.

Every test runs the real command line against real media through the bundled
ffmpeg, so these are integration tests, not mocks.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from kartik import cli


def run(*argv: str) -> int:
    return cli.main(list(argv))


def run_json(*argv: str) -> dict:
    out = subprocess.run(
        [sys.executable, "-m", "kartik", "--json", *argv],
        capture_output=True, text=True, timeout=600,
    )
    assert out.returncode == 0, out.stderr[-2000:]
    return json.loads(out.stdout)


def test_info_reports_tools_and_policy(capsys):
    assert run("info") == 0
    out = capsys.readouterr().out
    assert "ffmpeg" in out and "python" in out
    assert "policy" in out
    assert "originals are never overwritten" in out


def test_info_json_is_machine_readable():
    payload = run_json("info")
    assert payload["capabilities"]["muxer:chromaprint"] in (True, False)
    assert payload["ffmpeg"]["ffmpeg"]
    assert any(b["name"] == "faster-whisper" for b in payload["asr"])


def test_presets_lists_every_family():
    payload = run_json("presets")
    assert "bottom-right" in [p["placement"] for p in payload["placements"]]
    assert payload["default_text"] == "@kartikkamboj"
    assert payload["caption_budget"]["hi"] > 0
    assert payload["loudness_target"] == -14.0
    assert "player-ui" in payload["safe_areas"]


def test_inspect_prints_media_facts(clip, capsys):
    assert run("inspect", str(clip)) == 0
    out = capsys.readouterr().out
    assert "640x360" in out and "16:9" in out
    assert "06.000" in out or "00:00:06" in out


def test_inspect_json_includes_integrity(clip):
    payload = run_json("inspect", str(clip))
    media = payload["media"]
    assert media["video"]["width"] == 640
    assert media["integrity"]["ok"] is True
    assert "mp4" in media["integrity"]["format"]


def test_quality_writes_a_report(clip, tmp_path):
    out_json = tmp_path / "q.json"
    assert run("quality", str(clip), "--out-json", str(out_json)) == 0
    data = json.loads(out_json.read_text(encoding="utf-8"))
    assert data["media"]["video"]["width"] == 640
    assert "issues" in data


def test_quality_json_mode(clip):
    payload = run_json("quality", str(clip))
    assert payload["path"].endswith("talk.mp4")
    assert "limitations" in payload


def test_watermark_requires_attestation(clip, tmp_path, capsys):
    code = run("watermark", str(clip), "--out-dir", str(tmp_path))
    assert code == 3
    err = capsys.readouterr().err
    assert "attestation" in err.lower() or "ownership" in err.lower()


def test_watermark_preview_renders_a_png(clip, tmp_path):
    png = tmp_path / "preview.png"
    assert run("watermark", str(clip), "--preview", str(png)) == 0
    assert png.is_file()
    from PIL import Image

    with Image.open(png) as im:
        assert im.size == (640, 360)


def test_watermark_apply_writes_a_new_file(clip, tmp_path):
    before = Path(clip).read_bytes()
    assert run("watermark", str(clip), "--out-dir", str(tmp_path), "--i-own-or-am-authorized") == 0
    outs = list(tmp_path.glob("*.watermarked.mp4"))
    assert len(outs) == 1
    assert Path(clip).read_bytes() == before


def test_watermark_plan_prints_geometry(clip, capsys):
    assert run("watermark", str(clip), "--plan") == 0
    out = capsys.readouterr().out
    assert "x" in out and "y" in out and "frame_w" in out


def test_enhance_audit_renders_nothing(clip, tmp_path, capsys):
    before = sorted(p.name for p in tmp_path.iterdir())
    assert run("enhance", str(clip), "--audit", "--out-dir", str(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "stages" in out
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_enhance_creates_an_enhanced_copy(clip, tmp_path):
    before = Path(clip).read_bytes()
    assert run("enhance", str(clip), "--out-dir", str(tmp_path), "--i-own-or-am-authorized") == 0
    outs = list(tmp_path.glob("*.kartik.audio.mp4"))
    assert len(outs) == 1
    assert Path(clip).read_bytes() == before


def test_captions_review_reports_issues(messy_srt, capsys):
    assert run("captions", "review", str(messy_srt)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["requires_human_review"] is True
    assert payload["issues"]


def test_captions_convert_changes_format(tmp_path, hindi_srt):
    out = tmp_path / "out.vtt"
    assert run("captions", "convert", str(hindi_srt), "--output", str(out), "--format", "vtt") == 0
    assert out.read_text(encoding="utf-8").startswith("WEBVTT")


def test_captions_burn_requires_attestation(clip, hindi_srt, tmp_path):
    code = run("captions", "burn", str(clip), "--input", str(hindi_srt), "--out-dir", str(tmp_path))
    assert code == 3


def test_captions_burn_writes_a_copy(clip, hindi_srt, tmp_path):
    assert run("captions", "burn", str(clip), "--input", str(hindi_srt),
               "--out-dir", str(tmp_path), "--i-own-or-am-authorized") == 0
    outs = list(tmp_path.glob("*.kartik.subbed.mp4"))
    assert outs


def test_captions_list_languages():
    payload = run_json("captions", "list-languages", "x")
    assert payload["preferred"] == ["hi", "en"]


def test_captions_transcribe_is_blocked_without_a_backend(clip, tmp_path, monkeypatch):
    monkeypatch.delenv("KARTIK_TEST_STUB", raising=False)
    code = run("captions", "transcribe", str(clip), "--output", str(tmp_path / "o.srt"))
    assert code == 3


def test_rights_index_prints_the_library(library):
    payload = run_json("rights", "index", "--library", str(library))
    assert payload["stats"]["references"] >= 1


def test_rights_review_writes_a_report(clip, library, tmp_path):
    code = run("rights", "review", "--file", str(clip), "--library", str(library), "--out-dir", str(tmp_path))
    assert code == 0
    reports = list(tmp_path.glob("*.rights-review.json"))
    assert reports
    data = json.loads(reports[0].read_text(encoding="utf-8"))
    assert data["advisory_only"] is True
    assert "content id" in data["disclaimer"].lower()


def test_rights_review_refuses_a_url(capsys):
    code = run("rights", "review", "--file", "https://www.youtube.com/watch?v=aaaaaaaaaaa",
               "--library", ".")
    assert code == 3


def test_save_copies_the_file(clip, tmp_path):
    payload = run_json("save", str(clip), str(tmp_path / "dc"))
    assert Path(payload["destination"]).is_file()
    assert payload["verified_against_source"] is True


def test_save_refuses_a_url(tmp_path):
    code = run("save", "https://www.youtube.com/watch?v=aaaaaaaaaaa", str(tmp_path))
    assert code == 3


def test_export_writes_manifest_and_refuses_upload(clip, tmp_path):
    code = run("export", str(clip), "--out-dir", str(tmp_path))
    assert code == 3
    assert not list(tmp_path.glob("KARTIK-MANIFEST.json"))


def test_export_with_attestation_produces_a_manifest(clip, tmp_path):
    assert run("export", str(clip), "--out-dir", str(tmp_path),
               "--watermark", "--audio", "--i-own-or-am-authorized") == 0
    manifests = list(tmp_path.glob("KARTIK-MANIFEST.json"))
    assert len(manifests) == 1
    data = json.loads(manifests[0].read_text(encoding="utf-8"))
    assert data["publish_confirmed"] is False
    assert data["network"]["used"] is False


def test_confirm_requires_the_attestation(tmp_path, clip):
    run("export", str(clip), "--out-dir", str(tmp_path), "--i-own-or-am-authorized")
    mp = tmp_path / "KARTIK-MANIFEST.json"
    assert run("confirm", str(mp)) == 3
    assert run("confirm", str(mp), "--i-own-or-am-authorized") == 0
    data = json.loads(mp.read_text(encoding="utf-8"))
    assert data["publish_confirmed"] is True


def test_manifest_and_handoff_commands(tmp_path, clip):
    run("export", str(clip), "--out-dir", str(tmp_path), "--i-own-or-am-authorized")
    mp = tmp_path / "KARTIK-MANIFEST.json"
    assert run("manifest", str(mp)) == 0
    assert run("handoff", str(mp), "--dry-run") == 0


def test_unknown_command_is_a_usage_error():
    with pytest.raises(SystemExit) as exc:
        run("not-a-command")
    assert exc.value.code == 2


def test_help_mentions_the_unofficial_notice(capsys):
    with pytest.raises(SystemExit):
        run("--help")
    out = capsys.readouterr().out
    assert "unofficial" in out.lower()
    assert "youtube" in out.lower()
