"""Shared fixtures.

Everything the tests analyse is *generated here* with synthetic content, so the
suite never needs someone else's video and never touches the network.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from kartik import ffmpeg as ff


@pytest.fixture(scope="session")
def ffmpeg_exe() -> str:
    return ff.find_ffmpeg()


def _run(args: list[str]) -> None:
    res = subprocess.run([ff.find_ffmpeg(), "-hide_banner", "-nostdin", "-loglevel", "error", *args],
                         capture_output=True, text=True, timeout=600, check=False)
    if res.returncode != 0:
        raise RuntimeError(f"fixture build failed: {res.stderr[-800:]}")


@pytest.fixture(scope="session")
def clip(tmp_path_factory) -> Path:
    """6 s 640x360/25 fps clip: tone + 50 Hz mains hum + broadband noise."""
    out = tmp_path_factory.mktemp("media") / "talk.mp4"
    _run([
        "-y",
        "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=6",
        "-f", "lavfi", "-i", "sine=frequency=220:duration=6",
        "-f", "lavfi", "-i", "aevalsrc='0.18*sin(2*PI*50*t)+0.05*random(0)-0.025*sin(2*PI*100*t)':d=6:s=48000",
        "-filter_complex", "[1:a][2:a]amix=inputs=2:duration=longest:weights=0.4 1.0[a]",
        "-map", "0:v:0", "-map", "[a]",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", "-shortest", str(out),
    ])
    return out


@pytest.fixture(scope="session")
def cut_clip(tmp_path_factory) -> Path:
    """4 s clip with one hard cut (red -> blue) plus gated speech-like bursts."""
    out = tmp_path_factory.mktemp("media") / "cuts.mp4"
    _run([
        "-y",
        "-f", "lavfi", "-i", "color=c=red:s=320x180:r=25:d=2",
        "-f", "lavfi", "-i", "color=c=blue:s=320x180:r=25:d=2",
        "-f", "lavfi", "-i", "sine=frequency=1000:duration=4",
        "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono",
        "-filter_complex",
        "[0:v][1:v]concat=n=2:v=1:a=0[v];"
        "[2:a][3:a]amix=inputs=2:duration=first:weights=1.0 0.0,"
        "volume=enable='between(t,0.3,1.4)+between(t,1.8,3.1)':volume=1,"
        "volume=enable='not(between(t,0.3,1.4)+between(t,1.8,3.1))':volume=0.001[a]",
        "-map", "[v]", "-map", "[a]",
        "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "128k", str(out),
    ])
    return out


@pytest.fixture(scope="session")
def song(tmp_path_factory) -> Path:
    """A 'third-party' reference recording used only as library material."""
    out = tmp_path_factory.mktemp("refs") / "reference_song.m4a"
    _run([
        "-y", "-f", "lavfi",
        "-i", "aevalsrc='0.5*sin(2*PI*330*t)+0.3*sin(2*PI*495*t)+0.2*sin(2*PI*660*t)':d=14:s=44100",
        "-c:a", "aac", "-b:a", "160k", str(out),
    ])
    return out


@pytest.fixture(scope="session")
def quiet_clip(tmp_path_factory) -> Path:
    """Video with no audio stream at all."""
    out = tmp_path_factory.mktemp("media") / "silent.mp4"
    _run([
        "-y", "-f", "lavfi", "-i", "smptebars=size=320x180:rate=25:duration=2",
        "-c:v", "libx264", "-preset", "ultrafast", "-an", str(out),
    ])
    return out


@pytest.fixture
def library(tmp_path, song) -> Path:
    """Reference library with a licence sidecar (as the user would supply)."""
    d = tmp_path / "my-rights-library"
    d.mkdir()
    (d / song.name).write_bytes(song.read_bytes())
    (d / (song.name + ".rights.json")).write_text(
        json.dumps({"title": "Test bed", "owner": "Fixture Records", "licence": "CC0",
                    "acquired": "generated for this test", "notes": "synthetic tone, not real music"}),
        encoding="utf-8",
    )
    return d


@pytest.fixture
def hindi_srt(tmp_path) -> Path:
    p = tmp_path / "hi.srt"
    p.write_text(
        "1\n00:00:01,000 --> 00:00:03,500\nनमस्ते दोस्तों, कैसे हैं आप?\n\n"
        "2\n00:00:03,600 --> 00:00:06,000\nआज हम वीडियो संपादन सीखेंगे\n\n"
        "3\n00:00:06,200 --> 00:00:08,000\nYeh hai mixed English line\n",
        encoding="utf-8",
    )
    return p


@pytest.fixture
def messy_srt(tmp_path) -> Path:
    p = tmp_path / "messy.srt"
    p.write_text(
        "1\n00:00:00,000 --> 00:00:00,300\nShort.\n\n"
        "2\n00:00:00,200 --> 00:00:09,000\n"
        + " ".join(["word"] * 90)
        + "\n\n3\n00:00:09,500 --> 00:00:10,000\nTail\n",
        encoding="utf-8",
    )
    return p


# ---------------------------------------------------------------------------
# fixtures for the video-processing features
# ---------------------------------------------------------------------------

def _moving_scene_bytes(width: int, height: int, frames: int) -> bytes:
    """A synthetic scene in which *everything* moves.

    A scrolling gradient, a travelling bright block and a per-frame texture
    give every pixel a changing value.  The texture matters: real footage is
    never perfectly smooth, and a detector that only works on a flat
    gradient would be no use.
    """
    import numpy as np

    yy, xx = np.mgrid[0:height, 0:width]
    out = bytearray()
    rng = np.random.default_rng(20260101)
    for i in range(frames):
        phase = i * 2.0
        r = 90 + 70 * np.sin((xx + phase) / 55.0)
        g = 90 + 70 * np.sin((yy + phase * 1.3) / 47.0)
        b = 90 + 70 * np.sin(((xx + yy) + phase * 0.7) / 61.0)
        # Fine texture that changes every frame.  Real sensor noise and
        # compression noise are spatially correlated, so the texture is
        # smoothed rather than pure per-pixel white noise.
        tex = rng.normal(0.0, 30.0, size=(height // 4 + 1, width // 4 + 1))
        tex = np.kron(tex, np.ones((4, 4)))[:height, :width]
        r = r + tex
        g = g + tex * 0.85
        b = b + tex * 0.7
        # A bright block travelling across the frame.
        bx = int((i * 7) % max(1, width - 120))
        by = int((i * 3) % max(1, height - 90))
        r[by:by + 90, bx:bx + 120] = 235
        g[by:by + 90, bx:bx + 120] = 225
        b[by:by + 90, bx:bx + 120] = 210
        frame = np.stack([r, g, b], axis=-1).clip(0, 255).astype("uint8")
        out += frame.tobytes()
    return bytes(out)


def _make_moving_clip(dst: Path, ffmpeg_exe: str, *, width: int = 640, height: int = 360,
                      frames: int = 150, fps: int = 25) -> Path:
    """Write a synthetic clip whose whole picture moves."""
    raw = _moving_scene_bytes(width, height, frames)
    subprocess.run(
        [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}", "-r", str(fps),
         "-i", "-",
         "-f", "lavfi", "-i", f"sine=frequency=220:sample_rate=48000:duration={frames / fps}",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-ac", "1", "-shortest", str(dst)],
        input=raw, check=True, capture_output=True,
    )
    return dst


def _burn_mark(src: Path, dst: Path, ffmpeg_exe: str, text: str, *, position: str,
               alpha: float = 1.0, width: int = 640, height: int = 360) -> Path:
    """Draw a text mark onto every frame of *src* and write the result to *dst*.

    The mark is composited with PIL so it is a real, opaque (or semi
    transparent) overlay - exactly what the detector has to find.
    """
    from PIL import Image, ImageDraw, ImageFont

    font_path = None
    for cand in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if Path(cand).is_file():
            font_path = cand
            break
    font = ImageFont.truetype(font_path, 26) if font_path else ImageFont.load_default()

    raw = subprocess.run(
        [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-i", str(src),
         "-vf", f"scale={width}:{height}", "-pix_fmt", "rgb24", "-f", "rawvideo", "-"],
        capture_output=True, check=True,
    ).stdout
    frame_bytes = width * height * 3
    n = len(raw) // frame_bytes

    box = ImageDraw.Draw(Image.new("RGB", (1, 1))).textbbox((0, 0), text, font=font)
    tw, th = box[2] - box[0], box[3] - box[1]
    if position == "bottom-right":
        x, y = width - tw - 24, height - th - 24
    elif position == "bottom-left":
        x, y = 24, height - th - 24
    elif position == "top-right":
        x, y = width - tw - 24, 24
    elif position == "top-left":
        x, y = 24, 24
    elif position == "center":
        x, y = (width - tw) // 2, (height - th) // 2
    else:
        raise ValueError(position)

    from PIL import Image as PILImage

    frames = bytearray()
    for i in range(n):
        img = PILImage.frombytes("RGB", (width, height), raw[i * frame_bytes:(i + 1) * frame_bytes])
        layer = PILImage.new("RGBA", (width, height), (0, 0, 0, 0))
        d = ImageDraw.Draw(layer)
        d.text((x - box[0], y - box[1]), text, font=font, fill=(255, 255, 255, int(255 * alpha)))
        img = PILImage.alpha_composite(img.convert("RGBA"), layer).convert("RGB")
        frames += img.tobytes()

    subprocess.run(
        [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-y",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
         "-i", "-", "-i", str(src),
         "-map", "0:v", "-map", "1:a?",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "copy", "-shortest", str(dst)],
        input=bytes(frames), check=True, capture_output=True,
    )
    return dst


@pytest.fixture(scope="session")
def moving_clip(tmp_path_factory, ffmpeg_exe) -> Path:
    """6 s of a scene where every pixel moves."""
    out = tmp_path_factory.mktemp("media") / "moving.mp4"
    if not out.exists():
        _make_moving_clip(out, ffmpeg_exe)
    return out


@pytest.fixture(scope="session")
def marked_clip(tmp_path_factory, moving_clip, ffmpeg_exe) -> Path:
    """A moving scene with an opaque 'SAMPLE' mark in the bottom-right."""
    out = tmp_path_factory.mktemp("media") / "marked_br.mp4"
    if not out.exists():
        _burn_mark(moving_clip, out, ffmpeg_exe, "SAMPLE", position="bottom-right")
    return out


@pytest.fixture(scope="session")
def marked_clip_tl(tmp_path_factory, moving_clip, ffmpeg_exe) -> Path:
    """A moving scene with an opaque mark in the top-left."""
    out = tmp_path_factory.mktemp("media") / "marked_tl.mp4"
    if not out.exists():
        _burn_mark(moving_clip, out, ffmpeg_exe, "DEMO", position="top-left")
    return out


@pytest.fixture(scope="session")
def marked_clip_center(tmp_path_factory, moving_clip, ffmpeg_exe) -> Path:
    """A moving scene with a semi-transparent mark in the centre."""
    out = tmp_path_factory.mktemp("media") / "marked_center.mp4"
    if not out.exists():
        _burn_mark(moving_clip, out, ffmpeg_exe, "PREVIEW", position="center", alpha=0.55)
    return out


@pytest.fixture(scope="session")
def marked_clip_tiny(tmp_path_factory, moving_clip, ffmpeg_exe) -> Path:
    """A moving scene with a small mark in the bottom-right corner."""
    out = tmp_path_factory.mktemp("media") / "marked_tiny.mp4"
    if not out.exists():
        _burn_mark(moving_clip, out, ffmpeg_exe, "TM", position="bottom-right")
    return out


@pytest.fixture(scope="session")
def separate_tracks(tmp_path_factory, ffmpeg_exe) -> Path:
    """A video with a dialogue track (stream 0) and a music bed (stream 1)."""
    out = tmp_path_factory.mktemp("media") / "two_audio.mp4"
    if not out.exists():
        subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25:duration=6",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=6",
             "-f", "lavfi", "-i", "sine=frequency=110:sample_rate=48000:duration=6",
             "-map", "0:v", "-map", "1:a", "-map", "2:a",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-c:a", "aac", "-ac", "1", str(out)],
            check=True, capture_output=True,
        )
    return out


@pytest.fixture(scope="session")
def flat_video(tmp_path_factory, ffmpeg_exe) -> Path:
    """A completely static shot - no temporal evidence for a detector."""
    out = tmp_path_factory.mktemp("media") / "flat.mp4"
    if not out.exists():
        subprocess.run(
            [ffmpeg_exe, "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", "color=c=gray:s=320x180:r=25:d=4",
             "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
             "-an", str(out)],
            check=True, capture_output=True,
        )
    return out
