"""Workspace hygiene: originals are sacred, output names never collide, and
temporary files live in a bounded, application-specific cache that is cleaned
up even when a job is cancelled or crashes.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from .errors import MediaError, StorageError


def fmt_bytes(num: float) -> str:
    """Human-readable size, always in SI-ish units used by Android storage UIs."""
    num = float(num)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num) < 1024 or unit == "TB":
            return f"{num:.1f} {unit}" if unit != "B" else f"{int(num)} B"
        num /= 1024.0
    return f"{num:.1f} TB"


def sha256_file(path: str | Path, *, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            digest.update(block)
    return digest.hexdigest()


@dataclass(frozen=True)
class FileStamp:
    """Enough identity to prove a file was not modified or deleted."""

    path: str
    size_bytes: int
    mtime_ns: int
    sha256: str

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


def stamp(path: str | Path, *, hash_file: bool = True) -> FileStamp:
    p = Path(path).expanduser()
    if not p.is_file():
        raise MediaError(f"file does not exist: {p}")
    st = p.stat()
    return FileStamp(
        path=str(p),
        size_bytes=st.st_size,
        mtime_ns=st.st_mtime_ns,
        sha256=sha256_file(p) if hash_file else "",
    )


def require_input(path: str | Path) -> Path:
    """Validate that an input exists, is a regular file, and is non-empty."""
    p = Path(path).expanduser()
    if not p.exists():
        raise MediaError(f"input not found: {p}")
    if p.is_dir():
        raise MediaError(f"input is a directory, not a media file: {p}")
    size = p.stat().st_size
    if size == 0:
        raise MediaError(f"input is an empty file: {p}")
    if size < 12:
        raise MediaError(f"input is too small to be a real media container ({size} bytes): {p}")
    return p


def free_bytes(path: str | Path) -> int:
    target = Path(path).expanduser()
    while not target.exists():
        if target == target.parent:
            break
        target = target.parent
    return shutil.disk_usage(str(target)).free


def ensure_space(path: str | Path, needed_bytes: float, *, safety: float = 1.15) -> int:
    """Refuse to start a render that cannot fit; returns the free bytes seen.

    Android's MediaStore and every desktop filesystem behave badly when a
    render runs out of space mid-write, so this is a hard precondition.
    """
    needed = int(max(0, needed_bytes) * safety)
    avail = free_bytes(path)
    if avail < needed:
        raise StorageError(
            f"not enough free space at {path}: need {fmt_bytes(needed)}, "
            f"have {fmt_bytes(avail)}. Free space or choose another --out-dir."
        )
    return avail


def unique_output(
    source: str | Path,
    *,
    out_dir: str | Path | None = None,
    transform: str = "kartik",
    suffix: str = "",
    ext: str = ".mp4",
) -> Path:
    """Build an output path that is clearly *not* the original.

    Naming convention: ``<stem>.<transform><suffix>.<ext>``; if it already
    exists a numeric tail is added instead of overwriting.
    """
    src = Path(source).expanduser()
    base = Path(out_dir).expanduser() if out_dir else src.parent
    base.mkdir(parents=True, exist_ok=True)
    stem = _safe_stem(src.stem)
    ext = ext if ext.startswith(".") else f".{ext}"
    candidate = base / f"{stem}.{transform}{suffix}{ext}"
    if not candidate.exists():
        return candidate
    for i in range(2, 1000):
        candidate = base / f"{stem}.{transform}{suffix}-{i:03d}{ext}"
        if not candidate.exists():
            return candidate
    raise StorageError(f"could not allocate a unique output name in {base} for {stem}")


def _safe_stem(stem: str) -> str:
    cleaned = "".join(ch if (ch.isalnum() or ch in " ._-") else "_" for ch in stem).strip() or "media"
    return cleaned[:80]


class Workspace:
    """Temporary cache + original-file guard for one job.

    Usage::

        with Workspace(cache_dir) as ws:
            tmp = ws.temp("segment.wav")
            ...
        # cache removed on exit, originals verified untouched
    """

    def __init__(self, cache_dir: str | Path | None = None, *, keep_temp: bool = False) -> None:
        root = cache_dir or os.environ.get("KARTIK_CACHE_DIR") or Path.home() / ".cache" / "kartik-studio"
        self.root = Path(root).expanduser()
        self.root.mkdir(parents=True, exist_ok=True)
        self.session = self.root / f"job-{int(time.time())}-{os.getpid()}"
        self.session.mkdir(parents=True, exist_ok=True)
        self.keep_temp = keep_temp
        self._stamps: dict[str, FileStamp] = {}
        self._created: list[Path] = []

    # -- temp files ---------------------------------------------------------
    def temp(self, name: str, *, track: bool = True) -> Path:
        p = self.session / _safe_stem(Path(name).name)
        p.parent.mkdir(parents=True, exist_ok=True)
        if track:
            self._created.append(p)
        return p

    def sub(self, name: str) -> Path:
        p = self.session / _safe_stem(name)
        p.mkdir(parents=True, exist_ok=True)
        return p

    # -- original guard -----------------------------------------------------
    def protect(self, path: str | Path) -> FileStamp:
        """Record the input's fingerprint; :meth:`verify` proves it survived."""
        s = stamp(path)
        self._stamps[s.path] = s
        return s

    def verify(self) -> None:
        for original, before in self._stamps.items():
            p = Path(original)
            if not p.exists():
                raise MediaError(f"original file disappeared during processing: {original}")
            st = p.stat()
            if st.st_size != before.size_bytes:
                raise MediaError(
                    f"original file was modified during processing: {original} "
                    f"({fmt_bytes(before.size_bytes)} -> {fmt_bytes(st.st_size)})"
                )
            if before.sha256:
                now = sha256_file(p)
                if now != before.sha256:
                    raise MediaError(f"original file content changed during processing: {original}")

    # -- lifecycle ----------------------------------------------------------
    def close(self) -> None:
        try:
            self.verify()
        finally:
            if not self.keep_temp and self.session.exists():
                shutil.rmtree(self.session, ignore_errors=True)

    def __enter__(self) -> "Workspace":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001
        self.close()


def copy_streamed(src: str | Path, dst: str | Path, *, chunk: int = 1 << 20, cancel=None, on_progress=None) -> dict:
    """Copy a file with progress + cancellation, never touching the source.

    Used by the "Save to device" workflow so behaviour matches the Android
    implementation (bounded buffer, cancellable, integrity-checked).
    """
    src, dst = Path(src).expanduser(), Path(dst).expanduser()
    require_input(src)
    size = src.stat().st_size
    ensure_space(dst.parent or Path.cwd(), size * 2)
    dst.parent.mkdir(parents=True, exist_ok=True)
    done = 0
    digest = hashlib.sha256()
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while True:
            if cancel is not None and cancel.is_set():
                fout.close()
                dst.unlink(missing_ok=True)
                raise MediaError("save cancelled; partial output removed")
            block = fin.read(chunk)
            if not block:
                break
            digest.update(block)
            fout.write(block)
            done += len(block)
            if on_progress is not None and size:
                on_progress(min(done / size, 1.0))
    return {
        "source": str(src),
        "destination": str(dst),
        "size_bytes": size,
        "sha256": digest.hexdigest(),
        "source_sha256": sha256_file(src),
        "verified": digest.hexdigest() == sha256_file(dst),
    }
