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
