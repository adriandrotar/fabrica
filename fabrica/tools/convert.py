"""convert: turn a file into another format, with the right engine for it."""
from __future__ import annotations

import argparse
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from fabrica.core import ToolError, batch, collect, produce, run
from fabrica.engines import need
from fabrica.tool import Tool

IMAGES_IN = frozenset({".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".avif", ".tif", ".tiff", ".gif"})
IMAGES_OUT = ("jpg", "png", "webp", "avif", "heic", "tiff", "gif")
VIDEO_IN = frozenset({".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".gif"})
AUDIO_IN = frozenset({".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg", ".opus", ".aif", ".aiff"})
VIDEO_OUT = ("mp4", "mov", "mkv", "webm", "gif")
AUDIO_OUT = ("mp3", "m4a", "wav", "flac", "ogg", "opus")
TEXT_IN = frozenset({".md", ".markdown", ".html", ".htm", ".docx", ".odt", ".rtf", ".epub", ".txt", ".rst", ".org"})
TEXT_OUT = ("md", "html", "docx", "odt", "rtf", "epub", "txt")
OFFICE_TO_PDF = frozenset({".docx", ".doc", ".odt", ".rtf", ".xlsx", ".xls", ".ods", ".csv", ".pptx", ".ppt", ".odp"})
OFFICE_UPGRADE = {".doc": "docx", ".xls": "xlsx", ".ppt": "pptx", ".csv": "xlsx"}  # old or plain formats to modern

ALIASES = {"jpeg": "jpg", "tif": "tiff", "heif": "heic", "markdown": "md", "htm": "html", "text": "txt"}

# Video and audio presets: what plays everywhere, at a size that doesn't waste space.
EVEN_SIZE = "scale=trunc(iw/2)*2:trunc(ih/2)*2"  # H.264 needs even width and height
# -sn: subtitles aren't carried over; picture subtitles (PGS, in many MKVs) can't go into an MP4 and would fail it.
H264 = ["-sn", "-c:v", "libx264", "-crf", "20", "-preset", "medium", "-pix_fmt", "yuv420p", "-vf", EVEN_SIZE,
        "-c:a", "aac", "-b:a", "192k"]
FFMPEG_PRESETS: dict[str, list[str]] = {
    "mp4": [*H264, "-movflags", "+faststart"],
    "mov": [*H264, "-movflags", "+faststart"],
    "mkv": H264,
    "webm": ["-sn", "-c:v", "libvpx-vp9", "-crf", "32", "-b:v", "0", "-row-mt", "1", "-c:a", "libopus", "-b:a", "128k"],
    # Two-pass palette: GIFs that don't look dithered to death. 15 fps, at most 720 px wide, loops forever.
    "gif": ["-an", "-vf", "fps=15,scale='min(720,iw)':-2:flags=lanczos,split[a][b];[a]palettegen[p];[b][p]paletteuse",
            "-loop", "0"],
    "mp3": ["-vn", "-c:a", "libmp3lame", "-q:a", "2"],
    "m4a": ["-vn", "-c:a", "aac", "-b:a", "192k"],
    "wav": ["-vn", "-c:a", "pcm_s16le"],
    "flac": ["-vn", "-c:a", "flac"],
    "ogg": ["-vn", "-c:a", "libopus", "-b:a", "160k"],
    "opus": ["-vn", "-c:a", "libopus", "-b:a", "128k"],
}
IMAGE_QUALITY = {"jpg": "[Q=90,background=255]", "webp": "[Q=90]", "avif": "[Q=70]", "heic": "[Q=80]"}

# The longest each engine may take before it's taken as stuck.
IMAGE_TIMEOUT_S, MEDIA_TIMEOUT_S, DOCUMENT_TIMEOUT_S = 10 * 60, 2 * 3600, 10 * 60


def normalise(fmt: str) -> str:
    fmt = fmt.lower().lstrip(".")
    return ALIASES.get(fmt, fmt)


def route(suffix: str, fmt: str) -> str | None:
    """Which engine turns a file with this suffix into `fmt`; None if nothing can."""
    suffix, fmt = suffix.lower(), normalise(fmt)
    if normalise(suffix) == fmt:
        return None
    if suffix in IMAGES_IN and fmt in IMAGES_OUT:
        return "vips"
    if (suffix in VIDEO_IN and fmt in VIDEO_OUT + AUDIO_OUT) or (suffix in AUDIO_IN and fmt in AUDIO_OUT):
        return "ffmpeg"
    if fmt == "pdf" and suffix in OFFICE_TO_PDF:
        return "office"
    if OFFICE_UPGRADE.get(suffix) == fmt:
        return "office"
    if suffix in TEXT_IN and fmt in TEXT_OUT:
        return "pandoc"
    if suffix in TEXT_IN and fmt == "pdf":
        return "pandoc+office"
    return None


FORMATS = tuple(dict.fromkeys([*IMAGES_OUT, *VIDEO_OUT, *AUDIO_OUT, *TEXT_OUT, "pdf", *OFFICE_UPGRADE.values()]))


def targets(suffix: str) -> list[str]:
    """Every format a file with this suffix can become, its own kind first (a video's video formats, then sound)."""
    suffix = suffix.lower()
    first = IMAGES_OUT if suffix in IMAGES_IN else VIDEO_OUT + AUDIO_OUT if suffix in VIDEO_IN else ()
    return [fmt for fmt in dict.fromkeys([*first, *FORMATS]) if route(suffix, fmt)]


def all_inputs() -> frozenset[str]:
    return IMAGES_IN | VIDEO_IN | AUDIO_IN | TEXT_IN | OFFICE_TO_PDF | frozenset(OFFICE_UPGRADE)


# ---------- the engines ----------

def vipsheader() -> str:
    return str(Path(need("vips")).with_name("vipsheader"))


def orientation(path: Path) -> int:
    """The camera's orientation tag (1 = upright, 2-8 = stored turned or mirrored); 1 when there is none."""
    result = subprocess.run([vipsheader(), "-f", "orientation", str(path)], capture_output=True, text=True,
                            check=False)
    value = result.stdout.strip()
    return int(value) if result.returncode == 0 and value.isdigit() else 1


def with_vips(src: Path, out: Path) -> None:
    # autorot turns the pixels upright from the camera's orientation tag, so a phone photo isn't sideways.
    # A transparent image becoming a JPG gets a white background instead of black.
    options = IMAGE_QUALITY.get(normalise(out.suffix), "")
    run([need("vips"), "autorot", str(src), f"{out}{options}"], "vips", IMAGE_TIMEOUT_S)


def with_ffmpeg(src: Path, out: Path) -> None:
    preset = FFMPEG_PRESETS[normalise(out.suffix)]
    run([need("ffmpeg"), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), *preset, str(out)],
        "ffmpeg", MEDIA_TIMEOUT_S)


def with_pandoc(src: Path, out: Path) -> None:
    fmt = normalise(out.suffix)
    # pandoc reads a .txt target as Markdown; plain text has to be asked for.
    extra = {"md": ["--wrap=none"], "txt": ["--to", "plain", "--wrap=none"]}.get(fmt, ["--standalone"])
    run([need("pandoc"), str(src), "-o", str(out), *extra], "pandoc", DOCUMENT_TIMEOUT_S)


def with_office(src: Path, out: Path) -> None:
    """LibreOffice, headless. Each run gets its own throwaway profile: a second LibreOffice on a profile in use
    would hand its work to the first and quietly write nothing (two conversions at once, or an open window)."""
    soffice = need("office")
    with tempfile.TemporaryDirectory() as folder:
        profile = Path(folder) / "profile"
        run([soffice, f"-env:UserInstallation={profile.as_uri()}", "--headless", "--convert-to",
             normalise(out.suffix), "--outdir", folder, str(src)], "LibreOffice", DOCUMENT_TIMEOUT_S)
        made = Path(folder) / f"{src.stem}.{normalise(out.suffix)}"
        if not made.exists():
            raise ToolError("LibreOffice couldn't convert it (is the file damaged or password-protected?)")
        shutil.move(made, out)  # a copy when the result is on another drive, which a rename can't do


def with_pandoc_then_office(src: Path, out: Path) -> None:
    with tempfile.TemporaryDirectory() as folder:
        middle = Path(folder) / f"{src.stem}.docx"
        with_pandoc(src, middle)
        with_office(middle, out)


ENGINES: dict[str, Callable[[Path, Path], None]] = {
    "vips": with_vips, "ffmpeg": with_ffmpeg, "pandoc": with_pandoc, "office": with_office,
    "pandoc+office": with_pandoc_then_office,
}


def target_for(src: Path, fmt: str, out_dir: Path | None) -> Path:
    """Plain names (clip.mov → clip.gif). A converted file is a valid input itself, so "another file with the same
    name" usually means an earlier conversion, and a later run of the folder skips it as done."""
    return (out_dir or src.parent) / f"{src.stem}.{normalise(fmt)}"


def convert(src: Path, fmt: str, out_dir: Path | None) -> Path:
    engine = route(src.suffix, fmt)
    if engine is None:
        raise ToolError(f"can't become .{normalise(fmt)}" + can_become(src.suffix))
    return produce(target_for(src, fmt, out_dir), lambda partial: ENGINES[engine](src, partial))


def can_become(suffix: str) -> str:
    options = targets(suffix)
    return f"; {suffix} files can become: {' '.join(options)}" if options else f"; {suffix} isn't a format it knows"


def split(items: list[str], to: str | None) -> tuple[list[Path], str | None]:
    """The files and the format from `convert A B C jpg`: the last word is the format when it names one and isn't
    a file that exists (`--to` says it outright)."""
    if to is None and len(items) > 1 and normalise(items[-1]) in FORMATS and not Path(items[-1]).exists():
        return [Path(item) for item in items[:-1]], normalise(items[-1])
    return [Path(item) for item in items], normalise(to) if to else None


def arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("items", nargs="+", metavar="FILE",
                        help="files and/or folders, then the format (jpg, mp4, pdf…)")
    parser.add_argument("--to", metavar="FORMAT", help="the format, said outright")
    parser.add_argument("-o", "--out", type=Path, help="put results in this folder instead of next to the originals")


def main(args: argparse.Namespace) -> int:
    paths, fmt = split(args.items, args.to)
    if fmt is None:
        if len(paths) == 1 and paths[0].is_file():
            print(f"{paths[0].name} can become: {' '.join(targets(paths[0].suffix)) or 'nothing it knows'}")
            return 0
        raise ToolError("say what to convert to, for example: fabrica convert photos jpg")
    named = [p for p in paths if p.is_file()]
    if len(named) == len(paths) == 1 and route(named[0].suffix, fmt) is None:
        raise ToolError(f"{named[0].name} can't become .{fmt}" + can_become(named[0].suffix))
    already = [p for p in named if normalise(p.suffix) == fmt]
    for path in already:  # picked along with others (a mixed Finder selection): nothing to do, and nothing wrong
        print(f"· {path.name} is already {fmt}")
    paths = [p for p in paths if p not in already]
    if not paths:
        return 0
    accepts = frozenset(s for s in all_inputs() if route(s, fmt))
    # In a folder, files already converted to this format are skipped, so running it again only does new ones.
    selection = collect(paths, accepts, skip=lambda src: target_for(src, fmt, args.out).exists())
    return batch(selection, lambda src: convert(src, fmt, args.out))


TOOL = Tool(
    name="convert",
    summary="Turn a file into another format",
    example="fabrica convert photo.heic jpg",
    usage="""examples:
  fabrica convert photo.heic jpg       photo.jpg next to it, upright as the phone showed it
  fabrica convert *.heic jpg           many at once
  fabrica convert ~/Desktop/shots png  every file in the folder that can become a PNG
  fabrica convert report.docx pdf      laid out like Word (LibreOffice)
  fabrica convert notes.md pdf         Markdown to a document, then to PDF
  fabrica convert clip.mov mp4         a video anyone can play; also gif, mp3, m4a, webm…
  fabrica convert notes.md             lists what notes.md can become

In a folder, files already converted to that format are skipped, so running it again only does new ones.""",
    engines=("vips", "ffmpeg", "pandoc", "office"),
    models=(),
    arguments=arguments,
    run=main,
)
