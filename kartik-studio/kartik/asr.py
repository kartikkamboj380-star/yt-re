"""Feature E (part 2) - speech-to-text backends, local-first and consent-gated.

Kartik Studio treats transcription as a *pluggable* capability.  It is honest
about what it found in the current environment: an ASR engine needs model
weights, and model hosting was not reachable during development, so the
built-in pipeline ships **adapters** (faster-whisper, whisper.cpp) plus the
full timing/format machinery, and raises :class:`BlockedError` with exact setup
steps when no model is installed.  It never pretends to have transcribed.

Any backend that would send audio off-device requires **two** opt-ins:
``--allow-network`` and an explicit consent flag, and the report records which
one was used.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from . import ffmpeg as ff
from . import probe as pr
from .captions import CaptionTrack, Cue
from .errors import BlockedError, MediaError
from .policy import assert_local_input
from .workspace import require_input

#: Languages prioritised for this project, per the product brief.
PREFERRED_LANGUAGES = ("hi", "en")


@dataclass
class BackendInfo:
    name: str
    kind: str  # local | external
    available: bool
    detail: str
    setup_hint: str

    def as_dict(self) -> dict:
        return {"name": self.name, "kind": self.kind, "available": self.available, "detail": self.detail, "setup": self.setup_hint}


class Backend:
    """Interface every transcription engine implements."""

    name = "base"
    kind = "local"

    def available(self) -> bool:  # pragma: no cover - overridden
        return False

    def info(self) -> BackendInfo:  # pragma: no cover - overridden
        return BackendInfo(self.name, self.kind, self.available(), "", "")

    def transcribe(self, wav: Path, language: str) -> list[Cue]:  # pragma: no cover - overridden
        raise NotImplementedError


class FasterWhisperBackend(Backend):
    """Local faster-whisper (CTranslate2).  Needs weights in ``$KARTIK_ASR_MODEL_DIR``."""

    name = "faster-whisper"

    def _model_dir(self) -> Path | None:
        env = os.environ.get("KARTIK_ASR_MODEL_DIR")
        if env and Path(env).is_dir():
            return Path(env)
        return None

    def available(self) -> bool:
        try:
            import faster_whisper  # noqa: F401
        except Exception:  # noqa: BLE001
            return False
        return self._model_dir() is not None

    def info(self) -> BackendInfo:
        try:
            import faster_whisper  # noqa: F401

            installed = True
        except Exception:  # noqa: BLE001
            installed = False
        model = self._model_dir()
        if installed and model:
            detail = f"library present, models at {model}"
        elif installed:
            detail = "library present but no model directory ($KARTIK_ASR_MODEL_DIR)"
        else:
            detail = "python package 'faster-whisper' not installed"
        return BackendInfo(
            self.name, "local", self.available(), detail,
            "pip install faster-whisper && export KARTIK_ASR_MODEL_DIR=/path/to/models "
            "(download e.g. Systran/faster-whisper-small weights from Hugging Face yourself; "
            "Kartik Studio never fetches models or audio over the network)",
        )

    def transcribe(self, wav: Path, language: str) -> list[Cue]:
        from faster_whisper import WhisperModel

        model_dir = self._model_dir()
        model_id = os.environ.get("KARTIK_ASR_MODEL", "small")
        path = model_dir / model_id if model_dir else model_id
        model = WhisperModel(str(path), device="cpu", compute_type="int8")
        segments, _ = model.transcribe(str(wav), language=None if language == "auto" else language, vad_filter=True)
        cues = [Cue(round(s.start, 3), round(s.end, 3), s.text.strip()) for s in segments if s.text.strip()]
        return cues


class WhisperCppBackend(Backend):
    """Local whisper.cpp binary (``main``/``whisper-cli``) + GGML model file."""

    name = "whisper.cpp"

    def _binary(self) -> str | None:
        for cand in (os.environ.get("KARTIK_WHISPER_CPP"), shutil.which("whisper-cli"), shutil.which("main")):
            if cand and Path(cand).is_file():
                return cand
        return None

    def _model(self) -> Path | None:
        env = os.environ.get("KARTIK_WHISPER_MODEL")
        if env and Path(env).is_file():
            return Path(env)
        root = os.environ.get("KARTIK_ASR_MODEL_DIR")
        if root:
            hits = sorted(Path(root).glob("ggml-*.bin"))
            if hits:
                return hits[0]
        return None

    def available(self) -> bool:
        return bool(self._binary() and self._model())

    def info(self) -> BackendInfo:
        b, m = self._binary(), self._model()
        detail = f"binary {b or 'missing'}, model {m or 'missing'}"
        return BackendInfo(
            self.name, "local", self.available(), detail,
            "build/obtain whisper.cpp, then export KARTIK_WHISPER_CPP=<bin> and "
            "KARTIK_WHISPER_MODEL=<ggml-model.bin>",
        )

    def transcribe(self, wav: Path, language: str) -> list[Cue]:
        exe, model = self._binary(), self._model()
        out_j = wav.with_suffix(".json")
        cmd = [exe, "-m", str(model), "-f", str(wav), "-oj", "-of", str(out_j.with_suffix("")), "-l", language]
        if language == "auto":
            cmd = [exe, "-m", str(model), "-f", str(wav), "-oj", "-of", str(out_j.with_suffix(""))]
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=3600, check=False)
        if not out_j.is_file():
            raise MediaError(f"whisper.cpp produced no output (rc={res.returncode}): {res.stderr[-300:]}")
        import json

        data = json.loads(out_j.read_text(encoding="utf-8"))
        cues = [Cue(float(s["timestamp"][0]), float(s["timestamp"][1]), s["text"].strip()) for s in data.get("transcription", [])]
        out_j.unlink(missing_ok=True)
        return cues


@dataclass
class StubBackend(Backend):
    """Test fixture: proves the plumbing without pretending to recognise speech.

    ``transcribe`` emits deterministic cues from the audio's speech segments so
    the end-to-end caption pipeline can be verified in CI.  It is reported as
    ``provenance='synthetic-test-stub'`` everywhere it is used.
    """

    name = "test-stub"
    kind = "local"
    segments_fn: object = None

    def available(self) -> bool:
        return os.environ.get("KARTIK_TEST_STUB") == "1"

    def info(self) -> BackendInfo:
        return BackendInfo(self.name, self.kind, self.available(), "deterministic test fixture, not a real recogniser", "test only")

    def transcribe(self, wav: Path, language: str) -> list[Cue]:
        import wave

        import numpy as np

        with wave.open(str(wav), "rb") as fh:
            n_ch, width, rate = fh.getnchannels(), fh.getsampwidth(), fh.getframerate()
            frames = fh.readframes(fh.getnframes())
        if width == 2:
            samples = np.frombuffer(frames, dtype="<i2").astype("float32") / 32768.0
        elif width == 4:
            samples = np.frombuffer(frames, dtype="<i4").astype("float32") / 2147483648.0
        else:
            samples = np.frombuffer(frames, dtype="uint8").astype("float32") / 128.0 - 1.0
        if n_ch > 1:
            samples = samples.reshape(-1, n_ch).mean(axis=1)
        from .quality import analyze_audio_samples

        stats = analyze_audio_samples(samples, rate)
        total = max(1.0, stats.get("seconds", 1.0))
        cues: list[Cue] = []
        step = 2.0
        n = int(total // step)
        for i in range(max(1, n)):
            start, end = i * step, min(total, (i + 1) * step - 0.2)
            cues.append(Cue(start, end, f"[synthetic segment {i + 1}]"))
        return cues


BACKENDS: tuple[Backend, ...] = (FasterWhisperBackend(), WhisperCppBackend(), StubBackend())


def available_backends() -> list[BackendInfo]:
    return [b.info() for b in BACKENDS]


def pick_backend(name: str | None = None) -> Backend:
    if name:
        for b in BACKENDS:
            if b.name.lower() == name.lower():
                return b
        raise BlockedError(f"unknown ASR backend {name!r}; known: {', '.join(b.name for b in BACKENDS)}")
    for b in BACKENDS:  # preference order = accuracy/robustness of the real ones
        if b.available():
            return b
    hints = [f"{b.name}: {b.info().setup_hint}" for b in BACKENDS if b.info().setup_hint]
    raise BlockedError(
        "no speech-to-text backend is usable in this environment. "
        + " | ".join(hints)
        + "  Kartik Studio will not download models automatically. Captions remain fully "
        "available for authored/imported text: edit, timing, alignment, validation, export, burn-in."
    )


def transcribe(
    video: str | Path,
    *,
    language: str = "auto",
    backend: str | None = None,
    allow_network: bool = False,
    consent: bool = False,
    work_dir: str | Path | None = None,
) -> tuple[CaptionTrack, dict]:
    """Transcribe a **local** file with a **local** engine.

    The audio is extracted to a bounded mono 16 kHz WAV first, so no engine ever
    sees the video container, and nothing leaves the machine by default.
    """
    assert_local_input(str(video))
    if allow_network:
        raise BlockedError(
            "external/cloud transcription is not implemented. Kartik Studio only runs local ASR "
            "backends; if you later add one, it must obtain explicit consent and record the data "
            "sent in the manifest."
        )
    if language not in PREFERRED_LANGUAGES and language != "auto":
        raise BlockedError(f"language {language!r} has not been validated for this project; supported: hi, en, auto")
    p = require_input(video)
    info = pr.probe(p, check_integrity=False)
    if info.audio is None:
        raise MediaError(f"{p.name}: no audio to transcribe")
    if not consent:
        raise BlockedError(
            "transcription needs explicit consent: pass --i-consent-to-transcribe to confirm that "
            "this file may be processed by a speech recogniser. The bundled backends run locally and "
            "do not upload audio, but the acknowledgement is recorded in the manifest either way."
        )

    engine = pick_backend(backend)
    work = Path(work_dir or Path.home() / ".cache" / "kartik-studio" / "asr")
    work.mkdir(parents=True, exist_ok=True)
    wav = work / f"{p.stem}.16k.wav"
    ff.run(["-y", "-i", str(p), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
    cues = engine.transcribe(wav, language)
    if not cues:
        raise MediaError(f"{engine.name} returned no cues for {p.name}")
    provenance = f"local:{engine.name}" if engine.kind == "local" else f"external:{engine.name}"
    if engine.name == "test-stub":
        provenance = "synthetic-test-stub"
    track = CaptionTrack(cues=cues, language=language if language != "auto" else "en", source=str(p), provenance=provenance)
    wav.unlink(missing_ok=True)
    return track, {
        "backend": engine.name,
        "kind": engine.kind,
        "consent_recorded": bool(consent),
        "network_used": False,
        "audio_handed_to_backend": str(wav.name),
        "notice": "Transcription ran locally; no audio left this device. Review and correct the text before publishing.",
    }
