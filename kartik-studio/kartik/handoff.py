"""Feature G - export and upload hand-off.

The tool never publishes.  It renders a final local file, writes a manifest that
records exactly what was done (watermark, audio chain, captions, rights review,
original checksums), and then hands the file to the user: a share/open command,
an ``adb push`` hint for a device, or Android ``ACTION_SEND`` sample code.

Confirmation is explicit and recorded: publishing is only ever marked as
"user confirmed" when the operator passes the attestation flags, and a rights
review with findings must be acknowledged separately.
"""

from __future__ import annotations

import json
import platform
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import __version__
from . import audio as au
from . import ffmpeg as ff
from . import probe as pr
from . import quality as qu
from . import rights as ri
from . import watermark as wm
from .errors import KartikError, MediaError, PolicyViolation
from .captions import CaptionTrack, write as write_captions
from .policy import (
    ATTESTATION_HELP,
    DISCLAIMER_UNOFFICIAL,
    require_attestation,
)
from .workspace import ensure_space, fmt_bytes, sha256_file, stamp, unique_output

MANIFEST_NAME = "KARTIK-MANIFEST.json"


@dataclass
class StepResult:
    name: str
    status: str  # done | skipped | failed
    detail: dict = field(default_factory=dict)
    error: str = ""

    def as_dict(self) -> dict:
        return {"step": self.name, "status": self.status, "detail": self.detail, "error": self.error}


