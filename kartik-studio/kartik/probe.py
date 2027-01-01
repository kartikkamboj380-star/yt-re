"""Media inspection: container metadata via ffmpeg, plus a dependency-free
structural check of MP4/MOV (ISO BMFF) and Matroska/WebM containers.

Why a hand-written box walker?  Because the sandbox and many CI images only
carry ``ffmpeg`` (no ``ffprobe``), and because integrity findings such as
"``moov`` is missing", "the file is truncated", or "this track is encrypted"
must be reported from the container itself rather than guessed from a decode
error.  It also gives us the honest DRM signal we need to *refuse* protected
media instead of trying to work around it.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterator

from . import ffmpeg as ff
from .errors import MediaError, ProtectedMediaError
from .policy import assert_local_input
from .workspace import require_input, fmt_bytes, stamp

# ISO BMFF boxes that contain other boxes (as opposed to raw payload).
_CONTAINER_BOXES = {
    b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"udta", b"mvex",
    b"moof", b"traf", b"mfra", b"meta", b"iinf", b"iprp", b"ipco", b"ipro",
    b"xml ", b"uuid",
}
# Encryption / rights signalling per ISO/IEC 23001-7 (Common Encryption).
_ENCRYPTION_BOXES = {b"sinf", b"schm", b"encv", b"encv", b"senc", b"saiz", b"saio", b"pssh", b"frma"}
_TOP_LEVEL_ORDER = (b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"moof", b"mfra")


@dataclass
class Stream:
    index: int
    kind: str
    codec: str = ""
    profile: str = ""
    width: int = 0
    height: int = 0
    dar: str = ""
    fps: float = 0.0
    pix_fmt: str = ""
    sample_rate: int = 0
    channels: int = 0
    channel_layout: str = ""
    bit_rate_kbps: float = 0.0
    language: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class ContainerCheck:
    """Outcome of the structural container walk."""

    format: str
    ok: bool = True
    findings: list[dict] = field(default_factory=list)
    protected: bool = False
    faststart: bool | None = None
    boxes: list[str] = field(default_factory=list)
    declared_end: int = 0

    def add(self, code: str, severity: str, message: str) -> None:
        self.findings.append({"code": code, "severity": severity, "message": message})
        if severity in ("error", "critical"):
            self.ok = False

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class MediaInfo:
    path: str
    size_bytes: int
    sha256: str
    container: str = ""
    duration: float = 0.0
    bit_rate_kbps: float = 0.0
    streams: list[Stream] = field(default_factory=list)
    tags: dict[str, str] = field(default_factory=dict)
    integrity: ContainerCheck | None = None
    raw_input_lines: list[str] = field(default_factory=list)

    @property
    def video(self) -> Stream | None:
        return next((s for s in self.streams if s.kind == "video"), None)

    @property
    def audio(self) -> Stream | None:
        return next((s for s in self.streams if s.kind == "audio"), None)

    def resolution(self) -> str:
        v = self.video
        return f"{v.width}x{v.height}" if v and v.width else "n/a"

    def aspect(self) -> str:
        v = self.video
        if v and v.dar:
            return v.dar
        if v and v.width and v.height:
            return _ratio(v.width / v.height)
        return "n/a"

    def duration_text(self) -> str:
        return ff.format_hms(self.duration)

    def as_dict(self) -> dict:
        out = asdict(self)
        out["streams"] = [s.as_dict() for s in self.streams]
        out["integrity"] = self.integrity.as_dict() if self.integrity else None
        out["duration_text"] = self.duration_text()
        out["resolution"] = self.resolution()
        out["aspect"] = self.aspect()
        # convenience views on the primary streams (the raw list stays too)
        out["video"] = self.video.as_dict() if self.video else None
        out["audio"] = self.audio.as_dict() if self.audio else None
        out.pop("raw_input_lines", None)
        return out


def _ratio(value: float) -> str:
    known = {1.7778: "16:9", 1.6: "16:10", 1.3333: "4:3", 2.39: "2.39:1", 2.0: "2:1", 1.85: "1.85:1", 1.0: "1:1", 0.5625: "9:16"}
    best = min(known, key=lambda k: abs(k - value))
    if abs(known[best] - value) < 0.02:
        return known[best]
    return f"{value:.3f}:1"


# ---------------------------------------------------------------------------
# ffmpeg side
# ---------------------------------------------------------------------------

_DURATION_RE = re.compile(r"Duration:\s*(\d+:\d{2}:\d{2}(?:\.\d+)?|N/A)")
_STREAM_RE = re.compile(r"^\s*Stream\s*#(\d+):(\d+)")
_BITRATE_RE = re.compile(r"bitrate:\s*([\d.]+)\s*kb/s")
_DAR_RE = re.compile(r"DAR\s+(\d+:\d+)")
_FPS_RE = re.compile(r"([\d.]+)\s*fps,")
_RATE_RE = re.compile(r"(\d{4,6})\s*Hz")
_CHANNEL_LAYOUTS = "mono|stereo|2.1|3.0|4.0|5.0|5.1|7.1|unknown"


def probe(path: str | Path, *, check_integrity: bool = True) -> MediaInfo:
    """Read container metadata without decoding frames."""
    assert_local_input(str(path))
    p = require_input(path)
    res = ff.capture(["-i", str(p)], timeout=90)
    text = (res.stderr or "") + (res.stdout or "")
    info = MediaInfo(path=str(p), size_bytes=p.stat().st_size, sha256="", raw_input_lines=text.splitlines()[:80])
    st = stamp(p, hash_file=False)
    info.sha256 = ""  # hashing large media by default is wasteful; callers opt in
    _ = st

    m = _DURATION_RE.search(text)
    if m:
        info.duration = ff.parse_hms(m.group(1)) or 0.0
    info.bit_rate_kbps = float(_BITRATE_RE.search(text).group(1)) if _BITRATE_RE.search(text) else 0.0

    for line in text.splitlines():
        sm = _STREAM_RE.match(line)
        if not sm:
            continue
        stream = Stream(index=int(sm.group(2)), kind="unknown", language=(re.search(r"\((\w{3})\)", line) or [None, ""])[1])
        if " Video: " in line:
            stream.kind = "video"
            stream.codec = _codec_after(line, " Video: ")
            dim = re.search(r"(\d{2,5})x(\d{2,5})", line)
            if dim:
                stream.width, stream.height = int(dim.group(1)), int(dim.group(2))
            dm = _DAR_RE.search(line)
            if dm:
                stream.dar = dm.group(1)
            fm = _FPS_RE.search(line)
            if fm:
                stream.fps = float(fm.group(1))
            pm = re.search(r",\s*([a-z0-9_]+(?:\([^)]*\))?)\s*,\s*\d{2,5}x\d{2,5}", line)
            if pm:
                stream.pix_fmt = pm.group(1).split("(")[0]
        elif " Audio: " in line:
            stream.kind = "audio"
            stream.codec = _codec_after(line, " Audio: ")
            hm = _RATE_RE.search(line)
            if hm:
                stream.sample_rate = int(hm.group(1))
            layout = re.search(rf",\s*({_CHANNEL_LAYOUTS})(?:\(|,)", line)
            if layout:
                stream.channel_layout = layout.group(1)
                stream.channels = {"mono": 1, "stereo": 2, "2.1": 3, "3.0": 3, "4.0": 4, "5.0": 5, "5.1": 6, "7.1": 8}.get(
                    layout.group(1), 0
                )
        elif " Subtitle: " in line:
            stream.kind = "subtitle"
            stream.codec = _codec_after(line, " Subtitle: ")
        else:
            continue
        bm = _BITRATE_RE.search(line)
        if bm:
            stream.bit_rate_kbps = float(bm.group(1))
        info.streams.append(stream)

    info.container = _guess_container(p, text)
    if check_integrity:
        info.integrity = check_container(p)
    return info


def _codec_after(line: str, marker: str) -> str:
    tail = line.split(marker, 1)[1] if marker in line else ""
    head = tail.split(",")[0].strip()
    return head.split(" ")[0]


def _guess_container(path: Path, text: str) -> str:
    m = re.search(r"Input #0,\s*([A-Za-z0-9_,\.]+),", text)
    if m:
        return m.group(1).split(",")[0]
    return path.suffix.lower().lstrip(".") or "unknown"


def count_frames(path: str | Path, *, decode: bool = False, duration_hint: float | None = None) -> dict:
    """Count packets (fast) or decoded frames (slower) to expose VFR/truncation.

    ``decode=True`` reads the whole video stream: only do that for short clips,
    which is why the quality review keeps it behind ``--deep``.
    """
    p = require_input(path)
    dur = duration_hint if duration_hint is not None else probe(p, check_integrity=False).duration
    args = ["-i", str(p), "-map", "0:v:0"]
    if decode:
        args += ["-f", "null", "-"]
    else:
        args += ["-c", "copy", "-f", "null", "-"]
    text = ff.run(args, duration=dur or None)
    m = re.findall(r"frame=\s*(\d+)", text)
    frames = int(m[-1]) if m else 0
    out = {"frames": frames, "method": "decode" if decode else "demux", "duration": dur}
    if dur and frames:
        out["measured_fps"] = round(frames / dur, 4)
    return out


def extract_pcm(path: str | Path, *, sample_rate: int = 16000, limit_seconds: float | None = 600.0) -> "object":
    """Decode audio to mono float32 numpy, bounded by ``limit_seconds``.

    Bounded on purpose: an hour of 48 kHz stereo float audio would be ~1.3 GB,
    which is exactly the failure mode we must avoid on low-memory devices.
    """
    import numpy as np

    p = require_input(path)
    args = ["-v", "error", "-i", str(p), "-map", "0:a:0", "-ac", "1", "-ar", str(sample_rate), "-f", "f32le"]
    if limit_seconds:
        args += ["-t", f"{limit_seconds:.3f}"]
    args += ["-"]
    cmd = [ff.find_ffmpeg(), *("-hide_banner", "-nostdin"), *[str(a) for a in args]]
    import subprocess

    proc = subprocess.run(cmd, capture_output=True, timeout=900, check=False)
    if proc.returncode != 0 and not proc.stdout:
        raise MediaError(f"could not decode audio from {p.name}: {proc.stderr.decode()[-400:].strip()}")
    samples = np.frombuffer(proc.stdout, dtype="<f4").astype(np.float32)
    if samples.size == 0:
        raise MediaError(f"{p.name} has no decodable audio track")
    return samples


def has_audio(path: str | Path) -> bool:
    info = probe(path, check_integrity=False)
    return info.audio is not None


def summary_lines(info: MediaInfo) -> list[str]:
    lines = [
        f"file        : {Path(info.path).name}",
        f"container   : {info.container}",
        f"size        : {fmt_bytes(info.size_bytes)}",
        f"duration    : {info.duration_text()} ({info.duration:.3f} s)",
        f"overall rate: {info.bit_rate_kbps:.0f} kb/s",
    ]
    for s in info.streams:
        if s.kind == "video":
            bits = [f"video #{s.index}", s.codec, f"{s.width}x{s.height}", f"DAR {s.dar or _ratio(s.width / s.height if s.height else 0)}"]
            if s.fps:
                bits.append(f"{s.fps:g} fps")
            if s.pix_fmt:
                bits.append(s.pix_fmt)
            if s.bit_rate_kbps:
                bits.append(f"{s.bit_rate_kbps:.0f} kb/s")
            lines.append("            - " + ", ".join(b for b in bits if b))
        elif s.kind == "audio":
            bits = [f"audio #{s.index}", s.codec]
            if s.sample_rate:
                bits.append(f"{s.sample_rate} Hz")
            if s.channel_layout:
                bits.append(s.channel_layout)
            if s.bit_rate_kbps:
                bits.append(f"{s.bit_rate_kbps:.0f} kb/s")
            lines.append("            - " + ", ".join(b for b in bits if b))
        else:
            lines.append(f"            - subtitle #{s.index} ({s.codec})")
    if info.audio is None:
        lines.append("audio       : NONE TRACK PRESENT")
    if info.video is None:
        lines.append("video       : NONE TRACK PRESENT")
    if info.integrity:
        lines.append(f"integrity   : {'ok' if info.integrity.ok else 'PROBLEMS'} ({info.integrity.format})")
        for f_ in info.integrity.findings:
            lines.append(f"            ! {f_['severity']}: {f_['message']}")
    return lines


# ---------------------------------------------------------------------------
# structural checks (pure Python)
# ---------------------------------------------------------------------------

def iter_bmff_boxes(data: bytes, start: int, end: int, depth: int = 0, path: str = "") -> Iterator[tuple[str, int, int, int]]:
    """Yield ``(path, offset, size, depth)`` for every box in an ISO BMFF blob."""
    pos = start
    while pos + 8 <= end:
        size = int.from_bytes(data[pos : pos + 4], "big")
        typ = data[pos + 4 : pos + 8]
        header = 8
        if size == 1:
            if pos + 16 > end:
                yield (f"{path}/{_name(typ)}", pos, 0, depth)
                return
            size = int.from_bytes(data[pos + 8 : pos + 16], "big")
            header = 16
        elif size == 0:  # box extends to end of file
            size = end - pos
        name = _name(typ)
        yield (f"{path}/{name}", pos, size, depth)
        if size < header:
            return
        if typ in _CONTAINER_BOXES:
            yield from iter_bmff_boxes(data, pos + header, min(pos + size, end), depth + 1, f"{path}/{name}")
        pos += size


def _name(typ: bytes) -> str:
    try:
        text = typ.decode("latin-1")
    except UnicodeDecodeError:  # pragma: no cover
        return "?" * 4
    return "".join(ch if ch.isprintable() else "?" for ch in text)


def check_container(path: str | Path) -> ContainerCheck:
    """Walk the container structure and report integrity/protection findings."""
    p = require_input(path)
    suffix = p.suffix.lower()
    with open(p, "rb") as fh:
        head = fh.read(64)
    if head[:4] == b"\x1a\x45\xdf\xa3" or suffix in (".mkv", ".webm", ".mka"):
        return _check_ebml(p, "matroska/webm")
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return _check_bmff(p)
    if head[4:8] in (b"moov", b"mdat", b"free", b"wide", b"moof"):
        return _check_bmff(p)
    return _check_guess(p, suffix)


def _check_bmff(p: Path) -> ContainerCheck:
    check = ContainerCheck(format="mp4/mov")
    size = p.stat().st_size
    window = min(size, 128 * 1024 * 1024)  # bounded read for structure + mdat start
    with open(p, "rb") as fh:
        data = fh.read(window)
    top = [b for b in iter_bmff_boxes(data, 0, len(data)) if b[3] == 0]
    if not top:
        check.add("structure", "error", "no parseable top-level ISO BMFF boxes")
        return check
    names = [Path(b[0]).name for b in top]
    check.boxes = names[:32]
    moov = [b for b in top if Path(b[0]).name == "moov"]
    mdat = [b for b in top if Path(b[0]).name == "mdat"]
    if moov:
        check.faststart = moov[0][1] < (mdat[0][1] if mdat else 1 << 62)
    else:
        check.add("missing_moov", "error", "no 'moov' box found: the track index is absent, so the file cannot be played or edited")
    if not mdat:
        check.add("missing_mdat", "error", "no 'mdat' box found: media payload is absent")

    declared_end = 0
    for box_path, offset, box_size, _depth in top:
        if box_size <= 0:
            check.add("bad_box", "error", f"box {Path(box_path).name} at offset {offset} declares an invalid size")
            break
        if offset + box_size > size:
            check.add(
                "truncated",
                "error",
                f"box {Path(box_path).name} at offset {offset} declares {box_size} bytes but only "
                f"{max(0, size - offset)} remain in the file ({fmt_bytes(size)}) - truncated download or interrupted write",
            )
        declared_end = max(declared_end, offset + box_size)
    check.declared_end = min(declared_end, size)
    if 0 < declared_end < size - 8:
        check.add("extra_bytes", "warning", f"{fmt_bytes(size - declared_end)} of trailing data after the last box")

    for box_path, offset, box_size, depth in iter_bmff_boxes(data, 0, len(data)):
        name = Path(box_path).name
        if name in { _name(b) for b in _ENCRYPTION_BOXES }:
            check.protected = True
            check.add(
                "protected_media",
                "critical",
                f"ISO common-encryption box '{name}' present: this media is DRM/encrypted "
                "and Kartik Studio will not attempt to decrypt, bypass, or re-encode it",
            )
            break
    if window < size:
        check.add("partial_scan", "info", f"structure scan covered the first {fmt_bytes(window)} of {fmt_bytes(size)}")
    return check


def _check_ebml(p: Path, label: str) -> ContainerCheck:
    """Structural check for Matroska/WebM: key elements present, clusters complete."""
    check = ContainerCheck(format=label)
    size = p.stat().st_size
    with open(p, "rb") as fh:
        data = fh.read(min(size, 8 * 1024 * 1024))
    if data[:4] != b"\x1a\x45\xdf\xa3":
        check.add("structure", "error", "file does not start with an EBML header")
        return check

    ids = _ebml_scan(data, 0, min(len(data), 64 * 1024), limit=20)
    segment = next((e for e in ids if e[0] == 0x18538067), None)
    if segment is None:
        check.add("missing_segment", "error", "no Segment element: the file is not a readable Matroska stream")
        return check
    seg_off, seg_len = segment[1], segment[2]
    end = size if seg_len == -1 else min(seg_off + seg_len, size)
    check.declared_end = seg_off + seg_len if seg_len != -1 else size
    if seg_len != -1 and seg_off + seg_len > size:
        check.add("truncated", "error", f"Segment declares {fmt_bytes(seg_len)} but only {fmt_bytes(max(0, size - seg_off))} remain")

    inner = _ebml_scan(data, seg_off, min(end, len(data)), limit=200000)
    present = {e[0] for e in inner}
    if 0x1654AE6B not in present:  # Tracks
        check.add("missing_tracks", "error", "no Tracks element: codec/track information is absent")
    if 0x1549A966 not in present:  # Info
        check.add("missing_info", "warning", "no Info element: duration/timestamps cannot be read from the header")
    clusters = [e for e in inner if e[0] == 0x1F43B675]
    if not clusters:
        check.add("missing_cluster", "error", "no Cluster element: the file carries no media payload")
    else:
        _cid, last_off, last_len = clusters[-1]
        if last_len != -1 and last_off + last_len > size:
            check.add(
                "truncated",
                "error",
                f"final cluster at offset {last_off} declares {last_len} bytes but only "
                f"{max(0, size - last_off)} remain: interrupted write or truncated download",
            )
    if 0x1C53BB6B not in present and size > 64 * 1024:
        check.add("missing_cues", "info", "no Cues index: seeking will be slower on this file")
    if len(data) < size:
        check.add("partial_scan", "info", f"structure scan covered the first {fmt_bytes(len(data))} of {fmt_bytes(size)}")
    return check


def _ebml_scan(data: bytes, start: int, end: int, *, limit: int = 1000) -> list[tuple[int, int, int]]:
    """Return ``(id, payload_offset, declared_length)`` for top-level elements in a range."""
    out: list[tuple[int, int, int]] = []
    pos = start
    while pos < end and len(out) < limit:
        elem_id, after_id = _ebml_read_id(data, pos)
        length, after_len = _ebml_read_size(data, after_id)
        if elem_id is None or length is None:
            break
        out.append((elem_id, after_len, length))
        if length == -1:
            # Unknown size (live-streaming style): it runs to the end of the range.
            break
        pos = after_len + length
        if length <= 0:
            break
    return out


def _ebml_read_id(data: bytes, pos: int) -> tuple[int | None, int]:
    if pos >= len(data):
        return None, pos
    first = data[pos]
    for width in (1, 2, 3, 4):
        if first & (0x80 >> (width - 1)):
            if pos + width > len(data):
                return None, pos
            value = int.from_bytes(data[pos : pos + width], "big")
            return value, pos + width
    return None, pos


def _ebml_read_size(data: bytes, pos: int) -> tuple[int | None, int]:
    """Read an EBML vint.  Returns -1 for the 'unknown size' all-ones pattern."""
    if pos >= len(data):
        return None, pos
    first = data[pos]
    for width in range(1, 9):
        mask = 0x80 >> (width - 1)
        if first & mask:
            if pos + width > len(data):
                return None, pos
            raw = int.from_bytes(data[pos : pos + width], "big")
            bits = 7 * width  # EBML vint: the leading `width` bits (padding + marker) are not value bits
            value = raw & ((1 << bits) - 1)
            if value == (1 << bits) - 1:
                return -1, pos + width
            return value, pos + width
    return None, pos


def _check_guess(p: Path, suffix: str) -> ContainerCheck:
    check = ContainerCheck(format=suffix or "unknown")
    with open(p, "rb") as fh:
        magic = fh.read(12)
    if magic[4:8] in (b"AIFF", b"FORM") or magic[:4] == b"RIFF":
        return check
    if magic[:3] in (b"ID3", b"\xff\xfb\x54", b"\xff\xf3", b"\xff\xf2") or (magic[0] == 0xFF and (magic[1] & 0xE0) == 0xE0):
        return check
    if magic[:4] == b"OggS":
        return check
    if magic[:5] == b"fLaC" or magic[:4] == b"\x66\x4c\x61\x43":
        return check
    if magic[:4] == b"\x30\x26\xb2\x75":
        return check
    check.add(
        "unrecognised_container",
        "warning",
        f"not an MP4/MOV or Matroska/WebM container (magic: {magic[:8].hex()}); structural "
        "checks are limited for this format - rely on the decode-based checks instead",
    )
    return check
