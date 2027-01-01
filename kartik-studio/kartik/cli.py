"""``kartik`` command line interface.

Every long-running command supports ``--json`` (machine-readable report) and
prints progress to stderr.  Nothing here contacts a network service, and every
mutating command needs ``--i-own-or-am-authorized``.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from pathlib import Path

from . import __project__, __unofficial_notice__, __version__
from . import asr as asr_mod
from . import audio as au
from . import captions as cp
from . import copyright as cr
from . import ffmpeg as ff
from . import handoff as ho
from . import policy
from . import probe as pr
from . import quality as qu
from . import rights as ri
from . import save as sv
from . import watermark as wm
from . import watermark_remove as wrm
from .errors import KartikError, describe
from .workspace import fmt_bytes, free_bytes

ATTEST = dict(dest="attested", action="store_true", help="I own this media or am authorised to edit it")


def _progress(label: str):
    state = {"last": -1.0}

    def cb(frac: float) -> None:
        pct = int(max(0.0, min(1.0, frac)) * 100)
        if pct != state["last"]:
            state["last"] = pct
            sys.stderr.write(f"\r  {label}: {pct:3d}% ")
            sys.stderr.flush()

    return cb


def _progress_step(label: str):
    def cb(name: str, frac: float) -> None:
        sys.stderr.write(f"\r  {label} [{name}]: {int(frac * 100):3d}% ")
        sys.stderr.flush()

    return cb


def _emit(payload: dict, args) -> None:
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True, default=str))
    else:
        for line in payload.get("_lines", []):
            print(line)


# ---------------------------------------------------------------------------
# commands
# ---------------------------------------------------------------------------

def cmd_info(args) -> int:
    caps = ff.capabilities()
    try:
        versions = ff.tool_versions()
    except KartikError as exc:
        print(f"ffmpeg: {describe(exc)}")
        return 1
    def _group(kind: str) -> tuple[str, str]:
        have = [k.split(":", 1)[1] for k, v in sorted(caps.items()) if k.startswith(kind + ":") and v]
        lack = [k.split(":", 1)[1] for k, v in sorted(caps.items()) if k.startswith(kind + ":") and not v]
        return ", ".join(have), ", ".join(lack)

    f_have, f_lack = _group("filter")
    e_have, e_lack = _group("encoder")
    m_have, m_lack = _group("muxer")
    lines = [
        f"{__project__} {__version__}",
        __unofficial_notice__,
        f"ffmpeg        : {versions.ffmpeg} ({versions.path})",
        f"python        : {sys.version.split()[0]}",
        f"cache dir     : {Path.home() / '.cache' / 'kartik-studio'}",
        f"free space    : {fmt_bytes(free_bytes(Path.home()))}",
        f"filters       : {f_have}",
        f"missing       : {f_lack or 'none'}",
        f"encoders      : {e_have}",
        f"missing       : {e_lack or 'none'}",
        f"muxers        : {m_have}",
        f"missing       : {m_lack or 'none'}",
        "ASR backends  :",
    ]
    for b in asr_mod.available_backends():
        lines.append(f"  - {b.name} [{b.kind}] available={b.available} :: {b.detail}")
        if not b.available:
            lines.append(f"    setup: {b.setup_hint}")
    lines += [
        "policy        :",
        "  - originals are never overwritten or deleted",
        "  - watermark/audio editing requires an ownership attestation",
        "  - no DRM bypass, no stream extraction, no detection evasion",
        "  - rights review is advisory only and uses only locally supplied references",
        "  - overlay marks are only removed from explicitly named regions of media you own",
        "  - muting or replacing music does not make footage lawful, and no report says it does",
        "  - no uploads, no telemetry, no credentials, no network calls",
    ]
    args._lines = lines
    _emit({"_lines": lines, "ffmpeg": versions.as_dict(), "capabilities": caps, "asr": [b.as_dict() for b in asr_mod.available_backends()]}, args)
    return 0


def cmd_inspect(args) -> int:
    info = pr.probe(args.file)
    lines = pr.summary_lines(info)
    if args.frames:
        lines.append("frames        : " + json.dumps(pr.count_frames(args.file, decode=args.deep, duration_hint=info.duration)))
    args._lines = lines
    _emit({"_lines": lines, "media": info.as_dict()}, args)
    return 0


def cmd_quality(args) -> int:
    rep = qu.review(
        args.file,
        deep=args.deep,
        scene_threshold=args.scene_threshold,
        analyze_audio=not args.skip_audio,
        measure_lufs=not args.skip_loudness,
        max_analysis_seconds=args.max_analysis_seconds,
        on_progress=None if args.json else _progress_step("quality"),
    )
    if not args.json:
        sys.stderr.write("\n")
        for line in rep.summary_lines():
            print(line)
        if args.out_json:
            Path(args.out_json).write_text(json.dumps(rep.as_dict(), indent=2, ensure_ascii=False, default=str), encoding="utf-8")
            print(f"report written: {args.out_json}")
        return 0
    print(json.dumps(rep.as_dict(), indent=2, ensure_ascii=False, sort_keys=True, default=str))
    return 0


def cmd_watermark(args) -> int:
    spec = wm.WatermarkSpec(
        text=args.text,
        placement=args.placement,
        size=args.size,
        opacity=args.opacity,
        margin=args.margin,
        safe_area=args.safe_area,
        plate=not args.no_plate,
        font_size_ratio=args.font_ratio,
    ).validated()
    if args.preview:
        out = Path(args.preview)
        res = wm.preview_frame(args.file, out, spec=spec, at=args.at, font_path=args.font, cache_dir=args.cache_dir)
        print("preview written: " + str(out))
        print("geometry: " + json.dumps(res["geometry"], sort_keys=True))
        return 0
    if args.plan:
        print(json.dumps(wm.plan(args.file, spec=spec, font_path=args.font, cache_dir=args.cache_dir), indent=2, sort_keys=True, default=str))
        return 0
    res = wm.apply(
        args.file,
        out_dir=args.out_dir,
        spec=spec,
        attested=args.attested,
        font_path=args.font,
        crf=args.crf,
        preset=args.preset,
        on_progress=None if args.json else _progress("watermark"),
    )
    if not args.json:
        sys.stderr.write("\n")
        g = res["geometry"]
        print(f"output   : {res['output']} ({fmt_bytes(res['output_bytes'])})")
        print(f"badge    : {res['badge']['width']}x{res['badge']['height']} px at ({g['x']},{g['y']}) in {g['frame_w']}x{g['frame_h']}")
        print(f"safe rect: {g['safe_rect']} ({spec.safe_area})")
        print(f"original : {res['original']['path']} unchanged (sha256 {res['original']['sha256'][:12]}…)")
        print(f"label    : {res['label']}")
        for n in g["notes"]:
            print(f"note     : {n}")
        print(f"font     : {res['badge']['font_note']}")
        return 0
    print(json.dumps(res, indent=2, ensure_ascii=False, sort_keys=True, default=str))
    return 0


def cmd_enhance(args) -> int:
    profile = au.AudioProfile(
        intensity=args.intensity,
        denoise=not args.no_denoise,
        method=args.method,
        hum=args.hum,
        deess=not args.no_deess,
        eq=args.eq,
        compression=not args.no_compress,
        repair_clipping=args.repair_clipping,
        limit=not args.no_limit,
        loudness_target=args.loudness_target,
        true_peak=args.true_peak,
        speech_focus=args.speech_focus,
        keep_original_audio=args.keep_original_audio,
    ).validated()
    if args.audit:
        hum = None
        if profile.hum == "auto":
            samples = pr.extract_pcm(args.file, sample_rate=16000, limit_seconds=60.0)
            hum_verdict = au.detect_hum(samples, 16000)
            print(json.dumps(hum_verdict, indent=2, sort_keys=True))
            det = hum_verdict.get("detected")
            hum = float(str(det).replace("Hz", "")) if det else None
        chain = au.build_chain(profile, hum_hz=hum, loudnorm_measured=None)
        print(json.dumps({"stages": chain.stages, "warnings": chain.warnings}, indent=2, sort_keys=True))
        return 0
    if args.preview_ab:
        res = au.preview_ab(args.file, args.out_dir or ".", profile=profile, start=args.at, seconds=args.preview_ab, attested=True)
        print(f"before: {res['before']}\nafter : {res['after']}")
        for w in res["warnings"]:
            print(f"note  : {w}")
        return 0
    res = au.enhance(
        args.file,
        out_dir=args.out_dir,
        profile=profile,
        attested=args.attested,
        on_progress=None if args.json else _progress("audio"),
    )
    if not args.json:
        sys.stderr.write("\n")
        print(f"output : {res['output']} ({fmt_bytes(res['output_bytes'])})")
        print(f"hum    : {res['hum_detection']}")
        print("stages : " + ", ".join(s["stage"] for s in res["chain"]))
        b, a = res["metrics_before"], res["metrics_after"]
        print(f"levels : peak {b.get('peak_dbfs')} -> {a.get('peak_dbfs')} dBFS | "
              f"clip {b.get('clip_ratio', 0) * 100:.3f} -> {a.get('clip_ratio', 0) * 100:.3f} % | "
              f"noise floor {b.get('noise_floor_dbfs')} -> {a.get('noise_floor_dbfs')} dBFS")
        lb, la = res["loudness_source"], res["loudness_after"]
        print(f"LUFS   : source {lb.get('input_i')} -> output {la.get('input_i')} (target {profile.loudness_target}) | "
              f"TP {lb.get('input_tp')} -> {la.get('input_tp')}")
        mp = res.get("measurement_pass1") or {}
        if mp:
            print(f"         normaliser solved for {mp.get('input_i')} LUFS (post pre-chain)")
        print(f"speech : ratio {b.get('speech_ratio')} -> {a.get('speech_ratio')}")
        for w in res["warnings"]:
            print(f"note   : {w}")
        for w in res["comparison"]["warnings"]:
            print(f"check  : {w}")
        print("original: " + res["original"]["path"] + " unchanged")
        return 0
    print(json.dumps(res, indent=2, ensure_ascii=False, sort_keys=True, default=str))
    return 0


def cmd_captions(args) -> int:
    if args.action == "list-languages":
        print(json.dumps({"preferred": asr_mod.PREFERRED_LANGUAGES, "reading_budget": cp.CHARS_PER_SECOND}, indent=2))
        return 0
    if args.action == "transcribe":
        track, meta = asr_mod.transcribe(args.file, language=args.language, backend=args.backend, allow_network=False, consent=True)
        out = Path(args.output or (Path(args.file).stem + ".kartik.srt"))
        cp.write(track, out, fmt=args.format)
        print(json.dumps({"output": str(out), "backend": meta, "cues": len(track.cues)}, indent=2, ensure_ascii=False, sort_keys=True))
        return 0

    src = args.file if Path(args.file).suffix.lower() in (".srt", ".vtt", ".webvtt", ".json") else args.input
    if not src:
        print("error: --input <captions.srt|vtt|json> is required", file=sys.stderr)
        return 2
    track = cp.read(src, language=args.language)

    if args.action == "review":
        dur = None
        if args.file and Path(args.file).is_file():
            try:
                dur = pr.probe(args.file, check_integrity=False).duration
            except KartikError:
                dur = None
        report = cp.review_track(track, video_duration=dur)
        print(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True))
        return 0
    if args.action == "shift":
        track = cp.shift(track, args.seconds or 0.0)
    elif args.action == "scale":
        track = cp.scale(track, args.factor or 1.0)
    elif args.action == "split":
        track = cp.split_long(track, args.max_chars)
    elif args.action == "merge":
        track = cp.merge_short(track, max_gap=args.max_gap)
    elif args.action == "fix-overlaps":
        track = cp.fix_overlaps(track)
    elif args.action == "snap":
        speech = cp.speech_segments(args.file, noise_db=args.noise_db, min_gap=args.min_gap)
        track, info = cp.snap_to_speech(track, speech)
        print("snap: " + json.dumps(info, sort_keys=True))
    elif args.action == "convert":
        pass
    elif args.action == "burn":
        res = cp.burn_in(args.file, track, out_dir=args.out_dir, attested=args.attested)
        print(json.dumps(res, indent=2, ensure_ascii=False, sort_keys=True, default=str))
        return 0
    else:
        print(f"error: unknown captions action {args.action}", file=sys.stderr)
        return 2

    out = Path(args.output or (Path(src).stem + f".kartik.{args.format}"))
    cp.write(track, out, fmt=args.format)
    print(f"wrote {out} ({len(track.cues)} cues, language={track.language})")
    report = cp.review_track(track)
    print("issues: " + json.dumps(report["issues_by_code"], sort_keys=True))
    return 0


def cmd_rights(args) -> int:
    if args.action == "index":
        refs, stats = ri.load_library(args.library, windows=not args.no_windows, max_seconds=args.max_seconds)
        print(json.dumps({"stats": stats, "references": [r.as_dict() for r in refs]}, indent=2, ensure_ascii=False, sort_keys=True))
        return 0
    report = ri.review(
        args.file,
        args.library,
        window=args.window,
        step=args.step,
        max_seconds=args.max_seconds,
        visual=not args.no_visual,
        on_progress=None if args.json else _progress_step("rights"),
    )
    path = ri.write_report(report, args.out_dir or ".", name=f"{Path(args.file).stem}.rights-review")
    if args.json:
        report["report_path"] = str(path)
        print(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True))
        return 0
    sys.stderr.write("\n")
    for line in ri.summary_lines(report):
        print(line)
    print("\ncompliant next steps:")
    for i, opt in enumerate(report["remediation_options"], 1):
        print(f"  {i}. {opt}")
    print("\nnot offered by this tool:")
    for opt in report["prohibited_responses"]:
        print(f"  - {opt}")
    print(f"\nreport: {path}")
    return 0


def cmd_unmark(args) -> int:
    """Detect and remove an overlay mark from media the operator owns."""
    action = args.action
    regions = _parse_regions(args.region)

    if action == "detect":
        found = wrm.detect(
            args.file,
            samples=args.samples,
            segments=args.segments,
            on_progress=None if args.json else _progress_step("detect"),
        )
        payload = {
            "source": str(args.file),
            "candidates": [c.as_dict() for c in found],
            "found": len(found),
            "note": (
                "An empty list means 'nothing was found', never 'the video is clean'. "
                "Only remove a mark you are entitled to remove."
            ),
        }
        if args.json:
            print(json.dumps(payload, indent=2, sort_keys=True, default=str))
            return 0
        if not found:
            print("no overlay mark was detected")
            print(f"note     : {payload['note']}")
            return 0
        for c in found:
            r = c.region
            print(f"  {r.x},{r.y},{r.width},{r.height}  {c.kind:18s} "
                  f"confidence {c.confidence:.2f}  quality {c.quality}")
            for n in c.notes:
                print(f"      note: {n}")
        print(f"\n{payload['note']}")
        return 0

    if action == "preview":
        out = Path(args.out or (Path(args.file).stem + ".kartik.unmark-preview.png"))
        res = wrm.preview(
            args.file,
            out,
            regions=regions,
            method=args.method,
            at=args.at,
        )
        if args.json:
            print(json.dumps(res, indent=2, sort_keys=True, default=str))
            return 0
        print(f"preview : {res['preview']}")
        for c in res["plan"]["candidates"]:
            r = c["region"]
            print(f"region  : {r['x']},{r['y']},{r['width']},{r['height']}  "
                  f"method {res['plan']['method']}  quality {c['quality']}")
        print(f"layout  : {res['layout']}")
        print(f"note    : {res['note']}")
        return 0

    # action == "remove"
    res = wrm.remove(
        args.file,
        out_dir=args.out_dir,
        regions=regions,
        method=args.method,
        attested=args.attested,
        crf=args.crf,
        preset=args.preset,
        on_progress=None if args.json else _progress("unmark"),
    )
    if args.json:
        print(json.dumps(res, indent=2, sort_keys=True, default=str))
        return 0
    sys.stderr.write("\n")
    print(f"output   : {res['output']}")
    print(f"original : {res['source']} unchanged (sha256 {res['source_sha256'][:12]}…)")
    for c in res["candidates"]:
        r = c["region"]
        print(f"region   : {r['x']},{r['y']},{r['width']},{r['height']}  "
              f"method {res['method']}  quality {c['quality']}")
    v = res.get("verification", {})
    if v:
        print(f"check    : {json.dumps(v, sort_keys=True, default=str)}")
    for w in res.get("warnings", []):
        print(f"warning  : {w}")
    print(f"note     : {res['honesty']}")
    print(f"\n{policy.DISCLAIMER_UNOFFICIAL}")
    return 0


def _parse_regions(raw_regions) -> list:
    """Read ``--region x,y,width,height`` (optionally ``x,y,w,h@start-end``)."""
    regions = []
    for raw in raw_regions or []:
        text = str(raw)
        window = None
        if "@" in text:
            text, _, window = text.partition("@")
        try:
            reg = wrm.parse_region(text)
        except Exception as exc:  # noqa: BLE001 - the message is for the operator
            raise KartikError(f"could not read the region {raw!r}: {exc}") from exc
        if window:
            try:
                lo, _, hi = window.partition("-")
                reg.start = float(lo)
                reg.end = float(hi)
            except ValueError as exc:
                raise KartikError(f"could not read the time window in {raw!r}: {exc}") from exc
        regions.append(reg)
    return regions


def cmd_copyright(args) -> int:
    action = args.action

    if action == "looks":
        print(json.dumps({"looks": cr.describe_looks()}, indent=2, sort_keys=True))
        return 0

    if not getattr(args, "file", None):
        raise KartikError(f"the '{action}' action needs a media file")

    if action == "analyse":
        review = cr.analyse(
            args.file,
            library=args.library,
            dialogue_stream=args.dialogue_stream,
            music_stream=args.music_stream,
        )
        payload = review.as_dict()
        if args.out_json:
            Path(args.out_json).write_text(
                json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True), encoding="utf-8"
            )
        if args.json:
            print(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True, default=str))
            return 0
        print(f"source   : {review.source} ({review.duration:.2f}s)")
        if review.audio_streams:
            print("audio    :")
            for s in review.audio_streams:
                print(
                    f"  #{s.index} {s.codec} {s.channels}ch "
                    f"loudness {s.loudness} LUFS peak {s.peak} dBFS role {s.role}"
                )
        else:
            print("audio    : no audio streams")
        print(f"dialogue : {'found' if review.dialogue_present else 'NOT identified'}")
        print(f"music matches   : {len(review.music_matches)}")
        for m in review.music_matches:
            print(f"  {m.start:.2f}-{m.end:.2f}s  score {m.score:.3f}  {m.reference}")
        print(f"visual matches  : {len(review.visual_matches)}")
        for m in review.visual_matches:
            print(f"  {m.start:.2f}-{m.end:.2f}s  score {m.score:.3f}  {m.reference}")
        for n in review.notes:
            print(f"note     : {n}")
        for w in review.warnings:
            print(f"warning  : {w}")
        print(f"\n{cr.LEGAL_DISCLAIMER}")
        if review.has_visual_flags:
            print(f"\n{cr.VISUAL_DISCLAIMER}")
        return 0

    if action == "mute":
        spans = _parse_segments(args)
        report = cr.mute_segments(
            args.file,
            spans,
            out_dir=args.out_dir,
            audio_stream=args.audio_stream,
            dialogue_stream=args.dialogue_stream,
            attested=args.attested,
            on_progress=None if args.json else _progress("mute"),
        )
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True, default=str))
            return 0
        sys.stderr.write("\n")
        print(f"output  : {report['output']}")
        print(f"muted   : {report['muted_segments']} ({report['muted_seconds']}s)")
        print(f"original: unchanged")
        v = report["verification"]
        print(f"check   : resolution {v['preserved']['resolution_detail']} | "
              f"duration {v['preserved']['duration_detail']} | audio {v['preserved']['audio_detail']}")
        print(f"\n{cr.LEGAL_DISCLAIMER}")
        return 0

    if action == "replace":
        report = cr.replace_music(
            args.file,
            args.with_music,
            out_dir=args.out_dir,
            segments=_parse_segments(args) or None,
            music_stream=args.audio_stream,
            dialogue_stream=args.dialogue_stream,
            mix_db=args.mix_db,
            attested=args.attested,
            on_progress=None if args.json else _progress("replace"),
        )
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True, default=str))
            return 0
        sys.stderr.write("\n")
        print(f"output  : {report['output']}")
        print(f"music   : {report['replacement']} (mixed at {report['music_mix_db']} dB)")
        v = report["verification"]
        print(f"check   : resolution {v['preserved']['resolution_detail']} | "
              f"duration {v['preserved']['duration_detail']} | audio {v['preserved']['audio_detail']}")
        print(f"\n{cr.LEGAL_DISCLAIMER}")
        return 0

    if action == "look":
        report = cr.apply_look(
            args.file,
            out_dir=args.out_dir,
            preset=args.preset,
            crf=args.crf,
            attested=args.attested,
            on_progress=None if args.json else _progress("look"),
        )
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True, default=str))
            return 0
        sys.stderr.write("\n")
        print(f"output  : {report['output']}")
        print(f"preset  : {report['preset']}  ({report['filter']})")
        v = report["verification"]
        print(f"check   : resolution {v['preserved']['resolution_detail']} | "
              f"duration {v['preserved']['duration_detail']} | audio {v['preserved']['audio_detail']}")
        print(f"note    : {report['note']}")
        return 0

    if action == "preview":
        out_path = args.out or (Path(args.file).stem + ".kartik.strip.png")
        report = cr.preview(
            args.file,
            out_path,
            segments=args.segments,
            replacement=args.with_music,
        )
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False, sort_keys=True, default=str))
            return 0
        print(f"preview : {report['preview']} ({report['frames']} frames at {report['times']})")
        print(f"note    : {report['note']}")
        return 0

    return 2


def _parse_segments(args) -> list[tuple[float, float]]:
    """Read the time ranges from ``--segment start:end`` and ``--start/--end``."""
    spans: list[tuple[float, float]] = []
    for raw in getattr(args, "segment", None) or []:
        text = str(raw).replace("-", ":") if ":" not in str(raw) else str(raw)
        if ":" not in text:
            raise KartikError(f"could not read the time range {raw!r}; use start:end, e.g. 12.5:18")
        start_s, _, end_s = text.partition(":")
        try:
            spans.append((float(start_s), float(end_s)))
        except ValueError as exc:
            raise KartikError(f"could not read the time range {raw!r}: {exc}") from exc
    start = getattr(args, "start", None)
    end = getattr(args, "end", None)
    if start is not None or end is not None:
        if start is None or end is None:
            raise KartikError("--start and --end must be given together")
        spans.append((float(start), float(end)))
    return spans


def cmd_save(args) -> int:
    res = sv.save(
        args.source,
        args.dest,
        name=args.name,
        on_progress=None if args.json else _progress("save"),
        overwrite=args.overwrite,
    )
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False, sort_keys=True))
        return 0
    sys.stderr.write("\n")
    for k in ("file_name", "format", "resolution", "aspect", "duration_seconds", "size", "destination", "sha256", "verified_against_source", "free_space_after"):
        print(f"{k:22}: {res[k]}")
    print(f"{'policy':22}: {res['policy']}")
    return 0


def cmd_export(args) -> int:
    profile = None
    if args.audio:
        profile = au.AudioProfile(intensity=args.intensity, eq=args.eq, hum=args.hum, speech_focus=args.speech_focus)
    spec = None
    if args.watermark:
        spec = wm.WatermarkSpec(
            text=args.watermark if args.watermark != "1" else wm.DEFAULT_TEXT,
            placement=args.placement,
            size=args.size,
            opacity=args.opacity,
            margin=args.margin,
            safe_area=args.safe_area,
        )
    track = None
    if args.captions:
        track = cp.read(args.captions, language=args.language)
    job = ho.ExportJob(
        source=args.file,
        out_dir=args.out_dir,
        profile=profile,
        spec=spec,
        captions=track,
        burn_captions=args.burn_captions,
        do_quality=not args.no_quality,
        rights_library=args.library,
        attested=args.attested,
        on_progress=None if args.json else _progress_step("export"),
    )
    manifest = job.run()
    if args.json:
        print(json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True))
        return 0
    sys.stderr.write("\n")
    for line in ho.manifest_summary(manifest):
        print(line)
    print("\nhand-off:")
    for line in json.dumps(ho.handoff_instructions(manifest), indent=2, ensure_ascii=False).splitlines():
        print("  " + line)
    return 0


def cmd_confirm(args) -> int:
    manifest = ho.confirm_for_publish(
        args.manifest,
        attested=args.attested,
        acknowledge_rights=args.acknowledge_rights_warnings,
        captions_reviewed=args.captions_reviewed,
        reviewer=args.reviewer,
    )
    print(json.dumps({"publish_confirmed": manifest["publish_confirmed"], "confirmation": manifest["publish_confirmation"],
                      "upload_performed": False}, indent=2, ensure_ascii=False, sort_keys=True))
    return 0


def cmd_manifest(args) -> int:
    manifest = ho.load_manifest(args.manifest)
    for line in ho.manifest_summary(manifest):
        print(line)
    return 0


def cmd_handoff(args) -> int:
    manifest = ho.load_manifest(args.manifest)
    plan = ho.handoff_instructions(manifest)
    print(json.dumps(plan, indent=2, ensure_ascii=False, sort_keys=True))
    if not args.dry_run:
        print(json.dumps(ho.open_locally(manifest, dry_run=False), indent=2))
    return 0


def cmd_presets(args) -> int:
    print(json.dumps({
        "placements": wm.describe_presets(),
        "safe_areas": wm.SAFE_AREAS,
        "default_text": wm.DEFAULT_TEXT,
        "audio_eq": au.describe_presets(),
        "caption_budget": cp.CHARS_PER_SECOND,
        "looks": cr.describe_looks(),
        "loudness_target": qu.LOUDNESS_TARGET_LKFS,
    }, indent=2, sort_keys=True))
    return 0


# ---------------------------------------------------------------------------
# parser
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="kartik", description=f"{__project__} {__version__} - {__unofficial_notice__}")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("info", help="tool versions, capabilities, policy")
    sp.set_defaults(func=cmd_info)

    sp = sub.add_parser("presets", help="list watermark/audio/caption presets")
    sp.set_defaults(func=cmd_presets)

    sp = sub.add_parser("inspect", help="container metadata + structural integrity")
    sp.add_argument("file")
    sp.add_argument("--frames", action="store_true", help="also count frames (fast, demux only)")
    sp.add_argument("--deep", action="store_true", help="count frames by decoding")
    sp.set_defaults(func=cmd_inspect)

    sp = sub.add_parser("quality", help="quality/content review (read-only)")
    sp.add_argument("file")
    sp.add_argument("--deep", action="store_true", help="decode-based frame counting")
    sp.add_argument("--scene-threshold", type=float, default=0.40)
    sp.add_argument("--max-analysis-seconds", type=float, default=600.0)
    sp.add_argument("--skip-audio", action="store_true")
    sp.add_argument("--skip-loudness", action="store_true")
    sp.add_argument("--out-json", help="write the full report to this path")
    sp.set_defaults(func=cmd_quality)

    sp = sub.add_parser("watermark", help="optional @kartikkamboj branding on a copy")
    sp.add_argument("file")
    sp.add_argument("--text", default=wm.DEFAULT_TEXT)
    sp.add_argument("--placement", default="bottom-right", choices=sorted(wm.PLACEMENTS))
    sp.add_argument("--size", type=float, default=0.16, help="badge width as fraction of frame width")
    sp.add_argument("--opacity", type=float, default=0.85)
    sp.add_argument("--margin", type=float, default=0.035, help="fraction of frame height")
    sp.add_argument("--safe-area", default="player-ui", choices=sorted(wm.SAFE_AREAS))
    sp.add_argument("--font-ratio", type=float, default=0.055)
    sp.add_argument("--no-plate", action="store_true", help="no translucent background")
    sp.add_argument("--font", help="explicit font file or family name")
    sp.add_argument("--out-dir", default=None)
    sp.add_argument("--cache-dir", default=None)
    sp.add_argument("--crf", type=int, default=20)
    sp.add_argument("--preset", default="medium")
    sp.add_argument("--at", type=float, default=None, help="timestamp for --preview")
    sp.add_argument("--preview", metavar="PNG", help="render one composited frame and exit")
    sp.add_argument("--plan", action="store_true", help="print geometry/badge plan without rendering")
    sp.add_argument("--i-own-or-am-authorized", **ATTEST)
    sp.set_defaults(func=cmd_watermark)

    sp = sub.add_parser("enhance", help="conservative audio enhancement on a copy")
    sp.add_argument("file")
    sp.add_argument("--intensity", type=float, default=0.5)
    sp.add_argument("--method", default="afftdn", choices=["afftdn", "anlmdn"])
    sp.add_argument("--hum", default="auto", choices=["auto", "50", "60", "off"])
    sp.add_argument("--eq", default="voice", choices=sorted(au.EQ_PRESETS))
    sp.add_argument("--loudness-target", type=float, default=qu.LOUDNESS_TARGET_LKFS)
    sp.add_argument("--true-peak", type=float, default=qu.TRUE_PEAK_CEILING_DBTP)
    sp.add_argument("--speech-focus", action="store_true", help="centre-weighted emphasis (not separation)")
    sp.add_argument("--repair-clipping", action="store_true")
    sp.add_argument("--no-denoise", action="store_true")
    sp.add_argument("--no-deess", action="store_true")
    sp.add_argument("--no-compress", action="store_true")
    sp.add_argument("--no-limit", action="store_true")
    sp.add_argument("--keep-original-audio", action="store_true")
    sp.add_argument("--out-dir", default=None)
    sp.add_argument("--audit", action="store_true", help="print hum detection + filter chain, render nothing")
    sp.add_argument("--preview-ab", type=float, default=0.0, metavar="SECONDS")
    sp.add_argument("--at", type=float, default=0.0)
    sp.add_argument("--i-own-or-am-authorized", **ATTEST)
    sp.set_defaults(func=cmd_enhance)

    sp = sub.add_parser("captions", help="edit/review/convert/burn captions, or transcribe")
    sp.add_argument("action", choices=["transcribe", "review", "convert", "shift", "scale", "split", "merge",
                                       "fix-overlaps", "snap", "burn", "list-languages"])
    sp.add_argument("file", help="video file (for transcribe/snap/burn/review timing) ")
    sp.add_argument("--input", help="caption file to operate on")
    sp.add_argument("--output", help="caption output path")
    sp.add_argument("--format", default="srt", choices=["srt", "vtt", "json", "txt"])
    sp.add_argument("--language", default=None)
    sp.add_argument("--backend", default=None)
    sp.add_argument("--seconds", type=float, default=0.0)
    sp.add_argument("--factor", type=float, default=1.0)
    sp.add_argument("--max-chars", type=int, default=cp.MAX_CHARS_PER_LINE * cp.MAX_LINES)
    sp.add_argument("--max-gap", type=float, default=0.24)
    sp.add_argument("--noise-db", type=float, default=-45.0)
    sp.add_argument("--min-gap", type=float, default=0.25)
    sp.add_argument("--out-dir", default=None)
    sp.add_argument("--i-own-or-am-authorized", **ATTEST)
    sp.set_defaults(func=cmd_captions)

    sp = sub.add_parser("rights", help="advisory similarity review against YOUR reference files")
    sp.add_argument("action", choices=["index", "review"])
    sp.add_argument("--file", default=None, help="candidate media for 'review'")
    sp.add_argument("--library", required=True, help="directory of lawfully held reference files")
    sp.add_argument("--window", type=float, default=12.0)
    sp.add_argument("--step", type=float, default=6.0)
    sp.add_argument("--max-seconds", type=float, default=600.0)
    sp.add_argument("--no-windows", action="store_true")
    sp.add_argument("--no-visual", action="store_true")
    sp.add_argument("--out-dir", default=None)
    sp.set_defaults(func=cmd_rights)

    sp = sub.add_parser("unmark", help="detect/remove an overlay mark from media you own")
    sp.add_argument("action", choices=["detect", "remove", "preview"])
    sp.add_argument("file", help="the local media file to work on")
    sp.add_argument("--region", action="append", default=[], metavar="X,Y,W,H",
                    help="the area to work on; may be repeated. "
                         "Add @START-END to limit it to a time window")
    sp.add_argument("--method", default="delogo", choices=sorted(wrm.METHODS))
    sp.add_argument("--samples", type=int, default=24, help="frames to sample per detection")
    sp.add_argument("--segments", type=int, default=4, help="how many segments to split the clip into")
    sp.add_argument("--at", type=float, default=None, help="timestamp for --preview")
    sp.add_argument("--out", default=None, help="where to write the preview PNG")
    sp.add_argument("--out-dir", default=None)
    sp.add_argument("--crf", type=int, default=20)
    sp.add_argument("--preset", default="medium")
    sp.add_argument("--i-own-or-am-authorized", **ATTEST)
    sp.set_defaults(func=cmd_unmark)

    sp = sub.add_parser("copyright", help="advisory copyright review, music mute/replace, look presets")
    sp.add_argument("action", choices=["analyse", "mute", "replace", "look", "preview", "looks"])
    sp.add_argument("file", nargs="?", help="the local media file to work on")
    sp.add_argument("--library", default=None, help="directory of lawfully held reference files")
    sp.add_argument("--out-json", default=None, help="write the analysis report to this path")
    sp.add_argument("--segment", action="append", default=[], metavar="START:END",
                    help="a time range to mute or replace; may be repeated")
    sp.add_argument("--start", type=float, default=None, help="start of a time range (with --end)")
    sp.add_argument("--end", type=float, default=None, help="end of a time range (with --start)")
    sp.add_argument("--with-music", default=None, help="the licensed replacement music file")
    sp.add_argument("--music-stream", type=int, default=None, help="index of the music stream")
    sp.add_argument("--dialogue-stream", type=int, default=None, help="index of the dialogue stream")
    sp.add_argument("--audio-stream", type=int, default=None, help="index of the audio stream to work on")
    sp.add_argument("--preset", default="natural", choices=sorted(cr.LOOK_PRESETS))
    sp.add_argument("--crf", type=int, default=20)
    sp.add_argument("--mix-db", type=float, default=cr.DIALOGUE_PRESERVE_DB,
                    help="how far under the voice the replacement music sits")
    sp.add_argument("--out-dir", default=None)
    sp.add_argument("--out", default=None, help="where to write the preview strip")
    sp.add_argument("--segments", type=int, default=4, help="how many stills the preview strip holds")
    sp.add_argument("--i-own-or-am-authorized", **ATTEST)
    sp.set_defaults(func=cmd_copyright)

    sp = sub.add_parser("save", help="save a local file to a destination (never a URL)")
    sp.add_argument("source")
    sp.add_argument("dest")
    sp.add_argument("--name", default=None)
    sp.add_argument("--overwrite", action="store_true")
    sp.set_defaults(func=cmd_save)

    sp = sub.add_parser("export", help="full pipeline -> file + manifest (no upload)")
    sp.add_argument("file")
    sp.add_argument("--out-dir", required=True)
    sp.add_argument("--watermark", nargs="?", const="1", default=None, metavar="TEXT")
    sp.add_argument("--placement", default="bottom-right", choices=sorted(wm.PLACEMENTS))
    sp.add_argument("--size", type=float, default=0.16)
    sp.add_argument("--opacity", type=float, default=0.85)
    sp.add_argument("--margin", type=float, default=0.035)
    sp.add_argument("--safe-area", default="player-ui", choices=sorted(wm.SAFE_AREAS))
    sp.add_argument("--audio", action="store_true")
    sp.add_argument("--intensity", type=float, default=0.5)
    sp.add_argument("--eq", default="voice", choices=sorted(au.EQ_PRESETS))
    sp.add_argument("--hum", default="auto", choices=["auto", "50", "60", "off"])
    sp.add_argument("--speech-focus", action="store_true")
    sp.add_argument("--captions", default=None)
    sp.add_argument("--language", default="en")
    sp.add_argument("--burn-captions", action="store_true")
    sp.add_argument("--library", default=None)
    sp.add_argument("--no-quality", action="store_true")
    sp.add_argument("--i-own-or-am-authorized", **ATTEST)
    sp.set_defaults(func=cmd_export)

    sp = sub.add_parser("confirm", help="record explicit human confirmation in a manifest")
    sp.add_argument("manifest")
    sp.add_argument("--acknowledge-rights-warnings", action="store_true")
    sp.add_argument("--captions-reviewed", action="store_true")
    sp.add_argument("--reviewer", default="")
    sp.add_argument("--i-own-or-am-authorized", **ATTEST)
    sp.set_defaults(func=cmd_confirm)

    sp = sub.add_parser("manifest", help="print a manifest summary")
    sp.add_argument("manifest")
    sp.set_defaults(func=cmd_manifest)

    sp = sub.add_parser("handoff", help="show/​execute the local share hand-off")
    sp.add_argument("manifest")
    sp.add_argument("--dry-run", action="store_true", default=True)
    sp.add_argument("--reveal", dest="dry_run", action="store_false", help="actually open the folder")
    sp.set_defaults(func=cmd_handoff)
    return p


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except KartikError as exc:
        kind = type(exc).__name__
        print(f"{kind}: {exc}", file=sys.stderr)
        if kind in ("PolicyViolation", "BlockedError"):
            print(policy.DISCLAIMER_UNOFFICIAL, file=sys.stderr)
        return 3
    except KeyboardInterrupt:  # pragma: no cover
        print("interrupted; originals were not modified", file=sys.stderr)
        return 130
    except threading.BrokenBarrierError:  # pragma: no cover
        return 1
