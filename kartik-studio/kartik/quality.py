"""Feature F - video quality / content review.

Non-destructive inspection only: resolution, frame rate, aspect ratio,
duration, black frames, abrupt cuts, audio clipping/silence, loudness,
missing audio, and file integrity.  Corrections are *proposed* and must be
requested explicitly; scenes are never cut automatically, and nothing here may
be used to hide or transform content for detection evasion.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import ffmpeg as ff
from . import probe as pr
from .errors import MediaError
from .workspace import FileStamp, fmt_bytes, stamp

#: YouTube-adjacent quality thresholds used purely to *advise*; documented in README.
MIN_RECOMMENDED_HEIGHT = 480
MAX_RECOMMENDED_HEIGHT = 2160
LOUDNESS_TARGET_LKFS = -14.0
TRUE_PEAK_CEILING_DBTP = -1.5
CLIP_RATIO_WARN = 0.0005  # 0.05 % of samples at full scale
SILENCE_DB = -45.0


@dataclass
class Issue:
    code: str
    severity: str  # info | warning | error | critical
    message: str
    time_range: tuple[float, float] | None = None
    suggestion: str = ""
    automatic: bool = False  # always False: nothing here self-applies

    def as_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "time_range": list(self.time_range) if self.time_range else None,
            "suggestion": self.suggestion,
            "auto_applied": self.automatic,
        }


@dataclass
class QualityReport:
    path: str
    info: pr.MediaInfo | None = None
    audio_stats: dict = field(default_factory=dict)
    loudness: dict = field(default_factory=dict)
    black_intervals: list = field(default_factory=list)
    silent_intervals: list = field(default_factory=list)
    scenes: list = field(default_factory=list)
    frame_count: dict = field(default_factory=dict)
    issues: list[Issue] = field(default_factory=list)
    original: dict = field(default_factory=dict)
    limitations: list[str] = field(default_factory=list)

    def add(self, issue: Issue) -> None:
        self.issues.append(issue)

    def has(self, code: str) -> bool:
        return any(i.code == code for i in self.issues)

    def verdict(self) -> str:
        """The most severe severity present, or ``clean``."""
        order = ("critical", "error", "warning", "info")
        present = {i.severity for i in self.issues}
        for level in order:
            if level in present:
                return level
        return "clean"

    def summary_lines(self) -> list[str]:
        lines: list[str] = []
        if self.info:
            i = self.info
            lines.append(f"{Path(i.path).name}: {i.resolution()} ({i.aspect()}), {i.duration_text()}, "
                         f"{fmt_bytes(i.size_bytes)}, {i.bit_rate_kbps:.0f} kb/s")
            v = i.video
            if v:
                fps = v.fps or self.frame_count.get("measured_fps") or 0
                lines.append(f"video: {v.codec or '?'} @ {fps:g} fps"
                             + (f", frames={self.frame_count.get('frames')}" if self.frame_count.get("frames") else ""))
            a = i.audio
            lines.append("audio: " + (f"{a.codec} {a.sample_rate} Hz {a.channel_layout or ''}".strip() if a else "NONE"))
        if self.audio_stats:
            s = self.audio_stats
            lines.append(
                f"audio levels: peak {s.get('peak_dbfs', 0):.1f} dBFS, clipped {s.get('clip_ratio', 0) * 100:.3f} %, "
                f"noise floor {s.get('noise_floor_db', 0):.1f} dBFS, speech-like {s.get('speech_ratio', 0) * 100:.0f} %"
            )
        if self.loudness and self.loudness.get("available"):
            l = self.loudness
            lines.append(
                "loudness: input {} LUFS, LRA {} LU, true peak {} dBTP; "
                "linear-mode output would be {} LUFS (EBU R128 measurement, target {} LUFS)".format(
                    l.get("input_i", "?"), l.get("input_lra", "?"), l.get("input_tp", "?"),
                    l.get("output_i", "?"), l.get("target_loudness_i", LOUDNESS_TARGET_LKFS),
                )
            )
        if self.black_intervals:
            lines.append(f"black segments: {len(self.black_intervals)} (longest {max((b['duration'] for b in self.black_intervals), default=0):.2f} s)")
        if self.silent_intervals:
            lines.append(f"silent segments: {len(self.silent_intervals)}")
        if self.scenes:
            lines.append(f"detected cuts/scenes: {len(self.scenes)}")
        for issue in self.issues:
            rng = f" [{issue.time_range[0]:.2f}-{issue.time_range[1]:.2f}s]" if issue.time_range else ""
            lines.append(f"  {issue.severity.upper():8} {issue.code}{rng}: {issue.message}")
            if issue.suggestion:
                lines.append(f"           -> {issue.suggestion}")
        for note in self.limitations:
            lines.append(f"  note: {note}")
        lines.append(f"verdict: {self.verdict()}")
        return lines

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "verdict": self.verdict(),
            "media": self.info.as_dict() if self.info else None,
            "audio_stats": self.audio_stats,
            "loudness": self.loudness,
            "black_intervals": self.black_intervals,
            "silent_intervals": self.silent_intervals,
            "scenes": self.scenes,
            "frame_count": self.frame_count,
            "issues": [i.as_dict() for i in self.issues],
            "original": self.original,
            "limitations": self.limitations,
        }


# ---------------------------------------------------------------------------
# individual detectors
# ---------------------------------------------------------------------------

_BLACK_RE = re.compile(r"black_start:([\d.]+) black_end:([\d.]+) black_duration:([\d.]+)")
_SILENCE_RE = re.compile(r"silence_start:\s*(-?[\d.]+).*?silence_end:\s*(-?[\d.]+).*?silence_duration:\s*([\d.]+)", re.S)
_SCENE_RE = re.compile(r"pts_time:([\d.]+)\s*\n?\s*lavfi\.scene_score=([\d.]+)")


def detect_black_frames(path: Path, *, threshold: float = 0.98, min_dwell: float = 0.10, duration: float | None = None) -> list[dict]:
    if not ff.has_filter("blackdetect"):
        return []
    text = ff.run(["-i", str(path), "-vf", f"blackdetect=d={min_dwell}:pic_th={threshold}", "-an", "-f", "null", "-"], duration=duration)
    return [
        {"start": float(m.group(1)), "end": float(m.group(2)), "duration": float(m.group(3))}
        for m in _BLACK_RE.finditer(text)
    ]


def detect_silence(path: Path, *, noise_db: float = SILENCE_DB, min_duration: float = 1.0, duration: float | None = None) -> list[dict]:
    if not ff.has_filter("silencedetect"):
        return []
    text = ff.run(
        ["-i", str(path), "-af", f"silencedetect=noise={noise_db}dB:d={min_duration}", "-vn", "-f", "null", "-"],
        duration=duration,
    )
    out: list[dict] = []
    for m in _SILENCE_RE.finditer(text):
        start, end, dur = float(m.group(1)), float(m.group(2)), float(m.group(3))
        out.append({"start": max(0.0, start), "end": end, "duration": dur})
    return out


def detect_scenes(path: Path, *, threshold: float = 0.40, sample_fps: float = 0.0,
                  duration: float | None = None, temp_dir: str | Path | None = None) -> list[dict]:
    """Report cut timestamps.  Never trims: caller decides, after preview.

    The scene scores are emitted by ``metadata=print`` to a *file*: ffmpeg's own
    progress/log output shares stdout, so piping it to stdout loses the data.
    """
    if not ff.has_filter("select"):
        return []
    import os
    import tempfile

    fd, stats = tempfile.mkstemp(prefix="kartik-scenes-", suffix=".txt", dir=str(temp_dir) if temp_dir else None)
    os.close(fd)
    sel = f"select='gt(scene\\,{threshold})'"
    if sample_fps:
        sel = f"fps={sample_fps},{sel}"
    try:
        ff.run(
            ["-i", str(path), "-vf", f"{sel},metadata=print:file={stats}", "-an", "-f", "null", "-"],
            duration=duration,
        )
        text = Path(stats).read_text(encoding="utf-8", errors="replace")
    finally:
        Path(stats).unlink(missing_ok=True)
    scenes: list[dict] = []
    for m in _SCENE_RE.finditer(text):
        scenes.append({"time": round(float(m.group(1)), 3), "score": round(float(m.group(2)), 4)})
    return scenes


def measure_loudness(path: Path, *, target_i: float = LOUDNESS_TARGET_LKFS, duration: float | None = None) -> dict:
    """Single-pass EBU R128 measurement via ``loudnorm=print_format=json``."""
    if not ff.has_filter("loudnorm"):
        return {"available": False, "reason": "ffmpeg loudnorm filter not present"}
    text = ff.run(
        ["-i", str(path), "-af", f"loudnorm=I={target_i}:TP={TRUE_PEAK_CEILING_DBTP}:LRA=11:print_format=json", "-vn", "-f", "null", "-"],
        duration=duration,
    )
    values = ff.parse_loudnorm(text)
    if not values.get("available"):
        values["available"] = False
        values["reason"] = "loudnorm produced no parseable measurement"
    return values


def analyze_audio_samples(samples, sample_rate: int = 16000) -> dict:
    """Clipping, peak, noise floor, and a rough speech-presence ratio."""
    import numpy as np

    x = np.asarray(samples, dtype=np.float32)
    if x.size == 0:
        return {"error": "no audio samples"}
    peak = float(np.max(np.abs(x)))
    clipped = float(np.mean(np.abs(x) >= 0.999)) if peak > 0 else 0.0
    frame = int(sample_rate * 0.05)
    n_frames = max(1, x.size // frame)
    rms = np.array(
        [float(np.sqrt(np.mean(x[i * frame : (i + 1) * frame] ** 2))) if (i + 1) * frame <= x.size else 0.0 for i in range(n_frames)]
    )
    db = lambda v: float(-120.0 if v <= 1e-7 else 20.0 * np.log10(v))  # noqa: E731
    floor = float(np.percentile(rms[rms > 0], 10)) if np.any(rms > 0) else 0.0
    active = float(np.mean(rms > max(floor * 3.0, 1e-4))) if rms.size else 0.0
    return {
        "samples": int(x.size),
        "sample_rate": sample_rate,
        "seconds": round(x.size / sample_rate, 3),
        "peak_linear": round(peak, 5),
        "peak_dbfs": round(db(peak), 2),
        "clip_ratio": round(clipped, 6),
        "clip_count": int(np.count_nonzero(np.abs(x) >= 0.999)),
        "long_term_rms_dbfs": round(db(float(np.sqrt(np.mean(x**2)))), 2),
        "noise_floor_dbfs": round(db(floor), 2),
        "speech_ratio": round(active, 4),
        "dc_offset": round(float(np.mean(x)), 6),
    }


# ---------------------------------------------------------------------------
# top-level review
# ---------------------------------------------------------------------------

def video_findings(info: pr.MediaInfo) -> list[Issue]:
    """Pure rule set over the probed video stream (unit-testable without ffmpeg).

    Thresholds are advisory delivery guidance, not platform guarantees; each one
    carries a non-destructive suggestion instead of an automatic fix.
    """
    issues: list[Issue] = []
    v = info.video
    if v is None:
        return [Issue("no_video", "error", "the file has no video stream")]
    if v.height and v.height < MIN_RECOMMENDED_HEIGHT:
        issues.append(Issue(
            "low_resolution", "warning",
            f"height {v.height}p is below the recommended {MIN_RECOMMENDED_HEIGHT}p",
            suggestion="re-encode to a supported profile only if the source truly allows it; upscaling does not add detail"))
    if v.height and v.height > MAX_RECOMMENDED_HEIGHT:
        issues.append(Issue("oversized_height", "info",
                           f"height {v.height}p exceeds the commonly delivered {MAX_RECOMMENDED_HEIGHT}p"))
    if v.width % 2 or v.height % 2:
        issues.append(Issue("odd_dimensions", "warning",
                           f"{v.width}x{v.height} has odd edge length(s); most H.264 encoders require even dimensions",
                           suggestion="use a 2-pixel crop or pad in the export step (opt-in)"))
    if v.dar and v.dar not in ("16:9", "4:3", "9:16", "1:1", "2:1", "2.39:1"):
        issues.append(Issue("unusual_aspect", "info", f"display aspect ratio {v.dar} is unusual for players"))
    if v.fps and v.fps > 61:
        issues.append(Issue("high_fps", "info", f"{v.fps:g} fps is above the usual 60 fps ceiling for mobile playback"))
    if v.width and v.height:
        megapixels = v.width * v.height / 1e6
        if megapixels > 8.9:
            issues.append(Issue("very_large_frame", "info",
                                f"{v.width}x{v.height} is {megapixels:.1f} MP; low-memory devices may drop frames while processing"))
    return issues


def audio_findings(info: pr.MediaInfo) -> list[Issue]:
    if info.audio is not None:
        issues = []
        if info.audio.sample_rate and info.audio.sample_rate < 32000:
            issues.append(Issue("low_sample_rate", "info",
                                f"{info.audio.sample_rate} Hz audio limits speech enhancement quality"))
        return issues
    return [Issue("no_audio", "warning", "no audio track: captions and audio enhancement are not applicable",
                  suggestion="add a narration track, or publish without an audio stream")]


def review(
    path: str | Path,
    *,
    deep: bool = False,
    scene_threshold: float = 0.40,
    analyze_audio: bool = True,
    measure_lufs: bool = True,
    max_analysis_seconds: float = 600.0,
    on_progress: Callable[[str, float], None] | None = None,
) -> QualityReport:
    """Run every non-destructive check and return a structured report."""
    p = Path(path).expanduser()
    report = QualityReport(path=str(p))
    report.original = stamp(p, hash_file=False).as_dict()

    def step(name: str, frac: float) -> None:
        if on_progress:
            on_progress(name, frac)

    step("probe", 0.05)
    info = pr.probe(p)
    report.info = info
    dur = info.duration
    if info.integrity:
        for f_ in info.integrity.findings:
            report.add(Issue(f_["code"], f_["severity"], f_["message"]))
        if info.integrity.protected:
            raise ProtectedMediaRaised(info.integrity)

    if info.video is None:
        report.add(Issue("no_video", "error", "the file has no video stream - a video workflow cannot run on it"))
    else:
        for issue in video_findings(info):
            report.add(issue)

    if info.duration <= 0:
        report.add(Issue("unknown_duration", "warning", "duration could not be read from the container"))
    elif info.duration < 1.0:
        report.add(Issue("very_short", "info", f"duration {info.duration:.2f} s is very short"))

    for issue in audio_findings(info):
        report.add(issue)
    if info.audio is not None and info.audio.channel_layout == "mono":
        report.limitations.append("audio is mono; stereo imaging controls are skipped")
    if info.video is not None and not info.video.fps:
        report.limitations.append("ffmpeg's header did not report a frame rate; measured values are estimates")

    step("frame count", 0.2)
    if info.video:
        try:
            report.frame_count = pr.count_frames(p, decode=deep, duration_hint=dur)
            measured = report.frame_count.get("measured_fps") or 0
            if measured and info.video.fps and abs(measured - info.video.fps) / max(measured, 1) > 0.08:
                report.add(Issue("frame_rate_mismatch", "warning",
                                 f"container says {info.video.fps:g} fps but {report.frame_count['frames']} frames over "
                                 f"{dur:.2f} s measures {measured:.2f} fps (variable frame rate or trailing packets)"))
        except MediaError as exc:
            report.add(Issue("frame_count_failed", "warning", f"could not count frames: {exc}"))

    if analyze_audio and info.audio is not None:
        step("audio stats", 0.45)
        try:
            samples = pr.extract_pcm(p, sample_rate=16000, limit_seconds=max_analysis_seconds)
            report.audio_stats = analyze_audio_samples(samples, 16000)
            if dur and dur > max_analysis_seconds:
                report.limitations.append(
                    f"audio analysis covered the first {max_analysis_seconds:.0f} s of {dur:.1f} s to bound memory/time")
            if report.audio_stats.get("clip_ratio", 0) > CLIP_RATIO_WARN:
                report.add(Issue("clipping", "warning",
                                 f"{report.audio_stats['clip_ratio'] * 100:.3f} % of samples at full scale "
                                 f"(peak {report.audio_stats['peak_dbfs']:.1f} dBFS)",
                                 suggestion="enable the limiter/clipping repair stage in the audio step, at conservative intensity"))
            if report.audio_stats.get("peak_dbfs", -1) > -0.1:
                report.add(Issue("peak_at_ceiling", "warning", "audio reaches 0 dBFS; inter-sample peaks are likely after lossy encoding"))
            if abs(report.audio_stats.get("dc_offset", 0)) > 0.02:
                report.add(Issue("dc_offset", "info", f"DC offset {report.audio_stats['dc_offset']:.3f} detected; the audio chain removes it first"))
        except MediaError as exc:
            report.add(Issue("audio_decode_failed", "error", str(exc)))

    if measure_lufs and info.audio is not None:
        step("loudness", 0.7)
        try:
            report.loudness = measure_loudness(p, duration=dur)
            lin = report.loudness.get("input_i")
            if isinstance(lin, float):
                if lin > LOUDNESS_TARGET_LKFS + 2.0:
                    report.add(Issue("too_loud", "warning", f"integrated loudness {lin:.1f} LUFS is above the {LOUDNESS_TARGET_LKFS:.0f} LUFS delivery target"))
                elif lin < LOUDNESS_TARGET_LKFS - 6.0:
                    report.add(Issue("too_quiet", "warning", f"integrated loudness {lin:.1f} LUFS is well below the {LOUDNESS_TARGET_LKFS:.0f} LUFS delivery target"))
        except MediaError as exc:
            report.loudness = {"available": False, "reason": str(exc)}

    step("black detect", 0.85)
    if info.video:
        try:
            report.black_intervals = detect_black_frames(p, duration=dur)
            for b in report.black_intervals:
                if b["duration"] >= 0.5:
                    report.add(Issue("black_segment", "warning",
                                     f"black frame segment lasting {b['duration']:.2f} s",
                                     time_range=(b["start"], b["end"]),
                                     suggestion="trim it manually in the review step; nothing is removed automatically"))
        except MediaError as exc:
            report.limitations.append(f"black-frame detection failed: {exc}")

        step("scene detection", 0.9)
        try:
            report.scenes = detect_scenes(p, threshold=scene_threshold, duration=dur)
            if report.scenes:
                report.add(Issue("scene_cuts", "info",
                                 f"{len(report.scenes)} abrupt cut(s) detected",
                                 suggestion="review the timeline; Kartik Studio will not drop scenes without your approval"))
        except MediaError as exc:
            report.limitations.append(f"scene detection failed: {exc}")

    step("silence detect", 0.95)
    if info.audio is not None:
        try:
            report.silent_intervals = detect_silence(p, duration=dur)
            for s in report.silent_intervals:
                if s["duration"] >= 3.0:
                    report.add(Issue("long_silence", "info", f"silent stretch of {s['duration']:.1f} s",
                                     time_range=(s["start"], s["end"]),
                                     suggestion="may be intentional; captions will be aligned to speech segments"))
        except MediaError as exc:
            report.limitations.append(f"silence detection failed: {exc}")

    if info.size_bytes and info.bit_rate_kbps == 0:
        report.add(Issue("no_bitrate_info", "info", "container does not report an overall bitrate"))

    step("done", 1.0)
    report.original = stamp(p, hash_file=False).as_dict()
    return report


class ProtectedMediaRaised(MediaError):
    """Internal signal: integrity found encrypted media."""

    def __init__(self, check: pr.ContainerCheck) -> None:
        self.check = check
        super().__init__(
            "protected/encrypted media detected ("
            + "; ".join(f["message"] for f in check.findings if f["code"] == "protected_media")
            + "). Kartik Studio does not bypass DRM or access controls; use the platform's own "
            "offline/save feature for content you are entitled to keep."
        )
