"""Feature D - conservative, optional audio enhancement.

Chain (each stage individually switchable, default intensity is deliberately
mild): DC/high-pass, mains hum notch (50 Hz or 60 Hz, auto-detected), FFT /
non-local-means noise reduction, de-essing, presence EQ, gentle compression,
clipping repair, EBU R128 loudness normalisation (two-pass, measured rather
than guessed), and a safety limiter.

Explicit non-goals: this never imitates or clones a voice, and it refuses any
pitch/tempo/spectral transform whose purpose is to defeat content matching
(:mod:`kartik.policy`).  It also never claims "studio quality": every run
produces measured before/after numbers the user can check.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable

from . import ffmpeg as ff
from . import probe as pr
from .errors import MediaError
from .policy import assert_not_evasion, require_attestation
from .quality import LOUDNESS_TARGET_LKFS, TRUE_PEAK_CEILING_DBTP, analyze_audio_samples
from .workspace import ensure_space, stamp, unique_output

EQ_PRESETS: dict[str, tuple[tuple[float, float, float], ...]] = {
    # (frequency Hz, gain dB, Q) - small moves only; nothing exotic.
    "flat": (),
    "voice": (
        (300.0, -1.5, 1.0),   # reduce boxiness
        (1200.0, 1.0, 1.2),   # intelligibility band
        (3200.0, 1.5, 1.3),   # presence/consonants
        (9000.0, 0.8, 1.0),   # air
    ),
    "podcast": (
        (200.0, -2.0, 1.1),
        (3000.0, 2.0, 1.2),
        (50.0, 0.0, 0.0),
    ),
    "intelligibility": (
        (250.0, -2.5, 1.0),
        (2500.0, 2.5, 1.4),
        (4000.0, 1.5, 1.4),
    ),
}

HUM_FUNDAMENTALS = (50.0, 60.0)  # 50 Hz mains (India/EU), 60 Hz mains (US)


@dataclass
class AudioProfile:
    """All user-facing audio knobs.  ``intensity`` scales the aggressive stages."""

    intensity: float = 0.5
    denoise: bool = True
    method: str = "afftdn"  # afftdn | anlmdn
    hum: str = "auto"  # auto | 50 | 60 | off
    deess: bool = True
    eq: str = "voice"
    compression: bool = True
    repair_clipping: bool = False
    limit: bool = True
    loudness_target: float = LOUDNESS_TARGET_LKFS
    true_peak: float = TRUE_PEAK_CEILING_DBTP
    lra: float = 11.0
    #: False keeps the source level untouched (measurement-only runs, A/B previews)
    normalize: bool = True
    speech_focus: bool = False  # center-weighted emphasis, NOT true separation
    sample_rate: int = 48000
    keep_original_audio: bool = False

    def validated(self) -> "AudioProfile":
        if not 0.0 <= self.intensity <= 1.0:
            raise MediaError("--intensity must be between 0.0 and 1.0")
        if self.method not in ("afftdn", "anlmdn"):
            raise MediaError("audio --method must be 'afftdn' or 'anlmdn'")
        if self.hum not in ("auto", "50", "60", "off"):
            raise MediaError("audio --hum must be one of auto, 50, 60, off")
        if self.eq not in EQ_PRESETS:
            raise MediaError(f"audio --eq must be one of {', '.join(sorted(EQ_PRESETS))}")
        if not -24.0 <= self.loudness_target <= -6.0:
            raise MediaError("--loudness-target must be between -24 and -6 LUFS")
        if not -6.0 <= self.true_peak <= 0.0:
            raise MediaError("--true-peak must be between -6 and 0 dBTP")
        return self

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class ChainBuild:
    filters: list[str] = field(default_factory=list)
    stages: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    hum_hz: float | None = None


# ---------------------------------------------------------------------------
# analysis helpers
# ---------------------------------------------------------------------------

def detect_hum(samples, sample_rate: int = 16000, *, min_gain_db: float = 4.0) -> dict:
    """Return which mains frequency (if any) dominates the low end.

    Uses Welch periodogram power at each candidate's harmonic stack compared to
    neighbouring offset bands, so broadband bass (voice fundamental, room) does
    not cause a false positive.
    """
    import numpy as np
    from scipy import signal as sig

    x = np.asarray(samples, dtype=np.float64)
    if x.size < sample_rate // 2:
        return {"detected": None, "reason": "too little audio to characterise the low end"}

    # Two-resolution analysis.  A wide window gives the frequency resolution the
    # narrow mains peak needs; a smoothed Welch estimate (median of many short
    # segments) prevents window leakage from a loud nearby tone being mistaken
    # for hum - that false positive was reproduced with ffmpeg 9.0.2 / scipy 1.17.
    nper = int(min(x.size, max(8192, sample_rate * 2)))
    freqs, psd = sig.welch(x, fs=sample_rate, nperseg=nper, noverlap=nper // 2, window="hann")
    nyquist = sample_rate / 2
    eps = 1e-24

    def power(lo: float, hi: float) -> float:
        sel = (freqs >= lo) & (freqs <= hi)
        return float(np.mean(psd[sel])) if np.any(sel) else 0.0

    def local_reference(centre: float, half: float = 15.0, guard: float = 2.5) -> float:
        """Stricter of the two flanking bands.

        Using max(left, right) instead of a symmetric median is deliberate: a
        sloping spectrum (a loud low-frequency tone, a bass-heavy mix, or simply
        window leakage) otherwise produces a fake "peak" at the mains frequency.
        A real hum spike beats *both* flanks, so this rejects that artefact.
        """
        lo, hi = max(20.0, centre - half), centre + half
        left = (freqs >= lo) & (freqs <= centre - guard)
        right = (freqs >= centre + guard) & (freqs <= hi)
        values = []
        for side in (left, right):
            if np.any(side):
                values.append(float(np.median(psd[side])))
        return max(values) if values else 0.0

    candidates: dict[str, dict] = {}
    result: dict = {"detected": None, "candidates": candidates, "resolution_hz": round(float(freqs[1] - freqs[0]), 3)}
    for base in HUM_FUNDAMENTALS:
        ratios: list[float] = []
        strength: list[float] = []
        # Significance floor: the mains band must be a real peak, not numerical
        # leakage. Without this, a pure test tone (no hum at all) was reported as
        # 60 Hz hum because everything outside the tone sits at the FFT noise floor.
        band_max = float(np.max(psd[(freqs >= 20) & (freqs <= min(2000.0, nyquist))])) if np.any(freqs <= nyquist) else 0.0
        significance = band_max * 1e-7  # -70 dB relative to the strongest analysed bin
        for order in range(1, 6):
            harm = float(base) * order
            if harm > min(1000.0, nyquist - 50):
                break
            peak = power(harm - 1.0, harm + 1.0)
            ref = local_reference(harm)
            if ref <= 0 or peak < significance:
                continue
            ratio = 10.0 * float(np.log10((peak + eps) / (ref + eps)))
            ratios.append(max(-99.0, min(99.0, ratio)))
            strength.append(peak)
        if not ratios:
            candidates[f"{int(base)}Hz"] = {"harmonic_bands": 0, "excess_db": -99.0, "reason": "no analysable bands"}
            continue
        # Median over the first harmonics: robust against voice/music content that
        # usually sits between them and against hum that dies out above ~300 Hz.
        excess = float(np.median(ratios[:3]))
        candidates[f"{int(base)}Hz"] = {
            "harmonic_bands": len(ratios),
            "excess_db": round(excess, 2),
            "per_harmonic_db": [round(r, 2) for r in ratios],
            "strength": round(float(np.mean(strength)), 12),
        }
        if excess >= min_gain_db:
            if result["detected"] is None or excess > candidates[result["detected"]]["excess_db"]:
                result["detected"] = f"{int(base)}Hz"
    result["threshold_db"] = min_gain_db
    result["method"] = (
        "Welch PSD (Hann, 50% overlap): median dB excess of the mains fundamental and its first "
        "harmonics over a +/-15 Hz guarded local median. Advisory only - a bass note sitting on a "
        "harmonic can still trigger it, and inaudible hum may be missed."
    )
    return result


def estimate_noise_floor_db(samples, sample_rate: int = 16000) -> float:
    stats = analyze_audio_samples(samples, sample_rate)
    return float(stats.get("noise_floor_dbfs", -120.0))


# ---------------------------------------------------------------------------
# filter chain construction
# ---------------------------------------------------------------------------

def build_chain(profile: AudioProfile, *, hum_hz: float | None, loudnorm_measured: dict | None = None) -> ChainBuild:
    """Translate the profile into ffmpeg filter strings, skipping unavailable ones."""
    b = ChainBuild()
    k = max(0.0, min(1.0, profile.intensity))

    def add(stage: str, flt: str, *, needs: str | None = None, note: str = "") -> None:
        if needs and not ff.has_filter(needs):
            b.warnings.append(f"stage '{stage}' skipped: ffmpeg has no '{needs}' filter")
            return
        b.filters.append(flt)
        b.stages.append({"stage": stage, "filter": flt, "note": note})

    if profile.speech_focus:
        add(
            "speech-focus",
            "pan=mono|c0=0.5*c0+0.5*c1",
            needs="pan",
            note=(
                "centre-weighted mono fold-down: helps suppress hard-panned background music, "
                "is NOT source separation and can thin out stereo material"
            ),
        )
        b.warnings.append(
            "speech focus is a centre-channel emphasis, not AI stem separation. No offline "
            "separation model could be verified in this environment, so no separation claim is made."
        )
    # NOTE: no aformat/dcshift stage. ffmpeg negotiates channel layouts itself,
    # and DC offset is removed by the high-pass below (an `apad` here would make
    # the output infinite - verified against ffmpeg 9.0.2 during development).

    add("high-pass", "highpass=f=95:width_type=o:width=0.8", needs="highpass", note="removes DC rumble and handling noise")

    if profile.hum != "off" and hum_hz:
        bands = []
        harm = float(hum_hz)
        while harm <= 1000.0:
            bands.append(harm)
            harm += hum_hz
        strength = -8.0 - 14.0 * k
        for i, f in enumerate(bands[:5]):
            add(
                f"hum-notch-{int(f)}Hz",
                f"equalizer=f={f:.1f}:t=q:w=12:g={strength:.1f}",
                needs="equalizer",
                note="mains hum harmonic" if i == 0 else "harmonic of detected mains pitch",
            )
        b.hum_hz = hum_hz

    if profile.denoise:
        if profile.method == "afftdn":
            nr = 4.0 + 12.0 * k
            add(
                "noise-reduction",
                f"afftdn=nr={nr:.1f}:nf={-25 - 10 * k:.1f}",
                needs="afftdn",
                note=f"FFT denoiser, {nr:.1f} dB reduction (musical-noise risk at high values)",
            )
        else:
            p = 1.0 + 3.0 * k
            add(
                "noise-reduction",
                f"anlmdn=s={p:.1f}:p=0.6:r=0.2",
                needs="anlmdn",
                note="non-local-means denoiser (slower, fewer artefacts on speech)",
            )

    if profile.deess:
        add(
            "de-ess",
            f"deesser=f=0.85:i={0.3 + 0.5 * k:.2f}:m=0.7",
            needs="deesser",
            note="tames sibilance without dulling consonants",
        )

    for freq, gain, q in EQ_PRESETS.get(profile.eq, ()):
        if gain == 0:
            continue
        scaled = gain * (0.6 + 0.8 * k)
        add("eq", f"equalizer=f={freq:.0f}:t=q:w={q:.2f}:g={scaled:.2f}", needs="equalizer", note=f"{profile.eq} preset")

    if profile.compression:
        thr = -20.0 + 6.0 * (1 - k)
        ratio = 1.6 + 2.4 * k
        add(
            "compression",
            f"acompressor=threshold={thr:.1f}dB:ratio={ratio:.1f}:attack=18:release=260:knee=6:makeup={1.5 + 3 * k:.1f}",
            needs="acompressor",
            note="gentle speech-leveling, soft knee",
        )

    if profile.repair_clipping:
        add("clipping-repair", "adeclip", needs="adeclip", note="reconstructs clipped peaks; off by default")

    if not profile.normalize:
        b.warnings.append("loudness normalisation disabled: output keeps the source level")
    elif loudnorm_measured and loudnorm_measured.get("available"):
        lin = loudnorm_measured.get("input_i")
        lra = loudnorm_measured.get("input_lra")
        ltp = loudnorm_measured.get("input_tp")
        lth = loudnorm_measured.get("input_thresh")
        if isinstance(lin, float) and isinstance(lra, float) and isinstance(ltp, float) and isinstance(lth, float):
            add(
                "loudness-normalise",
                f"loudnorm=I={profile.loudness_target}:TP={profile.true_peak}:LRA={profile.lra}:"
                f"measured_I={lin}:measured_LRA={lra}:measured_TP={ltp}:measured_thresh={lth}"
                ":linear=true",
                needs="loudnorm",
                note=f"two-pass linear normalisation to {profile.loudness_target:.1f} LUFS",
            )
        else:
            add(
                "loudness-normalise",
                f"loudnorm=I={profile.loudness_target}:TP={profile.true_peak}:LRA={profile.lra}",
                needs="loudnorm",
                note="single-pass (dynamic) normalisation - less transparent, used because measurement failed",
            )
            b.warnings.append("loudness measurement was unusable, falling back to dynamic mode")
    else:
        add(
            "loudness-normalise",
            f"loudnorm=I={profile.loudness_target}:TP={profile.true_peak}:LRA={profile.lra}",
            needs="loudnorm",
            note="first pass: measures the chain for the second (linear) pass",
        )

    if profile.limit:
        # Measured on this build: AAC encoding + inter-sample peaks push the true
        # peak ~1 dB above the sample ceiling, so the limiter works that far below
        # the requested TP instead of pretending the ceiling is exact.
        encode_headroom_db = 1.0
        limit_db = profile.true_peak - encode_headroom_db
        add("limiter", f"alimiter=limit={_db_to_linear(limit_db):.4f}:attack=5:release=80:level=false",
            needs="alimiter",
            note=f"final ceiling protection; sample ceiling {limit_db:.1f} dBFS = "
                 f"requested {profile.true_peak:.1f} dBTP minus {encode_headroom_db:.1f} dB encode headroom")

    # Guard our own output: a generated chain must never contain evasion filters.
    if not profile.normalize:
        b.filters = [f for f in b.filters if not f.startswith("loudnorm")]
        b.stages = [s for s in b.stages if s["stage"] != "loudness-normalise"]

    joined = ",".join(b.filters)
    assert_not_evasion(operations=_ops_in_graph(joined))
    return b


def _db_to_linear(db: float) -> float:
    return round(10.0 ** (float(db) / 20.0), 6)


def _ops_in_graph(graph: str) -> tuple[str, ...]:
    lowered = graph.lower()
    ops = []
    for token in ("atempo", "asetrate", "rubberband", "afftfilt", "delogo", "hflip", "vflip"):
        if token in lowered:
            ops.append(token)
    return tuple(ops)


def measure_first_pass(src: str | Path, profile: AudioProfile, *, duration: float | None = None) -> dict:
    """Measure the loudness the normaliser will actually see.

    This runs the *pre-normalisation* chain (high-pass, denoise, de-ess, EQ,
    compression) and then a measuring-only ``loudnorm``, so the numbers describe
    the signal entering the normalisation stage.  It is **not** the loudness of
    the untouched source - use :func:`measure_source` for that.
    """
    pre = build_chain(profile, hum_hz=_hum_from_profile(profile, src), loudnorm_measured=None)
    # Drop the placeholder normaliser/limiter so the measurement is of the source chain.
    core = [s["filter"] for s in pre.stages if s["stage"] not in ("loudness-normalise", "limiter")]
    graph = ",".join(core + [f"loudnorm=I={profile.loudness_target}:TP={profile.true_peak}:LRA={profile.lra}:print_format=json"])
    if not core:
        graph = f"loudnorm=I={profile.loudness_target}:TP={profile.true_peak}:LRA={profile.lra}:print_format=json"
    text = ff.run(["-i", str(src), "-af", graph, "-vn", "-f", "null", "-"], duration=duration)
    return _parse_loudnorm(text)


def measure_source(src: str | Path, *, duration: float | None = None) -> dict:
    """EBU R128 measurement of a file with *no* filtering at all.

    This is the honest "before" number: the untouched input, measured with the
    same analyser that measures the output.
    """
    graph = f"loudnorm=I={LOUDNESS_TARGET_LKFS}:TP={TRUE_PEAK_CEILING_DBTP}:LRA=11:print_format=json"
    text = ff.run(["-i", str(src), "-af", graph, "-vn", "-f", "null", "-"], duration=duration)
    return _parse_loudnorm(text)


def _parse_loudnorm(text: str) -> dict:
    return ff.parse_loudnorm(text)


def _hum_from_profile(profile: AudioProfile, src: str | Path) -> float | None:
    if profile.hum == "off":
        return None
    if profile.hum in ("50", "60"):
        return float(profile.hum)
    try:
        samples = pr.extract_pcm(src, sample_rate=16000, limit_seconds=60.0)
    except MediaError:
        return None
    verdict = detect_hum(samples, 16000)
    det = verdict.get("detected")
    if not det:
        return None
    return float(str(det).replace("Hz", ""))


# ---------------------------------------------------------------------------
# rendering
# ---------------------------------------------------------------------------

def enhance(
    src: str | Path,
    *,
    out_dir: str | Path | None = None,
    profile: AudioProfile | None = None,
    attested: bool = False,
    video: bool = True,
    cancel=None,
    on_progress: Callable[[float], None] | None = None,
) -> dict:
    """Process audio into a **new** file.  Original preserved and re-verified."""
    require_attestation(attested, what="re-process the audio of this media")
    profile = (profile or AudioProfile()).validated()
    p = Path(src).expanduser()
    before = stamp(p, hash_file=True)
    info = pr.probe(p, check_integrity=False)
    if info.audio is None:
        raise MediaError(f"{p.name}: no audio track to enhance")

    hum_hz = _hum_from_profile(profile, p)
    measured = measure_first_pass(p, profile, duration=info.duration) if profile.normalize else {}
    source_loud = measure_source(p, duration=info.duration)
    chain = build_chain(profile, hum_hz=hum_hz, loudnorm_measured=measured)
    graph = ",".join(chain.filters)

    ext = p.suffix.lower() if p.suffix.lower() in (".mp4", ".mov", ".m4a", ".mkv", ".webm") else ".m4a"
    out = unique_output(p, out_dir=out_dir, transform="kartik", suffix=".audio", ext=ext)
    ensure_space(out, p.stat().st_size * 1.4)

    args = ["-y", "-i", str(p), "-map", "0:a:0"]
    if video and info.video:
        args += ["-map", "0:v:0", "-c:v", "copy"]
    args += ["-af", graph, "-c:a", "aac" if ff.has_encoder("aac") else "libmp3lame", "-b:a", "192k", "-ar", str(profile.sample_rate)]
    if info.video is None:
        args += ["-vn"]
    if ext in (".mp4", ".m4a", ".mov"):
        args += ["-movflags", "+faststart"]
    args += [str(out)]
    ff.run(args, duration=(info.duration or None), cancel=cancel, on_progress=on_progress)

    after_stats = _stats_of(out)
    after_loud = measure_source(out, duration=info.duration)
    before_stats = _stats_of(p)

    verify = stamp(p, hash_file=True)
    if verify.sha256 != before.sha256 or verify.size_bytes != before.size_bytes:
        raise MediaError(f"internal error: original audio file changed: {p}")

    result = {
        "kind": "audio-enhance",
        "original": before.as_dict(),
        "original_unchanged": True,
        "output": str(out),
        "output_bytes": out.stat().st_size,
        "profile": profile.as_dict(),
        "chain": chain.stages,
        "warnings": chain.warnings,
        "hum_detection": {"hz": hum_hz, "mode": profile.hum},
        "measurement_pass1": measured,
        "loudness_source": source_loud,
        "metrics_before": before_stats,
        "metrics_after": after_stats,
        "loudness_after": after_loud,
        "comparison": compare(before_stats, after_stats, source_loud, after_loud),
        "honesty": (
            "Numbers above are measurements from the same EBU R128 analysers in both passes. "
            "'loudness_source' is the untouched input; 'measurement_pass1' is the signal entering "
            "the normaliser, which is what the loudness target was solved for. "
            "'Better' is a judgement for the listener: preview the A/B clip before replacing anything."
        ),
    }
    _write_sidecar(out, result)
    return result


def _stats_of(path: str | Path) -> dict:
    try:
        samples = pr.extract_pcm(path, sample_rate=16000, limit_seconds=120.0)
    except MediaError as exc:
        return {"error": str(exc)}
    return analyze_audio_samples(samples, 16000)


def compare(before: dict, after: dict, before_loud: dict, after_loud: dict) -> dict:
    """Delta table, including an intelligibility sanity check."""

    def g(d, k, default=0.0):
        v = d.get(k, default) if isinstance(d, dict) else default
        return float(v) if isinstance(v, (int, float)) else default

    delta = {
        "peak_dbfs": round(g(after, "peak_dbfs") - g(before, "peak_dbfs"), 2),
        "clip_ratio_pct": round((g(after, "clip_ratio") - g(before, "clip_ratio")) * 100, 4),
        "noise_floor_dbfs": round(g(after, "noise_floor_dbfs") - g(before, "noise_floor_dbfs"), 2),
        "speech_ratio": round(g(after, "speech_ratio") - g(before, "speech_ratio"), 4),
        "integrated_lufs": round(g(after_loud, "input_i") - g(before_loud, "input_i"), 2),
        "true_peak_dbtp": round(g(after_loud, "input_tp") - g(before_loud, "input_tp"), 2),
    }
    warnings: list[str] = []
    if g(after, "speech_ratio", 1.0) < g(before, "speech_ratio", 1.0) - 0.08:
        warnings.append("active-speech ratio dropped: the chain may be gating speech; lower --intensity")
    # A noise-floor rise that merely tracks the applied gain is expected, not a fault.
    # The applied gain is the loudness change (the peak may be capped by the limiter,
    # so the peak delta understates it).
    gain = g(after_loud, "input_i") - g(before_loud, "input_i")
    if abs(gain) < 0.5:
        gain = g(after, "peak_dbfs") - g(before, "peak_dbfs")
    floor_rise = g(after, "noise_floor_dbfs", -60) - g(before, "noise_floor_dbfs", -60)
    if floor_rise > 3 and floor_rise > gain + 1.5:
        warnings.append(
            f"noise floor rose {floor_rise:.1f} dB while the signal only gained {gain:.1f} dB - "
            "check the de-esser/compressor makeup gain"
        )
    elif floor_rise > 3:
        warnings.append(
            f"noise floor rose {floor_rise:.1f} dB, tracking the {gain:.1f} dB loudness gain - "
            "expected from normalisation, but audibly check quiet passages"
        )
    if abs(g(after_loud, "input_i", -14) - g(after_loud, "target_loudness_i", -14)) > 2.0 and g(after_loud, "input_i", 0) != 0:
        warnings.append("final loudness is more than 2 LU from target; linear mode may have been capped by the true-peak limit")
    return {
        "delta": delta,
        "warnings": warnings,
        "method": "same analyser, both passes, 16 kHz mono model",
        "applied_gain_db": round(gain, 2),
        "noise_floor_rise_db": round(floor_rise, 2),
    }


def preview_ab(
    src: str | Path,
    out_dir: str | Path,
    *,
    profile: AudioProfile | None = None,
    start: float = 0.0,
    seconds: float = 6.0,
    attested: bool = True,
) -> dict:
    """Render short 'before' and 'after' clips so the user can audition.

    Nothing is replaced: this writes two temporary clips in ``out_dir``.
    """
    require_attestation(attested, what="render audition clips of this media")
    profile = (profile or AudioProfile()).validated()
    p = Path(src).expanduser()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    hum_hz = _hum_from_profile(profile, p) if profile.hum == "auto" else (None if profile.hum == "off" else float(profile.hum))
    chain = build_chain(profile, hum_hz=hum_hz, loudnorm_measured=None)
    graph = ",".join(chain.filters)
    base = out_dir / f"{p.stem}.preview"
    before = Path(str(base) + ".before.m4a")
    after = Path(str(base) + ".after.m4a")
    common = ["-y", "-ss", f"{max(0.0, start):.3f}", "-t", f"{seconds:.3f}", "-i", str(p), "-vn", "-ac", "1"]
    ff.run(common + ["-c:a", "aac", str(before)])
    ff.run(common + ["-af", graph, "-c:a", "aac", str(after)])
    return {
        "before": str(before),
        "after": str(after),
        "chain": chain.stages,
        "warnings": chain.warnings,
        "note": "Preview only - the source file and any previous export are untouched.",
    }


def _write_sidecar(out: Path, payload: dict) -> None:
    import json

    Path(str(out) + ".audio.json").write_text(json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True, default=str), encoding="utf-8")


def describe_presets() -> list[dict]:
    return [
        {"name": name, "bands": [{"hz": f, "gain_db": g, "q": q} for f, g, q in bands]}
        for name, bands in sorted(EQ_PRESETS.items())
    ]
