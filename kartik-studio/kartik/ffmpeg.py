"""ffmpeg discovery and a cancellable, progress-reporting process runner.

Kartik Studio deliberately shells out to ffmpeg rather than embedding a codec
stack: ffmpeg is the tool that Android's own MediaCodec/MediaExtractor wrappers
and desktop pipelines both speak to, and it keeps the heavy lifting out of
Python.  Everything here is bounded - no whole video is ever loaded into RAM by
this module.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Sequence

from .errors import CancellationRequested, MediaError, ToolMissingError

#: Called with a 0.0-1.0 estimate (may exceed 1.0 briefly, callers clamp).
ProgressFn = Callable[[float], None]

_BASE_ARGS = ("-hide_banner", "-nostdin")


@dataclass(frozen=True)
class ToolVersions:
    ffmpeg: str
    path: str
    version_line: str = ""

    def as_dict(self) -> dict[str, str]:
        return {"ffmpeg": self.ffmpeg, "ffmpeg_path": self.path, "version_line": self.version_line}


_cached_exe: str | None = None
_flags_cache: dict[str, bool] = {}


def find_ffmpeg() -> str:
    """Locate an ffmpeg binary.

    Order: ``$KARTIK_FFMPEG`` -> system ``ffmpeg`` on PATH -> the binary bundled
    with the ``imageio-ffmpeg`` wheel (used in CI/sandboxes).  Raises
    :class:`ToolMissingError` instead of silently degrading.
    """
    global _cached_exe
    if _cached_exe:
        return _cached_exe

    env = os.environ.get("KARTIK_FFMPEG")
    if env:
        p = Path(env).expanduser()
        if not p.is_file():
            raise ToolMissingError(f"$KARTIK_FFMPEG points at a missing file: {p}")
        _cached_exe = str(p)
        return _cached_exe

    system = shutil.which("ffmpeg")
    if system:
        _cached_exe = system
        return system

    try:  # pragma: no cover - depends on environment
        import imageio_ffmpeg

        bundled = imageio_ffmpeg.get_ffmpeg_exe()
        if bundled and Path(bundled).is_file():
            _cached_exe = str(bundled)
            return _cached_exe
    except Exception:  # noqa: BLE001 - any import/exec problem means "unavailable"
        pass

    raise ToolMissingError(
        "no ffmpeg binary found. Install ffmpeg (or run `pip install imageio-ffmpeg`) "
        "and/or set $KARTIK_FFMPEG to the executable path. Media processing is blocked "
        "without it."
    )


def tool_versions() -> ToolVersions:
    exe = find_ffmpeg()
    try:
        out = subprocess.run([exe, *_BASE_ARGS, "-version"], capture_output=True, text=True, timeout=30)
        line = (out.stdout or "").splitlines()
        version = ""
        if line:
            m = re.search(r"ffmpeg version (\S+)", line[0])
            version = m.group(1) if m else line[0].replace("ffmpeg version ", "")
        return ToolVersions(ffmpeg=version or "unknown", path=exe, version_line=line[0] if line else "")
    except Exception as exc:  # noqa: BLE001
        raise ToolMissingError(f"ffmpeg at {exe} could not be executed: {exc}") from exc


def _command(args: Sequence[str], *, progress_to_stdout: bool = False) -> list[str]:
    exe = find_ffmpeg()
    cmd = [exe, *_BASE_ARGS, "-loglevel", "info"]
    if progress_to_stdout:
        cmd += ["-progress", "pipe:1"]
    cmd += [str(a) for a in args]
    return cmd


class _Cancelled(RuntimeError):
    pass


def run(
    args: Sequence[str],
    *,
    duration: float | None = None,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
    timeout: float | None = None,
    extra: Sequence[str] = (),
) -> str:
    """Run ffmpeg with ``args``.

    Returns captured stderr (where ffmpeg writes its logs).  Raises
    :class:`MediaError` on failure and :class:`CancellationRequested` when the
    ``cancel`` event is set, after killing the child process.
    """
    cmd = _command(args, progress_to_stdout=bool(on_progress)) + [str(a) for a in extra]
    return _execute(cmd, duration=duration, on_progress=on_progress, cancel=cancel, timeout=timeout)


def _execute(
    cmd: Sequence[str],
    *,
    duration: float | None,
    on_progress: ProgressFn | None,
    cancel: threading.Event | None,
    timeout: float | None,
) -> str:
    if cancel is not None and cancel.is_set():
        raise CancellationRequested("cancelled before the job started")

    proc = subprocess.Popen(
        list(cmd),
        stdout=subprocess.PIPE if on_progress else subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    log_lines: list[str] = []
    start = threading.Event()

    def _drain_stderr() -> None:  # pragma: no cover - thread body
        start.wait(timeout=5)
        assert proc.stderr is not None
        for line in proc.stderr:
            log_lines.append(line.rstrip("\n"))
            if len(log_lines) > 4000:  # bounded memory
                del log_lines[:2000]

    watcher = threading.Thread(target=_drain_stderr, daemon=True)
    watcher.start()
    start.set()

    killer = _CancelWatchdog(proc, cancel, timeout)
    killer.start()

    try:
        if on_progress is not None and proc.stdout is not None:
            for line in proc.stdout:
                frac = _progress_fraction(line.strip(), duration)
                if frac is not None:
                    on_progress(min(max(frac, 0.0), 1.0))
        rc = proc.wait()
    except BaseException:
        _kill(proc)
        raise
    finally:
        killer.stop()
        killer.join(timeout=2)

    if proc.stderr is not None:
        try:
            proc.stderr.close()
        except Exception:  # noqa: BLE001
            pass
    watcher.join(timeout=3)
    text = "\n".join(log_lines)

    if cancel is not None and cancel.is_set():
        raise CancellationRequested("cancelled by request")
    if killer.timed_out:
        raise MediaError(f"ffmpeg timed out after {timeout:.0f}s")
    if rc != 0:
        raise MediaError("ffmpeg failed (exit %d). tail of log:\n%s" % (rc, _tail(text, 25)))
    return text


class _CancelWatchdog(threading.Thread):
    """Kills the child when the cancel event fires or the timeout elapses."""

    def __init__(self, proc: subprocess.Popen, cancel: threading.Event | None, timeout: float | None) -> None:
        super().__init__(daemon=True)
        self._proc = proc
        self._cancel = cancel
        self._timeout = timeout
        self._done = threading.Event()
        self.timed_out = False

    def stop(self) -> None:
        self._done.set()

    def run(self) -> None:  # pragma: no cover - timing dependent
        import time

        deadline = (time.monotonic() + self._timeout) if self._timeout else None
        while not self._done.wait(0.10):
            if self._proc.poll() is not None:
                return
            if self._cancel is not None and self._cancel.is_set():
                _kill(self._proc)
                return
            if deadline is not None and time.monotonic() > deadline:
                self.timed_out = True
                _kill(self._proc)
                return


def _kill(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass


def _tail(text: str, lines: int) -> str:
    return "\n".join(text.splitlines()[-lines:])


def _progress_fraction(line: str, duration: float | None) -> float | None:
    """Parse ``out_time_us``/``out_time_ms``/``frame=`` progress lines."""
    if "=" not in line:
        return None
    key, _, value = line.partition("=")
    if key == "out_time_us":
        if duration and value.isdigit():
            return int(value) / 1_000_000 / duration
    elif key == "out_time_ms":  # legacy alias, still microseconds in practice
        if duration and value.isdigit():
            return int(value) / 1_000_000 / duration
    return None


def capture(args: Sequence[str], *, timeout: float = 120) -> subprocess.CompletedProcess:
    """Run ffmpeg and hand back stdout/stderr (used by the probe)."""
    cmd = [find_ffmpeg(), *_BASE_ARGS, *[str(a) for a in args]]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:  # pragma: no cover
        raise ToolMissingError(str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"ffmpeg timed out after {timeout}s") from exc


def capture_binary(args: Sequence[str], *, timeout: float = 120) -> bytes:
    """Run ffmpeg and hand back raw stdout bytes (fingerprint muxer, etc.)."""
    cmd = [find_ffmpeg(), *_BASE_ARGS, *[str(a) for a in args]]
    try:
        res = subprocess.run(cmd, capture_output=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:  # pragma: no cover
        raise ToolMissingError(str(exc)) from exc
    except subprocess.TimeoutExpired as exc:
        raise MediaError(f"ffmpeg timed out after {timeout}s") from exc
    if res.returncode != 0:
        tail = (res.stderr or b"")[-300:].decode("utf-8", "replace")
        raise MediaError(f"ffmpeg failed (rc={res.returncode}): {tail}")
    return res.stdout or b""


def muxer_options(name: str) -> str:
    """The ``-h muxer=<name>`` help text (used to feature-detect muxer options)."""
    key = f"muxer-opt:{name}"
    if key not in _flags_cache:
        rc, out = probe_output(["-h", f"muxer={name}"])
        _flags_cache[key] = out if rc == 0 else ""
    return _flags_cache[key]


def probe_output(args: Sequence[str], *, timeout: float = 120) -> tuple[int, str]:
    """Run a read-only command, returning (returncode, stdout+stderr)."""
    res = capture(args, timeout=timeout)
    return res.returncode, (res.stdout or "") + (res.stderr or "")


# ---------------------------------------------------------------------------
# capability probing - we never assume a filter/encoder exists
# ---------------------------------------------------------------------------

def has_filter(name: str) -> bool:
    key = f"filter:{name}"
    if key not in _flags_cache:
        rc, out = probe_output(["-filters"])
        _flags_cache[key] = rc == 0 and bool(re.search(rf"\s{name}\b", out))
    return _flags_cache[key]


def has_encoder(name: str) -> bool:
    key = f"encoder:{name}"
    if key not in _flags_cache:
        rc, out = probe_output(["-encoders"])
        _flags_cache[key] = rc == 0 and name in out
    return _flags_cache[key]


def has_muxer(name: str) -> bool:
    """True when ffmpeg can *write* this container/codec (e.g. ``chromaprint``)."""
    key = f"muxer:{name}"
    if key not in _flags_cache:
        rc, out = probe_output(["-muxers"])
        _flags_cache[key] = rc == 0 and bool(re.search(rf"\s{name}\b", out))
    return _flags_cache[key]


def capabilities() -> dict[str, bool]:
    """Feature availability, reported verbatim in BUILD_REPORT.md."""
    wanted = (
        "drawtext",
        "overlay",
        "loudnorm",
        "afftdn",
        "anlmdn",
        "deesser",
        "acompressor",
        "alimiter",
        "adeclip",
        "blackdetect",
        "silencedetect",
        "select",
        "subtitles",
        # copyright.py: muting, replacing the music bed, and the look presets
        "volume",
        "amix",
        "atrim",
        "asetpts",
        "afade",
        "anull",
        "eq",
        "unsharp",
        "colorbalance",
        # watermark_remove.py: the region-scoped overlay removal
        "delogo",
        "removelogo",
        "boxblur",
    )
    caps = {f"filter:{name}": has_filter(name) for name in wanted}
    caps["encoder:libx264"] = has_encoder("libx264")
    caps["encoder:aac"] = has_encoder("aac")
    # Chromaprint is a *muxer* in ffmpeg, not a filter - probing -filters for it
    # always answers "no" and would wrongly report the rights feature as absent.
    caps["muxer:chromaprint"] = has_muxer("chromaprint")
    return caps


# ---------------------------------------------------------------------------
# helpers shared by the media modules
# ---------------------------------------------------------------------------

HMS_RE = re.compile(r"^(?:(?P<h>\d+):)?(?P<m>\d{1,2}):(?P<s>\d{1,2}(?:[.,]\d+)?)$")


def parse_hms(value: str) -> float | None:
    """``00:01:02.500`` / ``1:02,5`` -> seconds."""
    if value is None:
        return None
    m = HMS_RE.match(value.strip())
    if not m:
        try:
            return float(value)
        except ValueError:
            return None
    h = int(m.group("h") or 0)
    mnt = int(m.group("m"))
    sec = float(m.group("s").replace(",", "."))
    return h * 3600 + mnt * 60 + sec


def format_hms(seconds: float, sep: str = ".") -> str:
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = seconds % 60
    return f"{h:02d}:{m:02d}:{s:06.3f}".replace(".", sep)


def quote_filter_path(path: str | Path) -> str:
    """Escape a filesystem path for use inside an ffmpeg filter argument.

    ``subtitles=``/``drawtext=`` parse ``:`` and ``'`` as their own syntax, so
    absolute paths must be escaped.  Windows drive letters are handled too.
    """
    text = str(Path(path).expanduser().resolve())
    text = text.replace("\\", "/")
    text = text.replace(":", "\\:")
    text = text.replace("'", "'\\''")
    return text


def as_list(value: Iterable[str] | str | None) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    return [str(v) for v in value]


# ---------------------------------------------------------------------------
# loudnorm measurement parsing (EBU R128)
# ---------------------------------------------------------------------------

LOUDNORM_KEYS = ("input_i", "input_tp", "input_lra", "input_thresh", "output_i", "output_tp",
                 "output_lra", "target_loudness_i", "normalization_type", "target_offset")


def parse_loudnorm(text: str) -> dict:
    """Parse ``loudnorm=print_format=json`` (and the ``summary`` variant).

    ffmpeg quotes the JSON values, and -inf appears for digital silence, so both
    are normalised here instead of trusting a bare float().
    """
    out: dict = {"available": False}
    for key in LOUDNORM_KEYS:
        m = re.search(rf'"{key}"\s*:\s*"(-?[\d.]+|-?inf|nan)"', text)
        if not m:
            m = re.search(rf"\b{key}\s*:\s*(-?[\d.]+|-?inf|nan)", text)
        if not m:
            label = {"input_i": "Input Integrated", "input_tp": "Input True Peak", "input_lra": "Input LRA",
                     "input_thresh": "Input Threshold", "output_i": "Output Integrated",
                     "output_tp": "Output True Peak", "output_lra": "Output LRA"}.get(key)
            if label:
                m = re.search(rf"{label}\s*:\s*(-?[\d.]+)", text)
        if m:
            raw = m.group(1)
            out[key] = -70.0 if "inf" in raw else float(raw)
    nt = re.search(r'"normalization_type"\s*:\s*"(\w+)"', text)
    if nt:
        out["normalization_type"] = nt.group(1)
    if "input_i" in out:
        out["available"] = True
        out["standard"] = "EBU R128 (ITU-R BS.1770) measurement by ffmpeg loudnorm"
    return out
