"""The AI models some tools need: downloaded once, the first time a tool needs one, and checked before use.

Each model has a pinned SHA-256, so a changed or damaged download is refused, never run. A download that stops
halfway resumes where it stopped. Models live in the user's cache folder (`FABRICA_CACHE` moves it).
"""
from __future__ import annotations

import hashlib
import http.client
import os
import platform
import shutil
import sys
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

from fabrica.core import ToolError
from fabrica.engines import MAC

CHUNK = 1 << 20
TIMEOUT_S = 60  # per read: a stalled connection fails instead of hanging


@dataclass(frozen=True)
class Model:
    key: str
    name: str  # as the person reads it: "the speech model"
    url: str
    sha256: str
    megabytes: int
    file: str  # its name in the cache folder; a .zip is unpacked into a folder of that name without .zip
    executable: str = ""  # in an unpacked archive, the program to mark runnable ("." for a lone program file)

    def size(self) -> str:
        return f"{self.megabytes / 1000:.1f} GB" if self.megabytes >= 1000 else f"{self.megabytes} MB"


DEEPFILTER = "https://github.com/Rikorose/DeepFilterNet/releases/download/v0.5.6/deep-filter-0.5.6-"
DEEPFILTER_SHA = {  # per build: checksum, megabytes
    "aarch64-apple-darwin": ("4601e7f4e4c03e59a4c5b5000216ef3add3e808799cfccd95e14e83ea4611081", 28),
    "x86_64-apple-darwin": ("d3be84003acb7c23e738ad7f70a158ec779a8d233a82e7fa3e717d112eb5b50f", 30),
    "x86_64-unknown-linux-musl": ("70775e251eee44c0f2451a1e833326cf8bcbbe304d3e7cd12851e6fce72ef7da", 36),
    "aarch64-unknown-linux-gnu": ("14e02a1c0028f3ca0bdf83b62b3336e56ba0556894ef295a95e8573f06557166", 39),
}


def deepfilter_build() -> str:
    arm = platform.machine().lower() in ("arm64", "aarch64")
    if MAC:
        return "aarch64-apple-darwin" if arm else "x86_64-apple-darwin"
    return "aarch64-unknown-linux-gnu" if arm else "x86_64-unknown-linux-musl"


REALESRGAN = "https://github.com/xinntao/Real-ESRGAN/releases/download/v0.2.5.0/realesrgan-ncnn-vulkan-20220424-"
ARM_LINUX = not MAC and platform.machine().lower() in ("arm64", "aarch64")
# Real-ESRGAN publishes builds for macOS and x86 Linux only, so on Linux on ARM (a Raspberry Pi) there is no upscaler.
UPSCALERS = {"mac": Model("upscaler", "Real-ESRGAN upscaler", REALESRGAN + "macos.zip",
                          "e0ad05580abfeb25f8d8fb55aaf7bedf552c375b5b4d9bd3c8d59764d2cc333a", 52, "realesrgan.zip",
                          executable="realesrgan-ncnn-vulkan"),
             "linux": Model("upscaler", "Real-ESRGAN upscaler", REALESRGAN + "ubuntu.zip",
                            "e5aa6eb131234b87c0c51f82b89390f5e3e642b7b70f2b9bbe95b6a285a40c96", 47, "realesrgan.zip",
                            executable="realesrgan-ncnn-vulkan")}
NOT_HERE = {"upscaler": "Real-ESRGAN has no build for Linux on ARM"} if ARM_LINUX else {}

MODELS: dict[str, Model] = {model.key: model for model in (
    *([] if ARM_LINUX else [UPSCALERS["mac" if MAC else "linux"]]),
    Model("voice", "DeepFilterNet voice cleaner", DEEPFILTER + deepfilter_build(), *DEEPFILTER_SHA[deepfilter_build()],
          "deep-filter", executable="."),
    Model("speech", "Whisper speech model",
          "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo.bin",
          "1fc70f774d38eb169993ac391eea357ef47c88757ef72ee5943879b7e8e2bc69", 1620, "ggml-large-v3-turbo.bin"),
    Model("speech-vad", "Silero speech detector",
          "https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin",
          "29940d98d42b91fbd05ce489f3ecf7c72f0a42f027e4875919a28fb4c04ea2cf", 1, "ggml-silero-v5.1.2.bin"),
)}


def cache() -> Path:
    if os.environ.get("FABRICA_CACHE"):
        return Path(os.environ["FABRICA_CACHE"])
    if MAC:
        return Path.home() / "Library" / "Caches" / "fabrica"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "fabrica"


def path_of(model: Model) -> Path:
    """The model's file, or for an archive the folder it unpacks into."""
    return cache() / model.file.removesuffix(".zip")


def ready(model: Model) -> bool:
    return path_of(model).exists()


def ensure(model: Model) -> Path:
    """The model's file, downloaded and checked first if this is the first time it's needed."""
    target = path_of(model)
    if target.exists():
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    part = cache() / (model.file + ".part")
    print(f"Downloading the {model.name} ({model.size()}, the first time only)…", file=sys.stderr, flush=True)
    try:
        fetch(model.url, part, model.megabytes)
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", None) or getattr(error, "strerror", None) or type(error).__name__
        raise ToolError(f"couldn't download {model.name} ({reason}); run it again to carry on where it stopped") \
            from None
    if digest(part) != model.sha256:
        part.unlink()
        raise ToolError(f"{model.name} didn't match its known checksum, so it was thrown away; try again later")
    if model.file.endswith(".zip"):
        unpack(part, target, model.executable)
        part.unlink()
    else:
        if model.executable == ".":
            part.chmod(0o755)
        part.replace(target)
    return target


def unpack(archive: Path, target: Path, executable: str) -> None:
    """Unpack into a hidden folder, then rename it into place, so a half-unpacked archive never looks ready."""
    working = target.with_name(f".{target.name}.unpacking")
    shutil.rmtree(working, ignore_errors=True)  # left by an earlier attempt that stopped halfway
    with zipfile.ZipFile(archive) as bundle:
        for member in bundle.namelist():  # never outside the folder, whatever the archive says
            if member.startswith("/") or ".." in Path(member).parts:
                raise ToolError(f"the download for {target.name} contains an unsafe path; it was not unpacked")
        bundle.extractall(working)
    if executable:
        (working / executable).chmod(0o755)
    working.rename(target)


def fetch(url: str, part: Path, megabytes: int) -> None:
    """Download into `part`, carrying on from whatever an earlier attempt left there."""
    have = part.stat().st_size if part.exists() else 0
    request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
    try:
        response = urllib.request.urlopen(request, timeout=TIMEOUT_S)
    except urllib.error.HTTPError as error:
        if error.code != 416:  # 416: the earlier attempt already has every byte
            raise
        return
    with response:
        if have and response.status != 206:  # the server ignored the range: start over
            have = 0
        total = have + int(response.headers.get("Content-Length") or 0) or megabytes * 1_000_000
        shown = -1
        with part.open("ab" if have else "wb") as out:
            while chunk := response.read(CHUNK):
                out.write(chunk)
                have += len(chunk)
                percent = min(99, have * 100 // total)
                if percent != shown and sys.stderr.isatty():
                    shown = percent
                    print(f"\r  {percent}%", end="", file=sys.stderr, flush=True)
        expected = response.headers.get("Content-Length")
        if expected is not None and have < total:
            raise ConnectionError("the connection closed before the end")
        if sys.stderr.isatty():
            print("\r  done", file=sys.stderr)


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as data:
        while chunk := data.read(CHUNK):
            sha.update(chunk)
    return sha.hexdigest()
