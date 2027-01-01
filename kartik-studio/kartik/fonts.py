"""Font discovery and script coverage.

This module exists for one reason: the brief requires that Hindi (and other
scripts) must **not** be exported as broken square/tofu glyphs.  That can only
be guaranteed if the tool knows which Unicode codepoints a font actually
covers - so this module reads the font's ``cmap`` table directly instead of
guessing from the file name.

The parser handles the two subtable formats that matter in practice:

* **format 4** - segment mapping to codepoint ranges (BMP, the classic format);
* **format 12** - segmented coverage (full Unicode range).

Both TrueType (``.ttf``) and OpenType/CFF (``.otf``) fonts keep their glyph
mapping in a ``cmap`` table with the same layout, so one reader covers both.
Variable fonts (``.ttf`` with ``fvar``) work too: their default instance is
what the ``cmap`` describes.

No font is ever downloaded.  Fonts are found on the local filesystem only.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from pathlib import Path

#: Script name -> (first codepoint, last codepoint) inclusive.
SCRIPT_RANGES: dict[str, tuple[int, int]] = {
    "latin": (0x0020, 0x024F),
    "devanagari": (0x0900, 0x097F),
    "arabic": (0x0600, 0x06FF),
    "bengali": (0x0980, 0x09FF),
    "tamil": (0x0B80, 0x0BFF),
    "telugu": (0x0C00, 0x0C7F),
    "kannada": (0x0C80, 0x0CFF),
    "malayalam": (0x0D00, 0x0D7F),
    "gujarati": (0x0A80, 0x0AFF),
    "gurmukhi": (0x0A00, 0x0A7F),
    "thai": (0x0E00, 0x0E7F),
    "cjk": (0x4E00, 0x9FFF),
    "cyrillic": (0x0400, 0x04FF),
    "greek": (0x0370, 0x03FF),
}

#: Language code -> the script its captions are written in.
LANGUAGE_SCRIPT: dict[str, str] = {
    "hi": "devanagari",
    "hinglish": "devanagari",
    "en": "latin",
    "hinglish-latin": "latin",
}

#: Directories searched for fonts, in priority order.
FONT_DIRS: tuple[str, ...] = (
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    "~/.fonts",
    "~/.local/share/fonts",
    "C:/Windows/Fonts",
    "/Library/Fonts",
    "/System/Library/Fonts",
)


class FontError(Exception):
    """Raised when a font file cannot be parsed or does not cover a script."""


@dataclass
class FontInfo:
    """What we know about one font file."""

    path: str
    name: str = ""
    scripts: list[str] = field(default_factory=list)
    covered: int = 0
    error: str = ""

    def covers_script(self, script: str) -> bool:
        return script in self.scripts

    def as_dict(self) -> dict:
        return {
            "path": self.path,
            "name": self.name,
            "scripts": self.scripts,
            "covered_codepoints": self.covered,
            "error": self.error,
        }


# ---------------------------------------------------------------------------
# cmap parsing
# ---------------------------------------------------------------------------

def _read_cmap_table(data: bytes) -> tuple[int, int]:
    """Return (offset, length) of the 'cmap' table inside an sfnt file."""
    return _find_table(data, b"cmap")


def _find_table(data: bytes, wanted: bytes) -> tuple[int, int]:
    """Return (offset, length) of a table inside an sfnt file."""
    if len(data) < 12:
        raise FontError("file is too small to be a font")
    tag = data[:4]
    if tag not in (b"\x00\x01\x00\x00", b"OTTO", b"true", b"ttcf"):
        raise FontError(f"unsupported font signature {tag!r}")
    if tag == b"ttcf":
        # TrueType collection: use the first font in the collection.
        offset = struct.unpack(">I", data[12:16])[0]
        num_tables = struct.unpack(">H", data[offset + 4 : offset + 6])[0]
        dir_start = offset + 12
    else:
        num_tables = struct.unpack(">H", data[4:6])[0]
        dir_start = 12
    for i in range(num_tables):
        rec = dir_start + i * 16
        if rec + 16 > len(data):
            break
        name = data[rec : rec + 4]
        if name == wanted:
            off, length = struct.unpack(">II", data[rec + 8 : rec + 16])
            return off, length
    raise FontError(f"font has no {wanted.decode('ascii')} table")


#: The name-table record IDs that hold a font's family and style names.
_NAME_FAMILY = 1
_NAME_SUBFAMILY = 2
_NAME_FULL = 4
_NAME_POSTSCRIPT = 6


def _decode_name_record(raw: bytes, platform: int, encoding: int) -> str:
    """Decode one name-table string, given its platform and encoding."""
    try:
        # Platform 3 (Windows) and platform 0 (Unicode) use UTF-16BE for
        # encoding 1 and above; platform 1 (Macintosh) is single byte.
        if platform in (0, 3) and encoding in (0, 1, 2, 3, 4, 5, 6):
            body = raw[2:] if raw[:2] == b"\xfe\xff" else raw
            return body.decode("utf-16-be").strip("\x00").strip()
        return raw.decode("latin-1").strip()
    except (UnicodeDecodeError, LookupError):
        return ""


def font_family(path: str | Path) -> str:
    """The font's family name, as libass and other renderers know it.

    This matters because a renderer picks a font by *name*, not by file
    path.  Pointing libass at a directory of fonts is not enough - the
    caption style has to name the right family or it will fall back to a
    default font that has no glyphs for the script.
    """
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ""
    try:
        name_off, _ = _find_table(data, b"name")
    except FontError:
        return ""
    try:
        count, string_off = struct.unpack(">HH", data[name_off + 2 : name_off + 6])
    except struct.error:
        return ""
    best = ""
    for i in range(count):
        rec = name_off + 6 + i * 12
        if rec + 12 > len(data):
            break
        platform, encoding, _lang, name_id, length, offset = struct.unpack(
            ">HHHHHH", data[rec : rec + 12]
        )
        if name_id not in (_NAME_FAMILY, _NAME_FULL, _NAME_POSTSCRIPT):
            continue
        start = name_off + string_off + offset
        if start + length > len(data):
            continue
        value = _decode_name_record(data[start : start + length], platform, encoding)
        if not value:
            continue
        if name_id == _NAME_FAMILY:
            return value
        if not best:
            best = value
    return best


def _parse_format4(data: bytes, base: int) -> list[tuple[int, int]]:
    """Return the covered codepoint ranges of a format-4 subtable."""
    seg_x2 = struct.unpack(">H", data[base + 6 : base + 8])[0]
    seg = seg_x2 // 2
    end_start = base + 14
    start_start = end_start + seg_x2 + 2
    ranges: list[tuple[int, int]] = []
    for i in range(seg):
        end = struct.unpack(">H", data[end_start + i * 2 : end_start + i * 2 + 2])[0]
        start = struct.unpack(">H", data[start_start + i * 2 : start_start + i * 2 + 2])[0]
        if start > end:
            continue
        if start == 0xFFFF:
            continue
        ranges.append((start, end))
    return ranges


def _parse_format12(data: bytes, base: int) -> list[tuple[int, int]]:
    """Return the covered codepoint ranges of a format-12 subtable."""
    n_groups = struct.unpack(">I", data[base + 12 : base + 16])[0]
    ranges: list[tuple[int, int]] = []
    for i in range(n_groups):
        rec = base + 16 + i * 12
        start, end = struct.unpack(">II", data[rec : rec + 8])
        if start > end:
            continue
        ranges.append((start, end))
    return ranges


def _parse_format6(data: bytes, base: int) -> list[tuple[int, int]]:
    first, count = struct.unpack(">HH", data[base + 6 : base + 10])
    return [(first, first + count - 1)] if count else []


def covered_ranges(path: str | Path) -> list[tuple[int, int]]:
    """The Unicode codepoint ranges a font file covers."""
    data = Path(path).read_bytes()
    cmap_off, _ = _read_cmap_table(data)
    n = struct.unpack(">H", data[cmap_off + 2 : cmap_off + 4])[0]
    best: tuple[int, int] | None = None
    fallback: tuple[int, int] | None = None
    for i in range(n):
        rec = cmap_off + 4 + i * 8
        platform, encoding, sub_off = struct.unpack(">HHI", data[rec : rec + 8])
        base = cmap_off + sub_off
        if base + 4 > len(data):
            continue
        fmt = struct.unpack(">H", data[base : base + 2])[0]
        if fmt not in (4, 6, 12):
            continue
        # Prefer a full-Unicode subtable, then a BMP one.
        if fmt == 12 and best is None:
            best = (base, fmt)
        elif fmt == 4 and platform == 3 and fallback is None:
            fallback = (base, fmt)
        elif fmt == 4 and fallback is None:
            fallback = (base, fmt)
    chosen = best or fallback
    if chosen is None:
        raise FontError("font has no usable cmap subtable")
    base, fmt = chosen
    if fmt == 4:
        return _parse_format4(data, base)
    if fmt == 6:
        return _parse_format6(data, base)
    return _parse_format12(data, base)


def _in_ranges(cp: int, ranges: list[tuple[int, int]]) -> bool:
    for start, end in ranges:
        if start <= cp <= end:
            return True
        if cp < start:
            return False
    return False


def font_covers(path: str | Path, codepoint: int) -> bool:
    """True when the font has a glyph for this codepoint."""
    try:
        return _in_ranges(codepoint, covered_ranges(path))
    except (FontError, OSError, struct.error):
        return False


def font_covers_text(path: str | Path, text: str) -> list[str]:
    """The characters of *text* the font cannot render (as a sorted list)."""
    try:
        ranges = covered_ranges(path)
    except (FontError, OSError, struct.error):
        return sorted(set(text))
    missing: set[str] = set()
    for ch in text:
        if ch in ("\n", "\r", "\t", " "):
            continue
        cp = ord(ch)
        if not _in_ranges(cp, ranges):
            missing.add(ch)
    return sorted(missing)


def font_scripts(path: str | Path) -> list[str]:
    """The scripts a font file can render."""
    try:
        ranges = covered_ranges(path)
    except (FontError, OSError, struct.error):
        return []
    found: list[str] = []
    for script, (lo, hi) in SCRIPT_RANGES.items():
        # A script counts as supported when a reasonable slice of it is covered.
        probes = [cp for cp in range(lo, hi + 1) if _is_letter(cp)]
        if not probes:
            continue
        hits = sum(1 for cp in probes if _in_ranges(cp, ranges))
        if hits >= max(3, int(len(probes) * 0.25)):
            found.append(script)
    return found


def _is_letter(cp: int) -> bool:
    """Roughly 'this codepoint is a letter' - skips punctuation and digits."""
    ch = chr(cp)
    if ch.isalpha():
        return True
    # Devanagari combining marks and digits are not letters, but a font that
    # covers the consonants of a script is usable for it.
    return False


# ---------------------------------------------------------------------------
# discovery
# ---------------------------------------------------------------------------

def font_dirs(extra: str | Path | None = None) -> list[Path]:
    """Directories to search for fonts, in priority order."""
    dirs: list[Path] = []
    if extra:
        dirs.append(Path(extra).expanduser())
    for d in FONT_DIRS:
        dirs.append(Path(d).expanduser())
    # Python packages that ship fonts (e.g. fontpkg-noto-sans-devanagari).
    import site

    for base in list(site.getsitepackages()) + [site.getusersitepackages()]:
        p = Path(base)
        if p.is_dir():
            dirs.append(p)
            for child in sorted(p.glob("*")):
                if child.is_dir() and child.name.startswith(("fontpkg", "fonts", "font")):
                    dirs.append(child)
    return dirs


def available_fonts(extra_dir: str | Path | None = None) -> list[Path]:
    """Every font file found on this machine."""
    found: list[Path] = []
    seen: set[str] = set()
    for root in font_dirs(extra_dir):
        if not root.is_dir():
            continue
        try:
            for pattern in ("*.ttf", "*.otf", "*.ttc", "*.TTF", "*.OTF"):
                for p in root.rglob(pattern):
                    key = str(p)
                    if key in seen or not p.is_file():
                        continue
                    seen.add(key)
                    found.append(p)
        except (OSError, PermissionError):
            continue
    return sorted(found, key=lambda p: str(p).lower())


def describe_font(path: str | Path) -> FontInfo:
    """Inspect one font file."""
    p = Path(path)
    info = FontInfo(path=str(p), name=p.stem)
    try:
        ranges = covered_ranges(p)
        info.covered = sum(end - start + 1 for start, end in ranges)
        info.scripts = font_scripts(p)
    except (FontError, OSError, struct.error) as exc:
        info.error = str(exc)
    return info


def find_font(
    script: str,
    *,
    prefer: str | Path | None = None,
    extra_dir: str | Path | None = None,
) -> tuple[Path | None, str]:
    """Find a font that can render *script*.

    Returns ``(path, note)``; ``path`` is ``None`` when no suitable font is
    installed, and the note explains what to do about it.
    """
    if prefer:
        cand = Path(prefer).expanduser()
        if cand.is_file():
            if script in font_scripts(cand):
                return cand, "explicit font"
            return None, (
                f"the font {cand.name} does not contain {script} glyphs; "
                "point --font at a font that covers the script"
            )
        hits = [p for p in available_fonts(extra_dir) if p.stem.lower() == Path(prefer).stem.lower()]
        for h in hits:
            if script in font_scripts(h):
                return h, f"matched font name {prefer!r}"
        return None, f"no font named {prefer!r} with {script} glyphs was found on this machine"

    for p in available_fonts(extra_dir):
        if script in font_scripts(p):
            return p, f"{p.name} (covers {script})"
    return None, (
        f"no installed font covers the {script} script. Install one (for example "
        "'fonts-noto-devanagari' on Debian/Ubuntu, or 'pip install fontpkg-noto-sans-devanagari') "
        "and re-run; Kartik Studio refuses to write tofu boxes into an export."
    )


def scripts_in_text(text: str) -> list[str]:
    """Which scripts a piece of text uses."""
    used: list[str] = []
    for ch in text:
        cp = ord(ch)
        if ch.isspace() or not ch.isalpha():
            continue
        for script, (lo, hi) in SCRIPT_RANGES.items():
            if lo <= cp <= hi:
                if script not in used:
                    used.append(script)
                break
    return used


def missing_for_script(path: str | Path, text: str) -> list[str]:
    """Characters of *text* that this font cannot render."""
    return font_covers_text(path, text)


def font_dir_for(paths: list[Path]) -> Path | None:
    """A single directory containing all the given fonts (for libass fontsdir)."""
    dirs = {p.parent for p in paths if p.is_file()}
    if len(dirs) == 1:
        return next(iter(dirs))
    return None
