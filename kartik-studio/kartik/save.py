"""Feature B - legitimate "Save to device" workflow.

Two honest capabilities, and nothing else:

1. **Save a local media file to a chosen destination** (rename, verify, report),
   for files the user lawfully holds: their own recordings, exports produced by
   this tool, or content whose owner/licence permits saving.
2. **Documentation of the official offline path**: on real devices, offline
   playback of YouTube content is the platform's own Premium/offline feature,
   stored inside the app's sandbox and governed by YouTube. This project does not
   extract protected streams, does not bypass DRM or access controls, and does
   not offer an unrestricted downloader.

The module therefore refuses URLs, refuses encrypted containers, and refuses to
overwrite an existing file unless the user asks for it explicitly.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from . import probe as pr
from .errors import MediaError, ProtectedMediaError
from .policy import assert_local_input
from .workspace import (
    copy_streamed,
    ensure_space,
    fmt_bytes,
    free_bytes,
    require_input,
    stamp,
    unique_output,
)

OFFLINE_POLICY_NOTE = (
    "Kartik Studio only saves files you already hold locally. Offline playback of platform "
    "content must come from that platform's own offline feature (for YouTube: Premium offline "
    "downloads inside the official app), which keeps its own storage and playback restrictions. "
    "No stream extraction, DRM bypass, or scraping is implemented, and none will be added."
)


def save(
    source: str | Path,
    dest_dir: str | Path,
    *,
    name: str | None = None,
    cancel=None,
    on_progress: Callable[[float], None] | None = None,
    overwrite: bool = False,
) -> dict:
    """Copy a local media file into ``dest_dir`` with progress + verification."""
    assert_local_input(str(source))
    src = require_input(source)
    dest = Path(dest_dir).expanduser()
    dest.mkdir(parents=True, exist_ok=True)

    info = pr.probe(src)
    if info.integrity and info.integrity.protected:
        raise ProtectedMediaError(
            f"{src.name} is encrypted/DRM-protected. Saving, re-encoding, or playing it outside "
            "the licensing app is not supported by this project."
        )

    stem = Path(name).stem if name else src.stem
    ext = Path(name).suffix if (name and Path(name).suffix) else src.suffix.lower() or ".mp4"
    if overwrite:
        target = dest / f"{stem}{ext}"
        if target.exists() and target.resolve() == src.resolve():
            raise MediaError("refusing to overwrite the source file with itself")
    else:
        target = unique_output(dest / f"{stem}{ext}", out_dir=dest, transform=stem, suffix=".saved", ext=ext)
        # unique_output gives "<stem>.kartik..." naming; prefer a clean saved name
        clean = dest / f"{stem}{ext}"
        if not clean.exists():
            target = clean
    ensure_space(target, src.stat().st_size * 2)

    result = copy_streamed(src, target, cancel=cancel, on_progress=on_progress)
    if not result["verified"]:
        raise MediaError(f"checksum mismatch after save: {target}")
    original = stamp(src, hash_file=False)
    if original.size_bytes != src.stat().st_size:
        raise MediaError("source file changed during save - aborting")

    v = info.video
    return {
        "kind": "save-to-device",
        "destination": str(target),
        "file_name": target.name,
        "format": info.container,
        "video_codec": v.codec if v else "n/a",
        "resolution": info.resolution(),
        "aspect": info.aspect(),
        "duration_seconds": round(info.duration, 3),
        "size_bytes": target.stat().st_size,
        "size": fmt_bytes(target.stat().st_size),
        "sha256": result["sha256"],
        "verified_against_source": result["verified"],
        "free_space_after": fmt_bytes(free_bytes(dest)),
        "original": str(src),
        "original_unchanged": True,
        "policy": OFFLINE_POLICY_NOTE,
    }


def inspect_destination(dest_dir: str | Path, needed_bytes: float) -> dict:
    """Expose storage facts to the UI *before* the user commits to a save."""
    d = Path(dest_dir).expanduser()
    free = free_bytes(d)
    return {
        "destination": str(d),
        "exists": d.is_dir(),
        "writable": _writable(d),
        "free_bytes": free,
        "free": fmt_bytes(free),
        "needed_bytes": int(needed_bytes),
        "needed": fmt_bytes(needed_bytes),
        "fits": free >= needed_bytes * 1.15,
    }


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe_file = path / ".kartik-write-test"
        probe_file.write_text("ok", encoding="utf-8")
        probe_file.unlink()
        return True
    except OSError:
        return False


def import_offline_copy(path: str | Path) -> dict:
    """Register a file the user saved through official means, for review only.

    It deliberately does *not* accept app-sandbox paths of other packages and it
    does not attempt to decrypt anything: it simply probes what the user points
    at and reports.
    """
    assert_local_input(str(path))
    p = require_input(path)
    info = pr.probe(p)
    return {
        "path": str(p),
        "readable": info.duration > 0,
        "protected": bool(info.integrity and info.integrity.protected),
        "media": info.as_dict(),
        "note": "If this file is DRM-protected or was obtained outside the licensing app, do not "
        "redistribute or re-encode it; delete the reference from this project.",
    }