@dataclass
class ExportJob:
    """Order of operations for one export.  Each stage is optional."""

    source: str | Path
    out_dir: str | Path
    profile: au.AudioProfile | None = None
    spec: wm.WatermarkSpec | None = None
    captions: CaptionTrack | None = None
    burn_captions: bool = False
    do_quality: bool = True
    rights_library: str | Path | None = None
    attested: bool = False
    cancel=None
    on_progress: Callable[[str, float], None] | None = None
    results: list[StepResult] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def _step(self, name: str, frac: float) -> None:
        if self.on_progress:
            self.on_progress(name, frac)

    def run(self) -> dict:
        """Run the pipeline and write the manifest.

        Intermediate renders are written to ``<out_dir>/.kartik-work`` and are
        removed when the job ends, so the deliverable carries one clear name.
        """
        try:
            return self._run()
        finally:
            work = Path(self.out_dir).expanduser() / ".kartik-work"
            if work.is_dir():
                shutil.rmtree(work, ignore_errors=True)

    def _run(self) -> dict:
        src = Path(self.source).expanduser().resolve()
        if not src.is_file():
            raise MediaError(f"input not found: {src}")
        require_attestation(self.attested, what="produce an edited export of this media")
        out_dir = Path(self.out_dir).expanduser()
        out_dir.mkdir(parents=True, exist_ok=True)
        original = stamp(src, hash_file=True)
        ensure_space(out_dir, src.stat().st_size * 3)

        # Intermediate renders live in a work directory so the deliverable in
        # out_dir carries one clear name instead of a chain of stage suffixes
        # ("source.kartik.audio.kartik.watermarked.mp4").
        work = out_dir / ".kartik-work"
        work.mkdir(parents=True, exist_ok=True)
        current = src
        chain_note: list[str] = []

        # 1. quality/content review of the *input*
        if self.do_quality:
            self._step("quality review", 0.05)
            try:
                rep = qu.review(current, analyze_audio=False, measure_lufs=False)
                self.results.append(StepResult("quality-input", "done", {"verdict": rep.verdict(),
                                                                        "issues": [i.as_dict() for i in rep.issues],
                                                                        "scenes": rep.scenes[:60],
                                                                        "black_intervals": rep.black_intervals}))
            except MediaError as exc:
                self.results.append(StepResult("quality-input", "failed", error=str(exc)))

        # 2. audio enhancement
        if self.profile is not None and not self.profile.keep_original_audio:
            self._step("audio", 0.15)
            try:
                res = au.enhance(current, out_dir=work, profile=self.profile, attested=True, cancel=self.cancel)
                self.results.append(StepResult("audio", "done", res))
                current = Path(res["output"])
                chain_note.append("audio processed (copy)")
                self.warnings.extend(res.get("warnings", []) or [])
                self.warnings.extend((res.get("comparison") or {}).get("warnings", []) or [])
            except MediaError as exc:
                self.results.append(StepResult("audio", "failed", error=str(exc)))
                self.warnings.append(f"audio stage failed, continuing without it: {exc}")
        else:
            self.results.append(StepResult("audio", "skipped", {"reason": "original audio kept"}))

        # 3. watermark
        if self.spec is not None:
            self._step("watermark", 0.55)
            try:
                res = wm.apply(current, out_dir=work, spec=self.spec, attested=True, cancel=self.cancel,
                               on_progress=lambda f: self._step("watermark", 0.55 + 0.25 * f))
                self.results.append(StepResult("watermark", "done", res))
                current = Path(res["output"])
                chain_note.append(f"watermark '{self.spec.text}' at {self.spec.placement}")
            except MediaError as exc:
                self.results.append(StepResult("watermark", "failed", error=str(exc)))
                self.warnings.append(f"watermark stage failed: {exc}")
        else:
            self.results.append(StepResult("watermark", "skipped", {"reason": "no --watermark requested"}))

        # 4. captions: always written as sidecar, burn-in optional
        caption_files: list[str] = []
        if self.captions is not None:
            self._step("captions", 0.82)
            srt = unique_output(src, out_dir=out_dir, transform="kartik", suffix=".captions", ext=".srt")
            vtt = srt.with_suffix(".vtt")
            write_captions(self.captions, srt, fmt="srt")
            write_captions(self.captions, vtt, fmt="vtt")
            caption_files = [str(srt), str(vtt)]
            self.results.append(StepResult("captions", "done", {
                "sidecars": caption_files,
                "review": __import__("kartik.captions", fromlist=["review_track"]).review_track(
                    self.captions, video_duration=pr.probe(current, check_integrity=False).duration),
            }))
            if self.burn_captions:
                try:
                    res = wm_ff_burn(self.captions, current, out_dir=work, attested=True)
                    self.results.append(StepResult("captions-burn", "done", res))
                    current = Path(res["output"])
                    chain_note.append("captions burned in")
                except MediaError as exc:
                    self.results.append(StepResult("captions-burn", "failed", error=str(exc)))
        else:
            self.results.append(StepResult("captions", "skipped", {"reason": "no caption track supplied"}))

        # 5. quality review of the *output* + integrity of the original
        self._step("finalise", 0.92)
        after = stamp(src, hash_file=True)
        if after.sha256 != original.sha256 or after.size_bytes != original.size_bytes:
            raise MediaError(f"SAFETY VIOLATION: original was modified during export: {src}")
        # Move the finished render into out_dir under one clean name and drop
        # the intermediate work files.
        if current.parent != out_dir:
            final = unique_output(src, out_dir=out_dir, transform="kartik", suffix=".export", ext=current.suffix.lower() or ".mp4")
            shutil.copy2(current, final)
            current = final
        out_info = pr.probe(current)
        rights_report = None
        if self.rights_library:
            self._step("rights review", 0.95)
            try:
                rights_report = ri.review(current, self.rights_library, on_progress=lambda n, f: self._step(f"rights:{n}", f))
            except KartikError as exc:
                # A failed review must never lose the export: it is reported as a
                # warning and the manifest records that the review did not happen.
                self.warnings.append(f"rights review unavailable: {exc}")
            except Exception as exc:  # noqa: BLE001 - defensive: an unexpected
                # error in an optional stage must not discard the rendered file.
                self.warnings.append(f"rights review failed unexpectedly: {exc!r}")

        manifest = {
            "schema": "kartik.manifest/1",
            "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "project": {"name": "Kartik Studio", "version": __version__, "unofficial": True, "notice": DISCLAIMER_UNOFFICIAL},
            "tool_versions": ff.tool_versions().as_dict(),
            "source": {**original.as_dict(), "sha256": original.sha256},
            "source_verified_unchanged": True,
            "final_output": {
                "path": str(current),
                "bytes": current.stat().st_size,
                "sha256": sha256_file(current),
                "media": out_info.as_dict(),
            },
            "pipeline": chain_note,
            "watermark": {"requested": self.spec is not None,
                          "text": self.spec.text if self.spec else "",
                          "placement": self.spec.placement if self.spec else "",
                          "opacity": self.spec.opacity if self.spec else None},
            "audio": {"requested": self.profile is not None,
                      "profile": self.profile.as_dict() if self.profile else None},
            "captions": {"supplied": self.captions is not None, "sidecars": caption_files,
                         "burned_in": self.burn_captions and any(r.name == "captions-burn" and r.status == "done" for r in self.results),
                         "requires_human_review": self.captions is not None},
            "rights_review": {"performed": bool(rights_report), "status": (rights_report or {}).get("status", "not-performed"),
                              "findings": (rights_report or {}).get("findings", []),
                              "disclaimer": (rights_report or {}).get("disclaimer", ri.DISCLAIMER)},
            "steps": [r.as_dict() for r in self.results],
            "warnings": self.warnings,
            "publish_confirmed": False,
            "attestation": {"i_own_or_am_authorized": self.attested, "help": ATTESTATION_HELP},
            "network": {"used": False, "note": "no uploads, no telemetry, no downloads performed"},
        }
        if rights_report:
            ri.write_report(rights_report, out_dir, name=f"{current.stem}.rights-review")
        mp = out_dir / MANIFEST_NAME
        mp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        manifest["manifest_path"] = str(mp)
        self._step("done", 1.0)
        return manifest


def wm_ff_burn(track: CaptionTrack, video: Path, *, out_dir: Path, attested: bool) -> dict:
    """Thin wrapper so the burn-in import stays local to the export module."""
    from .captions import burn_in

    return burn_in(video, track, out_dir=out_dir, attested=attested)


