"""The programs Fabrica's tools hand the real work to, how to find each one, and how to install it.

Fabrica never bundles these: each comes from the system's own package manager (Homebrew on a Mac, apt on Linux), or
for a few Python engines from pip, so it is kept up to date like everything else there. `fabrica doctor` lists what's
missing and the line that installs it.
"""
from __future__ import annotations

import importlib.util
import platform
import shutil
from dataclasses import dataclass
from pathlib import Path

from fabrica.core import ToolError

MAC = platform.system() == "Darwin"


@dataclass(frozen=True)
class Engine:
    key: str
    name: str  # as people know it
    does: str  # what Fabrica uses it for, in a few words
    programs: tuple[str, ...] = ()  # any of these on the PATH will do, in order of preference
    module: str = ""  # or a Python package that does the job
    brew: str = ""  # the Homebrew package ("--cask x" for an app)
    apt: str = ""  # the Debian/Ubuntu package
    extra: str = ""  # else Fabrica's own pip extra that brings it (pip install "fabrica[extra]")
    app: str = ""  # on a Mac, where an app installed outside Homebrew keeps the program

    def install(self) -> str:
        if MAC and self.brew:
            return f"brew install {self.brew}"
        if not MAC and self.apt:
            return f"sudo apt install {self.apt}"
        return f'pip install "fabrica[{self.extra}]"'


# What each engine is depends on the system: whisper.cpp runs on a Mac's GPU from Homebrew but has no package on
# stable Linux releases, where faster-whisper (from pip) does the same job; Apple's Vision cuts out subjects on a Mac.
ENGINES = {engine.key: engine for engine in (
    Engine("vips", "libvips", "images", ("vips",), brew="vips", apt="libvips-tools"),
    Engine("ffmpeg", "FFmpeg", "video and audio", ("ffmpeg",), brew="ffmpeg", apt="ffmpeg"),
    Engine("pandoc", "Pandoc", "documents", ("pandoc",), brew="pandoc", apt="pandoc"),
    Engine("office", "LibreOffice", "Office files to PDF", ("soffice", "libreoffice"), brew="--cask libreoffice",
           apt="libreoffice", app="/Applications/LibreOffice.app/Contents/MacOS/soffice"),
    Engine("ocr", "Tesseract", "reading text in images", ("tesseract",), brew="tesseract", apt="tesseract-ocr"),
    Engine("speech", "whisper.cpp", "speech to text", ("whisper-cli",), module="faster_whisper", brew="whisper-cpp")
    if MAC else Engine("speech", "faster-whisper", "speech to text", ("whisper-cli",), module="faster_whisper",
                       extra="speech"),
    Engine("subject", "Apple Vision", "finding the subject", module="Vision", extra="cutout")
    if MAC else Engine("subject", "rembg", "finding the subject", module="rembg", extra="cutout"),
)}


def has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ValueError):
        return False


def find(key: str) -> str | None:
    """Where an engine is: its program's full path, "python: module", or None when it isn't installed."""
    engine = ENGINES[key]
    for program in engine.programs:
        if found := shutil.which(program):
            return found
    if engine.app and Path(engine.app).exists():
        return engine.app
    if engine.module and has_module(engine.module):
        return f"python: {engine.module}"
    return None


def need(key: str) -> str:
    """Where an engine is, or a ToolError saying how to install it."""
    found = find(key)
    if found is None:
        engine = ENGINES[key]
        raise ToolError(f"{engine.name} isn't installed (it does the {engine.does}): {engine.install()}")
    return found


def install_line(keys: list[str]) -> str:
    """The commands that install all of these engines, joined with &&."""
    engines = [ENGINES[key] for key in keys]
    lines = []
    if MAC:
        casks = [e.brew.removeprefix("--cask ") for e in engines if e.brew.startswith("--cask ")]
        formulae = [e.brew for e in engines if e.brew and not e.brew.startswith("--cask ")]
        lines += [f"brew install {' '.join(formulae)}"] if formulae else []
        lines += [f"brew install --cask {' '.join(casks)}"] if casks else []
    else:
        packages = [e.apt for e in engines if e.apt]
        lines += [f"sudo apt install {' '.join(packages)}"] if packages else []
    extras = [e.extra for e in engines if (MAC and not e.brew) or (not MAC and not e.apt)]
    lines += [f'pip install "fabrica[{",".join(extras)}]"'] if extras else []
    return " && ".join(lines)
