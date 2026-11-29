"""Sample files made on the fly, so the tests need no binary fixtures in git."""
import shutil
import struct
import subprocess
from pathlib import Path

import pytest


def needs(*programs: str) -> pytest.MarkDecorator:
    missing = [p for p in programs if shutil.which(p) is None]
    return pytest.mark.skipif(bool(missing), reason=f"needs {', '.join(missing)}")


def image(path: Path, width: int, height: int, bands: int = 3) -> Path:
    """A plain test image; with 4 bands it is fully transparent."""
    subprocess.run(["vips", "black", str(path), str(width), str(height), "--bands", str(bands)], check=True)
    return path


def phone_jpeg(path: Path, width: int, height: int, orientation: int) -> Path:
    """A JPEG stored `width`x`height` with a camera orientation tag, like a phone photo taken in portrait."""
    plain = image(path.with_name("plain-for-phone.png"), width, height)
    subprocess.run(["vips", "copy", str(plain), f"{path}[strip]"], check=True)
    data = path.read_bytes()
    ifd = struct.pack(">H", 1) + struct.pack(">HHIHH", 0x0112, 3, 1, orientation, 0) + struct.pack(">I", 0)
    exif = b"Exif\x00\x00" + b"MM\x00\x2a\x00\x00\x00\x08" + ifd
    path.write_bytes(data[:2] + b"\xff\xe1" + struct.pack(">H", len(exif) + 2) + exif + data[2:])
    return path


def size(path: Path) -> tuple[int, int]:
    out = subprocess.run(["vipsheader", "-f", "width", str(path)], capture_output=True, text=True, check=True)
    out2 = subprocess.run(["vipsheader", "-f", "height", str(path)], capture_output=True, text=True, check=True)
    return int(out.stdout), int(out2.stdout)


def clip(path: Path) -> Path:
    """A 1-second video with sound, at an odd size (H.264 needs even sizes, so conv must fix it)."""
    subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=161x121:rate=10",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "1", "-c:v", "libx264", "-pix_fmt", "yuv444p",
                    "-c:a", "aac", str(path)], check=True)
    return path