def confirm_for_publish(
    manifest_path: str | Path,
    *,
    attested: bool,
    acknowledge_rights: bool = False,
    captions_reviewed: bool = False,
    reviewer: str = "",
) -> dict:
    """Record an explicit human confirmation.  Still publishes nothing."""
    mp = Path(manifest_path).expanduser()
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    require_attestation(attested, what="mark this export as ready to publish")
    findings = ((manifest.get("rights_review") or {}).get("findings") or [])
    if findings and not acknowledge_rights:
        raise PolicyViolation(
            f"the rights review reported {len(findings)} similarity indication(s). Read them, resolve the "
            "segment(s), then re-run with --acknowledge-rights-warnings. Kartik Studio will not let an "
            "unacknowledged alert slide into a publish step."
        )
    if manifest.get("captions", {}).get("supplied") and not captions_reviewed:
        raise PolicyViolation(
            "captions were machine-generated or auto-timed; pass --captions-reviewed only after a person "
            "has read them (accuracy, punctuation, speaker labels)."
        )
    if manifest.get("source", {}).get("sha256"):
        src = Path(manifest["source"]["path"])
        if src.is_file() and sha256_file(src) != manifest["source"]["sha256"]:
            raise MediaError("the original media changed after the export was produced; re-run the export")

    manifest["publish_confirmed"] = True
    manifest["publish_confirmation"] = {
        "confirmed_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "by": reviewer or "unnamed-operator",
        "rights_warnings_acknowledged": acknowledge_rights,
        "captions_reviewed": captions_reviewed,
        "meaning": "The operator confirmed this file may be published. Kartik Studio performed no upload.",
    }
    mp.write_text(json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    return manifest


def handoff_instructions(manifest: dict) -> dict:
    """How to get the finished file to the platform - all of it manual."""
    out = Path(manifest["final_output"]["path"])
    cmds = []
    system = platform.system()
    if system == "Linux":
        cmds.append({"purpose": "reveal in the file manager / default player", "command": f"xdg-open {shlex.quote(str(out.parent))}"})
        cmds.append({"purpose": "copy to a connected Android device (Downloads)", "command": f"adb push {shlex.quote(str(out))} /sdcard/Download/"})
    elif system == "Darwin":
        cmds.append({"purpose": "reveal in Finder", "command": f"open -R {shlex.quote(str(out))}"})
    else:
        cmds.append({"purpose": "reveal in Explorer", "command": f'explorer /select,"{out}"'})
    cmds.append({
        "purpose": "Android share sheet (app-side, ACTION_SEND) - sample only, not executed here",
        "code": (
            "val i = Intent(Intent.ACTION_SEND).apply {\n"
            "    type = \"video/*\"\n"
            "    putExtra(Intent.EXTRA_STREAM, uri)  // FileProvider content URI\n"
            "    addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)\n"
            "}\nstartActivity(Intent.createChooser(i, \"Share\"))"
        ),
    })
    return {
        "file": str(out),
        "sha256": manifest["final_output"]["sha256"],
        "commands": cmds,
        "note": "Upload yourself, from the account that owns the channel. This project performs no upload "
                "and implements no private YouTube endpoints.",
    }


def open_locally(manifest: dict, *, dry_run: bool = True) -> dict:
    """Optionally reveal the finished file.  Never runs by default."""
    plan = handoff_instructions(manifest)
    if dry_run:
        return {"executed": False, "planned": plan["commands"], "reason": "dry_run=True (default)"}
    reveal = next((c["command"] for c in plan["commands"] if platform.system() in ("Linux", "Darwin")), None)
    if not reveal:
        return {"executed": False, "reason": "no reveal command for this platform"}
    subprocess.Popen(reveal.split(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return {"executed": True, "command": reveal}


def load_manifest(path: str | Path) -> dict:
    return json.loads(Path(path).expanduser().read_text(encoding="utf-8"))


def manifest_summary(manifest: dict) -> list[str]:
    src, out = manifest["source"], manifest["final_output"]
    lines = [
        f"input      : {Path(src['path']).name} ({fmt_bytes(src['size_bytes'])}) sha256={str(src['sha256'])[:12]}…",
        f"original   : verified unchanged ({'yes' if manifest['source_verified_unchanged'] else 'NO - BUG'})",
        f"output     : {Path(out['path']).name} ({fmt_bytes(out['bytes'])}) sha256={out['sha256'][:12]}…",
        f"pipeline   : {', '.join(manifest['pipeline']) or 'none (plain copy)'}",
        f"watermark  : {manifest['watermark']['text'] if manifest['watermark']['requested'] else 'off'}",
        f"audio      : {'processed' if manifest['audio']['requested'] else 'original kept'}",
        f"captions   : {'supplied, needs human review' if manifest['captions']['supplied'] else 'none'}",
        f"rights     : {manifest['rights_review']['status']}",
        f"publish    : {'CONFIRMED by operator' if manifest['publish_confirmed'] else 'not confirmed - nothing was uploaded'}",
        f"network    : {manifest['network']['note']}",
    ]
    for w in manifest.get("warnings", [])[:12]:
        lines.append(f"warning    : {w}")
    for s in manifest.get("steps", []):
        if s["status"] == "failed":
            lines.append(f"failed step: {s['step']}: {s['error'][:160]}")
    return lines
