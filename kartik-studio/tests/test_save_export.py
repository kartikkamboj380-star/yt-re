"""Feature B (save) and Feature G (export/hand-off)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kartik import captions as cp
from kartik import handoff as ho
from kartik import save as sv
from kartik import watermark as wm
from kartik.audio import AudioProfile
from kartik.errors import PolicyViolation, StorageError
from kartik.workspace import sha256_file


# --------------------------------------------------------------------------
# save
# --------------------------------------------------------------------------

def test_save_copies_local_file_and_verifies(tmp_path, clip):
    dest = tmp_path / "sdcard" / "Download"
    before = sha256_file(clip)
    res = sv.save(clip, dest)
    out = Path(res["destination"])
    assert out.is_file()
    assert res["verified_against_source"] is True
    assert res["sha256"] == before
    assert sha256_file(clip) == before, "source must be untouched"
    assert res["original_unchanged"] is True
    assert out != clip
    for key in ("file_name", "format", "resolution", "size", "free_space_after"):
        assert res[key]


def test_save_reports_the_media_facts_the_user_needs(tmp_path, clip):
    res = sv.save(clip, tmp_path / "out", name="my-video.mp4")
    assert res["file_name"] == "my-video.mp4"
    assert res["resolution"] == "640x360"
    assert res["aspect"] == "16:9"
    assert 5.5 < res["duration_seconds"] < 6.5


def test_save_refuses_urls(tmp_path, clip):
    with pytest.raises(PolicyViolation):
        sv.save("https://www.youtube.com/watch?v=aaaaaaaaaaa", tmp_path)
    with pytest.raises(PolicyViolation):
        sv.save("http://example.com/x.mp4", tmp_path)


def test_save_never_overwrites_by_default(tmp_path, clip):
    dest = tmp_path / "d"
    first = sv.save(clip, dest, name="same.mp4")["destination"]
    second = sv.save(clip, dest, name="same.mp4")["destination"]
    assert first != second
    assert Path(first).is_file() and Path(second).is_file()


def test_save_reports_insufficient_space(tmp_path, clip):
    """The shared space guard refuses an impossible render before it starts."""
    from kartik.workspace import ensure_space

    with pytest.raises(StorageError) as exc:
        ensure_space(tmp_path, 10**15)
    assert "free space" in str(exc.value).lower()


def test_saved_file_plays_back_identically(tmp_path, clip):
    res = sv.save(clip, tmp_path / "d2")
    from kartik import probe as pr

    a, b = pr.probe(clip), pr.probe(res["destination"])
    assert a.duration == pytest.approx(b.duration, abs=0.01)
    assert a.video.width == b.video.width


def test_offline_policy_text_is_present(tmp_path, clip):
    res = sv.save(clip, tmp_path / "d3")
    assert "premium" in res["policy"].lower()
    assert "no stream extraction" in res["policy"].lower()


def test_import_offline_copy_reports_protection(tmp_path, clip):
    res = sv.import_offline_copy(clip)
    assert res["protected"] is False and res["readable"] is True


# --------------------------------------------------------------------------
# export pipeline
# --------------------------------------------------------------------------

def test_export_runs_full_pipeline_and_writes_manifest(tmp_path, clip):
    before = sha256_file(clip)
    job = ho.ExportJob(
        source=clip,
        out_dir=tmp_path,
        profile=AudioProfile(intensity=0.5),
        spec=wm.WatermarkSpec(text="@kartikkamboj", placement="bottom-right", size=0.2),
        captions=cp.CaptionTrack([cp.Cue(0.5, 2.5, "नमस्ते दोस्तों"), cp.Cue(2.6, 5.5, "Welcome back")], language="hi"),
        do_quality=True,
        attested=True,
        on_progress=None,
    )
    manifest = job.run()
    mp = Path(manifest["manifest_path"])
    assert mp.is_file()
    loaded = json.loads(mp.read_text(encoding="utf-8"))
    assert loaded == manifest | {"manifest_path": str(mp)} or loaded["schema"] == "kartik.manifest/1"

    out = Path(manifest["final_output"]["path"])
    assert out.is_file() and out != clip
    assert manifest["source_verified_unchanged"] is True
    assert sha256_file(clip) == before, "the original must be bit-identical after export"
    assert manifest["publish_confirmed"] is False
    assert manifest["network"]["used"] is False
    assert manifest["watermark"]["requested"] is True
    assert manifest["captions"]["requires_human_review"] is True
    steps = {s["step"]: s["status"] for s in manifest["steps"]}
    assert steps.get("audio") == "done" and steps.get("watermark") == "done"
    assert steps.get("captions") == "done"
    assert manifest["final_output"]["sha256"] == sha256_file(out)


def test_export_requires_attestation(tmp_path, clip):
    with pytest.raises(PolicyViolation):
        ho.ExportJob(source=clip, out_dir=tmp_path, attested=False).run()


def test_export_without_optional_stages(tmp_path, clip):
    manifest = ho.ExportJob(source=clip, out_dir=tmp_path, attested=True, do_quality=False).run()
    assert manifest["watermark"]["requested"] is False
    assert manifest["audio"]["requested"] is False
    steps = {s["step"]: s["status"] for s in manifest["steps"]}
    assert steps["audio"] == "skipped" and steps["watermark"] == "skipped"
    assert Path(manifest["final_output"]["path"]).is_file()


def test_sidecar_captions_are_written_in_two_formats(tmp_path, clip):
    track = cp.CaptionTrack([cp.Cue(0.2, 2.0, "Hello"), cp.Cue(2.2, 4.0, "world")])
    manifest = ho.ExportJob(source=clip, out_dir=tmp_path, captions=track, attested=True, do_quality=False).run()
    side = manifest["captions"]["sidecars"]
    assert len(side) == 2
    assert Path(side[0]).read_text(encoding="utf-8").count("-->") == 2
    assert Path(side[1]).read_text(encoding="utf-8").startswith("WEBVTT")


def test_confirm_gate_blocks_without_acknowledgement(tmp_path, clip):
    manifest = ho.ExportJob(source=clip, out_dir=tmp_path, attested=True, do_quality=False).run()
    mp = Path(manifest["manifest_path"])
    with pytest.raises(PolicyViolation):
        ho.confirm_for_publish(mp, attested=False)
    updated = ho.confirm_for_publish(mp, attested=True)
    assert updated["publish_confirmed"] is True
    assert updated["publish_confirmation"]["meaning"].endswith("performed no upload.")
    assert updated["network"]["used"] is False


def test_confirm_gate_requires_caption_review(tmp_path, clip):
    track = cp.CaptionTrack([cp.Cue(0.2, 2.0, "Hello")])
    manifest = ho.ExportJob(source=clip, out_dir=tmp_path, captions=track, attested=True, do_quality=False).run()
    mp = Path(manifest["manifest_path"])
    with pytest.raises(PolicyViolation) as exc:
        ho.confirm_for_publish(mp, attested=True)
    assert "captions" in str(exc.value)
    ok = ho.confirm_for_publish(mp, attested=True, captions_reviewed=True)
    assert ok["publish_confirmation"]["captions_reviewed"] is True


def test_rights_findings_must_be_acknowledged(tmp_path, song):
    lib = tmp_path / "lib"
    lib.mkdir()
    Path(lib / "master.m4a").write_bytes(song.read_bytes())
    manifest = ho.ExportJob(source=song, out_dir=tmp_path / "out", attested=True,
                           do_quality=False, rights_library=lib).run()
    assert manifest["rights_review"]["status"] in ("matches-found", "inconclusive")
    mp = Path(manifest["manifest_path"])
    if manifest["rights_review"]["findings"]:
        with pytest.raises(PolicyViolation) as exc:
            ho.confirm_for_publish(mp, attested=True)
        assert "similarity" in str(exc.value)
        ok = ho.confirm_for_publish(mp, attested=True, acknowledge_rights=True)
        assert ok["publish_confirmation"]["rights_warnings_acknowledged"] is True


def test_handoff_is_manual_only(tmp_path, clip):
    manifest = ho.ExportJob(source=clip, out_dir=tmp_path, attested=True, do_quality=False).run()
    plan = ho.handoff_instructions(manifest)
    text = json.dumps(plan)
    assert "adb push" in text or "xdg-open" in text or "open -R" in text
    assert "ACTION_SEND" in text
    assert "performs no upload" in text
    assert manifest["final_output"]["path"] in text


def test_open_locally_is_dry_run_by_default(tmp_path, clip):
    manifest = ho.ExportJob(source=clip, out_dir=tmp_path, attested=True, do_quality=False).run()
    res = ho.open_locally(manifest)
    assert res["executed"] is False and "dry_run" in res["reason"]


def test_manifest_summary_is_readable(tmp_path, clip):
    manifest = ho.ExportJob(source=clip, out_dir=tmp_path, attested=True, do_quality=False).run()
    lines = ho.manifest_summary(manifest)
    joined = "\n".join(lines)
    assert "original   : verified unchanged" in joined
    assert "publish    : not confirmed" in joined
    assert "network" in joined


def test_manifest_records_tool_versions(tmp_path, clip):
    manifest = ho.ExportJob(source=clip, out_dir=tmp_path, attested=True, do_quality=False).run()
    assert manifest["tool_versions"]["ffmpeg"]
    assert manifest["project"]["unofficial"] is True
    assert "not affiliated" in manifest["project"]["notice"].lower()


def test_cancellation_leaves_original_intact(tmp_path, clip):
    import threading

    ev = threading.Event()
    ev.set()
    before = sha256_file(clip)
    from kartik.errors import CancellationRequested

    with pytest.raises(CancellationRequested):
        wm.apply(clip, out_dir=tmp_path, spec=wm.WatermarkSpec(), attested=True, cancel=ev)
    assert sha256_file(clip) == before
